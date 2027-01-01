"""Cross-platform executable discovery for Media-Buddy V2 (Test 127e)."""
from pathlib import Path
import json
import os
import shutil
import subprocess
import tempfile
import sys
from app_paths import DATA_ROOT

ROOT = Path(__file__).resolve().parent
TOOL_NAMES = ('ffmpeg', 'ffprobe', 'mkvmerge', 'mkvpropedit', 'mkvextract', 'dovi_tool', 'hdr10plus_tool', 'exiftool', 'mpv')

def _config():
    path = DATA_ROOT / 'Media-Buddy.json'
    if not path.is_file():
        return {}
    with path.open('r', encoding='utf-8-sig') as handle:
        data = json.load(handle)
    return data if isinstance(data, dict) else {}

def _candidate(value, name):
    if not value:
        return None
    value = str(value).strip()
    if not value:
        return None
    path = Path(value).expanduser()
    if path.is_dir():
        for filename in (name + '.exe', name):
            candidate = path / filename
            if candidate.is_file() and (os.name == 'nt' or os.access(candidate, os.X_OK)):
                return str(candidate.resolve())
    if path.is_file() and (os.name == 'nt' or os.access(path, os.X_OK)):
        # Do not mistake a configured ffmpeg binary for ffprobe (or vice versa).
        if path.name.lower() not in (name.lower(), name.lower() + '.exe'):
            return None
        return str(path.resolve())
    # A configured bare command is allowed, but a path to another executable is not.
    if Path(value).name == value:
        return shutil.which(value)
    return None

def _automatic_folders(name):
    # A native Jellyfin build uses the host's matching Intel/VAAPI libraries.
    # Prefer it to a portable Linux FFmpeg if both binaries are present.
    if sys.platform.startswith("linux") and name in ("ffmpeg", "ffprobe"):
        jellyfin = Path("/usr/lib/jellyfin-ffmpeg")
        if all(_candidate(str(jellyfin), binary) for binary in ("ffmpeg", "ffprobe")):
            yield jellyfin, "Jellyfin-FFmpeg"
    seen = set()
    for root, label in ((DATA_ROOT, "Benutzerordner Tools/" if DATA_ROOT != ROOT else "Projektordner Tools/"), (ROOT, "Projektordner Tools/")):
        for folder in (root / "Tools", root / "Tools" / "bin"):
            if folder not in seen:
                seen.add(folder)
                yield folder, label
    if sys.platform == "win32":
        # Ordinary installations (not only PATH) can be reused.
        group = {"ffmpeg":"ffmpeg", "ffprobe":"ffmpeg", "mkvmerge":"mkvtoolnix",
                 "mkvextract":"mkvtoolnix", "mkvpropedit":"mkvtoolnix"}.get(name,name)
        for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
                     str(Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Programs")):
            if not base:
                continue
            for folder in (Path(base) / group, Path(base) / group / "bin"):
                if folder not in seen:
                    seen.add(folder)
                    yield folder, "Windows"
        folder = DATA_ROOT / "Tools" / group
        if folder.is_dir():
            yield folder, "Benutzerordner Tools/"


def tool_candidates(name, configured=None):
    """Yield explicit choice and all automatic candidates, in priority order."""
    name = str(name)
    if configured is None:
        configured = (_config().get("Tools") or {}).get(name, "")
    if configured:
        result = _candidate(configured, name)
        if result:
            yield result, "Konfiguration"
    suffix = " (Fallback)" if configured else ""
    for folder, label in _automatic_folders(name):
        result = _candidate(str(folder), name)
        if result:
            yield result, label + suffix
    result = shutil.which(name) or (shutil.which(name + ".exe") if os.name == "nt" else None)
    if result:
        yield result, "System-PATH" + suffix


def find_tool(name, configured=None):
    """Return (path, source), or (None, reason). Never change user settings."""
    name = str(name)
    if configured is None:
        configured = (_config().get("Tools") or {}).get(name, "")
    return next(tool_candidates(name, configured),
                (None, "Konfigurierter Pfad nicht gefunden; Fallback verwendet"
                 if configured else "Nicht gefunden"))


def get_tool(name: str, configured: str | None = None) -> str:
    path, source = find_tool(name, configured)
    if path:
        return path
    from log_text import LogText, log_message
    reason = LogText('Configured path not found; fallback unavailable' if source != 'Nicht gefunden' else 'Not found', source)
    raise FileNotFoundError(log_message('{tool}: {reason}. Check Settings → Tools.').format(tool=name,reason=reason))

def tool_version(name, path):
    if not path:
        return '–'
    # No arbitrary shell execution; short timeout for hanging tools.
    version_flags = {
        'ffmpeg': '-version', 'ffprobe': '-version',
        'exiftool': '-ver',
    }
    arguments = [version_flags.get(name, '--version')]
    try:
        proc = subprocess.run([path, *arguments], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True,
                              errors='replace', timeout=3, check=False,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        output = (proc.stdout or proc.stderr).strip().splitlines()
        return (output[0][:120] if output else 'Version nicht ermittelbar')
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f'Versionsprüfung fehlgeschlagen: {exc}'


def query_tool_status(name, configured, timeout=8):
    """Bound even blocking path checks without touching Qt or its event loop."""
    if name not in TOOL_NAMES:
        raise ValueError("Unknown tool")
    python = Path(sys.executable)
    console = python.with_name("python.exe")
    if sys.platform == "win32" and console.is_file():
        python = console
    # A temporary output file avoids Windows inherited pipe-handle hangs.
    with tempfile.TemporaryFile() as output:
        result = subprocess.run([str(python), "-B", str(Path(__file__).resolve()),
                                 "--tool-status", name, configured],
                                stdin=subprocess.DEVNULL, stdout=output,
                                stderr=subprocess.DEVNULL, timeout=timeout,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode:
            raise RuntimeError("Tool status subprocess failed")
        output.seek(0)
        return json.loads(output.read().decode("utf-8"))


if __name__ == "__main__":
    # Private worker entry point; no shell, and no configuration writes.
    if len(sys.argv) != 4 or sys.argv[1] != "--tool-status" or sys.argv[2] not in TOOL_NAMES:
        raise SystemExit(2)
    name, configured = sys.argv[2:4]
    path, source = find_tool(name, configured)
    print(json.dumps({"path": path, "source": source, "version": tool_version(name, path)},
                     ensure_ascii=True), flush=True)
