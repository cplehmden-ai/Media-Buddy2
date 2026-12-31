from app_paths import DATA_ROOT
from pathlib import Path
from datetime import datetime
from PySide6.QtCore import QSettings, QThread, Signal, Qt
from PySide6.QtWidgets import QLineEdit, QFileDialog, QGroupBox, QVBoxLayout, QRadioButton, QMessageBox
from standard_entry_page import SingleFolderEntryPage
from gui_i18n import _
from linked_media_walk import linked_files
from split_multi_episode_nfo import process_nfo
from activity_log import event

class ConverterThread(QThread):
    result = Signal(int, int, int, str)
    def __init__(self, folder, keep, parent=None):
        super().__init__(parent)
        self.folder, self.keep = folder, keep
    def run(self):
        done = skipped = errors = 0
        log = DATA_ROOT / 'Log' / f'multi_nfo_{datetime.now():%Y-%m-%d_%H-%M-%S_%f}.log'
        try:
            log.parent.mkdir(parents=True, exist_ok=True)
            with log.open('x', encoding='utf-8') as out:
                def report(exc):
                    nonlocal errors
                    errors += 1
                    out.write(f'ERROR {exc}\n')
                out.write(f'Start: {datetime.now()} | {self.folder} | keep={self.keep}\n')
                for path in linked_files(self.folder, unique=True, on_error=report):
                    if path.suffix.lower() != '.nfo': continue
                    try:
                        changed, msg = process_nfo(path, keep_original=self.keep)
                        out.write(msg+'\n')
                        if msg.startswith(('ERROR','SKIP')): errors += 1
                        elif changed: done += 1
                        else: skipped += 1
                    except Exception as exc: report(exc)
                out.write(f'End: {datetime.now()} | {done} converted, {skipped} skipped, {errors} errors\n')
        except Exception as exc:
            errors += 1
            self.result.emit(done, skipped, errors, str(exc)); return
        self.result.emit(done, skipped, errors, str(log))

class MultiEpisodePage(SingleFolderEntryPage):
    def __init__(self):
        self.prefs = QSettings('BuddyTools','Media-Buddy-V2')
        folder = QLineEdit(str(self.prefs.value('multi_converter/folder','')))
        super().__init__(_('Convert multi-episode NFOs'), _('Source folder'), folder, self.browse, self.start, postprocess_layout=True)
        self.folder = folder
        self._running = False
        group = QGroupBox(_('Conversion settings')); layout = QVBoxLayout(group)
        self.keep = QRadioButton(_('Keep old and new NFO files'))
        self.delete = QRadioButton(_('Delete old NFO files after successful conversion'))
        keep = self.prefs.value('multi_converter/keep', True, type=bool)
        self.keep.setChecked(keep); self.delete.setChecked(not keep)
        layout.addWidget(self.keep); layout.addWidget(self.delete); self.add_option_widget(group)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    def browse(self):
        if self._running: return
        path = QFileDialog.getExistingDirectory(self, _('Source folder'), self.folder.text())
        if path: self.folder.setText(path)
    def start(self):
        if self._running: return
        folder = Path(self.folder.text()).expanduser()
        if not self.folder.text().strip() or not folder.is_dir():
            QMessageBox.warning(self, _('Convert multi-episode NFOs'), _('Select a valid source folder')); return
        keep = self.keep.isChecked()
        if not keep and QMessageBox.question(self, _('Convert multi-episode NFOs'), _('Delete old multi-episode NFOs and their thumbnails after successful conversion?')) != QMessageBox.StandardButton.Yes: return
        self.prefs.setValue('multi_converter/folder', str(folder)); self.prefs.setValue('multi_converter/keep', keep)
        self._running = True; self.start_button.setEnabled(False); self.folder.setEnabled(False); self.keep.setEnabled(False); self.delete.setEnabled(False)
        self.host = self.window(); self.host.set_work_status('phase', _('Converting multi-episode NFOs …'))
        self.worker = ConverterThread(folder, keep, self); self.worker.result.connect(self.completed); self.worker.finished.connect(self.finished); self.worker.start()
    def completed(self, done, skipped, errors, log):
        msg = _('Converted: {done} | Skipped: {skipped} | Errors: {errors}').format(done=done, skipped=skipped, errors=errors)
        self.host.set_work_status('phase', msg); event(f'Multi-episode NFO conversion: converted={done}; skipped={skipped}; errors={errors} | {log}')
        QMessageBox.information(self, _('Convert multi-episode NFOs'), msg+'\n'+log)
    def finished(self):
        self._running = False; self.start_button.setEnabled(True); self.folder.setEnabled(True); self.keep.setEnabled(True); self.delete.setEnabled(True)
