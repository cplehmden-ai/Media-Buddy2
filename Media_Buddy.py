"""Media-Buddy V2 – Test 122a: eigenständiges GUI-Grundgerüst (PySide6)."""
from __future__ import annotations

from app_paths import DATA_ROOT, ensure_data_directories
import sys
import os
import json
import time
from datetime import datetime
from pathlib import Path
from wizard_page import WizardPage, RecodePage, RemuxPage, AudioNormalizePage, AppendPage
from other_video_page import OtherVideoPage
from music_recode_page import MusicRecodePage
from music_scraper_page import MusicScraperPage
from metadata_page import MetadataPage
from series_postprocess import SeriesPostprocess
from movie_postprocess import MoviePostprocess
from musicvideo_postprocess import MusicvideoPostprocess
from music_track_postprocess import MusicTrackPostprocess
from other_video_postprocess import OtherVideoPostprocess
from video_test_page import VideoTestPage
from global_settings_page import GlobalSettingsPage
from gui_i18n import _, save_languages, load_languages, available_gui_languages, navigation_label, stage_label, english_navigation_label, install_qt_translation
from configuration_bootstrap import ensure_configuration
from batch_settings import SettingsError
from configuration_store import load_raw, update_values, ConfigurationError
from log_manager import debug_logging_enabled
from activity_log import event as activity_event
from version import FILE_VERSION

try:
    from PySide6.QtCore import Qt, QRect, QSettings, QTimer, QProcess, qInstallMessageHandler
    from PySide6.QtGui import QIcon, QAction, QPixmap, QPainter, QLinearGradient, QColor
    from PySide6.QtWidgets import (
        QApplication, QFrame, QHBoxLayout, QLabel, QMainWindow, QMessageBox,
        QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
        QComboBox, QGridLayout, QGroupBox, QDialog, QTextBrowser, QDialogButtonBox, QCheckBox,
    )
except ImportError as exc:
    raise SystemExit("PySide6 fehlt. Bitte installieren: python -m pip install PySide6") from exc

ROOT = Path(__file__).resolve().parent
LOGO = ROOT / "assets" / "media_buddy_v2_header.png"

# Vorläufige Menüstruktur. Die tatsächlichen Funktionen folgen in späteren Tests.
SECTIONS = {
    "Assistenten": ["Serien-Aufarbeitung", "Spielfilme-Aufarbeitung", "Musikvideo-Aufarbeitung", "Video-Aufarbeitung", "Audio-Aufarbeitung", "Foto-Aufarbeitung", "Globale Aufarbeitung"],
    "Bearbeitung": ["Recode", "Remux", "Audio-Normalisieren", "Videos zusammenfügen", "Video-Qualitätstest", "Musik kodieren"],
    "Metadaten": ["Serien", "Spielfilme", "Musikvideos", "Sonstige Videos", "Musik", "Fotos", "Metadaten vorbereiten"],
    "Nacharbeiten": ["Serien", "Spielfilme", "Musikvideos", "Sonstige Videos", "Musik", "Fotos", "Videos-Test"],
    "Hilfsmittel": ["Multi-Episoden-NFO konvertieren", "Verwaiste NFO suchen", "MKV-Inhalte extrahieren", "MediaStub erstellen", "EXIF-Daten übertragen", "Videos reparieren"],
    "Einstellungen": ["Allgemein", "Assistenten", "Video", "Metadaten", "Dateinamen", "Audio", "Grafiken", "Tools", "Integration"],
}


