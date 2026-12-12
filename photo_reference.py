"""Read-only reference preview using the batch development pipeline."""
from photo_formats import is_raw, open_image
from pathlib import Path
from PySide6.QtCore import Qt, QThread, Signal, QTimer, QSize
from PySide6.QtGui import QImage, QPixmap, QIcon
from PySide6.QtWidgets import (QDialog,QLabel,QPushButton,QComboBox,QSlider,QVBoxLayout,QHBoxLayout,QGridLayout,QSizePolicy,QCheckBox)
from gui_i18n import _
from photo_adjustments import CONTROLS, enabled, values, apply
from photo_scan import scan, RAW_EXT

class ThumbnailWorker(QThread):
    thumbnail=Signal(int,object)
    def __init__(self, paths, mode, parent):
        super().__init__(parent); self.paths=paths; self.mode=mode
    def run(self):
        from PIL import Image, ImageOps
        from io import BytesIO
        for i,path in enumerate(self.paths):
            if self.isInterruptionRequested(): break
            try:
                if is_raw(path):
                    import rawpy
                    with rawpy.imread(str(path)) as raw:
                        thumb=raw.extract_thumb()
                    im=Image.open(BytesIO(thumb.data)) if thumb.format==rawpy.ThumbFormat.JPEG else Image.fromarray(thumb.data)
                else: im=open_image(path)
                with im:
                    a=ImageOps.exif_transpose(im).convert('RGB'); a.thumbnail((48,48))
                    if self.mode in ('bw','color'): a=ImageOps.autocontrast(ImageOps.invert(a.convert('L') if self.mode=='bw' else a)).convert('RGB')
                    w,h=a.size; q=QImage(a.tobytes(),w,h,w*3,QImage.Format.Format_RGB888).copy()
                self.thumbnail.emit(i,q)
            except Exception: continue

class ReferenceWorker(QThread):
    result=Signal(object)
    def __init__(self, cfg, path, parent):
        super().__init__(parent); self.cfg=cfg.copy(); self.path=path
    def run(self):
        try:
            if self.path is None:
                photos,_,errors=scan(self.cfg['Folder'])
                self.result.emit(('scan', sorted((p.source for p in photos),key=lambda p:str(p).casefold()),errors)); return
            from photo_batch import develop, Orientation
            cfg=self.cfg.copy()
            for k,_,_,_ in CONTROLS:
                if k!='Strength': cfg[k]=0
            engine=Orientation() if cfg['Orientation'] else None
            a=develop(self.path,cfg,engine,lambda s:None)
            baseline=a
            if cfg['Strength']!=100 and enabled('Strength',cfg):
                cfg['Strength']=100; baseline=develop(self.path,cfg,engine,lambda s:None)
            self.result.emit(('image',a,baseline))
        except Exception as e: self.result.emit(('error',str(e)))

