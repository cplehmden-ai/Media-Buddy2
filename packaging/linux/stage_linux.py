"""Package Media-Buddy on Ubuntu 24.04 amd64 or arm64 with a private portable CPython runtime."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
PACKAGING = Path(__file__).resolve().parent
RELEASES_X64 = (
    ("jellyfin_ffmpeg", "Jellyfin FFmpeg / FFprobe", "jellyfin/jellyfin-ffmpeg",
     "v8.1.3-2", "jellyfin-ffmpeg8_8.1.3-2-noble_amd64.deb", {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"}),
    ("dovi_tool", "dovi_tool", "quietvoid/dovi_tool", "2.3.4",
     "dovi_tool-2.3.4-x86_64-unknown-linux-musl.tar.gz", {"dovi_tool": "dovi_tool"}),
    ("hdr10plus_tool", "hdr10plus_tool", "quietvoid/hdr10plus_tool", "1.7.2",
     "hdr10plus_tool-1.7.2-x86_64-unknown-linux-musl.tar.gz", {"hdr10plus_tool": "hdr10plus_tool"}),
)
RELEASES_ARM64 = (
    ("jellyfin_ffmpeg", "Jellyfin FFmpeg / FFprobe", "jellyfin/jellyfin-ffmpeg",
     "v8.1.4-1", "jellyfin-ffmpeg8_8.1.4-1-noble_arm64.deb", {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"}),
    ("dovi_tool", "dovi_tool", "quietvoid/dovi_tool", "2.3.4",
     "dovi_tool-2.3.4-aarch64-unknown-linux-musl.tar.gz", {"dovi_tool": "dovi_tool"}),
    ("hdr10plus_tool", "hdr10plus_tool", "quietvoid/hdr10plus_tool", "1.7.2",
     "hdr10plus_tool-1.7.2-aarch64-unknown-linux-musl.tar.gz", {"hdr10plus_tool": "hdr10plus_tool"}),
)
TARGETS = {
    "x64": ("x86_64", "amd64", RELEASES_X64),
    "arm64": ("aarch64", "arm64", RELEASES_ARM64),
}

# Dependencies from the native distribution, not manually unpacked .deb files.
DEPENDS = (
    "libc6", "libstdc++6", "libgcc-s1", "ca-certificates", "curl", "pkexec", "mkvtoolnix", "mpv", "libimage-exiftool-perl",
    "jellyfin-ffmpeg8 | jellyfin-ffmpeg7 | ffmpeg",
    "libgl1", "libegl1", "libopengl0", "libglib2.0-0t64 | libglib2.0-0", "libdbus-1-3",
    "libx11-6", "libx11-xcb1", "libxext6", "libxrender1", "libsm6", "libice6",
    "libfontconfig1", "libfreetype6", "libgomp1", "libxkbcommon0", "libxkbcommon-x11-0",
    "libxcb-cursor0", "libxcb-icccm4", "libxcb-image0", "libxcb-keysyms1",
    "libxcb-render-util0", "libxcb-util1", "libxcb-xinerama0", "libxcb-xinput0",
    "libxcb-randr0", "libxcb-shape0", "libxcb-xfixes0", "libxcb-sync1",
    "libxcb-render0", "libxcb-shm0", "libxcb1", "libasound2t64 | libasound2", "libpulse0",
    "libnss3", "liblensfun1", "liblensfun-data-v1",
)


def included(rel: Path):
    parts = rel.parts
    name = rel.name.lower()
    if any(p.startswith(".") or p.lower() in {"test", "tests", "__pycache__", "tools", "log", "cache"}
           for p in parts):
        return False
    if len(parts) == 1:
        if name == "photo_models.json":
            return True
        if name.startswith(("license", "copying", "notice")) and rel.suffix.lower() in ("", ".txt", ".md"):
            return True
        return rel.suffix.lower() == ".py" and not name.startswith(
            ("build_", "test", "mb_core", "api_key_vault", "conftest"))
    if parts[0] == "photo_lab":
        return len(parts) == 2 and rel.suffix == ".py" and not name.startswith(("test", "build_", "conftest"))
    if parts[0] in ("assets", "Templates"):
        return rel.suffix.lower() in (".png", ".jpg", ".jpeg", ".ico", ".svg", ".webp")
    if parts[0] == "locale":
        return rel.suffix == ".mo"
    if parts[0] == "qt_translations":
        return rel.suffix == ".qm"
    return False


def stage_app(app, core_dir):
    app.mkdir(parents=True)
    names = subprocess.check_output(["git", "-C", str(ROOT), "ls-files", "-z"]).decode().split("\0")
    for name in filter(None, names):
        rel = Path(name)
        if not included(rel):
            continue
        src = ROOT / rel
        if src.is_symlink() or not src.is_file():
            raise RuntimeError(f"Unexpected tracked file: {rel}")
        target = app / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
    ext = list(core_dir.glob("mb_core*.so"))
    if len(ext) != 1 or not ext[0].stat().st_size:
        raise RuntimeError("Expected exactly one validated mb_core extension")
    shutil.copy2(ext[0], app / ext[0].name)
    for name in ("Media_Buddy.py", "app_paths.py", "photo_model_manager.py", "photo_model_setup.py",
                 "photo_models.json", "linux_tool_install.py", "tool_install.py", "tool_setup.py",
                 "assets/media_buddy_icon.png", "assets/media_buddy_v2_header.png",
                 "locale/de/LC_MESSAGES/tool_setup.mo", "locale/de/LC_MESSAGES/media_buddy.mo", "version.py"):
        if not (app / name).is_file():
            raise RuntimeError(f"Required file missing: {name}")
    (app / ".mb-installed").write_text("installed\n")
    version = runpy.run_path(str(app / "version.py"))["FILE_VERSION"]
    if not re.fullmatch(r"\d+\.\d+\.\d+\.\d+", version):
        raise RuntimeError("Expected a four-part version")
    return version


def resolve_release(package_id, name, repo, tag, asset_name, executables):
    url = f"https://api.github.com/repos/{repo}/releases/tags/{tag}"
    headers = {"User-Agent": "Media-Buddy-build", "Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=45) as response:
        release = json.load(response)
    assets = [a for a in release["assets"] if a["name"] == asset_name]
    if len(assets) != 1:
        raise RuntimeError(f"Expected upstream asset not found: {repo}/{tag}/{asset_name}")
    a = assets[0]
    digest = a.get("digest") or ""
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
        raise RuntimeError("Upstream SHA-256 digest missing: " + asset_name)
    expected_url = f"https://github.com/{repo}/releases/download/{tag}/{asset_name}"
    if a["browser_download_url"] != expected_url:
        raise RuntimeError("Unexpected upstream asset URL")
    return {"id": package_id, "name": name, "version": tag.lstrip("v"),
            "url": expected_url, "sha256": digest.split(":")[1],
            "executables": executables, "format": "deb" if asset_name.endswith(".deb") else "tar.gz",
            "homepage": f"https://github.com/{repo}"}


def stage_runtime(runtime, report, python_root, wheel_dir=None):
    # Copy an entire relocatable python-build-standalone distribution.
    # No system Python, venv or sys.path outside the shipped runtime.
    shutil.copytree(python_root.resolve(), runtime, symlinks=True)
    python = runtime / "bin/python3.12"
    if not python.is_file():
        raise RuntimeError("Missing portable Python interpreter")
    for name in ("python", "python3"):
        path = runtime / "bin" / name
        if not path.exists():
            path.symlink_to("python3.12")
    for p in runtime.rglob("*"):
        if p.is_symlink() and (os.path.isabs(os.readlink(p)) or
                               not p.resolve().is_relative_to(runtime)):
            raise RuntimeError(f"Non-relocatable runtime symlink: {p.relative_to(runtime)}")
    if (runtime / "pyvenv.cfg").exists():
        raise RuntimeError("A base Python distribution is required, not a venv")
    subprocess.run([str(python), "-I", "-B", "-c",
        "import pathlib, sys, sysconfig; "
        "r=pathlib.Path(sys.argv[1]); "
        "assert sys.version_info[:2] == (3,12); "
        "assert pathlib.Path(sys.base_prefix).resolve() == r; "
        "assert pathlib.Path(sysconfig.get_path('stdlib')).resolve().is_relative_to(r)",
        str(runtime.resolve())], check=True)
    site = runtime / "lib/python3.12/site-packages"
    site.mkdir(parents=True, exist_ok=True)
    # All Media-Buddy UI is PySide6. OpenCV's GUI wheel injects its own Qt5
    # xcb plugin path on Linux, which can crash the Qt6 application.
    root_requirements = (ROOT / "requirements.txt").read_text()
    requirements = re.sub(r"(?m)^opencv-contrib-python(?=\s|[<>=!~;]|$)",
                          "opencv-contrib-python-headless", root_requirements)
    if requirements == root_requirements:
        raise RuntimeError("Expected opencv-contrib-python in requirements.txt")
    linux_requirements = report.parent / "requirements-linux.txt"
    linux_requirements.write_text(requirements)
    command = [str(python), "-I", "-m", "pip", "install", "--only-binary=:all:",
               "--no-compile", "--target", str(site), "--report", str(report)]
    if wheel_dir is not None:
        # ARM64 pyjpegxl 0.3.0 is built from its source distribution by CI.
        # All other dependencies still must be native binary wheels.
        command.extend(["--find-links", str(wheel_dir)])
    command.extend(["-r", str(linux_requirements)])
    subprocess.run(command, check=True)
    (site / "media_buddy_app.pth").write_text("../../../../app\n")
    # pip-generated command line scripts can contain the builder interpreter path.
    # Media-Buddy imports these libraries and does not use these entry points.
    if (site / "bin").is_dir():
        shutil.rmtree(site / "bin")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--core-dir", required=True, type=Path)
    parser.add_argument("--arch", choices=TARGETS, default="x64")
    parser.add_argument("--wheel-dir", type=Path)
    parser.add_argument("--python-root", required=True, type=Path)
    args = parser.parse_args()
    machine, deb_arch, releases = TARGETS[args.arch]
    if args.arch == "arm64":
        if args.wheel_dir is None or not list(args.wheel_dir.glob("pyjpegxl-0.3.0-*aarch64.whl")):
            raise RuntimeError("The native ARM64 pyjpegxl 0.3.0 wheel must be built first")
    root = args.root.resolve()
    root.mkdir(parents=True, exist_ok=False)
    if sys.version_info[:2] != (3, 12) or sys.platform != "linux" or os.uname().machine != machine:
        raise RuntimeError(f"Linux {machine} CPython 3.12 required")
    app = root / "opt/media-buddy/app"
    version = stage_app(app, args.core_dir.resolve())
    stage_runtime(app.parent / "runtime", root.parent / "python-dependencies.json", args.python_root, args.wheel_dir)
    packages = [resolve_release(*r) for r in releases]
    (app / "linux_tools.json").write_text(json.dumps({"schema": 1, "platform": f"linux-{args.arch}",
                                                     "packages": packages}, indent=2) + "\n")
    jellyfin = packages[0]
    helper = app.parent / "install-jellyfin-ffmpeg"
    helper.write_text((PACKAGING / helper.name).read_text().replace("@JELLYFIN_URL@", jellyfin["url"])
                      .replace("@JELLYFIN_SHA256@", jellyfin["sha256"])
                      .replace("@JELLYFIN_ARCH@", deb_arch)
                      .replace("@JELLYFIN_FILENAME@", jellyfin["url"].rsplit("/", 1)[-1]))
    helper.chmod(0o755)
    launcher = root / "usr/bin/media-buddy"
    launcher.parent.mkdir(parents=True)
    shutil.copyfile(PACKAGING / launcher.name, launcher)
    launcher.chmod(0o755)
    desktop = root / "usr/share/applications/media-buddy.desktop"
    desktop.parent.mkdir(parents=True)
    shutil.copyfile(PACKAGING / desktop.name, desktop)
    icon = root / "usr/share/icons/hicolor/512x512/apps/media-buddy.png"
    icon.parent.mkdir(parents=True)
    shutil.copyfile(app / "assets/media_buddy_icon.png", icon)
    meta = root / "DEBIAN"
    meta.mkdir()
    control = (
        "Package: media-buddy\n"
        f"Version: {version}\n"
        f"Architecture: {deb_arch}\n"
        "Maintainer: Buddy Tools\n"
        "Section: video\nPriority: optional\n"
        f"Depends: {', '.join(DEPENDS)}\n"
        "Recommends: gnome-keyring\n"
        "Homepage: https://buddytools.de/media-buddy-v2/\n"
        "Description: Media-Buddy V2 media processing and metadata management\n"
        " Graphical application for video, audio and photo processing.\n"
    )
    (meta / "control").write_text(control)
    info = {"installer_revision": "Linux-Build02", "python_runtime": "python-build-standalone",
            "python": subprocess.check_output([str(app.parent / "runtime/bin/python"), "--version"], text=True).strip(), "architecture": args.arch, "commit": os.environ.get("GITHUB_SHA", ""),
            "run_number": os.environ.get("GITHUB_RUN_NUMBER", ""), "run_id": os.environ.get("GITHUB_RUN_ID", "")}
    for path in (app / "installer-build.json", root.parent / "installer-build.json"):
        path.write_text(json.dumps(info, indent=2) + "\n")
    (root.parent / "version.txt").write_text(version)
    print(f"Staged Media-Buddy {version} Linux {deb_arch}", flush=True)


if __name__ == "__main__":
    main()
