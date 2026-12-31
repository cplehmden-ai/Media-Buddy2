"""Non-blocking first-start setup for the two PhotoLab models."""
from __future__ import annotations

import gettext
from pathlib import Path
import threading
from PySide6.QtCore import QThread, Signal, QTimer, Qt
from PySide6.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QProgressBar, QMessageBox
from gui_i18n import load_languages
from photo_model_manager import models, status, ensure_model, Cancelled, data_dir

ROOT = Path(__file__).resolve().parent
LABELS = {"orientation": "Image orientation", "dust": "Film dust removal"}


def translator():
    lang = load_languages().get("gui", "en")
    return gettext.translation("photo_models", str(ROOT / "locale"),
                               languages=[lang], fallback=True).gettext


class SetupWorker(QThread):
    progress = Signal(str, str, int, int)
    completed = Signal(object)
    def __init__(self, parent):
        super().__init__(parent)
        self.cancel = threading.Event()

    def run(self):
        errors = []
        for name in models():
            if self.cancel.is_set():
                break
            try:
                ensure_model(name, lambda state, done, total:
                             self.progress.emit(name, state, done, total), self.cancel)
            except Cancelled:
                break
            except Exception as exc:
                errors.append((name,str(exc)))
                self.progress.emit(name, "error", 0, 1)
        self.completed.emit(errors)


class ModelSetupDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._ = translator()
        t = self._
        self.setWindowTitle(t("PhotoLab model setup"))
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        self.message = QLabel(t("Preparing PhotoLab models. Existing verified files will be reused."))
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.bars = {}
        for name in models():
            label = QLabel(t(LABELS[name]))
            layout.addWidget(label)
            bar = QProgressBar()
            bar.setRange(0,100)
            bar.setFormat(t("Waiting"))
            layout.addWidget(bar)
            self.bars[name] = bar
        buttons = QHBoxLayout()
        self.retry = QPushButton(t("Retry"))
        self.retry.setEnabled(False)
        self.retry.clicked.connect(self.start)
        self.close_button = QPushButton(t("Skip for now"))
        self.close_button.clicked.connect(self.cancel_or_close)
        buttons.addStretch(1)
        buttons.addWidget(self.retry)
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)
        self.worker = None
        self.errors = []
        self.pending_close = False
        QTimer.singleShot(0,self.start)

    def start(self):
        if self.worker and self.worker.isRunning():
            return
        if self.worker:
            self.worker.deleteLater()
        self.errors = []
        self.pending_close = False
        self.retry.setEnabled(False)
        self.close_button.setEnabled(True)
        self.close_button.setText(self._("Skip for now"))
        self.message.setText(self._("Preparing PhotoLab models. Existing verified files will be reused."))
        self.worker = SetupWorker(self)
        self.worker.progress.connect(self.update_progress)
        self.worker.completed.connect(self.record_errors)
        self.worker.finished.connect(self.finished_setup)
        self.worker.start()

    def update_progress(self, name, state, done, total):
        bar = self.bars[name]
        t = self._
        bar.setRange(0,100)
        bar.setValue(int(100*done/max(1,total)))
        states = {"copy": "Importing existing model: %p%", "download": "Downloading: %p%",
                  "verify": "Verifying SHA-256", "ready": "Ready", "error": "Failed"}
        bar.setFormat(t(states[state]))
        if state == "verify":
            bar.setRange(0,0)

    def record_errors(self, errors):
        self.errors = errors

    def finished_setup(self):
        if self.pending_close:
            self.accept()
            return
        if not self.errors:
            self.accept()
            return
        details = "\n".join(f"{self._(LABELS[name])}: {error}" for name,error in self.errors)
        self.message.setText(self._("Some models could not be installed. Retry or continue without the missing models.") + "\n\n" + details)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.retry.setEnabled(True)
        self.close_button.setText(self._("Continue"))
        self.close_button.setEnabled(True)

    def cancel_or_close(self):
        if self.worker and self.worker.isRunning():
            self.pending_close = True
            self.worker.cancel.set()
            self.close_button.setEnabled(False)
            self.message.setText(self._("Stopping model setup…"))
        else:
            self.accept()

    def reject(self):
        self.cancel_or_close()

    def closeEvent(self,event):
        if self.worker and self.worker.isRunning():
            event.ignore()
            self.cancel_or_close()
        else:
            super().closeEvent(event)


def setup_photo_models(parent=None, interactive=False):
    if all(status().values()):
        if interactive:
            t = translator()
            QMessageBox.information(parent, t("PhotoLab model setup"),
                                    t("All models are installed and verified.") + "\n\n" + str(data_dir()))
        return
    ModelSetupDialog(parent).exec()
