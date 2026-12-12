"""Conservative experimental positive RAW white balance, Test 55."""
import numpy as np
import cv2

def sample_lab(a):
    h,w=a.shape[:2]; s=min(1,384/max(h,w))
    a=cv2.resize(a,(max(1,round(w*s)),max(1,round(h*s))),interpolation=cv2.INTER_AREA)
    a=a.astype(np.float32)/(65535 if a.dtype==np.uint16 else 255)
    return cv2.cvtColor(a,cv2.COLOR_RGB2LAB)

def stats(a):
    l=sample_lab(a); valid=(l[:,:,0]>20)&(l[:,:,0]<92)
    chroma=np.linalg.norm(l[:,:,1:],axis=2); neutral=valid&(chroma<12)
    tiles=[t for row in np.array_split(neutral,4,axis=0) for t in np.array_split(row,4,axis=1)]
    coverage=np.mean([t.mean()>.08 for t in tiles if t.size])
    c=l[:,:,1:][valid]; center=np.median(c,axis=0) if len(c) else np.zeros(2)
    return center,float(neutral.mean()),float(coverage),float(np.mean(chroma>35))

def choose(camera,auto,preview=None):
    c,n,t,s=stats(camera); b,_,_,_=stats(auto)
    delta=float(np.linalg.norm(b-c)); mix=0.; ref='nicht verfügbar'
    # Global distributions are only a weak reference, not a calibrated target.
    if preview is not None:
        p,_,_,_=stats(preview)
        dc=float(np.linalg.norm(c-p)); db=float(np.linalg.norm(b-p))
        ref=f'Kamera {dc:.1f}, Auto {db:.1f} Lab'
        gain=dc-db
        if gain>2 and delta<12 and n>.12 and t>.5 and s<.35:
            mix=float(min(.5, gain/max(delta,1)*.5)*np.clip((12-delta)/6,0,1))
    return mix,f'Neutralanteil {n:.0%} | Neutralregionen {t:.0%} | kräftige Farben {s:.0%} | WB-Abweichung {delta:.1f} Lab | Vorschau: {ref}'

def choose56(camera,auto,preview=None):
    """Keep T55 protection, with a bounded exception for dark warm captures."""
    mix,detail=choose(camera,auto,preview)
    if preview is None: return mix,detail+' | T56: keine Vorschau',0.
    p=sample_lab(preview); c=sample_lab(camera); b=sample_lab(auto)
    mean=float(p[:,:,0].mean()/100); high=float(np.percentile(p[:,:,0],99)/100)
    pc,n,t,s=stats(preview); cc,_,_,_=stats(camera); bc,_,_,_=stats(auto)
    ramp=lambda x,lo,hi: float(np.clip((x-lo)/(hi-lo),0,1))
    dark=(1-ramp(mean,.29,.38))*(1-ramp(high,.65,.88))
    warm=ramp(pc[1],8,22)*ramp(cc[1]-bc[1],5,22)
    # Do not let a dark scene alone authorize a color change.
    exception=.70*dark*warm
    mix=max(mix,exception)
    # Independent, bounded midtone lift when RAW is darker than camera preview.
    gap=float(np.median(p[:,:,0])-np.median(c[:,:,0]))
    lift=.35*ramp(gap,3,14)*(1-ramp(float(np.percentile(c[:,:,0],99)),90,99))
    return mix,detail+f' | T56 Dunkel {dark:.0%} / Warm {warm:.0%} | Vorschau-Mittel {mean:.0%} / P99 {high:.0%} | Tonwertabstand {gap:+.1f} Lab | Lift {lift:.2f}',lift

def lift_midtones(a,amount):
    if amount<=0: return a
    # Same monotonic curve for all channels, fixed black/white endpoints.
    x=np.arange(65536,dtype=np.float64)/65535
    lut=np.rint((x+amount*x*(1-x))*65535).astype(np.uint16)
    return lut[a]

def choose_lift57(a,preview):
    """Exposure only: compare the actual WB-mixed render with the preview."""
    if preview is None: return 0.,' | T57: keine Vorschau'
    p=sample_lab(preview)[:,:,0]; c=sample_lab(a)[:,:,0]
    ramp=lambda x,lo,hi: float(np.clip((x-lo)/(hi-lo),0,1))
    gap=float(np.median(p)-np.median(c))
    # Suppress low-key scenes and overexposed previews, not isolated highlights.
    low=ramp(float(np.mean(p)),20,38)*ramp(float(np.median(p)),12,35)
    high=1-ramp(float(np.mean(p)),65,80)
    lift=.55*ramp(gap,2,20)*low*high
    return lift,f' | T57 Tonwertabstand {gap:+.1f} Lab | Freigabe {low*high:.0%} | Mittenton-Lift {lift:.2f}'

def lift_midtones57(a,amount):
    """Monotonic RGB curve with stronger protection at both endpoints."""
    if amount<=0: return a
    x=np.arange(65536,dtype=np.float64)/65535
    lut=np.rint((x+amount*4*x*x*(1-x)**2)*65535).astype(np.uint16)
    return lut[a]
