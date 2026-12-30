"""Read-only readiness checks and explicit, exclusive creation of marker files.

File IO runs in a separate process: an unreachable SMB share must not block
Qt or leave the waiting operation in an endless stat/open call.
"""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path

MAGIC = b'Media-Buddy resource marker v1\n'
TOKEN = re.compile(rb'[a-f0-9]{32}\n\Z')
PROBE_LIMIT = 4.0


def _validate_path(path):
    if (not isinstance(path, str) or not path or len(path) > 4096 or
            not os.path.isabs(path) or any(ord(c) < 32 for c in path)
            or (os.name == 'nt' and path.startswith(('\\\\.\\', '\\\\?\\GLOBALROOT\\')))):
        raise ValueError('invalid_marker_path')


def file_action(action, path, expected=''):
    """Only invoked by the worker process. Never creates during a probe."""
    try:
        _validate_path(path)
        if action == 'create':
            token = uuid.uuid4().hex
            # 'xb' refuses existing files, including existing links. No mkdir.
            with open(path, 'xb') as f:
                f.write(MAGIC + token.encode('ascii') + b'\n')
                f.flush()
                os.fsync(f.fileno())
            return {'state': 'ready', 'token': token}
        if action not in ('inspect', 'probe'):
            return {'state': 'invalid_marker'}
        if not stat.S_ISREG(os.stat(path).st_mode):
            return {'state': 'not_file'}
        with open(path, 'rb') as f:
            data = f.read(len(MAGIC) + 34)
        if not data.startswith(MAGIC) or not TOKEN.fullmatch(data[len(MAGIC):]):
            return {'state': 'invalid_marker'}
        token = data[len(MAGIC):-1].decode('ascii')
        if action == 'probe' and token != expected:
            return {'state': 'mismatch'}
        return {'state': 'ready', 'token': token}
    except FileExistsError:
        return {'state': 'already_exists'}
    except FileNotFoundError:
        return {'state': 'missing'}
    except (OSError, PermissionError):
        return {'state': 'inaccessible'}
    except (ValueError, TypeError):
        return {'state': 'invalid_marker_path'}


def run_action(action, path, expected='', *, timeout=PROBE_LIMIT, cancel=None):
    if cancel is not None and cancel.is_set():
        return {'state': 'cancelled'}
    try:
        _validate_path(path)
    except ValueError:
        return {'state': 'invalid_marker_path'}
    deadline = time.monotonic() + max(0.05, timeout)
    try:
        process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), '--worker'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0)
    except OSError:
        return {'state': 'probe_error'}
    data = json.dumps({'action': action, 'path': path, 'expected': expected}, ensure_ascii=True).encode()
    try:
        while True:
            if cancel is not None and cancel.is_set():
                state = 'cancelled'
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                state = 'probe_timeout'
                break
            try:
                output, _ = process.communicate(input=data, timeout=min(.1, remaining))
                if process.returncode:
                    return {'state': 'probe_error'}
                result = json.loads(output)
                return result if isinstance(result, dict) and 'state' in result else {'state': 'probe_error'}
            except subprocess.TimeoutExpired:
                data = None
        process.kill()
        try:
            process.communicate(timeout=.3)
        except subprocess.TimeoutExpired:
            # Kernel-blocked network access can outlive kill on some systems.
            # Do not start further attempts while such a process is outstanding.
            return {'state': 'probe_stuck'}
        return {'state': state}
    except (OSError, ValueError, TypeError):
        if process.poll() is None:
            try: process.kill()
            except OSError: pass
        try: process.communicate(timeout=.3)
        except (OSError, subprocess.TimeoutExpired): pass
        return {'state': 'probe_error'}


def wait_for_marker(path, token, timeout, *, cancel=None, probe=run_action, interval=1.0):
    """Bounded, cancellable wait. Never treats an ordinary folder as ready."""
    if not isinstance(token, str) or not re.fullmatch(r'[a-f0-9]{32}', token):
        return {'state': 'invalid_marker'}
    deadline = time.monotonic() + timeout
    last = 'missing'
    while True:
        if cancel is not None and cancel.is_set():
            return {'state': 'cancelled'}
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {'state': 'timeout', 'last': last}
        result = probe('probe', path, token, timeout=min(PROBE_LIMIT, remaining), cancel=cancel)
        last = result['state']
        if last == 'ready' and time.monotonic() >= deadline:
            return {'state': 'timeout', 'last': last}
        if last not in ('missing', 'inaccessible', 'probe_timeout'):
            return result
        delay = min(interval, max(0, deadline - time.monotonic()))
        if cancel is not None:
            if cancel.wait(delay):
                return {'state': 'cancelled'}
        else:
            time.sleep(delay)


def check_markers(markers, *, wait=False, timeout=120, cancel=None,
                  on_update=None, probe=run_action, interval=1.0):
    """Check every marker with a shared deadline and bounded parallel reads.

    The AND condition is evaluated on one probe round, not a union of earlier
    successes. In subsequent rounds previously ready markers are checked again.
    No marker is ever created or changed by this function.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from resource_configuration import parse_markers
    try:
        markers = parse_markers({'markers': markers})
    except ValueError:
        return {'state': 'invalid_marker', 'results': [], 'ready': 0, 'total': 0}
    total = len(markers)
    if not total:
        return {'state': 'invalid_marker', 'results': [], 'ready': 0, 'total': 0}
    workers = min(4, total)
    budget = float(timeout) if wait else PROBE_LIMIT * ((total + workers - 1) // workers) + 1
    deadline = time.monotonic() + budget
    latest = [{'path':m['path'], 'state':'pending'} for m in markers]

    def snapshot(state):
        return {'state':state, 'results':[dict(r) for r in latest],
                'ready':sum(r['state'] == 'ready' for r in latest), 'total':total}

    def one(index):
        if cancel is not None and cancel.is_set():
            return {'state':'cancelled'}
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {'state':'probe_timeout'}
        m = markers[index]
        try:
            result = probe('probe', m['path'], m['token'], timeout=min(PROBE_LIMIT, remaining), cancel=cancel)
            return {'state':result['state']}
        except Exception:
            return {'state':'probe_error'}

    retryable = {'ready','missing','inaccessible','probe_timeout'}
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='MB-marker') as executor:
        while True:
            if cancel is not None and cancel.is_set():
                return snapshot('cancelled')
            if time.monotonic() >= deadline:
                return snapshot('timeout')
            # Every round submits all markers, even the ones that were ready.
            futures = {executor.submit(one, i):i for i in range(total)}
            for future in as_completed(futures):
                i = futures[future]
                result = future.result()
                latest[i] = {'path':markers[i]['path'], 'state':result['state']}
            if cancel is not None and cancel.is_set():
                return snapshot('cancelled')
            if all(r['state'] == 'ready' for r in latest) and time.monotonic() < deadline:
                return snapshot('ready')
            if not wait or any(r['state'] not in retryable for r in latest):
                return snapshot('not_ready')
            if time.monotonic() >= deadline:
                return snapshot('timeout')
            if on_update is not None:
                on_update(snapshot('waiting'))
            delay = min(interval, max(0, deadline - time.monotonic()))
            if cancel is not None:
                if cancel.wait(delay):
                    return snapshot('cancelled')
            else:
                time.sleep(delay)


if __name__ == '__main__' and sys.argv[1:] == ['--worker']:
    try:
        args = json.load(sys.stdin)
        print(json.dumps(file_action(args['action'], args['path'], args.get('expected', ''))))
    except Exception:
        print('{"state":"probe_error"}')
