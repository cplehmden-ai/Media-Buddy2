"""Test 246: read-only master browser; no image writes."""
from app_paths import DATA_ROOT
from pathlib import Path
from collections import OrderedDict
from PySide6.QtCore import Qt, QSettings, QSize, QPointF, QRectF, QEvent, QObject, Signal, QRunnable, QThreadPool, QTimer
from PySide6.QtGui import QImage, QPixmap, QIcon, QShortcut, QKeySequence, QPainter, QPolygonF, QPen, QColor, QCursor
from PySide6.QtWidgets import (QApplication,QWidget,QVBoxLayout,QHBoxLayout,QStackedWidget,QLineEdit,QFileDialog,QMessageBox,QListWidget,QListWidgetItem,QLabel,QPushButton,QComboBox,QSplitter,QSizePolicy,QDialog,QGroupBox,QSlider,QProgressBar,QScrollArea,QCheckBox)
from gui_i18n import _
from postprocess_entry import make_entry
from photo_master_scan import discover

class Result(QObject):
    ready = Signal(object,object,object)

def display_image(a):
    import numpy as np
    from PIL import Image
    if a.dtype==np.uint16: a=(a//257).astype(np.uint8)
    im=Image.fromarray(a).convert("RGB")
    return QImage(im.tobytes(),im.width,im.height,im.width*3,QImage.Format.Format_RGB888).copy()

class ImportMaster(QRunnable):
    def __init__(self,source,target):
        super().__init__(); self.source=source; self.target=target; self.result=Result()
    def run(self):
        try:
            from photo_master_import import convert
            convert(self.source,self.target)
            self.result.ready.emit(None,self.target,None)
        except Exception as e: self.result.ready.emit(None,self.target,str(e))

class Adjust(QRunnable):
    def __init__(self,source,values,token,path,strokes):
        super().__init__(); self.source=source; self.values=values; self.strokes=strokes; self.token=token; self.path=path; self.result=Result()
    def run(self):
        try:
            from photo_adjustments import apply
            from photo_geometry import apply_operations
            self.result.ready.emit(self.token,self.path,display_image(apply(apply_operations(self.source,self.strokes),self.values)))
        except Exception as e: self.result.ready.emit(self.token,self.path,str(e))

class Decode(QRunnable):
    def __init__(self,path,token):
        super().__init__(); self.path=path; self.token=token; self.result=Result()
    def run(self):
        try:
            import pyjpegxl, numpy as np
            from PIL import Image
            _, a=pyjpegxl.read_to_numpy(str(self.path))
            h,w=a.shape[:2]; bits=a.dtype.itemsize*8
            if a.ndim==2: a=np.repeat(a[:,:,None],3,axis=2)
            elif a.ndim==3 and a.shape[2]==1: a=np.repeat(a,3,axis=2)
            elif a.ndim==3 and a.shape[2]>=3: a=a[:,:,:3]
            else: raise ValueError('Unsupported image channels')
            q=display_image(a)
            self.result.ready.emit(self.token,self.path,(q,w,h,bits,a))
        except Exception as e: self.result.ready.emit(self.token,self.path,str(e))

class SaveJob(QRunnable):
    def __init__(self,path):
        super().__init__(); self.path=path; self.result=Result()
    def run(self):
        try:
            from photo_edit_jobs import run
            run(self.path); error=None
        except Exception as e: error=str(e)
        self.result.ready.emit(None,self.path,error)

class ImageView(QWidget):
    """Full-resolution display pixels; zoom and pan never modify source files."""
    zoomChanged = Signal(float)
    strokeDone = Signal(object)
    brushChanged = Signal(int)
    modeChanged = Signal(str)
    def __init__(self,parent=None):
        super().__init__(parent); self.image=None; self.message=''; self.zoom=None; self.offset=QPointF(); self.drag=None; self.retouch=False; self.tool_mode='pan'; self.clone_enabled=False; self.clone_source=None; self.clone_offset=None; self.stroke=None; self.brush=24; self.hover=None; self.c_down=False; self.m_down=False; self.crop_start=None; self.crop_rect=None; self.corner=None; self.edge_drag=None
        self.setMouseTracking(True)
        self.setMinimumSize(1,1); self.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Ignored)
    def set_tool_mode(self,mode):
        previous=self.tool_mode
        self.tool_mode=mode; self.stroke=None; self.drag=None; self.c_down=False
        if mode!='clone':self.clone_source=None; self.clone_offset=None
        if mode!='pan':
            self.crop_rect=None; self.crop_start=None; self.corner=None; self.edge_drag=None
        self.unsetCursor(); self.update()
        if previous!=mode:self.modeChanged.emit(mode)
    def set_move_modifier(self,pressed):
        self.m_down=bool(pressed)
        if self.drag is not None:self.setCursor(Qt.CursorShape.ClosedHandCursor)
        elif self.m_down and self.stroke is None:self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:self.unsetCursor()
        self.update()
    def clear(self):
        self.set_tool_mode('pan'); self.set_move_modifier(False); self.hover=None
        self.image=None; self.message=''; self.stroke=None; self.drag=None; self.crop_start=None; self.crop_rect=None; self.corner=None; self.edge_drag=None; self.c_down=False; self.reset()
    def setText(self,text):
        self.clear(); self.message=text; self.update()
    def set_image(self,image):
        self.image=image; self.message=''; self.reset()
    def scale(self):
        if self.image is None:return 1.0
        return self.zoom if self.zoom is not None else min(self.width()/self.image.width(),self.height()/self.image.height(),1.0)
    def reset(self):
        self.zoom=None; self.offset=QPointF(); self.changed()
    def changed(self):
        self.zoomChanged.emit(self.scale()); self.update()
    def origin(self):
        return QPointF(self.width()/2,self.height()/2)+self.offset
    def set_zoom(self,value,anchor=None):
        if self.image is None:return
        old=self.scale(); value=max(0.01,min(8.0,value)); anchor=anchor if anchor is not None else QPointF(self.width()/2,self.height()/2)
        center=anchor+(self.origin()-anchor)*(value/old)
        self.zoom=value; self.offset=center-QPointF(self.width()/2,self.height()/2); self.changed()
    def paintEvent(self,event):
        p=QPainter(self)
        if self.image is None:
            p.drawText(self.rect(),Qt.AlignmentFlag.AlignCenter|Qt.TextFlag.TextWordWrap,self.message); return
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform,True)
        p.translate(self.origin()); p.scale(self.scale(),self.scale()); p.drawImage(QPointF(-self.image.width()/2,-self.image.height()/2),self.image)
        p.resetTransform()
        if self.crop_rect is not None:
            pts=[self.screen_point(x-.5,y-.5) for x,y in self.crop_rect]
            p.setPen(QPen(QColor("white"),1,Qt.PenStyle.DashLine)); p.drawPolygon(QPolygonF(pts))
            p.setPen(QPen(QColor("white"),2)); p.setBrush(QColor("#26864b"))
            for pt in pts: p.drawEllipse(pt,5,5)
        if self.stroke:
            color=QColor(50,210,255,150) if 'offset' in self.stroke else QColor(255,70,70,150)
            pen=QPen(color,self.stroke['diameter']*self.scale(),Qt.PenStyle.SolidLine,Qt.PenCapStyle.RoundCap,Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen); pts=[self.screen_point(x,y) for x,y in self.stroke['points']]
            if len(pts)==1:p.drawPoint(pts[0])
            for a,b in zip(pts,pts[1:]):p.drawLine(a,b)
        if self.retouch and self.tool_mode in ('retouch','clone') and not self.m_down and self.drag is None:
            r=self.brush*self.scale()/2
            if self.hover is not None and self.inside(self.hover):
                target=self.screen_point(*self.image_point(self.hover))
                p.setPen(QPen(QColor('black'),3)); p.drawEllipse(target,r,r)
                p.setPen(QPen(QColor('white'),1)); p.drawEllipse(target,r,r)
            if self.tool_mode=='clone' and self.clone_source is not None:
                source=self.clone_source
                if self.clone_offset is not None and self.hover is not None and self.inside(self.hover):
                    x,y=self.image_point(self.hover); dx,dy=self.clone_offset; source=[x+dx,y+dy]
                if 0<=source[0]<self.image.width() and 0<=source[1]<self.image.height():
                    center=self.screen_point(*source)
                    for color,width in ((QColor('black'),3),(QColor('#00d7ff'),1)):
                        p.setPen(QPen(color,width)); p.drawEllipse(center,r,r)
                        p.drawLine(center+QPointF(-5,0),center+QPointF(5,0))
                        p.drawLine(center+QPointF(0,-5),center+QPointF(0,5))
    def screen_point(self,x,y):
        return self.origin()+QPointF(x+.5-self.image.width()/2,y+.5-self.image.height()/2)*self.scale()
    def image_point(self,pos):
        q=(pos-self.origin())/self.scale(); x=int(q.x()+self.image.width()/2); y=int(q.y()+self.image.height()/2)
        return [max(0,min(self.image.width()-1,x)),max(0,min(self.image.height()-1,y))]
    def crop_point(self,pos):
        q=(pos-self.origin())/self.scale()
        return (max(0,min(self.image.width(),round(q.x()+self.image.width()/2))),max(0,min(self.image.height(),round(q.y()+self.image.height()/2))))
    def update_crop(self,pos):
        x,y=self.crop_start; u,v=self.crop_point(pos); self.crop_rect=[[min(x,u),min(y,v)],[max(x,u),min(y,v)],[max(x,u),max(y,v)],[min(x,u),max(y,v)]]; self.update()
    def inside(self,pos):
        q=(pos-self.origin())/self.scale(); return abs(q.x())<self.image.width()/2 and abs(q.y())<self.image.height()/2
    def resizeEvent(self,event):
        super().resizeEvent(event); self.changed()
    def wheelEvent(self,event):
        if self.image is None:return
        if self.retouch and self.tool_mode in ('retouch','clone') and not (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            self.brushChanged.emit(max(3,min(300,self.brush+int(event.angleDelta().y()/120)*2))); event.accept(); return
        self.set_zoom(self.scale()*1.15**(event.angleDelta().y()/120),event.position()); event.accept()
    def edge_at(self,pos):
        if not self.retouch or self.crop_rect is None: return None
        pts=[self.screen_point(x-.5,y-.5) for x,y in self.crop_rect]
        if any((p-pos).manhattanLength()<=12 for p in pts): return None
        best=None; distance=8.0
        for i,a in enumerate(pts):
            d=pts[(i+1)%4]-a; v=pos-a; length=d.x()**2+d.y()**2
            if not length: continue
            t=(v.x()*d.x()+v.y()*d.y())/length
            if 0<t<1:
                r=v-d*t; dist=(r.x()**2+r.y()**2)**.5
                if dist<distance: best=i; distance=dist
        return best
    def mousePressEvent(self,event):
        if event.button()==Qt.MouseButton.LeftButton and self.image is not None:
            self.hover=event.position()
            if self.m_down:
                # A temporary navigation gesture must not change the active
                # brush, its clone anchor, or a pending crop selection.
                self.drag=event.position(); self.setCursor(Qt.CursorShape.ClosedHandCursor); self.update(); return
            if (self.retouch and self.clone_enabled
                    and event.modifiers() & (Qt.KeyboardModifier.AltModifier|Qt.KeyboardModifier.ShiftModifier)):
                if self.inside(event.position()):
                    self.set_tool_mode('clone')
                    self.clone_source=self.image_point(event.position()); self.clone_offset=None; self.update()
                return
            if self.retouch and self.crop_rect is not None:
                for i,(x,y) in enumerate(self.crop_rect):
                    q=self.screen_point(x-.5,y-.5)-event.position()
                    if q.manhattanLength()<=12: self.corner=i; return
                edge=self.edge_at(event.position())
                if edge is not None:
                    self.edge_drag=(edge,[p[:] for p in self.crop_rect],event.position()); return
            if self.retouch and self.c_down:
                if self.inside(event.position()): self.crop_start=self.crop_point(event.position()); self.update_crop(event.position())
                return
            if self.retouch and self.tool_mode in ('retouch','clone'):
                if not self.inside(event.position()):return
                point=self.image_point(event.position())
                if self.tool_mode=='clone':
                    if self.clone_source is None:return
                    if self.clone_offset is None:
                        offset=[self.clone_source[0]-point[0],self.clone_source[1]-point[1]]
                        if offset==[0,0]:return
                    else:offset=self.clone_offset
                    sx,sy=point[0]+offset[0],point[1]+offset[1]
                    if not (0<=sx<self.image.width() and 0<=sy<self.image.height()):return
                    self.clone_offset=offset
                    self.stroke={"diameter":self.brush,"points":[point],"offset":list(offset)}
                else:self.stroke={"diameter":self.brush,"points":[point]}
                self.update()
                return
            self.drag=event.position(); self.setCursor(Qt.CursorShape.ClosedHandCursor)
    def mouseMoveEvent(self,event):
        self.hover=event.position()
        if self.drag is not None:
            self.offset+=event.position()-self.drag; self.drag=event.position(); self.update(); return
        if self.edge_drag is not None and self.crop_rect is not None:
            from photo_geometry import shift_edge
            i,points,start=self.edge_drag; d=(event.position()-start)/self.scale()
            try: self.crop_rect=shift_edge(points,i,[d.x(),d.y()],self.image.width(),self.image.height())
            except ValueError: pass
            self.update(); return
        if self.corner is not None and self.crop_rect is not None:
            self.crop_rect[self.corner]=list(self.crop_point(event.position())); self.update(); return
        if self.crop_start is not None: self.update_crop(event.position()); return
        if self.stroke is not None:
            point=self.image_point(event.position())
            if point!=self.stroke["points"][-1]:self.stroke["points"].append(point)
            self.update(); return
        if self.m_down:self.setCursor(Qt.CursorShape.OpenHandCursor)
        elif self.edge_at(event.position()) is not None:self.setCursor(Qt.CursorShape.SizeAllCursor)
        else:self.unsetCursor()
        if self.tool_mode in ('retouch','clone'):self.update()
    def mouseReleaseEvent(self,event):
        if self.drag is not None and event.button()==Qt.MouseButton.LeftButton:
            self.drag=None; self.set_move_modifier(self.m_down); return
        if self.edge_drag is not None: self.edge_drag=None; self.unsetCursor(); return
        if self.corner is not None: self.corner=None; self.edge_drag=None; return
        if self.crop_start is not None:
            self.update_crop(event.position()); self.crop_start=None; return
        if self.stroke is not None and event.button()==Qt.MouseButton.LeftButton:
            stroke=self.stroke; self.stroke=None
            point=self.image_point(event.position())
            if point!=stroke["points"][-1]:stroke["points"].append(point)
            self.strokeDone.emit(stroke); self.update()
        self.drag=None; self.set_move_modifier(self.m_down)
    def leaveEvent(self,event):
        self.hover=None; self.update(); super().leaveEvent(event)
    def mouseDoubleClickEvent(self,event):
        self.drag=None; self.unsetCursor()
        if self.m_down:
            self.mousePressEvent(event); return
        if self.retouch and self.tool_mode!='pan':
            # Qt delivers a double-click instead of the second press; count
            # quick consecutive brush dabs as two ordinary strokes.
            self.mousePressEvent(event); return
        if self.retouch and (self.c_down or self.crop_rect is not None):return
        if self.zoom is None:self.set_zoom(1.0,event.position())
        else:self.reset()

class PhotoPostprocess(QWidget):
    def __init__(self,parent=None):
        super().__init__(parent); self.groups={}; self.paths=[]; self.cache=OrderedDict(); self.pending=set(); self.generation=0; self.image=None
        self.strokes=[]; self.geometry_pending=False; self.source=None; self.adjust_token=0; self.adjust_busy=False; self.adjust_wait=False; self.history=[]; self.sliders={}; self.labels={}; self.adjust_pool=QThreadPool(self); self.adjust_pool.setMaxThreadCount(1); self.timer=QTimer(self); self.timer.setSingleShot(True); self.timer.setInterval(180); self.timer.timeout.connect(self.render_adjustment)
        self.photo_status=""; self.jobs=[]; self.saving=None; self.active_path=None; self.leaving=False; self.leave_dialog=None; self.leave_total=0; self.save_pool=QThreadPool(self); self.save_pool.setMaxThreadCount(1)
        self.pool=QThreadPool(self); self.pool.setMaxThreadCount(2)
        self.import_pool=QThreadPool(self); self.import_pool.setMaxThreadCount(1); self.import_pending={}; self.import_errors={}; self.import_task=None
        outer=QVBoxLayout(self); outer.setContentsMargins(5,5,5,5); self.pages=QStackedWidget(); outer.addWidget(self.pages)
        self.folder_edit=QLineEdit(QSettings('BuddyTools','Media-Buddy-V2').value('postprocess/photos_folder',''))
        self.pages.addWidget(make_entry(self.folder_edit,self.browse,self.open_folder,_('Post-processing: Photos'),_('Photo folder')))
        edit=QWidget(); el=QVBoxLayout(edit); self.pages.addWidget(edit)
        split=QSplitter(Qt.Orientation.Horizontal); el.addWidget(split,1)
        left=QWidget(); ll=QVBoxLayout(left); self.group=QComboBox(); ll.addWidget(self.group)
        self.list=QListWidget(); self.list.setIconSize(QSize(64,48)); self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff); ll.addWidget(self.list,1); split.addWidget(left)
        self.prev=QPushButton(_('Previous')); self.next=QPushButton(_('Next')); self.count=QLabel()
        self.count.setAlignment(Qt.AlignmentFlag.AlignCenter); ll.addWidget(self.count)
        nav=QHBoxLayout(); ll.addLayout(nav)
        for button in (self.prev,self.next):
            button.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed); nav.addWidget(button,1)
        center=QWidget(); cl=QVBoxLayout(center); cl.setContentsMargins(0,0,0,0)
        tools=QHBoxLayout(); cl.addLayout(tools)
        self.preview=ImageView(); self.preview.clone_enabled=True; self.zoom_label=QLabel(); self.preview.zoomChanged.connect(lambda z:self.zoom_label.setText(f'{z*100:.0f} %'))
        for label,action in [('−',lambda:self.preview.set_zoom(self.preview.scale()/1.25)),('+',lambda:self.preview.set_zoom(self.preview.scale()*1.25)),(_('Fit image'),self.preview.reset),('100 %',lambda:self.preview.set_zoom(1.0)),(_('Full screen'),self.fullscreen)]:
            button=QPushButton(label); button.clicked.connect(action); tools.addWidget(button)
        cover=QPushButton(_('Create folder artwork')); cover.clicked.connect(self.folder_cover); tools.addWidget(cover); tools.addStretch(); tools.addWidget(self.zoom_label); cl.addWidget(self.preview,1); split.addWidget(center)
        right=QWidget(); rl=QVBoxLayout(right); rl.setContentsMargins(2,2,2,2)
        corrections=QGroupBox(_('Image corrections')); adjustments=QVBoxLayout(corrections); rl.addWidget(corrections)
        for key,label in [('Exposure',_('Exposure')),('Gradation',_('Gradation')),('Saturation',_('Saturation')),('Temperature',_('Color temperature')),('Tint',_('Tint'))]:
            line=QHBoxLayout(); line.addWidget(QLabel(label)); line.addStretch(); value=QLabel('0'); value.setFixedWidth(value.fontMetrics().horizontalAdvance('+1.00 EV')+8); value.setAlignment(Qt.AlignmentFlag.AlignRight|Qt.AlignmentFlag.AlignVCenter); line.addWidget(value); adjustments.addLayout(line)
            slider=QSlider(Qt.Orientation.Horizontal); slider.setRange(-100,100); slider.setEnabled(False); adjustments.addWidget(slider); self.sliders[key]=slider; self.labels[key]=value
            slider.sliderPressed.connect(self.remember); slider.actionTriggered.connect(lambda _action:self.remember()); slider.valueChanged.connect(self.adjust_changed)
        self.reset_button=QPushButton(_('Reset image adjustments')); self.reset_button.clicked.connect(self.reset_adjustments); adjust_buttons=QVBoxLayout(); adjustments.addLayout(adjust_buttons); adjust_buttons.addWidget(self.reset_button)
        self.undo_button=QPushButton(_('Undo')); self.undo_button.clicked.connect(self.undo_adjustment); adjust_buttons.addWidget(self.undo_button)
        self.adjust_message=""
        geo=QGroupBox(_("Geometric corrections")); gl=QVBoxLayout(geo); rl.addWidget(geo); buttons=QVBoxLayout(); gl.addLayout(buttons); self.geo_buttons=[]
        for kind,label in [("rotate",_("Rotate 90°")),("horizontal",_("Flip H")),("vertical",_("Flip V"))]:
            b=QPushButton(label); buttons.addWidget(b); b.clicked.connect(lambda checked=False,k=kind:self.geometry(k)); self.geo_buttons.append(b)
        hint=QLabel(_("C + mouse: select crop. Drag corners. Enter: apply. Esc: cancel.")); hint.setWordWrap(True); gl.addWidget(hint)
        self.original_button=QPushButton(_('Redevelop from original')); self.original_button.clicked.connect(self.redevelop); gl.addWidget(self.original_button)
        self.original_button.setToolTip(_('Redevelop before other manual corrections.'))
        ret=QGroupBox(_('Manual retouch')); rr=QVBoxLayout(ret); rl.addWidget(ret)
        self.brush_label=QLabel(); self.brush_label.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed); rr.addWidget(self.brush_label)
        self.brush_slider=QSlider(Qt.Orientation.Horizontal); self.brush_slider.setRange(3,300); self.brush_slider.setValue(24); rr.addWidget(self.brush_slider)
        self.brush_slider.valueChanged.connect(self.set_brush); self.preview.brushChanged.connect(self.brush_slider.setValue); self.set_brush(24)
        self.mode_label=QLabel(); self.mode_label.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed); self.mode_label.setWordWrap(True); rr.addWidget(self.mode_label)
        self.preview.modeChanged.connect(self.show_tool_mode); self.show_tool_mode('pan')
        hint=QLabel(_('R: retouch. Alt/Shift + click: clone source. X: exit tool. Esc: undo stroke.')+' '+_('Hold M to pan.')); hint.setWordWrap(True); rr.addWidget(hint)
        self.ret_undo=QPushButton(_('Undo last stroke')); self.ret_reset=QPushButton(_('Reset retouch')); ret_buttons=QVBoxLayout(); rr.addLayout(ret_buttons); ret_buttons.addWidget(self.ret_undo); ret_buttons.addWidget(self.ret_reset)
        self.ret_undo.clicked.connect(self.undo_stroke); self.ret_reset.clicked.connect(self.reset_strokes); self.preview.strokeDone.connect(self.add_stroke)
        self.retouch_controls()
        QApplication.instance().installEventFilter(self)
        rl.addStretch()
        for button in [self.reset_button,self.undo_button,self.ret_undo,self.ret_reset,*self.geo_buttons,self.original_button]:
            button.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        # Mouse clicks must not trigger QScrollArea focus auto-scrolling.
        # Tab navigation remains available for keyboard users.
        for control in [self.reset_button,self.undo_button,self.ret_undo,self.ret_reset,*self.geo_buttons,self.original_button,*self.sliders.values(),self.brush_slider]:
            control.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        scroll=QScrollArea(); scroll.setWidgetResizable(True); scroll.setFrameShape(QScrollArea.Shape.NoFrame); scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff); scroll.setWidget(right)
        right_column=QWidget(); right_layout=QVBoxLayout(right_column); right_layout.setContentsMargins(0,0,0,0); right_layout.addWidget(scroll,1)
        self.back=QPushButton(_('Back')); self.back.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed); right_layout.addWidget(self.back); split.addWidget(right_column)
        self.reset_button.setEnabled(False); self.undo_button.setEnabled(False)
        left.setMinimumWidth(120); right_column.setMinimumWidth(130); right_column.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Expanding); split.setChildrenCollapsible(False); split.setStretchFactor(1,1); split.setSizes([200,650,220])
        shortcut=QShortcut(QKeySequence('F11'),edit); shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut); shortcut.activated.connect(self.fullscreen)
        self.prev.clicked.connect(lambda:self.step(-1)); self.next.clicked.connect(lambda:self.step(1)); self.back.clicked.connect(self.leave)
        self.group.currentIndexChanged.connect(self.select_group); self.list.currentRowChanged.connect(self.select_photo)
        for key,d in [('Left',-1),('Right',1)]:
            shortcut=QShortcut(QKeySequence(key),edit); shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut); shortcut.activated.connect(lambda d=d:self.step(d) if not isinstance(self.focusWidget(),QSlider) else None)
    def show_tool_mode(self,mode):
        self.mode_label.setText({'pan':_('Pan image'),'retouch':_('Manual retouch'),'clone':_('Clone stamp')}[mode])
    def eventFilter(self,obj,event):
        t=event.type()
        if t in (QEvent.Type.ApplicationDeactivate,QEvent.Type.WindowDeactivate):
            self.preview.set_tool_mode('pan'); self.preview.set_move_modifier(False); self.preview.crop_start=None; self.preview.corner=None; self.preview.edge_drag=None; self.preview.update()
        # Always clear an outstanding M on release, even if another modifier
        # was pressed in the meantime or a control became disabled.
        if t==QEvent.Type.KeyRelease and event.key()==Qt.Key.Key_M and self.preview.m_down and not event.isAutoRepeat():
            self.preview.set_move_modifier(False); return True
        if (t in (QEvent.Type.KeyPress,QEvent.Type.KeyRelease) and self.isVisible()
                and self.pages.currentIndex()==1 and self.preview.image is not None
                and self.pages.widget(1).isEnabled()
                and QApplication.activeModalWidget() is None and QApplication.activePopupWidget() is None
                and event.key()==Qt.Key.Key_M
                and not (event.modifiers() & (Qt.KeyboardModifier.ControlModifier|Qt.KeyboardModifier.AltModifier|Qt.KeyboardModifier.MetaModifier))):
            if not event.isAutoRepeat():self.preview.set_move_modifier(t==QEvent.Type.KeyPress)
            return True
        if (t in (QEvent.Type.KeyPress,QEvent.Type.KeyRelease) and self.isVisible()
                and self.pages.currentIndex()==1 and self.preview.retouch
                and self.pages.widget(1).isEnabled()
                and QApplication.activeModalWidget() is None and QApplication.activePopupWidget() is None):
            key=event.key()
            if not (event.modifiers() & (Qt.KeyboardModifier.ControlModifier|Qt.KeyboardModifier.AltModifier|Qt.KeyboardModifier.MetaModifier)):
                if key==Qt.Key.Key_R:
                    if t==QEvent.Type.KeyPress and not event.isAutoRepeat():self.preview.set_tool_mode('retouch')
                    return True
                if key==Qt.Key.Key_X:
                    if t==QEvent.Type.KeyPress and not event.isAutoRepeat():
                        self.preview.set_tool_mode('pan')
                        self.preview.crop_rect=None; self.preview.crop_start=None; self.preview.corner=None; self.preview.edge_drag=None; self.preview.update()
                    return True
                if key==Qt.Key.Key_C:
                    if not event.isAutoRepeat():
                        if t==QEvent.Type.KeyPress:self.preview.set_tool_mode('pan')
                        self.preview.c_down=t==QEvent.Type.KeyPress
                    return True
            if t==QEvent.Type.KeyPress and self.preview.crop_rect is not None:
                if key==Qt.Key.Key_Escape:
                    self.preview.crop_rect=None; self.preview.crop_start=None; self.preview.corner=None; self.preview.edge_drag=None; self.preview.update(); return True
                if key in (Qt.Key.Key_Return,Qt.Key.Key_Enter):
                    rect=self.preview.crop_rect; self.preview.crop_rect=None; self.preview.crop_start=None; self.preview.update()
                    try:
                        from photo_geometry import validate_points
                        validate_points(rect,self.preview.image.width(),self.preview.image.height())
                        w,h=self.preview.image.width(),self.preview.image.height()
                        if rect!=[[0,0],[w,0],[w,h],[0,h]]: self.geometry("quad",rect)
                    except ValueError as e:self.adjust_message=str(e); self.update_save_status()
                    return True
            if t==QEvent.Type.KeyPress and key==Qt.Key.Key_Escape:
                if self.preview.stroke is not None:
                    if not event.isAutoRepeat():self.preview.stroke=None; self.preview.update()
                    return True
                if self.ret_undo.isEnabled():
                    if not event.isAutoRepeat():self.undo_stroke()
                    return True
        return super().eventFilter(obj,event)
    def redevelop(self):
        if self.source is None or self.geometry_pending:return
        from photo_geometry import effective_operations
        if any(self.current_values().values()) or effective_operations(self.strokes):
            QMessageBox.information(self,_('Photos'),_('Redevelop before other manual corrections.')); return
        from photo_recipe import read, original_candidates, DEFAULT, preview
        from photo_lab.photo_metadata import locate
        from photo_edit_jobs import create
        from photo_formats import is_raw
        p=self.active_path
        try:
            exe=locate()
            if not exe: raise ValueError('ExifTool not found')
            recipe=read(exe,p); candidates=original_candidates(p,recipe)
            if len(candidates)==1: original=candidates[0]
            elif candidates and len([x for x in candidates if is_raw(x)])==1 and not recipe: original=next(x for x in candidates if is_raw(x))
            else:
                filename,_filter=QFileDialog.getOpenFileName(self,_('Select original photo'),str(p.parent.parent))
                if not filename:return
                original=Path(filename)
            if original.samefile(p): raise ValueError('Select the original, not the master')
            cfg={**DEFAULT,**(recipe['settings'] if recipe else {})}
            if recipe is None:
                from configuration_store import effective
                cfg.update({k:v for k,v in effective((DATA_ROOT / 'Media-Buddy.json')).get('PhotoWizard',{}).items() if k in DEFAULT})
                from PySide6.QtWidgets import QInputDialog
                modes=['positive','bw','color','slide']; labels=[_('Normal photo'),_('Black and white negative'),_('Color negative'),_('Slide')]
                choice,ok=QInputDialog.getItem(self,_('Original processing type'),_('No processing metadata. Other settings are taken from the photo assistant.'),labels,modes.index(cfg['Mode']),False)
                if not ok:return
                cfg['Mode']=modes[labels.index(choice)]
            st=original.stat(); identity=[st.st_size,st.st_mtime_ns]
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try: image=display_image(preview(original,cfg))
            finally: QApplication.restoreOverrideCursor()
            dialog=OriginalCropDialog(image,cfg,self)
            if not dialog.exec():return
            if not QMessageBox.question(self,_('Photos'),_('Replace the developed master with a new development from the original?'))==QMessageBox.StandardButton.Yes:return
            create(p,{},[],rebuild={'path':str(original.absolute()),'identity':identity,'settings':dialog.settings,'points':dialog.points,'shape':dialog.shape})
            self.jobs.append(p); self.cache.pop(p,None); self.clear_adjustments(); self.preview.setText(_('Loading image …')); self.start_job()
        except Exception as e: QMessageBox.warning(self,_('Photos'),str(e))
    def set_brush(self,n):
        self.preview.brush=n; self.brush_label.setText(_('Brush size')+f': {n} px'); self.preview.update()
    def retouch_controls(self):
        self.preview.retouch=self.source is not None and not self.geometry_pending
        if not self.preview.retouch:self.preview.set_tool_mode('pan')
        has=any(op["type"] in ("retouch","clone") for op in self.strokes)
        self.ret_undo.setEnabled(has); self.ret_reset.setEnabled(has)
        for b in [*self.geo_buttons,self.original_button]: b.setEnabled(self.source is not None and not self.geometry_pending)
    def geometry(self,kind,rect=None):
        if self.source is None or self.geometry_pending:return
        self.preview.crop_rect=None; self.preview.crop_start=None
        self.strokes.append({"type":kind,**({"points" if kind=="quad" else "rect":rect} if rect is not None else {})}); self.geometry_pending=True; self.retouch_controls(); self.adjust_changed()
    def add_stroke(self,stroke):
        if self.source is None:return
        if "offset" in stroke:self.strokes.append({"type":"clone","stroke":stroke})
        else:self.strokes.append({"type":"retouch","strokes":[stroke]})
        self.retouch_controls(); self.adjust_changed()
    def undo_stroke(self):
        for i in range(len(self.strokes)-1,-1,-1):
            if self.strokes[i]["type"] in ("retouch","clone"):
                self.strokes.pop(i); self.retouch_controls(); self.adjust_changed(); break
    def reset_strokes(self):
        self.strokes[:]=[op for op in self.strokes if op["type"] not in ("retouch","clone")]; self.retouch_controls(); self.adjust_changed()
    def browse(self):
        p=QFileDialog.getExistingDirectory(self,_('Select photo folder'),self.folder_edit.text())
        if p:self.folder_edit.setText(p)
    def open_folder(self):
        if self.import_pending: return
        from photo_archive import current
        text=self.folder_edit.text().strip(); root=Path(text)
        if not text or not root.is_dir(): QMessageBox.warning(self,_('Photos'),_('Folder not found.')); return
        errors=[]
        try:
            self.groups=discover(root,current(),errors.append)
            from photo_master_import import plan
            self.import_pending=plan(root,current(),self.groups,errors.append); self.import_errors={}
        except Exception as e: QMessageBox.warning(self,_('Photos'),str(e)); return
        if errors: QMessageBox.warning(self,_('Photos'),'\n'.join(map(str,errors[:10])))
        if not self.groups: QMessageBox.information(self,_('Photos'),_('No master images found.')); return
        QSettings('BuddyTools','Media-Buddy-V2').setValue('postprocess/photos_folder',text)
        self.root=root; self.group.blockSignals(True); self.group.clear()
        for p in self.groups: self.group.addItem(str(p.relative_to(root)) if p.is_relative_to(root) and p!=root else p.name,p)
        self.group.blockSignals(False); self.group.setVisible(len(self.groups)>1); self.pages.setCurrentIndex(1); self.select_group(0)
        from photo_edit_jobs import job_path
        for paths in self.groups.values():
            for p in paths:
                if job_path(p).exists() and p not in self.jobs and p!=self.saving:self.jobs.append(p)
        self.start_job(); self.start_import()
    def start_import(self):
        if self.import_pending and self.import_task is None:
            target,source=next(iter(self.import_pending.items())); self.import_task=ImportMaster(source,target); self.import_task.result.ready.connect(self.import_finished); self.import_pool.start(self.import_task)
    def import_finished(self,token,p,error):
        self.import_task=None; self.import_pending.pop(p,None)
        if error:
            self.import_errors[p]=error; QMessageBox.warning(self,_('Photos'),str(p)+"\n"+error)
        if self.pages.currentIndex()==1 and p in self.paths: self.request(p,10 if p==self.active_path else 0)
        self.start_import(); self.update_save_status()
    def save_current(self):
        if self.source is None:return True
        from photo_geometry import effective_operations
        values=self.current_values(); operations=effective_operations(self.strokes)
        if not (any(values.values()) or operations):return True
        from photo_edit_jobs import create
        try: create(self.active_path,values,operations)
        except Exception as e: QMessageBox.warning(self,_('Save failed'),str(e)); return False
        self.jobs.append(self.active_path); self.cache.pop(self.active_path,None); self.clear_adjustments(); self.start_job(); return True
    def start_job(self):
        if self.saving is None and self.jobs:
            self.saving=self.jobs.pop(0); task=SaveJob(self.saving); task.result.ready.connect(self.saved); self.save_pool.start(task)
        self.update_save_status()
    def update_save_status(self):
        remaining=len(self.jobs)+int(self.saving is not None)
        host=self.window()
        if self.isVisible() and hasattr(host,'set_work_status'):
            parts=[]
            if self.adjust_message: parts.append(self.adjust_message)
            if self.import_pending: parts.append("JXL: "+str(len(self.import_pending)))
            if remaining: parts.append(_('Pending photo saves:')+' '+str(remaining))
            if self.pages.currentIndex()==1 and self.photo_status: parts.append(self.photo_status)
            if parts: host.set_work_status('phase','  |  '.join(parts))
            else: host.set_work_status('done')
        if self.leave_dialog is not None:
            done=max(0,self.leave_total-remaining)
            self.leave_progress.setValue(done)
            self.leave_progress.setFormat(f'{done}/{self.leave_total} (%p%)')
            self.leave_name.setText(f'{min(done+1,self.leave_total)}/{self.leave_total} – {self.saving.name}' if self.saving else '')
    def close_leave_dialog(self):
        if self.leave_dialog is not None:
            dialog=self.leave_dialog; self.leave_dialog=None; dialog.accept(); dialog.deleteLater()
    @property
    def _running(self): return self.saving is not None or bool(self.jobs)
    def saved(self,token,p,error):
        self.saving=None; self.cache.pop(p,None)
        # Invalidate outstanding decodes, including pre-publication previews.
        self.generation+=1; self.pool.clear(); self.pending.clear()
        if error:
            self.close_leave_dialog(); self.leaving=False; self.pages.widget(1).setEnabled(True)
            QMessageBox.warning(self,_('Save failed'),str(p)+'\n'+error)
        if self.active_path==p and self.pages.currentIndex()==1:
            self.clear_adjustments(); self.request(p,10)
        self.start_job()
        if not error and p in self.paths and p!=self.active_path: self.request(p,0)
        if self.active_path is not None and self.source is None and self.pages.currentIndex()==1:self.request(self.active_path,10)
        if self.leaving and not self._running:
            self.close_leave_dialog(); self.leaving=False; self.pages.widget(1).setEnabled(True); self.finish_leave()
    def hideEvent(self,event):
        self.save_current()
        super().hideEvent(event)
    def leave(self):
        if self.import_pending: return
        if not self.save_current():return
        if self._running:
            self.leaving=True; self.pages.widget(1).setEnabled(False)
            self.leave_total=len(self.jobs)+int(self.saving is not None)
            dialog=QDialog(self); layout=QVBoxLayout(dialog)
            layout.addWidget(QLabel(_('Saving photo changes. Please wait …')))
            self.leave_name=QLabel(); self.leave_name.setWordWrap(True); layout.addWidget(self.leave_name)
            self.leave_progress=QProgressBar(dialog); self.leave_progress.setRange(0,self.leave_total); self.leave_progress.setValue(0); layout.addWidget(self.leave_progress)
            dialog.rejected.connect(lambda: dialog.show() if self.leaving else None)
            dialog.setWindowTitle(_('Finishing photo post-processing'))
            dialog.setWindowModality(Qt.WindowModality.WindowModal)
            dialog.setWindowFlag(Qt.WindowType.WindowCloseButtonHint,False)
            self.leave_dialog=dialog; self.update_save_status(); dialog.show(); return
        self.finish_leave()
    def finish_leave(self):
        self.clear_adjustments(); self.generation+=1; self.pool.clear(); self.pending.clear(); self.cache.clear(); self.image=None; self.preview.clear(); self.pages.setCurrentIndex(0); self.photo_status=""; self.update_save_status()
    def select_group(self,i):
        if i<0:return
        if not self.save_current():
            self.group.blockSignals(True); self.group.setCurrentIndex(self.old_group); self.group.blockSignals(False); return
        self.old_group=i
        self.clear_adjustments(); self.generation+=1; self.pool.clear(); self.pending.clear(); self.cache.clear(); self.paths=self.groups[self.group.itemData(i)]
        self.list.blockSignals(True); self.list.clear()
        for p in self.paths:
            item=QListWidgetItem(p.name); item.setToolTip(str(p)); self.list.addItem(item)
        self.list.blockSignals(False); self.list.setCurrentRow(0)
    def step(self,d):
        i=self.list.currentRow()+d
        if 0<=i<len(self.paths):self.list.setCurrentRow(i)
    def select_photo(self,i):
        if not 0<=i<len(self.paths):return
        if not self.save_current():
            self.list.blockSignals(True); self.list.setCurrentRow(self.paths.index(self.active_path)); self.list.blockSignals(False); return
        self.active_path=self.paths[i]
        self.clear_adjustments(); self.prev.setEnabled(i>0); self.next.setEnabled(i+1<len(self.paths)); self.count.setText(f'{i+1} / {len(self.paths)}'); self.image=None; self.preview.clear(); self.photo_status=self.paths[i].name; self.update_save_status()
        p=self.paths[i]
        if p in self.cache:self.show_result(p,self.cache[p])
        else:self.preview.setText(_('Loading image …')); self.request(p,10)
        for j in (i+1,i-1):
            if 0<=j<len(self.paths):self.request(self.paths[j],0)
    def request(self,p,priority):
        if p in self.import_pending: return
        if p in self.import_errors:
            if p==self.active_path:self.preview.setText(self.import_errors[p])
            return
        if p in self.pending or p in self.cache or p==self.saving or p in self.jobs:return
        self.pending.add(p); task=Decode(p,self.generation); task.result.ready.connect(self.received); self.pool.start(task,priority)
    def received(self,token,p,data):
        if token!=self.generation:return
        self.pending.discard(p);
        if p==self.saving or p in self.jobs:return
        self.cache[p]=data; self.cache.move_to_end(p)
        while len(self.cache)>3:self.cache.popitem(last=False)
        if not isinstance(data,str) and p in self.paths:
            self.list.item(self.paths.index(p)).setIcon(QIcon(QPixmap.fromImage(data[0]).scaled(64,48,Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation)))
        i=self.list.currentRow()
        if 0<=i<len(self.paths) and self.paths[i]==p:self.show_result(p,data)
    def show_result(self,p,data):
        if isinstance(data,str):self.preview.setText(_('Image could not be loaded:')+' '+data); return
        self.image,w,h,bits,self.source=data; self.reset_button.setEnabled(True);
        for slider in self.sliders.values(): slider.setEnabled(True)
        self.preview.set_image(self.image)
        from photo_edit_jobs import job_path
        if job_path(p).exists():
            self.source=None; self.reset_button.setEnabled(False)
            for slider in self.sliders.values():slider.setEnabled(False)
            self.update_save_status()
        self.retouch_controls()
        self.photo_status=f'{p.name}  |  {w} × {h}  |  {bits} '+_('bit per channel'); self.update_save_status()
    def current_values(self):
        return {k:s.value() for k,s in self.sliders.items()}
    def remember(self):
        v=self.current_values()
        if not self.history or self.history[-1]!=v: self.history.append(v)
        self.undo_button.setEnabled(bool(self.history))
    def set_values(self,values):
        for k,s in self.sliders.items():
            s.blockSignals(True); s.setValue(values.get(k,0)); s.blockSignals(False)
        self.adjust_changed()
    def reset_adjustments(self):
        self.remember(); self.set_values({})
    def undo_adjustment(self):
        if self.history: self.set_values(self.history.pop())
        self.undo_button.setEnabled(bool(self.history))
    def clear_adjustments(self):
        self.timer.stop(); self.adjust_token+=1; self.adjust_wait=False; self.source=None; self.history.clear(); self.strokes.clear(); self.geometry_pending=False; self.preview.set_tool_mode('pan'); self.preview.set_move_modifier(False); self.preview.c_down=False; self.preview.crop_rect=None; self.preview.crop_start=None; self.preview.stroke=None; self.retouch_controls()
        for k,s in self.sliders.items():
            s.blockSignals(True); s.setValue(0); s.blockSignals(False); s.setEnabled(False); self.labels[k].setText('0')
        self.reset_button.setEnabled(False); self.undo_button.setEnabled(False); self.adjust_message=""; self.update_save_status()
    def adjust_changed(self,*args):
        for k,s in self.sliders.items(): self.labels[k].setText(f'{s.value()/100:+.2f} EV' if k=='Exposure' else str(s.value()))
        self.adjust_token+=1
        if self.source is not None: self.timer.start()
    def render_adjustment(self):
        if self.source is None:return
        if self.adjust_busy: self.adjust_wait=True; return
        self.adjust_wait=False; self.adjust_busy=True; self.adjust_message=_('Loading image …'); self.update_save_status()
        task=Adjust(self.source,self.current_values(),self.adjust_token,self.paths[self.list.currentRow()],list(self.strokes)); task.result.ready.connect(self.adjust_received); self.adjust_pool.start(task)
    def adjust_received(self,token,path,data):
        self.adjust_busy=False
        if token==self.adjust_token and self.source is not None:
            if isinstance(data,str): self.adjust_message=data; self.update_save_status()
            else:
                self.image=data
                if path in self.paths:
                    self.list.item(self.paths.index(path)).setIcon(QIcon(QPixmap.fromImage(data).scaled(64,48,Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation)))
                if self.geometry_pending: self.preview.set_image(data); self.geometry_pending=False; self.retouch_controls()
                else: self.preview.image=data; self.preview.update()
                self.photo_status=f'{path.name}  |  {data.width()} × {data.height()}  |  {self.source.dtype.itemsize*8} '+_('bit per channel')
                self.adjust_message=""; self.update_save_status()
        if self.adjust_wait: self.render_adjustment()
    def folder_cover(self):
        if self.image is None or self.source is None or self.adjust_busy or self.timer.isActive():
            QMessageBox.information(self,_('Photos'),_('Wait until image processing is complete.')); return
        from photo_folder_cover import FolderCover
        try: FolderCover(self.image,self.active_path.parent.parent / 'folder.jpg',self).exec()
        except Exception as e: QMessageBox.warning(self,_('Photos'),str(e))
    def fullscreen(self):
        if self.image is None:return
        dialog=QDialog(self); dialog.setWindowTitle(_('Full screen')); layout=QVBoxLayout(dialog); layout.setContentsMargins(0,0,0,0)
        view=ImageView(); layout.addWidget(view); view.set_image(self.image)
        shortcut=QShortcut(QKeySequence('F11'),dialog); shortcut.activated.connect(dialog.accept)
        dialog.showFullScreen(); dialog.exec()


