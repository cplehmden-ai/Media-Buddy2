"""R74: conservative protection of compact AI candidates near eyes."""
import cv2
import numpy as np
from .photo_retouch import eye_regions

def protect_eye_reflections(rgb, mask, regions=None):
    g=cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY)
    if regions is None:
        faces,ok=eye_regions(g)
        if not ok: return mask.copy(),0,0,'Gesichtserkennung nicht verfügbar'
        # R67 returns an inset face rectangle; use its upper-middle eye band.
        regions=[(x1,round(y1+.10*(y2-y1)),x2,round(y1+.43*(y2-y1))) for x1,y1,x2,y2 in faces]
    out=mask.copy(); protected=0; pixels=0
    if not regions or not mask.any(): return out,protected,pixels,f'{len(regions)} Augenbereiche'
    n,labels,stats,centers=cv2.connectedComponentsWithStats(mask)
    for i,(x,y,w,h,area) in enumerate(stats[1:],1):
        cx,cy=centers[i]
        for x1,y1,x2,y2 in regions:
            if not (x1<=cx<x2 and y1<=cy<y2): continue
            # Compact components only; preserve narrow scratches and large fibers.
            if max(w,h)>max(8,.075*(x2-x1)) or max(w,h)/max(1,min(w,h))>1.8: continue
            component=labels[y:y+h,x:x+w]==i
            yy,xx=np.nonzero(component)
            if len(xx)>2:
                eig=np.linalg.eigvalsh(np.cov(np.stack((xx,yy))))
                if eig[-1]>3.24*max(eig[0],.25): continue
            if area/(w*h)<.40: continue
            out[y:y+h,x:x+w][component]=0; protected+=1; pixels+=int(area); break
    return out,protected,pixels,f'{len(regions)} Augenbereiche'
