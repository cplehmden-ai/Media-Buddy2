"""Recognize explicit cutlisted series parts and append encoded MKVs safely."""
from __future__ import annotations
from log_text import log_message, display_message
import json
import re
import subprocess
from pathlib import Path
from recode_file import _read_cutlist

_PART = re.compile(r'^(?P<episode>(?:s\d{1,4}e\d{1,4}|\d{1,4}x\d{1,4}))(?P<letter>[a-z])$', re.I)

def cutlist_for(path: Path):
    """Return validated cutlist path; raises on malformed/ambiguous lists."""
    found, _ = _read_cutlist(path, None, {'Enabled': True})
    return found

def classify(files, source):
    """Return complete groups, unsafe fragments, and normal videos.

    All lettered files are withheld from normal processing when they could
    represent a split episode. Never silently publish an incomplete group.
    """
    buckets = {}
    normal = []
    for path in files:
        match = _PART.fullmatch(path.stem)
        if not match:
            normal.append(path)
            continue
        key = (path.parent.relative_to(source), match.group('episode').casefold())
        buckets.setdefault(key, []).append((match.group('letter').lower(), path))
    groups, unsafe = [], []
    for (relative_dir, episode), entries in buckets.items():
        entries.sort(key=lambda item: item[0])
        letters = [letter for letter, _ in entries]
        paths = [path for _, path in entries]
        expected = [chr(97 + i) for i in range(len(entries))]
        try:
            valid_cuts = all(cutlist_for(path) is not None for path in paths)
        except Exception as exc:
            unsafe.append((paths, log_message('Invalid cut list: {error}').format(error=exc)))
            continue
        if len(paths) >= 2 and letters == expected and valid_cuts:
            groups.append((relative_dir, episode, paths))
        else:
            unsafe.append((paths, log_message('Incomplete group with cut lists (parts: {parts})').format(parts=letters)))
    return groups, unsafe, normal

def _track_signature(path, mkvmerge):
    proc = subprocess.run([str(mkvmerge), '-J', str(path)], capture_output=True, text=True, encoding='utf-8', errors='replace')
    if proc.returncode != 0:
        raise RuntimeError(log_message('mkvmerge could not inspect tracks: {v0}: {v1}').format(v0=path, v1=proc.stderr[-500:]))
    info = json.loads(proc.stdout)
    return [(t.get('type'), t.get('codec'), t.get('properties', {}).get('audio_channels'),
             t.get('properties', {}).get('pixel_dimensions'), t.get('properties', {}).get('default_duration'))
            for t in info.get('tracks', [])]

def append_parts(parts, destination, mkvmerge, report, immediate_requested=lambda: False):
    """Append encoded parts; publish only complete output, never overwrite."""
    if destination.exists():
        raise FileExistsError(log_message('Target file exists: {v0}').format(v0=destination))
    signature = _track_signature(parts[0], mkvmerge)
    for part in parts[1:]:
        if _track_signature(part, mkvmerge) != signature:
            raise ValueError(log_message('Inkompatible Trackstruktur beim Joining: {v0}').format(v0=part))
    partial = destination.with_name('.' + destination.name + '.joining.partial.mkv')
    if partial.exists():
        raise FileExistsError(log_message('Temporary target file already exists: {v0}').format(v0=partial))
    args = [str(mkvmerge), '--gui-mode', '--output', str(partial), str(parts[0])]
    for part in parts[1:]:
        args += ['+', str(part)]
    proc = None
    try:
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, text=True, encoding='utf-8', errors='replace')
        for line in proc.stdout:
            if immediate_requested():
                proc.kill()
                break
            if line.strip() and not line.startswith('#GUI#progress'):
                report('mkvmerge: ' + line.strip())
        rc = proc.wait()
        if immediate_requested():
            raise InterruptedError(log_message('Immediate stop while joining'))
        if rc not in (0, 1) or not partial.is_file() or not partial.stat().st_size:
            raise RuntimeError(log_message('mkvmerge failed: exit code {v0}').format(v0=rc))
        if destination.exists():
            raise FileExistsError(log_message('Target file now exists: {v0}').format(v0=destination))
        partial.rename(destination)
        return rc
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill(); proc.wait()
        partial.unlink(missing_ok=True)
