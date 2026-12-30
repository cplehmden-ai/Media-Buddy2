"""Test84: fail-closed HEVC HDR metadata reinjection for staged Matroska recodes.

The source is read only. All temporary files are held in a private directory.
Only call this after a normal video+audio+subtitle MKV has been staged.
"""
from __future__ import annotations
import hashlib
import math
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from contextlib import contextmanager
from contextvars import ContextVar
from ffmpeg_manager import FFmpegCancelled, _cancel_event

_context = ContextVar("hdr_context", default=(None, None, None))

@contextmanager
def hdr_callbacks(progress=None, log=None):
    token = _context.set((progress, log, None))
    try:
        yield
    finally:
        _context.reset(token)

def _log(message, **kwargs):
    print(message, **kwargs)
    callback = _context.get()[1]
    if callback:
        callback(message)

def set_hdr_duration(duration):
    progress, log, _old = _context.get()
    _context.set((progress, log, duration))

def check_cancel():
    event = _cancel_event()
    if event is not None and event.is_set():
        raise FFmpegCancelled("HDR processing cancelled by user")

def _capture(cmd, *, timeout=None, stage=None):
    """Poll even silent tools; always reap before temporary directory cleanup."""
    check_cancel()
    cmd = [str(v) for v in cmd]
    name = Path(cmd[0]).stem.lower()
    if stage is None:
        if name == "ffmpeg":
            stage = "HDR: Extracting HEVC stream"
        elif name == "ffprobe":
            stage = "HDR: Scanning video packets" if "-show_packets" in cmd else "HDR: Verifying metadata"
        elif name == "mkvmerge":
            stage = "HDR: Muxing video"
        elif "extract-rpu" in cmd:
            stage = "HDR: Extracting and converting Dolby Vision RPU" if "-m" in cmd else "HDR: Extracting Dolby Vision RPU"
        elif "inject-rpu" in cmd:
            stage = "HDR: Injecting Dolby Vision RPU"
        elif "extract" in cmd:
            stage = "HDR: Extracting HDR10+ metadata"
        elif "inject" in cmd:
            stage = "HDR: Injecting HDR10+ metadata"
        else:
            stage = "HDR: Verifying metadata"
    callback, _log_callback, duration = _context.get()
    # FFmpeg progress is separate from its media output; extraction has no JSON parser.
    if name == "ffmpeg" and callback and duration:
        cmd[1:1] = ['-nostats', '-progress', 'pipe:1']
    start = time.monotonic()
    last = -1.0
    percent = None
    frames = 0
    last_frame_report = 0.0
    _log(f"[HDR stage] {stage}", flush=True)
    # Separate file handles avoid blocking reads and Windows pipe-reader timeouts.
    with tempfile.TemporaryDirectory(prefix='mb-hdr-progress-') as scratch:
        capture = Path(scratch)/'output.txt'
        diagnostics = Path(scratch)/'stderr.txt'
        with capture.open('wb') as writer, capture.open('rb') as reader, diagnostics.open('wb') as err:
            with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=writer,
                                  stderr=err if name=='ffprobe' else subprocess.STDOUT) as proc:
                try:
                    while True:
                        check_cancel()
                        elapsed = time.monotonic()-start
                        chunk = reader.read().decode('utf-8', errors='replace')
                        if name == 'ffmpeg' and duration:
                            matches = re.findall(r'out_time_us=(\d+)', chunk)
                            if matches:
                                percent = min(100., 100*int(matches[-1])/1e6/duration)
                        elif name == 'mkvmerge':
                            matches = re.findall(r'Progress:\s*(\d+)%', chunk)
                            if matches:
                                percent = min(100., float(matches[-1]))
                        elif '-show_frames' in cmd:
                            frames += chunk.count('"best_effort_timestamp_time"')
                            if elapsed-last_frame_report >= 10:
                                _log(f"[HDR 222] {frames} frames, {frames/max(elapsed, .001):.1f} fps, elapsed={elapsed:.0f} s", flush=True)
                                last_frame_report = elapsed
                        if callback and elapsed-last >= 1:
                            callback(dict(phase='hdr', hdr_stage=stage, hdr_elapsed=elapsed,
                                          percent=percent, hdr_remaining=(elapsed*(100-percent)/percent if percent else None)))
                            last = elapsed
                        if timeout is not None and elapsed >= timeout:
                            raise subprocess.TimeoutExpired(cmd, timeout)
                        if proc.poll() is not None:
                            break
                        time.sleep(.25)
                    check_cancel()
                    reader.seek(0)
                    output = reader.read().decode('utf-8', errors='replace')
                    errors = diagnostics.read_text(encoding='utf-8',errors='replace') if name=='ffprobe' else ''
                    return subprocess.CompletedProcess(cmd, proc.returncode, output, errors)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait()

class HDRPipelineError(RuntimeError): pass

def _tool(root: Path, name: str) -> str:
    from tool_manager import get_tool
    try:
        return get_tool(name)
    except FileNotFoundError as exc:
        raise HDRPipelineError(str(exc)) from exc

def _run(*cmd):
    start=time.perf_counter()
    p=_capture(cmd)
    duration=time.perf_counter()-start
    name=Path(str(cmd[0])).stem.lower()
    action=next((str(v) for v in cmd[1:] if str(v) in ('extract-rpu','inject-rpu','extract','inject')), '')
    _log(f'[HDR timing] {name} {action}: {duration:.2f} s (exit={p.returncode})', flush=True)
    if name=='mkvmerge' and p.returncode==1:
        _log('[HDR WARNING] mkvmerge completed with warnings; output will be independently verified: '+p.stdout[-2000:],flush=True)
        return p.stdout
    if p.returncode: raise HDRPipelineError('Command failed ('+str(p.returncode)+'): '+subprocess.list2cmdline([str(v) for v in cmd])+'\n'+(p.stderr or p.stdout)[-3000:])
    if name=='ffprobe' and p.stderr and p.stderr.strip():
        raise HDRPipelineError('ffprobe reported errors: '+p.stderr[-3000:])
    return p.stdout

