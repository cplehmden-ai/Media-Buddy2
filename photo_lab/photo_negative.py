"""Experimental film-holder detection and monochrome conversion."""
from photo_formats import is_raw, open_image
import cv2
import numpy as np
from PIL import Image, ImageOps
from .photo_raw import RAW_EXT
from .photo_combined_v8 import combined
METHODS=('SW: Invertieren','SW: Automatik','SW: Automatik + V8')

def load_negative(path, ev):
    if is_raw(path):
        import rawpy
        with rawpy.imread(str(path)) as raw:
            return raw.postprocess(output_bps=16, no_auto_bright=True, use_camera_wb=True, exp_shift=2**ev, output_color=rawpy.ColorSpace.sRGB)
    with open_image(path) as im:
        im=ImageOps.exif_transpose(im)
        a=np.asarray(im)
        if a.dtype==np.uint16 and (a.ndim==2 or a.shape[-1]==3):
            return cv2.cvtColor(a,cv2.COLOR_GRAY2RGB) if a.ndim==2 else a.copy()
        return np.array(im.convert('RGB'))

def refine_edges(rgb, gentle=False):
    """Conservative extra crop: coherent dark-to-light holder transition.

    Work on the negative, compare each strip with itself further inside.
    Limit search to 4% and require a strong, broad, edge-parallel rise.
    """
    gray=cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY)
    def measure(edge):
        depth,span=edge.shape
        limit=max(2,round(depth*.04))
        step=max(1,round(depth*.002))
        edge=edge[:limit+step,round(span*.08):round(span*.92)]
        # Median profiles in independent sections reject local subject detail.
        profiles=np.array([np.median(part,axis=1) for part in np.array_split(edge,12,axis=1)],dtype=np.float32)/np.iinfo(gray.dtype).max
        profile=np.median(profiles,axis=0)
        base=np.median(profiles[:,:step],axis=1)
        inner=np.median(profiles[:,limit-step:limit+step],axis=1)
        rise=inner-base
        if np.median(rise)<(.045 if gentle else .14) or np.mean(rise>(.035 if gentle else .10))<.83: return 0
        target=np.median(base)+.94*np.median(rise)
        for i in range(step,limit-step):
            if np.min(profile[i:i+step])>=target:
                # Require a flattening transition, not a continuous gradient.
                if profile[min(i+3*step,limit)]-profile[i]>.045: continue
                return i+step
        return 0
    top,bottom,left,right=[measure(e) for e in (gray,gray[::-1],gray.T,gray.T[::-1])]
    h,w=gray.shape
    return rgb[top:h-bottom,left:w-right],(top,bottom,left,right)

