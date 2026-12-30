"""Shared presentation for series/movie transfer dialogs.

All methods are called on the GUI thread by queued worker signals.
"""
from PySide6.QtGui import QTextCursor
from gui_i18n import _
from mqtt_work_status import transfer_stage


class TransferLog:
    def __init__(self,status,bar,details,dialog=None):
        self.status=status
        self.bar=bar
        self.details=details
        self.active=None
        self.mqtt_dialog=dialog
        self.mqtt_stage=_('Library transfer')
        self.mqtt_file=False
        if dialog is not None and dialog.parent() is not None:
            host=dialog.parent().window()
            if getattr(host, 'mqtt_service', None) is not None:
                host._mqtt_transfer=self

    def append(self,message):
        self.active=None
        self.details.appendPlainText(message)
        self.follow()

    def follow(self):
        scrollbar=self.details.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def phase(self,message):
        self.mqtt_stage=transfer_stage(message, _)
        self.mqtt_file=False
        self.status.setText(message)
        self.bar.setRange(0,0)  # no meaningful byte percentage for this phase
        self.append(message)

    def file(self,message,percent):
        self.mqtt_stage=_('Library transfer')
        self.mqtt_file=True
        percent=max(0,min(100,int(percent)))
        text=f'{message} — {percent}%'
        self.status.setText(text)
        self.bar.setRange(0,100)
        self.bar.setValue(percent)
        # One block per file/phase, not hundreds of lines for a large movie.
        line=' '.join(text.splitlines())
        if self.active==message and percent!=0:
            cursor=self.details.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.End)
            cursor.movePosition(QTextCursor.MoveOperation.StartOfBlock,
                                QTextCursor.MoveMode.KeepAnchor)
            cursor.insertText(line)
            self.details.setTextCursor(cursor)
        else:
            self.details.appendPlainText(line)
        self.active=message if percent<100 else None
        self.follow()
        return text

def import_wait_started(dialog):
    if dialog.worker is None or dialog.worker.cancel_import.is_set():return
    dialog.close_button.setText(_('Cancel import wait'))
    dialog.close_button.setEnabled(True)


def request_transfer_stop(dialog, message):
    dialog.close_button.setEnabled(False)
    if dialog.worker.waiting_import.is_set():
        dialog.worker.cancel_import.set()
        dialog.status.setText(_('Cancelling import wait. Transferred files remain at the destination.'))
    else:
        dialog.worker.requestInterruption()
        dialog.status.setText(message)
