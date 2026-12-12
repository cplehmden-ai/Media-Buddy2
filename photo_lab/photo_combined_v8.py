"""Exposure first, then contrast; preserve original key protection."""
import numpy as np
from .photo_analysis import analyze
from .photo_combined_v7 import protection
from .photo_combined import combined as v6
from .photo_exposure import exposure
METHOD = 'CV: Kombinierte Automatik V8'

def combined(rgb, strength=100):
    d=analyze(rgb)
    h,l,*_=protection(rgb,d)
    a,ev=exposure(rgb,strength)
    h2,l2,*_=protection(a,analyze(a))
    effective=float(np.clip(strength,0,100))*(1-max(.72*max(h,h2),.95*max(l,l2)))
    a,detail=v6(a,effective,gamma_enabled=False)
    return a,ev+' | '+detail+f' | Effektiv {effective:.0f}%'
