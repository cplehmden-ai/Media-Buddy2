from app_paths import DATA_ROOT
from pathlib import Path
from datetime import datetime
from collections import Counter
import threading,time
from PySide6.QtCore import QThread,Signal,Qt,QTimer
from PySide6.QtGui import QImage,QPixmap
from PySide6.QtWidgets import QLabel,QPushButton,QMessageBox,QHBoxLayout,QVBoxLayout,QSizePolicy
from gui_i18n import _
from standard_progress_page import StandardProgressPage
from wizard_page import WizardPage, ContrastProgressBar
from metadata_runtime_ui import _style_progress
from system_actions import available_actions
from photo_scan import scan
from log_manager import debug_logging_enabled, should_log, append_log_line

class BatchThread(QThread):
    update=Signal(object); preview=Signal(object); result=Signal(object)
    def __init__(self,cfg,parent):
        super().__init__(parent); self.cfg=cfg; self.stop=threading.Event(); self.after=threading.Event()
    def run(self):
        ok=bad=already=0; fatal=''; logpath=''; temporary=[]
        try:
            from photo_batch import develop,outputs,fit,proxy8,get_tool,Orientation
            from photo_output_plan import missing_outputs, output_plan, existing_output
            from photo_archive import current, archive
            archive_cfg=current()
            cfg=self.cfg; engine=None; exe=None; initialized=False
            folder=DATA_ROOT / 'Log'; folder.mkdir(parents=True, exist_ok=True)
            logpath=str(folder/f'photo_{datetime.now():%Y-%m-%d_%H-%M-%S_%f}.log')
            debug=debug_logging_enabled()
            with open(logpath,'w',encoding='utf-8') as f:
                def log(s, *, info=False):
                    if info or should_log(s, debug, photo=True):
                        f.write(str(s)+'\n'); f.flush()
                log(f"Start: {cfg['Folder']} | Logging: {'DEBUG' if debug else 'NORMAL'}",info=True)
                from photo_formats import decoder_info
                log(decoder_info())
                photos,skipped,errors=scan(cfg['Folder'],archive_cfg); bad=len(errors)
                for e in errors: log('ERROR: '+str(e),info=True)
                from photo_naming import assign
                from configuration_store import effective
                names=assign(cfg['Folder'],photos,effective(DATA_ROOT / 'Media-Buddy.json').get('PhotoNaming',{}),cfg,log,temporary)
                counts=Counter(p.source.parent for p in photos); done=Counter(); start=time.monotonic()
                for i,p in enumerate(photos):
                    if self.stop.is_set() or self.after.is_set(): break
                    path=p.source; key=path.parent; self.update.emit((str(path),i,len(photos),done[key],counts[key],0)); log(path,info=True)
                    initializing=False
                    try:
                        plan=missing_outputs(path,cfg,log,names.get(path))
                        if not plan:
                            log('SKIPPED: all requested outputs already exist')
                        else:
                            if not initialized:
                                initializing=True
                                from photo_model_manager import model_path
                                exe=get_tool('exiftool')
                                if cfg['Orientation']:
                                    orientation_path=model_path('orientation')
                                    engine=Orientation(orientation_path)
                                    log(f'AI model (orientation): {orientation_path}',info=True)
                                if cfg['Master']: import pyjpegxl
                                if cfg['Dust'] and cfg['Mode'] in ('bw','color'):
                                    from photo_lab.photo_ai_retouch import session
                                    dust_path=model_path('dust')
                                    session(dust_path)
                                    log(f'AI model (dust): {dust_path}',info=True)
                                initialized=True; initializing=False
                            a=develop(path,cfg,engine,log)
                            b=proxy8(fit(a,320,240)); h,w=b.shape[:2]; self.preview.emit(QImage(b.tobytes(),w,h,w*3,QImage.Format.Format_RGB888).copy())
                            outputs(a,path,cfg,exe,self.stop.is_set,log,plan=plan)
                            if self.stop.is_set(): break
                        if archive_cfg["Enabled"]:
                            targets=list(output_plan(path,cfg,names.get(path)))
                            if not targets or not all(existing_output(t) for _,_,t in targets): raise ValueError("Archive blocked: incomplete outputs")
                            # Decode existing outputs before moving irreplaceable originals.
                            for _,_,t in targets:
                                if t.suffix==".jxl":
                                    import pyjpegxl
                                    _,image=pyjpegxl.read_to_numpy(str(t))
                                    if not image.size: raise ValueError("Empty JXL")
                                    del image
                                else:
                                    from PIL import Image
                                    with Image.open(t) as im: im.load()
                                if any(t.samefile(src) for src in (path,*p.companions)): raise ValueError("Output identical to original")
                            if self.stop.is_set(): break
                            archive(p,archive_cfg,log)
                        if plan:
                            ok+=1
                            log(f"Processed: {path}")
                        else: already+=1
                    except Exception as e:
                        if initializing: raise
                        bad+=1; log('ERROR: '+str(e))
                    done[key]+=1; self.update.emit((str(path),i+1,len(photos),done[key],counts[key],(time.monotonic()-start)/(i+1)*(len(photos)-i-1)))
                log(f'Processed: {ok}; skipped: {already}; errors: {bad}; cancelled: {self.stop.is_set() or self.after.is_set()}')
        except Exception as e: fatal=str(e)
        if not fatal:
            try:
                from photo_naming import cleanup
                cleanup(temporary)
            except Exception as e: fatal=str(e)
        if fatal and logpath:
            try: append_log_line(logpath,'ERROR: '+fatal)
            except OSError: pass
        self.result.emit((ok,already,bad,fatal,logpath,self.stop.is_set() or self.after.is_set()))

