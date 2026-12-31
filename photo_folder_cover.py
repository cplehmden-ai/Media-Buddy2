"""Non-destructive square folder artwork editor."""
from pathlib import Path
import os, tempfile
from PySide6.QtCore import Qt, QRectF, QPointF
from PySide6.QtGui import QImage, QPainter, QPainterPath, QPen, QColor, QFont, QFontMetricsF, QFontDatabase, QPainterPathStroker
from PySide6.QtWidgets import (QDialog,QWidget,QHBoxLayout,QVBoxLayout,QFormLayout,QLabel,QPushButton,QPlainTextEdit,QFontComboBox,QSpinBox,QSlider,QComboBox,QColorDialog,QMessageBox)
from gui_i18n import _
from app_paths import DATA_ROOT
from configuration_store import get_value, update_values

class Preview(QWidget):
    def __init__(self, editor):
        super().__init__(editor); self.editor=editor; self.setMinimumSize(320,320); self.drag=None
    def area(self):
        s=min(self.width(),self.height()); return QRectF((self.width()-s)/2,(self.height()-s)/2,s,s)
    def paintEvent(self,event):
        p=QPainter(self); p.drawImage(self.area(),self.editor.render()); p.end()
    def mousePressEvent(self,event):
        if event.button()==Qt.MouseButton.LeftButton:
            self.drag=event.position()
    def mouseMoveEvent(self,event):
        if self.drag is None:return
        d=event.position()-self.drag; self.drag=event.position(); s=self.area().width()
        e=self.editor; w,h=e.travel
        for control,delta,span in ((e.tx,d.x(),w),(e.ty,d.y(),h)):
            if span>0:control.setValue(round(control.value()+delta/s*1000/span*100))
    def mouseReleaseEvent(self,event):self.drag=None

