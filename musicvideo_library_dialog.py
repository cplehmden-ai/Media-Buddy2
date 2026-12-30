"""One-button music video batch transfer, with the established progress dialog."""
from pathlib import Path
import threading
from PySide6.QtCore import QThread, Signal, Qt, QTimer
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QHBoxLayout,QLabel,QProgressBar,
    QPlainTextEdit,QPushButton,QInputDialog,QFileDialog,QMessageBox)
from gui_i18n import _
from log_text import log_message, display_message, exception_message
from activity_log import event as activity_event
from library_transfer_progress import TransferLog, import_wait_started, request_transfer_stop
from library_paths import same_path
from series_library_dialog import settings, mapping_key
from musicvideo_library_transfer import run_batch, compatible, automatic_root, validate_destination, native_overlap
from movie_library_dialog import choose_client as select_client

def choose_client(state,parent):
    return select_client(state,parent,eligible=compatible)

class MusicvideoWorker(QThread):
    import_started=Signal()
    progress=Signal(str);file_progress=Signal(str,int);resolution=Signal(object);entry=Signal(str,object,bool);completed=Signal(object,object)
    def __init__(self,state,cid,working,entries,patterns,local_client,parent,resources=None):
        super().__init__(parent)
        self.state=state;self.cid=cid;self.working=working;self.entries=entries;self.patterns=patterns;self.local_client=local_client
        self.resources=resources;self.waiting_import=threading.Event();self.cancel_import=threading.Event()
    def resolve(self,choices,inferred):
        request={'choices':choices,'inferred':inferred,'answer':None,'ready':threading.Event()}
        self.resolution.emit(request);request['ready'].wait();return request['answer']
    def resolve_root(self,target):
        request={'root_target':target,'answer':None,'ready':threading.Event()}
        self.resolution.emit(request);request['ready'].wait();return request['answer']
    def destination_ready(self,target,root):
        key=mapping_key(self.cid,target)
        stored=str(settings().value(key,'') or '')
        if not stored or native_overlap(stored,self.working):
            if str(root)!=automatic_root(target.source_path,self.local_client):
                settings().setValue(key,str(root))
            elif stored:
                settings().remove(key)
        settings().setValue('integration/musicvideo_source/'+self.cid,target.source_path)
        activity_event(f'Music video library source: {target.source_path} — destination: {root}','INFO')
    def begin_import(self):
        self.waiting_import.set()
        self.import_started.emit()
    def run(self):
        result=None;error=None
        try:
            result=run_batch(self.state,self.cid,self.working,self.entries,self.patterns,self.resolve,
                lambda msg:self.progress.emit(display_message(msg)),
                lambda path,msg,warning:self.entry.emit(str(path),msg,warning),self.isInterruptionRequested,
                file_progress=lambda msg,pct:self.file_progress.emit(display_message(msg),pct),local_client=self.local_client,resources=self.resources,on_import=self.begin_import,
                cancel_import=self.cancel_import.is_set,destination_ready=self.destination_ready,resolve_root=self.resolve_root)
        except Exception as exc:error=exception_message(exc)
        finally:
            if self.resources is not None:self.resources.finish(result,self.progress.emit)
        self.completed.emit(result,error)

