"""Restore capture EXIF without writing originals or re-encoding pixels."""
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from photo_formats import RAW_EXT, RASTER_EXT

TARGET_EXT = {'.jpg','.jpeg','.jpe','.jfif','.png','.tif','.tiff','.webp','.jxl','.heic','.heif','.avif','.jp2'}
# Exclude structural tags even when ExifTool considers them writable.
EXCLUDE = '''Orientation ImageWidth ImageHeight ExifImageWidth ExifImageHeight
PixelXDimension PixelYDimension RelatedImageWidth RelatedImageHeight
ColorSpace InteropIndex InteropVersion ComponentsConfiguration CompressedBitsPerPixel
BitsPerSample Compression PhotometricInterpretation SamplesPerPixel PlanarConfiguration
StripOffsets StripByteCounts TileOffsets TileByteCounts TileWidth TileLength RowsPerStrip
YCbCrSubSampling YCbCrPositioning YCbCrCoefficients ReferenceBlackWhite
XResolution YResolution ResolutionUnit ThumbnailImage ThumbnailOffset ThumbnailLength
PreviewImage PreviewImageStart PreviewImageLength JpgFromRaw JpgFromRawStart JpgFromRawLength
SubIFD SubIFD1 SubIFD2 SubfileType NewSubfileType ExtraSamples SampleFormat Predictor
ActiveArea DefaultCropOrigin DefaultCropSize DefaultScale CFARepeatPatternDim CFAPattern
BlackLevel WhiteLevel LinearizationTable ICC_Profile MakerNote MakerNotes'''.split()


def roots(source, target):
    a,b=Path(source).resolve(strict=True),Path(target).resolve(strict=True)
    if not a.is_dir() or not b.is_dir() or a==b or a in b.parents or b in a.parents:
        raise ValueError('Source and destination must be separate, non-overlapping folders.')
    return a,b


def linked(p):
    return p.is_symlink() or getattr(p,'is_junction',lambda:False)()


def files(root, extensions, stop, report):
    for folder, dirs, names in os.walk(root, followlinks=False, onerror=lambda e: report('ERROR: '+str(e))):
        if stop(): return
        dirs[:]=sorted(d for d in dirs if not linked(Path(folder)/d))
        for name in sorted(names):
            if stop(): return
            p=Path(folder)/name
            if p.suffix.lower() in extensions and not linked(p) and p.is_file(): yield p


def key(root,p):
    return os.path.normcase(str(p.relative_to(root).with_suffix('')))


def transfer(exe, source, target):
    if linked(source) or linked(target) or source.samefile(target) or target.stat().st_nlink != 1:
        raise ValueError('Unsafe linked or identical file')
    # Stage in the destination directory: failed writes never replace the photo.
    fd,name=tempfile.mkstemp(prefix='.exif-transfer-',suffix=target.suffix,dir=target.parent)
    os.close(fd); stage=Path(name)
    try:
        shutil.copy2(target,stage)
        args=[exe,'-charset','filename=UTF8','-overwrite_original','-TagsFromFile',str(source),
              '-EXIF:All','-GPS:All', *['--'+tag for tag in EXCLUDE],str(stage)]
        result=subprocess.run(args,capture_output=True,timeout=120,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        out=result.stdout.decode('utf-8','replace'); err=result.stderr.decode('utf-8','replace')
        if result.returncode or ('1 image files updated' not in out and '1 image files unchanged' not in out):
            raise RuntimeError((out+' '+err).strip())
        if '1 image files updated' in out:
            if linked(target) or target.stat().st_nlink != 1 or source.samefile(target): raise ValueError('Unsafe destination')
            os.replace(stage,target)
        return out.strip()+' '+err.strip()
    finally:
        stage.unlink(missing_ok=True)


def batch(exe, source, target, stop, report, progress):
    source,target=roots(source,target)
    index={}; done=missing=ambiguous=errors=0
    def scan_report(msg):
        nonlocal errors
        errors+=1; report(msg)
    for p in files(source,RAW_EXT|RASTER_EXT|TARGET_EXT,stop,scan_report):
        index.setdefault(key(source,p),[]).append(p)
    targets=list(files(target,TARGET_EXT,stop,scan_report))
    for i,p in enumerate(targets):
        if stop(): break
        progress(i,len(targets),str(p)); matches=index.get(key(target,p),[])
        if not matches:
            missing+=1; report(f'NO MATCH: {p}')
        elif len(matches)>1:
            ambiguous+=1; report(f'AMBIGUOUS: {p}: {matches}')
        else:
            try:
                report(f'{matches[0]} -> {p}: {transfer(exe,matches[0],p)}'); done+=1
            except Exception as exc:
                errors+=1; report(f'ERROR: {p}: {exc}')
        progress(i+1,len(targets),str(p))
    return done,missing,ambiguous,errors,stop()