class OriginalCropDialog(QDialog):
    def __init__(self,image,cfg,parent):
        super().__init__(parent); self.setWindowTitle(_('Redevelop from original'))
        self.points=None; self.shape=None; self.settings=dict(cfg)
        layout=QVBoxLayout(self)
        options=QHBoxLayout(); layout.addLayout(options)
        self.auto_crop=QCheckBox(_('Frame detection and cropping'))
        # Keep the existing manual-crop workflow as the default.
        self.auto_crop.setEnabled(cfg['Mode']!='positive')
        self.auto_dust=QCheckBox(_('Automatic dust removal')); self.auto_dust.setChecked(bool(cfg.get('Dust',True)))
        self.sensor_dust=QCheckBox(_('Remove sensor dust'))
        sensor_applicable=cfg['Mode'] in ('positive','slide')
        self.sensor_dust.setChecked(sensor_applicable and bool(cfg.get('SensorDust',True)))
        self.sensor_dust.setEnabled(sensor_applicable)
        for box in (self.auto_crop,self.auto_dust,self.sensor_dust):options.addWidget(box)
        options.addStretch()
        self.crop_hint=QLabel(_('C + mouse: select crop. Drag corners. Enter: apply. Esc: cancel.')+' '+_('No crop selection: keep the full image.')); self.crop_hint.setWordWrap(True); layout.addWidget(self.crop_hint)
        self.view=ImageView(); self.view.set_image(image); self.view.retouch=True; layout.addWidget(self.view,1)
        self.auto_crop.toggled.connect(self.crop_mode_changed)
        row=QHBoxLayout(); layout.addLayout(row)
        cancel=QPushButton(_('Cancel')); cancel.clicked.connect(self.reject); row.addWidget(cancel)
        apply=QPushButton(_('Apply')); apply.clicked.connect(self.confirm); row.addWidget(apply)
        self.resize(1000,750); QApplication.instance().installEventFilter(self)
        self.finished.connect(lambda _:QApplication.instance().removeEventFilter(self))
    def crop_mode_changed(self,automatic):
        self.view.retouch=not automatic
        self.view.c_down=False; self.view.crop_rect=None; self.view.crop_start=None; self.view.corner=None; self.view.edge_drag=None
        self.crop_hint.setEnabled(not automatic); self.view.update()
    def eventFilter(self,obj,event):
        if event.type() in (QEvent.Type.ApplicationDeactivate,QEvent.Type.WindowDeactivate):
            self.view.drag=None; self.view.set_move_modifier(False)
        if self.isVisible() and event.type() in (QEvent.Type.KeyPress,QEvent.Type.KeyRelease):
            if event.key()==Qt.Key.Key_M:
                if not event.isAutoRepeat():self.view.set_move_modifier(event.type()==QEvent.Type.KeyPress)
                return True
            if event.key()==Qt.Key.Key_C:
                if not self.auto_crop.isChecked() and not event.isAutoRepeat(): self.view.c_down=event.type()==QEvent.Type.KeyPress
                return True
            if event.type()==QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Return,Qt.Key.Key_Enter): self.confirm(); return True
            if event.type()==QEvent.Type.KeyPress and event.key()==Qt.Key.Key_Escape and self.view.crop_rect is not None:
                self.view.crop_rect=None; self.view.crop_start=None; self.view.corner=None; self.view.edge_drag=None; self.view.update(); return True
        return super().eventFilter(obj,event)
    def confirm(self):
        from photo_geometry import validate_points
        automatic=self.auto_crop.isEnabled() and self.auto_crop.isChecked()
        points=None if automatic else self.view.crop_rect
        w,h=self.view.image.width(),self.view.image.height()
        if points is not None:
            try: validate_points(points,w,h)
            except ValueError as e: QMessageBox.warning(self,_('Photos'),str(e)); return
        self.settings.update(Crop=automatic,Dust=self.auto_dust.isChecked(),SensorDust=self.sensor_dust.isEnabled() and self.sensor_dust.isChecked())
        self.points=points
        # Automatic cropping can change the dimensions before manual shape
        # validation in the development engine. Only validate the uncropped
        # preview dimensions on the manual/full-frame path.
        self.shape=None if automatic else [h,w]
        self.accept()
