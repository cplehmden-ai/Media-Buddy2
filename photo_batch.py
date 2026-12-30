"""Test 232: non-destructive photo batch, native RGB arrays."""
from photo_formats import is_raw, open_image
from photo_log_text import diagnostic_english
from pathlib import Path
import tempfile, os, time
import numpy as np
import cv2
from PIL import Image, ImageOps, ImageCms
from photo_lab import photo_raw, photo_negative as neg, photo_color_negative as col
from photo_lab import photo_metadata, photo_lens
from photo_lab.photo_combined_v9 import combined
from photo_lab.photo_slide_color import correct as slide_correct
from photo_lab.photo_orientation import Orientation
from photo_lab.photo_retouch import retouch
from photo_lab.photo_hybrid_retouch import hybrid_retouch
from photo_lab.photo_sensor_dust import correct_sensor_dust
from photo_lab.worker import proxy8
from tool_manager import get_tool
from photo_adjustments import apply as apply_adjustments, effective_values
from photo_output_plan import missing_outputs, existing_output

def fit(a,w,h,up=False):
    y,x=a.shape[:2]; s=min(w/x,h/y)
    if not up: s=min(1,s)
    return a if s==1 else cv2.resize(a,(max(1,min(w,round(x*s))),max(1,min(h,round(y*s)))),interpolation=cv2.INTER_AREA if s<1 else cv2.INTER_CUBIC)

def develop(path,cfg,engine,log,manual=None,manual_shape=None):
    from photo_geometry import perspective
    started=time.perf_counter()
    mode=cfg['Mode']; tech=cfg['Technical']; strength=effective_values(cfg)['Strength']
    raw=is_raw(path)
    iso=0
    if raw:
        import rawpy
        with rawpy.imread(str(path)) as r: iso=int(r.other.iso_speed)
    if not raw:
        try:
            with open_image(path) as im:
                exif=im.getexif(); iso=int(exif.get_ifd(34665).get(34855) or exif.get(34855) or 0)
        except Exception: pass
    detection=None; fiber_basis=None
    if mode=='bw':
        source=neg.load_negative(path,0)
        if manual_shape is not None and list(source.shape[:2])!=manual_shape: raise ValueError('Original geometry changed')
        cropped,geometry=(perspective(source,manual), "Manual crop") if manual is not None else (neg.rectify(source) if cfg["Crop"] else (source, ""))
        detection,base=neg.develop_rectified(cropped,geometry,neg.METHODS[2],0,100)
        a,d=(detection,base) if strength==100 else neg.develop_rectified(cropped,geometry,neg.METHODS[2] if strength else neg.METHODS[0],0,strength)
    elif mode=='color':
        source,d=col.load_color31(path,crop_frame=cfg["Crop"] and manual is None)
        if manual_shape is not None and list(source.shape[:2])!=manual_shape: raise ValueError('Original geometry changed')
        if manual is not None: source=perspective(source,manual)
        neutral=np.rint(np.clip(source,0,1)**.45*65535).astype(np.uint16)
        fiber_basis,_=neg.develop_rectified(neutral,"",neg.METHODS[2],0,100)
        detection,base=col.develop31(source,d,0,100,0,0,tint=10,protected=True)
        a,d=(detection,base) if strength==100 else col.develop31(source,d,0,strength,0,0,tint=10 if strength else 0,protected=True)
    else:
        a,d=photo_raw.load(path,photo_raw.RAW_MODES[10] if not tech else photo_raw.RAW_MODES[0],0,0,crop_frame=cfg['Crop'] and mode=='slide',manual=manual,manual_shape=manual_shape)
        if cfg['Lens'] and mode=='positive':
            try: a,ld=photo_lens.correct(a,photo_lens.metadata(path),raw=raw); log(diagnostic_english(ld))
            except Exception as e: log('Lens correction skipped: '+str(e))
        if strength:
            if mode=='slide': a,sd=slide_correct(a,strength); log(diagnostic_english(sd))
            a,sd=combined(a,strength,iso); log(diagnostic_english(sd))
    log(diagnostic_english(d))
    if engine:
        if detection is not None:
            detection,od=engine.orient(detection)
            k={'0°':0,'90° rechts':1,'180°':2,'90° links':3}.get(od.split(' | ')[0].removeprefix('KI: '),0) if od.endswith('angewendet') else 0
            if k:
                a=np.ascontiguousarray(np.rot90(a,-k))
                if fiber_basis is not None: fiber_basis=np.ascontiguousarray(np.rot90(fiber_basis,-k))
        else: a,od=engine.orient(a)
        log(diagnostic_english(od))
    log(f'Timing development/orientation: {time.perf_counter()-started:.2f} s')
    if cfg['Dust'] or cfg.get('SensorDust',True):
        p=proxy8(a); marked=p.copy(); repaired=p.copy(); mask=np.zeros(p.shape[:2],np.uint8)
        if cfg['Dust']:
            t=time.perf_counter()
            if mode in ('bw','color'):
                marked,repaired,mask,rd=hybrid_retouch(proxy8(detection),p,50,95,mode=3 if mode=='color' else 1,fiber_rgb=proxy8(fiber_basis) if fiber_basis is not None else None)
            else:
                marked,repaired,mask,rd=retouch(p,50,repair_rgb=p)
            log(diagnostic_english(rd)); log(f'Timing retouch: {time.perf_counter()-t:.2f} s')
        # Preserve the tested negative pipeline: sensor-specific correction is for positives/slides.
        if cfg.get('SensorDust',True) and mode in ('positive','slide'):
            t=time.perf_counter(); marked,repaired,mask,sd=correct_sensor_dust(p,marked,repaired,mask,50); log(diagnostic_english(sd))
            log(f'Timing sensor dust: {time.perf_counter()-t:.2f} s')
        if a.dtype==np.uint16:
            active=mask>0; a=a.copy(); a[active]=np.clip(a[active].astype(np.int32)+(repaired[active].astype(np.int32)-p[active].astype(np.int32))*257,0,65535).astype(np.uint16)
        else: a=repaired
    log(f"Image adjustments: {effective_values(cfg)}")
    return apply_adjustments(a,cfg)

