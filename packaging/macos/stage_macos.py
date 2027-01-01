"""Stage a native, relocatable Media-Buddy Apple Silicon app."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
# Use the same tracked-source allowlist and validated native core as Linux.
sys.path.insert(0, str(HERE.parent / "linux"))
from stage_linux import stage_app  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--core-dir", type=Path, required=True)
    parser.add_argument("--python-root", type=Path, required=True)
    args = parser.parse_args()
    if sys.platform != "darwin" or os.uname().machine != "arm64" or sys.version_info[:2] != (3, 12):
        raise RuntimeError("macOS arm64 CPython 3.12 required")
    root = args.root.resolve()
    root.mkdir(parents=True, exist_ok=False)
    contents = root / "Media-Buddy.app/Contents"
    resources = contents / "Resources"
    app = resources / "app"
    version = stage_app(app, args.core_dir.resolve())
    runtime = resources / "runtime"
    shutil.copytree(args.python_root.resolve(), runtime, symlinks=True)
    python = runtime / "bin/python3.12"
    if not python.is_file():
        raise RuntimeError("Missing portable Python interpreter")
    site = runtime / "lib/python3.12/site-packages"
    site.mkdir(parents=True, exist_ok=True)
    requirements = (ROOT / "requirements.txt").read_text()
    requirements = re.sub(r"(?m)^opencv-contrib-python(?=\s|[<>=!~;]|$)",
                          "opencv-contrib-python-headless", requirements)
    req = root.parent / "requirements-macos.txt"
    req.write_text(requirements)
    subprocess.run([str(python), "-I", "-m", "pip", "install", "--only-binary=:all:",
                    "--no-compile", "--target", str(site), "--report", str(root.parent / "python-dependencies.json"),
                    "-r", str(req)], check=True)
    if (site / "bin").is_dir():
        shutil.rmtree(site / "bin")
    # Runtime moved with the bundle; child processes can import the source
    # even with -I and no cwd/PYTHONPATH injection.
    # site -> python3.12 -> lib -> runtime -> Resources; four ancestors.
    (site / "media_buddy_app.pth").write_text("../../../../app\n")
    # uv managed builds may include build-only absolute symlinks; never ship
    # links pointing outside the application bundle.
    for p in runtime.rglob("*"):
        if p.is_symlink() and not p.resolve().is_relative_to(runtime):
            raise RuntimeError(f"Non-relocatable runtime symlink: {p.relative_to(runtime)}")
    macos = contents / "MacOS"
    macos.mkdir()
    subprocess.run(["clang", "-arch", "arm64", "-mmacosx-version-min=15.0",
                    str(HERE / "launcher.c"), "-o", str(macos / "Media-Buddy")], check=True)
    shutil.copy2(ROOT / "assets/media_buddy_icon.icns", resources / "Media-Buddy.icns")
    plist = {
        "CFBundleName": "Media-Buddy", "CFBundleDisplayName": "Media-Buddy",
        "CFBundleIdentifier": "de.buddytools.media-buddy",
        "CFBundleExecutable": "Media-Buddy", "CFBundleIconFile": "Media-Buddy.icns",
        "CFBundlePackageType": "APPL", "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleShortVersionString": ".".join(version.split(".")[:3]),
        "CFBundleVersion": ".".join(version.split(".")[:3]), "LSMinimumSystemVersion": "15.0",
        "LSApplicationCategoryType": "public.app-category.video",
        "NSHighResolutionCapable": True,
    }
    with (contents / "Info.plist").open("wb") as stream:
        plistlib.dump(plist, stream)
    info = {"installer_revision": "macOS-Build01", "architecture": "arm64",
            "minimum_macos": "15.0", "commit": os.environ.get("GITHUB_SHA", ""),
            "run_number": os.environ.get("GITHUB_RUN_NUMBER", ""),
            "run_id": os.environ.get("GITHUB_RUN_ID", ""),
            "python": subprocess.check_output([str(python), "--version"], text=True).strip()}
    for p in (app / "installer-build.json", root.parent / "installer-build.json"):
        p.write_text(json.dumps(info, indent=2) + "\n")
    (root.parent / "version.txt").write_text(version)
    print(f"Staged Media-Buddy {version} macOS ARM64")


if __name__ == "__main__":
    main()
