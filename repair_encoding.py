"""Use central encoding settings only for streams requiring repair."""
from app_paths import DATA_ROOT
import os
from pathlib import Path
from configuration_store import effective
from encoder_manager import CODECS, resolve_encoder, EncoderError
from quality_profiles import codec_args

def settings():
    return effective((DATA_ROOT / 'Media-Buddy.json'))['Recode']

def video_options(ff, stream):
    cfg=settings(); codec=cfg['VideoCodec']; software=CODECS[codec]['software']; fallback=cfg.get('SoftwareFallback',True)
    try:
        encoder, _, notes=resolve_encoder(ff,codec,cfg.get('EncoderBackend','auto'),hardware_enabled=cfg.get('HardwareEncoding',True))
    except EncoderError:
        if not fallback: raise
        encoder=software
    width=int(stream['width']); key='SD' if width<900 else '720' if width<1400 else '1080' if width<2500 else '4K'
    level=cfg['Quality'][key]
    if not 1<=level<=7: raise ValueError('Invalid quality level')
    depth=10 if '10' in stream.get('pix_fmt','') else 8
    for enc in dict.fromkeys([encoder,software] if fallback else [encoder]):
        name={'libx264':'x264','libx265':'x265','libsvtav1':'svt_av1'}.get(enc,enc)
        try: args,_,_=codec_args(name,level,depth)
        except KeyError:
            if enc==software or not fallback: raise
            continue
        if enc in ('libx264','libx265') and '-preset' in args: args[args.index('-preset')+1]=cfg.get('Preset','medium')
        yield enc,args

def audio_options(source, bitrate):
    cfg=settings(); audio=cfg.get('Audio',{}); codec=audio.get('AudioCodec','copy')
    if codec=='copy': codec=audio.get('FallbackCodec',cfg.get('AudioEncoder','eac3'))
    if codec=='copy': codec=source['codec_name']
    if not audio.get('PreserveSourceBitrate',True) or source['codec_name'] in ('flac','alac','truehd','mlp','wavpack','ape'):
        bitrate=int(audio.get('CodecBitratesKbps',{}).get(codec,cfg.get('AudioBitrateKbps',448)))*1000
    if codec in ('ac3','eac3'):
        rates=[32000,40000,48000,56000,64000,80000,96000,112000,128000,160000,192000,224000,256000,320000,384000,448000,512000,576000,640000]
        bitrate=min(rates,key=lambda x:abs(x-bitrate))
    return codec,bitrate

def progress(value):
    path=os.environ.get('MB_REPAIR_PROGRESS')
    if path:
        try: Path(path).write_text(str(max(0,min(100,int(value)))),encoding='ascii')
        except OSError: pass
