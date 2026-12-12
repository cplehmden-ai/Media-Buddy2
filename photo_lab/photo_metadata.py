"""Copy descriptive metadata, never write to the source."""
import json, shutil, subprocess
from pathlib import Path

def locate():
    from tool_manager import find_tool
    path,_ = find_tool("exiftool")
    if path: return path
    for name in ('exiftool.exe','exiftool'):
        p=Path(__file__).resolve().parent/name
        if p.is_file(): return str(p)
    return shutil.which('exiftool') or shutil.which('exiftool.exe')

def run(exe,*args):
    p=subprocess.run([exe,'-charset','filename=UTF8',*map(str,args)],capture_output=True,timeout=120)
    out=p.stdout.decode('utf-8',errors='replace'); err=p.stderr.decode('utf-8',errors='replace')
    if p.returncode: raise RuntimeError((err+'\n'+out).strip())
    return out,err

def read(exe,path):
    out,_=run(exe,'-j','-G1','-a','-s',path)
    return json.loads(out)[0]

# Explicit EXIF fields avoid copying RAW/TIFF structural tags and embedded previews.
FIELDS='Make Model DateTimeOriginal CreateDate ModifyDate OffsetTime OffsetTimeOriginal OffsetTimeDigitized SubSecTime SubSecTimeOriginal SubSecTimeDigitized ExposureTime FNumber ISO ExposureProgram ExposureCompensation MeteringMode Flash FocalLength FocalLengthIn35mmFormat LensMake LensModel LensInfo LensSerialNumber BodySerialNumber SerialNumber WhiteBalance LightSource ExposureMode MaxApertureValue SubjectDistance Artist Copyright ImageDescription UserComment OwnerName'.split()

def transfer(exe,source,target,w,h):
    source=Path(source).resolve(); target=Path(target).resolve()
    if source==target or source.samefile(target): raise ValueError('Originalschutz')
    args=['-overwrite_original','-TagsFromFile',source,*['-EXIF:'+x for x in FIELDS],'-GPS:all','-IPTC:all','-XMP:all','-MakerNotes','-XMP-crs:all=','-XMP-mwg-rs:all=','-XMP-iptcExt:ImageRegion=','-XMP-xmp:Thumbnails=','-IFD0:Orientation#=1','-ExifIFD:ExifImageWidth='+str(w),'-ExifIFD:ExifImageHeight='+str(h),'-XMP-tiff:Orientation#=1','-XMP-tiff:ImageWidth='+str(w),'-XMP-tiff:ImageHeight='+str(h),'-XMP-exif:ExifImageWidth='+str(w),'-XMP-exif:ExifImageHeight='+str(h),'-XMP-exif:ColorSpace=','-XMP-tiff:BitsPerSample=','-XMP-tiff:PhotometricInterpretation=','-XMP-tiff:Compression=','-XMP-tiff:SamplesPerPixel=',target]
    # JXL raw codestreams require wrapping in a metadata-capable container.
    if target.suffix.lower()=='.jxl': args.insert(0,'-m')
    out,err=run(exe,*args)
    if '1 image files updated' not in out and '1 image files unchanged' not in out: raise RuntimeError(out+' '+err)
    return out,err,read(exe,target)

def correction_info(data):
    return {k:v for k,v in data.items() if any(s in k.lower() for s in ('distortion','vignett','aberration','shading','lensid','lensmodel','lensspec'))}
