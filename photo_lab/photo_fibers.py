"""Experimental conservative thin defect detector, native resolution."""
import cv2
import numpy as np


def detect_fibers(g, sensitivity, eyes=(), diagnostics=False, inspection=None, weak_bright=False, relaxed_bright=False):
    H,W=g.shape; s=max(H,W)/2160; s=max(.5,s)
    mask=np.zeros_like(g); rejected=[]; accepted=0
    if not sensitivity: return mask,accepted,rejected
    relaxed=weak_bright and relaxed_bright
    smooth=cv2.GaussianBlur(g,(0,0),max(.45,.30*s) if relaxed else max(.65,.65*s))
    ratio_min=.70 if relaxed else .90
    texture_max=6.0 if relaxed else (2.5 if weak_bright else 4)
    aspect_min=8 if relaxed else (12 if weak_bright else 8)
    k=max(7,round(13*s))|1
    kernel=cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(k,k))
    floor=(3+(100-sensitivity)*.04) if weak_bright else 7+(100-sensitivity)*.10
    texture_map=cv2.absdiff(smooth,cv2.GaussianBlur(smooth,(0,0),2))
    for polarity,op in enumerate((cv2.MORPH_TOPHAT,) if weak_bright else (cv2.MORPH_TOPHAT,cv2.MORPH_BLACKHAT)):
        response=cv2.morphologyEx(smooth,op,kernel)
        binary=(response>=floor).astype(np.uint8)
        binary=cv2.morphologyEx(binary,cv2.MORPH_CLOSE,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(max(3,round(2*s)|1),)*2) if relaxed else np.ones((3,3),np.uint8))
        n,labels,stats,_=cv2.connectedComponentsWithStats(binary,8)
        for j,(x,y,w,h,area) in enumerate(stats[1:],1):
            geometry=[('Ausdehnung min',str(max(w,h)),str(round(25*s,2)),max(w,h)>=25*s),('Fläche min',str(area),str(round(25*s*s,2)),area>=25*s*s),('Ausdehnung max',str(max(w,h)),str(round(400*s,2)),max(w,h)<=400*s),('Fläche max',str(area),str(round(3500*s*s,2)),area<=3500*s*s)]
            def early(checks):
                if diagnostics and max(w,h)>=max(5,round(8*s)):
                    if inspection is not None: inspection.append((int(x),int(y),int(w),int(h),'Helle Linie Vorprüfung' if weak_bright else 'Fluse Vorprüfung',(polarity,k,False,checks)))
                    rejected.append((int(x),int(y),(labels[y:y+h,x:x+w]==j).astype(np.uint8)))
            if not all(c[3] for c in geometry):
                early(geometry); continue
            pad=max(5,round(8*s)); x0=max(0,x-pad); y0=max(0,y-pad); x1=min(W,x+w+pad); y1=min(H,y+h+pad)
            local=(labels[y0:y1,x0:x1]==j).astype(np.uint8)
            
            dist=cv2.distanceTransform(local,cv2.DIST_L2,5)
            # Skeleton via contrib thinning, with a portable morphological fallback.
            if hasattr(cv2,'ximgproc') and hasattr(cv2.ximgproc,'thinning'):
                sk=cv2.ximgproc.thinning(local*255)>0
            else:
                a=local.copy(); sk=np.zeros_like(a); cross=cv2.getStructuringElement(cv2.MORPH_CROSS,(3,3))
                while a.any():
                    e=cv2.erode(a,cross); sk|=a-cv2.dilate(e,cross); a=e
                sk=sk>0
            length=int(sk.sum()); width=area/max(1,length)
            shape_checks=[('Skelettlänge',str(length),str(round(25*s,2)),length>=25*s),('Mittlere Breite',str(round(width,2)),str(round((4 if weak_bright else 7)*s,2)),width<=(4 if weak_bright else 7)*s),('Länge/Breite',str(round(length/max(width,1),2)),str(aspect_min),length/max(width,1)>=aspect_min)]
            if not all(c[3] for c in shape_checks):
                early(geometry+shape_checks); continue
            # Compare both sides along the local tangent estimated from nearby skeleton points.
            yy,xx=np.nonzero(sk); pts=np.column_stack((xx,yy)).astype(float); patch=smooth[y0:y1,x0:x1].astype(float)
            good=0; samples=0; sign=1 if polarity==0 else -1
            for p in pts[::max(1,round(2*s))]:
                delta=pts-p; near=delta[(delta**2).sum(1)<(6*s)**2]
                if len(near)<4: continue
                _,v=np.linalg.eigh(near.T@near); normal=v[:,0]; px,py=np.rint(p).astype(int)
                offset=max(3*s,float(dist[py,px])+2*s)
                sides=np.rint(np.array([p+normal*offset,p-normal*offset])).astype(int)
                if np.any(sides<0) or np.any(sides[:,0]>=patch.shape[1]) or np.any(sides[:,1]>=patch.shape[0]): continue
                values=patch[sides[:,1],sides[:,0]]; contrast=sign*(patch[py,px]-values)
                samples+=1; good+=int(min(contrast)>=floor*.65 and abs(values[0]-values[1])<=max(12,1.2*min(contrast)))
            ratio=good/max(1,samples)
            protected=any(x<ex2 and x+w>ex1 and y<ey2 and y+h>ey1 for ex1,ey1,ex2,ey2 in eyes)
            core=cv2.dilate(local,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(2*max(1,round(s))+1,)*2))>0
            # Reject textured surroundings, not the line itself. Use a ring outside the core.
            outer=cv2.dilate(local,np.ones((9,9),np.uint8))>0
            inner=cv2.dilate(local,np.ones((5,5),np.uint8))>0
            ring=outer & ~inner
            residual=texture_map[y0:y1,x0:x1]
            texture=float(np.percentile(residual[ring],90)) if ring.any() else 255.
            ok=samples>=8 and ratio>=ratio_min and texture<=texture_max and not protected and np.count_nonzero(mask)+core.sum()<=g.size*(.0005 if weak_bright else .002)
            if diagnostics:
                checks=geometry+shape_checks+[('Beidseitiger Kontrast',str(round(ratio,3)), str(ratio_min),ratio>=ratio_min),('Umgebungstextur',str(texture),str(texture_max),texture<=texture_max),('Augenschutz',str(not protected),'True',not protected)]
                if inspection is not None: inspection.append((int(x),int(y),int(w),int(h),('Helle Linie' if weak_bright else 'Fluse')+(' akzeptiert' if ok else ' verworfen'),(polarity,k,False,checks)))
                if not ok: rejected.append((x0,y0,local))
            if ok:
                mask[y0:y1,x0:x1][core]=255; accepted+=1
    return mask,accepted,rejected
