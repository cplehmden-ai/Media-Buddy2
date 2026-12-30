"""Last successful media-source snapshots, independent of client availability.

This is a local catalog, not a set of live API clients. It must never authorize
a transfer or scan in place of a fresh registration/source snapshot.
"""
from __future__ import annotations

import copy
import re
import threading
from pathlib import Path

from configuration_store import load_raw, write_atomic
from resource_configuration import source_key, safe_path_label, ResourceConfigError, _text

FILE_NAME = 'media_source_catalog.json'
# Guard local storage from an unbounded stream of new client identities. Normal
# home installations are far below this limit; on overflow keep the last valid
# snapshot and warn rather than silently dropping unrelated source assignments.
MAX_RECORDS = 65536
MAX_BYTES = 32 * 1024 * 1024
_KEY = re.compile(r'[a-f0-9]{64}\Z')


def records_for_library(client, library_id):
    """Only for a successfully validated complete snapshot of this library."""
    library = client['libraries'][library_id]
    records = {}
    for sid, source in client['sources'][library_id].items():
        for path in source['paths']:
            try:
                key = source_key(client['client_id'], library_id, sid, path)
                records[key] = {
                    'client_id': _text(client['client_id'], 128),
                    'library_id': _text(library_id, 128),
                    'source_id': _text(sid, 128),
                    'client': _text(client['name'], 512),
                    'system': _text(client['system'], 128),
                    'library': _text(library['name'], 512),
                    'source': _text(source['name'], 512),
                    'path': _text(safe_path_label(path), 4096, empty=True),
                }
            except ResourceConfigError:
                # Reject the entire cache update rather than turn a partially
                # invalid successful HTTP snapshot into artificial removals.
                raise ValueError('invalid_source_catalog') from None
    return records


def read_catalog(path):
    path = Path(path)
    if not path.exists():
        return {}
    if path.stat().st_size > MAX_BYTES:
        raise ValueError('source_catalog_too_large')
    raw = load_raw(path)
    entries = raw.get('sources')
    if raw.get('version') != 1 or not isinstance(entries, dict) or len(entries) > MAX_RECORDS:
        raise ValueError('invalid_source_catalog')
    result = {}
    for key, entry in entries.items():
        if not isinstance(key, str) or not _KEY.fullmatch(key) or not isinstance(entry, dict):
            raise ValueError('invalid_source_catalog')
        result[key] = {
            k: _text(entry.get(k), 4096 if k == 'path' else 128 if k.endswith('_id') or k == 'system' else 512,
                     empty=k == 'path')
            for k in ('client_id','library_id','source_id','client','system','library','source','path')
        }
        # The stored path is display-only, but also ensure any manually edited
        # URI cannot leak userinfo or query parameters into the resource list.
        result[key]['path'] = safe_path_label(result[key]['path'])
    return result


class SourceCatalog:
    def __init__(self, path, logger=lambda *_: None):
        self.path = Path(path)
        self.logger = logger
        self._lock = threading.RLock()
        self._latest = {}
        self._dirty = False
        self._writable = True
        try:
            self._entries = read_catalog(self.path)
        except Exception:
            self._entries = {}
            self._writable = False
            self._warn('Could not read the saved media source catalog; existing file preserved.')

    def _warn(self, message):
        try:
            self.logger(message, 'WARN')
        except Exception:
            pass

    def snapshot(self):
        with self._lock:
            return copy.deepcopy(self._entries)

    def replace_library(self, client_id, library_id, records, sequence):
        """A newer complete snapshot replaces only its own client/library.

        API state is updated before calling this method, outside its lock.
        Sequence ordering protects against asynchronous HTTP request completion.
        """
        scope = (client_id, library_id)
        with self._lock:
            if sequence <= self._latest.get(scope, -1):
                return
            self._latest[scope] = sequence
            if any((row['client_id'], row['library_id']) != scope for row in records.values()):
                raise ValueError('invalid_source_catalog')
            updated = {key: row for key, row in self._entries.items()
                       if (row['client_id'], row['library_id']) != scope}
            updated.update(records)
            if len(updated) > MAX_RECORDS:
                self._warn('Media source catalog limit reached; previous catalog retained.')
                return
            if updated != self._entries:
                self._entries = copy.deepcopy(updated)
                self._dirty = True
            if not self._dirty or not self._writable:
                return
            try:
                import json
                raw = {'version': 1, 'sources': self._entries}
                if len(json.dumps(raw, ensure_ascii=False, indent=2).encode('utf-8')) + 1 > MAX_BYTES:
                    self._warn('Media source catalog size limit reached; previous disk copy retained.')
                    return
                write_atomic(self.path, raw)
                self._dirty = False
            except Exception:
                self._warn('Could not save the media source catalog; will retry on a new snapshot.')
