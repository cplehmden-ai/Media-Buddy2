"""Test 75: codec-aware FFmpeg encoder selection and capability probing.

A listed FFmpeg encoder is NOT proof of usable hardware. Optional smoke tests
perform an actual one-frame encode on the target machine.
"""
from __future__ import annotations
import subprocess
from dataclasses import dataclass

CODECS = {
    'h264': {'software':'libx264','qsv':'h264_qsv','nvenc':'h264_nvenc','amf':'h264_amf','vaapi':'h264_vaapi','videotoolbox':'h264_videotoolbox'},
    'hevc': {'software':'libx265','qsv':'hevc_qsv','nvenc':'hevc_nvenc','amf':'hevc_amf','vaapi':'hevc_vaapi','videotoolbox':'hevc_videotoolbox'},
    'av1':  {'software':'libsvtav1','qsv':'av1_qsv','nvenc':'av1_nvenc','amf':'av1_amf','vaapi':'av1_vaapi','videotoolbox':'av1_videotoolbox'},
}
CODEC_NAMES={'h264':'h264','hevc':'hevc','av1':'av1'}
HARDWARE_ORDER=('qsv','nvenc','amf','videotoolbox','vaapi')
# Named input decoders, keyed by the *source* codec (ffprobe codec_name).
# QSV is proven in the P7 production pipeline. Other backends can be added
# here after testing their frame formats and filter/encoder interoperability.
INPUT_DECODERS = {
    'qsv': {
        'h264': 'h264_qsv', 'hevc': 'hevc_qsv', 'av1': 'av1_qsv',
        'mpeg2video': 'mpeg2_qsv', 'vp8': 'vp8_qsv', 'vp9': 'vp9_qsv',
        'vc1': 'vc1_qsv', 'mjpeg': 'mjpeg_qsv',
    },
}

class EncoderError(ValueError): pass

def installed_encoders(ffmpeg):
    run=subprocess.run([str(ffmpeg),'-hide_banner','-encoders'],capture_output=True,text=True,errors='replace',timeout=20)
    if run.returncode: raise EncoderError('Cannot list FFmpeg encoders: '+run.stderr[-500:])
    names=set()
    for line in run.stdout.splitlines():
        fields=line.strip().split()
        if len(fields)>=2 and len(fields[0])==6 and fields[0][0]=='V': names.add(fields[1])
    return names

