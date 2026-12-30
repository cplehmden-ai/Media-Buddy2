"""GUI preflight for library transfers: optional shutdown and client wait."""
from types import SimpleNamespace
import queue
import threading
import time

from PySide6.QtCore import QSettings, QTimer, Qt
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QLabel,QCheckBox,QDialogButtonBox,
    QInputDialog,QPushButton,QProgressBar)

from gui_i18n import _
from log_text import display_message
from library_transfer_resources import TransferResources, CLIENT_WAIT, configured_hint


def _settings():
    return QSettings('BuddyTools','Media-Buddy-V2')


def _ready_clients(state, eligible, media_type):
    # A compatible registration alone is insufficient during adapter startup.
    # Require the adapter's current source snapshot for the relevant library.
    return [c for c in eligible(state) if any(
        lid in c.get('sources',{}) and lib.get('media_type')==media_type
        for lid,lib in c.get('libraries',{}).items())]


def _client_name(state,cid):
    if not cid:
        return _('Media system')
    for client in state.clients_snapshot():
        if client['client_id']==cid:
            return client['name']
    for row in state.source_catalog_snapshot().values():
        if row.get('client_id')==cid:
            return row['client']
    return cid


def _shutdown_choice(parent):
    dlg=QDialog(parent)
    dlg.setWindowTitle(_('Transfer to library'))
    outer=QVBoxLayout(dlg)
    box=QCheckBox(_('Switch off resources started for this transfer after successful import'))
    box.setChecked(False)
    outer.addWidget(box)
    note=QLabel(_('Resources already available before the transfer remain on.'))
    note.setWordWrap(True)
    outer.addWidget(note)
    buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
    buttons.accepted.connect(dlg.accept);buttons.rejected.connect(dlg.reject)
    outer.addWidget(buttons)
    if dlg.exec()!=QDialog.DialogCode.Accepted:
        return None
    return box.isChecked()


class ClientWaitDialog(QDialog):
    def __init__(self,state,eligible,media_type,cid,resources,hint,parent):
        super().__init__(parent)
        self.state=state;self.eligible=eligible;self.media_type=media_type;self.cid=cid
        self.resources=resources;self.hint=hint
        self.cancel=threading.Event();self.preflight_done=threading.Event();self.events=queue.Queue()
        self.error=None;self.clients=[];self.timed_out=False
        self.worker=True  # generic busy marker for the existing transfer telemetry
        self.setWindowTitle(_('Waiting for library client'))
        self.resize(550,180)
        layout=QVBoxLayout(self)
        self.message=QLabel(_('Start or reconnect the media system: {name}').format(name=_client_name(state,cid)))
        self.message.setWordWrap(True);self.message.setTextFormat(Qt.TextFormat.PlainText);layout.addWidget(self.message)
        self.detail=QLabel(_('Waiting for the current media sources.'))
        self.detail.setWordWrap(True);self.detail.setTextFormat(Qt.TextFormat.PlainText);layout.addWidget(self.detail)
        bar=QProgressBar();bar.setRange(0,0);layout.addWidget(bar)
        host=parent.window() if parent is not None else None
        if host is not None and getattr(host,'mqtt_service',None) is not None:
            host._mqtt_transfer=SimpleNamespace(mqtt_dialog=self,mqtt_stage=_('Waiting for library client'),
                                               mqtt_file=False,bar=bar)
        if not hint:
            self.detail.setText(_('The exact resource will be requested after the media source has been identified.'))

        self.button=QPushButton(_('Cancel'));self.button.clicked.connect(self.reject);layout.addWidget(self.button)
        entry=resources.config['sources'].get(hint,{})
        self.deadline=time.monotonic()+max(CLIENT_WAIT,entry.get('timeout',0))
        self.timer=QTimer(self);self.timer.setInterval(200);self.timer.timeout.connect(self.poll)
        if hint:
            def preflight():
                try:resources.prime(hint,self.events.put,self.cancel.is_set)
                except Exception as exc:self.events.put(exc)
                finally:self.preflight_done.set()
            threading.Thread(target=preflight,daemon=True,name='MB-resource-preflight').start()
        else:self.preflight_done.set()
        self.timer.start()

    def reject(self):
        # Wait asynchronously for the short, cancellable prime; it must not
        # acquire a resource after this dialog returns and releases the job.
        self.cancel.set();self.button.setEnabled(False)
        self.detail.setText(_('Cancelling resource wait.'))
        if self.preflight_done.is_set():
            self.timer.stop();self.worker=None;super().reject()

    def closeEvent(self,event):
        if not self.preflight_done.is_set():
            event.ignore();self.reject()
        else:
            super().closeEvent(event)

    def poll(self):
        # The worker posts all messages before marking itself done.
        done=self.preflight_done.is_set()
        while True:
            try:message=self.events.get_nowait()
            except queue.Empty:break
            if isinstance(message,BaseException):
                if not self.cancel.is_set():
                    self.error=message;self.cancel.set()
            elif not self.cancel.is_set():
                self.detail.setText(display_message(message))
        if self.cancel.is_set():
            if done:
                self.timer.stop();self.worker=None;super().reject()
            return
        if time.monotonic()>=self.deadline:
            self.timed_out=True;self.reject();return
        clients=_ready_clients(self.state,self.eligible,self.media_type)
        if self.cid:clients=[c for c in clients if c['client_id']==self.cid]
        if clients and done:
            self.clients=clients;self.timer.stop();self.worker=None;self.accept()


def prepare_transfer(api,parent,eligible,*,media_type='video',source_hint=lambda cid:''):
    """Return a live selected client and a job lease, or None on cancellation.

    Choose shutdown per actual transfer. While the adapter is offline, only
    a uniquely matched explicit destination may be requested early. Never
    infer which storage to turn on merely from a cached list of sources.
    """
    state=api.state
    if (state.status().get('library_scan') or {}).get('state') in ('queued','accepted','started'):
        raise RuntimeError(_('Another database import is already being tracked.'))
    host=parent.window()
    mqtt=getattr(host,'mqtt_service',None)
    resources=TransferResources(mqtt=mqtt)
    keep=False
    try:
        if mqtt is not None and resources.config['groups']:
            shutdown=_shutdown_choice(parent)
            if shutdown is None:return None
            resources.shutdown=shutdown
        preferred=str(_settings().value('integration/transfer_client','') or '')
        clients=_ready_clients(state,eligible,media_type)
        if preferred:clients=[c for c in clients if c['client_id']==preferred]
        if not clients:
            hint=configured_hint(state,preferred,source_hint(preferred)) if preferred else None
            dlg=ClientWaitDialog(state,eligible,media_type,preferred,resources,hint,parent)
            accepted=dlg.exec()==QDialog.DialogCode.Accepted
            if dlg.error is not None:raise dlg.error
            if dlg.timed_out:raise RuntimeError(_('Library client did not become available. Transfer blocked.'))
            if not accepted:return None
            clients=dlg.clients
        if len(clients)==1:client=clients[0]
        else:
            labels=[c['name']+' ('+c['client_id']+')' for c in clients]
            label,ok=QInputDialog.getItem(parent,_('Library client'),
                _('Choose the client for library transfers.'),labels,0,False)
            if not ok:return None
            client=clients[labels.index(label)]
        _settings().setValue('integration/transfer_client',client['client_id'])
        keep=True
        return client,resources
    finally:
        if not keep:resources.finish()
