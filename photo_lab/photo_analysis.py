import cv2
import numpy as np

def analyze(rgb):
    h,w=rgb.shape[:2]; scale=min(1,1024/max(h,w))
    a=cv2.resize(rgb,(max(1,round(w*scale)),max(1,round(h*scale))),interpolation=cv2.INTER_AREA) if scale<1 else rgb
    if a.dtype==np.uint16: a=((a.astype(np.uint32)+128)//257).astype(np.uint8)
    lab=cv2.cvtColor(a,cv2.COLOR_RGB2LAB); l=lab[:,:,0].astype(np.float32)/255
    p1,p10,median,p90,p99=np.percentile(l,[1,10,50,90,99]); span=p99-p1
    mean=float(l.mean()); dark=float((l<.12).mean()); bright=float((l>.88).mean())
    local=float(np.mean(np.sqrt(np.maximum(cv2.blur(l*l,(15,15))-cv2.blur(l,(15,15))**2,0))))
    residual=l-cv2.medianBlur(l,3); flat=cv2.blur(l*l,(7,7))-cv2.blur(l,(7,7))**2<.0004
    noise=float(np.median(np.abs(residual[flat]))*1.4826) if flat.any() else None
    sat=float(cv2.cvtColor(a,cv2.COLOR_RGB2HSV)[:,:,1].mean()/255)
    balance=lab[:,:,1:].astype(float).mean(axis=(0,1))-128
    # Regional statistics: avoid treating a wide global range as proof of good exposure.
    tiles=[t for row in np.array_split(l,min(6,l.shape[0]),axis=0) for t in np.array_split(row,min(8,l.shape[1]),axis=1)]
    stats=[(float(t.mean()),float(np.percentile(t,90)-np.percentile(t,10))) for t in tiles]
    bright_flat=float(np.mean([m>.78 and r<.32 for m,r in stats]))
    dark_flat=float(np.mean([m<.22 and r<.32 for m,r in stats]))
    flat_share=float(np.mean([r<.15 for m,r in stats]))
    exposure=max(0,(median-.68)/.22)*min(1,bright/.35) + max(0,(.32-median)/.22)*min(1,dark/.35)
    base=max(.15, float(np.clip((.78-span)/.55,0,1)), float(np.clip((.065-local)/.065,0,1))*.65)
    need=max(base, min(.95, .15+ .75*exposure + .35*max(bright_flat,dark_flat)))
    # Protect smooth surfaces and grain; do not infer a scene category.
    need*=1-min(.55,(noise or 0)*35+flat_share*.25)
    strength=int(round(np.clip(need*100,0,100)))
    gamma=float(np.clip(1+1.1*max(0,median-.68)*min(1,bright/.35)-1.1*max(0,.32-median)*min(1,dark/.35),.72,1.28))
    return dict(mean=mean,median=float(median),p1=float(p1),p99=float(p99),span=float(span),dark=dark,bright=bright,black=float((a.max(axis=2)<=2).mean()),white=float((a.min(axis=2)>=253).mean()),local=local,saturation=sat,balance=balance.tolist(),noise=noise,strength=strength,bright_flat=bright_flat,dark_flat=dark_flat,flat_share=flat_share,gamma=gamma)

def describe(d):
    pct=lambda x:f'{100*x:.1f} %'
    return (f"Helligkeit: Ø {pct(d['mean'])} | Median {pct(d['median'])}\n"
            f"Tonwerte P1–P99: {pct(d['p1'])} – {pct(d['p99'])} | Umfang {pct(d['span'])}\n"
            f"Dunkel / hell: {pct(d['dark'])} / {pct(d['bright'])} | Schwarz / Weiß nahe Limit: {pct(d['black'])} / {pct(d['white'])}\n"
            f"Lokaler Kontrast: {pct(d['local'])} | Sättigung: {pct(d['saturation'])} | Lab a*/b*: {d['balance'][0]:+.1f}/{d['balance'][1]:+.1f}\n"
            f"Regional: hell/kontrastarm {pct(d['bright_flat'])} | dunkel/kontrastarm {pct(d['dark_flat'])} | gleichmäßig {pct(d['flat_share'])} | Gamma {d['gamma']:.2f}\n"
            f"Rauschindikator: {pct(d['noise']) if d['noise'] is not None else 'n. a.'} | Adaptive CLAHE: {d['strength']} % (experimentell)")