def installed_decoders(ffmpeg):
    try:
        run = subprocess.run([str(ffmpeg), '-hide_banner', '-decoders'],
                             capture_output=True, text=True, errors='replace', timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise EncoderError(f'Cannot list FFmpeg decoders: {exc}') from exc
    if run.returncode:
        raise EncoderError('Cannot list FFmpeg decoders: ' + run.stderr[-500:])
    return {fields[1] for line in run.stdout.splitlines()
            if len(fields := line.strip().split()) >= 2
            and len(fields[0]) == 6 and fields[0][0] == 'V'}


def input_decoder_candidate(source_codec, encoder, *, hardware_enabled=True, video_mode='recode'):
    """Only choose a hardware input decoder for an active matching hardware encoder."""
    if not hardware_enabled or video_mode != 'recode':
        return None
    for backend, decoders in INPUT_DECODERS.items():
        if encoder.endswith('_' + backend):
            return decoders.get(source_codec)
    return None


def decoder_input_args(decoder, stream_index):
    """Must be inserted BEFORE the source -i, not before the output filename."""
    return [f'-c:{stream_index}', decoder] if decoder else []


def probe_input_decoder(tools, source, stream_index, decoder, *, on_log=print,
                        video_filter=None, runner=None):
    """Decode a few real input pictures to null, without changing the source.

    An optional existing video filter is exercised too. No actual output
    encoding or whole-film validation is performed.
    """
    from ffmpeg_manager import FFmpegCancelled, FFmpegError, run_ffmpeg
    # Production probes are time-bounded; the injected runner exists for
    # backwards-compatible diagnostic/test entry points.
    timeout = {'timeout_seconds': 45} if runner is None else {}
    runner = runner or run_ffmpeg
    frames = 0

    def progress(values):
        nonlocal frames
        try:
            frames = max(frames, int(values.get('frame', 0)))
        except (TypeError, ValueError):
            pass

    args = ['-loglevel', 'level+info', *decoder_input_args(decoder, stream_index),
            '-i', str(source), '-map', f'0:{stream_index}', '-an', '-sn', '-dn',
            *(['-vf', video_filter] if video_filter else []),
            '-frames:v', '8', '-fps_mode:v:0', 'passthrough', '-f', 'null', '-']
    try:
        runner(tools, args, on_progress=progress, on_diagnostics=on_log, **timeout)
    except FFmpegCancelled:
        raise
    except FFmpegError as exc:
        on_log(f'[DECODER WARNING] {decoder} preflight failed: {exc}; '
               'using native input decoder with configured encoder.')
        return False
    if not frames:
        on_log(f'[DECODER WARNING] {decoder} preflight produced no pictures; '
               'using native input decoder with configured encoder.')
        return False
    on_log(f'[DECODER] {decoder} input decoder preflight: {frames} pictures decoded.')
    return True


def resolve_input_decoder(tools, source, video, encoder, *, hardware_enabled=True,
                          video_mode='recode', verify_hardware=True, on_log=print,
                          video_filter=None):
    """Return (chosen decoder or None for native, actual probe result or None).

    An encoder being usable does not prove that the GPU can decode the
    input codec/profile. List the installed decoders, then open the source.
    """
    candidate = input_decoder_candidate(video.get('codec_name'), encoder,
                                        hardware_enabled=hardware_enabled, video_mode=video_mode)
    if not candidate:
        return None, None
    try:
        listed = installed_decoders(tools.ffmpeg)
    except EncoderError as exc:
        on_log(f'[DECODER WARNING] {exc}; using native input decoder.')
        return None, False
    if candidate not in listed:
        on_log(f'[DECODER] {candidate} not included in FFmpeg; using native input decoder.')
        return None, False
    if not verify_hardware:
        return candidate, None
    on_log(f'[DECODER] Testing {candidate} on {video.get("codec_name")} input '
           f'{video.get("width")}x{video.get("height")}.')
    usable = probe_input_decoder(tools, source, video['index'], candidate,
                                 on_log=on_log, video_filter=video_filter)
    return (candidate if usable else None), usable


def decoder_execution_failure(error):
    """Recognize explicit decoder failures, not ordinary encoder or mux errors.

    Called only after a failed FFmpeg run using a selected input decoder.
    Warnings in successful runs do not trigger retries.
    """
    import re
    message = str(error).lower()
    # Do not retry disk/IO failures as decoder failures.
    if any(token in message for token in ('no space left', 'disk full', 'permission denied',
                                           'error writing', 'error muxing', 'failed to write')):
        return False
    if any(token in message for token in ('error opening decoder', 'error initializing decoder',
                                           'failed to initialize decoder', 'could not open decoder',
                                           'error submitting packet to decoder', 'error while decoding',
                                           'no device available for decoder', 'decoding failed')):
        return True
    # FFmpeg's dec: context is distinct from the output enc: context even
    # when QSV decoder and encoder have exactly the same codec name.
    return bool(re.search(r'\[dec:[^\]\n]+\]\s*(?:\[(?:error|fatal)\]|(?:error|failed))', message))


def smoke_test(ffmpeg, encoder, *, seconds=1):
    # Smoke test verifies real usability; a driver can still fail for other resolutions/profiles.
    # Use small 128x128 frames; output goes to the null muxer.
    cmd=[str(ffmpeg),'-nostdin','-hide_banner','-loglevel','error','-f','lavfi','-i',
         'color=c=black:s=128x128:r=25','-frames:v','2','-an','-c:v',encoder]
    if encoder.endswith('_vaapi'):
        cmd += ['-vf','format=nv12,hwupload']
    cmd += ['-f','null','-']
    try:
        result=subprocess.run(cmd,capture_output=True,text=True,errors='replace',timeout=25)
        return {'usable':result.returncode==0,'error':result.stderr.strip()[-400:] if result.returncode else None}
    except (subprocess.TimeoutExpired,OSError) as exc:
        return {'usable':False,'error':str(exc)}

def capabilities(ffmpeg, *, verify_hardware=True):
    listed=installed_encoders(ffmpeg)
    result={}
    for codec,backends in CODECS.items():
        result[codec]={}
        for backend,name in backends.items():
            present=name in listed
            tested=present and (verify_hardware or backend=='software')
            check=smoke_test(ffmpeg,name) if tested else None
            result[codec][backend]={'encoder':name,'installed':present,
                'usable':check['usable'] if check else None,
                'error':check['error'] if check else None}
    return result

def resolve_encoder(ffmpeg, codec, backend='auto', *, hardware_enabled=True, requested=None,
                    verify_hardware=True):
    if codec not in CODECS: raise EncoderError('Unsupported output codec: '+str(codec))
    if backend not in ('auto',*CODECS[codec]): raise EncoderError('Unsupported encoder backend: '+str(backend))
    listed=installed_encoders(ffmpeg)
    candidates=CODECS[codec]
    if requested:
        if requested not in candidates.values(): raise EncoderError(f'{requested} is not an encoder for {codec}')
        backend=next(k for k,v in candidates.items() if v==requested)
    if backend not in ('auto','software') and not hardware_enabled:
        raise EncoderError('Hardware encoding is disabled in configuration')
    order=(list(HARDWARE_ORDER)+['software'] if hardware_enabled else ['software']) if backend=='auto' else [backend]
    problems=[]
    for kind in order:
        name=candidates.get(kind)
        if not name: continue
        if name not in listed:
            problems.append(name+': not included in FFmpeg'); continue
        if verify_hardware:
            check=smoke_test(ffmpeg,name)
            if not check['usable']:
                problems.append(name+': '+str(check['error']));continue
        return name,kind,problems
    raise EncoderError(f'No usable {codec} encoder: '+ '; '.join(problems))

def video_args(encoder,quality,preset='medium'):
    if encoder=='libx264' or encoder=='libx265':
        return ['-c:v',encoder,'-crf',str(quality),'-preset',preset], 'crf'
    if encoder=='libsvtav1':
        return ['-c:v',encoder,'-crf',str(quality),'-preset','6'], 'crf'
    if encoder.endswith('_qsv'):
        return ['-c:v',encoder,'-global_quality',str(quality)], 'global_quality'
    if encoder.endswith('_nvenc'):
        return ['-c:v',encoder,'-rc','vbr','-cq',str(quality),'-b:v','0'], 'cq'
    if encoder.endswith('_amf'):
        return ['-c:v',encoder,'-rc','cqp','-qp_i',str(quality),'-qp_p',str(quality)], 'cqp'
    if encoder.endswith('_videotoolbox'):
        return ['-c:v',encoder,'-q:v',str(quality)], 'q:v'
    if encoder.endswith('_vaapi'):
        return ['-vf','format=nv12,hwupload','-c:v',encoder,'-qp',str(quality)], 'qp'
    raise EncoderError('Unknown encoder: '+encoder)
