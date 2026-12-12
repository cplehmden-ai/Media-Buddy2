import numpy as np
from .photo_noise import denoise
from .photo_combined_v8 import combined as v8
from .photo_analysis import analyze
METHOD='CV: Kombinierte Automatik V9'

def combined(rgb,strength=100,iso=0):
    a,detail,noise=denoise(rgb,strength,iso)
    d=analyze(a)
    # Preserve dark scenes with strong highlights; avoid boosting noisy shadows.
    night=np.clip((.22-d['median'])/.15,0,1)*np.clip((d['dark']-.25)/.25,0,1)*np.clip((d['p99']-.65)/.2,0,1)
    guard=max(.85*night, .8*np.clip((noise-.7)/4,0,1))
    effective=strength*(1-guard)
    a,info=v8(a,effective)
    return a,detail+f' | Nacht {night*100:.0f}% | Rausch-/Nachtschutz {guard*100:.0f}%\n'+info
