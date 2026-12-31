"""Separate installed application resources from writable user data.

Source checkouts remain portable. Installers add .mb-installed beside the
application code; no platform or working-directory heuristics are needed.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys

APP_ROOT = Path(__file__).resolve().parent
INSTALL_MARKER = APP_ROOT / ".mb-installed"


def user_data_root() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        xdg = os.environ.get("XDG_DATA_HOME")
        base = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".local" / "share"
    return base / "Media-Buddy"


def data_root() -> Path:
    override = os.environ.get("MEDIA_BUDDY_DATA_DIR")
    if override:
        path = Path(override).expanduser()
        if not path.is_absolute():
            raise ValueError("MEDIA_BUDDY_DATA_DIR must be an absolute path")
        return path.resolve()
    return user_data_root() if INSTALL_MARKER.is_file() else APP_ROOT


DATA_ROOT = data_root()


def ensure_data_directories():
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    for name in ("Log", "Cache", "Tools"):
        (DATA_ROOT / name).mkdir(exist_ok=True)
    return DATA_ROOT
