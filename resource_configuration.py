"""Server-neutral resource groups and per-source readiness configuration."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import threading
import uuid
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from configuration_store import load_raw, write_atomic

FILE_NAME = 'resource_groups.json'
MAX_GROUPS = 64
MAX_SOURCES = 4096
MAX_RETIRED = 512
MAX_MARKERS = 64
_ID = re.compile(r'[a-f0-9]{32}\Z')
_KEY = re.compile(r'[a-f0-9]{64}\Z')


class ResourceConfigError(ValueError):
    pass


def empty_config():
    return {'groups': {}, 'sources': {}, 'retired': []}


def _text(value, maximum, *, empty=False):
    if (not isinstance(value, str) or len(value) > maximum or
            (not empty and not value.strip()) or any(ord(c) < 32 for c in value)):
        raise ResourceConfigError('invalid_resource_config')
    return value


def new_group_id():
    return uuid.uuid4().hex


def valid_group_id(value):
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def source_key(client_id, library_id, source_id, path):
    """Match the actual selected path, never a row number or a source label.

    The opaque identifiers are provider-independent. Exact path identity avoids
    transferring a binding to a new destination when paths change.
    """
    vals = [client_id, library_id, source_id, path]
    for i, v in enumerate(vals):
        _text(v, 4096 if i == 3 else 512)
    return hashlib.sha256(json.dumps(vals, ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest()


def binding_for(resources, client_id, library_id, source_id, path):
    """For a future transfer: find only the binding of the exact destination."""
    key = source_key(client_id, library_id, source_id, path)
    entry = resources.get('sources', {}).get(key)
    return copy.deepcopy(entry) if entry is not None else None


def safe_path_label(path):
    if '://' in path:
        try:
            u = urlsplit(path)
            return urlunsplit((u.scheme, u.netloc.rsplit('@', 1)[-1], u.path, '', ''))
        except ValueError:
            return ''
    return path


def discovered_sources(clients):
    """A flat catalog. Multipath sources have one row per actual destination."""
    result = {}
    for c in clients:
        cid = c['client_id']
        for lid, sources in c.get('sources', {}).items():
            library = c.get('libraries', {}).get(lid, {})
            for sid, source in sources.items():
                for path in source.get('paths', []):
                    try:
                        key = source_key(cid, lid, sid, path)
                        result[key] = {'client': _text(c['name'], 512),
                                       'library': _text(library.get('name', lid), 512),
                                       'source': _text(source['name'], 512),
                                       'path': _text(safe_path_label(path), 4096, empty=True)}
                    except ResourceConfigError:
                        continue
    return result


def marker_path_key(path):
    # Lexical only: never resolve links, which may be on powered-off disks.
    return os.path.normcase(os.path.normpath(path))


def parse_markers(entry):
    """Migrate the single-marker Test 293 schema without modifying its file."""
    if 'markers' in entry:
        raw = entry['markers']
        if not isinstance(raw, list) or len(raw) > MAX_MARKERS:
            raise ResourceConfigError('invalid_resource_config')
    else:
        path = _text(entry.get('marker', ''), 4096, empty=True)
        token = entry.get('token', '')
        if not isinstance(token, str) or bool(path) != bool(token):
            raise ResourceConfigError('invalid_resource_config')
        raw = [{'path': path, 'token': token}] if path else []
    result = []
    paths, tokens = set(), set()
    for item in raw:
        if not isinstance(item, dict):
            raise ResourceConfigError('invalid_resource_config')
        path = _text(item.get('path'), 4096)
        token = item.get('token')
        normalized = marker_path_key(path)
        if not valid_group_id(token) or normalized in paths or token in tokens:
            raise ResourceConfigError('invalid_resource_config')
        paths.add(normalized)
        tokens.add(token)
        result.append({'path': path, 'token': token})
    return result


def add_marker(markers, path, token):
    """Add an independent marker, or rebind the same marker to a link path.

    The same token cannot count as two physical resources. Selecting another
    path to the same file replaces that marker instead of duplicating it.
    """
    current = parse_markers({'markers': markers})
    item = parse_markers({'markers': [{'path': path, 'token': token}]})[0]
    matches = [i for i, old in enumerate(current)
               if old['token'] == token or marker_path_key(old['path']) == marker_path_key(path)]
    if len(matches) > 1:
        # Ambiguous edit: don't silently remove two independently bound files.
        raise ResourceConfigError('invalid_resource_config')
    if matches:
        current[matches[0]] = item
    else:
        if len(current) >= MAX_MARKERS:
            raise ResourceConfigError('too_many_markers')
        current.append(item)
    return parse_markers({'markers': current})


def parse_resources(raw):
    if not isinstance(raw, dict):
        raise ResourceConfigError('invalid_resource_config')
    groups = raw.get('groups', {})
    sources = raw.get('sources', {})
    retired = raw.get('retired', [])
    if (not isinstance(groups, dict) or len(groups) > MAX_GROUPS or
            not isinstance(sources, dict) or len(sources) > MAX_SOURCES or
            not isinstance(retired, list) or len(retired) > MAX_RETIRED):
        raise ResourceConfigError('invalid_resource_config')
    clean_groups = {}
    names = set()
    for gid, name in groups.items():
        if not valid_group_id(gid):
            raise ResourceConfigError('invalid_resource_config')
        name = _text(name, 100).strip()
        if name.casefold() in names:
            raise ResourceConfigError('duplicate_resource_name')
        names.add(name.casefold())
        clean_groups[gid] = name
    if any(not valid_group_id(gid) or gid in groups for gid in retired):
        raise ResourceConfigError('invalid_resource_config')
    clean_sources = {}
    for key, entry in sources.items():
        if not isinstance(key, str) or not _KEY.fullmatch(key) or not isinstance(entry, dict):
            raise ResourceConfigError('invalid_resource_config')
        label = {k: _text(entry.get(k, ''), 4096 if k == 'path' else 512, empty=k == 'path')
                 for k in ('client', 'library', 'source', 'path')}
        group = entry.get('group', '')
        if not isinstance(group, str) or (group and group not in clean_groups):
            raise ResourceConfigError('invalid_resource_config')
        markers = parse_markers(entry)
        timeout = entry.get('timeout', 120)
        if type(timeout) is not int or not 1 <= timeout <= 3600:
            raise ResourceConfigError('invalid_resource_config')
        if group or markers:
            clean_sources[key] = {**label, 'group': group, 'markers': markers, 'timeout': timeout}
    return {'groups': clean_groups, 'sources': clean_sources, 'retired': sorted(set(retired))}


def read_resources(path):
    path = Path(path)
    return parse_resources(load_raw(path)) if path.exists() else empty_config()


def save_resources(path, draft):
    # Keep tombstones so a broker unavailable at the moment of deletion is
    # cleaned on a later successful connection. Only our own UUID topics.
    previous = read_resources(path)
    clean = parse_resources(draft)
    retired = set(previous['retired']) | set(clean['retired']) | (set(previous['groups']) - set(clean['groups']))
    if retired & set(clean['groups']):
        raise ResourceConfigError('invalid_resource_config')
    clean['retired'] = sorted(retired)
    clean = parse_resources(clean)
    write_atomic(path, clean)
    return clean


class ResourceDemand:
    """Reference-counted needs and cancellable one-shot shutdown requests.

    The retained snapshot contains only durable demand, never a request to
    switch off. A request requires the last current owner to explicitly release
    its need with shutdown. New demand cancels an unsent request.
    """
    def __init__(self, groups):
        self._groups = dict(groups)
        self._owners = {gid: set() for gid in groups}
        self._shutdown = {}
        self._sequence = 0
        self._lock = threading.Lock()

    @property
    def groups(self):
        return dict(self._groups)

    def set_need(self, group_id, owner, required):
        if not isinstance(owner, str) or not owner or type(required) is not bool:
            raise ValueError('invalid_resource_request')
        with self._lock:
            if group_id not in self._owners:
                raise ValueError('unknown_resource_group')
            owners = self._owners[group_id]
            self._shutdown.pop(group_id, None)
            if required:
                owners.add(owner)
            else:
                owners.discard(owner)

    def has_need(self, group_id, owner):
        with self._lock:
            return owner in self._owners.get(group_id, ())

    def snapshot(self):
        with self._lock:
            return {gid: 'needed' if owners else 'not_needed' for gid, owners in self._owners.items()}

    def can_request_shutdown(self, group_id, owner):
        with self._lock:
            return self._owners.get(group_id) == {owner}

    def request_shutdown(self, group_id, owner):
        """Release sole ownership and queue a one-shot intent, never a state."""
        with self._lock:
            if self._owners.get(group_id) != {owner}:
                return False
            self._owners[group_id].remove(owner)
            self._sequence += 1
            self._shutdown[group_id] = self._sequence
            return True

    def shutdown_requests(self):
        with self._lock:
            return dict(self._shutdown)

    def discard_shutdown_requests(self, requests=None):
        with self._lock:
            if requests is None:
                self._shutdown.clear()
            else:
                for gid, sequence in requests.items():
                    if self._shutdown.get(gid) == sequence:
                        self._shutdown.pop(gid)

    def emit_shutdown_requests(self, requests, publish):
        """Claim at most once and publish under the ownership lock.

        The nonblocking publish callback must not wait for network I/O.
        A new owner invalidates the queued request, even if it releases the
        resource again before the worker gets a chance to publish.
        """
        with self._lock:
            selected = {gid for gid, sequence in requests.items()
                        if self._shutdown.get(gid) == sequence and not self._owners[gid]}
            if not selected:
                return False
            for gid in selected:
                del self._shutdown[gid]
            snapshot = {gid: ('shutdown_requested' if gid in selected else
                             'needed' if owners else 'not_needed')
                        for gid, owners in self._owners.items()}
            publish(snapshot)
            return True
