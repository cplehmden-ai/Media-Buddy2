from app_paths import DATA_ROOT
from pathlib import Path
from collections import Counter
from PySide6.QtCore import QSettings, QThread, Signal, QTimer
from PySide6.QtWidgets import (QWidget, QLineEdit, QFileDialog, QMessageBox, QVBoxLayout, QLabel, QPushButton, QStackedLayout, QHBoxLayout, QComboBox)
from standard_entry_page import DualFolderEntryPage
from gui_i18n import _
from activity_log import event
from tool_manager import get_tool
from wizard_page import ContrastProgressBar, WizardPage
from metadata_runtime_ui import _style_progress
from system_actions import available_actions
from video_repair_auto import main
from legacy import EXT

class RepairWorker(QThread):
    progress = Signal(int,int,str)
    result = Signal(object)
    phase = Signal(str)
    phase_progress = Signal(int)
    def __init__(self, source, target, ff, fp, parent):
        super().__init__(parent)
        self.immediate=False
        self.args = [str(source),'--output',str(target),'--ffmpeg',ff,'--ffprobe',fp]
    def run(self):
        try:
            results, report = main(self.args, DATA_ROOT / 'Log', self.isInterruptionRequested, self.progress.emit, lambda:self.immediate, self.phase.emit, self.phase_progress.emit)
            self.result.emit((results,str(report),self.isInterruptionRequested(),''))
        except (Exception,SystemExit) as exc:
            self.result.emit(([], '', self.isInterruptionRequested(),str(exc)))

class VideoRepairPage(QWidget):
    kind = 'VideoRepair'
    def __init__(self):
        super().__init__(); self._running=False
        self.prefs=QSettings('BuddyTools','Media-Buddy-V2')
        self.source=QLineEdit(str(self.prefs.value('video_repair/source','')))
        self.target=QLineEdit(str(self.prefs.value('video_repair/target','')))
        self.stack=QStackedLayout(self); self.stack.setContentsMargins(0,0,0,0)
        self.entry=DualFolderEntryPage(_('Repair videos'),_('Source folder'),self.source,lambda:self.browse(self.source),_('Destination folder'),self.target,lambda:self.browse(self.target),self.start)
        self.stack.addWidget(self.entry)
        panel=QWidget(); layout=QVBoxLayout(panel); layout.setContentsMargins(12,8,12,8); layout.setSpacing(5)
        heading=QLabel(_('Repair videos')); heading.setStyleSheet('font-size:19px; font-weight:700; color:#183a5b;'); heading.setMinimumHeight(27); layout.addWidget(heading)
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
            if not self.source.text().strip() or not self.target.text().strip(): raise ValueError(_('Source and destination must be separate, non-overlapping folders.'))
            source=Path(self.source.text()).resolve(strict=True); target=Path(self.target.text()).resolve()
            if not source.is_dir() or source==target or source in target.parents or target in source.parents: raise ValueError(_('Source and destination must be separate, non-overlapping folders.'))
            if not any(p.is_file() and p.suffix.lower() in EXT|{'.divx','.vob'} for p in source.rglob('*')): raise ValueError(_('No videos found'))
            ff,fp=get_tool('ffmpeg'),get_tool('ffprobe'); target.mkdir(parents=True,exist_ok=True)
        except Exception as exc:
            QMessageBox.warning(self,_('Repair videos'),str(exc)); return
        self.prefs.setValue('video_repair/source',str(source)); self.prefs.setValue('video_repair/target',str(target))
        self.host=self.window(); self._running=True; self.back.hide(); self.cancel.show(); self.cancel.setEnabled(True); self.summary.clear(); self.bar.setRange(0,0); self.stage.setText(_('Repair videos')); self.end_action.setCurrentIndex(0); self.stack.setCurrentIndex(1)
        self.worker=RepairWorker(source,target,ff,fp,self); self.worker.progress.connect(self.update_progress); self.worker.phase.connect(self.update_phase); self.worker.phase_progress.connect(self.update_phase_progress); self.cancel_now.show(); self.cancel_now.setEnabled(True); self.file_bar.setRange(0,0); self.phase_label.setText(_('Current file')); self.worker.result.connect(self.completed); self.worker.finished.connect(self.finished); self.worker.start()
    def abort(self):
        self.worker.requestInterruption(); self.cancel.setEnabled(False)
    def abort_now(self):
        self.worker.immediate=True; self.worker.requestInterruption(); self.cancel_now.setEnabled(False); self.cancel.setEnabled(False)
    def update_phase_progress(self, value):
        self.file_bar.setRange(0,100); self.file_bar.setValue(value)
    def update_phase(self, phase):
        self.file_bar.setRange(0,0)
        self.phase_label.setText(_(phase))
        if phase=="Output file already exists": self.summary.setText(_(phase))
    def update_progress(self,i,n,path):
        self.bar.setRange(0,n); self.bar.setValue(i)
        if path:
            self.stage.setText(f'{i+1}/{n} | {Path(path).name}'); self.host.set_work_status('file',Path(path).name,i+1,n)
    def completed(self,data):
        results,report,cancelled,error=data; c=Counter(x['status'] for x in results)
        msg=_('Copied: {copied} | Remuxed: {remuxed} | Repaired: {repaired} | Review: {review} | Skipped: {skipped} | Errors: {errors}').format(copied=c['COPIED_UNCHANGED'],remuxed=c['REMUXED'],repaired=c['REPAIRED_REVIEW'],review=c['PARTIAL_REVIEW'],skipped=c['SKIPPED'],errors=c['FAILED']+bool(error))
        if cancelled: msg=_('Cancelled')+' | '+msg
        self.summary.setText(msg+'\n'+report+'\n'+error); self.host.set_work_status('done'); event(msg+' | '+report)
        self.pending_action='none' if cancelled or error else self.end_action.currentData()
    def finished(self):
        self._running=False; self.cancel.hide(); self.cancel_now.hide(); self.file_bar.setRange(0,1); self.file_bar.setValue(0 if self.worker.isInterruptionRequested() else 1); self.back.show(); self.worker.deleteLater()
        action=getattr(self,'pending_action','none')
        if action=='exit': QTimer.singleShot(0,self.host.close)
        elif action in ('standby','hibernate','shutdown'): WizardPage._show_power_countdown(self,action)