class FolderCover(QDialog):
    def __init__(self,image,target,parent):
        super().__init__(parent); self.image=image; self.target=Path(target); self.setWindowTitle(_('Create folder artwork')); self.resize(1000,720)
        self.config=DATA_ROOT/'Media-Buddy.json'; cfg=get_value(self.config,'FolderArtwork',{}) or {}; self.travel=(0,0)
        layout=QHBoxLayout(self); self.preview=Preview(self); layout.addWidget(self.preview,1); right=QVBoxLayout(); layout.addLayout(right); form=QFormLayout(); right.addLayout(form)
        self.text=QPlainTextEdit(self.target.parent.name.replace('_','\n')); self.text.setMaximumHeight(100); form.addRow(_('Caption'),self.text)
        self.font=QFontComboBox(); family=cfg.get('font','Comic Sans MS'); self.font.setCurrentFont(QFont(family) if family in QFontDatabase.families() else QFont()); form.addRow(_('Font'),self.font)
        self.size=QSpinBox(); self.size.setRange(1,200); self.size.setValue(max(1, round(cfg.get('size',30)*96/300)) if 'size' in cfg and cfg.get('font_dpi') != 300 else cfg.get('size',30)); form.addRow(_('Font size (pt)'),self.size)
        self.outline=QSpinBox(); self.outline.setRange(0,30); self.outline.setValue(cfg.get('outline',3)); form.addRow(_('Outline width (px)'),self.outline)
        self.align=QComboBox(); self.align.addItems([_('Left'),_('Center'),_('Right')]); self.align.setCurrentIndex(cfg.get('align',1)); form.addRow(_('Text alignment'),self.align)
        self.colors=[QColor(cfg.get('fill','#000000')),QColor(cfg.get('stroke','#ffffff'))]
        for i,label in enumerate([_('Text color'),_('Outline color')]):
            b=QPushButton(self.colors[i].name()); b.clicked.connect(lambda checked=False,i=i,b=b:self.color(i,b)); form.addRow(label,b)
        def slider(label,value,lo=0,hi=100):
            s=QSlider(Qt.Orientation.Horizontal); s.setRange(lo,hi); s.setValue(value); form.addRow(label,s); s.valueChanged.connect(self.preview.update); return s
        self.cx=slider(_('Crop horizontal'),50); self.cy=slider(_('Crop vertical'),50); self.zoom=slider(_('Crop size'),100,10,100)
        self.tx=slider(_('Text horizontal'),cfg.get('x',50)); self.ty=slider(_('Text vertical'),cfg.get('y',0))
        self.text.textChanged.connect(self.preview.update); self.font.currentFontChanged.connect(self.preview.update); self.size.valueChanged.connect(self.preview.update); self.outline.valueChanged.connect(self.preview.update); self.align.currentIndexChanged.connect(self.preview.update)
        right.addWidget(QLabel(_('Drag the caption on the preview.'))); right.addStretch(); save=QPushButton(_('Save folder.jpg')); save.clicked.connect(self.save); right.addWidget(save); cancel=QPushButton(_('Cancel')); cancel.clicked.connect(self.reject); right.addWidget(cancel)
    def color(self,i,b):
        c=QColorDialog.getColor(self.colors[i],self)
        if c.isValid():self.colors[i]=c; b.setText(c.name()); self.preview.update()
    def render(self):
        w,h=self.image.width(),self.image.height(); side=max(1,round(min(w,h)*self.zoom.value()/100)); x=round((w-side)*self.cx.value()/100); y=round((h-side)*self.cy.value()/100)
        out=self.image.copy(x,y,side,side).scaled(1000,1000,Qt.AspectRatioMode.IgnoreAspectRatio,Qt.TransformationMode.SmoothTransformation).convertToFormat(QImage.Format.Format_RGB32)
        font=self.font.currentFont(); font.setPixelSize(max(1,round(self.size.value()*300/72))); fm=QFontMetricsF(font); lines=self.text.toPlainText().split('\n'); paths=[]
        for line in lines:
            path=QPainterPath(); path.addText(0,0,font,line); paths.append(path)
        widths=[p.boundingRect().width() for p in paths]; width=max(widths,default=0); path=QPainterPath()
        for i,p in enumerate(paths):
            r=p.boundingRect(); offset=(width-widths[i])*self.align.currentIndex()/2; p.translate(offset-r.left(),i*fm.lineSpacing()); path.addPath(p)
        if path.isEmpty():return out
        stroker=QPainterPathStroker(); stroker.setWidth(max(.01,self.outline.value()*2)); stroker.setJoinStyle(Qt.PenJoinStyle.RoundJoin); stroke=stroker.createStroke(path) if self.outline.value() else QPainterPath(); bounds=path.united(stroke).boundingRect(); scale=min(1,990/max(1,bounds.width()),990/max(1,bounds.height())); tw=990-bounds.width()*scale; th=990-bounds.height()*scale; self.travel=(tw,th)
        p=QPainter(out); p.setRenderHint(QPainter.RenderHint.Antialiasing); p.translate(5+tw*self.tx.value()/100,5+th*self.ty.value()/100); p.scale(scale,scale); p.translate(-bounds.left(),-bounds.top()); p.fillPath(stroke,self.colors[1]); p.fillPath(path,self.colors[0]); p.end(); return out
    def save(self):
        if self.target.exists() and QMessageBox.question(self,_('Create folder artwork'),_('Replace existing folder.jpg?'))!=QMessageBox.StandardButton.Yes:return
        tmp=None
        try:
            fd,name=tempfile.mkstemp(suffix='.jpg',dir=self.target.parent); os.close(fd); tmp=Path(name)
            if not self.render().save(str(tmp),'JPEG',95):raise OSError('JPEG encoding failed')
            os.replace(tmp,self.target)
            update_values(self.config,{'FolderArtwork':dict(font=self.font.currentFont().family(),size=self.size.value(),font_dpi=300,outline=self.outline.value(),align=self.align.currentIndex(),fill=self.colors[0].name(),stroke=self.colors[1].name(),x=self.tx.value(),y=self.ty.value())})
        except Exception as e: QMessageBox.warning(self,_('Save failed'),str(e)); return
        finally:
            if tmp is not None:tmp.unlink(missing_ok=True)
        self.accept()
