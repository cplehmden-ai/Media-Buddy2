"""Experimental independent inner-edge detection, diagnostic mode only."""
import cv2
import numpy as np


def detect(rgb, residual=False):
    h,w=rgb.shape[:2]; s=min(1,1400/max(h,w))
    g=cv2.resize(cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY),(round(w*s),round(h*s)),interpolation=cv2.INTER_AREA).astype(np.float32)/np.iinfo(rgb.dtype).max
    H,W=g.shape; g=cv2.GaussianBlur(g,(5,5),0)
    lines=[]; reports=[]; outer=[]; evidence=[]
    for name,e in zip(('Oben','Unten','Links','Rechts'),(g,g[::-1],g.T,g.T[::-1])):
        d,n=e.shape; limit=int(d*.22); k=max(3,round(d*.005)); xs=np.linspace(n*.12,n*.88,33).astype(int); hits=[]
        for x in xs:
            p=np.median(e[:limit+3*k,max(0,x-3):x+4],axis=1)
            for j in range(k,limit):
                a=np.median(p[j-k:j]); b=np.median(p[j+k:j+2*k]); delta=b-a
                if abs(delta)<.035: continue
                if np.median(np.abs(p[j+k:j+3*k]-b))>abs(delta)*.35: continue
                if np.median(np.abs(p[j-k:j]-a))>abs(delta)*.35: continue
                hits.append((x,j,float(delta)))
        arr=np.array(hits); evidence.append((name,arr,d,n,k,xs,limit)); best=None; candidates=[]
        if len(arr):
            # Search coherent lines, separately for both contrast polarities.
            for sign in (-1,1):
                a=arr[arr[:,2]*sign>0]
                if not len(a): continue
                for m in np.linspace(-.10,.10,41):
                    bins=np.round((a[:,1]-m*(a[:,0]-n/2))/max(3,k)).astype(int)
                    for b in np.unique(bins):
                        sel=a[np.abs(a[:,1]-m*(a[:,0]-n/2)-b*max(3,k))<=max(3,k)]
                        if not len(sel): continue
                        count=len(np.unique(sel[:,0])); width=b*max(3,k)
                        if count< (29 if residual else 25) or width<k or width>limit: continue
                        score=(count, width)
                        candidates.append((score,sel,m,width,sign))
                        if best is None or score>best[0]: best=(score,sel,m,width)
        if best is not None:
            _,_,bm,bw=best
            sign0=np.sign(np.median(best[1][:,2]))
            paired=[q for q in candidates if q[4]!=sign0 and q[3]>bw+2*k and abs(q[2]-bm)<.035 and q[0][0]>=25]
            if paired:
                q=max(paired,key=lambda q:(q[0][0],-abs(q[2]-bm),-q[3]))
                outer.append((name,bm,bw,n))
                best=q[:4]
                reports.append(f"{name}: paralleles Kantenpaar; innere Kante gewählt")
        if best is None:
            lines.append((0.,0.)); reports.append(f'{name}: keine sichere Kante; kein zusätzlicher Schnitt'); continue
        _,sel,m,b=best
        # One representative per sampling position.
        pts=np.array([min(sel[sel[:,0]==x],key=lambda q:abs(q[1]-m*(x-n/2)-b)) for x in np.unique(sel[:,0])]); m,c=np.polyfit(pts[:,0],pts[:,1],1)
        if min(c,c+m*(n-1)) < -k or max(c,c+m*(n-1))>limit+k:
            lines.append((0.,0.)); reports.append(f'{name}: Geometrie verworfen'); continue
        lines.append((m,c)); reports.append(f'{name}: {((m*n/2+c)/s):.0f} px | {len(pts)}/33 | Winkel {np.degrees(np.arctan(m)):.2f}° | Kontrast {np.median(pts[:,2])*100:+.1f}%')
    # Only recover a single missing side, using the other three as geometry.
    missing=[i for i,(m,c) in enumerate(lines) if m==0 and c==0]
    if not residual and len(missing)==1:
        i=missing[0]; name,arr,d,n,k,xs,limit=evidence[i]
        opposite=lines[i^1][0]
        # In inward-facing coordinates, opposite slopes have opposite signs.
        expected=-opposite
        adjacent=[lines[j][0] for j in range(4) if j//2!=i//2]
        if abs(adjacent[0]+adjacent[1])<=.045 and len(arr):
            candidates=[]
            for sign in (-1,1):
                a=arr[arr[:,2]*sign>0]
                for m in np.linspace(expected-.025,expected+.025,11):
                    if not len(a): continue
                    offsets=a[:,1]-m*(a[:,0]-n/2)
                    for b in np.unique(np.round(offsets/k).astype(int))*k:
                        if not k<=b<=limit: continue
                        sel=a[np.abs(offsets-b)<=k]
                        pts=np.array([min(sel[sel[:,0]==x],key=lambda q:abs(q[1]-m*(x-n/2)-b)) for x in np.unique(sel[:,0])])
                        if len(pts)<12: continue
                        # Require evidence near both ends, not just one motif edge.
                        if sum(pts[:,0]<n*.35)<3 or sum(pts[:,0]>n*.65)<3: continue
                        mm,cc=np.polyfit(pts[:,0],pts[:,1],1)
                        if abs(mm-expected)>.03 or min(cc,cc+mm*(n-1))<0 or max(cc,cc+mm*(n-1))>limit: continue
                        err=np.abs(pts[:,1]-mm*pts[:,0]-cc)
                        if np.median(err)>k*.65: continue
                        candidates.append((len(pts),float(np.median(np.abs(pts[:,2]))),mm,cc,b,sign))
            if candidates:
                q=max(candidates,key=lambda q:(q[0],q[1]))
                # Reject ambiguous competing lines unless they form a plausible frame pair.
                rivals=[v for v in candidates if abs(v[4]-q[4])>3*k and v[0]>=q[0]-2]
                if rivals and all(v[5]!=q[5] and abs(v[2]-q[2])<.025 for v in rivals):
                    q=max([q]+rivals,key=lambda v:v[4]); rivals=[]
                if not rivals:
                    count,contrast,m,c,_,_=q; lines[i]=(m,c)
                    reports.append(f'{name}: geometrische Nachsuche erfolgreich | {count}/33 | {(m*n/2+c)/s:.0f} px | Winkel {np.degrees(np.arctan(m)):.2f}° | Kontrast {contrast*100:.1f}%')
                else: reports.append(f'{name}: Nachsuche mehrdeutig; kein Zusatzschnitt')
            else: reports.append(f'{name}: Nachsuche ohne ausreichende Evidenz')
    # T62: independently recover interrupted, narrow peripheral edges.
    # Keep T61 results intact; do not use relaxed evidence for residual trimming.
    if not residual:
        for i,(m0,c0) in enumerate(lines):
            if m0 or c0: continue
            name,arr,d,n,k,xs,limit=evidence[i]
            if not len(arr): continue
            candidates=[]
            for sign in (-1,1):
                a=arr[arr[:,2]*sign>0]
                if not len(a): continue
                for m in np.linspace(-.06,.06,49):
                    offsets=a[:,1]-m*(a[:,0]-n/2)
                    for b in np.unique(np.round(offsets/k).astype(int))*k:
                        if not k<=b<=d*.09: continue
                        sel=a[np.abs(offsets-b)<=k]
                        pts=np.array([min(sel[sel[:,0]==x],key=lambda q:abs(q[1]-m*(x-n/2)-b)) for x in np.unique(sel[:,0])])
                        if len(pts)<18: continue
                        # Distributed support despite lettering or isolated interruptions.
                        if any(sum((pts[:,0]>=lo*n)&(pts[:,0]<hi*n))<3 for lo,hi in ((.1,.3),(.3,.5),(.5,.7),(.7,.9))): continue
                        mm,cc=np.polyfit(pts[:,0],pts[:,1],1)
                        ends=(cc,cc+mm*(n-1))
                        if min(ends)<0 or max(ends)>d*.10: continue
                        if np.median(np.abs(pts[:,1]-mm*pts[:,0]-cc))>k*.55: continue
                        opp=lines[i^1]
                        if any(opp) and abs(mm+opp[0])>.035: continue
                        candidates.append((len(pts),float(np.median(np.abs(pts[:,2]))),mm,cc,b,sign))
            if not candidates: continue
            q=max(candidates,key=lambda v:(v[0],v[1]))
            rivals=[v for v in candidates if abs(v[4]-q[4])>2*k and v[0]>=q[0]-3]
            if rivals:
                reports.append(f'{name}: T62 unterbrochene Kante mehrdeutig; unverändert'); continue
            count,contrast,m,c,_,_=q
            lines[i]=(m,c)
            reports.append(f'{name}: T62 unterbrochene Kante | {count}/33 | {(m*n/2+c)/s:.0f} px | Kontrast {contrast*100:.1f}%')
    # T63: search for a weaker, opposite-polarity inner edge behind
    # an already accepted narrow outer edge. Preserve established frame pairs.
    if not residual:
        for i,(m,c) in enumerate(lines):
            name,arr,d,n,k,xs,limit=evidence[i]
            depth=m*n/2+c
            if not (k<=depth<=d*.06) or any(v[0]==name for v in outer): continue
            e=(g,g[::-1],g.T,g.T[::-1])[i]
            hits=[]; signs=[]
            for x in xs:
                p=np.median(e[:,max(0,x-3):x+4],axis=1)
                j=round(m*x+c)
                if j>=k and j+2*k<d:
                    signs.append(float(np.median(p[j+k:j+2*k])-np.median(p[j-k:j])))
            if not signs or abs(np.median(signs))<.035: continue
            sign=-np.sign(np.median(signs))
            for x in xs:
                p=np.median(e[:,max(0,x-3):x+4],axis=1)
                start=max(k,round(m*x+c)+2*k)
                stop=min(int(d*.12),round(m*x+c+d*.07),d-3*k)
                for j in range(start,stop):
                    a=np.median(p[j-k:j]); b=np.median(p[j+k:j+2*k]); delta=float(b-a)
                    if delta*sign<.012: continue
                    if max(np.median(abs(p[j-k:j]-a)),np.median(abs(p[j+k:j+3*k]-b)))>abs(delta)*.5: continue
                    hits.append((x,j,delta))
            if not hits: continue
            a=np.array(hits); candidates=[]
            for mm in np.linspace(m-.018,m+.018,13):
                offsets=a[:,1]-mm*(a[:,0]-n/2)
                for b in np.unique(np.round(offsets/k).astype(int))*k:
                    sel=a[np.abs(offsets-b)<=k*.7]
                    pts=np.array([min(sel[sel[:,0]==x],key=lambda q:abs(q[1]-mm*(x-n/2)-b)) for x in np.unique(sel[:,0])])
                    if len(pts)<20 or any(sum((pts[:,0]>=lo*n)&(pts[:,0]<hi*n))<3 for lo,hi in ((.1,.3),(.3,.5),(.5,.7),(.7,.9))): continue
                    slope,intercept=np.polyfit(pts[:,0],pts[:,1],1)
                    gaps=np.array([intercept-c,(slope-m)*(n-1)+intercept-c])
                    if min(gaps)<k or max(gaps)>d*.08 or abs(slope-m)>.022: continue
                    if np.median(abs(pts[:,1]-slope*pts[:,0]-intercept))>k*.5: continue
                    candidates.append((len(pts),float(np.median(abs(pts[:,2]))),slope,intercept,b))
            if not candidates:
                reports.append(f'{name}: T63 keine sichere schwache Innenkante'); continue
            q=max(candidates,key=lambda v:(v[0],v[1]))
            if any(abs(v[4]-q[4])>2*k and v[0]>=q[0]-3 for v in candidates):
                reports.append(f'{name}: T63 Innenkante mehrdeutig; unverändert'); continue
            count,contrast,mm,cc,_=q
            outer.append((name,m,depth,n)); lines[i]=(mm,cc)
            reports.append(f'{name}: T63 schwache Innenkante | {count}/33 | {(mm*n/2+cc)/s:.0f} px | Kontrast {contrast*100:.1f}%')
    t,b,l,r=lines; b=(-b[0],H-1-b[1]); r=(-r[0],W-1-r[1])
    def cross(y,x):
        m,c=y; n,d=x; u=(n*c+d)/(1-n*m); return u,m*u+c
    p=np.float32([cross(t,l),cross(t,r),cross(b,r),cross(b,l)])
    if not cv2.isContourConvex(p) or cv2.contourArea(p)<.5*H*W or np.any(p< -5) or np.any(p>np.array([W,H])+5):
        reports.append('Geometrie verworfen; kein Beschnitt'); return None,reports,outer
    p=np.clip(p,[0,0],[W-1,H-1]).astype(np.float32); p*=np.array([(w-1)/(W-1),(h-1)/(H-1)],np.float32)
    if not any(abs(m)+abs(c)>0 for m,c in lines): return None,reports,outer
    return p,reports,outer


def compare(rgb):
    p,report,outer=detect(rgb); maximum=np.iinfo(rgb.dtype).max
    def positive(a):
        g=maximum-cv2.cvtColor(a,cv2.COLOR_RGB2GRAY); return cv2.cvtColor(g,cv2.COLOR_GRAY2RGB)
    before=positive(rgb); overlay=(before.astype(np.float32)*255/maximum).astype(np.uint8)
    if p is None: return before,overlay,before,report+['Keine sichere Geometrie; Ergebnis nicht als randfrei bestätigt.']
    for name,m,b,n in outer:
        H,W=rgb.shape[:2]; scale=min(1,1400/max(H,W)); d=H if name in ("Oben","Unten") else W
        pts=[]
        for x in (0,n-1):
            y=(b+m*(x-n/2))/scale
            if name in ("Unten","Rechts"): y=d-1-y
            pts.append((round(x/scale),round(y)) if name in ("Oben","Unten") else (round(y),round(x/scale)))
        cv2.line(overlay,*pts,(255,0,0),max(2,round(max(H,W)*.002)))
    cv2.polylines(overlay,[np.rint(p).astype(np.int32)],True,(0,255,0),max(2,round(max(rgb.shape[:2])*.002)))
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
        if len(active)==1 and fractions[active[0]]<=.08 and any('33/33' in q and q.startswith(('Oben','Unten','Links','Rechts')[active[0]]+':') for q in details):
            cuts=np.ceil(offsets).astype(int); cuts[fractions<=.004]=0
            t,b,l,r=cuts; out=out[t:H-b,l:W-r]; report.append(f'Restbeschnitt O/U/L/R: {cuts.tolist()} px')
            _,final,_=detect(out,residual=True); report.extend(final)
    return before,overlay,positive(out),report
