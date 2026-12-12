"""Shared persistent starting directory for local artwork selection."""
from pathlib import Path
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QFileDialog

_KEY = 'postprocess/last_artwork_folder'


def select_artwork_file(parent, title, file_filter):
    settings = QSettings('BuddyTools', 'Media-Buddy-V2')
    saved = settings.value(_KEY, '', type=str)
    folder = Path.home()
    if saved:
        try:
            if Path(saved).is_dir():
                folder = Path(saved)
        except (OSError, ValueError):
            pass
    selected, selected_filter = QFileDialog.getOpenFileName(
        parent, title, str(folder), file_filter)
    if selected:
        settings.setValue(_KEY, str(Path(selected).absolute().parent))
        settings.sync()
    return selected, selected_filter
