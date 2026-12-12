import cv2
import numpy as np
from .photo_analysis import analyze
from .photo_combined import combined as v6

METHOD = 'CV: Kombinierte Automatik V7'

def ramp(x, lo, hi):
    t=float(np.clip((x-lo)/(hi-lo),0,1))
    return t*t*(3-2*t)

def protection(rgb, d):
    h,w=rgb.shape[:2]; s=min(1,512/max(h,w))
    a=cv2.resize(rgb,(max(1,round(w*s)),max(1,round(h*s))),interpolation=cv2.INTER_AREA) if s<1 else rgb
    if a.dtype==np.uint16: a=((a.astype(np.uint32)+128)//257).astype(np.uint8)
    l=cv2.cvtColor(a,cv2.COLOR_RGB2LAB)[:,:,0].astype(np.float32)/255
    smooth=cv2.GaussianBlur(l,(0,0),2)
    def connected(mask):
        n,labels,stats,_=cv2.connectedComponentsWithStats(mask.astype(np.uint8),8)
        return float(stats[1:,cv2.CC_STAT_AREA].max()/mask.size) if n>1 else 0.
    dark=(smooth<.16)
    bright=(smooth>.65)
    dc=connected(dark); bc=connected(bright)
    outside=l[~dark]
    subject=float(np.percentile(outside,90)) if outside.size else 0.
    high=(ramp(d['median'],.60,.74)*ramp(d['p1'],.18,.34)*ramp(d['p99'],.85,.94)*ramp(bc,.20,.55)*(1-ramp(d['bright_flat'],.18,.55))*(1-ramp(d['white'],.005,.03)))
    # Smooth dark regions and low overall texture are evidence, not proof, of low key.
    low=(ramp(d['dark'],.30,.52)*ramp(dc,.15,.42)*(1-ramp(d['local'],.025,.038))*ramp(d['flat_share'],.25,.40)*ramp(subject,.22,.38))
    return high,low,dc,bc,subject

def combined(rgb,strength=100):
    d=analyze(rgb)
    high,low,dc,bc,subject=protection(rgb,d)
    # Retain the tested V6 pipeline; reduce its individual stage intensities via its existing strength control.
    effective=float(np.clip(strength,0,100))*(1-max(.72*high,.95*low))
    a,detail=v6(rgb,effective)
    return a,detail+f' | Schutz H {high*100:.0f}% / L {low*100:.0f}% | Effektiv {effective:.0f}% | Dunkelfläche {dc*100:.0f}% | Hellfläche {bc*100:.0f}% | Rest P90 {subject*100:.0f}%'
