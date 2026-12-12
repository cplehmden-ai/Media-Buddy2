"""Experimental color negative development; separate from monochrome/retouch."""
from photo_formats import is_raw, open_image
import numpy as np
import cv2
from PIL import Image, ImageOps
from .photo_raw import RAW_EXT
from .photo_negative import rectify
from .photo_temperature import temperature

METHODS=('Farbe: Automatische Maske','Farbe: Referenzmaske')

def exposure_time(path):
    try:
        with open_image(path) as im:
            ex=im.getexif(); t=ex.get_ifd(34665).get(33434,ex.get(33434))
            if t and float(t)>0: return float(t)
    except Exception: pass
    if is_raw(path):
        try:
            import rawpy
            with rawpy.imread(str(path)) as raw:
                t=float(raw.other.shutter)
                if t>0: return t
        except Exception: pass
    return None

def linear(a):
    a=a.astype(np.float32)/np.iinfo(a.dtype).max
    return np.where(a<=.04045,a/12.92,((a+.055)/1.055)**2.4)

def load_color(path):
    if is_raw(path):
        import rawpy
        with rawpy.imread(str(path)) as raw:
            a=raw.postprocess(output_bps=16,no_auto_bright=True,use_camera_wb=True,gamma=(1,1),output_color=rawpy.ColorSpace.sRGB)
        crop,d=rectify(a); return crop.astype(np.float32)/65535,d+' | RAW linear'
    with open_image(path) as im: a=np.array(ImageOps.exif_transpose(im).convert('RGB'))
    crop,d=rectify(a); return linear(crop),d+' | JPEG sRGB linearisiert (Näherung)'

