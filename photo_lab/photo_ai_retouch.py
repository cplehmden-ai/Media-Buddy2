"""Experimental R69: Spotless Film probability mask, CPU only."""
from photo_model_manager import model_path
from functools import lru_cache
import time
import cv2
import numpy as np
from PIL import Image

def session(path=None):
    if path is None:
        path=model_path('dust')
    return _session(str(path))

@lru_cache(maxsize=1)
def _session(path):
    import onnxruntime as ort
    return ort.InferenceSession(path, providers=['CPUExecutionProvider'])

def probability(rgb, tiled=False, infer=None):
    g=np.asarray(Image.fromarray(rgb).convert('L')); h,w=g.shape
    if infer is None:
        s=session(); name=s.get_inputs()[0].name
        def infer(tile):
            return s.run(None,{name:tile.astype(np.float32)[None,None]})[0][0,0]
    def run(tile):
        p=np.asarray(infer(tile),dtype=np.float32)
        if p.shape!=(1024,1024) or not np.isfinite(p).all() or p.min()<0 or p.max()>1: raise ValueError('Ungültige KI-Wahrscheinlichkeitsmaske')
        return p
    if not tiled:
        p=run(np.asarray(Image.fromarray(g).resize((1024,1024),Image.Resampling.BILINEAR)))
        return cv2.resize(p,(w,h),interpolation=cv2.INTER_LINEAR),1
    def starts(n):
        end=max(0,n-1024); return sorted(set(list(range(0,end+1,512))+[end]))
    accum=np.zeros((h,w),np.float32); weights=np.zeros_like(accum)
    ramp=np.maximum(.01,np.hanning(1024)).astype(np.float32); window=ramp[:,None]*ramp[None,:]
    count=0
    for y in starts(h):
        for x in starts(w):
            tile=g[y:y+1024,x:x+1024]; th,tw=tile.shape
            p=run(np.pad(tile,((0,1024-th),(0,1024-tw)),mode='edge'))[:th,:tw]
            wt=window[:th,:tw]; accum[y:y+th,x:x+tw]+=p*wt; weights[y:y+th,x:x+tw]+=wt; count+=1
            print(f'KI-Kachel {count}: {x}, {y}',flush=True)
    return accum/weights,count

def probability_quarter(rgb, infer=None):
    g=Image.fromarray(rgb).convert('L'); w,h=g.size
    small=np.asarray(g.resize((max(1,round(w/4)),max(1,round(h/4))),Image.Resampling.BILINEAR))
    sh,sw=small.shape
    if infer is None:
        sess=session(); name=sess.get_inputs()[0].name
        def infer(tile):
            return sess.run(None,{name:tile.astype(np.float32)[None,None]})[0][0,0]
    def starts(n):
        end=max(0,n-1024); return sorted(set(range(0,end+1,768))|{end})
    acc=np.zeros((sh,sw),np.float32); weights=np.zeros_like(acc)
    ramp=np.maximum(.05,np.hanning(1024)).astype(np.float32); window=ramp[:,None]*ramp[None,:]
    count=0
    for y in starts(sh):
        for x in starts(sw):
            tile=small[y:y+1024,x:x+1024]; th,tw=tile.shape
            inp=np.pad(tile,((0,1024-th),(0,1024-tw)),mode='reflect' if min(th,tw)>1 else 'edge')
            p=np.asarray(infer(inp),np.float32)
            if p.shape!=(1024,1024) or not np.isfinite(p).all() or p.min()<0 or p.max()>1: raise ValueError('Ungültige KI-Ausgabe')
            wt=window[:th,:tw]; acc[y:y+th,x:x+tw]+=p[:th,:tw]*wt; weights[y:y+th,x:x+tw]+=wt; count+=1
            print(f'KI 1:4 Kachel {count}: {x}, {y}',flush=True)
    return cv2.resize(acc/weights,(w,h),interpolation=cv2.INTER_LINEAR),count


def retouch_ai(rgb,target,sensitivity,tiled,show_mask,quarter=False, exclude_mask=None, protect_eyes=False):
    from .photo_retouch import repair_mask68
    t=time.monotonic(); threshold=max(0.005,1-sensitivity/100)
    if sensitivity:
        prob,count=probability_quarter(rgb) if quarter else probability(rgb,tiled); mask=(prob>threshold).astype(np.uint8)*255
        if quarter: mask=cv2.dilate(mask,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(5,5)))
        peak=float(prob.max()); del prob
    else: mask=np.zeros(rgb.shape[:2],np.uint8); count=0; peak=0.
    detection_time=time.monotonic()-t; t=time.monotonic()
    used=np.count_nonzero(mask); fraction=used/mask.size
    eye_detail=''
    if protect_eyes and used and fraction<=.05:
        from .photo_eye_protection import protect_eye_reflections
        mask,protected,pixels,regions=protect_eye_reflections(rgb,mask)
        eye_detail=f' | R74 Augenschutz: {protected} Kandidaten / {pixels} Pixel | {regions}'
    # Experimental safety stop; still show the raw detection.
    if fraction>.05:
        repaired=target.copy(); applied=np.zeros_like(mask); warning=' | Reparatur gesperrt: >5% Maskenfläche'
    else:
        applied=mask.copy()
        if exclude_mask is not None: applied[exclude_mask>0]=0
        repaired=repair_mask68(target,applied); warning=''
    marked=np.repeat(mask[:,:,None],3,axis=2) if show_mask else target.copy()
    if not show_mask: marked[mask>0]=(255,40,40)
    return marked,repaired,applied,f'KI R73 {"1:4" if quarter else "Standard"} | {count} Durchläufe | Schwelle {threshold:.3f} | Maximum {peak:.5f} | {used} Maskenpixel ({fraction:.3%}) | {np.count_nonzero(applied)} reparierte KI-Pixel | Erkennung {detection_time:.2f} s | Reparatur {time.monotonic()-t:.2f} s'+warning+eye_detail