class ReferenceDialog(QDialog):
    def __init__(self,cfg,parent):
        super().__init__(parent); self.cfg=cfg.copy(); self.worker=None; self.base=None; self.image=None; self.pending=False; self.closing=False; self.thumbs=None; self.baseline=None; self.before_image=None
        self.setWindowTitle(_('Adjust reference photo')); self.resize(1100,720)
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowMaximizeButtonHint)
        layout=QHBoxLayout(self); left=QVBoxLayout(); right=QVBoxLayout(); layout.addLayout(left,3); layout.addLayout(right,2)
        self.picture=QLabel(); self.picture.setAlignment(Qt.AlignmentFlag.AlignCenter); self.picture.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Ignored); left.addWidget(QLabel(_('With manual adjustments'))); left.addWidget(self.picture,1)
        self.status=QLabel(); self.status.setWordWrap(True); left.addWidget(self.status)
        nav=QHBoxLayout(); left.addLayout(nav); self.prev=QPushButton('‹'); self.next=QPushButton('›'); self.files=QComboBox(); self.files.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon); self.files.setMinimumContentsLength(12); self.files.setIconSize(QSize(48,48))
        nav.addWidget(self.prev,0,Qt.AlignmentFlag.AlignBottom); nav.addWidget(self.files,1); nav.addWidget(self.next,0,Qt.AlignmentFlag.AlignBottom)
        self.prev.clicked.connect(lambda:self.files.setCurrentIndex(self.files.currentIndex()-1)); self.next.clicked.connect(lambda:self.files.setCurrentIndex(self.files.currentIndex()+1)); self.files.currentIndexChanged.connect(self.request)
        self.sliders={}; grid=QGridLayout(); right.addLayout(grid)
        labels=[_('Exposure'),_('Saturation'),_('Gradation'),_('Color temperature'),_('Optimization strength'),_('Tint')]
        for i,(k,lo,hi,default) in enumerate(CONTROLS):
            label=QLabel(labels[i]); number=QLabel(); slider=QSlider(Qt.Orientation.Horizontal); slider.setRange(lo,hi); slider.setValue(values(cfg)[k]); slider.setEnabled(enabled(k,cfg)); label.setEnabled(enabled(k,cfg)); number.setEnabled(enabled(k,cfg)); self.sliders[k]=slider
            def display(v,n=number,key=k): n.setText(f'{v} %' if key=='Strength' else (f'{v/100:+.2f} EV' if key=='Exposure' else f'{v:+d}'))
            display(slider.value()); slider.valueChanged.connect(display); slider.valueChanged.connect(self.request if k=='Strength' else self.render_later)
            r=(i//2)*2; c=(i%2)*2; grid.addWidget(label,r,c); grid.addWidget(number,r,c+1); grid.addWidget(slider,r+1,c,1,2)
        reset=QPushButton(_('Reset image adjustments')); reset.clicked.connect(self.reset); right.addWidget(reset); right.addWidget(QLabel(_('Without manual adjustments'))); self.compare=QLabel(); self.compare.setAlignment(Qt.AlignmentFlag.AlignCenter); self.compare.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Ignored); right.addWidget(self.compare,1)
        buttons=QHBoxLayout(); right.addLayout(buttons); cancel=QPushButton(_('Cancel')); self.take=QPushButton(_('Apply')); buttons.addWidget(cancel); buttons.addWidget(self.take); cancel.clicked.connect(self.reject); self.take.clicked.connect(self.accept); self.take.setEnabled(False)
        self.timer=QTimer(self); self.timer.setSingleShot(True); self.timer.timeout.connect(self.render)
        self.reload=QTimer(self); self.reload.setSingleShot(True); self.reload.timeout.connect(self.start_image)
        QTimer.singleShot(0, self.start_scan)
    def start_scan(self):
        if not self.closing and self.isVisible(): self.launch(None)
    def settings(self): return {k:s.value() for k,s in self.sliders.items()}
    def reset(self):
        for k,_,_,default in CONTROLS: self.sliders[k].setValue(default)
    def launch(self,path):
        cfg=dict(self.cfg,**self.settings()); self.worker=ReferenceWorker(cfg,path,self); self.worker.result.connect(self.receive); self.worker.finished.connect(self.worker_finished); self.status.setText(_('Analyzing photos …') if path is None else _('Developing reference photo …')); self.take.setEnabled(False); self.worker.start(); self.navigation()
    def navigation(self):
        busy=self.worker is not None; i=self.files.currentIndex(); self.prev.setEnabled(not busy and i>0); self.next.setEnabled(not busy and i+1<self.files.count()); self.files.setEnabled(not busy)
    def request(self,*args):
        self.base=None; self.image=None; self.picture.clear(); self.compare.clear(); self.before_image=None; self.take.setEnabled(False); self.pending=True; self.reload.start(250)
    def start_image(self):
        if self.worker is not None or self.closing: return
        path=self.files.currentData()
        if path is not None: self.pending=False; self.launch(path)
    def receive(self,result):
        if self.closing: return
        if result[0]=='scan':
            self.files.blockSignals(True)
            for p in result[1]: self.files.addItem(str(p.relative_to(Path(self.cfg['Folder']))),p)
            self.files.blockSignals(False)
            if self.files.count():
                self.pending=True
                self.thumbs=ThumbnailWorker(result[1],self.cfg['Mode'],self); self.thumbs.thumbnail.connect(self.set_thumbnail); self.thumbs.start()
            else: self.status.setText(_('No reference photos found.'))
        elif result[0]=='image' and not self.pending:
            self.base=result[1]; self.baseline=result[2]; self.before_image=self.to_image(self.baseline); self.render(); self.status.setText(str(self.files.currentData())); self.take.setEnabled(True)
        elif result[0]=='error': self.status.setText(result[1])
    def worker_finished(self):
        self.worker.deleteLater(); self.worker=None; self.navigation()
        if self.closing: self.reject()
        elif self.pending: self.reload.start(0)
    def render_later(self,*args): self.timer.start(80)
    def render(self):
        if self.base is None: return
        from photo_batch import fit,proxy8
        # Apply the same full-resolution correction before reducing for display.
        cfg=dict(self.cfg,**self.settings()); a=apply(self.base,cfg)
        self.image=self.to_image(a); self.resize_preview()
    def to_image(self,a):
        from photo_batch import fit,proxy8
        b=proxy8(fit(a,1800,1800)); h,w=b.shape[:2]; return QImage(b.tobytes(),w,h,w*3,QImage.Format.Format_RGB888).copy()
    def set_thumbnail(self,i,q):
        if not self.closing: self.files.setItemIcon(i,QIcon(QPixmap.fromImage(q)))
    def resize_preview(self):
        if self.image is not None: self.picture.setPixmap(QPixmap.fromImage(self.image).scaled(self.picture.size(),Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation))
        if self.before_image is not None: self.compare.setPixmap(QPixmap.fromImage(self.before_image).scaled(self.compare.size(),Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation))
    def resizeEvent(self,event):
        super().resizeEvent(event)
        if hasattr(self,'picture'): self.resize_preview()
    def done(self,result):
        if self.thumbs is not None:
            self.thumbs.requestInterruption(); self.thumbs.wait()
        super().done(result)
    def reject(self):
        if self.worker is not None:
            self.closing=True; self.status.setText(_('Waiting for current operation …')); self.setEnabled(False); return
        super().reject()
    def closeEvent(self,event):
        if self.worker is not None: event.ignore(); self.reject()
        else: super().closeEvent(event)
