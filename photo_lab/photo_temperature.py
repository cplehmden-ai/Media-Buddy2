import cv2
import numpy as np

def temperature(rgb, value):
    if not value: return rgb
    lab=cv2.cvtColor(rgb.astype(np.float32)/np.iinfo(rgb.dtype).max,cv2.COLOR_RGB2LAB)
    chroma=np.hypot(lab[:,:,1],lab[:,:,2])
    if np.percentile(chroma,95)<3: return rgb
    # Small warm/cool shift in Lab, preserving L* before gamut mapping.
    weight=np.clip(chroma/5,0,1)
    lab[:,:,1]+=value*.12*weight
    lab[:,:,2]+=value*.45*weight
    return np.rint(np.clip(cv2.cvtColor(lab,cv2.COLOR_LAB2RGB),0,1)*np.iinfo(rgb.dtype).max).astype(rgb.dtype)


def tint_color(rgb, value):
    if not value: return rgb
    lab=cv2.cvtColor(rgb.astype(np.float32)/np.iinfo(rgb.dtype).max,cv2.COLOR_RGB2LAB)
    lab[:,:,1]+=value*.4
    return np.rint(np.clip(cv2.cvtColor(lab,cv2.COLOR_LAB2RGB),0,1)*np.iinfo(rgb.dtype).max).astype(rgb.dtype)
