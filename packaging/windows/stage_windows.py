"""Stage an isolated Windows x64 application without user files or AI models."""
from __future__ import annotations
import argparse
import json
from urllib.request import Request, urlopen
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import sysconfig

ROOT = Path(__file__).resolve().parents[2]
RUNTIME_EXCLUDED = shutil.ignore_patterns("__pycache__", "test", "tests", "site-packages")


def included(rel: Path) -> bool:
    parts = rel.parts
    name = rel.name.lower()
    if any(p.startswith(".") or p.lower() in {"test", "tests", "__pycache__", "tools", "log", "cache"} for p in parts):
        return False
    if len(parts) == 1:
        if name in ("photo_models.json", "windows_tools.json"):
            return True
        if name.startswith(("license", "copying", "notice")) and rel.suffix.lower() in ("", ".txt", ".md"):
            return True
        return (rel.suffix.lower() == ".py"
                and not name.startswith(("build_", "test", "mb_core", "api_key_vault", "conftest")))
    if parts[0] == "photo_lab":
        return len(parts) == 2 and rel.suffix == ".py" and not name.startswith(("test", "build_", "conftest"))
    if parts[0] in ("assets", "Templates"):
        return rel.suffix.lower() in (".png", ".jpg", ".jpeg", ".ico", ".svg", ".webp")
    if parts[0] == "locale":
        return rel.suffix == ".mo"
    if parts[0] == "qt_translations":
        return rel.suffix == ".qm"
    return False


def stage_app(root: Path, app: Path, core_dir: Path):
    app.mkdir(parents=True)
    names = subprocess.check_output(["git", "-C", str(root), "ls-files", "-z"]).decode("utf-8").split("\0")
    for name in filter(None, names):
        rel = Path(name)
        if not included(rel):
            continue
        src = root / rel
        if src.is_symlink() or not src.is_file():
            raise RuntimeError(f"Unexpected tracked file: {rel}")
        target = app / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
    ext = list(core_dir.glob("mb_core*.pyd"))
    if len(ext) != 1 or ext[0].stat().st_size == 0:
        raise RuntimeError("Expected exactly one validated mb_core extension")
    shutil.copy2(ext[0], app / ext[0].name)
    required = ("Media_Buddy.py", "app_paths.py", "photo_model_manager.py", "photo_model_setup.py",
                "photo_models.json", "windows_tools.json", "tool_install.py", "tool_setup.py",
                "locale/de/LC_MESSAGES/tool_setup.mo", "version.py", "assets/media_buddy_icon.ico",
                "assets/media_buddy_icon.png", "assets/media_buddy_v2_header.png",
                "locale/de/LC_MESSAGES/media_buddy.mo")
    for name in required:
        if not (app / name).is_file():
            raise RuntimeError(f"Required application file missing: {name}")
    # Resolve the official GitHub release digest once on the builder; the
    # installed app never accepts a mutable remote checksum.
    manifest = app / "windows_tools.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    for package in data["packages"]:
        if "sha256" not in package:
            url = package["github_release_digest"]
            if not url.startswith("https://api.github.com/repos/"):
                raise RuntimeError("Unexpected release API URL")
            request = Request(url, headers={"Accept": "application/vnd.github+json",
                                           "User-Agent": "Media-Buddy-build"})
            with urlopen(request, timeout=30) as response:
                release = json.load(response)
            matches = [a for a in release["assets"] if a["browser_download_url"] == package["url"]]
            if len(matches) != 1 or not str(matches[0].get("digest","")).startswith("sha256:"):
                raise RuntimeError("No SHA-256 digest for " + package["id"])
            package["sha256"] = matches[0]["digest"].split(":",1)[1]
        if not re.fullmatch(r"[a-f0-9]{64}", package["sha256"]):
            raise RuntimeError("Invalid archive checksum: " + package["id"])
    manifest.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    (app / ".mb-installed").write_text("installed\n", encoding="ascii")
    version = runpy.run_path(str(app / "version.py"))["FILE_VERSION"]
    if not re.fullmatch(r"\d+\.\d+\.\d+\.\d+", version) or any(int(v)>65535 for v in version.split(".")):
        raise RuntimeError(f"Invalid four-part FILE_VERSION: {version}")
    return version


def stage_runtime(runtime: Path, base: Path, requirements: Path):
    runtime.mkdir()
    for path in base.iterdir():
        if path.is_file() and (path.suffix.lower() == ".dll" or path.name.lower() in
                ("python.exe", "pythonw.exe", "license.txt", "news.txt")):
            shutil.copy2(path, runtime / path.name)
    for name in ("Lib", "DLLs"):
        shutil.copytree(base / name, runtime / name, ignore=RUNTIME_EXCLUDED)
    # Both DLL- and executable-based _pth names explicitly restrict search paths.
    # Do NOT enable automatic site processing: user site and foreign .pth hooks
    # must not run even when CPython reports no_user_site=0 for _pth isolation.
    # Our own site-packages and app modules are already on the explicit path.
    paths = ".\nDLLs\nLib\nLib/site-packages\n../app\n"
    for filename in ("python312._pth", "python._pth", "pythonw._pth"):
        (runtime / filename).write_text(paths, encoding="ascii")
    site = runtime / "Lib" / "site-packages"
    subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                    "--only-binary=:all:", "--no-compile", "--target", str(site),
                    "--report", str(runtime.parent.parent / "python-dependencies.json"),
                    "-r", str(requirements)], check=True)
    for name in ("python.exe", "pythonw.exe", "python312.dll", "LICENSE.txt"):
        if not (runtime / name).is_file():
            raise RuntimeError(f"Python runtime incomplete: {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", required=True, type=Path)
    parser.add_argument("--core-dir", required=True, type=Path)
    args = parser.parse_args()
    if sys.platform != "win32" or sys.version_info[:2] != (3, 12) or sysconfig.get_platform() != "win-amd64":
        raise RuntimeError("CPython 3.12 Windows x64 required")
    stage = args.stage.resolve()
    stage.mkdir(parents=True, exist_ok=False)
    version = stage_app(ROOT, stage / "app", args.core_dir.resolve())
    stage_runtime(stage / "runtime", Path(sys.base_prefix), ROOT / "requirements.txt")
    (stage.parent / "version.txt").write_text(version, encoding="ascii")
    print(f"Staged Media-Buddy {version} with isolated CPython {sys.version.split()[0]}")


if __name__ == "__main__":
    main()
