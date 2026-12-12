"""Independent optical correction test, before crop and orientation."""
from photo_formats import is_raw, open_image
from functools import lru_cache
import numpy as np
import cv2
from .photo_metadata import locate, run
import json, re

@lru_cache(maxsize=1)
def database():
    import lensfunpy
    return lensfunpy.Database()

@lru_cache(maxsize=128)
def profile(make, model, lens, maker):
    db=database()
    cameras=db.find_cameras(make,model)
    if len(cameras)!=1: raise ValueError('Kamera nicht eindeutig: '+make+' '+model)
    cam=cameras[0]
    lenses=db.find_lenses(cam,maker,lens)
    if not lenses or lenses[0].score<90 or (len(lenses)>1 and lenses[0].score-lenses[1].score<10):
        raise ValueError('Objektiv nicht eindeutig: '+lens)
    return cam,lenses[0]

def metadata(path):
    exe=locate()
    if not exe: raise ValueError('ExifTool nicht gefunden')
    out,_=run(exe,'-j','-n','-G1','-Make','-Model','-LensID','-LensMake','-LensModel','-FocalLength','-FNumber','-SubjectDistance','-FocusDistance','-AutoDistortionControl','-Orientation',path)
    data=json.loads(out)[0]
    # LensID is a composite string even with numeric output in most versions;
    # use a separate formatted query to ensure the decoded name.
    out,_=run(exe,'-j','-G1','-LensID','-LensModel','-LensMake','-AutoDistortionControl',path)
    data.update(json.loads(out)[0]); return data

def get(data,tag,default=None):
    return next((v for k,v in data.items() if k.split(':')[-1]==tag),default)

