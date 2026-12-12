"""Experimental independent inner-edge detection, diagnostic mode only."""
import cv2
import numpy as np


def strip_ok(e, m1, c1, m2, c2, xs):
    # A frame strip must be substantially uniform, not textured motif content.
    values=[]; spreads=[]
    for x in xs:
        a,b=sorted((round(m1*x+c1),round(m2*x+c2)))
        pad=max(1,(b-a)//5)
        z=e[max(0,a+pad):min(e.shape[0],b-pad),max(0,x-2):x+3]
        if z.size<5: continue
        values.append(float(np.median(z)))
        spreads.append(float(np.percentile(z,90)-np.percentile(z,10)))
    return len(values)>=12 and np.percentile(spreads,80)<.045 and np.percentile(values,90)-np.percentile(values,10)<.065


def clipped_strip_ok(e, m1, c1, m2, c2, xs, support, adjacent, k, log):
    # Coordinates are inward-facing; adjacent boundaries delimit the visible strip.
    d,n=e.shape
    values=[]; spreads=[]; used=[]
    for x in xs:
        a,b=round(m1*x+c1),round(m2*x+c2)
        if b-a<k or b-a>d*.12: continue
        if min(abs(x-u) for u in support)>1: continue
        mid=(a+b)/2
        lo=adjacent[0][0]*mid+adjacent[0][1]
        hi=n-1-(adjacent[1][0]*mid+adjacent[1][1])
        if x<lo+2*k or x>hi-2*k: continue
        pad=max(2,(b-a)//4)
        z=e[max(0,a+pad):min(d,b-pad),max(0,x-2):x+3]
        if z.size<5: continue
        values.append(float(np.median(z))); spreads.append(float(np.ptp(np.percentile(z,[10,90])))); used.append(x)
    if len(used)<12 or np.ptp(used)<n*.35: return False
    gaps=(c2-c1)+(m2-m1)*np.array(used)
    if np.ptp(gaps)>max(2*k,.35*np.median(gaps)): return False
    local=float(np.percentile(spreads,80)); global_=float(np.ptp(np.percentile(values,[10,90])))
    ok=local<.045 and global_<.065
    log(f'T81 begrenzter Rahmenstreifen: {len(used)} Linien | lokal {local:.4f} | global {global_:.4f} | {ok}')
    return ok


def partial_pair_ok(e,m,c,v,adj,k,log):
    d,n=e.shape; _,contrast,mm,cc,_,support=v
    if abs(mm-m)>.025 or contrast<.035: return False
    mid=(m*support+c+mm*support+cc)/2
    lo=adj[0][0]*mid+adj[0][1]+2*k
    hi=n-1-adj[1][0]*mid-adj[1][1]-2*k
    t=(support-lo)/np.maximum(1,hi-lo)
    valid=(t>=0)&(t<=1)
    x=support[valid]; t=t[valid]
    if len(x)<12 or sum(t<.35)<3 or sum(t>.65)<3: return False
    good=[]; values=[]
    for u,f in zip(x,t):
        a,b=round(m*u+c),round(mm*u+cc)
        pad=max(2,(b-a)//4)
        z=e[a+pad:b-pad,max(0,int(u)-2):int(u)+3]
        if z.size<5: continue
        if np.ptp(np.percentile(z,[10,90]))<.045:
            good.append(f); values.append(float(np.median(z)))
    gaps=(cc-c)+(mm-m)*x
    ok=(len(good)>=12 and len(good)>=.8*len(x) and sum(f<.35 for f in good)>=3 and sum(f>.65 for f in good)>=3 and np.ptp(np.percentile(values,[10,90]))<.065 and np.ptp(gaps)<=max(2*k,.35*np.median(gaps)))
    log(f'T85 sichtbare Doppelrandstreifen: {len(good)}/{len(x)} | {ok}')
    return ok


def exterior_ok(e,m,c):
    d,n=e.shape; values=[]; good=0; total=0
    for x in np.linspace(n*.08,n*.92,33).astype(int):
        j=round(m*x+c); pad=max(2,d//150)
        if j<3*pad: continue
        z=e[:j-pad,max(0,x-2):x+3]; total+=1
        if z.size and np.percentile(z,90)-np.percentile(z,10)<.055:
            good+=1; values.append(float(np.median(z)))
    return total>=18 and good>=.85*total and np.ptp(values)<.10


def layered_exterior_ok(e,m,c,adjacent,k,sign,log,support):
    d,n=e.shape; values=[]; positions=[]; total=0
    for x in np.linspace(n*.12,n*.88,33).astype(int):
        j=round(m*x+c)
        lo=adjacent[0][0]*j+adjacent[0][1]
        hi=n-1-adjacent[1][0]*j-adjacent[1][1]
        if not lo+2*k<x<hi-2*k or j<5*k or j+3*k>=d: continue
        if not any(abs(x-u)<=1 for u in support): continue
        total+=1
        z=e[j-4*k:j-k,max(0,x-2):x+3]
        inside=e[j+k:j+3*k,max(0,x-2):x+3]
        v=float(np.median(z)); delta=float(np.median(inside))-v
        if np.ptp(np.percentile(z,[10,90]))<.045 and delta*sign>=.035:
            values.append(v); positions.append(x)
    ok=(total>=12 and len(values)>=12 and len(values)>=.80*total
        and sum(x<n*.35 for x in positions)>=3
        and sum(x>n*.65 for x in positions)>=3
        and np.ptp(np.percentile(values,[10,90]))<.065)
    log(f'T84 bestätigte Außenstreifen: {len(values)}/{total} | Stützpunkte {len(support)} | Positionen {positions} | {ok}')
    return ok


def detect(rgb, residual=False, trace=None):
    def log(msg):
        if trace is not None: trace.append(str(msg))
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
        log(f"{name}: Suchbereich {limit/s:.0f} Originalpixel; Rohpunkte {len(hits)}; Messlinien {len(set(v[0] for v in hits))}/33")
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
                        if trace is not None and count>=5:
                            log(f"{name} Hauptsuche: Tiefe {width/s:.0f}px Winkel {np.degrees(np.arctan(m)):.2f} Kontrast {np.median(sel[:,2])*100:+.2f}% Punkte {count}/33 | "+("zu wenig Punkte" if count<(29 if residual else 20) else "Tiefe unzulässig" if width<k or width>limit else "Kandidat"))
                        if count< (29 if residual else 20) or width<k or width>limit: continue
                        score=(count, width)
                        candidates.append((score,sel,m,width,sign))
                        if count>= (29 if residual else 25) and (best is None or score>best[0]): best=(score,sel,m,width)
        if best is not None and not residual:
            _,_,bm,bw=best
            sign0=np.sign(np.median(best[1][:,2]))
            paired=[q for q in candidates if q[4]!=sign0 and q[3]>bw+2*k and abs(q[2]-bm)<.035 and q[0][0]>=20 and q[3]-bw<=d*.12]
            log(f"{name}: Doppelrand geometrisch passende Kandidaten {len(paired)}")
            paired=[q for q in paired if strip_ok(e,bm,bw-bm*n/2,q[2],q[3]-q[2]*n/2,xs)]
            log(f"{name}: Doppelrand nach Homogenitätsprüfung {len(paired)}")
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
                        candidates.append((len(pts),float(np.median(np.abs(pts[:,2]))),mm,cc,b,sign,pts[:,0].copy()))
            if candidates:
                q=max(candidates,key=lambda q:(q[0],q[1]))
                # Reject ambiguous competing lines unless they form a plausible frame pair.
                rivals=[v for v in candidates if abs(v[4]-q[4])>3*k and v[0]>=q[0]-2]
                if rivals and all(v[5]!=q[5] and abs(v[2]-q[2])<.025 for v in rivals):
                    q=max([q]+rivals,key=lambda v:v[4]); rivals=[]
                e=(g,g[::-1],g.T,g.T[::-1])[i]
                exterior=not rivals and exterior_ok(e,q[2],q[3])
                layered=False
                if not rivals and not exterior:
                    adj=[lines[j] for j in range(4) if j//2!=i//2]
                    if i in (1,3): adj=[(-am,ac+am*(d-1)) for am,ac in adj]
                    strong=sum('33/33' in r for r in reports[:4])==3
                    log(f'{name} T84: Kandidat {q[4]/s:.0f}px | {q[0]}/33 | Referenzen stark {strong}')
                    if strong and abs(q[2]-expected)<.025 and q[4]<=d*.10:
                        layered=layered_exterior_ok(e,q[2],q[3],adj,k,q[5],log,q[6])
                if not rivals and (exterior or layered):
                    if layered: reports.append(f'{name}: T84 unterbrochener Außenrahmen bestätigt')
                    count,contrast,m,c,_,_,_=q; lines[i]=(m,c)
                    reports.append(f'{name}: geometrische Nachsuche erfolgreich | {count}/33 | {(m*n/2+c)/s:.0f} px | Winkel {np.degrees(np.arctan(m)):.2f}° | Kontrast {contrast*100:.1f}%')
                else: reports.append(f'{name}: Nachsuche '+('mehrdeutig' if rivals else 'Außenfläche nicht bestätigt')+'; kein Zusatzschnitt')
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
            if not exterior_ok((g,g[::-1],g.T,g.T[::-1])[i],m,c):
                reports.append(f"{name}: T78 Nachsuche ohne homogenen Außenstreifen verworfen"); continue
            lines[i]=(m,c)
            reports.append(f'{name}: T62 unterbrochene Kante | {count}/33 | {(m*n/2+c)/s:.0f} px | Kontrast {contrast*100:.1f}%')
    # T63: search for a weaker, opposite-polarity inner edge behind
    # an already accepted narrow outer edge. Preserve established frame pairs.
    if not residual:
        for i,(m,c) in enumerate(lines):
            name,arr,d,n,k,xs,limit=evidence[i]
            depth=m*n/2+c
            log(f"{name} T77: Ausgangskante {depth/s:.0f}px; Suchgrenze {d*.22/s:.0f}px; Paar vorhanden {any(v[0]==name for v in outer)}")
            if not (k<=depth<=d*.22) or any(v[0]==name for v in outer):
                log(f"{name} T77: übersprungen (Tiefe oder vorhandenes Paar)"); continue
            e=(g,g[::-1],g.T,g.T[::-1])[i]
            hits=[]; signs=[]
            for x in xs:
                p=np.median(e[:,max(0,x-3):x+4],axis=1)
                j=round(m*x+c)
                if j>=k and j+2*k<d:
                    signs.append(float(np.median(p[j+k:j+2*k])-np.median(p[j-k:j])))
            log(f"{name} T77: Außenkontrast {np.median(signs)*100 if signs else 0:+.2f}%")
            if not signs or abs(np.median(signs))<.035: log(f"{name} T77: Außenkontrast zu schwach"); continue
            sign=-np.sign(np.median(signs))
            for x in xs:
                p=np.median(e[:,max(0,x-3):x+4],axis=1)
                start=max(k,round(m*x+c)+2*k)
                stop=min(int(d*.30),round(m*x+c+d*.12),d-3*k)
                for j in range(start,stop):
                    a=np.median(p[j-k:j]); b=np.median(p[j+k:j+2*k]); delta=float(b-a)
                    if delta*sign<.012: continue
                    if max(np.median(abs(p[j-k:j]-a)),np.median(abs(p[j+k:j+3*k]-b)))>abs(delta)*.5: continue
                    hits.append((x,j,delta))
            log(f"{name} T77: Rohpunkte {len(hits)}")
            if not hits: continue
            a=np.array(hits); candidates=[]; clipped_candidates=[]; partial_candidates=[]
            adj=[lines[j] for j in range(4) if j//2!=i//2]
            if i in (1,3):
                adj=[(-am,ac+am*(d-1)) for am,ac in adj]
            partial=any(not any(line) for line in lines)
            for mm in np.linspace(m-.035,m+.035,19):
                offsets=a[:,1]-mm*(a[:,0]-n/2)
                for b in np.unique(np.round(offsets/k).astype(int))*k:
                    sel=a[np.abs(offsets-b)<=k*.7]
                    pts=np.array([min(sel[sel[:,0]==x],key=lambda q:abs(q[1]-mm*(x-n/2)-b)) for x in np.unique(sel[:,0])])
                    reason = "zu wenig Punkte" if len(pts)<12 else "Endbereiche unzureichend" if sum(pts[:,0]<n*.35)<3 or sum(pts[:,0]>n*.65)<3 else "Punkte OK"
                    if trace is not None and len(pts)>=3: log(f"{name} T77: {b/s:.0f}px Winkel {np.degrees(np.arctan(mm)):.2f} Kontrast {np.median(pts[:,2])*100:+.2f}% {len(pts)}/33 | {reason}")
                    relaxed=reason == "Endbereiche unzureichend" and partial and len(pts)>=24
                    if reason != "Punkte OK" and not relaxed and not (partial and len(pts)>=12): continue
                    slope,intercept=np.polyfit(pts[:,0],pts[:,1],1)
                    gaps=np.array([intercept-c,(slope-m)*(n-1)+intercept-c])
                    if min(gaps)<k or max(gaps)>d*.12 or abs(slope-m)>.035: log(f"{name} T77: {b/s:.0f}px Geometrie verworfen; Abstand {gaps/s}"); continue
                    if np.median(abs(pts[:,1]-slope*pts[:,0]-intercept))>k*.5: log(f"{name} T77: {b/s:.0f}px Linienabweichung zu groß"); continue
                    v=(len(pts),float(np.median(abs(pts[:,2]))),slope,intercept,b,pts[:,0])
                    if partial: partial_candidates.append(v)
                    if relaxed:
                        mid=(m*pts[:,0]+c+slope*pts[:,0]+intercept)/2
                        lo=adj[0][0]*mid+adj[0][1]+2*k
                        hi=n-1-adj[1][0]*mid-adj[1][1]-2*k
                        t=(pts[:,0]-lo)/np.maximum(1,hi-lo)
                        valid=(t>=0)&(t<=1)
                        ok=sum(valid & (t<.35))>=3 and sum(valid & (t>.65))>=3
                        log(f'{name} T82: {b/s:.0f}px sichtbare Endbereiche {ok}')
                        if ok: clipped_candidates.append(v)
                    elif reason == "Punkte OK": candidates.append(v)
            if trace is not None:
                for v in candidates: log(f"{name} T77: {v[4]/s:.0f}px {v[0]}/33 | Homogenität {strip_ok(e,m,c,v[2],v[3],xs)}")
            strict=[v for v in candidates if strip_ok(e,m,c,v[2],v[3],xs)]
            if not strict and any(not any(line) for line in lines):
                adj=[lines[j] for j in range(4) if j//2!=i//2]
                if i in (1,3):
                    adj=[(-am,ac+am*(d-1)) for am,ac in adj]
                strict=[v for v in candidates if v[0]>=24 and abs(v[2]-m)<.025 and clipped_strip_ok(e,m,c,v[2],v[3],xs,v[5],adj,k,log)]
                log(f'{name}: T81 begrenzte Doppelrandprüfung: {len(strict)} Kandidaten')
            if not strict and partial:
                strict=[v for v in clipped_candidates if abs(v[2]-m)<.025 and clipped_strip_ok(e,m,c,v[2],v[3],xs,v[5],adj,k,log)]
                log(f'{name}: T82 sichtbare Endbereiche: {len(strict)} Kandidaten')
            if not strict and partial and i>=2 and any(adj[0]) + any(adj[1]) >= 1:
                strict=[v for v in partial_candidates if partial_pair_ok(e,m,c,v,adj,k,log)]
                log(f'{name}: T85 unterbrochener Doppelrand: {len(strict)} Kandidaten')
            candidates=strict
            if not candidates:
                reports.append(f'{name}: T77 keine sichere schwache Innenkante'); continue
            q=max(candidates,key=lambda v:(v[0],v[1]))
            if any(abs(v[4]-q[4])>2*k and v[0]>=q[0]-3 for v in candidates):
                reports.append(f'{name}: T77 Innenkante mehrdeutig; unverändert'); continue
            count,contrast,mm,cc,_,_=q
            outer.append((name,m,depth,n)); lines[i]=(mm,cc)
            reports.append(f'{name}: T77 schwache Innenkante | {count}/33 | {(mm*n/2+cc)/s:.0f} px | Kontrast {contrast*100:.1f}%')
    # Wide, bright exterior connected to the image boundary. Fit its boundary
    # only on scanlines where it actually exists; missing sides remain missing.
    if not residual:
        for i,e in enumerate((g,g[::-1],g.T,g.T[::-1])):
            name=('Oben','Unten','Links','Rechts')[i]; d,n=e.shape
            xs=np.linspace(n*.04,n*.96,65).astype(int); hits=[]
            for x in xs:
                profile=np.median(e[:,max(0,x-2):x+3],axis=1)
                base=float(np.median(profile[:max(3,d//100)]))
                # RAW negative exterior can be nearly black or nearly white.
                if base>.12 and base<.88: continue
                diff=np.abs(profile-base); k=max(3,d//150)
                good=np.convolve((diff>.055).astype(float),np.ones(k),mode='valid')>=k*.9
                idx=np.flatnonzero(good)
                if not len(idx): continue
                j=int(idx[0]); j+=int(np.argmax(diff[j:min(d,j+2*k)]>max(.055, float(np.max(diff[j:min(d,j+2*k)]))*.5)))
                if not d*.025<j<d*.65: continue
                if np.percentile(diff[:max(1,j-k)],90)>.035: continue
                hits.append((x,j))
            if len(hits)<18: continue
            a=np.array(hits); best=None
            for m in np.linspace(-.10,.10,41):
                off=a[:,1]-m*a[:,0]
                for c in np.unique(np.round(off/4)*4):
                    pts=a[np.abs(off-c)<=5]
                    if len(pts)<18 or np.ptp(pts[:,0])<n*.28: continue
                    if best is None or len(pts)>len(best): best=pts
            if best is None: continue
            m,c=np.polyfit(best[:,0],best[:,1],1)
            if not exterior_ok(e,m,c):
                reports.append(f"{name}: T78 Außenfläche nicht durchgehend; verworfen"); continue
            if min(c,c+m*(n-1))<0 or max(c,c+m*(n-1))>d*.65: continue
            old=lines[i]; depth=m*n/2+c
            if any(old) and depth<old[0]*n/2+old[1]+d*.025: continue
            # Look for a uniform dark/bright film border behind the exterior.
            inner=[]
            for x,j in best:
                profile=np.median(e[:,max(0,x-2):x+3],axis=1); j=int(j); k=max(3,d//150)
                if j+3*k>=d: continue
                v=float(np.median(profile[j+k:j+2*k])); base=float(np.median(profile[:k]))
                for z in range(j+2*k,min(d-2*k,j+int(d*.12))):
                    b=float(np.median(profile[z+k:z+2*k]))
                    if (b-v)*(v-base)<0 and abs(b-v)>.045 and np.percentile(abs(profile[j+k:z]-v),90)<.04:
                        inner.append((x,z)); break
            if len(inner)>=max(15,len(best)*.65):
                mm,cc=np.polyfit(np.array(inner)[:,0],np.array(inner)[:,1],1)
                if abs(mm-m)<.025 and strip_ok(e,m,c,mm,cc,best[:,0]):
                    outer.append((name,m,depth,n)); m,c=mm,cc
            lines[i]=(m,c); reports.append(f'{name}: T77 zusammenhängende Außenfläche | {len(best)}/65 | {(m*n/2+c)/s:.0f} px')
    t,b,l,r=lines; b=(-b[0],H-1-b[1]); r=(-r[0],W-1-r[1])
    def cross(y,x):
        m,c=y; n,d=x; u=(n*c+d)/(1-n*m); return u,m*u+c
    p=np.float32([cross(t,l),cross(t,r),cross(b,r),cross(b,l)])
    if not cv2.isContourConvex(p) or cv2.contourArea(p)<.25*H*W or np.any(p< -5) or np.any(p>np.array([W,H])+5):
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
