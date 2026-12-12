"""Experimental native-resolution noise estimate and conservative denoising."""
import cv2
import numpy as np
METHOD='CV: Adaptive Rauschunterdrückung'

def estimate(rgb):
    if rgb.dtype==np.uint16: rgb=((rgb.astype(np.uint32)+128)//257).astype(np.uint8)
    h,w=rgb.shape[:2]; samples=[]
    for y in np.linspace(0,max(0,h-96),min(12,max(1,h//96))).astype(int):
        for x in np.linspace(0,max(0,w-96),min(12,max(1,w//96))).astype(int):
            a=cv2.cvtColor(rgb[y:y+96,x:x+96],cv2.COLOR_RGB2YCrCb).astype(np.float32)
            if min(a.shape[:2])<5: continue
            smooth=cv2.GaussianBlur(a,(0,0),2)
            if np.percentile(smooth[:,:,0],90)-np.percentile(smooth[:,:,0],10)>18: continue
            r=a-cv2.medianBlur(a,3)
            samples.append(1.4826*np.median(np.abs(r),axis=(0,1)))
    if not samples: return 0.,0.,0
    v=np.percentile(samples,40,axis=0)
    return float(v[0]),float(max(v[1:])),len(samples)

def denoise(rgb,strength=100,iso=0):
    l,c,n=estimate(rgb); k=float(np.clip(strength/100,0,1))
    # ISO supports the estimate but cannot trigger smoothing on its own.
    boost=1.2 if iso>=1600 else 1.
    yl=k*np.clip((l-.7)*boost/5,0,.8); cl=k*np.clip((c-.5)*boost/3,0,.95)
    if yl or cl:
        high=rgb.dtype==np.uint16
        y,cr,cb=cv2.split(cv2.cvtColor(rgb.astype(np.float32)/257 if high else rgb,cv2.COLOR_RGB2YCrCb))
        if high: cr+=127.5; cb+=127.5
        def filt(a,s,k):
            if not k:return a
            b=cv2.bilateralFilter(a,5,max(2.,2.8*s),2)
            return cv2.addWeighted(a,1-k,b,k,0)
        y,cr,cb=filt(y,l,yl),filt(cr,c,cl),filt(cb,c,cl)
        if high: cr-=127.5; cb-=127.5
        rgb=cv2.cvtColor(cv2.merge((y,cr,cb)),cv2.COLOR_YCrCb2RGB)
        if high: rgb=np.rint(np.clip(rgb,0,255)*257).astype(np.uint16)
    detail=f'Rauschen Y/C {l:.2f}/{c:.2f} (8-Bit-Stufen) | ISO {iso or "?"} | Felder {n} | Filter Y/C {yl*100:.0f}/{cl*100:.0f}%'
    return rgb,detail,max(l,c)