def valid_mapping(maps,w,h):
    # Check all coordinates, including each RGB channel, without a full-size mask.
    for block in np.array_split(maps, max(1,(h+127)//128),axis=0):
        x,y=block[...,0],block[...,1]
        if not (np.isfinite(x).all() and np.isfinite(y).all() and x.min()>=0 and y.min()>=0 and x.max()<=w-1 and y.max()<=h-1): return False
    return True

def correct(a,data,flags=(True,True,True),raw=True,force=False):
    import lensfunpy as lf
    make=str(get(data,'Make','')); model=str(get(data,'Model','')); lens=str(get(data,'LensID') or get(data,'LensModel') or '')
    maker=str(get(data,'LensMake') or '')
    if not maker:
        maker=next((x for x in ('Sigma','Tamron','Tokina','Samyang','Zeiss','Nikon','Canon','Sony','Fujifilm','Pentax','Olympus','Panasonic') if lens.lower().startswith(x.lower())),make.split()[0] if make else '')
    cam,l=profile(make,model,lens,maker)
    focal=float(get(data,'FocalLength')); aperture=float(get(data,'FNumber'))
    distance=get(data,'SubjectDistance') or get(data,'FocusDistance')
    try: distance=float(distance); assert 0<distance<100000
    except (ValueError,TypeError,AssertionError): distance=None
    h,w=a.shape[:2]; log=[str(cam),str(l),f'{focal:g} mm | f/{aperture:g} | Distanz: {format(distance, ".2f") + " m" if distance else "unbekannt (1000 m Ersatzwert)"}']
    distortion,tca,vignette=flags
    state=str(get(data,'AutoDistortionControl','unbekannt')).lower()
    if not raw and not force and state!='off': distortion=False; log.append('JPEG: Verzeichnung übersprungen (Status '+state+')')
    if not raw and not force: tca=vignette=False; log.append('JPEG: CA/Vignettierung vorsorglich übersprungen; manuell erzwingbar')
    def modifier(flag,scale=1.0):
        m=lf.Modifier(l,cam.crop_factor,w,h)
        m.initialize(focal,aperture,distance or 1000.0,scale=scale,pixel_format=a.dtype.type,flags=flag)
        return m
    b=a.copy()
    if vignette:
        # Lensfun expects linear intensity; decoded sRGB is gamma encoded.
        peak=np.iinfo(a.dtype).max; x=b.astype(np.float32)/peak
        x=np.where(x<=.04045,x/12.92,((x+.055)/1.055)**2.4)
        m=lf.Modifier(l,cam.crop_factor,w,h); m.initialize(focal,aperture,distance or 1000.,pixel_format=np.float32,flags=lf.ModifyFlags.VIGNETTING)
        if m.apply_color_modification(x):
            x=np.clip(x,0,1); x=np.where(x<=.0031308,12.92*x,1.055*x**(1/2.4)-.055); b=np.rint(x*peak).astype(a.dtype); log.append('Vignettierung: angewendet')
        else: log.append('Vignettierung: keine Kalibrierung')
    # Combined mapping avoids double interpolation when both corrections exist.
    if distortion or tca:
        f=lf.ModifyFlags
        mask=(f.DISTORTION if distortion else 0)|(f.TCA if tca else 0)
        m=modifier(mask)
        geom=m.apply_geometry_distortion() if distortion else None
        ca=m.apply_subpixel_distortion() if tca else None
        log.append('Verzeichnung: '+('angewendet' if geom is not None else 'keine Kalibrierung' if distortion else 'aus'))
        log.append('Chromatische Aberration: '+('angewendet' if ca is not None else 'keine Kalibrierung' if tca else 'aus'))
        has_geom=geom is not None; has_ca=ca is not None
        del geom,ca
        active=(f.DISTORTION if has_geom else 0)|(f.TCA if has_ca else 0)
        def mapping(scale):
            mod=modifier(active | (f.SCALE if scale != 1.0 else 0),scale)
            if has_ca and (has_geom or scale != 1.0): return mod.apply_subpixel_geometry_distortion()
            if has_ca: return mod.apply_subpixel_distortion()
            return mod.apply_geometry_distortion()
        maps=mapping(1.0) if active else None
        scale=1.0
        if maps is not None and not valid_mapping(maps,w,h):
            # Lensfun's estimate is a starting point; verify every channel.
            try: estimate=float(modifier(active).get_auto_scale(False))
            except Exception: estimate=1.0
            lo=1.0; hi=max(1.01,estimate) if np.isfinite(estimate) else 1.01
            hi=min(hi,2.0)
            del maps
            while True:
                maps=mapping(hi)
                if maps is not None and valid_mapping(maps,w,h): break
                del maps
                if hi>=2.0: raise ValueError('Keine randfreie Objektivkorrektur bis Faktor 2 möglich')
                lo=hi; hi=min(2.0,1+(hi-1)*2)
            del maps
            for _ in range(8):
                mid=(lo+hi)/2; trial=mapping(mid)
                if trial is not None and valid_mapping(trial,w,h): hi=mid
                else: lo=mid
                del trial
            scale=hi; maps=mapping(scale)
            if maps is None or not valid_mapping(maps,w,h): raise ValueError('Randprüfung fehlgeschlagen')
        log.append(f'Randfreie Skalierung: {scale:.4f} ({scale*100:.2f} %)')
        if maps is not None:
            if maps.ndim==4:
                b=np.stack([cv2.remap(b[:,:,i],np.ascontiguousarray(maps[:,:,i,:],dtype=np.float32),None,cv2.INTER_LINEAR,borderMode=cv2.BORDER_CONSTANT) for i in range(3)],axis=2)
            else: b=cv2.remap(b,np.ascontiguousarray(maps,dtype=np.float32),None,cv2.INTER_LINEAR,borderMode=cv2.BORDER_CONSTANT)
    return b,'\n'.join(log)

def load_reference(path):
    from .photo_raw import RAW_EXT
    from PIL import Image
    if is_raw(path):
        import rawpy
        with rawpy.imread(str(path)) as r:
            a=r.postprocess(use_camera_wb=True,no_auto_bright=False,output_bps=16,output_color=rawpy.ColorSpace.sRGB,user_flip=0)
        return a,True
    with open_image(path) as im: return np.array(im.convert('RGB')),False

def dialog(parent,path):
    from PySide6.QtCore import QThread,Signal
    from PySide6.QtWidgets import QDialog,QVBoxLayout,QHBoxLayout,QLabel,QCheckBox,QPushButton,QPlainTextEdit,QMessageBox,QSizePolicy
    d=QDialog(parent); d.setWindowTitle('Test 54a – Objektivkorrektur'); d.setSizeGripEnabled(True); d.setMinimumSize(0,0)
    layout=QVBoxLayout(d); top=QHBoxLayout(); layout.addLayout(top)
    checks=[]
    for name in ('Verzeichnung','Chromatische Aberration','Vignettierung','JPEG-Korrektur erzwingen'):
        c=QCheckBox(name); c.setChecked(len(checks)<3); checks.append(c); top.addWidget(c)
    start=QPushButton('Berechnen'); top.addWidget(start)
    row=QHBoxLayout(); layout.addLayout(row,1); views=[]
    for name in ('Ohne Objektivkorrektur','Mit Objektivkorrektur'):
        col=QVBoxLayout(); row.addLayout(col,1); col.addWidget(QLabel(name)); v=type(parent.views[0])(); views.append(v); v.setMinimumSize(0,0); v.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Ignored); col.addWidget(v,1)
    info=QPlainTextEdit(); info.setReadOnly(True); info.setFixedHeight(95); layout.addWidget(info)
    lock=False; worker=None; reference=None; data=None
    def sync(src):
        nonlocal lock
        if lock:return
        lock=True
        try:
            dst=views[1] if src is views[0] else views[0]; dst.setTransform(src.transform()); dst.centerOn(src.mapToScene(src.viewport().rect().center()))
        finally:lock=False
    for v in views:v.changed.connect(sync)
    zoom=QHBoxLayout(); layout.insertLayout(1,zoom)
    def setzoom(z):
        v=views[0]; center=v.mapToScene(v.viewport().rect().center())
        if z: v.resetTransform(); v.scale(z,z); v.centerOn(center)
        else:v.fit()
        sync(v)
    for z in (0,1,2,4):
        btn=QPushButton('Einpassen' if not z else f'{z*100} %'); zoom.addWidget(btn); btn.clicked.connect(lambda _,z=z:setzoom(z))
    class Worker(QThread):
        result=Signal(object); error=Signal(str)
        def run(self):
            try:
                ref=reference if reference is not None else load_reference(path)
                meta=data if data is not None else metadata(path)
                b,log=correct(ref[0],meta,self.flags[:3],ref[1],self.flags[3]); self.result.emit((ref,meta,b,log))
            except Exception as e:self.error.emit(str(e))
    def show(result):
        nonlocal reference,data,lock
        first=reference is None; reference,data,b,log=result
        v=views[0]; center=v.mapToScene(v.viewport().rect().center()); transform=v.transform(); lock=True
        try:
            if first:v.show_array(reference[0])
            views[1].show_array(b)
            if first:v.fit()
            else:v.setTransform(transform); v.centerOn(center)
        finally:lock=False
        sync(v); info.setPlainText(log+'\nSensororientierung; Randprüfung anhand der Abbildungskoordinaten.')
    def launch():
        nonlocal worker
        if worker and worker.isRunning():return
        start.setEnabled(False); info.setPlainText('Berechnung läuft …'); worker=Worker(d); worker.flags=tuple(c.isChecked() for c in checks); worker.result.connect(show); worker.error.connect(lambda s:info.setPlainText('Keine Korrektur: '+s)); worker.finished.connect(lambda:start.setEnabled(True)); worker.start()
    screen=parent.screen().availableGeometry()
    d.resize(min(1400,int(screen.width()*.94)),min(850,int(screen.height()*.88)))
    d.move(screen.center()-d.rect().center())
    start.clicked.connect(launch); launch(); d.exec()
    if worker and worker.isRunning():worker.wait()
