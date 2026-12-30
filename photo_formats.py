"""Shared photo input classification. Known RAW suffixes are candidates, not decoder guarantees."""
from pathlib import Path
from functools import lru_cache
from PIL import Image

RAW_EXT = frozenset('.nef .nrw .raf .dng .cr2 .cr3 .arw .rw2 .orf .pef .srw .raw .crw .srf .sr2 .mrw .rwl .x3f .3fr .fff .iiq .mos .mef .erf .dcr .kdc .k25 .gpr .rwz .nefx .bay .cap .eip .mdc .obm .ptx .pxn .r3d .rdc .sr2 .sti .qtk .cine .cs1 .dc2 .dcs .drf .ia .kc2 .nks .ori .sraw'.split())
JPEG_EXT = frozenset(('.jpg','.jpeg','.jpe','.jfif'))
try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except ImportError:
    pass
Image.init()
# Still-photo formats only; avoid documents, video and executable formats.
STILL = {'JPEG','PNG','TIFF','BMP','WEBP','HEIF','HEIC','AVIF','JPEG2000','PPM','PCX','TGA', 'MPO','JPEGXL','JXL','QOI','SGI','SUN','DDS','PSD'}
try:
    import pyjpegxl
    JXL_AVAILABLE = True
except ImportError:
    JXL_AVAILABLE = False
RASTER_EXT = frozenset(k.lower() for k,v in Image.registered_extensions().items() if v in STILL and v in Image.OPEN) | JPEG_EXT | (frozenset({'.jxl'}) if JXL_AVAILABLE else frozenset())
IMAGE_EXT = RAW_EXT | RASTER_EXT
IGNORE = {'.txt','.json','.xml','.nfo','.xmp','.lrc','.log','.zip','.pdf','.exe','.dll','.py','.mo','.po','.mp4','.mkv','.avi','.mov','.mp3','.flac','.db','.ini','.csv','.html','.svg','.docx','.xlsx'}

@lru_cache(maxsize=4096)
def _classify(path, size, mtime):
    suffix=Path(path).suffix.lower()
    if suffix in RAW_EXT: return 'raw'
    if suffix in IGNORE: return None
    if suffix in RASTER_EXT: return 'jpeg' if suffix in JPEG_EXT else 'image'
    # RAW first: TIFF-based RAW may also be recognized by Pillow.
    try:
        import rawpy
        with rawpy.imread(path): pass
        return 'raw'
    except Exception: pass
    try:
        with Image.open(path) as im:
            if im.format in STILL: return 'jpeg' if im.format=='JPEG' else 'image'
    except Exception: pass
    return None

def kind(path):
    p=Path(path)
    if p.name.casefold()=='folder.jpg': return None
    if p.suffix.lower() in RAW_EXT: return 'raw'
    try:
        st=p.stat()
        return _classify(str(p),st.st_size,st.st_mtime_ns)
    except OSError: return None

def is_raw(path): return kind(path)=='raw'

def decoder_info():
    try:
        import rawpy
        raw=f'rawpy {rawpy.__version__}; LibRaw {rawpy.libraw_version}'
    except Exception as e: raw=f'LibRaw unavailable: {e}'
    return raw+'; Pillow input extensions: '+', '.join(sorted(RASTER_EXT))


def open_image(path):
    if JXL_AVAILABLE and Path(path).suffix.lower()=='.jxl':
        import numpy as np
        _, a = pyjpegxl.read_to_numpy(str(path))
        # Pillow RGB input pipeline is 8-bit; preserve existing behavior.
        if a.dtype==np.uint16: a=(a//257).astype(np.uint8)
        return Image.fromarray(a)
    return Image.open(path)
