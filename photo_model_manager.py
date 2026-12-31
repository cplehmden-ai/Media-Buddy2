"""Platform-independent storage and verification of the PhotoLab ONNX models."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sys
import threading
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
MANIFEST = ROOT / "photo_models.json"
LEGACY_DIR = ROOT / "photo_lab"
CHUNK = 1024 * 1024
_lock = threading.RLock()
_verified = {}


class ModelError(RuntimeError):
    pass


class Cancelled(ModelError):
    pass


def data_dir():
    override = os.environ.get("MEDIA_BUDDY_MODEL_DIR")
    if override:
        return Path(override).expanduser().resolve()
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        xdg = os.environ.get("XDG_DATA_HOME")
        base = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".local" / "share"
    return base / "Media-Buddy" / "models"


def models():
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if data["schema"] != 1:
        raise ModelError("Unsupported model manifest schema")
    entries = {}
    for model in data["models"]:
        name = model["filename"]
        if (not re.fullmatch(r"[A-Za-z0-9_.-]+\.onnx", name)
                or not re.fullmatch(r"[0-9a-f]{64}", model["sha256"])
                or type(model["size"]) is not int or model["size"] <= 0
                or not model["url"].startswith("https://")
                or model["id"] in entries):
            raise ModelError("Invalid model manifest entry")
        entries[model["id"]] = model
    if set(entries) != {"orientation", "dust"}:
        raise ModelError("Incomplete model manifest")
    return entries


def target(model):
    # Different model content can never overwrite the previous version.
    return data_dir() / model["id"] / model["sha256"] / model["filename"]


def _check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise Cancelled("Model setup cancelled")


def _digest(path, cancel=None):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while chunk := stream.read(CHUNK):
            _check_cancel(cancel)
            digest.update(chunk)
    return digest.hexdigest()


def valid(path, model, cancel=None):
    try:
        path = Path(path)
        st = path.stat()
        if not path.is_file() or st.st_size != model["size"]:
            return False
        key = (str(path.resolve()), st.st_size, st.st_mtime_ns, st.st_ctime_ns, model["sha256"])
        if key in _verified:
            return True
        if _digest(path, cancel) != model["sha256"]:
            return False
        after = path.stat()
        if (st.st_size, st.st_mtime_ns, st.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            return False
        _verified[key] = True
        return True
    except OSError:
        return False


def status():
    return {name: valid(target(model), model) for name, model in models().items()}


def model_path(name):
    """Resolve the installed model; no network access during photo processing."""
    with _lock:
        model = models()[name]
        for path in (target(model), LEGACY_DIR / model["filename"]):
            if valid(path, model):
                return path
        raise ModelError(f"PhotoLab model unavailable: {model['filename']}. Run model setup.")


def _stream(source, dest, model, report, cancel, current=0):
    while chunk := source.read(CHUNK):
        _check_cancel(cancel)
        current += len(chunk)
        if current > model["size"]:
            raise ModelError("Model exceeds expected size")
        dest.write(chunk)
        report(current, model["size"])
    dest.flush()
    os.fsync(dest.fileno())
    _check_cancel(cancel)


def ensure_model(name, progress=None, cancel=None):
    """Reuse, migrate or fetch one model. Keep partial downloads for retry."""
    progress = progress or (lambda state, done, total: None)
    with _lock:
        _check_cancel(cancel)
        model = models()[name]
        dest = target(model)
        if valid(dest, model, cancel):
            progress("ready", model["size"], model["size"])
            return dest
        legacy = LEGACY_DIR / model["filename"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        partial = dest.with_suffix(".onnx.part")
        # A local copy is always preferred; never delete the user's original.
        if valid(legacy, model, cancel):
            progress("copy", 0, model["size"])
            with legacy.open("rb") as source, partial.open("wb") as out:
                _stream(source, out, model, lambda a,b: progress("copy",a,b), cancel)
        else:
            offset = partial.stat().st_size if partial.is_file() else 0
            if offset > model["size"] or (offset == model["size"] and not valid(partial, model, cancel)):
                partial.unlink(missing_ok=True)
                offset = 0
            if offset < model["size"]:
                headers = {"User-Agent": "Media-Buddy/2", "Accept-Encoding": "identity"}
                if offset:
                    headers["Range"] = f"bytes={offset}-"
                with urlopen(Request(model["url"], headers=headers), timeout=20) as response:
                    if response.geturl().split(":",1)[0].lower() != "https":
                        raise ModelError("Insecure model download redirect")
                    code = response.getcode()
                    if code == 206:
                        content_range = response.headers.get("Content-Range", "")
                        match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", content_range)
                        if (not match or int(match[1]) != offset
                                or int(match[3]) != model["size"] or int(match[2]) != model["size"]-1):
                            raise ModelError("Unexpected partial model response")
                    elif code == 200:
                        # Some servers ignore Range; restart cleanly.
                        offset = 0
                    else:
                        raise ModelError(f"Unexpected download response: {code}")
                    progress("download", offset, model["size"])
                    with partial.open("ab" if offset else "wb") as out:
                        _stream(response, out, model, lambda a,b: progress("download",a,b), cancel, offset)
        progress("verify", 0, model["size"])
        if partial.stat().st_size != model["size"]:
            raise ModelError("Incomplete model; retry to resume download")
        if not valid(partial, model, cancel):
            partial.unlink(missing_ok=True)
            raise ModelError("Model SHA-256 verification failed")
        _check_cancel(cancel)
        os.replace(partial, dest)
        progress("ready", model["size"], model["size"])
        return dest
