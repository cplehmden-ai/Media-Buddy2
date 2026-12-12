"""T43: multiscale diffuse sensor shadows, positive RGB only."""
import cv2
import numpy as np

SENSOR_BUILD = '43'

def correct_sensor_dust(rgb, marked, repaired, mask, sensitivity=50, inspection=None):
    if not sensitivity:
        return marked,repaired,mask,'Sensorstaub: aus'
    H,W=rgb.shape[:2]; scale=min(1.,2160/max(H,W)); w,h=round(W*scale),round(H*scale)
    small=cv2.resize(rgb,(w,h),interpolation=cv2.INTER_AREA).astype(np.float32)
    gray=cv2.cvtColor(small,cv2.COLOR_RGB2GRAY)
    smooth=cv2.GaussianBlur(gray,(0,0),1.2)
    texture=cv2.GaussianBlur((gray-smooth)**2,(0,0),3)**.5
    gx=cv2.Sobel(smooth,cv2.CV_32F,1,0,ksize=3)/8
    gy=cv2.Sobel(smooth,cv2.CV_32F,0,1,ksize=3)/8
    grad=np.hypot(gx,gy)
    threshold=max(.65,2.1-.024*sensitivity)
    candidates=[]
    for s in (1.8,2.7,4.,6.,9.,13.,18.):
        inner=cv2.GaussianBlur(smooth,(0,0),s*.55)
        outer=cv2.GaussianBlur(smooth,(0,0),s*2.5)
        response=outer-inner
        tex=cv2.GaussianBlur(texture,(0,0),max(2.,s))
        edge=cv2.GaussianBlur(grad,(0,0),max(2.,s))
        peaks=(response>=cv2.dilate(response,np.ones((5,5),np.uint8))) & (response>=threshold) & (tex<=3.5) & (edge<=1.8)
        ys,xs=np.where(peaks)
        for j in np.argsort(response[ys,xs])[-180:]:
            x,y=int(xs[j]),int(ys[j]); candidates.append((float(response[y,x]),x,y,s))
    accepted=[]; rejected=0; duplicate=0; budget_rejected=0; used=0; budget=int(H*W*.012)
    def record(x,y,s,reason,checks):
        if inspection is None:return
        r=round(2.5*s/scale); X=round(x/scale); Y=round(y/scale)
        inspection.append((X-r,Y-r,2*r+1,2*r+1,'Sensorstaub T43: '+reason,(1,2*r,False,checks)))
        if reason!='Repariert':cv2.circle(marked,(X,Y),r,(255,210,0) if reason!='Budget' else (208,80,224),1,cv2.LINE_AA)
    for score,x,y,s in sorted(candidates,reverse=True):
        if any((x-a)**2+(y-b)**2 < (2.5*max(s,c))**2 for a,b,c,_ in accepted):continue
        r=int(np.ceil(3.5*s))
        if x-r<0 or y-r<0 or x+r>=w or y+r>=h:continue
        yy,xx=np.mgrid[-r:r+1,-r:r+1]; dist=np.hypot(xx,yy); ring=(dist>=2.6*s)&(dist<=3.5*s); core=dist<=.65*s
        patch=small[y-r:y+r+1,x-r:x+r+1]; g=smooth[y-r:y+r+1,x-r:x+r+1]
        A=np.stack((np.ones_like(xx),xx,yy),axis=-1).astype(np.float32)
        coef=np.linalg.lstsq(A[ring],g[ring],rcond=None)[0]; delta=A@coef-g
        profile=np.exp(-dist**2/(2*s*s)); valid=dist<=2.6*s
        amp=float(np.sum(delta[valid]*profile[valid])/np.sum(profile[valid]**2))
        checks=[]
        def ck(name,v,lim,ok):
            checks.append((name,round(float(v),3),round(float(lim),3),bool(ok)));return ok
        noise=float(np.std(delta[ring])); err=float(np.sqrt(np.mean((delta[valid]-amp*profile[valid])**2)))
        edge=float(np.percentile(grad[y-r:y+r+1,x-r:x+r+1],95)); base=np.median(patch[ring],axis=0); center=np.median(patch[core],axis=0); usable=base>35
        # All checks are local, independent of global contrast or legacy budgets.
        ok=all([ck('Umgebung',noise,max(1.25,amp*.24),noise<=max(1.25,amp*.24)),ck('Helligkeit',coef[0],35,coef[0]>=35),ck('Profilamplitude',amp,max(1.6,threshold*1.7),amp>=max(1.6,threshold*1.7)),ck('Amplitude max',amp,min(35.,coef[0]*.23),amp<=min(35.,coef[0]*.23)),ck('Profilfehler',err,max(1.15,amp*.30),err<=max(1.15,amp*.30)),ck('Kanten P95',edge,2.8,edge<=2.8),ck('Farbkanäle',np.count_nonzero((base-center)[usable]>=.45),2,usable.sum()>=2 and np.all((base-center)[usable]>=.45))])
        if not ok:
            rejected+=1; record(x,y,s,'Profil/Struktur',checks);continue
        X,Y=x/scale,y/scale; S=s/scale; R=int(np.ceil(3.5*S)); x0=max(0,int(X)-R); x1=min(W,int(X)+R+1); y0=max(0,int(Y)-R); y1=min(H,int(Y)+R+1)
        yy,xx=np.ogrid[y0:y1,x0:x1]; d=np.hypot(xx-X,yy-Y)/S
        shadow=amp/float(coef[0])*np.exp(-d*d/2)*np.clip((3.5-d)/.8,0,1)
        existing=mask[y0:y1,x0:x1]>0
        if np.mean(existing[d<=1.5])>.35:
            duplicate+=1; accepted.append((x,y,s,0));continue
        active=(shadow>.001)&~existing; size=int(active.sum())
        if used+size>budget:
            budget_rejected+=1;record(x,y,s,'Budget',checks);continue
        out=repaired[y0:y1,x0:x1]; corrected=np.clip(np.rint(out.astype(np.float32)/(1-shadow[...,None])),0,255).astype(np.uint8)
        out[active]=corrected[active]; mask[y0:y1,x0:x1][active]=255
        used+=size; accepted.append((x,y,s,amp));record(x,y,s,'Repariert',checks)
        cv2.circle(marked,(round(X),round(Y)),round(2.5*S),(0,230,255),max(1,round(1/scale)),cv2.LINE_AA)
        if len(accepted)>=40:break
    return marked,repaired,mask,f'Sensorstaub T43: {sum(a[3]>0 for a in accepted)} korrigiert | {len(candidates)} Kandidaten | {rejected} Profilprüfungen verworfen | {duplicate} bereits repariert | Budget {budget_rejected} | {used} Maskenpixel'
