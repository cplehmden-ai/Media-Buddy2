"""Ordered, pixel-exact geometry and manual retouch operations."""
import numpy as np

def apply_operations(a, operations):
    for op in operations:
        kind=op['type']
        if kind=='retouch':
            from photo_manual_retouch import repair
            a=repair(a,op['strokes'])
        elif kind=='clone':
            from photo_clone_stamp import clone
            a=clone(a,op['stroke'])
        elif kind=='rotate': a=np.rot90(a,-1)
        elif kind=='horizontal': a=a[:,::-1]
        elif kind=='vertical': a=a[::-1]
        elif kind=='quad': a=perspective(a,op['points'])
        elif kind=='crop':
            x0,y0,x1,y1=map(int,op['rect']); h,w=a.shape[:2]
            if not (0<=x0<x1<=w and 0<=y0<y1<=h): raise ValueError('Invalid crop rectangle')
            a=a[y0:y1,x0:x1]
        else: raise ValueError('Unsupported image operation')
        a=np.ascontiguousarray(a)
    return a


def effective_operations(operations):
    """Drop identity runs of rotations/reflections, never across edits."""
    result=[]
    run=[]
    identity=np.arange(6).reshape(2,3)
    def flush():
        if run and not np.array_equal(apply_operations(identity,run),identity):
            result.extend(run)
        run.clear()
    for op in operations:
        if op['type'] in ('rotate','horizontal','vertical'):
            run.append(op)
        else:
            flush()
            result.append(op)
    flush()
    return result


def validate_points(points,w,h):
    p=np.asarray(points,dtype=np.float32)
    if p.shape!=(4,2) or not np.isfinite(p).all() or (p<0).any() or (p[:,0]>w).any() or (p[:,1]>h).any(): raise ValueError('Invalid crop points')
    edges=np.roll(p,-1,axis=0)-p
    cross=edges[:,0]*np.roll(edges,-1,axis=0)[:,1]-edges[:,1]*np.roll(edges,-1,axis=0)[:,0]
    if (cross<=0).any(): raise ValueError('Crop must be a convex quadrilateral')
    lengths=np.linalg.norm(edges,axis=1)
    width,height=round(float((lengths[0]+lengths[2])/2)),round(float((lengths[1]+lengths[3])/2))
    if min(width,height)<2: raise ValueError('Crop too small')
    return p,width,height

def perspective(a,points):
    import cv2
    h,w=a.shape[:2]
    p,width,height=validate_points(points,w,h)
    x,y=p[0].astype(int); x1,y1=p[2].astype(int)
    if np.array_equal(p,np.float32([[x,y],[x1,y],[x1,y1],[x,y1]])): return np.ascontiguousarray(a[y:y1,x:x1])
    # Coordinates are pixel boundaries, not pixel centers.
    dst=np.float32([[-.5,-.5],[width-.5,-.5],[width-.5,height-.5],[-.5,height-.5]])
    return cv2.warpPerspective(a,cv2.getPerspectiveTransform(p-.5,dst),(width,height),flags=cv2.INTER_LINEAR,borderMode=cv2.BORDER_REPLICATE)


def shift_edge(points,index,delta,w,h):
    """Translate one edge, intersecting its unchanged neighbouring lines."""
    p=np.asarray(points,dtype=np.float64); i=index; j=(i+1)%4
    d=p[j]-p[i]; length=np.linalg.norm(d)
    if length<1e-8: raise ValueError('Invalid edge')
    n=np.array([-d[1],d[0]])/length
    offset=n*np.dot(n,delta)
    q=p.copy()
    for k,other in ((i,(i-1)%4),(j,(j+1)%4)):
        v=p[k]-p[other]
        denom=np.dot(n,v)
        if abs(denom)<1e-8: raise ValueError('Parallel adjacent edge')
        q[k]=p[k]+v*np.dot(n,offset)/denom
    validate_points(q,w,h)
    return q.tolist()
