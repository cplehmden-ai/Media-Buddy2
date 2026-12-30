"""Aligned clone stamping on native-depth RGB arrays.

Every stroke samples a stable pre-stroke image (including earlier edits).
Only valid source pixels are copied; the brush never wraps around an edge.
"""
import math
import numpy as np


def clone(rgb, stroke):
    diameter=int(stroke['diameter'])
    points=np.asarray(stroke['points'])
    offset=np.asarray(stroke['offset'])
    if (not 3<=diameter<=300 or points.ndim!=2 or points.shape[1]!=2 or not len(points)
            or not np.issubdtype(points.dtype,np.integer) or offset.shape!=(2,)
            or not np.issubdtype(offset.dtype,np.integer)):
        raise ValueError('Invalid clone stroke')
    if rgb.ndim!=3 or rgb.shape[2]!=3 or rgb.dtype not in (np.uint8,np.uint16):
        raise ValueError('Invalid clone image')
    h,w=rgb.shape[:2]
    if np.any(points<0) or np.any(points[:,0]>=w) or np.any(points[:,1]>=h):
        raise ValueError('Clone target outside image')
    dx,dy=map(int,offset)
    if not dx and not dy:return rgb
    radius=diameter/2.0
    # Slightly feather the rim. The central 80% is a direct, exact copy.
    feather=max(1.0,radius*.2)
    pad=math.ceil(radius)
    x0=max(0,-dx,int(points[:,0].min())-pad)
    y0=max(0,-dy,int(points[:,1].min())-pad)
    x1=min(w,w-dx,int(points[:,0].max())+pad+1)
    y1=min(h,h-dy,int(points[:,1].max())+pad+1)
    if x0>=x1 or y0>=y1:return rgb
    mask=np.zeros((y1-y0,x1-x0),np.float32)

    def paint_segment(a,b):
        ax,ay=map(float,a); bx,by=map(float,b)
        vx,vy=bx-ax,by-ay
        l2=vx*vx+vy*vy
        lx=max(x0,math.floor(min(ax,bx)-radius))
        rx=min(x1,math.ceil(max(ax,bx)+radius)+1)
        ly=max(y0,math.floor(min(ay,by)-radius))
        ry=min(y1,math.ceil(max(ay,by)+radius)+1)
        if lx>=rx or ly>=ry:return
        xx=np.arange(lx,rx,dtype=np.float32)[None,:]-ax
        yy=np.arange(ly,ry,dtype=np.float32)[:,None]-ay
        if l2:
            t=np.clip((xx*vx+yy*vy)/l2,0,1)
            dist2=(xx-t*vx)**2+(yy-t*vy)**2
        else:dist2=xx**2+yy**2
        strength=np.clip((radius-np.sqrt(dist2))/feather,0,1)
        roi=mask[ly-y0:ry-y0,lx-x0:rx-x0]
        np.maximum(roi,strength,out=roi)

    # Split long segments to bound distance-mask scratch allocations.
    if len(points)==1:paint_segment(points[0],points[0])
    else:
        for a,b in zip(points,points[1:]):
            a=a.astype(np.float64); b=b.astype(np.float64)
            steps=max(1,math.ceil(np.linalg.norm(b-a)/256))
            for i in range(steps):paint_segment(a+(b-a)*i/steps,a+(b-a)*(i+1)/steps)

    out=rgb.copy()
    # Read exclusively from rgb, never out. Overlapping source and destination
    # cannot smear or recursively copy pixels modified during the same stroke.
    for top in range(y0,y1,128):
        bottom=min(y1,top+128)
        weights=mask[top-y0:bottom-y0]
        destination=out[top:bottom,x0:x1]
        source=rgb[top+dy:bottom+dy,x0+dx:x1+dx]
        full=weights>=1
        destination[full]=source[full]
        soft=(weights>0)&~full
        if soft.any():
            alpha=weights[soft,None]
            destination[soft]=np.rint(destination[soft].astype(np.float32)*(1-alpha)+source[soft].astype(np.float32)*alpha).astype(rgb.dtype)
    return out