def diagnose_crop(rgb, center=False, infer=None):
    g=np.asarray(Image.fromarray(rgb).convert('L'))
    h,w=g.shape
    x=max(0,(w-1024)//2) if center else 0
    y=max(0,(h-1024)//2) if center else 0
    crop=g[y:y+1024,x:x+1024]
    ch,cw=crop.shape
    tile=np.pad(crop,((0,1024-ch),(0,1024-cw)),mode='edge')
    if infer is None:
        s=session(); name=s.get_inputs()[0].name
        def infer(tile):
            return s.run(None,{name:tile.astype(np.float32)[None,None]})[0][0,0]
    images=[np.repeat(crop[:,:,None],3,axis=2)]
    reports=[f'KI R69 Diagnose | Ausschnitt x={x}, y={y}, {cw} x {ch} | Eingang 0..255 | keine Reparatur']
    for label,inp in [('Positiv',tile),('Invertiert',255-tile)]:
        t=time.monotonic(); p=np.asarray(infer(inp),np.float32)
        if p.shape!=(1024,1024) or not np.isfinite(p).all() or p.min()<0 or p.max()>1: raise ValueError('Ungültige KI-Ausgabe')
        p=p[:ch,:cw]; peak=float(p.max()); low=float(p.min())
        report=f'{label}: {time.monotonic()-t:.2f} s | min={low:.7f} max={peak:.7f} mean={p.mean():.7f} | P99={np.percentile(p,99):.7f} | >0.1: {np.count_nonzero(p>.1)} | >0.5: {np.count_nonzero(p>.5)} | Eingang min={inp.min()} max={inp.max()}'
        reports.append(report)
        vis=np.rint((p-low)*255/(peak-low)).clip(0,255).astype(np.uint8) if peak>low else np.zeros_like(crop)
        images.append(np.repeat(vis[:,:,None],3,axis=2))
    print('\n'.join(reports),flush=True)
    return images,reports


def diagnose_scales(rgb, center=False, infer=None):
    g=np.asarray(Image.fromarray(rgb).convert('L'))
    h,w=g.shape
    x=max(0,(w-1024)//2) if center else 0
    y=max(0,(h-1024)//2) if center else 0
    crop=g[y:y+1024,x:x+1024]; ch,cw=crop.shape
    tile=np.pad(crop,((0,1024-ch),(0,1024-cw)),mode='edge')
    if infer is None:
        sess=session(); name=sess.get_inputs()[0].name
        def infer(a):
            return sess.run(None,{name:a.astype(np.float32)[None,None]})[0][0,0]
    images=[np.repeat(crop[:,:,None],3,axis=2)]
    reports=[f'KI R70 | Ausschnitt x={x}, y={y}, {cw} x {ch} | keine Reparatur']
    for scale in (2,4):
        n=1024//scale
        small=np.asarray(Image.fromarray(tile).resize((n,n),Image.Resampling.BILINEAR))
        inp=np.pad(small,((0,1024-n),(0,1024-n)),mode='reflect')
        t=time.monotonic(); p=np.asarray(infer(inp),np.float32)
        if p.shape!=(1024,1024) or not np.isfinite(p).all() or p.min()<0 or p.max()>1: raise ValueError('Ungültige KI-Ausgabe')
        p=np.asarray(Image.fromarray(p[:n,:n]).resize((1024,1024),Image.Resampling.BILINEAR))[:ch,:cw]
        peak=float(p.max())
        reports.append(f'1:{scale} | {time.monotonic()-t:.2f} s | max={peak:.7f} mean={p.mean():.7f} | P99={np.percentile(p,99):.7f} | >0.1: {np.count_nonzero(p>.1)} | >0.5: {np.count_nonzero(p>.5)}')
        vis=np.rint(p*255/max(peak,1e-12)).clip(0,255).astype(np.uint8)
        images.append(np.repeat(vis[:,:,None],3,axis=2))
    print('\n'.join(reports),flush=True)
    return images,reports