def _hash(p):
    h=hashlib.sha256()
    with open(p,'rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''):
            check_cancel()
            h.update(block)
    return h.hexdigest()

def _rpu_first_difference(a: Path, b: Path) -> str:
    """Binary diagnostic only: never treat matching length as RPU equivalence."""
    offset = 0
    with a.open('rb') as left, b.open('rb') as right:
        while True:
            x, y = left.read(65536), right.read(65536)
            for i, (vx, vy) in enumerate(zip(x, y)):
                if vx != vy:
                    return f'first_byte_offset={offset+i}, expected=0x{vx:02x}, actual=0x{vy:02x}'
            if len(x) != len(y):
                return f'first_length_difference_offset={offset+min(len(x),len(y))}'
            if not x:
                return 'binary_identical'
            offset += len(x)


def _rpu_summary(root: Path, path: Path, label: str) -> None:
    """Best-effort diagnosis; summary output must not weaken fail-closed checks."""
    try:
        tool = _tool(root, 'dovi_tool')
        proc = _capture([tool, 'info', '-s', '-i', str(path)], timeout=45)
        if proc.returncode == 0:
            _log(f'[HDR diagnostic] {label} summary:\n{proc.stdout.strip()[-1800:]}', flush=True)
        else:
            _log(f'[HDR diagnostic] {label} summary unavailable (exit={proc.returncode})', flush=True)
    except (OSError, subprocess.TimeoutExpired) as exc:
        _log(f'[HDR diagnostic] {label} summary unavailable: {exc}', flush=True)


def _rpu_frame_count(root: Path, rpu: Path) -> int:
    """Count entries using dovi_tool's parsed RPU summary, not file size."""
    out = _run(_tool(root, 'dovi_tool'), 'info', '-s', '-i', rpu)
    match = re.search(r'(?m)^\s*Frames:\s*(\d+)\s*$', out)
    if not match:
        raise HDRPipelineError('Cannot establish source Dolby Vision RPU count; refusing unverified P7 conversion')
    return int(match.group(1))


def _preflight_p7_alignment(info: dict, ffprobe: Path, root: Path) -> None:
    """Check source decoded frames against converted P7 RPU *before* encoding.

    Never synthesize or duplicate metadata for unmatched pictures. The result
    also caches the expensive source PTS scan for the final verification.
    """
    rpu_count = _rpu_frame_count(root, info['rpu'])
    info['timing_warnings']=[]
    pts, method = _timestamps_fast_or_decode(ffprobe, info['input_path'], 'P7 source',
        expected_count=rpu_count, duplicate_policy='repair', warnings=info['timing_warnings'])
    info['source_pts_method'] = method
    info['source_pts'] = pts
    info['source_rpu_count'] = rpu_count
    delta = len(pts) - rpu_count
    _log(f'[HDR preflight] P7 source timing entries={len(pts)}, converted RPU entries={rpu_count}, delta={delta:+d}', flush=True)
    if len(pts) > 1:
        min_step = min(b - a for a, b in zip(pts, pts[1:]))
        _log(f'[HDR P7 timing] Source minimum PTS interval={min_step*1000:.3f} ms; '
             f'first={pts[0]:.6f} s; last={pts[-1]:.6f} s', flush=True)
    if delta:
        # A small numeric difference is not sufficient: require an isolated
        # suffix gap in the source HEVC NAL order (95H analysis).
        try:
            from test95h_dv_injection import nal_summary
        except ImportError as exc:
            raise HDRPipelineError("P7 suffix mismatch: NAL verification helper unavailable; refusing conversion") from exc
        structure = nal_summary(info['source_hevc'])
        missing = structure['zeros']
        intervals = [b-a for a,b in zip(pts,pts[1:])]
        fps = 1.0 / sorted(intervals)[len(intervals)//2]
        limit = max(1, int(0.25 * fps + 1e-8))
        suffix = bool(missing) and missing == list(range(missing[0],missing[-1]+1)) and missing[-1] >= len(pts)-4
        accepted = (0 < delta <= limit and len(missing) == delta and suffix
                    and structure['pictures'] == len(pts) and structure['rpus'] == rpu_count
                    and not structure['multiple'])
        _log(f'[HDR preflight 95J] missing_NAL_order={missing}, tolerance_frames={limit}, '
              f'tolerance_seconds=0.25, suffix={suffix}, accepted={accepted}', flush=True)
        if not accepted:
            raise HDRPipelineError(f'P7 RPU/frame mismatch: frames={len(pts)}, RPU={rpu_count}, '
                                   f'missing={missing}; not eligible for 95J suffix tolerance')
        info['rpu_tolerance_95j'] = {'missing':missing, 'frames':delta, 'limit':limit,
                                     'seconds':delta/fps}
        _log('[HDR WARNING] Experimental 95J suffix-RPU tolerance accepted; '
              'dovi_tool may fill missing RPU entries. Output will be checked.', flush=True)


def _scene(p):
    data=json.loads(Path(p).read_text(encoding='utf-8'))
    scene=data.get('SceneInfo')
    if not isinstance(scene,list): raise HDRPipelineError('Invalid HDR10+ JSON')
    return scene

def inspect(source: Path, video: dict, ffmpeg: Path, ffprobe: Path, root: Path, work: Path, *, convert_p7: bool = False) -> dict:
    """Extract full source HEVC once; probe optional HDR10+ and Dolby Vision."""
    transfer=video.get('color_transfer') or ''
    side=video.get('side_data_list') or []
    dv_entries=[s for s in side if 'DOVI' in str(s.get('side_data_type','')).upper()]
    dv=bool(dv_entries)
    if dv:
        for entry in dv_entries:
            profile=entry.get('dv_profile')
            compat=entry.get('dv_bl_signal_compatibility_id')
            if profile is not None and int(profile)!=8 and not (convert_p7 and int(profile)==7):
                raise HDRPipelineError(f'Dolby Vision profile {profile} unsupported for re-encoding (only P8.1/P8.4)')
            if compat is not None and int(compat) not in (1,4) and not (convert_p7 and int(compat)==6):
                raise HDRPipelineError(f'Dolby Vision compatibility ID {compat} unsupported (only P8.1/P8.4)')
    if dv and any(int(e.get('dv_bl_signal_compatibility_id', -1)) == 4 for e in dv_entries) and transfer != 'arib-std-b67':
        raise HDRPipelineError('DV P8.4 requires HLG transfer signaling; refusing to convert unknown base')
    if transfer == 'arib-std-b67': kind='HLG'
    elif transfer == 'smpte2084': kind='HDR10'
    else: kind='SDR'
    info={'format':kind,'dolby_vision':dv,'hdr10plus':False,'source_hevc':None,'rpu':None,'hdr_json':None,'input_path':source, 'convert_p7':convert_p7}
    if kind!='HDR10' and not dv: return info
    hevc=work/'original.hevc'
    _run(ffmpeg,'-hide_banner','-loglevel','error','-nostdin','-y','-i',source,'-map','0:v:0','-c:v','copy','-bsf:v','hevc_mp4toannexb','-f','hevc',hevc)
    info['source_hevc']=hevc
    if dv:
        dovi=_tool(root,'dovi_tool')
        rpu=work/'original_rpu.bin'
        _run(dovi,*(['-m','2'] if convert_p7 else []),'extract-rpu','-i',hevc,'-o',rpu)
        if not rpu.is_file() or not rpu.stat().st_size: raise HDRPipelineError('Dolby Vision RPU extraction empty')
        info['rpu']=rpu
        if convert_p7:
            _preflight_p7_alignment(info, ffprobe, root)
    # Probe HDR10+ only for PQ HDR10 (including DV P8.1). P8.4 has an HLG base.
    if kind=='HDR10':
        hdrtool=_tool(root,'hdr10plus_tool')
        hdr=work/'original_hdr10plus.json'
        proc=_capture([hdrtool,'extract',str(hevc),'-o',str(hdr)])
        if proc.returncode==0 and hdr.is_file() and hdr.stat().st_size:
            scene=_scene(hdr)
            if scene:
                info['hdr10plus']=True;info['hdr_json']=hdr
                _log(f'[HDR preflight] HDR10+ entries={len(scene)}',flush=True)
        else:
            _log(f'[HDR preflight] No HDR10+ metadata extracted (exit={proc.returncode}): {proc.stdout[-600:]}',flush=True)
    return info


def _frame_timestamps(ffprobe, path: Path) -> list[float]:
    """Decoded presentation timestamps, in display order (seconds)."""
    # Frame timestamps only; do not dump huge per-frame Dolby Vision side data.
    threads = min(16, max(1, os.cpu_count() or 1))
    cmd = [str(v) for v in (ffprobe, '-v', 'error', '-threads', threads,
                           '-select_streams', 'v:0', '-show_frames', '-show_entries',
                           'frame=best_effort_timestamp_time:frame_side_data_list=', '-of', 'json', path)]
    start = time.perf_counter()
    _log(f'[HDR 222] Frame scan started: {path.name}, decoder threads={threads}', flush=True)
    proc = _capture(cmd, stage="HDR: Decoding video frames")
    output = proc.stdout
    if proc.returncode or (proc.stderr and proc.stderr.strip()):
        raise HDRPipelineError(f'Frame scan failed ({proc.returncode}): {(proc.stderr or output)[-3000:]}')
    _log(f'[HDR 222] Frame scan finished: {path.name}, {time.perf_counter()-start:.2f} s', flush=True)
    try:
        data = json.loads(output)
    except ValueError as exc:
        raise HDRPipelineError(f'Frame scan returned invalid JSON: {path.name}: {output[-1000:]}') from exc
    frames = data.get('frames', [])
    values = []
    for index, frame in enumerate(frames):
        ts = frame.get('best_effort_timestamp_time')
        try:
            value = float(ts)
        except (TypeError, ValueError):
            raise HDRPipelineError(f'Missing/invalid frame PTS: {path.name}; '
                                   f'frame={index+1}/{len(frames)}; value={ts!r}') from None
        if not math.isfinite(value):
            raise HDRPipelineError(f'Nonfinite frame PTS: {path.name}; frame={index+1}/{len(frames)}')
        values.append(value)
    _validate_pts(values, path, 'frame')
    return values

def _validate_pts(values: list[float], path: Path, label: str) -> None:
    """Strictly increasing presentation times; report the actual first fault."""
    if not values:
        raise HDRPipelineError(f'No {label} PTS: {path.name}')
    faults = [(i, a, b) for i, (a, b) in enumerate(zip(values, values[1:]), 1) if b <= a]
    if faults:
        index, before, after = faults[0]
        raise HDRPipelineError(
            f'Invalid/nonmonotonic {label} PTS: {path.name}; entries={len(values)}; '
            f'non-increasing pairs={len(faults)}; first pair={index}/{index+1}; '
            f'PTS={before:.6f}/{after:.6f} s')


def _packet_timestamps(ffprobe, path: Path, *, strict=True) -> list[float]:
    """Fast path: presentation timestamps from video packets, without decoding.

    Matroska/HEVC normally carries one access unit per packet. Reject
    missing/duplicate timestamps and leave full decoded-frame probing as fallback.
    Sorting gives presentation order, independent of B-frame packet order.
    """
    data = json.loads(_run(ffprobe, '-v', 'error', '-select_streams', 'v:0',
                           '-show_packets', '-show_entries',
                           'packet=pts_time', '-of', 'json', path))
    packets = data.get('packets', [])
    if not packets:
        raise HDRPipelineError('No video packets returned')
    values = []
    for packet in packets:
        ts = packet.get('pts_time')
        if ts is None or ts == 'N/A':
            raise HDRPipelineError('Video packet without PTS')
        value = float(ts)
        if not math.isfinite(value):
            raise HDRPipelineError("Nonfinite packet PTS")
        values.append(value)
    values.sort()
    if strict:_validate_pts(values, path, 'packet')
    return values


# A local 20 ms correction is smaller than one ordinary 24 fps picture interval.
# This is a timing tolerance, not permission to add/drop frames or change RPUs.
MAX_LOCAL_PTS_SHIFT_MS=20.0


def duplicate_pts_groups(values):
    """Report each group and the available surrounding time, even on failure."""
    groups=[]
    i=0
    while i<len(values)-1:
        if values[i+1]!=values[i]:
            i+=1
            continue
        j=i+1
        while j+1<len(values) and values[j+1]==values[i]:j+=1
        groups.append({'first_frame':i+1,'last_frame':j+1,'timestamp':values[i],
                       'previous_gap_ms':round((values[i]-values[i-1])*1000,3) if i else None,
                       'next_gap_ms':round((values[j+1]-values[j])*1000,3) if j+1<len(values) else None})
        i=j+1
    return groups


def _separate_close_pts(values, max_shift_ms):
    """Bounded fallback if a tied group cannot fit between fixed neighbours.

    Use integer microseconds and preserve the original first/last PTS. Impose
    1 ms for ties, and do not demand greater separation than an existing
    positive interval. Move neighbouring pictures only when strictly necessary.
    """
    us=[round(t*1_000_000) for t in values]
    bound=round(max_shift_ms*1000)
    steps=[min(1000,b-a) if b>a else 1000 for a,b in zip(us,us[1:])]
    latest=[0]*len(us)
    latest[-1]=us[-1]
    for i in range(len(us)-2,-1,-1):
        latest[i]=min(us[i]+bound,latest[i+1]-steps[i])
        if latest[i]<us[i]-bound:
            raise HDRPipelineError(f'Cannot separate nearby PTS within {max_shift_ms:g} ms at frame {i+1}')
    if latest[0]<us[0]:
        raise HDRPipelineError('Cannot separate PTS without changing the first timestamp')
    corrected=[us[0]]
    for i in range(1,len(us)):
        chosen=max(min(us[i],latest[i]),corrected[-1]+steps[i-1])
        if chosen>latest[i] or abs(chosen-us[i])>bound:
            raise HDRPipelineError(f'Cannot separate nearby PTS within {max_shift_ms:g} ms at frame {i+1}')
        corrected.append(chosen)
    if corrected[-1]!=us[-1]:
        raise HDRPipelineError('Cannot separate PTS without changing the last timestamp')
    return [original if new==old else new/1_000_000 for original,old,new in zip(values,us,corrected)]


def repair_duplicate_pts(values, *, expected_count):
    """Bounded local separation of sparse tied display timestamps.

    Preserve picture count, first/last PTS and unrelated PTS. Split *any*
    group that fits the timing tolerance; group length alone is not a fault.
    If squeezed between neighbours, permit a minimal local spillover.
    Requires an independent expected picture/RPU count in the real pipeline.
    """
    if expected_count is None or len(values)!=expected_count or not values:
        raise HDRPipelineError('Duplicate PTS repair requires matching picture/metadata counts')
    if any(not math.isfinite(t) for t in values) or any(b<a for a,b in zip(values,values[1:])):
        raise HDRPipelineError('Invalid or decreasing PTS; not eligible for local duplicate repair')
    groups=duplicate_pts_groups(values)
    ties=sum(g['last_frame']-g['first_frame'] for g in groups)
    if not ties:return list(values), {'pairs':0,'groups':0,'max_shift_ms':0.0,'locations':[],'adjustments':[]}
    limit=max(2,min(1000,len(values)//1000))
    if ties>limit or values[0]==values[-1]:
        raise HDRPipelineError(f'Too many duplicate PTS for local repair: {ties} (limit {limit})')
    repaired=list(values)
    epsilon=1e-8
    for group in groups:
        i,j=group['first_frame']-1,group['last_frame']-1
        n=j-i+1
        t=values[i]
        # Centre longer groups to minimize the maximum local shift; for
        # two tied frames prefer moving the later one forward by 1 ms.
        options=sorted(range(n),key=lambda before:(max(before,n-1-before),before))
        for before in options:
            if max(before,n-1-before)>MAX_LOCAL_PTS_SHIFT_MS:continue
            trial=[t+(k-before)*.001 for k in range(n)]
            if i==0 and before!=0:continue
            if j==len(values)-1 and before!=n-1:continue
            if i and trial[0]-repaired[i-1]<.001-epsilon:continue
            if j+1<len(values) and values[j+1]-trial[-1]<.001-epsilon:continue
            repaired[i:j+1]=trial
            break
        else:
            # Try bounded adjustment of the immediate surroundings too.
            repaired=_separate_close_pts(values,MAX_LOCAL_PTS_SHIFT_MS)
            break
    _validate_pts(repaired,Path('corrected timeline'),'frame')
    grouped=set()
    details=[]
    for group in groups:
        i,j=group['first_frame']-1,group['last_frame']-1
        grouped.update(range(i,j+1))
        details.append({**group,'corrected_ms':[round((repaired[k]-values[k])*1000,3) for k in range(i,j+1)]})
    adjustments=[{'frame':i+1,'shift_ms':round((b-a)*1000,6)}
                 for i,(a,b) in enumerate(zip(values,repaired)) if abs(a-b)>1e-9]
    neighbors=sum(a['frame']-1 not in grouped for a in adjustments)
    max_shift=max((abs(a['shift_ms']) for a in adjustments),default=0.0)
    if max_shift>MAX_LOCAL_PTS_SHIFT_MS+1e-6 or neighbors>max(8,4*ties):
        raise HDRPipelineError('Duplicate PTS repair would require excessive timing changes')
    return repaired,{'pairs':ties,'groups':len(details),'max_shift_ms':round(max_shift,3),
                     'locations':details,'adjustments':adjustments,
                     'neighboring_frames_adjusted':neighbors}


def _timestamps_fast_or_decode(ffprobe, path: Path, label: str, expected_count: int | None = None,
                               *, duplicate_policy=None, warnings=None, allow_count_mismatch=False) -> tuple[list[float], str]:
    """Fast count-checked packet path; bounded duplicate tolerance only when requested."""
    try:
        _log(f"[HDR 223] {label}: packet scan started", flush=True)
        pts = _packet_timestamps(ffprobe, path, strict=False)
        if expected_count is not None and len(pts) != expected_count:
            if allow_count_mismatch:
                _log(f'[HDR WARNING] {label}: {len(pts)} packets instead of {expected_count}; using completed encode for best-effort HDR finishing, without another full decode.',flush=True)
                return pts,'packet-count-warning'
            raise HDRPipelineError(f"Packet count {len(pts)} differs from expected {expected_count}")
        if any(b<=a for a,b in zip(pts,pts[1:])):
            if duplicate_policy not in ('repair','keep'):
                _validate_pts(pts,path,'packet')
            if duplicate_policy=='repair':
                corrected,detail=repair_duplicate_pts(pts,expected_count=expected_count)
                message=f"locally corrected; maximum local correction={detail['max_shift_ms']:.3f} ms"
            else:
                # The staged and rebuilt timeline is measured, not changed.
                # It need not itself qualify for a second local repair, since
                # we restore the source timeline and independently check it.
                groups=duplicate_pts_groups(pts)
                pairs=sum(group['last_frame']-group['first_frame'] for group in groups)
                if expected_count is None or pairs>max(2,min(1000,len(pts)//1000)) or pts[0]==pts[-1]:
                    raise HDRPipelineError('Too many duplicate PTS for independent packet timing verification')
                detail={'pairs':pairs,'groups':len(groups),'locations':groups}
                corrected=pts
                message='accepted for independent timeline verification'
            note={'stage':label,'action':duplicate_policy,**detail}
            if warnings is not None:warnings.append(note)
            _log(f"[HDR WARNING] {label}: {detail['pairs']} duplicate PTS pairs in {len(pts)} packets; "
                 f"{message}; first={detail['locations'][0]}",flush=True)
            if duplicate_policy=='repair':
                for group in detail['locations']:
                    _log(f'[HDR PTS correction] {group}',flush=True)
                grouped_frames={i for group in detail['locations']
                                for i in range(group['first_frame'],group['last_frame']+1)}
                for adj in detail['adjustments']:
                    if adj['frame'] not in grouped_frames:
                        _log(f'[HDR PTS correction] Neighbour: {adj}',flush=True)
            return (corrected,'packet-repaired') if duplicate_policy=='repair' else (pts,'packet-warning')
        _log(f'[HDR 223] {label}: fast packet PTS, entries={len(pts)}', flush=True)
        return pts, 'packet'
    except (HDRPipelineError, ValueError, KeyError, TypeError) as exc:
        _log(f'[HDR 223] {label}: packet scan unsuitable ({exc}); decoding frames', flush=True)
        return _frame_timestamps(ffprobe, path), 'decoded'


def _timestamps_v2(path: Path, timestamps: list[float]) -> None:
    # mkvmerge timestamps v2 are millisecond timestamps, decimals supported.
    zero = timestamps[0]
    path.write_text('# timestamp format v2\n' + ''.join(
        f'{(t-zero)*1000:.6f}\n' for t in timestamps), encoding='ascii')

def _hdr_warning(warnings,stage,message):
    warnings.append({'stage':stage,'action':'review_required','message':str(message)})
    _log(f'[HDR WARNING] {stage}: {message}',flush=True)


def _require_output(path):
    if not path.is_file() or path.stat().st_size==0:
        raise HDRPipelineError(f'Tool did not produce a nonempty output: {path.name}')


def _inject_all_metadata(encoded,info,root,work,warnings):
    """Try both metadata types independently. Never use a partial tool output."""
    current=encoded
    failures=[]
    jobs=[]
    if info.get('dolby_vision'):
        jobs.append(('Dolby Vision','dovi_tool','inject-rpu',info.get('rpu'),'--rpu-in',work/'with_dv.hevc'))
    if info.get('hdr10plus'):
        jobs.append(('HDR10+','hdr10plus_tool','inject',info.get('hdr_json'),'-j',work/'with_hdr10plus.hevc'))
    for label,tool,command,metadata,flag,target in jobs:
        try:
            if metadata is None or not Path(metadata).is_file():
                raise HDRPipelineError('Original metadata is unavailable')
            target.unlink(missing_ok=True)
            _run(_tool(root,tool),command,'-i',current,flag,metadata,'-o',target)
            _require_output(target)
        except FFmpegCancelled:
            raise
        except (HDRPipelineError,OSError,ValueError,TypeError) as exc:
            failures.append(label)
            _hdr_warning(warnings,label+' injection',f'{exc}; trying any remaining HDR metadata.')
        else:
            current=target
            _log(f'[HDR] {label} injection completed.',flush=True)
    return current,failures


def finish_hdr_best_effort(staged_mkv,info,ffmpeg,ffprobe,root,work, *,
                           encoded=None,staged_pts=None,source_count=None,reason=None):
    """Finish an already encoded video with original metadata, despite a timing/count warning.

    Preserve the staged timeline, NOT a mismatching source timestamp list.
    Use the tools' own injection behavior; do not claim correct frame/RPU
    association or invent missing pictures. Return a mux candidate and report.
    The caller may publish only when all requested metadata is confirmed present.
    """
    staged_mkv=Path(staged_mkv)
    warnings=info.setdefault('timing_warnings',[])
    _hdr_warning(warnings,'best-effort finishing',reason or 'Manual recovery requested; original frame-to-metadata alignment is unverified.')
    if encoded is None:
        encoded=work/'encoded.hevc'
        _run(ffmpeg,'-hide_banner','-loglevel','error','-nostdin','-y','-i',staged_mkv,'-map','0:v:0','-c:v','copy','-bsf:v','hevc_mp4toannexb','-f','hevc',encoded)
        _require_output(encoded)
    if staged_pts is None:
        try:
            staged_pts=_packet_timestamps(ffprobe,staged_mkv,strict=False)
        except FFmpegCancelled:
            raise
        except (HDRPipelineError,OSError,ValueError,TypeError,KeyError) as exc:
            # Frame decoding is a fallback only for missing packet timestamps,
            # never merely because the source and encoder counts differ.
            _hdr_warning(warnings,'staged packet timing',str(exc))
            try:
                staged_pts=_frame_timestamps(ffprobe,staged_mkv)
            except FFmpegCancelled:
                raise
            except (HDRPipelineError,OSError,ValueError,TypeError,KeyError) as frame_exc:
                _hdr_warning(warnings,'staged frame timing',str(frame_exc))
                staged_pts=None
    staged_count=len(staged_pts) if staged_pts is not None else None
    target_pts=staged_pts
    timing_args=[]
    if staged_pts:
        try:
            target_pts,detail=repair_duplicate_pts(staged_pts,expected_count=staged_count)
            if detail['pairs']:
                _hdr_warning(warnings,'staged timing',f"{detail['pairs']} duplicate pairs locally separated; maximum shift {detail['max_shift_ms']:.3f} ms.")
        except HDRPipelineError as exc:
            _hdr_warning(warnings,'staged timing',f'{exc}; retaining existing timestamps rather than making large changes.')
        timestamps_file=work/'video_timestamps.txt'
        _timestamps_v2(timestamps_file,target_pts)
        timing_args=['--timestamps',f'0:{timestamps_file}']
    else:
        _hdr_warning(warnings,'mux timing','No usable timestamps; muxer must infer timing. Manual review required.')
    _log(f'[HDR best effort] Source entries={source_count}; encoded entries={staged_count}; keeping encoded duration/timestamps, not forcing source frame count.',flush=True)
    current,failures=_inject_all_metadata(encoded,info,root,work,warnings)
    rebuilt=work/'rebuilt.mkv'
    _run(_tool(root,'mkvmerge'),'--output',rebuilt,*timing_args,str(current),'--no-video',str(staged_mkv))
    _require_output(rebuilt)
    info['review_candidate']=rebuilt
    # The complete mux now exists, even if a subsequent check fails.
    # Run independent, read-only checks for both formats; no early abort.
    final_count=None
    timing_ok=False
    actual_dv=False
    actual_hdr10plus=False
    rpu_count=None
    hdr10plus_count=None
    profile_ok=not info.get('convert_p7')
    try:
        final_pts=_packet_timestamps(ffprobe,rebuilt,strict=False)
        final_count=len(final_pts)
        if target_pts and final_count==len(target_pts):
            delta=max(abs((a-target_pts[0])-(b-final_pts[0])) for a,b in zip(target_pts,final_pts))
            timing_ok=delta<=0.005000001
            _log(f'[HDR best effort] Final entries={final_count}; max delta against encoded timeline={delta*1000:.3f} ms.',flush=True)
        if not timing_ok:
            _hdr_warning(warnings,'final timing',f'Encoded entries={staged_count}, muxed entries={final_count}; timing could not be fully verified.')
    except FFmpegCancelled:
        raise
    except (HDRPipelineError,OSError,ValueError,TypeError,KeyError) as exc:
        _hdr_warning(warnings,'final timing',str(exc))
    verify_hevc=work/'verify.hevc'
    extracted=False
    try:
        _run(ffmpeg,'-hide_banner','-loglevel','error','-nostdin','-y','-i',rebuilt,'-map','0:v:0','-c:v','copy','-bsf:v','hevc_mp4toannexb','-f','hevc',verify_hevc)
        _require_output(verify_hevc)
        extracted=True
    except FFmpegCancelled:
        raise
    except (HDRPipelineError,OSError,ValueError,TypeError) as exc:
        _hdr_warning(warnings,'final HEVC extraction',str(exc))
    if info.get('dolby_vision') and extracted:
        try:
            got=work/'verify_rpu.bin'
            _run(_tool(root,'dovi_tool'),'extract-rpu','-i',verify_hevc,'-o',got)
            _require_output(got)
            rpu_count=_rpu_frame_count(root,got)
            actual_dv=rpu_count>0
            same_hash=_hash(info['rpu'])==_hash(got)
            _log(f'[HDR best effort] Dolby Vision RPU entries={rpu_count}; original RPU hash match={same_hash}; picture alignment unverified.',flush=True)
            if rpu_count!=final_count or not same_hash:
                _hdr_warning(warnings,'Dolby Vision verification',f'RPU entries={rpu_count}, muxed packets={final_count}; original hash match={same_hash}.')
        except FFmpegCancelled:
            raise
        except (HDRPipelineError,OSError,ValueError,TypeError,KeyError) as exc:
            _hdr_warning(warnings,'Dolby Vision verification',str(exc))
    if info.get('hdr10plus') and extracted:
        try:
            got=work/'verify_hdr10plus.json'
            _run(_tool(root,'hdr10plus_tool'),'extract',verify_hevc,'-o',got)
            scene=_scene(got)
            hdr10plus_count=len(scene)
            actual_hdr10plus=hdr10plus_count>0
            same_metadata=scene==_scene(info['hdr_json'])
            _log(f'[HDR best effort] HDR10+ entries={hdr10plus_count}; original metadata match={same_metadata}; picture alignment unverified.',flush=True)
            if hdr10plus_count!=final_count or not same_metadata:
                _hdr_warning(warnings,'HDR10+ verification',f'Metadata entries={hdr10plus_count}, muxed packets={final_count}; original metadata match={same_metadata}.')
        except FFmpegCancelled:
            raise
        except (HDRPipelineError,OSError,ValueError,TypeError,KeyError) as exc:
            _hdr_warning(warnings,'HDR10+ verification',str(exc))
    if info.get('convert_p7'):
        try:
            probe=json.loads(_run(ffprobe,'-v','error','-select_streams','v:0','-show_entries','stream_side_data=dv_profile,dv_bl_signal_compatibility_id,el_present_flag,rpu_present_flag','-show_streams','-of','json',rebuilt))
            records=[sd for st in probe.get('streams',[]) for sd in st.get('side_data_list',[]) if sd.get('side_data_type')=='DOVI configuration record']
            profile_ok=(len(records)==1 and int(records[0].get('dv_profile',-1))==8 and
                        int(records[0].get('dv_bl_signal_compatibility_id',-1))==1 and
                        int(records[0].get('el_present_flag',-1))==0 and int(records[0].get('rpu_present_flag',-1))==1)
            if not profile_ok:_hdr_warning(warnings,'Dolby Vision signaling',f'Expected P8.1; got {records}')
        except FFmpegCancelled:
            raise
        except (HDRPipelineError,OSError,ValueError,TypeError,KeyError) as exc:
            _hdr_warning(warnings,'Dolby Vision signaling',str(exc))
    complete=((not info.get('dolby_vision') or actual_dv) and
              (not info.get('hdr10plus') or actual_hdr10plus))
    publishable=(complete and not failures and profile_ok and timing_ok and
                 staged_count is not None and final_count==staged_count)
    _log(f'[HDR best effort] Mux finished; requested metadata present={complete}; '
         f'container/timing checks passed={publishable}; exact picture alignment NOT verified. Keep original.',flush=True)
    return rebuilt,{'processed':True,'best_effort':True,'review_required':True,
        'frames':final_count,'source_timing_entries':source_count,'encoded_timing_entries':staged_count,
        'dolby_vision_present':actual_dv,'hdr10plus_present':actual_hdr10plus,
        'rpu_count':rpu_count,'hdr10plus_count':hdr10plus_count,
        'dolby_vision_verified':False,'hdr10plus_verified':False,'timestamps_verified':False,
        'timing_warnings':warnings,'encoded_timeline_verified':timing_ok,
        'converted_p7_to_p81':bool(info.get('convert_p7') and profile_ok and actual_dv),
        'requested_metadata_present':complete,'publishable':publishable,'injection_failures':failures}


def _publish_best_effort(staged_mkv,info,ffmpeg,ffprobe,root,work,**kwargs):
    rebuilt,result=finish_hdr_best_effort(staged_mkv,info,ffmpeg,ffprobe,root,work,**kwargs)
    if not result['publishable']:
        # The mux is COMPLETE, even if a tool refused one metadata stream.
        # The outer engine will retain it and the saved original metadata.
        raise HDRPipelineError('Best-effort HDR mux completed, but requested metadata or picture count could not be confirmed; retaining complete mux for manual review')
    check_cancel()
    os.replace(rebuilt,staged_mkv)
    return result


def restore(staged_mkv: Path, info: dict, ffmpeg: Path, ffprobe: Path, root: Path, work: Path) -> dict:
    """Reinject metadata, mux selected audio/subtitles/chapters from staged MKV, verify final."""
    if not (info['dolby_vision'] or info['hdr10plus']): return {'processed':False}
    if not staged_mkv.suffix.lower()=='.mkv': raise HDRPipelineError('Dynamic HDR reinjection requires MKV')
    encoded=work/'encoded.hevc'
    _run(ffmpeg,'-hide_banner','-loglevel','error','-nostdin','-y','-i',staged_mkv,'-map','0:v:0','-c:v','copy','-bsf:v','hevc_mp4toannexb','-f','hevc',encoded)
    # P7 uses packet timing only when source packet count agrees with RPU count.
    # If source required decoding, keep decoded checks for the entire P7 path.
    source_pts = info.get('source_pts')
    source_count=None
    staged_pts=None
    warnings=info.setdefault('timing_warnings',[])
    try:
        if source_pts is None:
            source_pts, source_method = _timestamps_fast_or_decode(ffprobe, info['input_path'], 'source')
        else:
            source_method = info.get('source_pts_method', 'decoded')
            _log(f'[HDR performance] Reusing {len(source_pts)} preflight source PTS', flush=True)
        source_count = len(source_pts)
        fast_timing = not info.get('convert_p7') or source_method.startswith('packet')
        policy='keep' if info.get('convert_p7') else None
        if fast_timing:
            staged_pts, staged_method = _timestamps_fast_or_decode(ffprobe, staged_mkv, 'staged',
                expected_count=source_count,duplicate_policy=policy,warnings=warnings,
                allow_count_mismatch=True)
        else:
            staged_pts = _frame_timestamps(ffprobe, staged_mkv)
            staged_method = 'decoded'
        if info.get('source_rpu_count') is not None and info['source_rpu_count'] != source_count and not info.get('rpu_tolerance_95j'):
            raise HDRPipelineError('Source RPU count changed since preflight')
        if len(staged_pts) != source_count:
            raise HDRPipelineError(f'Picture/timestamp count differs: source={source_count}, encoded={len(staged_pts)}; exact metadata alignment cannot be guaranteed')
        if info['hdr10plus'] and len(_scene(info['hdr_json'])) != source_count:
            raise HDRPipelineError('HDR10+ source frame mismatch')
    except FFmpegCancelled:
        raise
    except (HDRPipelineError,OSError,ValueError,KeyError,TypeError) as exc:
        return _publish_best_effort(staged_mkv,info,ffmpeg,ffprobe,root,work,
            encoded=encoded,staged_pts=staged_pts,source_count=source_count,reason=str(exc))
    _log(f'[HDR performance] source/staged PTS entries: {source_count}/{len(staged_pts)} '
          f'(source={source_method}, staged={staged_method})', flush=True)
    # A re-encode can alter the timestamps without dropping frames (notably
    # iPhone variable-frame-rate video). Keep the *source* presentation timing
    # for the rebuilt stream rather than inheriting the altered staged timing.
    # RPU injection remains gated on identical frame counts. Note that frame
    # count alone cannot prove identical picture ordering; do not claim that.
    offsets = [((b-staged_pts[0])-(a-source_pts[0])) for a,b in zip(source_pts,staged_pts)]
    max_delta = max(abs(v) for v in offsets)
    first_changed = next((i for i,v in enumerate(offsets) if abs(v)>0.003), None)
    timing_restored = first_changed is not None or source_method=='packet-repaired' or staged_method=='packet-warning'
    if timing_restored:
        _log('HDR timing: staged PTS differs from source; restoring original VFR timestamps. '
              f'frames={source_count}, first_mismatch_frame={first_changed}, '
              f'max_delta_ms={max_delta*1000:.3f}', flush=True)
    timestamps_file = work/'video_timestamps.txt'
    _timestamps_v2(timestamps_file, source_pts)
    current,failures=_inject_all_metadata(encoded,info,root,work,warnings)
    dv=work/'with_dv.hevc'
    mkvmerge=_tool(root,'mkvmerge')
    rebuilt=work/'rebuilt.mkv'
    # Input #1 supplies the existing selected audio/subtitles, attachments and chapters.
    _run(mkvmerge,'--output',rebuilt,'--timestamps',f'0:{timestamps_file}',str(current),'--no-video',str(staged_mkv))
    # Completed mux candidate remains available for manual review on a later
    # verification failure. Never select a partially written mux.
    info['review_candidate']=rebuilt
    if failures:
        raise HDRPipelineError('HDR mux completed after failed metadata injection: '+', '.join(failures))
    verify_hevc=work/'verify.hevc'
    _run(ffmpeg,'-hide_banner','-loglevel','error','-nostdin','-y','-i',rebuilt,'-map','0:v:0','-c:v','copy','-bsf:v','hevc_mp4toannexb','-f','hevc',verify_hevc)
    if fast_timing:
        final_pts, final_method = _timestamps_fast_or_decode(ffprobe, rebuilt, 'rebuilt',
            expected_count=source_count,duplicate_policy=policy,warnings=warnings)
    else:
        final_pts = _frame_timestamps(ffprobe, rebuilt)
        final_method = 'decoded'
    _log(f'[HDR 223] timing methods: source={source_method}, staged={staged_method}, final={final_method}', flush=True)
    if len(final_pts) != source_count: raise HDRPipelineError(f'MKV frame count mismatch: expected={source_count}, actual={len(final_pts)}')
    # mkvmerge timestamps v2 is relative to the first source PTS.
    max_final_delta=max(abs((a-source_pts[0])-(b-final_pts[0])) for a,b in zip(source_pts,final_pts))
    if max_final_delta>0.005000001 and info.get('convert_p7'):
        # A mux that reproduces the original tied timestamps can differ from
        # the locally repaired timeline by more than 5 ms. Only extend the
        # tolerance at the actual corrected locations, not across the movie.
        corrections={a['frame']-1:a['shift_ms']/1000 for note in warnings
                     if note.get('action')=='repair' for a in note.get('adjustments',[])}
        for i,(a,b) in enumerate(zip(source_pts,final_pts)):
            delta=(b-final_pts[0])-(a-source_pts[0])
            repair=corrections.get(i,0.0)
            if abs(delta)>0.005000001 and abs(delta+repair)>0.005000001:
                raise HDRPipelineError(f'MKV timestamps differ from source after HDR reinjection: {max_final_delta*1000:.3f} ms (frame {i+1})')
    elif max_final_delta>0.002000001 and not info.get('convert_p7'):
        raise HDRPipelineError(f'MKV timestamps differ from source after HDR reinjection: {max_final_delta*1000:.3f} ms')
    if max_final_delta>0.002000001 or final_method=='packet-warning':
        warnings.append({'stage':'rebuilt','action':'minor_variation','max_delta_ms':round(max_final_delta*1000,3)})
        _log(f'[HDR WARNING] Rebuilt timing differs slightly (max {max_final_delta*1000:.3f} ms); '
             'retaining encoded output if all HDR metadata checks pass.',flush=True)
    if info['dolby_vision']:
        got=work/'verify_rpu.bin'
        _run(_tool(root,'dovi_tool'),'extract-rpu','-i',verify_hevc,'-o',got)
        expected_hash=_hash(info['rpu'])
        actual_hash=_hash(got)
        if info.get('rpu_tolerance_95j'):
            injected_rpu=work/'diagnostic_injected_rpu.bin'
            _run(_tool(root,'dovi_tool'),'extract-rpu','-i',dv,'-o',injected_rpu)
            # Require exactly one metadata entry per output picture, identical
            # injection and remux results, and unchanged original RPU prefix.
            if (_rpu_frame_count(root,got)!=source_count or
                _rpu_frame_count(root,injected_rpu)!=source_count or
                _hash(injected_rpu)!=actual_hash):
                raise HDRPipelineError('95J: injected/remuxed RPU count or content mismatch')
            original_bytes=info['rpu'].read_bytes()
            actual_bytes=got.read_bytes()
            if not actual_bytes.startswith(original_bytes):
                raise HDRPipelineError('95J: original converted RPU payload is not an exact prefix')
            _log(f'[HDR 95J] Verified {source_count} output RPUs; original {info["source_rpu_count"]} '
                  'RPU entries retained as binary prefix; appended entries validated by count.', flush=True)
        elif actual_hash!=expected_hash:
                _log('[HDR diagnostic] RPU mismatch after mux; checking whether the change happened during injection or muxing.', flush=True)
                injected_rpu=work/'diagnostic_injected_rpu.bin'
                _run(_tool(root,'dovi_tool'),'extract-rpu','-i',dv,'-o',injected_rpu)
                injected_hash=_hash(injected_rpu)
                _log(f'[HDR diagnostic] expected converted RPU: bytes={info["rpu"].stat().st_size}, sha256={expected_hash}',flush=True)
                _log(f'[HDR diagnostic] after injection:      bytes={injected_rpu.stat().st_size}, sha256={injected_hash}',flush=True)
                _log(f'[HDR diagnostic] after mux:            bytes={got.stat().st_size}, sha256={actual_hash}',flush=True)
                _log('[HDR diagnostic] expected vs injected: '+_rpu_first_difference(info['rpu'],injected_rpu), flush=True)
                _log('[HDR diagnostic] injected vs mux: '+_rpu_first_difference(injected_rpu,got), flush=True)
                _rpu_summary(root, info['rpu'], 'expected converted RPU')
                _rpu_summary(root, injected_rpu, 'after injection RPU')
                if injected_hash!=expected_hash:
                    stage='injection or RPU extraction/normalization'
                else:
                    stage='muxing or post-mux extraction'
                raise HDRPipelineError('Dolby Vision RPU differs after mux; first differing stage: '+stage)
    if info['hdr10plus']:
        got=work/'verify_hdr10plus.json'
        _run(_tool(root,'hdr10plus_tool'),'extract',verify_hevc,'-o',got)
        if _scene(got)!=_scene(info['hdr_json']): raise HDRPipelineError('HDR10+ metadata differs after mux')
    if info.get('convert_p7'):
        probe=json.loads(_run(ffprobe,'-v','error','-select_streams','v:0','-show_entries','stream_side_data=dv_profile,dv_bl_signal_compatibility_id,el_present_flag,rpu_present_flag','-show_streams','-of','json',rebuilt))
        records=[sd for st in probe.get('streams',[]) for sd in st.get('side_data_list',[]) if sd.get('side_data_type')=='DOVI configuration record']
        if len(records)!=1 or int(records[0].get('dv_profile',-1))!=8 or int(records[0].get('dv_bl_signal_compatibility_id',-1))!=1 or int(records[0].get('el_present_flag',-1))!=0 or int(records[0].get('rpu_present_flag',-1))!=1:
            raise HDRPipelineError('P7 to P8.1 output signaling not verified; refusing publication: '+str(records))
    # Replace only staged file, never published destination or source.
    check_cancel()
    os.replace(rebuilt,staged_mkv)
    return {'processed':True,'frames':source_count,'dolby_vision_verified':info['dolby_vision'],'hdr10plus_verified':info['hdr10plus'], 'timestamps_verified':not bool(warnings), 'timing_warnings':warnings,
            'max_final_timestamp_delta_ms':round(max_final_delta*1000,3), 'source_timestamps_restored':timing_restored, 'max_staged_timestamp_delta_ms':round(max_delta*1000,3), 'first_staged_timestamp_mismatch_frame':first_changed, 'converted_p7_to_p81':bool(info.get('convert_p7')), 'rpu_tolerance_95j':info.get('rpu_tolerance_95j')}
