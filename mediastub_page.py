from app_paths import DATA_ROOT
from pathlib import Path
from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import QLineEdit, QFileDialog, QGroupBox, QFormLayout, QComboBox, QPlainTextEdit, QMessageBox
from standard_entry_page import SingleFolderEntryPage
from gui_i18n import _
from activity_log import event
from mediastub import create_stub, stub_extensions

CONFIG = DATA_ROOT / 'Media-Buddy.json'


class MediaStubPage(SingleFolderEntryPage):
    def __init__(self):
        self.prefs = QSettings('BuddyTools', 'Media-Buddy-V2')
        folder = QLineEdit(str(self.prefs.value('mediastub/folder', '')))
        super().__init__(_('Create MediaStub'), _('Target folder'), folder, self.browse, self.start, postprocess_layout=True)
        self.folder = folder
        group = QGroupBox(_('MediaStub'))
        form = QFormLayout(group)
        self.filename = QLineEdit()
        self.extension = QComboBox()
        self.title = QLineEdit()
        self.message = QPlainTextEdit()
        self.message.setMinimumHeight(90)
        for label, widget in [(_('File name'), self.filename), (_('File extension'), self.extension), (_('Title'), self.title), (_('Message'), self.message)]:
            form.addRow(label, widget)
        self.add_option_widget(group)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

    def showEvent(self, event_):
        super().showEvent(event_)
        previous = self.extension.currentText() or str(self.prefs.value('mediastub/extension', '.stub'))
        self.extension.clear()
        try:
            self.extension.addItems(stub_extensions(CONFIG))
        except (OSError, ValueError) as exc:
            self.window().set_work_status('phase', _('MediaStub creation failed: {error}').format(error=exc))
        index = self.extension.findText(previous)
        if index >= 0:
            self.extension.setCurrentIndex(index)

    def browse(self):
        path = QFileDialog.getExistingDirectory(self, _('Target folder'), self.folder.text())
        if path:
            self.folder.setText(path)

    def start(self):
        try:
            extension = self.extension.currentText()
            if extension not in stub_extensions(CONFIG):
                raise ValueError('Select a configured stub file extension.')
            path = create_stub(self.folder.text(), self.filename.text(), extension, self.title.text(), self.message.toPlainText())
        except FileExistsError:
            msg = _('File already exists. Nothing was overwritten.')
        except (OSError, ValueError) as exc:
            msg = _('MediaStub creation failed: {error}').format(error=_(str(exc)))
        else:
            self.prefs.setValue('mediastub/folder', self.folder.text())
            self.prefs.setValue('mediastub/extension', extension)
            msg = _('MediaStub created: {filename}').format(filename=path.name)
            self.window().set_work_status('phase', msg)
            event(str(path) + ': ' + msg)
            return
        self.window().set_work_status('phase', msg)
        event(msg, 'ERROR')
        QMessageBox.warning(self, _('Create MediaStub'), msg)
