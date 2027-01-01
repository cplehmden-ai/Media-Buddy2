"""Test the relocated, installed macOS runtime, GUI and bundled tools."""
import importlib
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import site
import subprocess
import sys
import tempfile

assert sys.version_info[:2] == (3, 12)
assert sys.platform == "darwin" and os.uname().machine == "arm64"
assert sys.flags.isolated and site.ENABLE_USER_SITE is not True
runtime = Path(sys.executable).resolve().parents[1]
assert Path(sys.prefix).resolve() == runtime
from app_paths import APP_ROOT, DATA_ROOT, ensure_data_directories
assert APP_ROOT == runtime.parent / "app"
assert DATA_ROOT == Path(os.environ["MEDIA_BUDDY_DATA_DIR"]).resolve()
ensure_data_directories()
from configuration_bootstrap import ensure_configuration
ensure_configuration(DATA_ROOT)
for name in ("requests", "PySide6", "yt_dlp", "smbclient", "mutagen", "PIL", "numpy",
             "cv2", "rawpy", "lensfunpy", "pyjpegxl", "onnxruntime", "pillow_heif",
             "paho.mqtt.client", "keyring"):
    importlib.import_module(name)
    print("Imported:", name, flush=True)
import lensfunpy
assert lensfunpy.Database().cameras
spec = importlib.util.find_spec("mb_core")
assert spec and isinstance(spec.loader, importlib.machinery.ExtensionFileLoader)
assert Path(spec.origin).parent == APP_ROOT
from api_keys import get_api_key
for provider in ("TVDB","TMDB","FANART_TV","LASTFM","THEAUDIODB"):
    assert get_api_key(provider, required=True)
from photo_model_manager import models
assert set(models()) == {"orientation", "dust"}
assert not list(APP_ROOT.rglob("*.onnx"))
from tool_manager import find_tool, TOOL_NAMES
for name in TOOL_NAMES:
    path, source = find_tool(name)
    assert path and Path(path).is_relative_to(APP_ROOT / "Tools"), (name, path, source)
    subprocess.run([path, {"ffmpeg": "-version", "ffprobe": "-version",
                           "exiftool": "-ver"}.get(name, "--version")],
                   check=True, timeout=30)
import numpy as np
import pyjpegxl as jxl
with tempfile.TemporaryDirectory() as work:
    path = Path(work) / "test.jxl"
    pixels = np.arange(64 * 64 * 3, dtype=np.uint16).reshape(64, 64, 3)
    jxl.write_from_numpy(str(path), pixels, quality=0, lossless=True, icc=None)
    _, decoded = jxl.read_to_numpy(str(path))
    assert np.array_equal(decoded, pixels) and decoded.dtype == np.uint16
print("Lossless 16-bit JPEG XL round-trip passed.")
subprocess.run([sys.executable, "-I", "-B", "-c",
                "import api_keys, cv2, photo_model_manager; print('Worker imports OK')"], check=True)
from Media_Buddy import MainWindow
from PySide6.QtWidgets import QApplication
app = QApplication([])
window = MainWindow()
window.show()
app.processEvents()
assert window.isVisible()
window.hide()
print("Installed macOS application GUI OK", flush=True)
