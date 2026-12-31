"""Local orientation inference, using OrientationLab Test 02 preprocessing."""
from pathlib import Path
import cv2
import numpy as np
from .decision import consensus
from photo_model_manager import model_path

MODEL = Path(__file__).with_name('orientation_model_v2_0.9882.onnx')
ANGLES = ('0°', '90° rechts', '180°', '90° links')

class Orientation:
    def __init__(self, path=None):
        if path is None:
            path = model_path('orientation')
        self.net = cv2.dnn.readNetFromONNX(str(path))

    def predict(self, rgb):
        a = cv2.resize(rgb, (416,416), interpolation=cv2.INTER_LINEAR)[16:400,16:400].astype(np.float32)/np.iinfo(rgb.dtype).max
        a = (a-np.array([.485,.456,.406],np.float32))/np.array([.229,.224,.225],np.float32)
        self.net.setInput(np.ascontiguousarray(a.transpose(2,0,1)[None]))
        y = np.asarray(self.net.forward(),dtype=float).reshape(-1)
        if y.size != 4 or not np.isfinite(y).all():
            raise ValueError('Unerwartete Modellausgabe')
        p = np.exp(y-y.max()); p /= p.sum()
        return int(p.argmax()),p,0

    def orient(self, rgb):
        results = [self.predict(np.ascontiguousarray(np.rot90(rgb,-r))) for r in range(4)]
        k,accepted,votes,mean = consensus(results,90)
        detail = f'KI: {ANGLES[k]} | Stimmen '+ '/'.join(str(votes.get(i,0)) for i in range(4))+f' | Score {mean:.2f}% | '+('angewendet' if accepted else 'unsicher – unverändert')
        return (np.ascontiguousarray(np.rot90(rgb,-k)) if accepted and k else rgb),detail
