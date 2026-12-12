import cv2
import numpy as np
from .photo_analysis import analyze

METHOD = 'CV: Kombinierte Automatik V6'

def luminance(rgb, transform):
    lab=cv2.cvtColor(rgb.astype(np.float32)/np.iinfo(rgb.dtype).max,cv2.COLOR_RGB2LAB)
    lab[:,:,0]=np.clip(transform(lab[:,:,0]/100),0,1)*100
    return np.rint(np.clip(cv2.cvtColor(lab,cv2.COLOR_LAB2RGB),0,1)*np.iinfo(rgb.dtype).max).astype(rgb.dtype)

def combined(rgb, strength=100, gamma_enabled=True):
    d=analyze(rgb); k=np.clip(strength/100,0,1)
    if k == 0: return rgb.copy(), 'Tonwerte 0 % | Gamma 1.00 | CLAHE 0 % | Farbe +0 %'
    # Stretch narrow, normally exposed ranges more strongly; preserve headroom.
    lo=d['p1']; hi=d['p99']
    amount=float(k*np.clip((.90-d['span'])/.42,0,.98))
    if d['span']<.04: amount=0.
    if d['median']<.12: amount=min(amount,.65*k); lo=min(lo,.12); hi=max(hi,.35)
    a=rgb.copy()
    if amount>0:
        a=luminance(a,lambda l:(1-amount)*l+amount*np.clip(.025+.95*(l-lo)/max(hi-lo,.1),0,1))
    g=1+(analyze(a)['gamma']-1)*k if gamma_enabled else 1.0
    if abs(g-1)>.001: a=luminance(a,lambda l:l**g)
    post=analyze(a); c=post['strength']/100*k
    # Global correction takes priority for narrow ranges; avoid doubling contrast.
    if amount>0 and d['median']>=.12 and d['median']<=.68:
        c*=1-.80*amount
    # Protect relatively uniform surfaces even if the global histogram is wide.
    if d['flat_share']>.35 and max(d['bright_flat'],d['dark_flat'])<.45:
        c*=.65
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
