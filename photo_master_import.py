"""Import legacy raster masters without running photo development."""
from pathlib import Path
from photo_formats import JPEG_EXT
MASTER_EXT = JPEG_EXT | frozenset({'.tif','.tiff','.png','.bmp','.psd'})
from photo_scan import excluded
from linked_media_walk import linked_walk

def plan(root, archive, groups, on_error):
    pending={}
    for folder, dirs, files in linked_walk(root,on_error=on_error):
        p=Path(folder)
        dirs[:]=[n for n in dirs if not excluded(n,archive)]
        master=p/'Master'
        if master.is_symlink() or getattr(master,'is_junction',lambda:False)(): continue
        # Flat legacy collection: only the explicitly selected folder, never archived originals.
        if master.is_dir(): source=master
        elif p==root and not any(excluded(n,archive) for n in dirs): source=p
        else: continue
        if source==p and any((p/n).is_dir() and excluded(n,archive) for n in __import__('os').listdir(p)): continue
        for s in sorted(source.iterdir()):
            if not s.is_file() or s.is_symlink() or s.name.casefold()=='folder.jpg' or s.suffix.lower() not in MASTER_EXT: continue
            t=master/(s.stem+'.jxl')
            if s.suffix.lower()=='.psd' and t.is_file() and not t.is_symlink(): continue
            if t.exists() or t.is_symlink() or t in pending:
                on_error('Existing or ambiguous master: '+str(t)); continue
            pending[t]=s; groups.setdefault(p,[]).append(t)
    return pending

def convert(source,target):
    import numpy as np
    from PIL import Image, ImageCms, ImageOps
    from io import BytesIO
    from photo_batch import save_output
    from photo_edit_jobs import current_distance
    from photo_lab.photo_metadata import locate
    if source.is_symlink() or source.parent.is_symlink() or getattr(source.parent,'is_junction',lambda:False)(): raise ValueError('Linked source')
    st=source.stat(); identity=(st.st_size,st.st_mtime_ns)
    exe=locate()
    if not exe: raise ValueError('ExifTool not found')
    a, retain = decode_master(source)
    save_output(a,target,source,exe,current_distance())
    st=source.stat()
    if (st.st_size,st.st_mtime_ns)!=identity: raise ValueError('Source changed; retained: '+str(source))
    if not retain: source.unlink()


def decode_master(source):
    import numpy as np
    from PIL import Image, ImageCms, ImageOps
    from io import BytesIO
    with Image.open(source) as im:
        fmt=im.format
        if fmt not in {'JPEG','TIFF','PNG','BMP','PSD'}: raise ValueError('Unsupported master format: '+str(fmt))
        retain=fmt=='PSD'
        if fmt!='PSD' and getattr(im,'n_frames',1)!=1: raise ValueError('Multi-image master retained')
        if 'A' in im.getbands() or 'transparency' in im.info: raise ValueError('Transparent master retained')
        icc=im.info.get('icc_profile')
        if fmt in {'TIFF','PNG'}:
            import cv2
            # IMREAD_UNCHANGED preserves sample depth and ignores EXIF orientation.
            raw=cv2.imdecode(np.fromfile(source,dtype=np.uint8),cv2.IMREAD_UNCHANGED)
            if raw is None: raise ValueError('Cannot decode master')
            if raw.ndim==3 and raw.shape[2]==4: raise ValueError('Transparent master retained')
            if raw.dtype==np.uint16:
                if fmt=='TIFF':
                    bits=im.tag_v2.get(258,())
                    if isinstance(bits,int): bits=(bits,)
                    if any(x>16 for x in bits): raise ValueError('Unsupported TIFF sample depth')
                    if im.mode not in {'RGB','L','I;16','I;16B','I;16L','I'}: raise ValueError('Unsupported 16-bit TIFF color mode')
                if icc:
                    profile=ImageCms.ImageCmsProfile(BytesIO(icc))
                    # No 8-bit ICC conversion for high-depth images.
                    if 'srgb' not in ImageCms.getProfileName(profile).lower(): raise ValueError('16-bit non-sRGB profile retained')
                if raw.ndim==2: raw=np.repeat(raw[:,:,None],3,axis=2)
                elif raw.ndim==3 and raw.shape[2]==3: raw=raw[:,:,::-1]
                else: raise ValueError('Unsupported channel count')
                orientation=im.getexif().get(274,1)
                # TIFF decoder may already apply orientation; reject ambiguous cases.
                if fmt=='TIFF' and orientation!=1: raise ValueError('Oriented 16-bit TIFF retained')
                ops={2:lambda x:x[:,::-1],3:lambda x:x[::-1,::-1],4:lambda x:x[::-1],5:lambda x:x.transpose(1,0,2),6:lambda x:np.rot90(x,-1),7:lambda x:x.transpose(1,0,2)[::-1,::-1],8:lambda x:np.rot90(x,1)}
                return np.ascontiguousarray(ops.get(orientation,lambda x:x)(raw)),retain
            if raw.dtype!=np.uint8: raise ValueError('Unsupported sample depth')
            if fmt=='TIFF':
                bits=im.tag_v2.get(258,())
                if isinstance(bits,int): bits=(bits,)
                if any(x>8 for x in bits): raise ValueError('Decoder reduced TIFF sample depth')
        if fmt=='PSD':
            # Pillow reads the composite, not editable layers. Keep the PSD in all cases.
            with source.open('rb') as f: header=f.read(26)
            if len(header)!=26 or header[:4]!=b'8BPS' or int.from_bytes(header[22:24],'big')!=8: raise ValueError('Unsupported PSD depth; source retained')
        im=ImageOps.exif_transpose(im)
        if icc: im=ImageCms.profileToProfile(im,ImageCms.ImageCmsProfile(BytesIO(icc)),ImageCms.createProfile('sRGB'),outputMode='RGB')
        else: im=im.convert('RGB')
        return np.asarray(im,dtype=np.uint16)*257,retain
