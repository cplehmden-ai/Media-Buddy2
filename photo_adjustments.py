"""Shared photo controls for batch and future reference preview."""
import numpy as np
import cv2
from photo_lab.photo_temperature import temperature, tint_color

# Exposure in hundredths of an EV (100 = one stop).
CONTROLS = (('Exposure',-100,100,0), ('Saturation',-100,100,0),
            ('Gradation',-100,100,0), ('Temperature',-100,100,0),
            ('Strength',0,100,100), ('Tint',-100,100,0))
COLOR_KEYS = {'Saturation','Temperature','Tint'}

def enabled(key,cfg):
    return not cfg.get('Technical',False) and not (cfg.get('Mode')=='bw' and key in COLOR_KEYS) and not (key=='Strength' and not cfg.get('Optimize',True))

def values(cfg):
    return {k:max(lo,min(hi,int(cfg.get(k,default)))) for k,lo,hi,default in CONTROLS}

def effective_values(cfg):
    return {k:v if enabled(k,cfg) else 0 for k,v in values(cfg).items()}

def apply(rgb,cfg):
    v=effective_values(cfg)
    if not any(v[k] for k in ('Exposure','Gradation','Saturation','Temperature','Tint')): return rgb
    maximum=np.iinfo(rgb.dtype).max
    out=rgb
    if v['Exposure'] or v['Gradation']:
        x=np.arange(maximum+1,dtype=np.float64)/maximum
        if v['Exposure']:
            x=np.where(x<=.04045,x/12.92,((x+.055)/1.055)**2.4)
            x=np.clip(x*2**(v['Exposure']/100),0,1)
            x=np.where(x<=.0031308,12.92*x,1.055*x**(1/2.4)-.055)
        if v['Gradation']: x=x+(v['Gradation']/100)*x*(1-x)
        lut=np.rint(np.clip(x,0,1)*maximum).astype(rgb.dtype)
        out=lut[out]
    if v['Saturation']:
        hsv=cv2.cvtColor(out.astype(np.float32)/maximum,cv2.COLOR_RGB2HSV)
        hsv[:,:,1]=np.clip(hsv[:,:,1]*(1+v['Saturation']/100),0,1)
        out=np.rint(np.clip(cv2.cvtColor(hsv,cv2.COLOR_HSV2RGB),0,1)*maximum).astype(rgb.dtype)
    out=temperature(out,v['Temperature'])
    return tint_color(out,v['Tint'])