def refine_bright_edges(rgb):
    """Detect clear film strips by a coherent bright ridge and inward fall.

    Search only the outer 4%; require agreement across independent sections.
    A ridge may begin just inside the crop when the holder edge is oblique.
    """
    gray=cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY)
    maximum=max(1.,float(np.percentile(gray,99.5)))
    def measure(edge):
        depth,span=edge.shape
        limit=max(8,round(depth*.04)); step=max(1,round(depth*.002))
        strip=edge[:limit+4*step,round(span*.08):round(span*.92)]
        profiles=np.array([np.median(part,axis=1) for part in np.array_split(strip,12,axis=1)],dtype=np.float32)/maximum
        ends=[]
        for profile in profiles:
            peak=int(np.argmax(profile[:limit//2]))
            high=profile[peak]
            if high<.82: continue
            for i in range(peak+1,limit-step):
                if high-np.median(profile[i:i+2*step])>=.10*high and np.max(profile[i:i+2*step])<high-.07*high:
                    ends.append(i+step); break
        if len(ends)<9: return 0
        if np.ptp(ends)>limit*.55: return 0
        return min(limit,max(ends)+3*step)
    top,bottom,left,right=[measure(e) for e in (gray,gray[::-1],gray.T,gray.T[::-1])]
    h,w=gray.shape
    return rgb[top:h-bottom,left:w-right],(top,bottom,left,right)

def rectify_legacy(rgb):
    h,w=rgb.shape[:2]; scale=min(1,1200/max(h,w))
    g=cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY)
    g=cv2.resize(g,(round(w*scale),round(h*scale)),interpolation=cv2.INTER_AREA)
    g=np.rint(g.astype(np.float32)*255/np.iinfo(g.dtype).max).astype(np.uint8)
    g=cv2.GaussianBlur(g,(5,5),0)
    candidates=[]
    for threshold in (0.08,0.15,0.25,0.4,0.55,0.70):
        level=np.percentile(g,5)+threshold*(np.percentile(g,95)-np.percentile(g,5))
        mask=(g>level).astype(np.uint8)*255
        mask=cv2.morphologyEx(mask,cv2.MORPH_CLOSE,np.ones((7,7),np.uint8))
        contours,_=cv2.findContours(mask,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
        for c in sorted(contours,key=cv2.contourArea,reverse=True)[:3]:
            area=cv2.contourArea(c)
            if not .15*g.size<area<.99*g.size: continue
            q=cv2.approxPolyDP(c,.012*cv2.arcLength(c,True),True)
            if len(q)!=4 or not cv2.isContourConvex(q): continue
            p=q.reshape(4,2).astype(np.float32)
            if np.any(p<2) or np.any(p[:,0]>g.shape[1]-3) or np.any(p[:,1]>g.shape[0]-3): continue
            p=p[np.argsort(np.arctan2(p[:,1]-p[:,1].mean(),p[:,0]-p[:,0].mean()))]; p=np.roll(p,-np.argmin(p.sum(axis=1)),axis=0)
            edges=np.roll(p,-1,axis=0)-p; lengths=np.linalg.norm(edges,axis=1)
            if min(lengths)<30: continue
            cos=np.abs(np.sum(edges*np.roll(edges,-1,axis=0),axis=1)/(lengths*np.roll(lengths,-1)))
            if max(cos)>.35 or area/cv2.contourArea(q)<.9: continue
            # Validate the actual boundary rather than trusting contour area alone.
            scores=[]
            for a,b in zip(p,np.roll(p,-1,axis=0)):
                v=b-a; n=np.array([-v[1],v[0]])/np.linalg.norm(v)
                pts=a+np.linspace(.12,.88,48)[:,None]*v
                i=np.rint(pts+5*n).astype(int); o=np.rint(pts-5*n).astype(int)
                i=np.clip(i,[0,0],[g.shape[1]-1,g.shape[0]-1]); o=np.clip(o,[0,0],[g.shape[1]-1,g.shape[0]-1])
                inside=g[i[:,1],i[:,0]].astype(float); outside=g[o[:,1],o[:,0]].astype(float)
                scores.append(float(np.mean((inside-outside>8)&(outside<.65*inside))))
            if threshold<=.4 or min(scores)>=.75:
                candidates.append((area,p/scale,min(scores)))
    fallback=False
    if not candidates:
        # Allow contours touching the capture boundary. Missing edges are
        # represented by the capture boundary, not extrapolated outside it.
        for threshold in (.08,.15,.25,.4):
            level=np.percentile(g,5)+threshold*(np.percentile(g,95)-np.percentile(g,5))
            mask=(g>level).astype(np.uint8)*255
            mask=cv2.morphologyEx(mask,cv2.MORPH_CLOSE,np.ones((7,7),np.uint8))
            contours,_=cv2.findContours(mask,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
            for c in sorted(contours,key=cv2.contourArea,reverse=True)[:1]:
                area=cv2.contourArea(c)
                if not .35*g.size<area<.99*g.size: continue
                q=cv2.approxPolyDP(c,.012*cv2.arcLength(c,True),True)
                if len(q)!=4 or not cv2.isContourConvex(q): continue
                p=q.reshape(4,2).astype(np.float32)
                p=p[np.argsort(np.arctan2(p[:,1]-p[:,1].mean(),p[:,0]-p[:,0].mean()))]; p=np.roll(p,-np.argmin(p.sum(axis=1)),axis=0)
                edges=np.roll(p,-1,axis=0)-p; lengths=np.linalg.norm(edges,axis=1)
                if min(lengths)<30: continue
                if max(np.abs(np.sum(edges*np.roll(edges,-1,axis=0),axis=1)/(lengths*np.roll(lengths,-1))))>.25: continue
                if area/cv2.contourArea(q)<.9: continue
                # At least two edges must have coherent dark exterior.
                confirmed=0
                for a,b in zip(p,np.roll(p,-1,axis=0)):
                    v=b-a; n=np.array([-v[1],v[0]])/np.linalg.norm(v)
                    pts=a+np.linspace(.1,.9,40)[:,None]*v
                    inside=np.rint(pts+8*n).astype(int); outside=np.rint(pts-8*n).astype(int)
                    valid=(outside[:,0]>=0)&(outside[:,0]<g.shape[1])&(outside[:,1]>=0)&(outside[:,1]<g.shape[0])&(inside[:,0]>=0)&(inside[:,0]<g.shape[1])&(inside[:,1]>=0)&(inside[:,1]<g.shape[0])
                    if valid.sum()<24: continue
                    i,o=inside[valid],outside[valid]; diff=g[i[:,1],i[:,0]].astype(float)-g[o[:,1],o[:,0]]
                    if np.mean(diff>15)>.7 and np.median(g[o[:,1],o[:,0]])<45: confirmed+=1
                if confirmed>=2: candidates.append((area,p/scale,0.))
        fallback=True
    if not candidates: return rgb,'WARNUNG: Rahmen nicht sicher erkannt; kein Beschnitt' 
    verified=[c for c in candidates if c[2]>=.75]
    _,p,_=max(verified or candidates,key=lambda x:x[0]); edges=np.linalg.norm(np.roll(p,-1,axis=0)-p,axis=1)
    ow,oh=round((edges[0]+edges[2])/2),round((edges[1]+edges[3])/2)
    dst=np.float32([[0,0],[ow-1,0],[ow-1,oh-1],[0,oh-1]])
    out=cv2.warpPerspective(rgb,cv2.getPerspectiveTransform(p,dst),(ow,oh))
    x,y=max(1,round(ow*.015)),max(1,round(oh*.015)); out=out[y:oh-y,x:ow-x]
    out,bright=refine_bright_edges(out)
    out,extra=refine_edges(out, fallback)
    return out,f'Rahmen erkannt{" (Randmodus)" if fallback else ""} | {out.shape[1]} × {out.shape[0]} | Rand 1,5% je Seite | Zusatz O/U/L/R: {extra[0]}/{extra[1]}/{extra[2]}/{extra[3]} px | Hellrand O/U/L/R: {bright[0]}/{bright[1]}/{bright[2]}/{bright[3]} px'

def rectify(rgb):
    from .frame78 import rectify as rectify64
    return rectify64(rgb)

def develop(rgb,method,limit,strength,crop_frame=True):
    a,detail=rectify(rgb) if crop_frame else (rgb, "")
    return develop_rectified(a,detail,method,limit,strength)

def develop_rectified(a,detail,method,limit,strength):
    gray=cv2.cvtColor(a,cv2.COLOR_RGB2GRAY).astype(np.float32)/np.iinfo(a.dtype).max
    positive=1-gray
    if method!=METHODS[0]:
        lo,hi=np.percentile(positive,[.2,99.8]); adjusted=np.clip((positive-lo)/max(hi-lo,1e-5),0,1) if hi-lo>.005 else positive
        positive=positive+(adjusted-positive)*strength/100
        detail+=f' | SW-Punkte {lo*100:.1f}/{hi*100:.1f}%'
    h,w=positive.shape; s=min(1,limit/max(h,w)) if limit else 1
    if s<1: positive=cv2.resize(positive,(round(w*s),round(h*s)),interpolation=cv2.INTER_AREA)
    a=cv2.cvtColor(np.rint(positive*65535).astype(np.uint16),cv2.COLOR_GRAY2RGB)
    if method==METHODS[2]:
        a,d=combined(a,strength); a=cv2.cvtColor(cv2.cvtColor(a,cv2.COLOR_RGB2GRAY),cv2.COLOR_GRAY2RGB); detail+='\n'+d
    return a,detail
