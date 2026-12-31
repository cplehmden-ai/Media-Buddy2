from app_paths import DATA_ROOT
from pathlib import Path
from datetime import datetime
from PySide6.QtCore import QSettings,QThread,Signal
from PySide6.QtWidgets import QWidget,QLineEdit,QFileDialog,QMessageBox,QCheckBox,QLabel,QPushButton,QVBoxLayout,QHBoxLayout,QStackedLayout
from standard_entry_page import SingleFolderEntryPage
from gui_i18n import _
from wizard_page import ContrastProgressBar
from metadata_runtime_ui import _style_progress
from configuration_store import effective
from photo_archive import current
from photo_rename import batch
from activity_log import event
ROOT = DATA_ROOT
class Worker(QThread):
    progress=Signal(int,int,str); result=Signal(object)
    def __init__(self,root,recursive,parent):
        super().__init__(parent); self.root=root; self.recursive=recursive
    def run(self):
        p=ROOT/'Log'/f'photo_rename_{datetime.now():%Y-%m-%d_%H-%M-%S_%f}.log'
        try:
            p.parent.mkdir(exist_ok=True)
            with p.open('x',encoding='utf-8') as f:
                def log(s): f.write(str(s)+'\n'); f.flush()
                r=batch(self.root,effective(ROOT/'Media-Buddy.json').get('PhotoNaming',{}),current(),self.recursive,self.isInterruptionRequested,log,self.progress.emit)
                log(r)
            self.result.emit((*r,str(p)))
        except Exception as e:self.result.emit((0,1,0,str(e)))
class PhotoRenamePage(QWidget):
    def __init__(self):
        super().__init__(); self._running=False; self.prefs=QSettings('BuddyTools','Media-Buddy-V2')
        self.folder=QLineEdit(str(self.prefs.value('photo_rename/folder','')))
        self.stack=QStackedLayout(self); self.stack.setContentsMargins(0,0,0,0)
        self.entry=SingleFolderEntryPage(_('Rename photos'),_('Root folder'),self.folder,self.browse,self.start)
        self.recursive=QCheckBox(_('Include subfolders')); self.recursive.setChecked(True); self.entry.add_option_widget(self.recursive); self.stack.addWidget(self.entry)
        panel=QWidget(); layout=QVBoxLayout(panel); layout.setContentsMargins(12,8,12,8); layout.setSpacing(5)
        title=QLabel(_('Rename photos')); title.setStyleSheet('font-size:19px; font-weight:700; color:#183a5b;'); title.setMinimumHeight(27); layout.addWidget(title)
        self.stage=QLabel(); self.stage.setWordWrap(True); layout.addWidget(self.stage)
        layout.addWidget(QLabel(_('Overall progress'))); self.bar=ContrastProgressBar(); _style_progress(self.bar); layout.addWidget(self.bar)
        self.cancel=QPushButton(_('Cancel')); self.cancel.clicked.connect(self.abort); row=QHBoxLayout(); row.addStretch(1); row.addWidget(self.cancel); layout.addLayout(row)
        self.summary=QLabel(); self.summary.setWordWrap(True); layout.addWidget(self.summary); layout.addStretch(1)
        self.back=QPushButton(_('Back')); self.back.setMinimumWidth(145); self.back.setFixedHeight(38); self.back.clicked.connect(lambda:self.stack.setCurrentIndex(0)); row=QHBoxLayout(); row.addStretch(1); row.addWidget(self.back); layout.addLayout(row); self.stack.addWidget(panel)
    def browse(self):
        p=QFileDialog.getExistingDirectory(self,_('Browse …'),self.folder.text())
        if p:self.folder.setText(p)
    def start(self):
        if self._running:return
        p=Path(self.folder.text())
        if not self.folder.text().strip() or not p.is_dir():return
        self.prefs.setValue('photo_rename/folder',str(p)); self._running=True; self.back.hide(); self.cancel.show(); self.cancel.setEnabled(True); self.summary.clear(); self.bar.setRange(0,0); self.stage.setText(_('Scanning photos …')); self.stack.setCurrentIndex(1)
        self.worker=Worker(p.absolute(),self.recursive.isChecked(),self); self.worker.progress.connect(self.progress); self.worker.result.connect(self.completed); self.worker.finished.connect(self.finished); self.worker.start()
    def abort(self):self.worker.requestInterruption(); self.cancel.setEnabled(False)
    def progress(self,i,n,p):
        self.bar.setRange(0,n); self.bar.setValue(i); self.stage.setText(f'{i}/{n} | {p}'); self.window().set_work_status('phase',self.stage.text())
    def completed(self,r):
        done,errors,folders,log=r; msg=_('Renamed photos: {done} | Folders: {folders} | Errors: {errors}').format(done=done,folders=folders,errors=errors)
        if self.worker.isInterruptionRequested():msg=_('Cancelled')+' | '+msg
        self.summary.setText(msg+'\n'+log); self.window().set_work_status('done'); event(msg+' | '+log)
        if self.bar.maximum()==0:self.bar.setRange(0,1); self.bar.setValue(1)
    def finished(self):self._running=False; self.cancel.hide(); self.back.show(); self.worker.deleteLater()