def reference_mask(path):
    a,d=load_color(path)
    if d.startswith('WARNUNG'): raise ValueError('Maskenreferenz: Rahmen nicht erkannt')
    h,w=a.shape[:2]; tiles=[]
    for y in range(1,7):
        for x in range(1,7):
            tile=a[y*h//8:(y+1)*h//8,x*w//8:(x+1)*w//8].reshape(-1,3)
            med=np.median(tile,axis=0); spread=np.mean(np.std(tile,axis=0)/np.maximum(med,.001))
            if spread<.12: tiles.append((float(np.mean(med)),med))
    if not tiles: raise ValueError('Keine gleichmäßige Maskenfläche gefunden')
    tiles.sort(key=lambda t:t[0],reverse=True)
    return np.median([t[1] for t in tiles[:3]],axis=0)

def develop_color(a,detail,method,limit,strength,saturation,warmth,mask=None,t=None,tr=None):
    sample=a[::3,::3].reshape(-1,3)
    auto=np.percentile(sample,99.5,axis=0)
    if method==METHODS[1] and mask is not None:
        base=np.asarray(mask,dtype=np.float32)
        if t and tr: base=base*t/tr; detail+=' | Zeitkorrektur %.3f'%(tr/t)
        else: detail+=' | Zeit unbekannt: nur Maskenfarbverhältnis'
        detail+=' | Referenzmaske'
    else:
        base=auto; detail+=' | Automatische Maske' + (' (keine Referenz)' if method==METHODS[1] else '')
    density=-np.log10(np.maximum(a,1e-5)/np.maximum(base,1e-5))
    ds=density[::3,::3].reshape(-1,3)
    lo=np.percentile(ds,.5,axis=0); hi=np.percentile(ds,99.5,axis=0)
    # Automatic channel endpoints; reference retains some relative color offsets.
    if method==METHODS[1] and mask is not None:
        lo=.65*lo+.35*np.mean(lo)
    span=np.maximum(hi-lo,.08); common=max(float(np.mean(span)),.08)
    span=.75*span+.25*common
    p=np.clip((density-lo)/span,0,1)
    neutral=np.clip((density-np.mean(lo))/common,0,1)
    p=neutral+(p-neutral)*strength/100
    p=np.clip(p,0,1)**.8
    h,w=p.shape[:2]
    if limit and max(h,w)>limit:
        s=limit/max(h,w); p=cv2.resize(p,(round(w*s),round(h*s)),interpolation=cv2.INTER_AREA)
    if saturation:
        hsv=cv2.cvtColor(p.astype(np.float32),cv2.COLOR_RGB2HSV); hsv[:,:,1]=np.clip(hsv[:,:,1]*(1+saturation/100),0,1); p=cv2.cvtColor(hsv,cv2.COLOR_HSV2RGB)
    out=temperature(np.rint(p*65535).astype(np.uint16),warmth)
    detail+=' | Maske RGB '+ '/'.join(f'{v:.3f}' for v in base)+' | Dichtebereich '+ '/'.join(f'{v:.2f}' for v in span)
    return out,detail

# Test 31: separate experimental path, retaining Test 30 verbatim.
METHODS += ('Farbe: Test 31 adaptiv','Farbe: Test 32 adaptiv','Farbe: Test 33 adaptiv')

def load_color31(path,crop_frame=True):
    if is_raw(path):
        import rawpy
        with rawpy.imread(str(path)) as raw:
            a=raw.postprocess(output_bps=16,no_auto_bright=True,use_camera_wb=True,gamma=(1,1),output_color=rawpy.ColorSpace.sRGB)
        if not crop_frame: return a.astype(np.float32)/65535, "RAW linear"
        # Gamma-encoded detection proxy, identical geometry to linear data.
        proxy=np.rint((a.astype(np.float32)/65535)**.45*65535).astype(np.uint16)
        # Use the same rectification on the proxy, then recover linear values.
        crop,d=rectify(proxy)
        if d.startswith('WARNUNG'):
            crop,d=rectify(a)
            return crop.astype(np.float32)/65535,d+' | RAW linear'
        return (crop.astype(np.float32)/65535)**(1/.45),d+' | RAW linear (Gamma-Rahmensuche)'
    if not crop_frame:
        with open_image(path) as im: return linear(np.array(ImageOps.exif_transpose(im).convert("RGB"))), "JPEG linear"
    return load_color(path)

def develop31(a,detail,limit,strength,saturation,warmth,mask=None,t=None,tr=None,tint=0,protected=False):
    fallback=protected and detail.startswith("WARNUNG")
    def inner(x):
        h,w=x.shape[:2]; dy,dx=int(h*.05),int(w*.05)
        return x[dy:h-dy,dx:w-dx]
    if fallback: detail+=" | T33 Analyse: Innenbereich 90 %, Ausgabe unverändert"
    sample=(inner(a) if fallback else a)[::3,::3].reshape(-1,3)
    auto=np.percentile(sample,99.5,axis=0)
    base=auto if mask is None else np.asarray(mask,dtype=np.float32)*(t/tr if t and tr else 1)
    density=-np.log10(np.maximum(a,1e-5)/np.maximum(base,1e-5))
    ds=(inner(density) if fallback else density)[::3,::3].reshape(-1,3)
    lo,hi=np.percentile(ds,[.5,99.5],axis=0)
    # Retain relative offsets, but bound them for mismatched film references.
    offset=np.clip(lo-np.mean(lo),-.12,.12)
    black=lo if mask is None else lo-.35*offset
    span=np.maximum(hi-lo,.08); common=float(np.mean(span))
    span=.85*span+.15*common
    p=np.clip((density-black)/span,0,1)
    neutral=np.clip((density-np.mean(lo))/common,0,1)
    p=np.clip(neutral+(p-neutral)*strength/100,0,1)**.8
    h,w=p.shape[:2]
    if limit and max(h,w)>limit:
        s=limit/max(h,w); p=cv2.resize(p,(round(w*s),round(h*s)),interpolation=cv2.INTER_AREA)
    lab=cv2.cvtColor(p.astype(np.float32),cv2.COLOR_RGB2LAB)
    L=lab[:,:,0]; A=lab[:,:,1]; B=lab[:,:,2]
    # Low-chroma, mid/high-light pixels only; do not neutralize dominant scene colors.
    la,aa,ba=(inner(L),inner(A),inner(B)) if fallback else (L,A,B)
    valid=(la>35)&(la<92)&(np.hypot(aa,ba)<18)
    shift=0.
    if np.mean(valid)>.04:
        shift=float(np.clip(-np.median(aa[valid])*.45,0,5))*strength/100
    A+=shift+tint*.4
    median=float(np.median(la)); lift=float(np.clip((42-median)*.12,0,5))*strength/100
    L+=lift*4*(L/100)*(1-L/100)
    p=np.clip(cv2.cvtColor(lab,cv2.COLOR_LAB2RGB),0,1)
    if saturation:
        hsv=cv2.cvtColor(p,cv2.COLOR_RGB2HSV); hsv[:,:,1]=np.clip(hsv[:,:,1]*(1+saturation/100),0,1); p=cv2.cvtColor(hsv,cv2.COLOR_HSV2RGB)
    detail+=f' | T31 {"Referenz" if mask is not None else "Auto"} | Grünkorrektur {shift:.2f} | Mittenton +{lift:.2f} | Tint {tint:+d}'
    return temperature(np.rint(p*65535).astype(np.uint16),warmth),detail
