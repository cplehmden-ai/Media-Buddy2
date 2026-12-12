"""R74: classical repair followed by quarter-resolution AI on independent detection basis."""
import numpy as np
from .photo_retouch import retouch
from .photo_ai_retouch import retouch_ai
from .photo_sensor_dust import correct_sensor_dust

def hybrid_retouch(detection, target, sensitivity=50, ai_sensitivity=95, diagnostics=False, inspection=None, mode=1, fiber_rgb=None):
    marked, repaired, mask, detail = retouch(detection, sensitivity, diagnostics, inspection, color_negative=mode==3, compact_diagnostics=mode==2, repair_rgb=target, negative=mode in (1,3), fiber_rgb=fiber_rgb)
    if mode==2:
        marked,repaired,mask,sd=correct_sensor_dust(target,marked,repaired,mask,sensitivity,inspection)
        detail+=' | '+sd
    # Independent detection on the original fixed basis; repair on R67 output.
    _, final, ai_mask, ai_detail=retouch_ai(detection,repaired,ai_sensitivity,False,diagnostics,quarter=True,exclude_mask=mask,protect_eyes=True)
    marked=marked.copy(); marked[ai_mask>0]=(255,0,255)
    return marked,final,np.maximum(mask,ai_mask),detail+' | '+ai_detail+' | R74: Magenta = KI-Reparatur'
