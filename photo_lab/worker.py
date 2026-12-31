from app_paths import DATA_ROOT
from photo_formats import is_raw
import sys, shutil, subprocess, tempfile, time, json
from pathlib import Path
from PySide6.QtCore import Qt, QThread, Signal, QTimer
from PySide6.QtGui import QPixmap, QImage, QPainter, QPalette, QColor
from PySide6.QtWidgets import (QApplication,QMainWindow,QWidget,QVBoxLayout,QHBoxLayout,QLabel,QPushButton,QComboBox,QFileDialog,QGraphicsView,QGraphicsScene,QMessageBox,QCheckBox,QSpinBox,QPlainTextEdit,QSlider,QSizePolicy,QDoubleSpinBox)
from PIL import Image, ImageOps
import numpy as np
import cv2
from .photo_analysis import analyze, describe
from .photo_combined import combined, METHOD
from .photo_combined_v5 import combined as combined_v5, METHOD as METHOD_V5
from .photo_combined_v7 import combined as combined_v7, METHOD as METHOD_V7
from .photo_exposure import exposure, METHOD as METHOD_EXPOSURE
from .photo_combined_v8 import combined as combined_v8, METHOD as METHOD_V8
from .photo_temperature import temperature, tint_color
from .photo_noise import denoise, METHOD as METHOD_NOISE
from .photo_combined_v9 import combined as combined_v9, METHOD as METHOD_V9
from .photo_raw import load, RAW_EXT, IMAGE_EXT, RAW_MODES
from .photo_slide_color import correct as correct_slide_color
from .photo_orientation import Orientation, MODEL
from . import photo_retouch
from .photo_retouch import retouch
from .photo_sensor_dust import correct_sensor_dust
from .photo_negative import METHODS as NEG_METHODS, load_negative, develop
from .photo_color_negative import load_color31, develop31, METHODS as COLOR_METHODS, load_color, develop_color, reference_mask, exposure_time
CONFIG=(DATA_ROOT / 'photo_lab' / 'PhotoLab.json')