class MusicvideoLibraryDialog(QDialog):
    def __init__(self,api,cid,working,entries,patterns,parent=None,*,resources=None):
        super().__init__(parent);self.cid=cid;self.working=working;self.result_message='';self.has_errors=False
        self.local_client=api.state.client_is_local(cid,api.address[0])
        self.setWindowTitle(_('Transfer all music videos to library'));self.resize(760,360)
        layout=QVBoxLayout(self)
        self.status=QLabel(_('Looking up music video sources.'));self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText);layout.addWidget(self.status)
        self.bar=QProgressBar();self.bar.setRange(0,0);layout.addWidget(self.bar)
        self.details=QPlainTextEdit();self.details.setReadOnly(True);layout.addWidget(self.details,1)
        self.transfer_log=TransferLog(self.status,self.bar,self.details,self)
        row=QHBoxLayout();row.addStretch();self.close_button=QPushButton(_('Stop after current music video'))
        row.addWidget(self.close_button);layout.addLayout(row);self.close_button.clicked.connect(self.reject)
        self.worker=MusicvideoWorker(api.state,cid,working,entries,patterns,self.local_client,self,resources)
        self.worker.progress.connect(self.report);self.worker.file_progress.connect(self.report_file,Qt.ConnectionType.QueuedConnection)
        self.worker.resolution.connect(self.resolve);self.worker.entry.connect(self.entry)
        self.worker.completed.connect(self.complete);self.worker.finished.connect(self.worker_done)
        self.worker.import_started.connect(self.begin_import)
        QTimer.singleShot(0,self.worker.start)

    def begin_import(self):
        import_wait_started(self)
    def report(self,message):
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
            if 'root_target' in request:
                selected=request['root_target']
                root=QFileDialog.getExistingDirectory(self,_('Select the library destination folder')+' — '+selected.source_path)
                request['answer']=root or None
                return
            choices=request['choices'];inferred=request['inferred']
            preference='integration/musicvideo_source/'+self.cid
            remembered=str(settings().value(preference,'') or '')
            selected=None
            if inferred and len(choices)==1:selected=choices[0]
            elif not inferred:
                matches=[t for t in choices if same_path(t.source_path,remembered)]
                if len(matches)==1:selected=matches[0]
            if selected is None:
                labels=[f'{t.source_name} — {t.source_path}' for t in choices]
                prompt=(_('Choose the music video media source.') if inferred else
                    _('No music video source could be identified from the library. Choose the configured music video source.'))
                label,ok=QInputDialog.getItem(self,_('Music video media source'),prompt,labels,0,False)
                if not ok:return
                selected=choices[labels.index(label)]
            key=mapping_key(self.cid,selected)
            stored=str(settings().value(key,'') or '')
            # Test 286 could store an inappropriate mapping when the user selected
            # the working folder. Ignore it and never use it as a destination.
            if stored and native_overlap(stored,self.working):
                stored=''
            root=stored or automatic_root(selected.source_path,self.local_client)
            # Destination checks run in the worker after the resource wait.
            request['answer']=(selected,root)
        finally:request['ready'].set()
    def entry(self,path,message,warning):
        activity_event(f'Music video library transfer: {path} — {message}','WARN' if warning else 'INFO')
        self.transfer_log.append(Path(path).name+' — '+display_message(message))
    def complete(self,result,error):
        if error:
            message=log_message('Transfer failed. Check source and destination: {error}').format(error=error)
            self.has_errors=True
        else:
            message=log_message('Music videos transferred: {moved}; verified: {verified}; replaced: {replaced}; remaining: {remaining}; errors: {errors}.').format(**result)
            self.has_errors=bool(result['errors'] or result['skipped'] or result['stopped'])
        if result and result.get('import_cancelled'):
            message=message+' '+log_message('Import wait cancelled. Transferred files remain at the destination. The library client may still be importing.')
        activity_event(message,'WARN' if self.has_errors else 'INFO')
        self.result_message=display_message(message);self.status.setText(self.result_message);self.bar.setRange(0,1);self.bar.setValue(1)
        self.close_button.setText(_('Close'));self.close_button.setEnabled(False)
    def worker_done(self):
        worker=self.worker;self.worker=None
        if worker:worker.deleteLater()
        self.status.setText(self.result_message);self.close_button.setText(_('Close'));self.close_button.setEnabled(True)
        host=self.parent().window() if self.parent() is not None else None
        if hasattr(host,'set_work_status'):host.set_work_status('done');host.set_work_status('log',self.result_message)
        if not self.has_errors:self.accept()
    def reject(self):
        if self.worker is not None:
            request_transfer_stop(self,_('Stopping after the current music video. Already transferred music videos will still be imported.'))
            return
        super().reject()
