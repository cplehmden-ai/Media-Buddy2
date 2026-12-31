"""GUI-only localization. CLI/logging and scraper metadata languages stay independent."""
from __future__ import annotations
from app_paths import DATA_ROOT
import gettext
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG = DATA_ROOT / "gui_language_settings.json"
LANGUAGES = {"gui": "de", "metadata": "de", "audio": "de", "subtitles": "de"}


def load_languages():
    try:
        saved = json.loads(CONFIG.read_text(encoding="utf-8"))
        if isinstance(saved, dict):
            LANGUAGES.update({k: v for k, v in saved.items()
                              if k in LANGUAGES and isinstance(v, str) and v})
    except (OSError, ValueError):
        pass
    return dict(LANGUAGES)


def save_languages(settings):
    from configuration_bootstrap import ensure_configuration
    ensure_configuration(DATA_ROOT, files=["gui_language_settings.json"])
    from configuration_store import update_values
    changed = {k: v for k, v in settings.items()
               if k in LANGUAGES and isinstance(v, str) and v and v != LANGUAGES[k]}
    if changed:
        update_values(CONFIG, {(k,): v for k, v in changed.items()})
    updated = dict(LANGUAGES)
    updated.update(changed)
    LANGUAGES.update(updated)

load_languages()
_catalog = gettext.translation("media_buddy", localedir=str(ROOT / "locale"),
                               languages=[LANGUAGES["gui"]], fallback=True)
_catalog.add_fallback(gettext.translation("app_paths", localedir=str(ROOT / "locale"),
                                           languages=[LANGUAGES["gui"]], fallback=True))

def _(message):
    return _catalog.gettext(message)


def available_gui_languages():
    """Discover installed GUI catalogs; English also works without a catalog."""
    installed = {path.parent.parent.name
                 for path in (ROOT / "locale").glob("*/LC_MESSAGES/media_buddy.mo")}
    return tuple(code for code in ("de", "en") if code in installed or code == "en") + tuple(
        sorted(installed - {"de", "en"}))


def install_qt_translation(app):
    """Use Qt's matching standard-widget translations when installed.

    The gettext catalog remains authoritative for Media-Buddy text. Native
    system dialogs may still use the OS language. Missing optional Qt
    catalogs must never prevent startup.
    """
    language = LANGUAGES.get("gui", "de")
    if language == "en" or language not in available_gui_languages():
        return False
    try:
        from PySide6.QtCore import QLibraryInfo, QTranslator
        translator = QTranslator(app)
        directory = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
        for folder in (directory, str(ROOT / "qt_translations")):
            if translator.load("qtbase_" + language, folder):
                if app.installTranslator(translator):
                    app._mb_qt_translator = translator
                    return True
    except (ImportError, AttributeError, RuntimeError, TypeError):
        pass
    return False


# Persisted page identifiers are independent of display text.
_NAVIGATION = {
    'Assistenten': 'Wizards',
    'Bearbeitung': 'Processing',
    'Metadaten': 'Metadata',
    'Metadaten vorbereiten': 'Prepare metadata',
    'Nacharbeiten': 'Post-process',
    'Hilfsmittel': 'Tools',
    'Einstellungen': 'Settings',
    'Serien-Aufarbeitung': 'TV series processing',
    'Spielfilme-Aufarbeitung': 'Movie processing',
    'Musikvideo-Aufarbeitung': 'Music video processing',
    'Video-Aufarbeitung': 'Video processing',
    'Globale Aufarbeitung': 'Global processing',
    'Foto-Aufarbeitung': 'Photo processing',
    'Audio-Aufarbeitung': 'Audio processing',
    'Musik kodieren': 'Encode music',
    'Musik-Assistent': 'Music wizard',
    'Video-Qualitätstest': 'Video quality test',
    'Recode': 'Recode',
    'Remux': 'Remux',
    'Audio-Normalisieren': 'Normalize audio',
    'Videos zusammenfügen': 'Join videos',
    'Serien': 'TV series',
    'Spielfilme': 'Movies',
    'Musikvideos': 'Music videos',
    'Musik': 'Music',
    'Fotos': 'Photos',
    'Sonstige Videos': 'Other videos',
    'Videos-Test': 'Video test',
    'Multi-Episoden-NFO konvertieren': 'Convert multi-episode NFOs',
    'MKV-Inhalte extrahieren': 'Extract MKV contents',
    'Verwaiste NFO suchen': 'Find orphaned NFO files',
    'Werkzeuge': 'Tools',
    'Allgemein': 'General',
    'Video': 'Video',
    'Dateinamen': 'File names',
    'Audio': 'Audio',
    'Grafiken': 'Graphics',
    'Tools': 'Tools',
    'Integration': 'Integration',
}


def navigation_label(key):
    return _(_NAVIGATION[key]) if key in _NAVIGATION else key


def english_navigation_label(key):
    return _NAVIGATION.get(key, key)


# Preserve the worker event protocol and tool diagnostics at the UI boundary.
_STAGES = {
    'Serien-Scraper': _('TV series scraper'),
    'Musikvideo-Scraper': _('Music video scraper'),
    'Film-Scraper': _('Movie scraper'),
    'Sonstige-Videos-Scraper': _('Other videos scraper'),
    'Matroska-Tags': _('Matroska tags'),
    'Musikvideo identifizieren': _('Identify music video'),
    'Musikvideo-Metadaten abrufen': _('Fetch music video metadata'),
    'NFO erstellen': _('Create NFO'),
    'Künstlergrafiken und Thumbnail prüfen': _('Check artist artwork and thumbnail'),
    'Scraper abgeschlossen': _('Scraper finished'),
    'Serie bearbeiten': _('Process TV series'),
    'Filminformationen abrufen': _('Fetch movie information'),
    'Grafiken und NFO bearbeiten': _('Process artwork and NFO'),
    'Konfiguration': _('Configuration'),
    'Nicht gefunden': _('Not found'),
    'Konfigurierter Pfad nicht gefunden; Fallback verwendet': _('Configured path not found; fallback used'),
    'Projektordner Tools/': _('Project folder Tools/'),
    'Projektordner Tools/ (Fallback)': _('Project folder Tools/ (fallback)'),
    'Benutzerordner Tools/': _('User folder Tools/'),
    'Benutzerordner Tools/ (Fallback)': _('User folder Tools/ (fallback)'),
    'Jellyfin-FFmpeg (Fallback)': _('Jellyfin-FFmpeg (fallback)'),
    'System-PATH': _('System PATH'),
    'System-PATH (Fallback)': _('System PATH (fallback)'),
}


def stage_label(key):
    return _STAGES.get(key, key)
