"""Experimental colour-negative edge fallback, diagnostic only."""
import cv2
import numpy as np
from . import frame78_edges as frame63


def detect(rgb, residual=False):
    p, reports, outer = frame63.detect(rgb, residual)
    if residual: return p,reports,outer
    h,w=rgb.shape[:2]; scale=min(1,1500/max(h,w))
    a=cv2.resize(rgb,(round(w*scale),round(h*scale)),interpolation=cv2.INTER_AREA).astype(np.float32)/np.iinfo(rgb.dtype).max
    H,W=a.shape[:2]
    # Only coloured negatives: blue lettering on a warm film base.
    if np.median(a[:,:,0]-a[:,:,2])<.025: return p,reports,outer
    q=np.array(p if p is not None else [[0,0],[w-1,0],[w-1,h-1],[0,h-1]],dtype=np.float32)
    q=np.clip(q,[0,0],[w-1,h-1]).astype(np.float32)
    changed=False
    for i,(name,e) in enumerate(zip(('Oben','Unten','Links','Rechts'),(a,a[::-1],a.transpose(1,0,2),a[:,::-1].transpose(1,0,2)))):
        d,n=e.shape[:2]; z=e[:max(1,round(d*.07))]; R,G,B=z.transpose(2,0,1)
        mask=((B-R>10/255)&(B-G>8/255)).astype(np.uint8)
        _,_,stats,_=cv2.connectedComponentsWithStats(mask)
        parts=[s for s in stats[1:] if s[4]>=max(5,n*d*.000007) and 2<=s[2]<=n*.045 and 2<=s[3]<=d*.045]
        # Require a compact group of at least three glyph-like components.
        groups=[]
        for s in parts:
            group=[v for v in parts if abs((v[0]+v[2]/2)-(s[0]+s[2]/2))<=n*.055 and abs(v[1]-s[1])<=d*.025]
            if len(group)>=3: groups.append(group)
        if not groups: continue
        group=max(groups,key=len); depth=max(v[1]+v[3] for v in group)/scale
        if depth> (h if i<2 else w)*.055: continue
        # Lettering gives a minimum safe crop, not a proven image boundary.
        ids=((0,1),(3,2),(0,3),(1,2))[i]; axis=1 if i<2 else 0; dim=h if i<2 else w
        current=q[list(ids),axis] if i%2==0 else dim-1-q[list(ids),axis]
        if min(current)>=depth: continue
        shift=depth-min(current); q[list(ids),axis]+=shift if i%2==0 else -shift
        reports.append(f'{name}: T64 farbige Randzeichen ({len(group)} Komponenten); Mindestbeschnitt {depth:.0f} px, Motivkante nicht bestätigt'); changed=True
    if changed and cv2.isContourConvex(q) and cv2.contourArea(q)>.5*h*w and np.all(q>=0) and np.all(q<=np.array([w-1,h-1])): p=q
    return p,reports,outer

# Reuse the established rendering and residual check without altering Test63.
def _crop(rgb, diagnostic=False):
    p,report,outer=detect(rgb); maximum=np.iinfo(rgb.dtype).max
    def positive(a):
        g=maximum-cv2.cvtColor(a,cv2.COLOR_RGB2GRAY); return cv2.cvtColor(g,cv2.COLOR_GRAY2RGB)
    before=positive(rgb) if diagnostic else None; overlay=(before.astype(np.float32)*255/maximum).astype(np.uint8) if diagnostic else None
    if p is None: return before,overlay,rgb,report+['Keine sichere Geometrie; Ergebnis nicht als randfrei bestätigt.']
    for name,m,b,n in (outer if diagnostic else []):
        H,W=rgb.shape[:2]; scale=min(1,1400/max(H,W)); d=H if name in ("Oben","Unten") else W
        pts=[]
        for x in (0,n-1):
            y=(b+m*(x-n/2))/scale
            if name in ("Unten","Rechts"): y=d-1-y
            pts.append((round(x/scale),round(y)) if name in ("Oben","Unten") else (round(y),round(x/scale)))
        cv2.line(overlay,*pts,(255,0,0),max(2,round(max(H,W)*.002)))
    if diagnostic: cv2.polylines(overlay,[np.rint(p).astype(np.int32)],True,(0,255,0),max(2,round(max(rgb.shape[:2])*.002)))
    lengths=np.linalg.norm(np.roll(p,-1,axis=0)-p,axis=1); w,h=round((lengths[0]+lengths[2])/2),round((lengths[1]+lengths[3])/2)
    dst=np.float32([[0,0],[w-1,0],[w-1,h-1],[0,h-1]])
    out=cv2.warpPerspective(rgb,cv2.getPerspectiveTransform(p,dst),(w,h),borderMode=cv2.BORDER_REPLICATE)
    x,y=round(w*.015),round(h*.015); out=out[y:h-y,x:w-x]; report.append(f'Ecken Originalpixel: {p.round(1).tolist()} | Sicherheitsbeschnitt {x}/{y} px | Ergebnis {out.shape[1]} × {out.shape[0]}')
    residual,details,_=detect(out, residual=True); report.append('Restprüfung: '+('weitere Kantenkandidaten; Ergebnis prüfen' if residual is not None else 'keine weiteren sicheren Kanten (kein Beweis für Randfreiheit)')); report.extend(details)
    if residual is not None:
        H,W=out.shape[:2]
        # Only a narrow single residual strip, with a coherent line across the image.
        offsets=np.array([max(residual[0,1],residual[1,1]), H-1-min(residual[2,1],residual[3,1]), max(residual[0,0],residual[3,0]), W-1-min(residual[1,0],residual[2,0])])
        fractions=offsets/np.array([H,H,W,W]); active=np.flatnonzero(fractions>.004)
        if len(active)==1 and fractions[active[0]]<=.025 and len(active)==1 and fractions[active[0]]<=.08 and any('33/33' in q and q.startswith(('Oben','Unten','Links','Rechts')[active[0]]+':') for q in details):
            cuts=np.ceil(offsets).astype(int); cuts[fractions<=.004]=0
            t,b,l,r=cuts; out=out[t:H-b,l:W-r]; report.append(f'Restbeschnitt O/U/L/R: {cuts.tolist()} px')
            _,final,_=detect(out,residual=True); report.extend(final)
    return before,overlay,out,report

def compare(rgb):
    before,overlay,out,report=_crop(rgb,True)
    g=np.iinfo(out.dtype).max-cv2.cvtColor(out,cv2.COLOR_RGB2GRAY)
    return before,overlay,cv2.cvtColor(g,cv2.COLOR_GRAY2RGB),report

def rectify(rgb):
    _,_,out,report=_crop(rgb)
    if out is rgb: return rgb,"WARNUNG: Rahmen nicht sicher erkannt; kein Beschnitt | R85"
    return out,"Rahmen erkannt R85 | "+" | ".join(report)
