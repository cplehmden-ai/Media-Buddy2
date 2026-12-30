"""One-click series batch progress; ask only for unresolved destinations."""
import hashlib
import os
from pathlib import Path
import threading

from PySide6.QtCore import QSettings, QThread, QTimer, Signal, Qt
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QFormLayout,
    QLabel, QComboBox, QLineEdit, QPushButton, QCheckBox, QFileDialog,
    QInputDialog, QPlainTextEdit, QProgressBar)

from gui_i18n import _
from log_text import log_message, display_message, exception_message
from activity_log import event as activity_event
from library_transfer_progress import TransferLog, import_wait_started, request_transfer_stop
from library_paths import windows_unc
from series_library_transfer import local_series_path
from series_library_batch import compatible, run_batch


def settings():
    return QSettings('BuddyTools','Media-Buddy-V2')


def mapping_key(cid,target):
    path=target if isinstance(target,str) else target.source_path
    return 'integration/source_mapping/'+hashlib.sha256((cid+'\0'+path).encode()).hexdigest()


def local_root(cid,target):
    value=settings().value(mapping_key(cid,target),'')
    if value:return str(value)
    try:
        if os.name=='nt' and target.source_path.lower().startswith('smb://'):
            return windows_unc(target.source_path)
    except ValueError:pass
    return ''


def select_client(state,parent):
    clients=compatible(state)
    if not clients:
        raise RuntimeError(_('No compatible library client connected. Start your media system and check that its Media-Buddy integration is enabled and up to date.'))
    preferred=settings().value('integration/transfer_client','')
    chosen=next((c for c in clients if c['client_id']==preferred),None)
    if chosen:return chosen['client_id']
    if preferred:
        # Never silently use another database if the chosen adapter is offline.
        raise RuntimeError(_('The configured library client is offline. Start it or select another client in integration settings.'))
    if len(clients)==1:chosen=clients[0]
    else:
        labels=[c['name']+' ('+c['client_id']+')' for c in clients]
        label,ok=QInputDialog.getItem(parent,_('Library client'),
                    _('Choose the client for library transfers.'),labels,0,False)
        if not ok:return None
        chosen=clients[labels.index(label)]
    settings().setValue('integration/transfer_client',chosen['client_id'])
    return chosen['client_id']


class DestinationDialog(QDialog):
    """Only for a new/ambiguous series or the first missing mount mapping."""
    def __init__(self,cid,targets,series,reason,parent=None):
        super().__init__(parent)
        self.cid=cid;self.selection=None
        self.setWindowTitle(_('Select series destination'))
        self.resize(760,300)
        layout=QVBoxLayout(self)
        heading=QLabel(series.name+'\n'+reason);heading.setWordWrap(True)
        heading.setTextFormat(Qt.TextFormat.PlainText);layout.addWidget(heading)
        form=QFormLayout();layout.addLayout(form)
        self.target=QComboBox()
        self.target.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.target.setMinimumContentsLength(25)
        for t in targets:self.target.addItem(t.source_name+' — '+t.kodi_series,t)
        if len(targets)>1:self.target.setCurrentIndex(-1)
        form.addRow(_('Media source / series'),self.target)
        self.root=QLineEdit();self.browse=QPushButton(_('Browse'))
        row=QHBoxLayout();row.addWidget(self.root,1);row.addWidget(self.browse)
        form.addRow(_('Local path to media source'),row)
        self.create=QCheckBox(_('Create series folder if missing (no junctions)'))
        form.addRow('',self.create)
        self.preview=QLabel();self.preview.setWordWrap(True);self.preview.setTextFormat(Qt.TextFormat.PlainText)
        form.addRow(_('Destination'),self.preview)
        layout.addStretch()
        row=QHBoxLayout();row.addStretch()
        self.start=QPushButton(_('Transfer to library'));skip=QPushButton(_('Skip series'))
        row.addWidget(self.start);row.addWidget(skip);layout.addLayout(row)
        self.target.currentIndexChanged.connect(self.select_target)
        self.root.textChanged.connect(self.update_preview)
        self.browse.clicked.connect(self.select_folder)
        self.start.clicked.connect(self.approve);skip.clicked.connect(self.reject)
        self.select_target()

    def select_target(self):
        target=self.target.currentData()
        self.create.setChecked(False)
        self.create.setEnabled(target is not None and not target.existing_series)
        self.root.setEnabled(target is not None);self.browse.setEnabled(target is not None)
        value=local_root(self.cid,target) if target else ''
        if target and not value and '://' not in target.source_path and Path(target.source_path).is_absolute():
            value=target.source_path  # suggestion only; another device may have the same drive letter
        self.root.setText(value)
        self.update_preview()

    def update_preview(self):
        target=self.target.currentData()
        try:value=str(local_series_path(self.root.text().strip(),target)) if target else ''
        except ValueError:value=''
        self.preview.setText(value)
        self.start.setEnabled(bool(value))

    def select_folder(self):
        value=QFileDialog.getExistingDirectory(self,_('Select local media source'),self.root.text())
        if value:self.root.setText(value)

    def approve(self):
        if not self.start.isEnabled():return
        target=self.target.currentData();root=self.root.text().strip()
        settings().setValue(mapping_key(self.cid,target),root)
        self.selection=(target,root,self.create.isChecked())
        self.accept()


