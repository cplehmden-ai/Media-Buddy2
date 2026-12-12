"""Adaptive multiscale defect detection, native RGB uint8 resolution."""
import cv2
import numpy as np

RETOUCH_BUILD = "67"
BRIGHT_EDGE_FACTOR = 0.90
COLOR_BRIGHT_EDGE_FACTOR = 0.70

def bright_edge_limit(texture, color_special=False):
    factor = COLOR_BRIGHT_EDGE_FACTOR if color_special else BRIGHT_EDGE_FACTOR
    return max(20., factor * texture)


def eye_regions(g):
    # Optional OpenCV feature: missing bindings or cascade data must not abort.
    try:
        factory=getattr(cv2,'CascadeClassifier',None)
        data=getattr(getattr(cv2,'data',None),'haarcascades',None)
        if not callable(factory) or not data: return [],False
        from pathlib import Path
        path=Path(data)/'haarcascade_frontalface_default.xml'
        if not path.is_file(): return [],False
        s=min(1.,1200/max(g.shape)); small=cv2.resize(g,None,fx=s,fy=s) if s<1 else g
        detector=factory(str(path))
        if detector.empty(): return [],False
        faces=detector.detectMultiScale(cv2.equalizeHist(small),1.08,4,minSize=(35,35))
        return [(int((x+.08*w)/s),int((y+.15*h)/s),int((x+.92*w)/s),int((y+.86*h)/s)) for x,y,w,h in faces],True
    except Exception:
        return [],False


