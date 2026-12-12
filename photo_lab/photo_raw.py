"""Experimental RAW input; never writes source files."""
from photo_formats import is_raw, open_image
from PIL import Image, ImageOps
import numpy as np
import cv2
import io
from .photo_positive_frame import crop, geometry, apply_geometry, describe
from photo_formats import RAW_EXT, IMAGE_EXT
RAW_MODES=['RAW: Neutral','RAW: Lichter erhalten','RAW: Lichter rekonstruieren','RAW: Kamera-Vorschau','RAW: Automatische Belichtung + Kamera-WB','RAW: Automatische Belichtung + Auto-WB','RAW: Automatische Belichtung + adaptiver WB (bisher)','RAW: Automatische Belichtung + adaptiver WB (Test 55)','RAW: Automatische Belichtung + adaptiver WB (Test 56)','RAW: Automatische Belichtung + adaptiver WB (Test 57)','RAW: Automatische Belichtung + adaptiver WB (Test 58)']

def load(path, mode, ev, limit, crop_frame=True, manual=None, manual_shape=None):
    from photo_geometry import perspective
    if not is_raw(path):
        with open_image(path) as im:
            im=ImageOps.exif_transpose(im).convert('RGB'); size=im.size
            a,frame=crop(np.array(im)) if crop_frame else (np.array(im), "")
            if manual_shape is not None and list(a.shape[:2])!=manual_shape: raise ValueError("Original geometry changed")
            if manual is not None: a=perspective(a,manual)
            if limit and max(a.shape[:2])>limit:
                if "Positivrahmen erkannt" not in frame:
                    im.thumbnail((limit,limit),Image.Resampling.LANCZOS); a=np.array(im)
                else:
                    h,w=a.shape[:2]; scale=limit/max(h,w); a=cv2.resize(a,(round(w*scale),round(h*scale)),interpolation=cv2.INTER_AREA)
            return a, f'Bilddatei | {size[0]} × {size[1]}'+(' | '+frame if frame else '')
    import rawpy
    with rawpy.imread(str(path)) as raw:
        if mode=='RAW: Kamera-Vorschau':
            thumb=raw.extract_thumb()
            if thumb.format==rawpy.ThumbFormat.JPEG:
                with Image.open(io.BytesIO(thumb.data)) as im: a=np.array(ImageOps.exif_transpose(im).convert('RGB'))
            else: a=np.asarray(thumb.data).copy()
            detail='Eingebettete Kamera-Vorschau (8 Bit)'
        else:
            new58=mode==RAW_MODES[10]
            new57=mode in (RAW_MODES[9],RAW_MODES[10])
            new56=mode in (RAW_MODES[8],RAW_MODES[9],RAW_MODES[10])
            conservative=mode in (RAW_MODES[7],RAW_MODES[8],RAW_MODES[9],RAW_MODES[10])
            adaptive=mode in (RAW_MODES[6],RAW_MODES[7],RAW_MODES[8],RAW_MODES[9],RAW_MODES[10])
            if adaptive: mode=RAW_MODES[4]
            highlight={'RAW: Neutral':0,'RAW: Lichter erhalten':1,'RAW: Lichter rekonstruieren':5,'RAW: Automatische Belichtung + Kamera-WB':0,'RAW: Automatische Belichtung + Auto-WB':0}[mode]
            a=raw.postprocess(use_camera_wb=(mode!='RAW: Automatische Belichtung + Auto-WB'),use_auto_wb=(mode=='RAW: Automatische Belichtung + Auto-WB'),no_auto_bright=(mode not in ('RAW: Automatische Belichtung + Kamera-WB','RAW: Automatische Belichtung + Auto-WB')),output_bps=16,output_color=rawpy.ColorSpace.sRGB,highlight_mode=highlight,exp_shift=2**ev,exp_preserve_highlights=1.0 if ev>0 else 0.0)
            detail=f'{mode} | 16 Bit entwickelt | {ev:+.2f} EV'
            if adaptive:
                diagnostics=[]
                geo=geometry(a,diagnostics) if crop_frame else None
                if manual_shape is not None and list(a.shape[:2])!=manual_shape: raise ValueError("Original geometry changed")
                a=perspective(a,manual) if manual is not None else apply_geometry(a,geo)
                from .photo_analysis import analyze
                from .photo_combined_v7 import ramp
                h,w=a.shape[:2]; scale=min(1,512/max(h,w))
                sample=(cv2.resize(a,(max(1,round(w*scale)),max(1,round(h*scale))),interpolation=cv2.INTER_AREA)//257).astype(np.uint8)
                d=analyze(sample)
                warm=ramp(d['balance'][1],2,8)*ramp(.35-d['median'],.05,.25)*ramp(d['dark'],.2,.5)
                mix=1-.75*warm
                b=raw.postprocess(use_auto_wb=True,use_camera_wb=False,no_auto_bright=False,output_bps=16,output_color=rawpy.ColorSpace.sRGB,highlight_mode=highlight,exp_shift=2**ev,exp_preserve_highlights=1.0 if ev>0 else 0.0)
                b=perspective(b,manual) if manual is not None else apply_geometry(b,geo)
                extra=''; lift=0.; mid57=False
                if conservative:
                    from .photo_white_balance import choose
                    preview=None
                    try:
                        thumb=raw.extract_thumb()
                        if thumb.format==rawpy.ThumbFormat.JPEG:
                            with Image.open(io.BytesIO(thumb.data)) as im:
                                preview=np.array(im.convert('RGB'))
                        else: preview=np.asarray(thumb.data).copy()
                    except Exception:
                        pass
                    if new56 and not (geo is not None and "Positivrahmen erkannt" in describe(geo,diagnostics)):
                        from .photo_white_balance import choose56
                        mix,extra,lift=choose56(a,b,preview)
                        mid57=new57
                    else:
                        mix,extra=choose(a,b,preview)
                    try:
                        wb=np.asarray(raw.camera_whitebalance,dtype=float)
                        extra+=' | Kamera-WB R/G/B: '+ '/'.join(f'{v/wb[1]:.3f}' for v in wb[:3]) if wb[1]>0 else ''
                    except Exception:
                        pass
                if mix>0: a=cv2.addWeighted(a,1-mix,b,mix,0)
                if mid57:
                    from .photo_white_balance import choose_lift57, lift_midtones57
                    lift,info=choose_lift57(a,preview)
                    if new58:
                        lift*=1.30
                        info+=f' | T58 Mittenton-Lift {lift:.2f} (130%)'
                    extra+=info
                    if lift>0: a=lift_midtones57(a,lift)
                elif lift>0:
                    from .photo_white_balance import lift_midtones
                    a=lift_midtones(a,lift)
                detail=f'RAW: Adaptiver WB | Auto-Anteil {mix*100:.0f}% | 16 Bit entwickelt | {ev:+.2f} EV' + (' | '+extra if extra else '')
    if mode=='RAW: Kamera-Vorschau' or not adaptive:
        a,frame=crop(a) if crop_frame else (a, "")
        if manual_shape is not None and list(a.shape[:2])!=manual_shape: raise ValueError("Original geometry changed")
        if manual is not None: a=perspective(a,manual)
    else:
        frame=describe(geo,diagnostics)
    if frame: detail+=' | '+frame
    h,w=a.shape[:2]; detail+=f' | {w} × {h}'
    if limit and max(h,w)>limit:
        scale=limit/max(h,w); a=cv2.resize(a,(max(1,round(w*scale)),max(1,round(h*scale))),interpolation=cv2.INTER_AREA)

    return a,detail
