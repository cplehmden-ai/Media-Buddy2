"""Install individually selected, checksum-verified Windows tools.
No PATH edits, no admin rights, no installation of unrelated programs.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from urllib.request import Request, urlopen
import zipfile

from app_paths import APP_ROOT, DATA_ROOT, ensure_data_directories
from tool_manager import find_tool

MANIFEST = APP_ROOT / "windows_tools.json"
MAX_ARCHIVE = 600 * 1024 * 1024
MAX_EXTRACTED = 2 * 1024 * 1024 * 1024
BLOCK = 1024 * 1024
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)

class Cancelled(Exception):
    pass


def packages():
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if data["schema"] != 1 or data["platform"] != "windows-x64":
        raise ValueError("Invalid tool manifest")
    result = data["packages"]
    for p in result:
        if not (re.fullmatch(r"[a-z0-9_]+",p["id"]) and p["url"].startswith("https://")
                and re.fullmatch(r"[a-f0-9]{64}",p["sha256"])
                and p["format"] in ("7z","zip")):
            raise ValueError("Invalid package: " + p["id"])
    return result


def check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise Cancelled()


def probe(name, path):
    if not path:
        return None
    flag = "-version" if name in ("ffmpeg","ffprobe") else "-ver" if name == "exiftool" else "--version"
    try:
        # A regular temporary file avoids a Windows pipe remaining open
        # through a child process (which can defeat subprocess timeout cleanup).
        with tempfile.TemporaryFile() as output:
            proc = subprocess.run([str(path),flag], stdin=subprocess.DEVNULL,
                stdout=output, stderr=subprocess.STDOUT, timeout=8,
                creationflags=FLAGS)
            if proc.returncode != 0:
                return None
            output.seek(0)
            lines = output.read(4096).decode("utf-8", errors="replace").splitlines()
        if not lines:
            return None
        first = lines[0].strip()
        if name == "exiftool":
            return first if re.fullmatch(r"\d+(?:\.\d+)+",first) else None
        return first if first.lower().startswith(name.lower()+" ") else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def detected(package):
    result = {}
    for name in package["executables"]:
        path,_ = find_tool(name)
        if probe(name,path):
            result[name] = Path(path)
    if package["id"] == "ffmpeg" and len(result) == 2:
        if result["ffmpeg"].parent.resolve() != result["ffprobe"].parent.resolve():
            # Never accept a mixed FFmpeg/FFprobe installation.
            result = {}
    return result


def detected_bounded(package, cancel=None):
    """Run discovery in a disposable process: even a stalled filesystem
    lookup cannot hold the GUI worker forever. Never replace an unverified tool.
    """
    check_cancel(cancel)
    with tempfile.TemporaryDirectory(prefix="mb-detect-", ignore_cleanup_errors=True) as work:
        result = Path(work) / "detected.json"
        # Use the console interpreter beside pythonw.exe if bundled.
        python = Path(sys.executable)
        console = python.with_name("python.exe")
        if sys.platform == "win32" and console.is_file():
            python = console
        child = subprocess.Popen(
            [str(python), "-B", str(Path(__file__).resolve()),
             "--detect-package", package["id"], "--result", str(result)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=FLAGS)
        deadline = time.monotonic() + 30
        try:
            while child.poll() is None:
                check_cancel(cancel)
                if time.monotonic() >= deadline:
                    raise TimeoutError("Tool detection exceeded 30 seconds: " + package["name"])
                time.sleep(0.1)
            if child.returncode != 0 or not result.is_file():
                raise RuntimeError("Tool detection failed: " + package["name"])
            return {name: Path(path) for name, path in json.loads(
                    result.read_text(encoding="utf-8")).items()}
        finally:
            if child.poll() is None:
                child.kill()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass


def download(package, target, progress, cancel):
    # The installed manifest is pinned; no network-selected version or digest.
    digest = hashlib.sha256()
    req = Request(package["url"], headers={"User-Agent":"Media-Buddy/2", "Accept-Encoding":"identity"})
    with urlopen(req, timeout=30) as response:
        if not response.geturl().startswith("https://"):
            raise ValueError("Insecure download redirect")
        total = int(response.headers.get("Content-Length","0") or "0")
        if total > MAX_ARCHIVE:
            raise ValueError("Tool archive too large")
        count = 0
        with target.open("xb") as out:
            while chunk := response.read(BLOCK):
                check_cancel(cancel)
                count += len(chunk)
                if count > MAX_ARCHIVE:
                    raise ValueError("Tool archive too large")
                out.write(chunk)
                digest.update(chunk)
                progress("download",count,total)
        if total and total != count:
            raise ValueError("Incomplete download")
    check_cancel(cancel)
    if digest.hexdigest() != package["sha256"]:
        raise ValueError("SHA-256 mismatch: " + package["id"])


def safe_name(name):
    value = name.replace("\\","/")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or ":" in value or not path.parts:
        raise ValueError("Unsafe path in archive")
    if any(part.endswith((" ",".")) for part in path.parts):
        raise ValueError("Unsafe Windows file name in archive")


def seven_zip(args, timeout=900):
    # The installer ships a pinned standalone x64 binary. Never use PATH or
    # depend on an external 7-Zip installation on the user's computer.
    executable = APP_ROOT.parent / "runtime" / "7zip" / "7za.exe"
    if not executable.is_file():
        raise FileNotFoundError("Bundled 7-Zip extractor missing")
    result = subprocess.run([str(executable), *args], stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        encoding="utf-8", errors="replace", timeout=timeout, creationflags=FLAGS)
    if result.returncode:
        raise RuntimeError(f"7-Zip failed ({result.returncode}): "
                           + (result.stderr or result.stdout)[-2000:])
    return result.stdout


def validate_7z_listing(listing):
    """Validate technical listing before extraction of a pinned archive."""
    total = 0
    count = 0
    for block in re.split(r"\r?\n\s*\r?\n", listing.strip()):
        fields = {}
        for line in block.splitlines():
            if " = " not in line:
                if line.strip():
                    raise ValueError("Unexpected 7-Zip listing format")
                continue
            key, value = line.split(" = ", 1)
            fields[key] = value
        if not fields:
            continue
        if "Path" not in fields or "Size" not in fields:
            raise ValueError("Incomplete 7-Zip listing")
        safe_name(fields["Path"])
        count += 1
        for key in ("Symbolic Link", "Hard Link", "Reparse Point"):
            if fields.get(key, "").strip() not in ("", "-", "0"):
                raise ValueError("Archive contains links")
        attributes = fields.get("Attributes", "")
        if re.search(r"(?:^|\s)l[rwxstST-]{9}(?:$|\s)", attributes) or "L" in attributes.split(" ", 1)[0]:
            raise ValueError("Archive contains symbolic links")
        size = int(fields["Size"] or "0")
        if size < 0:
            raise ValueError("Invalid archive member size")
        total += size
        if total > MAX_EXTRACTED:
            raise ValueError("Expanded archive too large")
    if not count:
        raise ValueError("Empty 7-Zip listing")


def extract_7z(archive, directory):
    listing = seven_zip(["l", "-slt", "-ba", "-sccUTF-8", "--", str(archive)])
    validate_7z_listing(listing)
    seven_zip(["x", "-y", "-bd", "-bb0", "-bso0", "-bsp0", "-sccUTF-8",
               "-o" + str(directory), "--", str(archive)])


def extract(package, archive, directory):
    directory.mkdir()
    if package["format"] == "zip":
        with zipfile.ZipFile(archive) as z:
            infos = z.infolist()
            if sum(i.file_size for i in infos) > MAX_EXTRACTED:
                raise ValueError("Expanded archive too large")
            for i in infos:
                safe_name(i.filename)
                if stat.S_ISLNK(i.external_attr >> 16):
                    raise ValueError("Archive contains symbolic links")
            z.extractall(directory)
    else:
        extract_7z(archive, directory)
    if any(p.is_symlink() for p in directory.rglob("*")):
        raise ValueError("Unexpected symbolic link in extracted archive")


def copy_inheriting_permissions(source, destination):
    """Create new files with the destination directory's normal ACL.
    Copy bytes, not source ownership, file modes, or security descriptors.
    """
    with Path(source).open("rb") as stream, Path(destination).open("xb") as target:
        shutil.copyfileobj(stream, target, length=BLOCK)
    return destination


def prepare(package, extracted, output):
    output.mkdir()
    roots = set()
    for name,filename in package["executables"].items():
        candidates = [p for p in extracted.rglob("*") if p.is_file() and p.name.lower() == filename.lower()]
        if len(candidates) != 1:
            raise ValueError("Missing or ambiguous archive executable: " + filename)
        source = candidates[0]
        roots.add(source.parent)
        copy_inheriting_permissions(source,output / (name+".exe"))
    # Keep accompanying DLLs from the actual executable directories.
    for root in roots:
        for path in root.glob("*.dll"):
            copy_inheriting_permissions(path,output / path.name)
    if package["id"] == "exiftool":
        root = next(iter(roots))
        companion = root / "exiftool_files"
        if not companion.is_dir():
            raise ValueError("Missing exiftool_files directory")
        shutil.copytree(companion,output / companion.name,
                        copy_function=copy_inheriting_permissions)
    # Preserve the upstream legal and build information (not full documentation).
    licenses = output / "Licenses"
    licenses.mkdir()
    for path in extracted.rglob("*"):
        if (path.is_file() and path.name.lower().startswith(("license","licence","copying","copyright","notice","readme"))
                and path.suffix.lower() in ("",".txt",".md") and path.stat().st_size < 1024*1024):
            dst = licenses / path.relative_to(extracted)
            dst.parent.mkdir(parents=True,exist_ok=True)
            copy_inheriting_permissions(path,dst)
    (licenses / "upstream.json").write_text(json.dumps(package,indent=2)+"\n",encoding="utf-8")


def install(package, progress=lambda *_:None, cancel=None, *, force=False):
    """Prepare and validate all tools before promoting this dedicated directory.
    Force is for CI only: bypass external detection without changing config.
    """
    if not force:
        existing = detected_bounded(package, cancel)
        if len(existing)==len(package["executables"]):
            progress("ready",1,1)
            return existing
    else:
        existing = {}
    ensure_data_directories()
    tools = DATA_ROOT / "Tools"
    final = tools / package["id"]
    check_cancel(cancel)
    with tempfile.TemporaryDirectory(prefix=".install-",dir=tools,ignore_cleanup_errors=True) as work:
        work = Path(work)
        archive = work / ("package."+package["format"])
        download(package,archive,progress,cancel)
        progress("extract",0,0)
        extract(package,archive,work/"extracted")
        check_cancel(cancel)
        # tempfile uses mode 0o700, which has a special restricted Windows ACL.
        # Never move a folder created under it into the permanent Tools tree.
        # The new staging directory is a direct child of Tools, with normal
        # inherited permissions, and is subsequently renamed within that parent.
        staged = tools / (".ready-" + uuid.uuid4().hex)
        backup = None
        promoted = False
        try:
            prepare(package,work/"extracted",staged)
            progress("verify",0,0)
            for name in package["executables"]:
                check_cancel(cancel)
                if not probe(name,staged/(name+".exe")):
                    raise RuntimeError("Tool verification failed: " + name)
            check_cancel(cancel)
            # Retain any existing package instead of deleting it.
            if final.exists():
                backup = tools / (package["id"]+".backup-"+str(time.time_ns()))
                final.rename(backup)
            try:
                staged.rename(final)
                promoted = True
                installed = {name:final/(name+".exe") for name in package["executables"]}
                # Verify again at the actual permanent paths before updating
                # configuration, rather than only testing the staging directory.
                for name,path in installed.items():
                    if not probe(name,path):
                        raise RuntimeError("Installed tool verification failed: " + name)
            except Exception:
                if promoted:
                    final.rename(staged)
                    promoted = False
                if backup is not None:
                    backup.rename(final)
                raise
        finally:
            if staged.exists():
                shutil.rmtree(staged, ignore_errors=True)
        if not force:
            from configuration_bootstrap import ensure_configuration
            from configuration_store import update_values
            ensure_configuration(DATA_ROOT)
            # If one half of an existing FFmpeg pair was missing, set both to
            # the newly validated complete pair. Keep other working choices.
            if package["id"]=="ffmpeg":
                existing = {}
            changes = {("Tools",name):str(path) for name,path in installed.items() if name not in existing}
            if changes:
                update_values(DATA_ROOT/"Media-Buddy.json",changes)
        progress("ready",1,1)
        return installed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--verify-all", action="store_true")
    actions.add_argument("--detect-package")
    parser.add_argument("--result", type=Path)
    args = parser.parse_args()
    if args.detect_package:
        if args.result is None:
            parser.error("--result is required for detection")
        package = next(p for p in packages() if p["id"] == args.detect_package)
        found = detected(package)
        args.result.write_text(json.dumps({name: str(path) for name, path in found.items()}),
                               encoding="utf-8")
        return
    # This path is invoked ONLY by the workflow with its disposable data root.
    if not os.environ.get("MEDIA_BUDDY_DATA_DIR"):
        raise RuntimeError("Explicit test data directory required")
    for package in packages():
        print(f"Testing {package['name']} {package['version']}",flush=True)
        for name,path in install(package, force=True).items():
            version = probe(name,path)
            if not version:
                raise RuntimeError("Promoted executable failed: " + name)
            print(name, version,flush=True)

if __name__=="__main__":
    main()