def variants(a,cfg):
    if cfg['Color']: yield '',a
    if cfg['BW'] or cfg['Sepia']:
        g=cv2.cvtColor(a,cv2.COLOR_RGB2GRAY)
        if cfg['BW']: yield 'SW_',cv2.cvtColor(g,cv2.COLOR_GRAY2RGB)
        if cfg['Sepia']: yield 'Sepia_',np.clip(g[:,:,None].astype(np.float32)*np.array([1.12,1.,.78]),0,np.iinfo(a.dtype).max).astype(a.dtype)

def save_output(a,target,source,exe,distance,log=print,recipe=None):
    target.parent.mkdir(exist_ok=True)
    if target.parent.is_symlink() or getattr(target.parent,'is_junction',lambda:False)(): raise ValueError('Linked output directory')
    if target.exists() or target.is_symlink(): raise FileExistsError(str(target))
    fd,name=tempfile.mkstemp(suffix=target.suffix,dir=target.parent); os.close(fd); tmp=Path(name)
    try:
        t=time.perf_counter()
        icc=ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
        if target.suffix=='.jxl':
            import pyjpegxl as jxl
            a=np.ascontiguousarray(a if a.dtype==np.uint16 else a.astype(np.uint16)*257)
            jxl.write_from_numpy(str(tmp),a,quality=distance,lossless=distance==0,icc=icc)
        else: Image.fromarray(proxy8(a)).save(tmp,quality=95,subsampling=0,icc_profile=icc)
        log(f"Timing encode {target.suffix}: {time.perf_counter()-t:.2f} s")
        t=time.perf_counter(); h,w=a.shape[:2]; photo_metadata.transfer(exe,source,tmp,w,h)
        if recipe is not None and target.suffix=='.jxl':
            from photo_recipe import write
            write(exe,tmp,recipe)
        log(f"Timing metadata: {time.perf_counter()-t:.2f} s")
        t=time.perf_counter()
        if target.suffix=='.jxl':
            meta,b=jxl.read_to_numpy(str(tmp))
            if b.shape!=a.shape or b.dtype!=np.uint16 or (distance==0 and not np.array_equal(a,b)): raise ValueError('JXL verification failed')
        else:
            with Image.open(tmp) as im: im.load(); assert im.size==(w,h)
        log(f"Timing verification: {time.perf_counter()-t:.2f} s")
        # Exclusive publication: never replace an existing file.
        try: os.link(tmp,target)
        except OSError:
            import shutil
            with target.open('xb') as out:
                try:
                    with tmp.open('rb') as inp: shutil.copyfileobj(inp,out)
                except BaseException:
                    out.close(); target.unlink(); raise
    finally: tmp.unlink(missing_ok=True)

def outputs(a,path,cfg,exe,stop,log=print,plan=None):
    if plan is None: plan=missing_outputs(path,cfg,log)
    images={}
    for prefix,size,target in plan:
        if stop(): return
        if existing_output(target):
            log(f'Existing output preserved: {target}'); continue
        if prefix is None: b=a
        else:
            if prefix not in images:
                images.update(variants(a,cfg))
            b=fit(images[prefix],*size,cfg['Upscale'])
        try:
            from photo_recipe import make
            save_output(b,target,path,exe,cfg['Distance'],log,recipe=make(path,cfg) if prefix is None else None)
        except FileExistsError:
            if not existing_output(target): raise
            log(f'Existing output preserved: {target}')
