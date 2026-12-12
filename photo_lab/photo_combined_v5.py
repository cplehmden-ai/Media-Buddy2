import cv2
import numpy as np
from .photo_analysis import analyze

METHOD = 'CV: Kombinierte Automatik'

def luminance(rgb, transform):
    lab=cv2.cvtColor(rgb.astype(np.float32)/np.iinfo(rgb.dtype).max,cv2.COLOR_RGB2LAB)
    lab[:,:,0]=np.clip(transform(lab[:,:,0]/100),0,1)*100
    return np.rint(np.clip(cv2.cvtColor(lab,cv2.COLOR_LAB2RGB),0,1)*np.iinfo(rgb.dtype).max).astype(rgb.dtype)

def combined(rgb, strength=100):
    d=analyze(rgb); k=np.clip(strength/100,0,1)
    # Conservative stretch; retain headroom and avoid forcing black/white endpoints.
    lo=min(d['p1'],.12); hi=max(d['p99'],.35)
    amount=float(k*np.clip((.88-d['span'])/.5,0,.85))
    if d['span']<.04: amount=0.
    # Do not force dark scenes to full brightness.
    if d['median']<.12: amount=min(amount,.65)
    a=rgb.copy()
    if amount>0:
        a=luminance(a,lambda l:(1-amount)*l+amount*np.clip((l-lo)/max(hi-lo,.1),0,1))
    g=1+(analyze(a)['gamma']-1)*k
    if abs(g-1)>.001: a=luminance(a,lambda l:l**g)
    post=analyze(a); c=post['strength']/100*k
    if c>0:
        clahe=cv2.createCLAHE(clipLimit=2.,tileGridSize=(8,8))
        a=luminance(a,lambda l:(1-c)*l+c*np.clip(l+(clahe.apply(np.rint(l*255).astype(np.uint8)).astype(np.float32)-np.rint(l*255))/255,0,1))
    # Compensate only lost saturation, weighted toward meaningful colors.
    hsv0=cv2.cvtColor(rgb.astype(np.float32)/np.iinfo(rgb.dtype).max,cv2.COLOR_RGB2HSV)
    hsv=cv2.cvtColor(a.astype(np.float32)/np.iinfo(rgb.dtype).max,cv2.COLOR_RGB2HSV)
    mask=(hsv0[:,:,1]>.12)&(hsv0[:,:,2]>.12)&(hsv0[:,:,2]<.98)
    boost=0.
    if mask.any() and d['saturation']>.12:
        s0=float(hsv0[:,:,1][mask].mean()); s1=float(hsv[:,:,1][mask].mean())
        boost=float(np.clip(s0/max(s1,.01)-1,0,.25))*k
        if boost>0:
            hsv[:,:,1]=np.clip(hsv[:,:,1]*(1+boost),0,1)
            a=np.rint(np.clip(cv2.cvtColor(hsv,cv2.COLOR_HSV2RGB),0,1)*np.iinfo(rgb.dtype).max).astype(rgb.dtype)
    return a, f'Tonwerte {amount*100:.0f} % | Gamma {g:.2f} | CLAHE {c*100:.0f} % | Farbe +{boost*100:.0f} %'
