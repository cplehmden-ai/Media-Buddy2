from pathlib import Path
from collections import Counter
from PySide6.QtCore import QSettings, QThread, Signal, QTimer
from PySide6.QtWidgets import (QWidget, QLineEdit, QFileDialog, QMessageBox, QVBoxLayout, QLabel, QPushButton, QStackedLayout, QHBoxLayout, QComboBox)
from standard_entry_page import SingleFolderEntryPage
from gui_i18n import _
from activity_log import event
from tool_manager import get_tool
from wizard_page import ContrastProgressBar, WizardPage
from metadata_runtime_ui import _style_progress
from system_actions import available_actions



from threading import Event
from quality_test import batch, sources
class RepairWorker(QThread):
    progress=Signal(int,int,str); result=Signal(object); phase_progress=Signal(int)
    def __init__(self,source,parent):
        super().__init__(parent); self.source=source; self.immediate=Event()
    def run(self):
        try:self.result.emit((*batch(self.source,self.progress.emit,self.phase_progress.emit,self.isInterruptionRequested,self.immediate),''))
        except Exception as e:self.result.emit((0,1,self.isInterruptionRequested(),'',str(e)))

class QualityTestPage(QWidget):
    kind = 'QualityTest'
    def __init__(self):
        super().__init__(); self._running=False
        self.prefs=QSettings('BuddyTools','Media-Buddy-V2')
        self.source=QLineEdit(str(self.prefs.value('quality_test/source','')))
        self.stack=QStackedLayout(self); self.stack.setContentsMargins(0,0,0,0)
        self.entry=SingleFolderEntryPage(_('Video quality test'),_('Source folder'),self.source,lambda:self.browse(self.source),self.start)
        self.stack.addWidget(self.entry)
        panel=QWidget(); layout=QVBoxLayout(panel); layout.setContentsMargins(12,8,12,8); layout.setSpacing(5)
        heading=QLabel(_('Video quality test')); heading.setStyleSheet('font-size:19px; font-weight:700; color:#183a5b;'); heading.setMinimumHeight(27); layout.addWidget(heading)
        self.stage=QLabel(); self.stage.setWordWrap(True); self.stage.setStyleSheet('font-size:13px; color:#172e45;'); self.stage.setMinimumHeight(22); layout.addWidget(self.stage)
        label=QLabel(_('Overall progress')); label.setMinimumHeight(17); layout.addWidget(label)
        self.bar=ContrastProgressBar(); _style_progress(self.bar); layout.addWidget(self.bar)
        self.phase_label=QLabel(_('Current file')); self.phase_label.setMinimumHeight(17); layout.addWidget(self.phase_label)
        self.file_bar=ContrastProgressBar(); _style_progress(self.file_bar); layout.addWidget(self.file_bar)
        layout.addSpacing(8)
        self.cancel=QPushButton(_('Cancel after current file')); self.cancel.clicked.connect(self.abort); self.cancel.setMinimumHeight(32)
        self.cancel_now=QPushButton(_('Cancel immediately')); self.cancel_now.clicked.connect(self.abort_now); self.cancel_now.setMinimumHeight(32)
        cancel_row=QHBoxLayout(); cancel_row.setContentsMargins(0,0,0,0); cancel_row.setSpacing(8)
        cancel_row.addWidget(self.cancel,1); cancel_row.addWidget(self.cancel_now,1); layout.addLayout(cancel_row)
        row=QHBoxLayout(); row.addWidget(QLabel(_('After completion:'))); self.end_action=QComboBox(); self.end_action.addItem(_('Do nothing'),'none'); self.end_action.addItem(_('Exit program'),'exit')
        for key,label in [('standby',_('Standby')),('hibernate',_('Hibernate')),('shutdown',_('Shut down PC'))]:
            if key in available_actions(): self.end_action.addItem(label,key)
        row.addWidget(self.end_action,1); row.setContentsMargins(0,4,0,0); row.setSpacing(8); self.end_action.setMinimumHeight(27); layout.addLayout(row)
        self.summary=QLabel(); self.summary.setWordWrap(True); layout.addWidget(self.summary); layout.addStretch(1)
        row=QHBoxLayout(); row.addStretch(1); self.back=QPushButton(_('Back')); self.back.setMinimumWidth(145); self.back.setFixedHeight(38); self.back.clicked.connect(lambda:self.stack.setCurrentIndex(0)); row.addWidget(self.back); layout.addLayout(row); self.stack.addWidget(panel)
    def browse(self,field):
        p=QFileDialog.getExistingDirectory(self,_('Browse …'),field.text())
        if p: field.setText(p)
    def start(self):
        if self._running:return
        try:
            if not self.source.text().strip():raise ValueError(_('No videos found'))
            source=Path(self.source.text()).resolve(strict=True)
            if not source.is_dir() or not sources(source):raise ValueError(_('No videos found'))
        except Exception as exc:
            QMessageBox.warning(self,_('Video quality test'),str(exc)); return
        self.prefs.setValue('quality_test/source',str(source))
        self.host=self.window(); self._running=True; self.back.hide(); self.cancel.show(); self.cancel.setEnabled(True); self.summary.clear(); self.bar.setRange(0,0); self.stage.setText(_('Video quality test')); self.end_action.setCurrentIndex(0); self.stack.setCurrentIndex(1)
        self.worker=RepairWorker(source,self); self.worker.progress.connect(self.update_progress); self.worker.phase_progress.connect(self.update_phase_progress); self.cancel_now.show(); self.cancel_now.setEnabled(True); self.file_bar.setRange(0,0); self.phase_label.setText(_('Current file')); self.worker.result.connect(self.completed); self.worker.finished.connect(self.finished); self.worker.start()
    def abort(self):
        self.worker.requestInterruption(); self.cancel.setEnabled(False)
    def abort_now(self):
        self.worker.immediate.set(); self.worker.requestInterruption(); self.cancel_now.setEnabled(False); self.cancel.setEnabled(False)
    def update_phase_progress(self, value):
        self.file_bar.setRange(0,0 if value<0 else 100); self.file_bar.setValue(max(0,min(100,value)))
    def update_phase(self, phase):
        self.file_bar.setRange(0,0)
        self.phase_label.setText(_(phase))
        if phase=="Output file already exists": self.summary.setText(_(phase))
    def update_progress(self,i,n,path):
        self.bar.setRange(0,n); self.bar.setValue(i)
        if path:
            self.stage.setText(f'{i+1}/{n} | {path}'); self.host.set_work_status('file',path,i+1,n)
    def completed(self,data):
        done,failed,cancelled,report,error=data
        msg=_('Test videos: {done} | Errors: {errors}').format(done=done,errors=failed)
        if cancelled: msg=_('Cancelled')+' | '+msg
        self.summary.setText(msg+'\n'+report+'\n'+error); self.host.set_work_status('done'); event(msg+' | '+report)
        self.pending_action='none' if cancelled or error or failed else self.end_action.currentData()
    def finished(self):
        self._running=False; self.cancel.hide(); self.cancel_now.hide(); self.file_bar.setRange(0,1); self.file_bar.setValue(0 if self.worker.isInterruptionRequested() else 1); self.back.show(); self.worker.deleteLater()
        action=getattr(self,'pending_action','none')
        if action=='exit': QTimer.singleShot(0,self.host.close)
        elif action in ('standby','hibernate','shutdown'): WizardPage._show_power_countdown(self,action)
