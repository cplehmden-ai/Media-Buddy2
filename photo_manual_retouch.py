"""Explicit brush masks; float32 inpainting per channel, no automatic protection."""
import cv2
import numpy as np

def repair(rgb,strokes):
    if not strokes:return rgb
    out=rgb.copy(); h,w=out.shape[:2]
    for stroke in strokes:
        diameter=int(stroke['diameter']); points=np.asarray(stroke['points'],dtype=np.int32)
        if not 3<=diameter<=300 or points.ndim!=2 or points.shape[1]!=2 or not len(points):raise ValueError('Invalid retouch stroke')
        if np.any(points<0) or np.any(points[:,0]>=w) or np.any(points[:,1]>=h):raise ValueError('Retouch outside image')
        pad=diameter+12; x0=max(0,int(points[:,0].min())-pad); x1=min(w,int(points[:,0].max())+pad+1); y0=max(0,int(points[:,1].min())-pad); y1=min(h,int(points[:,1].max())+pad+1)
        pts=points-[x0,y0]; mask=np.zeros((y1-y0,x1-x0),np.uint8)
        for pt in pts:cv2.circle(mask,tuple(map(int,pt)),diameter//2,255,-1)
        for a,b in zip(pts,pts[1:]):cv2.line(mask,tuple(map(int,a)),tuple(map(int,b)),255,diameter)
        if np.all(mask):raise ValueError('Retouch requires surrounding pixels')
        roi=out[y0:y1,x0:x1]; selected=mask!=0; maximum=np.iinfo(out.dtype).max
        for c in range(roi.shape[2]):
            fixed=cv2.inpaint(roi[:,:,c].astype(np.float32),mask,3,cv2.INPAINT_TELEA)
            roi[:,:,c][selected]=np.rint(np.clip(fixed[selected],0,maximum)).astype(out.dtype)
    return out