def retouch(rgb,sensitivity=50,diagnostics=False, inspection=None, color_negative=False, compact_diagnostics=False, repair_rgb=None, negative=False, fiber_rgb=None):
    negative = negative or color_negative
    target_rgb=rgb if repair_rgb is None else repair_rgb
    if target_rgb.shape != rgb.shape: raise ValueError("Retusche: Bildgrößen stimmen nicht überein")
    g=cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY); H,W=g.shape
    mask=np.zeros_like(g)
    if not sensitivity: return target_rgb.copy(),target_rgb.copy(),mask,'Ausflecken: aus'
    scale=max(g.shape)/2160; f=g.astype(np.float32)
    coherent=cv2.GaussianBlur(f,(0,0),max(.8,1.3*scale))
    fine=f-cv2.GaussianBlur(f,(0,0),max(.7,scale))
    noise=np.sqrt(np.maximum(0,cv2.blur(fine*fine,(max(3,round(15*scale))|1,)*2)))
    eyes,eye_ok=eye_regions(g); bright_eyes=[(x1,y1,x2,round(y1+(y2-y1)*.43/.71)) for x1,y1,x2,y2 in eyes] if negative else eyes; candidates=[]; rejected=0; protected=0; raw_count=0
    refused=[]; rescued=0; color_rescued=0
    def reject(x,y,w,h,reason,detail=None):
        if diagnostics: refused.append((x,y,w,h,reason,detail))
    # Independent high-threshold pass reproduces Test 21 candidate geometry.
    # Adaptive pass retains Test 22a sensitivity for weak defects.
    for legacy,diameters in ((True,(40,20,10)),(False,(40,20,10,5))):
        for diameter in diameters:
            d=max(3,round(diameter*scale)); k=d|1
            kernel=cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(k,k))
            floor=(10+(100-sensitivity)*.20 if legacy else 5+(100-sensitivity)*.10+(7 if diameter==5 else 0))
            threshold=np.maximum(floor,noise*((3.5+(100-sensitivity)*.035) if legacy else (2.5+(100-sensitivity)*.025))+(3 if legacy else 2))
            for i,op in enumerate((cv2.MORPH_TOPHAT,cv2.MORPH_BLACKHAT)):
                response=cv2.morphologyEx(g,op,kernel)
                polarity_factor=.90 if i==0 else 1.35
                n,labels,stats,_=cv2.connectedComponentsWithStats((response>threshold*polarity_factor).astype(np.uint8),connectivity=8)
                # Vectorized geometry screening avoids Python work for grain peaks.
                boxes=stats[1:]; widths=boxes[:,2]; heights=boxes[:,3]; areas=boxes[:,4]
                spans=np.maximum(widths,heights); small=np.minimum(widths,heights)
                valid=(areas>=max(4,round((d*.16)**2)))&(areas<=d*d)&(spans>=d*.22)&(spans<=d)&(spans<=(4 if legacy else 3)*small)&(areas>=(.22 if legacy else .30)*widths*heights)
                if i==1:
                    valid &= (spans<=2*small)&(areas>=.45*widths*heights)
                for j in np.flatnonzero(valid)+1:
                    x,y,w,h,area=map(int,stats[j]); span=max(w,h); raw_count+=1
                    pad=max(3 if legacy else 4,round(span*(.65 if legacy else .8))); r=max(1,round(d*.09))
                    if x<pad or y<pad or x+w+pad>=W or y+h+pad>=H: rejected+=1; reject(x,y,w,h,'Rand'); continue
                    if any(x-r<ex2 and x+w+r>ex1 and y-r<ey2 and y+h+r>ey1 for ex1,ey1,ex2,ey2 in (bright_eyes if i==0 else eyes)): protected+=1; reject(x,y,w,h,'Gesichtsschutz'); continue
                    if area<max(5,round(((3.5 if legacy else 2.8)*scale)**2)): rejected+=1; continue
                    patch=f[y-pad:y+h+pad,x-pad:x+w+pad]
                    ring=np.ones(patch.shape,bool); q=pad//2; ring[q:patch.shape[0]-q,q:patch.shape[1]-q]=False
                    surround=patch[ring]; local=labels[y:y+h,x:x+w]==j
                    med=np.median(surround); texture=float(np.std(surround)); sign=1 if i==0 else -1
                    contrast=sign*(np.median(f[y:y+h,x:x+w][local])-med)
                    smooth=sign*(np.median(coherent[y:y+h,x:x+w][local])-med)
                    required=max(floor,texture*((3.5 if diameter<=10 else 2.5) if legacy else (3.2 if diameter<=10 else 2.6)))
                    smooth_required=max(9,texture*2) if legacy else max(5,texture*1.6)
                    required *= polarity_factor
                    if i==1: smooth_required *= 1.4
                    if contrast<required or smooth<smooth_required:
                        # Test 26: measure the bright core independently of the
                        # candidate bounding box and broad texture statistics.
                        rescue=False
                        checks=[]
                        def check(name,value,limit,ok):
                            if inspection is not None: checks.append((name,str(value),str(limit),bool(ok)))
                        check("Kontrast",round(float(contrast),2),round(float(required),2),contrast>=required)
                        check("Geglätteter Kontrast",round(float(smooth),2),round(float(smooth_required),2),smooth>=smooth_required)
                        if i==0:
                            margin=max(2,round(3*scale))
                            region=f[y-margin:y+h+margin,x-margin:x+w+margin]
                            check("Umgebung vollständig",region.shape,(h+2*margin,w+2*margin),region.shape==(h+2*margin,w+2*margin))
                            if region.shape==(h+2*margin,w+2*margin):
                                center=np.pad(local,margin)
                                peak=float(np.percentile(region[center],95))
                                level=max(170.,peak- max(12.,.30*(peak-med)))
                                bright=(region>=level).astype(np.uint8)
                                nn,ll,ss,_=cv2.connectedComponentsWithStats(bright,8)
                                yy,xx=np.unravel_index(np.argmax(np.where(center,region,-1)),region.shape)
                                jj=ll[yy,xx]
                                check("Heller Kern vorhanden",int(jj),"> 0",jj!=0)
                                if jj:
                                    bx,by,bw,bh,ba=map(int,ss[jj]); spot=ll==jj
                                    limit=max(5,round(16*scale))
                                    tests=[("Spitzenhelligkeit P95",round(peak,2),190,peak>=190),
                                           ("Spitze minus Umfeldmedian",round(float(peak-med),2),35,peak-med>=35),
                                           ("Kernfläche",ba,max(2,round(scale*scale)),ba>=max(2,round(scale*scale))),
                                           ("Max. Kernausdehnung",max(bw,bh),limit,max(bw,bh)<=limit),
                                           ("Seitenverhältnis",round(max(bw,bh)/min(bw,bh),2),"<= 2.5",max(bw,bh)<=2.5*min(bw,bh)),
                                           ("Flächenfüllung",round(ba/(bw*bh),3),">= 0.48",ba>=.48*bw*bh),
                                           ("Kern ohne Randkontakt",(bx,by,bw,bh),"innerhalb Umgebung",bx>0 and by>0 and bx+bw<region.shape[1] and by+bh<region.shape[0]),
                                           ("Kern innerhalb Kandidat",bool(np.all(center[spot])),True,np.all(center[spot]))]
                                    for test in tests: check(*test)
                                    normal_core=all(t[3] for t in tests)
                                    color_limit=max(5,round(28*scale))
                                    color_tests=[("Farbe: Kontrast",round(float(contrast),2),35,contrast>=35),
                                                 ("Farbe: geglätteter Kontrast",round(float(smooth),2),30,smooth>=30),
                                                 ("Farbe: P95",round(peak,2),245,peak>=245),
                                                 ("Farbe: Kernausdehnung",max(bw,bh),color_limit,limit<max(bw,bh)<=color_limit),
                                                 ("Farbe: Seitenverhältnis",round(max(bw,bh)/min(bw,bh),2),1.8,max(bw,bh)<=1.8*min(bw,bh)),
                                                 ("Farbe: Flächenfüllung",round(ba/(bw*bh),3),0.60,ba>=.60*bw*bh)]
                                    color_core=negative and all(t[3] for t in color_tests) and all(tests[k][3] for k in (1,2,6,7))
                                    if negative:
                                        for test in color_tests: check(*test)
                                    if normal_core or color_core:
                                        step=max(1,round(scale))
                                        near=(cv2.dilate(spot.astype(np.uint8),cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(2*step+1,2*step+1)))>0)&~spot
                                        edge=region[near]
                                        core_level=float(np.median(region[spot]))
                                        color_special=color_core and not normal_core
                                        edge_factor=COLOR_BRIGHT_EDGE_FACTOR if color_special else BRIGHT_EDGE_FACTOR
                                        edge_limit=bright_edge_limit(texture, color_special)
                                        rescue=bool(edge.size and core_level-np.median(edge)>=edge_limit
                                                    and core_level-np.percentile(edge,80)>=12.)
                                        if edge.size:
                                            check("Umgebungsstruktur (texture)",round(texture,4),"Messwert",True)
                                            check("Randfaktor",edge_factor,"Farb-Spezialpfad R37" if color_special else "Test 29",True)
                                            check("Rand-Mindestgrenze",20.0,"Konstante",True)
                                            check("Berechnete Randgrenze",round(edge_limit,4),"max(20, Faktor * texture)",True)
                                            check("Kern minus Randmedian",round(float(core_level-np.median(edge)),2),round(edge_limit,2),core_level-np.median(edge)>=edge_limit)
                                            check("Kern minus Rand P80",round(float(core_level-np.percentile(edge,80)),2),12,core_level-np.percentile(edge,80)>=12.)
                                        if rescue:
                                            # Repair only the compact core plus existing dilation.
                                            local=spot[margin:margin+h,margin:margin+w]
                                            if color_core and not normal_core: color_rescued+=1
                        if not rescue:
                            rejected+=1; reject(x,y,w,h,'Kontrast/Struktur',(i,diameter,legacy,checks)); continue
                        rescued+=1
                    score=min(contrast/required,smooth/smooth_required)*min(1.,area/(.5*w*h))
                    core=np.pad(local.astype(np.uint8)*255,r)
                    core=cv2.dilate(core,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(2*r+1,2*r+1)))
                    candidates.append((float(score),x-r,y-r,core,i,diameter,legacy))
    counts=[0,0]; scales={d:0 for d in (40,20,10,5)}; budget=int(g.size*.005); used=0; limited=0; duplicate=0
    legacy_count=0; dark_budget=int(g.size*.001); dark_used=0; dark_limited=0
    for score,x,y,core,i,d,legacy in sorted(candidates,key=lambda c:(c[4]==0,c[6],c[0]),reverse=True):
        h,w=core.shape; target=mask[y:y+h,x:x+w]; active=core>0
        if np.any(target[active]): duplicate+=1; continue
        size=int(np.count_nonzero(active))
        if i==1 and dark_used+size>dark_budget: dark_limited+=1; reject(x,y,w,h,'Budget'); continue
        if used+size>budget: limited+=1; reject(x,y,w,h,'Budget'); continue
        if i==1: dark_used+=size
        target[active]=255; used+=size; counts[i]+=1; scales[d]+=1; legacy_count+=int(legacy)
    # R65: broad, irregular bright defects on locally uniform backgrounds.
    # Use a downsampled proposal image, then recover the mask at native resolution.
    broad_count=0
    if negative:
        ratio=min(1.,2160/max(H,W))
        small=cv2.resize(g,None,fx=ratio,fy=ratio,interpolation=cv2.INTER_AREA) if ratio<1 else g
        smooth_small=cv2.GaussianBlur(small,(5,5),0)
        response=cv2.morphologyEx(smooth_small,cv2.MORPH_TOPHAT,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(81,81)))
        floor65=12+(100-sensitivity)*.12
        n65,_,stats65,_=cv2.connectedComponentsWithStats((response>=floor65).astype(np.uint8))
        broad_budget=int(g.size*.001)
        broad_used=0
        for sx,sy,sw,sh,sa in stats65[1:]:
            if not (8<=max(sw,sh)<=70 and sa>=12 and max(sw,sh)<=5*min(sw,sh) and sa>=.16*sw*sh): continue
            x,y=int(sx/ratio),int(sy/ratio)
            w,h=int(np.ceil((sx+sw)/ratio))-x,int(np.ceil((sy+sh)/ratio))-y
            pad=max(5,round(max(w,h)*.8)); r=max(1,round(2*scale))
            if x<pad or y<pad or x+w+pad>=W or y+h+pad>=H: continue
            if any(x-r<ex2 and x+w+r>ex1 and y-r<ey2 and y+h+r>ey1 for ex1,ey1,ex2,ey2 in eyes): continue
            patch=f[y-pad:y+h+pad,x-pad:x+w+pad]
            ring=np.ones(patch.shape,bool); q=max(1,pad//2); ring[q:-q,q:-q]=False
            surround=patch[ring]; med=float(np.median(surround))
            # Robust background spread tolerates grain but rejects edges and gradients.
            spread=float(np.percentile(surround,90)-np.percentile(surround,10))
            if spread>36: continue
            center=coherent[y:y+h,x:x+w]
            peak=float(np.percentile(center,95))-med
            if peak<max(24.,spread*1.35): continue
            local=(coherent[y-r:y+h+r,x-r:x+w+r]>med+max(8.,spread*.65,peak*.23)).astype(np.uint8)
            if not local.any() or local[0].any() or local[-1].any() or local[:,0].any() or local[:,-1].any():
                # Proposal can be slightly smaller than the native defect; expand once.
                r=max(r,round(5*scale))
                local=(coherent[y-r:y+h+r,x-r:x+w+r]>med+max(8.,spread*.65,peak*.23)).astype(np.uint8)
                if local[0].any() or local[-1].any() or local[:,0].any() or local[:,-1].any(): continue
            local=cv2.dilate(local,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(2*max(1,round(scale))+1,)*2))>0
            target=mask[y-r:y+h+r,x-r:x+w+r]
            added=int(np.count_nonzero(local & (target==0)))
            if not added or broad_used+added>broad_budget or used+added>budget: continue
            target[local]=255; broad_used+=added; used+=added; broad_count+=1; counts[0]+=1
    from .photo_fibers import detect_fibers
    fibers,fiber_count,fiber_rejected=detect_fibers(g,sensitivity,eyes,diagnostics,inspection)
    weak,weak_count,weak_rejected=detect_fibers(g,sensitivity,eyes,diagnostics,inspection,weak_bright=True,relaxed_bright=negative)
    fibers=cv2.bitwise_or(fibers,weak)
    fiber_rejected.extend(weak_rejected)
    # Additional neutral negative representation, same geometry and face protection.
    if fiber_rgb is not None:
        fg=cv2.cvtColor(fiber_rgb,cv2.COLOR_RGB2GRAY)
        if fg.shape != g.shape: raise ValueError("Flusen: Bildgrößen stimmen nicht überein")
        for weak_pass in (False,True):
            extra,nextra,rejected_extra=detect_fibers(fg,sensitivity,eyes,diagnostics,inspection,weak_bright=weak_pass,relaxed_bright=negative)
            fibers=cv2.bitwise_or(fibers,extra)
            if weak_pass: weak_count+=nextra
            else: fiber_count+=nextra
            fiber_rejected.extend(rejected_extra)
    dust_mask=mask.copy()
    mask=cv2.bitwise_or(mask,fibers); used=int(np.count_nonzero(mask))
    rgb=target_rgb
    repaired=cv2.inpaint(rgb,mask,max(2,round(3*scale)),cv2.INPAINT_TELEA) if used else rgb.copy()
    # Transfer real local high-frequency texture from an intact neighboring patch.
    # Choose donor by matching the intact perimeter, never copy a known defect.
    n,labels,stats,_=cv2.connectedComponentsWithStats(mask)
    residual=rgb.astype(np.float32)-cv2.GaussianBlur(rgb.astype(np.float32),(0,0),max(.8,scale)) if used else None
    for x,y,w,h,area in stats[1:]:
        pad=max(3,round(3*scale)); x0=x-pad; y0=y-pad; x1=x+w+pad; y1=y+h+pad
        if x0<0 or y0<0 or x1>W or y1>H: continue
        active=mask[y0:y1,x0:x1]>0; ring=~active; ref=rgb[y0:y1,x0:x1].astype(np.float32); best=None
        for dx,dy in ((w+2*pad,0),(-w-2*pad,0),(0,h+2*pad),(0,-h-2*pad),(w+2*pad,h+2*pad),(-w-2*pad,-h-2*pad)):
            a,b,c,e=x0+dx,y0+dy,x1+dx,y1+dy
            if a<0 or b<0 or c>W or e>H or mask[b:e,a:c].any(): continue
            donor=rgb[b:e,a:c].astype(np.float32); diff=donor[ring]-ref[ring]; error=float(np.mean(np.abs(diff)))
            if best is None or error<best[0]: best=(error,a,b,c,e)
        if best is not None and best[0]<22:
            _,a,b,c,e=best; out=repaired[y0:y1,x0:x1]; grain=residual[b:e,a:c]
            out[active]=np.clip(out[active].astype(np.float32)+.75*grain[active],0,255).astype(np.uint8)
    marked=rgb.copy(); contours,_=cv2.findContours(dust_mask,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
    if diagnostics:
        # Show rejected candidates only if they do not overlap an accepted repair.
        for x,y,w,h,reason,detail in refused:
            if max(w,h)<max(5,round(5*scale)) or mask[y:y+h,x:x+w].any(): continue
            if inspection is not None: inspection.append((x,y,w,h,reason,detail))
            cv2.circle(marked,(x+w//2,y+h//2),max(5,round(max(w,h)/2)+3),{'Rand':(255,136,0),'Gesichtsschutz':(48,160,255),'Budget':(208,80,224)}.get(reason,(255,210,0)),1,cv2.LINE_AA)
    for c in contours:
        (x,y),r=cv2.minEnclosingCircle(c); cv2.circle(marked,(round(x),round(y)),max(5,round(r)+3),(255,40,40),1,cv2.LINE_AA)
    for x,y,local in fiber_rejected:
        if compact_diagnostics and local.size > g.size*.02: continue
        region=marked[y:y+local.shape[0],x:x+local.shape[1]]
        region[(local>0)&(fibers[y:y+local.shape[0],x:x+local.shape[1]]==0)]=(255,136,0)
    fc,_=cv2.findContours(fibers,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
    cv2.drawContours(marked,fc,-1,(40,220,70),1,cv2.LINE_AA)
    reason_summary=""
    if diagnostics:
        from collections import Counter
        reason_summary=" | Verworfen (Diagnose): "+", ".join(f"{k} {v}" for k,v in Counter(r[4] for r in refused).items())
    return marked,repaired,mask,f'Ausflecken [R{RETOUCH_BUILD}, Faktor {BRIGHT_EDGE_FACTOR:.2f}]: {raw_count} Kandidaten | verworfen {rejected} | Gesichtsschutz {protected} ({len(eyes)} Gesichter'+('' if eye_ok else ', nicht verfügbar')+f') | Hell-Ausnahme {rescued} Kandidaten | Farb-Hell-Ausnahme {color_rescued} | T21-Zweig {legacy_count} | Duplikate {duplicate} | Budget {limited} | Dunkelbudget {dark_limited} | repariert {counts[0]} hell / {counts[1]} dunkel | R65 Zusatzflecken {broad_count} | Flusen {fiber_count} | Helle Linien {weak_count} | {used} Maskenpixel | Empf. {sensitivity}% | '+', '.join(f'{d}px:{v}' for d,v in scales.items())+reason_summary


def repair_mask68(rgb,mask):
    H,W=mask.shape; scale=max(H,W)/2160; used=int(np.count_nonzero(mask))
    repaired=cv2.inpaint(rgb,mask,max(2,round(3*scale)),cv2.INPAINT_TELEA) if used else rgb.copy()
    # Transfer real local high-frequency texture from an intact neighboring patch.
    # Choose donor by matching the intact perimeter, never copy a known defect.
    n,labels,stats,_=cv2.connectedComponentsWithStats(mask)
    residual=rgb.astype(np.float32)-cv2.GaussianBlur(rgb.astype(np.float32),(0,0),max(.8,scale)) if used else None
    for x,y,w,h,area in stats[1:]:
        pad=max(3,round(3*scale)); x0=x-pad; y0=y-pad; x1=x+w+pad; y1=y+h+pad
        if x0<0 or y0<0 or x1>W or y1>H: continue
        active=mask[y0:y1,x0:x1]>0; ring=~active; ref=rgb[y0:y1,x0:x1].astype(np.float32); best=None
        for dx,dy in ((w+2*pad,0),(-w-2*pad,0),(0,h+2*pad),(0,-h-2*pad),(w+2*pad,h+2*pad),(-w-2*pad,-h-2*pad)):
            a,b,c,e=x0+dx,y0+dy,x1+dx,y1+dy
            if a<0 or b<0 or c>W or e>H or mask[b:e,a:c].any(): continue
            donor=rgb[b:e,a:c].astype(np.float32); diff=donor[ring]-ref[ring]; error=float(np.mean(np.abs(diff)))
            if best is None or error<best[0]: best=(error,a,b,c,e)
        if best is not None and best[0]<22:
            _,a,b,c,e=best; out=repaired[y0:y1,x0:x1]; grain=residual[b:e,a:c]
            out[active]=np.clip(out[active].astype(np.float32)+.75*grain[active],0,255).astype(np.uint8)
    return repaired
