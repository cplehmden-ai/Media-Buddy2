"""Experimental exposure adjustment for rendered sRGB images."""
import numpy as np
import cv2
from .photo_analysis import analyze
from .photo_combined_v7 import protection, ramp

METHOD = 'CV: Automatische Belichtung'

def exposure(rgb, strength=100):
    d=analyze(rgb)
    high,low,*_=protection(rgb,d)
    h,w=rgb.shape[:2]
    scale=min(1,1024/max(h,w))
    sample=cv2.resize(rgb,(max(1,round(w*scale)),max(1,round(h*scale))),interpolation=cv2.INTER_AREA) if scale<1 else rgb
    lut=np.arange(np.iinfo(rgb.dtype).max+1,dtype=np.float32)/np.iinfo(rgb.dtype).max
    lut=np.where(lut<=.04045,lut/12.92,((lut+.055)/1.055)**2.4)
    lin=lut[sample]
    peak=float(np.percentile(lin.max(axis=2),99.5))
    # Lift genuinely dim images with headroom; reduce very bright, unprotected images.
    up=ramp(.50-d['median'],.03,.35)
    down=ramp(d['median'],.72,.90)
    headroom=max(0.,float(np.log2(.95/max(peak,1e-6))))
    ev=min(2.,headroom)*up - .8*down
    ev*= (1-max(high,low))*float(np.clip(strength,0,100))/100
    if abs(ev)<.01: return rgb.copy(),f'Belichtung +0.00 EV | Schutz H {high*100:.0f}% / L {low*100:.0f}%'
    # Common gain per pixel, capped at the first channel reaching white.
    # Existing clipped channels cannot be reconstructed.
    out=np.empty_like(rgb)
    gain=2**ev
    for start in range(0,h,256):
        a=lut[rgb[start:start+256]]
        factor=np.minimum(gain,1/np.maximum(a.max(axis=2,keepdims=True),1e-8))
        a=np.clip(a*factor,0,1)
        a=np.where(a<=.0031308,12.92*a,1.055*a**(1/2.4)-.055)
        out[start:start+256]=np.rint(a*np.iinfo(rgb.dtype).max).astype(rgb.dtype)
    return out,f'Belichtung {ev:+.2f} EV | Schutz H {high*100:.0f}% / L {low*100:.0f}% | Lichterreserve {headroom:.2f} EV'
