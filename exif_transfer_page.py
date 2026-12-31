from app_paths import DATA_ROOT
from pathlib import Path
from datetime import datetime
from PySide6.QtCore import QSettings,QThread,Signal,Qt
from PySide6.QtWidgets import QLineEdit,QFileDialog,QMessageBox,QWidget,QVBoxLayout,QLabel,QPushButton,QStackedLayout,QHBoxLayout
from standard_entry_page import DualFolderEntryPage
from gui_i18n import _
from activity_log import event
from tool_manager import get_tool
from wizard_page import ContrastProgressBar
from exif_transfer import roots,batch

class Worker(QThread):
    progress=Signal(int,int,str)
    result=Signal(object)
    def __init__(self,exe,source,target,parent):
        super().__init__(parent); self.exe=exe; self.source=source; self.target=target
    def run(self):
        log=DATA_ROOT / 'Log'/f'exif_transfer_{datetime.now():%Y-%m-%d_%H-%M-%S_%f}.log'
        try:
            log.parent.mkdir(exist_ok=True)
            with log.open('x',encoding='utf-8') as out:
                def report(msg): out.write(str(msg)+'\n'); out.flush()
                report(f'Start: {self.source} -> {self.target}')
                result=batch(self.exe,self.source,self.target,self.isInterruptionRequested,report,self.progress.emit)
                report(f'End: transferred, missing, ambiguous, errors, cancelled = {result}')
            self.result.emit((*result,str(log)))
        except Exception as exc:
            self.result.emit((0,0,0,1,self.isInterruptionRequested(),str(exc)))

class ExifTransferPage(QWidget):
    def __init__(self):
        super().__init__(); self._running=False
        self.prefs=QSettings('BuddyTools','Media-Buddy-V2')
        self.source=QLineEdit(str(self.prefs.value('exif_transfer/source','')))
        self.target=QLineEdit(str(self.prefs.value('exif_transfer/target','')))
        self.stack=QStackedLayout(self); self.stack.setContentsMargins(0,0,0,0)
        self.entry=DualFolderEntryPage(_('Transfer EXIF data'),_('Source folder'),self.source,lambda:self.browse(self.source),_('Destination folder'),self.target,lambda:self.browse(self.target),self.start)
        self.stack.addWidget(self.entry)
        panel=QWidget(); layout=QVBoxLayout(panel); layout.setContentsMargins(12,8,12,8); layout.setSpacing(5)
        heading=QLabel(_('Transfer EXIF data')); heading.setObjectName('wizardTitle'); layout.addWidget(heading)
        self.stage=QLabel(); self.stage.setWordWrap(True); layout.addWidget(self.stage)
        layout.addWidget(QLabel(_('Overall progress'))); self.bar=ContrastProgressBar(); self.bar.setFixedHeight(27); layout.addWidget(self.bar)
        self.cancel=QPushButton(_('Cancel after current file')); self.cancel.clicked.connect(self.abort); layout.addWidget(self.cancel)
        self.summary=QLabel(); self.summary.setWordWrap(True); layout.addWidget(self.summary); layout.addStretch(1)
        row=QHBoxLayout(); row.addStretch(1); self.back=QPushButton(_('Back')); self.back.setMinimumWidth(145); self.back.setFixedHeight(38); self.back.clicked.connect(lambda:self.stack.setCurrentIndex(0)); row.addWidget(self.back); layout.addLayout(row)
        self.stack.addWidget(panel)
    def browse(self,field):
        p=QFileDialog.getExistingDirectory(self,_('Browse …'),field.text())
        if p: field.setText(p)
    def start(self):
        if self._running:return
        try:
            if not self.source.text().strip() or not self.target.text().strip(): raise ValueError('Source and destination must be separate, non-overlapping folders.')
            source,target=roots(self.source.text(),self.target.text()); exe=get_tool('exiftool')
        except Exception as exc:
            QMessageBox.warning(self,_('Transfer EXIF data'),_(str(exc))); return
        self.prefs.setValue('exif_transfer/source',str(source)); self.prefs.setValue('exif_transfer/target',str(target))
        self.host=self.window(); self._running=True; self.back.hide(); self.cancel.show(); self.cancel.setEnabled(True); self.summary.clear(); self.bar.setRange(0,0); self.stage.setText(_('Scanning photos …')); self.stack.setCurrentIndex(1)
        self.host.set_work_status('phase',_('Scanning photos …'))
        self.worker=Worker(exe,source,target,self); self.worker.progress.connect(self.update_progress); self.worker.result.connect(self.completed); self.worker.finished.connect(self.finished); self.worker.start()
    def abort(self):
        self.worker.requestInterruption(); self.cancel.setEnabled(False)
    def update_progress(self,i,n,path):
        self.bar.setRange(0,n); self.bar.setValue(i); msg=f'{i}/{n} | {Path(path).name}'; self.stage.setText(msg); self.host.set_work_status('phase',msg)
    def completed(self,data):
        done,missing,ambiguous,errors,cancelled,log=data
        msg=_('Transferred: {done} | No match: {missing} | Ambiguous: {ambiguous} | Errors: {errors}').format(done=done,missing=missing,ambiguous=ambiguous,errors=errors)
        if cancelled: msg=_('Cancelled')+' | '+msg
        if self.bar.maximum()==0: self.bar.setRange(0,1); self.bar.setValue(0 if cancelled or errors else 1)
        self.summary.setText(msg+'\n'+log); self.host.set_work_status('phase',msg); event(msg+' | '+log)
    def finished(self):
        self._running=False; self.cancel.hide(); self.back.show(); self.worker.deleteLater()
