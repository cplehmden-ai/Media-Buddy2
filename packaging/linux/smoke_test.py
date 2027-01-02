"""Run the installed interpreter and GUI, not the build Python."""
import importlib
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import site
import subprocess
import sys
import sysconfig

assert sys.version_info[:2] == (3, 12)
root = Path("/opt/media-buddy")
runtime = root / "runtime"
assert Path(sys.prefix) == runtime, sys.prefix
assert Path(sys.base_prefix) == runtime, sys.base_prefix
assert Path(sys.executable).resolve().is_relative_to(runtime)
assert Path(sysconfig.get_path("stdlib")).resolve().is_relative_to(runtime)
assert not (runtime / "pyvenv.cfg").exists()
assert not any(p.startswith(("/usr/lib/python", "/usr/local/lib/python")) for p in sys.path), sys.path
print("Private interpreter:", sys.executable, sys.version.split()[0], flush=True)
assert site.ENABLE_USER_SITE is not True
assert not any("dist-packages" in p for p in sys.path), sys.path
from app_paths import APP_ROOT, DATA_ROOT, ensure_data_directories
assert APP_ROOT == root / "app"
assert DATA_ROOT == Path(os.environ["MEDIA_BUDDY_DATA_DIR"]).resolve()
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
from photo_model_manager import models
assert set(models()) == {"orientation", "dust"}
assert not list(APP_ROOT.rglob("*.onnx"))
from linux_tool_install import packages, supports_native_jellyfin
expected_packages = {"dovi_tool", "hdr10plus_tool"}
if supports_native_jellyfin():
    expected_packages.add("jellyfin_ffmpeg")
assert {p["id"] for p in packages()} == expected_packages
subprocess.run([sys.executable, "-B", "-c",
                "import sys, api_keys, cv2, photo_model_manager; assert sys.base_prefix == '/opt/media-buddy/runtime'; print('Worker imports OK')"], check=True)
# Import the GUI before QApplication, as in the actual launcher; OpenCV's Qt
# plugin paths must not break Qt startup.
from Media_Buddy import MainWindow
from PySide6.QtWidgets import QApplication
app = QApplication([])
window = MainWindow()
window.show()
app.processEvents()
assert window.isVisible()
window.hide()
print("Installed Linux application GUI OK", flush=True)
