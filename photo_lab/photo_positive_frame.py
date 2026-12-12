"""Conservative four-sided slide-frame detection, independent of negatives."""
import cv2
import numpy as np


def geometry(rgb, diagnostics=None):
    h,w=rgb.shape[:2]
    scale=min(1.,1200/max(h,w))
    g=cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY)
    g=cv2.resize(g,(round(w*scale),round(h*scale)),interpolation=cv2.INTER_AREA)
    g=g.astype(np.float32)/np.iinfo(rgb.dtype).max
    H,W=g.shape
    log=[] if diagnostics is None else diagnostics
    if min(H,W)<100:
        log.append('Bild zu klein'); return None
    for polarity in (1,-1):
        a=g if polarity==1 else 1-g
        name='dunkel' if polarity==1 else 'hell'
        lines=[]; reports=[]
        for side,edge in zip(('O','U','L','R'),(a,a[::-1],a.T,a.T[::-1])):
            depth,span=edge.shape; limit=round(depth*.20)
            xs=np.linspace(.12*span,.88*span,25).astype(int)
            hits=[]
            for x in xs:
                p=np.median(edge[:limit+12,max(0,x-3):x+4],axis=1)
                base=float(np.median(p[:3]))
                if base>.30: continue
                # Locate a sustained transition, allowing a soft holder edge.
                for y in range(2,limit):
                    if np.median(p[y+3:y+10])<base+.10: continue
                    if np.percentile(p[:y],85)>base+.10: continue
                    if np.median(p[max(0,y-4):y])>base+.08: continue
                    hits.append((x,y)); break
            if len(hits)<16:
                reports.append(f'{side}: {len(hits)}/25 Treffer, zu wenige'); continue
            x,y=np.array(hits).T
            tol=max(4,depth*.007)
            # Robust line fit: outlying motif transitions must not tilt the edge.
            best=None
            for i in range(len(x)):
                for j in range(i+1,len(x)):
                    if x[j]-x[i]<span*.25: continue
                    m=(y[j]-y[i])/(x[j]-x[i]); b=y[i]-m*x[i]
                    if abs(m)>.15: continue
                    good=np.abs(y-(m*x+b))<=tol
                    score=int(good.sum())
                    if best is None or score>best[0]: best=(score,good)
            if best is None or best[0]<16:
                reports.append(f'{side}: {len(hits)}/25 Treffer, keine stabile Gerade'); continue
            good=best[1]; m,b=np.polyfit(x[good],y[good],1)
            width=m*(span-1)/2+b
            reports.append(f'{side}: {width/scale:.0f} px, {good.sum()}/25 konsistent')
            end_min=min(b,m*(span-1)+b)
            allowance=max(4.,depth*.015)
            reports[-1]+=f' [Endminimum {end_min/scale:.1f} px, Steigung {m:.4f}]'
            if end_min < -allowance or abs(m)>.15 or width<2:
                reports[-1]+=f' (Geometrie abgelehnt: Endminimum >= {-allowance/scale:.1f} px, |Steigung| <= 0.15, Breite >= {2/scale:.1f} px erforderlich)'; continue
            lines.append((m,b))
        log.append(name+': '+', '.join(reports))
        if len(lines)!=4:
            log.append(name+': nicht alle vier Kanten sicher'); continue
        t,bot,l,r=lines
        def cross(yline,xline):
            m,b=yline; n,c=xline
            x=(n*b+c)/(1-n*m); return (x,m*x+b)
        bottom=(-bot[0],H-1-bot[1]); right=(-r[0],W-1-r[1])
        p=np.float32([cross(t,l),cross(t,right),cross(bottom,right),cross(bottom,l)])
        margin=np.array([max(4.,W*.015),max(4.,H*.015)])
        bounds=np.array([W-1,H-1])
        log.append(name+': Eckpunkte '+str(np.round(p/scale,1).tolist()))
        if not np.isfinite(p).all() or np.any(p < -margin) or np.any(p > bounds+margin) or not cv2.isContourConvex(p):
            log.append(name+': Eckpunkte ausserhalb Toleranz oder nicht konvex'); continue
        if cv2.contourArea(p)<.55*H*W:
            log.append(name+': Innenfläche zu klein'); continue
        p[:,0]*=(w-1)/(W-1); p[:,1]*=(h-1)/(H-1)
        lengths=np.linalg.norm(np.roll(p,-1,axis=0)-p,axis=1)
        ow,oh=round((lengths[0]+lengths[2])/2),round((lengths[1]+lengths[3])/2)
        log.append(name+': vier Kanten akzeptiert')
        extra = residual_margins(rgb, p, ow, oh, polarity)
        log.append(f"Restkante Zusatz O/U/L/R: {extra[0]}/{extra[1]}/{extra[2]}/{extra[3]} px")
        return p,ow,oh,polarity,extra
    return None


def residual_margins(rgb, p, w, h, polarity):
    """Inspect the rectified image after the standard safety crop.

    Only trim a sustained, near-neutral frame strip attached to an edge.
    Determine once on the reference development, reuse for all RAW variants.
    """
    W,H=w,h
    dst=np.float32([[0,0],[W-1,0],[W-1,H-1],[0,H-1]])
    g=cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY)
    g=cv2.warpPerspective(g,cv2.getPerspectiveTransform(p,dst),(W,H),borderMode=cv2.BORDER_REPLICATE)
    x,y=max(1,round(W*.015)),max(1,round(H*.015))
    g=g[y:H-y,x:W-x]
    result=[]
    for edge in (g,g[::-1],g.T,g.T[::-1]):
        depth,span=edge.shape
        limit=max(3,round(depth*.04))
        positions=np.linspace(.05*span,.95*span,41).astype(int)
        hits=[]
        for k in positions:
            half=max(2,round(span*.001))
            profile=np.median(edge[:limit+24,max(0,k-half):k+half+1],axis=1).astype(np.float32)/np.iinfo(rgb.dtype).max
            if polarity!=1: profile=1-profile
            inner=float(np.median(profile[limit:]))
            base=float(profile[0])
            delta=inner-base
            if delta<max(.025,.12*inner): continue
            threshold=base+.85*delta
            for j in range(1,limit):
                if np.median(profile[j:j+8])>=threshold and np.percentile(profile[j:j+8],20)>=base+.65*delta:
                    hits.append(j); break
        # Already confirmed four-sided frame: accept partial residual strips.
        if len(hits)>=5:
            cut=min(limit,int(np.ceil(np.percentile(hits,95)))+max(3,round(depth*.002)))
            result.append(cut)
        else: result.append(0)
    return tuple(result)


def describe(geo, diagnostics):
    status='Positivrahmen nicht erkannt' if geo is None else f'Positivrahmen erkannt ({"dunkel" if geo[3]==1 else "hell"}) | Rand 1,5% je Seite'
    return status+' | T48: '+'; '.join(diagnostics)

def apply_geometry(rgb, geo):
    if geo is None: return rgb
    p,w,h,_=geo[:4]
    dst=np.float32([[0,0],[w-1,0],[w-1,h-1],[0,h-1]])
    out=cv2.warpPerspective(rgb,cv2.getPerspectiveTransform(p,dst),(w,h),borderMode=cv2.BORDER_REPLICATE)
    x,y=max(1,round(w*.015)),max(1,round(h*.015))
    t,b,l,r=geo[4] if len(geo)>4 else (0,0,0,0)
    return out[y+t:h-y-b,x+l:w-x-r]


def crop(rgb):
    diagnostics=[]
    geo=geometry(rgb,diagnostics)
    return apply_geometry(rgb,geo),describe(geo,diagnostics)
