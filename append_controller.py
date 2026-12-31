"""Test 137: Verlustfreies Zusammenfügen nach Unterordnern mit mkvmerge."""
from __future__ import annotations
from app_paths import DATA_ROOT
from log_text import log_message, display_message
import re
import subprocess
from datetime import datetime
from pathlib import Path
from log_manager import debug_logging_enabled, append_log_line
from tool_manager import get_tool

VIDEO_EXT = {'.mkv', '.mk3d', '.mp4', '.m4v', '.mov', '.avi', '.ts', '.m2ts', '.mpg', '.mpeg', '.webm', '.wmv', '.vob'}

def natural_key(path):
    return [int(part) if part.isdigit() else part.casefold() for part in re.split(r'(\d+)', path.name)]

def run_append_batch(settings, notify=lambda *a: None, stop_requested=lambda: False, immediate_requested=lambda: False):
    source = Path(settings['source']).expanduser().resolve()
    target = Path(settings['target']).expanduser().resolve()
    if not source.is_dir() or not target.is_dir():
        raise ValueError(log_message('Source and target folders must exist'))
    if source == target or source in target.parents or target in source.parents:
        raise ValueError(log_message('Source and target folders must not be nested'))
    mkvmerge = get_tool('mkvmerge')
    groups = sorted((d for d in source.iterdir() if d.is_dir()), key=natural_key)
    if not groups:
        raise ValueError(log_message('No subfolders with join jobs found'))
    debug = debug_logging_enabled()
    logdir = (DATA_ROOT / 'Log')
    logdir.mkdir(parents=True, exist_ok=True)
    logfile = logdir / ('append_batch_' + datetime.now().strftime('%Y-%m-%d_%H-%M-%S_%f') + '.log')
    result = {'processed': 0, 'skipped': 0, 'failed': 0, 'log_file': str(logfile)}
    def report(message, index=0):
        append_log_line(logfile, message, debug)
        notify('log', display_message(message), index, len(groups))
    report(log_message('Join videos: {v0} subfolders; Source={v1}; Target={v2}; Logging={v3}').format(v0=len(groups), v1=source, v2=target, v3="DEBUG" if debug else "NORMAL"))
    for index, group in enumerate(groups, 1):
        if stop_requested() or immediate_requested():
            result['aborted'] = True
            break
        notify('file', group.name, index, len(groups))
        inputs = sorted((f for f in group.iterdir() if f.is_file() and f.suffix.lower() in VIDEO_EXT), key=natural_key)
        output = target / (group.name + '.mkv')
        if output.exists():
            result['skipped'] += 1
            report(log_message('Skipped (target file exists): {v0}').format(v0=output), index)
            continue
        if len(inputs) < 2:
            result['skipped'] += 1
            report(log_message('Skipped (fewer than two supported video files): {v0}').format(v0=group), index)
            continue
        report(log_message('Joining: {v0}: ').format(v0=group.name) + ' + '.join(f.name for f in inputs), index)
        # Write only to a unique temporary target; never overwrite existing outputs.
        partial = target / ('.' + group.name + '.append-' + datetime.now().strftime('%H%M%S%f') + '.partial.mkv')
        args = [mkvmerge, '--gui-mode', '--output', str(partial), str(inputs[0])]
        for part in inputs[1:]:
            args.extend(['+', str(part)])
        proc = None
        try:
            proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, text=True, encoding='utf-8', errors='replace',
                                    bufsize=1)
            for line in proc.stdout:
                line = line.strip()
                if immediate_requested():
                    proc.kill()
                    break
                match = re.search(r'(?:#GUI#progress\s+|Progress:\s*)(\d+)%', line)
                if match:
                    notify('progress', {'percent': int(match.group(1))}, index, len(groups))
                elif line and not line.startswith('#GUI#progress'):
                    report('mkvmerge: ' + line, index)
            rc = proc.wait()
            if immediate_requested():
                result['aborted'] = True
                report(log_message('Immediate stop: ') + group.name, index)
                break
            # mkvmerge 1 = warning (successful file), 2 = error.
            if rc not in (0, 1) or not partial.is_file() or partial.stat().st_size == 0:
                raise RuntimeError(log_message('mkvmerge failed (exit code {v0})').format(v0=rc))
            if output.exists():
                raise FileExistsError(log_message('Target file created during processing: {v0}').format(v0=output))
            partial.rename(output)
            result['processed'] += 1
            notify('progress', {'percent': 100}, index, len(groups))
            report(log_message('WARNING: {path}' if rc == 1 else 'Success: {path}').format(path=output), index)
        except Exception as exc:
            result['failed'] += 1
            report(log_message('ERROR: {v0}: {v1}').format(v0=group.name, v1=exc), index)
        finally:
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait()
            # Only the temporary output of this run may be removed.
            try:
                partial.unlink(missing_ok=True)
            except OSError as exc:
                report(log_message('WARNING: could not delete temporary output file: {v0}: {v1}').format(v0=partial, v1=exc), index)
    report(log_message('End: processed={v0}, skipped={v1}, errors={v2}').format(v0=result['processed'], v1=result['skipped'], v2=result['failed']))
    return result