def proxy8(a):
    return ((a.astype(np.uint32)+128)//257).astype(np.uint8) if a.dtype==np.uint16 else a

def process(path, method, magick, sharpen, limit, strength=100, analysis=None, saturation=0, diagnostics=None, warmth=0, iso=0):
    a=path.copy()
    original=a.copy()
    if a.dtype==np.uint16 and method.startswith(("IM:","CV:")) and method not in (METHOD, METHOD_V5, METHOD_V7, METHOD_V8, METHOD_V9, METHOD_NOISE, METHOD_EXPOSURE):
        p=proxy8(a); b=process(p,method,magick,sharpen,limit,strength,analysis,saturation,diagnostics,warmth,iso)
        return np.clip(a.astype(np.int32)+(b.astype(np.int32)-p.astype(np.int32))*257,0,65535).astype(np.uint16)
    if method in ("CV: Adaptive CLAHE", "CV: Adaptive Gamma"): analysis=analysis or analyze(a)
    if method=="CV: Adaptive CLAHE": strength=round(strength*analysis["strength"]/100)
    if method in (METHOD_NOISE, METHOD_V9):
        if method==METHOD_NOISE: a,detail,_=denoise(a,strength,iso)
        else: a,detail=combined_v9(a,strength,iso)
        if diagnostics is not None: diagnostics.append(detail)
        strength=100
    elif method in (METHOD, METHOD_V5, METHOD_V7, METHOD_V8):
        a, detail={METHOD:combined, METHOD_V5:combined_v5, METHOD_V7:combined_v7, METHOD_V8:combined_v8}[method](a,strength)
        if diagnostics is not None: diagnostics.append(detail)
        strength=100  # Combined stages already apply the user intensity.
    elif method==METHOD_EXPOSURE:
        a,detail=exposure(a,strength)
        if diagnostics is not None: diagnostics.append(detail)
        strength=100
    elif method.startswith('IM:'):
        raise ValueError('Legacy ImageMagick comparison methods are not supported')
    elif method.startswith('CV:') and strength:
        lab=cv2.cvtColor(a,cv2.COLOR_RGB2LAB); l,aa,b=cv2.split(lab)
        if method in ('CV: CLAHE','CV: Adaptive CLAHE'): l=cv2.createCLAHE(clipLimit=2.0,tileGridSize=(8,8)).apply(l)
        elif method=="CV: Adaptive Gamma":
            l=np.rint(255*(l.astype(np.float32)/255)**analysis["gamma"]).astype(np.uint8)
        else:
            lo,hi=np.percentile(l,[0.5,99.5]); l=np.clip((l.astype(np.float32)-lo)*255/max(hi-lo,1),0,255).astype(np.uint8) if hi-lo>1 else l
        a=cv2.cvtColor(cv2.merge((l,aa,b)),cv2.COLOR_LAB2RGB)
    if strength<100: a=cv2.addWeighted(original,1-strength/100,a,strength/100,0)
    if saturation:
        hsv=cv2.cvtColor(a.astype(np.float32)/np.iinfo(a.dtype).max,cv2.COLOR_RGB2HSV)
        hsv[:,:,1]=np.clip(hsv[:,:,1]*(1+saturation/100),0,1)
        a=np.rint(np.clip(cv2.cvtColor(hsv,cv2.COLOR_HSV2RGB),0,1)*np.iinfo(a.dtype).max).astype(a.dtype)
    if warmth: a=temperature(a,warmth)
    if sharpen: a=cv2.addWeighted(a,1.5,cv2.GaussianBlur(a,(0,0),1),-0.5,0)
    return a

class Worker(QThread):
    result=Signal(object); error=Signal(str)
    def __init__(self,path,settings): super().__init__(); self.path=path; self.settings=settings; self.retouch_settings=None; self.color_reference=None; self.tints=(0,0,0)
    def run(self):
        try:
            results=[]
            cache={}
            iso=0
            try:
                with Image.open(self.path) as im: iso=int(im.getexif().get_ifd(34665).get(34855, im.getexif().get(34855,0)))
            except Exception: pass
            if not iso and is_raw(self.path):
                try:
                    import rawpy
                    with rawpy.imread(str(self.path)) as raw: iso=int(raw.other.iso_speed)
                except Exception: pass
            engine=None
            orientation_error=None
            try: engine=Orientation()
            except Exception as e: orientation_error=str(e)
            def orient(a):
                if engine is None: return a, "KI nicht verfügbar: "+orientation_error
                try: return engine.orient(a)
                except Exception as e: return a, "KI-Fehler – unverändert: "+str(e)
            if self.retouch_settings is not None:
                mode,sensitivity,diagnostics=self.retouch_settings
                _,method,magick,sharp,limit,strength,saturation,warmth,rawmode,ev=self.settings[-1]
                t=time.monotonic()
                detection=None
                if mode==3:
                    source,d=load_color31(self.path)
                    mask_ref=reference_mask(self.color_reference) if self.color_reference else None
                    tr=exposure_time(self.color_reference) if self.color_reference else None
                    et=exposure_time(self.path)
                    detection,base_detail=develop31(source,d,0,100,0,0,mask_ref,et,tr,10,protected=True)
                    if (strength,saturation,warmth,self.tints[2])==(100,0,0,0):
                        a,d=detection,base_detail
                    else:
                        a,d=develop31(source,d,0,strength,saturation,warmth,mask_ref,et,tr,self.tints[2]+10,protected=True)
                    d+=f" | T32 Basis +10 / Manuell {self.tints[2]:+d} | Retusche: Farbnegativ (Verfahren B)"
                elif mode==1:
                    a,d=develop(load_negative(self.path,ev),NEG_METHODS[2],0,strength)
                else:
                    a,d=load(self.path,rawmode,ev,0)
                    details=[]
                    if "Positivrahmen erkannt" in d:
                        a,sd=correct_slide_color(a,strength); d+=" | "+sd
                    a=process(a,METHOD_V9,magick,False,0,strength,None,saturation,details,warmth,iso); d+='\n'+'\n'.join(details)
                if detection is not None:
                    detection,od=orient(detection)
                    # Apply exactly the same accepted orientation to the output.
                    rotations={'0°':0,'90° rechts':1,'180°':2,'90° links':3}
                    k=rotations.get(od.split(' | ')[0].removeprefix('KI: '),0) if od.endswith('angewendet') else 0
                    if k: a=np.ascontiguousarray(np.rot90(a,-k))
                    d+=' | R50 Erkennung: feste Basis (Tint +10, Optimierung 100 %)'
                else:
                    a,od=orient(a)
                inspection=[]
                p=proxy8(a)
                marked,repaired,mask,rd=retouch(proxy8(detection) if detection is not None else p,sensitivity,diagnostics,inspection if diagnostics else None,color_negative=(mode==3),compact_diagnostics=(mode==2),repair_rgb=p)
                if mode==2:
                    marked,repaired,mask,sd=correct_sensor_dust(p,marked,repaired,mask,sensitivity,inspection if diagnostics else None)
                    rd+= " | "+sd
                if a.dtype==np.uint16:
                    high=a.copy(); active=mask>0; high[active]=np.clip(a[active].astype(np.int32)+(repaired[active].astype(np.int32)-p[active].astype(np.int32))*257,0,65535).astype(np.uint16); repaired=high
                    rd+=" | 16 Bit: Reparatur aus 8-Bit-Maske/Delta"
                def finish(b):
                    h,w=b.shape[:2]; scale=min(1,limit/max(h,w)) if limit else 1
                    if scale<1: b=cv2.resize(b,(round(w*scale),round(h*scale)),interpolation=cv2.INTER_AREA)
                    return b
                results=[(i,finish(b),time.monotonic()-t,[d,od,rd] if i else [d,od]) for i,b in enumerate((a,marked,repaired))]
                self.result.emit((results,analyze(finish(a)),(a.shape[:2],inspection))); return
            for index,method,magick,sharp,limit,strength,saturation,warmth,rawmode,ev in self.settings:
                t=time.monotonic(); detail=[]
                if method in COLOR_METHODS:
                    if 'color' not in cache: cache['color']=load_color(self.path)
                    source,d=cache['color']; mask=None; tr=None
                    if method in COLOR_METHODS[1:] and self.color_reference:
                        mask=reference_mask(self.color_reference); tr=exposure_time(self.color_reference)
                    if method in COLOR_METHODS[2:]:
                        source,d=load_color31(self.path)
                        a,d=develop31(source,d,limit,strength,saturation,warmth,mask,exposure_time(self.path),tr,self.tints[index]+(10 if method in COLOR_METHODS[3:] else 0),protected=method==COLOR_METHODS[4])
                        if method in COLOR_METHODS[3:]: d+=f" | T32 Basis +10 / Manuell {self.tints[index]:+d}"
                    else:
                        a,d=develop_color(source,d,method,limit,strength,saturation,warmth,mask,exposure_time(self.path),tr)
                    if method in COLOR_METHODS[:2]: a=tint_color(a,self.tints[index])
                    a,od=orient(a)
                    if sharp: a=cv2.addWeighted(a,1.5,cv2.GaussianBlur(a,(0,0),1),-0.5,0)
                    if not results: main_analysis=analyze(a)
                    results.append((index,a,time.monotonic()-t,[d,od])); continue
                if method in NEG_METHODS:
                    key=('negative',ev)
                    if key not in cache: cache[key]=load_negative(self.path,ev)
                    a,d=develop(cache[key],method,limit,strength)
                    a,od=orient(a); d+="\n"+od
                    if sharp: a=cv2.addWeighted(a,1.5,cv2.GaussianBlur(a,(0,0),1),-0.5,0)
                    if not results: main_analysis=analyze(a)
                    results.append((index,a,time.monotonic()-t,[d])); continue
                native=method in (METHOD_NOISE,METHOD_V9)
                load_limit=0 if native else limit
                key=(rawmode,ev,load_limit) if is_raw(self.path) else (load_limit,)
                if key not in cache: cache[key]=load(self.path,rawmode,ev,load_limit)
                source,source_detail=cache[key]
                if not is_raw(self.path) and "Positivrahmen erkannt" not in source_detail:
                    if "analysis" not in cache:
                        with Image.open(self.path) as im:
                            im=ImageOps.exif_transpose(im).convert("RGB"); im.thumbnail((1024,1024),Image.Resampling.LANCZOS); cache["analysis"]=analyze(np.array(im))
                    analysis=cache["analysis"]
                else:
                    h,w=source.shape[:2]; scale=min(1,1024/max(h,w))
                    analysis=analyze(cv2.resize(source,(max(1,round(w*scale)),max(1,round(h*scale))),interpolation=cv2.INTER_AREA))
                if index==0 or not results: main_analysis=analysis
                if "Positivrahmen erkannt" in source_detail and method==METHOD_V9:
                    source,sd=correct_slide_color(source,strength); detail.append(sd)
                a=process(source,method,magick,False,limit,strength,analysis,saturation,detail,warmth,iso)
                if native and limit and max(a.shape[:2])>limit:
                    h,w=a.shape[:2]; scale=limit/max(h,w)
                    a=cv2.resize(a,(max(1,round(w*scale)),max(1,round(h*scale))),interpolation=cv2.INTER_AREA)
                if index:
                    a=tint_color(a,self.tints[index])
                    a,od=orient(a); detail.append(od)
                    if sharp: a=cv2.addWeighted(a,1.5,cv2.GaussianBlur(a,(0,0),1),-0.5,0)
                if source_detail: detail.insert(0,source_detail)
                results.append((index,a,time.monotonic()-t,detail))
            self.result.emit((results,main_analysis))
        except Exception as e: self.error.emit(str(e))