class Header(QFrame):
    """Skalierbarer Header mit unabhängig von der Fenstergröße gezeichnetem Verlauf."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("header")
        self.setFixedHeight(132)
        self.logo = QLabel(self)
        self.logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.logo.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.original = QPixmap(str(LOGO))
        # Test 110: Die ursprüngliche Qt-Monochrommaske erfasste auch sehr
        # schwache, nahezu unsichtbare Leuchteffekte und ließ das Logo klein.
        # Die tatsächliche sichtbare Bildfläche wird anhand des Alphakanals
        # bestimmt. Ein kleiner Rand schützt die Neon-Effekte vor Beschnitt.
        if not self.original.isNull() and self.original.hasAlphaChannel():
            bounds = self._visible_bounds(self.original.toImage(), threshold=40)
            if bounds is not None:
                pad = 12
                bounds = bounds.adjusted(-pad, -pad, pad, pad).intersected(self.original.rect())
                self.original = self.original.copy(bounds)
        if self.original.isNull():
            self.logo.setText("Media-Buddy V2")

    @staticmethod
    def _visible_bounds(image, threshold=40):
        """Bounding-Box deutlich sichtbarer Pixel; keine 1-Bit-Alpha-Maske."""
        left, top = image.width(), image.height()
        right, bottom = -1, -1
        for y in range(image.height()):
            for x in range(image.width()):
                if image.pixelColor(x, y).alpha() > threshold:
                    left = min(left, x)
                    top = min(top, y)
                    right = max(right, x)
                    bottom = max(bottom, y)
        if right < left:
            return None
        return QRect(left, top, right - left + 1, bottom - top + 1)

    def paintEvent(self, event):
        painter = QPainter(self)
        gradient = QLinearGradient(0, 0, self.width(), 0)
        gradient.setColorAt(0.0, QColor("#101a30"))
        gradient.setColorAt(0.25, QColor("#153e70"))
        gradient.setColorAt(0.52, QColor("#087ca9"))
        gradient.setColorAt(0.75, QColor("#154875"))
        gradient.setColorAt(1.0, QColor("#101827"))
        painter.fillRect(self.rect(), gradient)
        painter.end()
        super().paintEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Ziel: 160 Pixel Logo-Höhe bei 168 Pixel Headerhöhe.
        margin_x, margin_y = 10, 4
        self.logo.setGeometry(margin_x, margin_y,
                              max(1, self.width() - 2 * margin_x),
                              max(1, self.height() - 2 * margin_y))
        if not self.original.isNull():
            self.logo.setPixmap(self.original.scaled(
                self.logo.size(), Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            ))



class LanguageSettingsPage(QWidget):
    """Independent GUI/metadata/audio/subtitle preferences. GUI requires restart."""
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        group = QGroupBox(_('Language settings'))
        grid = QGridLayout(group)
        self.fields = {}
        saved = load_languages()
        self._gui_language_at_open = saved.get('gui','de')
        labels = [("gui", _('GUI language')), ("metadata", _('Metadata language')),
                  ("audio", _('Preferred audio language')),
                  ("subtitles", _('Preferred subtitle language'))]
        # ISO language codes are stored, never translated labels.
        languages = [("de", _('German')), ("en", _('English')),
                     ("fr", "Français"), ("es", "Español"), ("it", "Italiano"),
                     ("pt", "Português"), ("nl", "Nederlands"), ("pl", "Polski")]
        known_names = dict(languages)
        gui_languages = [(code, known_names.get(code, code)) for code in available_gui_languages()]
        for row, (key, label) in enumerate(labels):
            grid.addWidget(QLabel(label), row, 0)
            combo = QComboBox()
            for code, name in languages if key != "gui" else gui_languages:
                combo.addItem(name, code)
            index = combo.findData(saved.get(key, "de"))
            if index < 0:
                code = saved.get(key, "de")
                combo.addItem(code, code)
                index = combo.findData(code)
            combo.setCurrentIndex(max(0, index))
            grid.addWidget(combo, row, 1)
            self.fields[key] = combo
        grid.addWidget(QLabel(_('Set all languages to')), len(labels), 0)
        self.all_languages = QComboBox()
        for code, name in languages[:2]:
            self.all_languages.addItem(name, code)
        grid.addWidget(self.all_languages, len(labels), 1)
        apply_all = QPushButton(_('Apply to all'))
        apply_all.clicked.connect(self.set_all)
        grid.addWidget(apply_all, len(labels), 2)
        grid.addWidget(QLabel(_('The language change takes effect after restarting the program.')), len(labels)+1, 0, 1, 3)
        layout.addWidget(group)

        logging_group = QGroupBox(_('Logging'))
        logging_layout = QVBoxLayout(logging_group)
        self.debug_log = QCheckBox(_('Enable debug logging'))
        self.debug_log.setChecked(debug_logging_enabled(root=DATA_ROOT))
        self.debug_log.setToolTip(_('Save detailed diagnostic information. Warnings and errors are always logged.'))
        logging_layout.addWidget(self.debug_log)
        layout.addWidget(logging_group)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        save = QPushButton(_('Save settings'))
        save.clicked.connect(self.save)
        buttons.addWidget(save)
        layout.addLayout(buttons)
        layout.addStretch()

    def set_all(self):
        code = self.all_languages.currentData()
        for combo in self.fields.values():
            index = combo.findData(code)
            if index >= 0:
                combo.setCurrentIndex(index)
        # Explicit action only changes fields; save remains a separate action.

    def save(self):
        try:
            save_languages({key: combo.currentData() for key, combo in self.fields.items()})
            enabled = self.debug_log.isChecked()
            if enabled != debug_logging_enabled(root=DATA_ROOT):
                update_values(DATA_ROOT / 'Media-Buddy.json', {'Logging.Debug': enabled})
            from activity_log import set_debug_logging
            set_debug_logging(enabled)
        except (OSError, ConfigurationError) as exc:
            QMessageBox.critical(self, _('Save failed'), str(exc))
            return
        if self.fields['gui'].currentData() != self._gui_language_at_open:
            dialog=QMessageBox(self)
            dialog.setWindowTitle(_('Restart required'))
            dialog.setText(_('The new GUI language takes effect after restarting. Restart now?'))
            later=dialog.addButton(_('Later'), QMessageBox.ButtonRole.RejectRole)
            now=dialog.addButton(_('Restart now'), QMessageBox.ButtonRole.AcceptRole)
            dialog.setDefaultButton(later)
            dialog.exec()
            if dialog.clickedButton() is now:
                window=self.window()
                if hasattr(window,'request_restart'):
                    window.request_restart()
        else:
            QMessageBox.information(self, _('Saved'),
                                    _('Settings saved.'))


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Media-Buddy V2")
        # Bewusst unter 1000 px: Qt resize() misst den Inhaltsrahmen,
        # die Windows-Titelleiste kommt zur äußeren Fensterhöhe hinzu.
        self.resize(1250, 850)
        self.setMinimumSize(790, 550)
        self._active_section = "Assistenten"
        self._active_page = "Serien-Aufarbeitung"
        self.http_api = None
        self.mqtt_service = None
        self._nav_buttons = {}
        self._sub_buttons = {}

        file_menu = self.menuBar().addMenu(_('File'))
        delete_action = QAction(_('Delete originals …'), self)
        delete_action.triggered.connect(self._delete_originals_info)
        file_menu.addAction(delete_action)
        file_menu.addSeparator()
        quit_action = QAction(_('Exit'), self)
        quit_action.triggered.connect(self.close)
        file_menu.addAction(quit_action)
        help_menu = self.menuBar().addMenu(_('Help'))
        about_action = QAction(_('About Media-Buddy V2'), self)
        about_action.triggered.connect(self._about)
        help_menu.addAction(about_action)

        container = QWidget()
        self.setCentralWidget(container)
        outer = QVBoxLayout(container)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.header = Header()
        outer.addWidget(self.header)

        self.nav = QWidget()
        self.nav.setObjectName("navigation")
        nav_layout = QHBoxLayout(self.nav)
        nav_layout.setContentsMargins(8, 3, 8, 3)
        nav_layout.setSpacing(3)
        for name in SECTIONS:
            button = QPushButton(navigation_label(name))
            button.setObjectName("navButton")
            button.setCheckable(True)
            button.clicked.connect(lambda checked=False, n=name: self.select_section(n))
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            nav_layout.addWidget(button)
            self._nav_buttons[name] = button
        outer.addWidget(self.nav)

        self.subnav = QWidget()
        self.subnav.setObjectName("subnavigation")
        self.sub_layout = QHBoxLayout(self.subnav)
        self.sub_layout.setContentsMargins(8, 2, 8, 2)
        self.sub_layout.setSpacing(3)
        outer.addWidget(self.subnav)

        self.content = QFrame()
        self.content.setObjectName("content")
        content_layout = QVBoxLayout(self.content)
        content_layout.setContentsMargins(16, 10, 16, 10)
        content_layout.setSpacing(6)
        self.heading = QLabel()
        self.heading.setObjectName("pageTitle")
        self.heading.setWordWrap(True)
        content_layout.addWidget(self.heading)
        self.description = QLabel(_('The main window and navigation are ready.\nWizards and other functions will be added step by step.'))
        self.description.setObjectName("description")
        self.description.setWordWrap(True)
        content_layout.addWidget(self.description)
        self.wizard_pages = {}
        self.language_page = None
        self.global_settings_page = None
        self.integration_page = None
        self.wizard_slot = QVBoxLayout()
        self.wizard_slot.setContentsMargins(0, 0, 0, 0)
        content_layout.addLayout(self.wizard_slot, 1)
        outer.addWidget(self.content, 1)
        # V1-inspirierte, einzeilige Statusleiste mit fester Uhr rechts.
        self._status_text = _('Idle')
        self._file_started = None
        self._last_progress = {}
        self._status_left = QLabel(_('Idle'))
        self._status_left.setMinimumWidth(0)
        self._status_left.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._status_clock = QLabel()
        self._status_clock.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._status_clock.setMinimumWidth(64)
        self._status_clock.setStyleSheet("font-weight:600; color:#243c54; padding-right:6px;")
        # An den Inhaltsboxen ausrichten: links/rechts je ca. 26 px Abstand.
        self._status_left_margin = QLabel()
        self._status_left_margin.setFixedWidth(20)
        self._status_right_margin = QLabel()
        self._status_right_margin.setFixedWidth(20)
        self.statusBar().addWidget(self._status_left_margin)
        self.statusBar().addWidget(self._status_left, 1)
        self.statusBar().addPermanentWidget(self._status_clock)
        self.statusBar().addPermanentWidget(self._status_right_margin)
        self._status_timer = QTimer(self)
        self._status_timer.timeout.connect(self._refresh_status)
        self._status_timer.start(1000)
        self._refresh_status()
        self.setStyleSheet(STYLE)
        # Stable navigation identifiers, independent of translated captions.
        self._nav_ids = {name: i for i, name in enumerate(SECTIONS)}
        # QSettings restoration must work even if the legacy JSON is absent.
        saved = {}
        try:
            saved = json.loads((DATA_ROOT / "wizard_gui_settings.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            pass
        prefs = QSettings("BuddyTools", "Media-Buddy-V2")
        main = prefs.value("gui/last_main_tab", saved.get("LastMainTab", "Assistenten"))
        sub = prefs.value("gui/last_sub_tab", saved.get("LastSubTab", "Serien-Aufarbeitung"))
        if main not in SECTIONS or sub not in SECTIONS[main]:
            main, sub = "Assistenten", "Serien-Aufarbeitung"
        self.select_section(main)
        self.select_page(sub)

    def open_movie_postprocess_for_folder(self, folder):
        target = Path(folder).expanduser()
        if not target.is_dir():
            QMessageBox.warning(self, _('Post-processing'), _('Destination folder does not exist: {target}').format(target=target))
            return
        self.select_section('Nacharbeiten', initial_page='Spielfilme')
        editor = self.wizard_pages.get('Nacharbeiten/Spielfilme')
        if editor is not None:
            editor.open_folder(folder_override=str(target))

    def open_series_postprocess_for_folder(self, folder):
        """Endaktion: direkt in den Editor mit dem Assistenten-Zielordner."""
        target = Path(folder).expanduser()
        if not target.is_dir():
            QMessageBox.warning(self, _('Post-processing'),
                                f'{_('Destination folder does not exist:')} {target}')
            return
        self.select_section('Nacharbeiten')
        self.select_page('Serien')
        editor = self.wizard_pages.get('Nacharbeiten/Serien')
        if editor is not None:
            editor.open_folder(folder_override=str(target))

    def open_other_video_postprocess_for_folder(self, folder):
        target = Path(folder).expanduser()
        if not target.is_dir():
            QMessageBox.warning(self, _('Post-processing'),
                                _('Destination folder does not exist: {target}').format(target=target))
            return
        self.select_section('Nacharbeiten', initial_page='Sonstige Videos')
        editor = self.wizard_pages.get('Nacharbeiten/Sonstige Videos')
        if editor is not None:
            editor.open_folder(folder_override=str(target))

    def open_photo_postprocess_for_folder(self, folder):
        target = Path(folder).expanduser()
        if not target.is_dir():
            QMessageBox.warning(self, _('Post-processing'), _('Destination folder does not exist: {target}').format(target=target))
            return
        self.select_section('Nacharbeiten', initial_page='Fotos')
        editor = self.wizard_pages.get('Nacharbeiten/Fotos')
        if editor is not None:
            editor.folder_edit.setText(str(target))
            editor.open_folder()

    def open_music_postprocess_for_folder(self, folder):
        target = Path(folder).expanduser()
        if not folder or not target.is_dir():
            QMessageBox.warning(self, _('Post-processing'),
                                _('Destination folder does not exist: {target}').format(target=target))
            return
        self.select_section('Nacharbeiten', initial_page='Musik')
        editor = self.wizard_pages.get('Nacharbeiten/Musik')
        if editor is not None:
            editor.open_folder(folder_override=str(target))

    def select_section(self, section, initial_page=None):
        if getattr(self, "_active_section", None) == "Nacharbeiten" and getattr(self, "_active_page", None) == "Serien":
            editor = self.wizard_pages.get("Nacharbeiten/Serien")
            if editor is not None and not editor.save_current():
                return
        if getattr(self, "_active_section", None) == "Nacharbeiten" and getattr(self, "_active_page", None) == "Sonstige Videos":
            editor = self.wizard_pages.get("Nacharbeiten/Sonstige Videos")
            if editor is not None and not editor.save_current():
                return
        self._active_section = section
        for name, button in self._nav_buttons.items():
            button.setChecked(name == section)
        while self.sub_layout.count():
            item = self.sub_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._sub_buttons = {}
        for page in SECTIONS[section]:
            label = _('Videos') if section in ("Metadaten", "Nacharbeiten") and page == "Sonstige Videos" else navigation_label(page)
            button = QPushButton(label)
            button.setObjectName("subButton")
            button.setCheckable(True)
            button.clicked.connect(lambda checked=False, p=page: self.select_page(p))
            self.sub_layout.addWidget(button)
            self._sub_buttons[page] = button
        self.sub_layout.addStretch()
        self.select_page(initial_page if initial_page in SECTIONS[section] else SECTIONS[section][0])

    def select_page(self, page):
        if getattr(self, "_active_section", None) == "Nacharbeiten" and getattr(self, "_active_page", None) == "Serien":
            editor = self.wizard_pages.get("Nacharbeiten/Serien")
            if editor is not None and not editor.save_current():
                return
        if getattr(self, "_active_section", None) == "Nacharbeiten" and getattr(self, "_active_page", None) == "Sonstige Videos":
            editor = self.wizard_pages.get("Nacharbeiten/Sonstige Videos")
            if editor is not None and not editor.save_current():
                return
        activity_event(f"Page opened: {english_navigation_label(self._active_section)} / {english_navigation_label(page)}", "DEBUG")
        page_changed = getattr(self, '_active_page', None) != page or getattr(self, '_last_status_section', None) != self._active_section
        if page_changed:
            self._status_text = _('Idle')
            self._file_started = None
            self._last_progress = {}
            self._refresh_status()
        self._last_status_section = self._active_section
        self._active_page = page
        if self.http_api is not None:
            self.http_api.state.set_view(self._active_section, page, reset=page_changed)
        # Persist the last visited module immediately, not only at shutdown.
        settings = QSettings("BuddyTools", "Media-Buddy-V2")
        settings.setValue("gui/last_main_tab", self._active_section)
        settings.setValue("gui/last_sub_tab", page)
        for name, button in self._sub_buttons.items():
            button.setChecked(name == page)
        while self.wizard_slot.count():
            item = self.wizard_slot.takeAt(0)
            if item.widget():
                item.widget().hide()
                # Keep the shared settings editor parented to the main
                # window rather than repeatedly turning it into a top-level
                # widget on each settings-tab change.
                if item.widget() is not self.global_settings_page:
                    item.widget().setParent(None)
        is_integration = self._active_section == "Einstellungen" and page == "Integration"
        is_languages = self._active_section == "Einstellungen" and page == "Allgemein"
        is_global_settings = self._active_section == "Einstellungen" and page in (
            "Assistenten", "Video", "Metadaten", "Dateinamen", "Audio", "Grafiken", "Tools")
        is_wizard = (self._active_section == "Assistenten" and page in ("Serien-Aufarbeitung", "Spielfilme-Aufarbeitung", "Musikvideo-Aufarbeitung", "Video-Aufarbeitung", "Audio-Aufarbeitung")) or (self._active_section == "Bearbeitung" and page in ("Recode", "Remux", "Audio-Normalisieren", "Videos zusammenfügen", "Video-Qualitätstest", "Musik kodieren"))
        is_converter = self._active_section == "Hilfsmittel" and page in ("Multi-Episoden-NFO konvertieren", "Verwaiste NFO suchen", "MKV-Inhalte extrahieren", "MediaStub erstellen", "EXIF-Daten übertragen", "Videos reparieren")
        self.heading.setVisible(not is_converter and not is_wizard and not is_languages and not is_global_settings and not is_integration and not (self._active_section == "Metadaten" and page in ("Serien", "Spielfilme", "Musikvideos", "Sonstige Videos", "Musik", "Fotos", "Metadaten vorbereiten")))
        self.description.setVisible(not is_converter and not is_wizard and not is_languages and not is_global_settings and not is_integration and not (self._active_section == "Metadaten" and page in ("Serien", "Spielfilme", "Musikvideos", "Sonstige Videos", "Musik", "Fotos", "Metadaten vorbereiten")))
        if is_converter and page == "Videos reparieren":
            key = "Hilfsmittel/VideoRepair"
            if key not in self.wizard_pages:
                from video_repair_page import VideoRepairPage
                self.wizard_pages[key] = VideoRepairPage()
            self.wizard_slot.addWidget(self.wizard_pages[key])
        elif is_converter and page == "EXIF-Daten übertragen":
            key = "Hilfsmittel/ExifTransfer"
            if key not in self.wizard_pages:
                from exif_transfer_page import ExifTransferPage
                self.wizard_pages[key] = ExifTransferPage()
            self.wizard_slot.addWidget(self.wizard_pages[key])
        elif is_converter and page == "MediaStub erstellen":
            key = "Hilfsmittel/MediaStub"
            if key not in self.wizard_pages:
                from mediastub_page import MediaStubPage
                self.wizard_pages[key] = MediaStubPage()
            self.wizard_slot.addWidget(self.wizard_pages[key])
        elif is_converter and page == "MKV-Inhalte extrahieren":
            key = "Hilfsmittel/MkvExtract"
            if key not in self.wizard_pages:
                from mkv_extract_page import MkvExtractPage
                self.wizard_pages[key] = MkvExtractPage()
            self.wizard_slot.addWidget(self.wizard_pages[key])
        elif is_converter and page == "Verwaiste NFO suchen":
            key = "Hilfsmittel/OrphanNFO"
            if key not in self.wizard_pages:
                from orphan_nfo_page import OrphanNfoPage
                self.wizard_pages[key] = OrphanNfoPage()
            self.wizard_slot.addWidget(self.wizard_pages[key])
        elif is_converter:
            key = "Hilfsmittel/Converter"
            if key not in self.wizard_pages:
                from multi_episode_page import MultiEpisodePage
                self.wizard_pages[key] = MultiEpisodePage()
            self.wizard_slot.addWidget(self.wizard_pages[key])
        if self._active_section == "Metadaten" and page == "Metadaten vorbereiten":
            key = "Metadaten/Metadaten vorbereiten"
            if key not in self.wizard_pages:
                from metadata_prepare_page import MetadataPreparePage
                self.wizard_pages[key] = MetadataPreparePage()
            self.wizard_slot.addWidget(self.wizard_pages[key])
        if self._active_section == "Metadaten" and page == "Fotos":
            from photo_rename_page import PhotoRenamePage
            key = "Metadaten/Fotos"
            if key not in self.wizard_pages:
                self.wizard_pages[key] = PhotoRenamePage()
            self.wizard_slot.addWidget(self.wizard_pages[key])
        if self._active_section == "Metadaten" and page == "Musik":
            key = "Metadaten/Musik"
            if key not in self.wizard_pages:
                self.wizard_pages[key] = MusicScraperPage()
            self.wizard_slot.addWidget(self.wizard_pages[key])
        if self._active_section == "Metadaten" and page == "Sonstige Videos":
            # Separate cache key: metadata editor and video wizard are different pages.
            metadata_key = "Metadaten/Sonstige Videos"
            if metadata_key not in self.wizard_pages:
                self.wizard_pages[metadata_key] = OtherVideoPage()
            self.wizard_slot.addWidget(self.wizard_pages[metadata_key])
        if self._active_section == "Metadaten" and page in ("Serien", "Spielfilme", "Musikvideos"):
            metadata_key = f"Metadaten/{page}"
            if metadata_key not in self.wizard_pages:
                self.wizard_pages[metadata_key] = MetadataPage(page)
            self.wizard_slot.addWidget(self.wizard_pages[metadata_key])
        if self._active_section == "Nacharbeiten" and page == "Spielfilme":
            key = "Nacharbeiten/Spielfilme"
            if key not in self.wizard_pages:
                self.wizard_pages[key] = MoviePostprocess()
            self.wizard_slot.addWidget(self.wizard_pages[key])
        if self._active_section == "Nacharbeiten" and page == "Musik":
            key = "Nacharbeiten/Musik"
            if key not in self.wizard_pages:
                self.wizard_pages[key] = MusicTrackPostprocess()
                self.wizard_pages[key].scrape_status.connect(self._music_track_scrape_status)
            self.wizard_slot.addWidget(self.wizard_pages[key])
        if self._active_section == "Nacharbeiten" and page == "Musikvideos":
            key = "Nacharbeiten/Musikvideos"
            if key not in self.wizard_pages:
                self.wizard_pages[key] = MusicvideoPostprocess()
            self.wizard_slot.addWidget(self.wizard_pages[key])
        if self._active_section == "Nacharbeiten" and page == "Sonstige Videos":
            key = "Nacharbeiten/Sonstige Videos"
            if key not in self.wizard_pages:
                self.wizard_pages[key] = OtherVideoPostprocess()
            self.wizard_slot.addWidget(self.wizard_pages[key])
        if self._active_section == "Nacharbeiten" and page == "Serien":
            key = "Nacharbeiten/Serien"
            if key not in self.wizard_pages:
                self.wizard_pages[key] = SeriesPostprocess()
            self.wizard_slot.addWidget(self.wizard_pages[key])
        if self._active_section == "Nacharbeiten" and page == "Fotos":
            from photo_postprocess import PhotoPostprocess
            key = "Nacharbeiten/Fotos"
            if key not in self.wizard_pages:
                self.wizard_pages[key] = PhotoPostprocess()
            self.wizard_slot.addWidget(self.wizard_pages[key])
        if self._active_section == "Nacharbeiten" and page == "Videos-Test":
            key = "Nacharbeiten/Videos-Test"
            if key not in self.wizard_pages:
                self.wizard_pages[key] = VideoTestPage()
            self.wizard_slot.addWidget(self.wizard_pages[key])
        if self._active_section == "Bearbeitung" and page == "Video-Qualitätstest":
            from quality_test_page import QualityTestPage
            key = "Bearbeitung/Video-Qualitätstest"
            if key not in self.wizard_pages: self.wizard_pages[key] = QualityTestPage()
            self.wizard_slot.addWidget(self.wizard_pages[key])
        if self._active_section == "Bearbeitung" and page == "Musik kodieren":
            key = "Bearbeitung/Musik kodieren"
            if key not in self.wizard_pages:
                self.wizard_pages[key] = MusicRecodePage()
            self.wizard_slot.addWidget(self.wizard_pages[key])
        if self._active_section == "Assistenten" and page == "Globale Aufarbeitung":
            from global_wizard import GlobalWizard
            key = "Assistenten/Globale Aufarbeitung"
            if key not in self.wizard_pages:
                self.wizard_pages[key] = GlobalWizard(self)
            self.wizard_slot.addWidget(self.wizard_pages[key])
            self.heading.hide(); self.description.hide()
        if self._active_section == "Assistenten" and page == "Foto-Aufarbeitung":
            from photo_entry_page import PhotoEntryPage
            key = "Assistenten/Foto-Aufarbeitung"
            if key not in self.wizard_pages:
                self.wizard_pages[key] = PhotoEntryPage()
            self.wizard_slot.addWidget(self.wizard_pages[key])
            self.heading.hide()
            self.description.hide()
        if self._active_section == "Assistenten" and page == "Audio-Aufarbeitung":
            key = "Assistenten/Audio-Aufarbeitung"
            if key not in self.wizard_pages:
                from music_wizard_page import MusicWizardPage
                self.wizard_pages[key] = MusicWizardPage()
            self.wizard_slot.addWidget(self.wizard_pages[key])
        if is_wizard and page not in ("Musik kodieren", "Audio-Aufarbeitung", "Video-Qualitätstest"):
            kind = page if page in ("Recode", "Remux", "Audio-Normalisieren", "Videos zusammenfügen") else "Serien" if page == "Serien-Aufarbeitung" else "Musikvideos" if page == "Musikvideo-Aufarbeitung" else "Sonstige Videos" if page == "Video-Aufarbeitung" else "Spielfilme"
            if kind not in self.wizard_pages:
                self.wizard_pages[kind] = RecodePage() if kind == "Recode" else RemuxPage() if kind == "Remux" else AudioNormalizePage() if kind == "Audio-Normalisieren" else AppendPage() if kind == "Videos zusammenfügen" else WizardPage(kind)
            self.wizard_slot.addWidget(self.wizard_pages[kind])
        if is_languages:
            if self.language_page is None:
                self.language_page = LanguageSettingsPage(self)
            self.wizard_slot.addWidget(self.language_page)
        if is_global_settings:
            try:
                if self.global_settings_page is None:
                    self.global_settings_page = GlobalSettingsPage()
                index = {"Assistenten": 0, "Video": 1, "Metadaten": 2,
                         "Dateinamen": 3, "Audio": 4, "Grafiken": 6, "Tools": 5}[page]
                self.wizard_slot.addWidget(self.global_settings_page)
                self.global_settings_page.show_settings_tab(index)
            except Exception as exc:
                import traceback
                # The launcher has no console. Log the exception type and
                # stack locations (not configuration values or credentials).
                stack = " -> ".join(f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}"
                                    for frame in traceback.extract_tb(exc.__traceback__))
                activity_event(f"Settings page failed: {type(exc).__name__}: {stack}", "ERROR")
                broken=self.global_settings_page
                self.global_settings_page=None
                if broken is not None:
                    self.wizard_slot.removeWidget(broken)
                    broken.hide()
                    broken.deleteLater()
                self.heading.setText(_('Configuration error'))
                self.description.setText(f"{type(exc).__name__}\n{_('Log file:')} {DATA_ROOT / 'Log' / 'Media-Buddy.log'}")
                self.heading.show()
                self.description.show()
                retry=QPushButton(_('Check again'))
                retry.clicked.connect(lambda checked=False,p=page: self.select_page(p))
                self.wizard_slot.addWidget(retry)
                retry.show()
                return
        if is_integration:
            if self.integration_page is None:
                from api_integration_page import APIIntegrationPage
                self.integration_page = APIIntegrationPage(lambda: self.http_api,
                    mqtt_getter=lambda: self.mqtt_service)
            self.wizard_slot.addWidget(self.integration_page)
        # Cached pages are hidden and detached during navigation.  After
        # reparenting, explicitly show EVERY selected page (not just editors).
        # Otherwise wizard, processing and metadata pages stay invisible on
        # their second visit.  Never show a detached widget as a top-level window.
        for index in range(self.wizard_slot.count()):
            widget = self.wizard_slot.itemAt(index).widget()
            if widget is not None:
                widget.show()
        if self._active_section == "Nacharbeiten" and page in ("Serien", "Spielfilme", "Musikvideos", "Sonstige Videos", "Videos-Test", "Musik", "Fotos"):
            self.heading.setVisible(False)
            self.description.setVisible(False)
        self.heading.setText(f"{navigation_label(self._active_section)}: {navigation_label(page)}")
        if self._active_section == "Nacharbeiten" and page == "Originale löschen":
            self.description.setText(_('The originals from the last run can be deleted after confirmation via File → Delete originals.'))
        else:
            self.description.setText(_('The main window and navigation are ready.\nWizards and other functions will be added step by step.'))


    @staticmethod
    def _time_text(seconds):
        try:
            if seconds is None or float(seconds) < 0:
                return "--:--:--"
            n = int(float(seconds))
            return f"{n // 3600:02}:{(n // 60) % 60:02}:{n % 60:02}"
        except (TypeError, ValueError, OverflowError):
            return "--:--:--"

    def set_work_status(self, kind, value=None, index=0, total=0):
        """Receives only GUI-thread worker signals; never estimates a batch ETA."""
        if kind in ("file", "photo"):
            self._file_started = time.monotonic()
            self._last_progress = {"photo": kind == "photo"}
            self._status_text = _('File {index}/{total}: {filename}').format(index=index, total=total, filename=value)
        elif kind == "progress" and isinstance(value, dict):
            self._last_progress = value
        elif kind == "phase":
            self._file_started = None
            self._last_progress = {}
            self._status_text = stage_label(str(value))
        elif kind == "log":
            if self._file_started is None:
                self._status_text = str(value)[:160]
        elif kind == "done":
            self._file_started = None
            self._last_progress = {}
            self._status_text = _('Idle')
        self._refresh_status()
        if self.http_api is not None:
            try:
                self.http_api.state.update_work(kind, value, index, total)
            except (TypeError, ValueError, OverflowError) as exc:
                activity_event(f"HTTP API status update: {exc}", "WARN")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_status_left"):
            self._refresh_status()

    def _update_mqtt_work(self):
        # This is a separate GUI-thread timer; HTTP and the status bar continue
        # to work unchanged. The MQTT worker only sees a plain data snapshot.
        if self.mqtt_service is not None:
            try:
                from mqtt_work_status import collect_work
                self.mqtt_service.set_work(collect_work(self, navigation_label, _))
            except Exception:
                # A telemetry problem must never interrupt media processing.
                # Preserve the last snapshot rather than incorrectly reporting idle.
                if not getattr(self, '_mqtt_work_error', False):
                    activity_event("MQTT work status update failed", "WARN")
                self._mqtt_work_error = True
            else:
                self._mqtt_work_error = False

    def _music_track_scrape_status(self, message):
        self._status_text = message
        self._refresh_status()

    def _refresh_status(self):
        self._status_clock.setText(datetime.now().strftime("%H:%M:%S"))
        message = self._status_text
        global_run = getattr(self, "_global_run", None)
        prefix = ""
        if global_run is not None:
            prefix = f"{_('Global assistant')} {min(global_run.done+1,global_run.total)}/{global_run.total} | "
        if self._file_started is not None:
            elapsed = time.monotonic() - self._file_started
            data = self._last_progress
            if data.get("phase") == "hdr":
                message += "  |  " + _(data["hdr_stage"])
                elapsed = data["hdr_elapsed"]
            remaining = data.get("hdr_remaining") if data.get("phase") == "hdr" else data.get("remaining_seconds")
            # Gesamt ist die geschätzte Verarbeitungszeit dieser Datei,
            # nicht die Mediendauer und niemals die Batchdauer.
            estimated_total = elapsed + float(remaining) if remaining is not None else None
            pct = data.get("percent")
            percent_text = f"{float(pct):.1f} %" if pct is not None else "-- %"
            fps = data.get("fps")
            fps_text = f"{fps} FPS" if fps not in (None, "", "N/A") else "-- FPS"
            message += (f"  |  {percent_text}  |  {_('Elapsed:')} {self._time_text(elapsed)}"
                        f"  |  {_('Total:')} {self._time_text(estimated_total)}")
            if not data.get("photo"): message += f"  |  {fps_text}"
        # Qt elides long text; clock remains visible even at V1 window size.
        metrics = self._status_left.fontMetrics()
        width = max(40, self._status_left.width() - 8)
        self._status_left.setText(prefix + metrics.elidedText(
            message, Qt.TextElideMode.ElideLeft, max(0, width - metrics.horizontalAdvance(prefix))))

    def _delete_originals_info(self):
        from original_cleanup import load, cleanup
        try:
            entries = load()['files']
        except Exception as exc:
            QMessageBox.critical(self, _('Delete originals'), _('Could not read the deletion list:\n{exc}').format(exc=exc))
            return
        if not entries:
            QMessageBox.information(self, _('Delete originals'), _('No original files from the last run are marked for deletion.'))
            return
        answer = QMessageBox.warning(
            self, _('Permanently delete original files'),
            _('Permanently delete {value} original file(s) from the last run?\n\nThe files will not be moved to the Recycle Bin.\nCheck all processing results first.\n\nThis action cannot be undone.').format(value=len(entries)),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            activity_event("Delete originals: cancelled")
            return
        activity_event(f"Delete originals: confirmed ({len(entries)} files)")
        try:
            result = cleanup()
        except Exception as exc:
            QMessageBox.critical(self, _('Delete originals'), _('Deletion failed:\n{exc}').format(exc=exc))
            return
        activity_event("Delete originals: completed; deleted={}; missing={}; errors={}".format(result["deleted"], result["missing"], len(result["errors"])))
        summary = _('Deleted: {deleted}\nAlready removed: {missing}\nNot deleted: {errors}').format(deleted=result['deleted'], missing=result['missing'], errors=len(result['errors']))
        if result['errors']:
            summary += '\n\n' + _('Remove manually:') + '\n' + '\n'.join(
                _('{path}\n  Reason: {reason}').format(path=path, reason=reason) for path, reason in result['errors'])
            QMessageBox.warning(self, _('Delete originals – result'), summary)
        else:
            QMessageBox.information(self, _('Delete originals – result'), summary)

    def _about(self):
        """Localized credits with official external links (no development test labels)."""
        from html import escape
        dialog = QDialog(self)
        dialog.setWindowTitle(_('About Media-Buddy V2'))
        dialog.setMinimumSize(590, 475)
        dialog.resize(660, 635)
        layout = QVBoxLayout(dialog)
        browser = QTextBrowser(dialog)
        browser.setOpenExternalLinks(True)
        browser.setReadOnly(True)
        browser.setStyleSheet("QTextBrowser { background: white; border: 1px solid #dbe3eb; padding: 12px; }")
        def link(name, url):
            return f'<a href="{escape(url, quote=True)}">{escape(name)}</a>'
        description = (
            _('Media-Buddy V2 is a cross-platform application for processing, organizing and managing videos, music and photos. It offers extensive features for media conversion, metadata and artwork management, photo editing, and the digitization and restoration of photographic film and negatives. Media can also be prepared for media libraries such as Kodi.')
        )
        source_title = _('Online metadata and artwork sources')
        tools_title = _('External tools')
        developer = _('Developed by')
        version_title = _('Version')
        ai_title = _('AI models')
        sources = [
            ("TheTVDB", "https://thetvdb.com/"),
            ("The Movie Database (TMDB)", "https://www.themoviedb.org/"),
            ("Fanart.tv", "https://fanart.tv/"),
            ("MusicBrainz", "https://musicbrainz.org/"),
            ("LRCLIB", "https://lrclib.net/"),
            ("TheAudioDB", "https://www.theaudiodb.com/"),
            ("Last.fm", "https://www.last.fm/"),
            ("ChaptersDB", "https://chaptersdb.org/"),
        ]
        tools = [
            ("FFmpeg", "https://ffmpeg.org/"),
            ("MKVToolNix", "https://mkvtoolnix.download/"),
            ("yt-dlp", "https://github.com/yt-dlp/yt-dlp"),
            ("mpv", "https://mpv.io/"),
            ("dovi_tool", "https://github.com/quietvoid/dovi_tool"),
            ("hdr10plus_tool", "https://github.com/quietvoid/hdr10plus_tool"),
            ("ExifTool", "https://exiftool.org/"),
        ]
        ai_models = [
            ("Spotless Film", "https://github.com/dmitrizzle/spotless-film"),
            ("Deep Image Orientation Detection", "https://github.com/duartebarbosadev/deep-image-orientation-detection"),
        ]
        tmdb_note = (
            _('This product uses the TMDB API but is not endorsed or certified by TMDB.')
        )
        html = (
            '<div style="font-family:Segoe UI,Arial,sans-serif;color:#273345;font-size:13px;">'
            '<h2 style="margin-top:0;color:#193b5a;">Media-Buddy V2</h2>'
            f'<p><b>{escape(version_title)}:</b> {escape(FILE_VERSION)}</p>'
            f'<p>{escape(description)}</p>'
            f'<p><b>{escape(developer)}:</b> {link("Lehmden", "https://buddytools.de/media-buddy-v2/")}</p>'
            f'<h3 style="color:#193b5a;">{escape(source_title)}</h3>'
            '<p>' + ' &nbsp;·&nbsp; '.join(link(n, u) for n, u in sources) + '</p>'
            f'<p style="font-size:11px;color:#536475;">{escape(tmdb_note)}</p>'
            f'<h3 style="color:#193b5a;">{escape(tools_title)}</h3>'
            '<p>' + ' &nbsp;·&nbsp; '.join(link(n, u) for n, u in tools) + '</p>'
            f'<h3 style="color:#193b5a;">{escape(ai_title)}</h3>'
            '<p>' + ' &nbsp;·&nbsp; '.join(link(n, u) for n, u in ai_models) + '</p>'
            '</div>'
        )
        browser.setHtml(html)
        layout.addWidget(browser)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText(_('Close'))
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()


    def request_restart(self):
        # closeEvent refuses closure during processing and persists window/wizard state.
        self._restart_requested = False
        if self.close():
            self._restart_requested = True
            QApplication.instance().quit()

    def closeEvent(self, event):
        photo_editor = self.wizard_pages.get("Nacharbeiten/Fotos")
        if photo_editor is not None and not photo_editor.save_current():
            event.ignore(); return
        if any(getattr(page, '_running', False) for page in self.wizard_pages.values()):
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.warning(self, _('Processing in progress'),
                _('Media-Buddy cannot be closed during processing. Please request cancellation after the current file first.'))
            event.ignore()
            return
        editor = self.wizard_pages.get("Nacharbeiten/Serien")
        if editor is not None and not editor.save_current():
            event.ignore()
            return
        other_editor = self.wizard_pages.get("Nacharbeiten/Sonstige Videos")
        if other_editor is not None and not other_editor.save_current():
            event.ignore()
            return
        movie_editor = self.wizard_pages.get("Nacharbeiten/Spielfilme")
        if movie_editor is not None and not movie_editor.save_current():
            event.ignore()
            return
        # Letzte vom Benutzer gewählte Position und Größe dauerhaft speichern.
        settings = QSettings("BuddyTools", "Media-Buddy-V2")
        settings.setValue("gui/window_state", self.saveGeometry())
        settings.setValue("gui/window_maximized", self.isMaximized())
        if not self.isMaximized() and not self.isMinimized():
            settings.setValue("gui/window_geometry", self.geometry())  # compatibility
        for page in self.wizard_pages.values():
            if hasattr(page, "save"):
                page.save(silent=True)
        try:
            from batch_settings import write_settings
            path = DATA_ROOT / "wizard_gui_settings.json"
            data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            data["LastMainTab"] = self._active_section
            data["LastSubTab"] = self._active_page
            write_settings(path, data)
        except (OSError, ValueError, TypeError) as exc:
            QMessageBox.warning(self, _('Save failed'), str(exc))
        activity_event("Main window closed")
        super().closeEvent(event)


STYLE = """
QMainWindow, QWidget { background: #f6f8fb; color: #273345; font-family: 'Segoe UI', Arial; font-size: 12px; }
QMenuBar { background: #ffffff; border-bottom: 1px solid #dbe3eb; padding: 0px; }
QMenuBar::item { padding: 2px 7px; }
QMenuBar::item:selected, QMenu::item:selected { background: #e5f2ff; }
QMenu { background: white; }
QMenu::item { padding: 5px 14px 5px 7px; margin: 1px 2px; }
QMenu::separator { height: 1px; background: #dbe3eb; margin: 3px 5px; }
QStatusBar { background: #ffffff; border-top: 1px solid #dbe3eb; color: #617083; }
QFrame#header { border-bottom: 1px solid #164b77; }
QWidget#navigation { background: #ffffff; border-bottom: 1px solid #dbe3eb; }
QWidget#subnavigation { background: #f0f5fb; border-bottom: 1px solid #dbe3eb; }
QPushButton#navButton, QPushButton#subButton { background: transparent; border: 1px solid transparent; border-radius: 3px; padding: 5px 4px; color: #182c40; font-weight: 600; }
QPushButton#navButton:hover, QPushButton#subButton:hover { background: #e6f2ff; }
QPushButton#navButton:checked { background: #dceeff; border: 1px solid #a8d1f8; color: #075b9c; font-weight: 600; }
QPushButton#subButton:checked { background: #ffffff; border: 1px solid #b8d9f5; color: #075b9c; font-weight: 600; }
QFrame#content { background: #ffffff; }
QLabel#pageTitle { font-size: 19px; font-weight: 700; color: #213a56; }
QLabel#wizardTitle { font-size: 19px; font-weight: 700; color: #213a56; }
QGroupBox { border: 1px solid #dbe3eb; border-radius: 6px; margin-top: 12px; padding: 10px; font-weight: 600; background: #fafcff; }
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 4px; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { background: white; border: 1px solid #cbd8e5; border-radius: 4px; padding: 5px; }
QComboBox { font-size: 9pt; }
QLabel#description { font-size: 13px; color: #64748b; }
"""


def _place_window(window, app):
    """Fenster mit Sicherheitsabstand vollständig auf einem verfügbaren Monitor halten."""
    settings = QSettings("BuddyTools", "Media-Buddy-V2")
    stored_state = settings.value("gui/window_state", None)
    restored = bool(stored_state and window.restoreGeometry(stored_state))
    saved = window.geometry() if restored else settings.value("gui/window_geometry", None)
    screens = app.screens()
    if not screens:
        return
    screen = window.screen() or app.primaryScreen() or screens[0]
    if isinstance(saved, QRect):
        # Monitor bestimmen, auf dem die letzte Fensterposition lag.
        for candidate in screens:
            if candidate.geometry().contains(saved.center()):
                screen = candidate
                break
        else:
            # Monitor entfernt: auf den Hauptbildschirm zurückfallen.
            screen = app.primaryScreen() or screens[0]
    area = screen.availableGeometry()
    # 30 px oben und 40 px seitlich; auch unten eine kleine Reserve.
    left_margin, top_margin, right_margin, bottom_margin = 40, 30, 40, 30
    allowed_width = max(1, area.width() - left_margin - right_margin)
    allowed_height = max(1, area.height() - top_margin - bottom_margin)
    if isinstance(saved, QRect):
        desired_width, desired_height = saved.width(), saved.height()
    else:
        desired_width, desired_height = 1250, 850
    # Die tatsächlichen Dekorationen erst nach show() berücksichtigen.
    frame = window.frameGeometry()
    border_width = max(0, frame.width() - window.width())
    border_height = max(0, frame.height() - window.height())
    window.resize(
        max(window.minimumWidth(), min(desired_width, allowed_width - border_width)),
        max(window.minimumHeight(), min(desired_height, allowed_height - border_height)),
    )
    frame = window.frameGeometry()
    min_x = area.left() + left_margin
    min_y = area.top() + top_margin
    max_x = max(min_x, area.right() + 1 - right_margin - frame.width())
    max_y = max(min_y, area.bottom() + 1 - bottom_margin - frame.height())
    if isinstance(saved, QRect):
        target_x = min(max(saved.x() - (window.x() - frame.x()), min_x), max_x)
        target_y = min(max(saved.y() - (window.y() - frame.y()), min_y), max_y)
    else:
        target_x, target_y = min_x, min_y
    # QWidget.move() setzt die Clientposition, nicht die äußere Rahmenposition.
    window.move(window.x() + target_x - frame.x(), window.y() + target_y - frame.y())


def _open_json_in_editor(path):
    """Open in a text editor, never execute the JSON file."""
    import shutil
    import subprocess
    import sys
    path = str(Path(path).resolve())
    if sys.platform == 'win32':
        candidates = [['notepad.exe', path]]
    elif sys.platform == 'darwin':
        candidates = [['open', '-a', 'TextEdit', path]]
    else:
        candidates = [[exe, path] for exe in
                      ('xdg-open', 'mousepad', 'gedit', 'kate', 'xed', 'pluma', 'leafpad')]
    for command in candidates:
        if not shutil.which(command[0]):
            continue
        try:
            subprocess.Popen(command, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
            return True
        except OSError:
            continue
    return False


def _configuration_repair_dialog(error):
    """Never replace malformed files. Allow editing and revalidation."""
    from configuration_defaults import DEFAULTS
    from configuration_store import ConfigurationError
    # Select the actual damaged file, not just the first file in the list.
    def check_all():
        for name in DEFAULTS:
            path = DATA_ROOT / name
            if path.exists():
                try:
                    load_raw(path)
                except (ConfigurationError, OSError) as exc:
                    return path, exc
        return None, None
    path, problem = check_all()
    if path is None:
        QMessageBox.critical(None, _('Configuration error'), str(error))
        return False
    while True:
        dialog = QMessageBox()
        dialog.setIcon(QMessageBox.Icon.Critical)
        dialog.setWindowTitle(_('Configuration error'))
        dialog.setText(_('The JSON configuration file is damaged.'))
        dialog.setInformativeText(str(path) + '\n\n' + str(problem) +
            '\n\n' + _('The file will not be overwritten automatically.'))
        edit = dialog.addButton(_('Open in text editor'), QMessageBox.ButtonRole.ActionRole)
        retry = dialog.addButton(_('Check again'), QMessageBox.ButtonRole.AcceptRole)
        close = dialog.addButton(_('Exit'), QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(edit)
        dialog.exec()
        if dialog.clickedButton() is edit:
            if not _open_json_in_editor(path):
                QMessageBox.warning(None, _('Editor not found'),
                    _('Could not open a text editor. File:') + '\n' + str(path))
        elif dialog.clickedButton() is retry:
            path, problem = check_all()
            if path is None:
                return True
        else:
            return False


def _install_qfont_diagnostics():
    """Temporäre Diagnose für Qt-Fontwarnungen, ohne GUI-Eingriffe."""
    import traceback
    from PySide6.QtCore import QtMsgType

    def qt_message_handler(message_type, context, message):
        if 'QFont::setPointSize' not in message:
            # Andere Qt-Meldungen weiterhin sichtbar halten.
            print(message, file=sys.stderr, flush=True)
            return
        print('\n[QFONT DIAG] ' + message, file=sys.stderr, flush=True)
        app = QApplication.instance()
        if app is not None:
            widget = app.widgetAt(__import__('PySide6.QtGui', fromlist=['QCursor']).QCursor.pos())
            focused = app.focusWidget()
            for label, obj in [('under_mouse', widget), ('focused', focused)]:
                if obj is None:
                    print(f'[QFONT DIAG] {label}=None', file=sys.stderr, flush=True)
                    continue
                font = obj.font()
                print(f'[QFONT DIAG] {label}={type(obj).__name__} objectName={obj.objectName()!r} '
                      f'pointSize={font.pointSize()} pixelSize={font.pixelSize()} '
                      f'styleSheet={obj.styleSheet()[:160]!r}', file=sys.stderr, flush=True)
        print('[QFONT DIAG] Python stack (may only show Qt event dispatch):', file=sys.stderr, flush=True)
        traceback.print_stack(limit=14, file=sys.stderr)

    # Keep the callback alive for the lifetime of the Qt application.
    global _qfont_message_handler
    _qfont_message_handler = qt_message_handler
    qInstallMessageHandler(_qfont_message_handler)


def main():
    app = QApplication(sys.argv)
    try:
        ensure_data_directories()
    except OSError as exc:
        QMessageBox.critical(None, _('Configuration error'), str(exc))
        return 1
    from log_archive import rotate
    from activity_log import start as start_activity, stop as stop_activity
    errors, can_start = rotate(DATA_ROOT, retention_months=6)
    if can_start:
        try:
            start_activity(DATA_ROOT)
            for error in errors:
                activity_event(f'Log archiving: {error}', 'WARN')
        except OSError as exc:
            print(f'[WARN] Activity log unavailable: {exc}', file=sys.stderr)
    else:
        print('[WARN] Vorheriges allgemeines Log konnte nicht archiviert werden.', file=sys.stderr)
    install_qt_translation(app)
    _install_qfont_diagnostics()
    app.aboutToQuit.connect(stop_activity)
    app.setApplicationName("Media-Buddy V2")
    app.setWindowIcon(QIcon(str(ROOT / "assets" / "media_buddy_icon.png")))
    try:
        created = ensure_configuration(DATA_ROOT)
    except SettingsError as exc:
        if not _configuration_repair_dialog(exc):
            return 1
        try:
            created = ensure_configuration(DATA_ROOT)
        except SettingsError as second:
            QMessageBox.critical(None, _('Configuration error'), str(second))
            return 1
    if created:
        message = (_('Setting up Media-Buddy V2.\nMissing configuration files were created with default settings.\nExisting settings are preserved.\n\n')
                   + '\n'.join(created))
        activity_event(f"Configuration: newly created: {', '.join(created)}")
        dialog = QMessageBox(QMessageBox.Icon.Information,
                             _('Setting up Media-Buddy V2'), message,
                             QMessageBox.StandardButton.Ok)
        QTimer.singleShot(5000, dialog.accept)
        dialog.exec()
    # PhotoLab model binaries are stored outside the installation directory.
    # This optional setup must not prevent use of the other Media-Buddy modules.
    try:
        from photo_model_setup import setup_photo_models
        setup_photo_models()
    except Exception as exc:
        activity_event(f"PhotoLab model setup unavailable: {exc}", "WARN")
    window = MainWindow()
    # Optional LAN API. Its worker threads access only the standalone state,
    # never Qt widgets or the media processing engines.
    try:
        from media_buddy_api import MediaBuddyAPI
        from source_catalog import SourceCatalog, FILE_NAME as SOURCE_CATALOG_FILE
        window.http_api = MediaBuddyAPI.from_config(
            load_raw(DATA_ROOT / "Media-Buddy.json").get("HttpAPI", {}),
            source_catalog=SourceCatalog(DATA_ROOT / SOURCE_CATALOG_FILE, logger=activity_event))
        if window.http_api is not None:
            window.http_api.state.set_view(window._active_section, window._active_page)
            app.aboutToQuit.connect(window.http_api.stop)
            activity_event(f"HTTP API started: {window.http_api.url}")
    except (OSError, ValueError) as exc:
        activity_event(f"HTTP API could not start: {exc}", "WARN")
        QMessageBox.warning(window, _('Configuration error'), f"HTTP API: {exc}")
    else:
        # A detached Windows GUI process may have no usable console stream.
        # Neither writing nor flushing stdout is part of starting the API.
        if window.http_api is not None and sys.stdout is not None:
            try:
                print(f"HTTP API: {window.http_api.url}", flush=True)
            except (OSError, ValueError):
                pass
    # Independently optional outbound MQTT. Importing the service does not
    # load Paho/keyring, and broker I/O always happens in background threads.
    try:
        from mqtt_service import MQTTService
        window.mqtt_service = MQTTService.from_config(DATA_ROOT / "Media-Buddy.json",
                                                     translate=_, logger=activity_event)
        if window.mqtt_service is not None:
            window._update_mqtt_work()
            window.mqtt_service.start()
            window._mqtt_work_timer = QTimer(window)
            window._mqtt_work_timer.setInterval(1000)
            window._mqtt_work_timer.timeout.connect(window._update_mqtt_work)
            window._mqtt_work_timer.start()
            app.aboutToQuit.connect(window._mqtt_work_timer.stop)
            app.aboutToQuit.connect(window.mqtt_service.stop)
    except Exception:
        # Do not expose configuration/credential values or prevent the editor
        # from starting because of an optional integration.
        activity_event("MQTT configuration could not be loaded", "WARN")
    window.show()
    activity_event("Main window ready")
    _place_window(window, app)
    settings = QSettings("BuddyTools", "Media-Buddy-V2")
    if settings.value("gui/window_maximized", False, type=bool):
        window.showMaximized()
    result=app.exec()
    if getattr(window,'_restart_requested',False):
        # Start the successor only after the Qt event loop has stopped.
        args=[str(Path(__file__).resolve()), *sys.argv[1:]]
        ok, _pid=QProcess.startDetached(sys.executable,args,str(ROOT))
        if not ok:
            print('Media-Buddy: failed to start new process',file=sys.stderr)
            return 1
    return result


if __name__ == "__main__":
    sys.exit(main())
