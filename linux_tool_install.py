"""Linux first-start tool installation. System packages are never modified without consent."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

from app_paths import APP_ROOT, DATA_ROOT, ensure_data_directories
from tool_manager import find_tool
from tool_install import Cancelled, check_cancel, download, probe

MANIFEST = APP_ROOT / "linux_tools.json"
JELLYFIN = Path("/usr/lib/jellyfin-ffmpeg")
HELPER = Path("/opt/media-buddy/install-jellyfin-ffmpeg")


def supports_native_jellyfin():
    # The pinned Jellyfin .deb is for Ubuntu noble only. On other releases
    # use the distribution's FFmpeg or a manually configured native build.
    try:
        release = platform.freedesktop_os_release()
    except OSError:
        return False
    return (release.get("UBUNTU_CODENAME") or release.get("VERSION_CODENAME")) == "noble"


def packages():
    doc = json.loads(MANIFEST.read_text(encoding="utf-8"))
    arch = {"x86_64": "x64", "aarch64": "arm64"}.get(os.uname().machine)
    if arch is None or doc["schema"] != 1 or doc["platform"] != f"linux-{arch}":
        raise ValueError("Invalid Linux tool manifest")
    return [p for p in doc["packages"] if p["id"] != "jellyfin_ffmpeg" or supports_native_jellyfin()]


def detected(package):
    result = {}
    for name in package["executables"]:
        if package["id"] == "jellyfin_ffmpeg":
            # The native Jellyfin package is deliberately distinct from the
            # distribution FFmpeg fallback. Do not mix the two executables.
            path = JELLYFIN / name
        else:
            path, _ = find_tool(name)
        if path and probe(name, path):
            result[name] = Path(path)
    return result


def detected_bounded(package, cancel=None):
    check_cancel(cancel)
    with tempfile.TemporaryDirectory(prefix="mb-linux-detect-") as work:
        result = Path(work) / "detected.json"
        child = subprocess.Popen(
            [sys.executable, "-B", str(Path(__file__)), "--detect-package",
             package["id"], "--result", str(result)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 30
            while child.poll() is None:
                check_cancel(cancel)
                if time.monotonic() >= deadline:
                    raise TimeoutError("Tool detection timed out: " + package["name"])
                time.sleep(.1)
            if child.returncode != 0:
                raise RuntimeError("Tool detection failed: " + package["name"])
            return {k: Path(v) for k, v in json.loads(result.read_text()).items()}
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()


def install_native(package, progress, cancel):
    check_cancel(cancel)
    if not supports_native_jellyfin():
        raise RuntimeError("The bundled Jellyfin package is only for Ubuntu 24.04 (noble). Use your distribution FFmpeg.")
    progress("download", 0, 0)
    if not HELPER.is_file() or not shutil.which("pkexec"):
        raise RuntimeError("Native Jellyfin installation requires the installed helper and PolicyKit.")
    # Do not forcibly interrupt APT in the middle of a package transaction.
    # A user can decline the normal PolicyKit authentication dialog.
    with tempfile.TemporaryFile() as output:
        result = subprocess.run(["pkexec", str(HELPER)], stdin=subprocess.DEVNULL,
                                stdout=output, stderr=subprocess.STDOUT)
        output.seek(0)
        details = output.read().decode("utf-8", errors="replace")
    if result.returncode:
        raise RuntimeError("Jellyfin installation failed: " + details[-1800:])
    found = detected(package)
    if len(found) != len(package["executables"]):
        raise RuntimeError("The installed Jellyfin executables did not pass the version test.")
    progress("ready", 1, 1)
    return found


def install_portable(package, progress, cancel=None):
    name = next(iter(package["executables"]))
    if name not in ("dovi_tool", "hdr10plus_tool"):
        raise ValueError("Unknown portable tool")
    ensure_data_directories()
    tools = DATA_ROOT / "Tools"
    final = tools / name
    # Stage in the user's own directory, never in the root-owned program tree.
    with tempfile.TemporaryDirectory(prefix=".install-", dir=tools) as work:
        work = Path(work)
        archive = work / "package.tar.gz"
        download(package, archive, progress, cancel)
        candidate = work / name
        progress("extract", 0, 0)
        with tarfile.open(archive, "r:gz") as tar:
            # Never extract paths or symbolic links from a downloaded archive.
            members = [m for m in tar.getmembers()
                       if m.isfile() and Path(m.name).name == name]
            if len(members) != 1 or not 0 < members[0].size <= 100 * 1024**2:
                raise ValueError("Missing or invalid executable: " + name)
            with tar.extractfile(members[0]) as src, candidate.open("xb") as dst:
                shutil.copyfileobj(src, dst)
        candidate.chmod(0o755)
        progress("verify", 0, 0)
        if not probe(name, candidate):
            raise RuntimeError("Tool verification failed: " + name)
        check_cancel(cancel)
        # Keep any existing manually installed file rather than replacing it.
        if final.exists() or final.is_symlink():
            backup = tools / (name + ".backup-" + str(time.time_ns()))
            final.rename(backup)
        else:
            backup = None
        try:
            candidate.replace(final)
            if not probe(name, final):
                raise RuntimeError("Installed tool verification failed: " + name)
        except Exception:
            if final.exists() or final.is_symlink():
                final.unlink()
            if backup is not None:
                backup.rename(final)
            raise
        # A failed configured path still needs an explicit corrected choice,
        # just as on Windows. Do not touch other configured tools.
        from configuration_bootstrap import ensure_configuration
        from configuration_store import update_values
        ensure_configuration(DATA_ROOT)
        update_values(DATA_ROOT / "Media-Buddy.json", {("Tools", name): str(final)})
        progress("ready", 1, 1)
        return {name: final}


def install(package, progress=lambda *_: None, cancel=None, *, force=False):
    if not force:
        found = detected_bounded(package, cancel)
        if len(found) == len(package["executables"]):
            progress("ready", 1, 1)
            return found
    if package["id"] == "jellyfin_ffmpeg":
        return install_native(package, progress, cancel)
    return install_portable(package, progress, cancel)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--detect-package")
    parser.add_argument("--result", type=Path)
    parser.add_argument("--verify-portable", action="store_true")
    args = parser.parse_args()
    if args.detect_package:
        package = next(p for p in packages() if p["id"] == args.detect_package)
        args.result.write_text(json.dumps({k: str(v) for k, v in detected(package).items()}))
    elif args.verify_portable and os.environ.get("MEDIA_BUDDY_DATA_DIR"):
        for package in packages():
            if package["id"] != "jellyfin_ffmpeg":
                print(install(package, force=True), flush=True)
    else:
        parser.error("Select an action with an explicit test data directory.")