class PhotoRunPage(StandardProgressPage):
    kind='Photos'
    def __init__(self,entry,cfg):
        labels={'none':_('No action'),'exit':_('Exit program'),'standby':_('Standby'),'hibernate':_('Hibernate'),'shutdown':_('Shut down')}
        labels['postprocess']=_('Open post-processing')
        actions=available_actions()
        actions.insert(1,'postprocess')
        super().__init__(_('Photo processing'),[(k,labels[k]) for k in actions],entry)
        self.entry=entry; self.stage.setText(_('Analyzing photos …'))
        layout=self.layout(); layout.itemAt(2).widget().setText(_('Folder progress')); layout.itemAt(4).widget().setText(_('Overall progress'))
        old=self.current_progress; self.current_progress=ContrastProgressBar(); _style_progress(self.current_progress)
        layout.replaceWidget(old,self.current_progress); old.hide(); old.deleteLater()
        self.current_progress.setRange(0,100)
        stops=layout.takeAt(6).layout(); actions=layout.takeAt(6).layout(); layout.takeAt(6)
        lower=QHBoxLayout(); layout.addLayout(lower,1)
        self.picture=QLabel(); self.picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.picture.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Ignored)
        self.picture.setMinimumSize(1,1); lower.addWidget(self.picture,2)
        right=QVBoxLayout(); lower.addLayout(right,1); right.addLayout(actions); right.addStretch(1)
        right.addLayout(stops)
        self.stop_btn.setText(_('Cancel after current file')); self.back=QPushButton(_('Back')); self.back.hide(); right.addWidget(self.back)
        self._image=None
        self.back.clicked.connect(self.return_to_setup)
        self.thread=BatchThread(cfg,self); self.thread.update.connect(self.on_update); self.thread.preview.connect(self.show_preview); self.thread.result.connect(self.on_done)
        self.stop_btn.clicked.connect(lambda:self.cancel(False)); self.stop_now_btn.clicked.connect(lambda:self.cancel(True)); self.thread.start()
    def show_preview(self,im):
        self._image=im; self.resize_preview()
    def resize_preview(self):
        if self._image is not None:
            self.picture.setPixmap(QPixmap.fromImage(self._image).scaled(self.picture.size(),Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation))
    def resizeEvent(self,event):
        super().resizeEvent(event)
        if hasattr(self,"_image"): self.resize_preview()
    def cancel(self,now):
        if QMessageBox.question(self,_('Photo processing'),_('Cancel processing?'))==QMessageBox.StandardButton.Yes:
            (self.thread.stop if now else self.thread.after).set(); self.stop_btn.setEnabled(False); self.stop_now_btn.setEnabled(False)
    def on_update(self,data):
        path,i,n,j,m,eta=data; self.stage.setText(path); self.progress.setRange(0,m); self.progress.setValue(j); self.current_progress.setRange(0,n); self.current_progress.setValue(i)
        win=self.window()
        if hasattr(win,'set_work_status'): win.set_work_status('photo',Path(path).name,min(i+1,n),n)
    def on_done(self,data):
        ok,already,bad,fatal,log,cancel=data
        self.stop_btn.hide(); self.stop_now_btn.hide(); self.back.show()
        win=self.window()
        if hasattr(win,'set_work_status'): win.set_work_status('done')
        controller=getattr(self.entry,"_global_controller",None)
        if controller is not None:
            controller.after_thread(self.thread,lambda:controller.completed(self.entry,cancel,fatal,bad))
            return
        action=self.end_action.currentData()
        box=QMessageBox(self)
        box.setWindowTitle(_('Photo processing'))
        box.setText(_('Processed: {ok} | Skipped: {skipped} | Errors: {bad}').format(ok=ok,skipped=already,bad=bad)+'\n'+(fatal+'\n' if fatal else '')+log)
        box.setIcon(QMessageBox.Icon.Warning if bad or fatal or cancel else QMessageBox.Icon.Information)
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        # Recoverable per-photo errors must not block unattended end actions.
        if not (fatal or cancel):
            timer=QTimer(box); timer.setSingleShot(True); timer.timeout.connect(box.accept); timer.start(8000)
            if action=='exit': box.finished.connect(lambda _:win.close())
            elif action=='postprocess':
                folder=self.thread.cfg['Folder']
                box.finished.connect(lambda _, folder=folder: self.open_postprocess(win,folder))
            elif action in ('standby','hibernate','shutdown'): box.finished.connect(lambda _:WizardPage._show_power_countdown(self,action))
        box.open()
    def open_postprocess(self,win,folder):
        if not hasattr(win,'open_photo_postprocess_for_folder'):
            QMessageBox.warning(self,_('Post-processing'),_('Unavailable'))
            return
        # result is emitted last in BatchThread.run; finish before unlocking navigation.
        self.thread.wait()
        self.entry.restore_setup()
        win.open_photo_postprocess_for_folder(folder)
    def return_to_setup(self):
        if self.thread.isRunning(): return
        self.entry.restore_setup()
