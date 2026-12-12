"""Experimental tonal cast correction, only for confirmed framed positives."""
import cv2
import numpy as np


def correct(rgb, strength=100):
    h,w=rgb.shape[:2]
    scale=min(1,768/max(h,w))
    small=cv2.resize(rgb,(max(1,round(w*scale)),max(1,round(h*scale))),interpolation=cv2.INTER_AREA)
    lab=cv2.cvtColor(small.astype(np.float32)/np.iinfo(rgb.dtype).max,cv2.COLOR_RGB2LAB)
    l=lab[:,:,0]; ab=lab[:,:,1:]; c=np.linalg.norm(ab,axis=2)
    def estimate(lo,hi,min_share):
        mask=(l>=lo)&(l<hi)&(c<24)
        share=mask.mean()
        if share<min_share: return np.zeros(2),0.,share
        vals=ab[mask]; med=np.median(vals,axis=0)
        spread=np.median(np.linalg.norm(vals-med,axis=1))
        confidence=float(np.clip((share-min_share)/.12,0,1)*np.clip((10-spread)/7,0,1)*np.clip((np.linalg.norm(med)-2)/4,0,1))
        return np.clip(med,-14,14),confidence,share
    hi,hc,hs=estimate(max(65,float(np.percentile(l,65))),98,.08)
    mid,mc,ms=estimate(35,65,.10)
    # Midtone reference is ambiguous unless its cast differs from highlights.
    # Avoid treating ordinary warm skin as a neutral reference.
    if mid[0]<3 or mid[1]>2 or hi[0]>-2 or hc<.35: mc=0.
    hc*=.85; mc*=.40
    factor=float(np.clip(strength/100,0,1))
    info=f'Diafarbe T49 | Licht a/b {hi[0]:+.1f}/{hi[1]:+.1f}, Anteil {hs:.0%}, Korrektur {hc*factor:.0%} | Mitte a/b {mid[0]:+.1f}/{mid[1]:+.1f}, Anteil {ms:.0%}, Korrektur {mc*factor:.0%}'
    if not factor or max(hc,mc)<.02: return rgb,info
    out=np.empty_like(rgb)
    for y in range(0,h,256):
        block=cv2.cvtColor(rgb[y:y+256].astype(np.float32)/np.iinfo(rgb.dtype).max,cv2.COLOR_RGB2LAB)
        lum=block[:,:,0]
        t=np.clip((lum-55)/30,0,1); t=t*t*(3-2*t)
        m=np.clip((lum-12)/23,0,1)*(1-t)
        chroma=np.linalg.norm(block[:,:,1:],axis=2)
        guard=np.clip((45-chroma)/20,0,1)
        block[:,:,1:]-=factor*guard[:,:,None]*(t[:,:,None]*hc*hi+m[:,:,None]*mc*mid)
        out[y:y+256]=np.rint(np.clip(cv2.cvtColor(block,cv2.COLOR_LAB2RGB),0,1)*np.iinfo(rgb.dtype).max).astype(rgb.dtype)
    return out,info
