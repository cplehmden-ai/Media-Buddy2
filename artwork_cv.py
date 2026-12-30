"""Artwork primitives: OpenCV geometry, Pillow Unicode image I/O and text."""
from pathlib import Path
import os, math
import cv2
import numpy as np
from PIL import Image, ImageOps, ImageDraw, ImageFont

def load(path):
    with Image.open(path) as im:
        return np.array(ImageOps.exif_transpose(im).convert('RGBA'))

def save(a,path):
    im=Image.fromarray(a)
    if Path(path).suffix.lower() in ('.jpg','.jpeg'):
        im.convert('RGB').save(path,quality=91)
    else: im.save(path)

def resize(a,w,h):
    return cv2.resize(a,(max(1,w),max(1,h)),interpolation=cv2.INTER_AREA if w<a.shape[1] and h<a.shape[0] else cv2.INTER_CUBIC)

def scaled(a,w,h,cover=False,down_only=False):
    H,W=a.shape[:2]; s=(max if cover else min)(w/W,h/H)
    if down_only:s=min(1,s)
    return resize(a,round(W*s),round(H*s))

def over(base,overlay,x,y):
    b=Image.fromarray(base); b.alpha_composite(Image.fromarray(overlay),(int(x),int(y))); return np.array(b)

def fit(a,w,h,cover=False,bg=(23,38,54,255)):
    a=scaled(a,w,h,cover); H,W=a.shape[:2]
    if cover:
        x=(W-w)//2;y=(H-h)//2;return a[y:y+h,x:x+w].copy()
    b=np.full((h,w,4),bg,dtype=np.uint8);return over(b,a,(w-W)//2,(h-H)//2)

def rotate(a,angle):
    h,w=a.shape[:2]; m=cv2.getRotationMatrix2D((w/2,h/2),-angle,1)
    nw=math.ceil(w*abs(m[0,0])+h*abs(m[0,1]));nh=math.ceil(w*abs(m[0,1])+h*abs(m[0,0]));m[:,2]+=[(nw-w)/2,(nh-h)/2]
    # Premultiply alpha before interpolation to avoid dark transparent edges.
    f=a.astype(np.float32)/255; f[:,:,:3]*=f[:,:,3:4]
    f=cv2.warpAffine(f,m,(nw,nh),flags=cv2.INTER_LINEAR,borderMode=cv2.BORDER_CONSTANT)
    f[:,:,:3]=np.divide(f[:,:,:3],f[:,:,3:4],out=np.zeros_like(f[:,:,:3]),where=f[:,:,3:4]>0)
    return np.clip(np.rint(f*255),0,255).astype(np.uint8)

def font_for(name,size):
    bold='bold' in str(name).lower(); win=Path(os.environ.get('WINDIR','C:/Windows'))/'Fonts'
    candidates=[name, str(name).replace('-Sans','Sans')+'.ttf' if name else None,
                'DejaVuSans-Bold.ttf' if bold else 'DejaVuSans.ttf',
                str(win/('arialbd.ttf' if bold else 'arial.ttf')),
                '/usr/share/fonts/truetype/dejavu/'+('DejaVuSans-Bold.ttf' if bold else 'DejaVuSans.ttf')]
    for c in candidates:
        if c:
            try:return ImageFont.truetype(str(c),size)
            except OSError:pass
    return ImageFont.load_default(size=size)

def text(a,label,x,y,size,font,gravity='northwest',stroke=2,stroke_color='#13202c'):
    im=Image.fromarray(a); d=ImageDraw.Draw(im); label=str(label)
    while True:
        f=font_for(font,size); box=d.multiline_textbbox((0,0),label,font=f,stroke_width=stroke,align='center',spacing=4)
        if box[2]-box[0]<=im.width-2*abs(x)-12 or size<=10:break
        size-=1
    w,h=box[2]-box[0],box[3]-box[1]
    xx=(im.width-w)//2+x if gravity in ('north','center') else x
    yy=(im.height-h)//2+y if gravity=='center' else y
    d.multiline_text((xx-box[0],yy-box[1]),label,font=f,fill='white',stroke_width=stroke,stroke_fill=stroke_color,align='center',spacing=4)
    return np.array(im)

def single_still(src,dst):save(scaled(load(src),1920,1080,down_only=True),dst)
