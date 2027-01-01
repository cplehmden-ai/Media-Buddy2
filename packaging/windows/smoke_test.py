"""Run with the relocated private interpreter, never the CI build interpreter."""
import importlib
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import subprocess
import sys

install = Path(sys.executable).resolve().parent.parent
print("Executable:", sys.executable, flush=True)
print("Python prefix:", sys.prefix, flush=True)
print("Python flags:", sys.flags, flush=True)
print("Python search paths:", sys.path, flush=True)
assert sys.version_info[:2] == (3, 12)
assert sys.flags.isolated, "The private _pth configuration was not activated"
assert sys.flags.no_site, "Automatic site processing must be disabled"
assert sys.path and all(p and Path(p).resolve().is_relative_to(install) for p in sys.path), sys.path
import site
assert site.ENABLE_USER_SITE is not True, "User site processing is enabled"
assert Path(site.getusersitepackages()).resolve() not in {Path(p).resolve() for p in sys.path}
assert (install / "app" / ".mb-installed").is_file()
from app_paths import APP_ROOT, DATA_ROOT, ensure_data_directories
assert APP_ROOT == install / "app"
assert DATA_ROOT == Path(os.environ["MEDIA_BUDDY_DATA_DIR"]).resolve()
assert not DATA_ROOT.is_relative_to(APP_ROOT)
ensure_data_directories()
from configuration_bootstrap import ensure_configuration
ensure_configuration(DATA_ROOT)
for name in ("requests", "PySide6", "yt_dlp", "smbclient", "mutagen", "PIL", "numpy",
             "cv2", "rawpy", "lensfunpy", "pyjpegxl", "onnxruntime", "pillow_heif",
             "paho.mqtt.client", "keyring"):
    importlib.import_module(name)
    print("Imported:", name, flush=True)
spec = importlib.util.find_spec("mb_core")
assert spec and isinstance(spec.loader, importlib.machinery.ExtensionFileLoader)
assert Path(spec.origin).parent == APP_ROOT
from api_keys import get_api_key
for provider in ("TVDB","TMDB","FANART_TV","LASTFM","THEAUDIODB"):
    assert get_api_key(provider, required=True)
print("All five API providers available (values not printed).", flush=True)
from tool_install import packages, seven_zip
assert (install / "runtime" / "7zip" / "License.txt").is_file()
assert "7-Zip" in seven_zip(["i", "-sccUTF-8"], timeout=30)

assert len(packages()) == 6
import tool_setup
from photo_model_manager import models
assert set(models()) == {"orientation", "dust"}
assert not list(APP_ROOT.rglob("*.onnx"))
# Check a separately started interpreter can import application modules.
worker_env = dict(os.environ, PYTHONPATH=str(DATA_ROOT / "foreign-python"), PYTHONHOME=str(DATA_ROOT / "foreign-home"))
subprocess.run([sys.executable, "-B", "-c",
                "import sys, site; from pathlib import Path; "
                "base=Path(sys.executable).resolve().parent.parent; "
                "assert sys.flags.isolated and sys.flags.no_site; "
                "assert site.ENABLE_USER_SITE is not True; "
                "assert all(p and Path(p).resolve().is_relative_to(base) for p in sys.path); "
                "import api_keys, photo_model_manager; print('Worker import and isolation OK')"],
               env=worker_env, check=True)
from PySide6.QtWidgets import QApplication
from Media_Buddy import MainWindow
app = QApplication([])
window = MainWindow()
window.show()
app.processEvents()
# Exercise the shared settings widget on its first and subsequent visits.
# Never wait for external executable detection on a GUI smoke test.
window.select_section("Einstellungen", initial_page="Allgemein")
for _pass in range(2):
    for page in ("Assistenten", "Video", "Metadaten", "Dateinamen", "Audio", "Grafiken", "Tools"):
        window.select_page(page)
        app.processEvents()
        editor = window.global_settings_page
        assert editor is not None and editor.isVisible(), f"Settings page invisible: {page}"
        assert editor.pages.currentWidget().isVisible(), f"Settings tab invisible: {page}"
        assert editor.pages.count() == 7
    window.select_page("Integration")
    app.processEvents()
    assert window.integration_page.isVisible()
    window.select_page("Allgemein")
    app.processEvents()
    assert window.language_page.isVisible()
window.hide()
print("Application main window and all settings tabs created successfully.", flush=True)