class BatchWorker(QThread):
    import_started=Signal()
    progress=Signal(str)
    file_progress=Signal(str,int)
    resolution=Signal(object)
    entry=Signal(str,object,bool)
    completed=Signal(object,object)
    def __init__(self,state,cid,folder,patterns,parent,resources=None):
        super().__init__(parent)
        self.state=state;self.cid=cid;self.folder=folder;self.patterns=patterns
        self.resources=resources;self.waiting_import=threading.Event();self.cancel_import=threading.Event()
    def resolve(self,targets,series,reason):
        request={'targets':targets,'series':series,'reason':display_message(reason),'answer':None,'ready':threading.Event()}
        self.resolution.emit(request)
        request['ready'].wait()
        return request['answer']
    def begin_import(self):
        self.waiting_import.set()
        self.import_started.emit()
    def run(self):
        result=None;error=None
        try:
            result=run_batch(self.state,self.cid,self.folder,self.patterns,
                             lambda target:local_root(self.cid,target),self.resolve,
                             lambda msg:self.progress.emit(display_message(msg)),lambda path,msg,warning:self.entry.emit(str(path),msg,warning),
                             self.isInterruptionRequested,file_progress=lambda msg,pct:self.file_progress.emit(display_message(msg),pct),
                             resources=self.resources,on_import=self.begin_import,cancel_import=self.cancel_import.is_set)
        except Exception as exc:error=exception_message(exc)
        finally:
            if self.resources is not None:self.resources.finish(result,self.progress.emit)
        self.completed.emit(result,error)


class SeriesLibraryDialog(QDialog):
    def __init__(self,api,cid,folder,patterns,parent=None,*,resources=None):
        super().__init__(parent)
        self.worker=None;self.result_message='';self.has_errors=False
        self.setWindowTitle(_('Transfer all episodes to library'))
        self.resize(760,360)
        layout=QVBoxLayout(self)
        self.status=QLabel(_('Preparing episode transfer.'));self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText);layout.addWidget(self.status)
        self.bar=QProgressBar();self.bar.setRange(0,0);layout.addWidget(self.bar)
        self.details=QPlainTextEdit();self.details.setReadOnly(True);layout.addWidget(self.details,1)
        self.transfer_log=TransferLog(self.status,self.bar,self.details,self)
        row=QHBoxLayout();row.addStretch()
        self.close_button=QPushButton(_('Stop after current series'));row.addWidget(self.close_button);layout.addLayout(row)
        self.close_button.clicked.connect(self.reject)
        self.worker=BatchWorker(api.state,cid,folder,patterns,self,resources)
        self.worker.progress.connect(self.report_progress)
        self.worker.file_progress.connect(self.report_file,Qt.ConnectionType.QueuedConnection)
        self.worker.resolution.connect(self.resolve)
        self.worker.entry.connect(self.log_entry)
        self.worker.completed.connect(self.complete)
        self.worker.finished.connect(self.worker_done)
        self.worker.import_started.connect(self.begin_import)
        QTimer.singleShot(0,self.worker.start)

    def begin_import(self):
        import_wait_started(self)

    def report_progress(self,message):
        self.transfer_log.phase(message)
        host=self.parent().window() if self.parent() is not None else None
        if hasattr(host,'set_work_status'):host.set_work_status('phase',message)

    def report_file(self,message,percent):
        text=self.transfer_log.file(message,percent)
        host=self.parent().window() if self.parent() is not None else None
        if hasattr(host,'set_work_status'):host.set_work_status('phase',text)

    def resolve(self,request):
        try:
            if self.worker.isInterruptionRequested():return
            dlg=DestinationDialog(self.worker.cid,request['targets'],request['series'],request['reason'],self)
            dlg.exec()
            request['answer']=dlg.selection
        finally:request['ready'].set()

    def log_entry(self,path,message,warning):
        activity_event(f"Series library transfer: {path} — {message}",'WARN' if warning else 'INFO')
        self.transfer_log.append(Path(path).name+' — '+display_message(message))

    def complete(self,result,error):
        if error:
            message=log_message('Transfer failed. Check source and destination: {error}').format(error=error)
            self.has_errors=True
            activity_event(message,'WARN')
        else:
            message=log_message('Episodes transferred: {moved}; verified: {verified}; replaced: {replaced}; remaining: {remaining}; errors: {errors}.').format(**result)
            self.has_errors=bool(result['errors'] or result['skipped'] or result['stopped'])
            if result.get('import_cancelled'):
                message=message+' '+log_message('Import wait cancelled. Transferred files remain at the destination. The library client may still be importing.')
            activity_event(message,'WARN' if self.has_errors else 'INFO')
        self.result_message=display_message(message)
        self.status.setText(display_message(message))
        self.bar.setRange(0,1);self.bar.setValue(1)
        self.close_button.setText(_('Close'));self.close_button.setEnabled(False)

    def worker_done(self):
        worker=self.worker;self.worker=None
        if worker:worker.deleteLater()
        self.status.setText(self.result_message)
        self.close_button.setText(_('Close'));self.close_button.setEnabled(True)
        host=self.parent().window() if self.parent() is not None else None
        if hasattr(host,'set_work_status'):
            host.set_work_status('done');host.set_work_status('log',self.result_message)
        if not self.has_errors:self.accept()

    def reject(self):
        if self.worker is not None:
            request_transfer_stop(self,_('Stopping after the current series. Already transferred episodes will still be imported.'))
            return
        super().reject()
