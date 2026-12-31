"""Optional Windows installer and in-app setup of external tools."""
from __future__ import annotations

import gettext
import sys
import threading
from PySide6.QtCore import QThread, Signal, QTimer
from PySide6.QtWidgets import (QApplication, QDialog, QVBoxLayout, QHBoxLayout,
    QLabel, QCheckBox, QPushButton, QProgressBar, QMessageBox)
from app_paths import APP_ROOT, INSTALL_MARKER
from gui_i18n import load_languages
from tool_install import packages, detected, install, Cancelled


def translator(language=None):
    lang = language or load_languages().get("gui", "en")
    return gettext.translation("tool_setup", str(APP_ROOT / "locale"),
                               languages=[lang], fallback=True).gettext


class Worker(QThread):
    progress = Signal(str, str, int, int)
    result = Signal(object)
    def __init__(self, selection, checking, parent):
        super().__init__(parent)
        self.selection = selection
        self.checking = checking
        self.cancel = threading.Event()

    def run(self):
        results = {}
        for p in self.selection:
            if self.cancel.is_set():
                break
            key = p["id"]
            try:
                if self.checking:
                    results[key] = len(detected(p)) == len(p["executables"])
                else:
                    install(p, lambda state, done, total:
                            self.progress.emit(key, state, done, total),
                            self.cancel)
                    results[key] = True
            except Cancelled:
                break
            except Exception as exc:
                results[key] = str(exc)
        self.result.emit(results)


class ToolDialog(QDialog):
    def __init__(self, parent=None, *, language=None, interactive=False):
        super().__init__(parent)
        self.t = t = translator(language)
        self.interactive = interactive
        self.setWindowTitle(t("Media-Buddy tools"))
        self.setMinimumWidth(530)
        self.items = packages()
        self.rows = {}
        self.worker = None
        self.closing = False
        self.results = {}
        layout = QVBoxLayout(self)
        self.message = QLabel(t("Existing working tools will be reused. Select missing programs to download and install into the Media-Buddy user folder."))
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        for p in self.items:
            box = QCheckBox(p["name"] + " (" + p["version"] + ")")
            box.setEnabled(False)
            box.toggled.connect(self.update_buttons)
            layout.addWidget(box)
            status = QLabel(t("Checking…"))
            status.setWordWrap(True)
            layout.addWidget(status)
            self.rows[p["id"]] = (box, status)
        self.bar = QProgressBar()
        self.bar.setRange(0,0)
        layout.addWidget(self.bar)
        row = QHBoxLayout()
        row.addStretch()
        self.go = QPushButton(t("Install selected tools"))
        self.go.setEnabled(False)
        self.go.clicked.connect(self.start_install)
        row.addWidget(self.go)
        self.stop = QPushButton(t("Skip for now"))
        self.stop.clicked.connect(self.reject)
        row.addWidget(self.stop)
        layout.addLayout(row)
        QTimer.singleShot(0,self.start_check)

    def update_buttons(self):
        if not hasattr(self,"go"):
            return
        busy = self.worker is not None and self.worker.isRunning()
        self.go.setEnabled(not busy and any(b.isEnabled() and b.isChecked() for b,s in self.rows.values()))

    def start_worker(self, selection, checking):
        if self.worker:
            self.worker.deleteLater()
        self.results = {}
        self.checking = checking
        for b,s in self.rows.values():
            b.setEnabled(False)
        self.go.setEnabled(False)
        self.stop.setText(self.t("Cancel"))
        self.bar.setRange(0,0)
        self.worker = Worker(selection, checking, self)
        self.worker.progress.connect(self.progress)
        self.worker.result.connect(self.record)
        self.worker.finished.connect(self.finished)
        self.worker.start()

    def start_check(self):
        self.start_worker(self.items, True)

    def start_install(self):
        selection = [p for p in self.items if self.rows[p["id"]][0].isEnabled()
                     and self.rows[p["id"]][0].isChecked()]
        if selection:
            self.start_worker(selection, False)

    def record(self, results):
        self.results = results

    def finished(self):
        t = self.t
        if self.closing:
            super().reject()
            return
        for key,(box,status) in self.rows.items():
            if key not in self.results:
                # A non-selected missing item stays available.
                box.setEnabled(not getattr(box,"_available",False))
                continue
            result = self.results[key]
            box._available = result is True
            box.setEnabled(result is not True)
            box.setChecked(result is not True)
            if result is True:
                status.setText(t("Available" if self.checking else "Installed successfully"))
            elif result is False:
                status.setText(t("Not available"))
            else:
                status.setText(t("Failed: ") + str(result))
        self.bar.setRange(0,100)
        self.bar.setValue(100 if all(getattr(b,"_available",False) for b,s in self.rows.values()) else 0)
        self.stop.setText(t("Close") if not self.checking else t("Skip for now"))
        self.update_buttons()
        if all(getattr(b,"_available",False) for b,s in self.rows.values()):
            self.message.setText(t("All tools are available."))
            if not self.interactive:
                QTimer.singleShot(500,self.accept)
        elif not self.checking:
            self.message.setText(t("Setup finished. Missing tools can be installed later from Settings → Tools."))

    def progress(self, key, state, done, total):
        words = {"download":"Downloading…", "extract":"Extracting…",
                 "verify":"Verifying…", "ready":"Available"}
        self.rows[key][1].setText(self.t(words[state]))
        if total:
            self.bar.setRange(0,100)
            self.bar.setValue(min(100,int(done*100/total)))
        else:
            self.bar.setRange(0,0)

    def reject(self):
        if self.worker and self.worker.isRunning():
            self.closing = True
            self.worker.cancel.set()
            self.stop.setEnabled(False)
            self.message.setText(self.t("Cancelling. Please wait…"))
        else:
            super().reject()

    def closeEvent(self, event):
        if self.worker and self.worker.isRunning():
            self.reject()
            event.ignore()
        else:
            super().closeEvent(event)


def setup_tools(parent=None, interactive=False, language=None):
    if sys.platform != "win32" or not INSTALL_MARKER.is_file():
        return
    try:
        ToolDialog(parent, language=language, interactive=interactive).exec()
    except Exception as exc:
        QMessageBox.warning(parent, translator(language)("Media-Buddy tools"), str(exc))


if __name__ == "__main__":
    app = QApplication([])
    # Inno passes the selected installer language. In-app setup follows GUI language.
    lang = {"german":"de","english":"en"}.get(sys.argv[1] if len(sys.argv)>1 else "")
    setup_tools(language=lang)
