"""Remove stale external search paths and reject actual external dependencies."""
import argparse
import os
from pathlib import Path
import stat
import re
import shutil
import tempfile

from bundle_tools import commands, out, run, system

MACHO = {b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xca\xfe\xba\xbe",
         b"\xbe\xba\xfe\xca", b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca"}


def external_rpaths(load_commands):
    # LC_RPATH is a search directory, not a loaded library. Some already
    # relocated Python wheels retain a path from their original build machine.
    return list(dict.fromkeys(value for cmd, value in load_commands
                              if cmd == "LC_RPATH" and value.startswith("/") and not system(value)))


def validate_dependencies(path, root, load_commands, *, allow_external_rpath=False):
    for cmd, value in load_commands:
        if cmd == "LC_ID_DYLIB":
            continue
        if value.startswith("/") and not system(value):
            if allow_external_rpath and cmd == "LC_RPATH":
                continue
            raise RuntimeError(f"Absolute non-system dependency ({cmd}): {path}: {value}")
        if value.startswith("@loader_path/"):
            target = (path.parent / value.removeprefix("@loader_path/")).resolve()
            if not target.is_relative_to(root):
                raise RuntimeError(f"Dependency escapes app: {path}: {value}")


def strip_external_rpaths(path, rpaths):
    if not rpaths:
        return
    print(f"Removing unused external search paths from {path}: {rpaths}", flush=True)
    # install_name_tool edits all slices. A universal wheel may contain
    # different rpaths in its x86_64 slice, so make this modified binary
    # explicitly ARM64 first. The delivered application targets ARM64 only.
    archs = out("lipo", "-archs", path).split()
    if "arm64" not in archs:
        raise RuntimeError(f"ARM64 slice missing: {path}")
    mode = stat.S_IMODE(path.stat().st_mode) | stat.S_IWUSR
    if len(archs) > 1:
        with tempfile.TemporaryDirectory(prefix=".mb-thin-", dir=path.parent) as work:
            thin = Path(work) / path.name
            run("lipo", path, "-thin", "arm64", "-output", thin)
            thin.chmod(mode)
            os.replace(thin, path)
    else:
        path.chmod(mode)
    args = []
    for value in rpaths:
        args.extend(["-delete_rpath", value])
    run("install_name_tool", *args, path)
    # Changes invalidate the upstream signature. Re-sign the modified image
    # before the workflow signs the complete outer application bundle.
    run("codesign", "--force", "--sign", "-", path)


def prune_unused_qt_sql(root):
    # PySide6 Essentials includes optional SQL driver plugins. Some wheels
    # link those plugins against Homebrew ODBC/PostgreSQL/MySQL libraries.
    # Media-Buddy does not use QtSql; retain its independent database code.
    # Guard the assumption against future changes to the staged Python app.
    app = root / "Contents/Resources/app"
    if not (app / "Media_Buddy.py").is_file():
        return
    drivers = (root / "Contents/Resources/runtime/lib/python3.12/site-packages"
               / "PySide6/Qt/plugins/sqldrivers")
    if not drivers.is_dir():
        return
    for p in app.rglob("*.py"):
        text = p.read_text(encoding="utf-8-sig")
        if re.search(r"\b(?:QtSql|QSql\w*)\b", text):
            raise RuntimeError(f"Qt SQL usage found in {p}; cannot remove SQL drivers")
    # Only the bundled, unused plugin category is removed. Never alter the
    # source installation, Qt framework, or other plugin directories.
    if drivers.is_symlink() or not drivers.resolve().is_relative_to(root):
        raise RuntimeError("Unexpected Qt SQL plugin path")
    shutil.rmtree(drivers)
    print("Removed unused PySide6 Qt SQL driver plugins", flush=True)


def inspect_app(root):
    root = root.resolve()
    prune_unused_qt_sql(root)
    modified = 0
    for p in root.rglob("*"):
        if p.is_symlink() or not p.is_file():
            continue
        with p.open("rb") as f:
            magic = f.read(4)
        if magic not in MACHO:
            continue
        load_commands = commands(p)
        # Reject actual external library dependencies, even when they are
        # accompanied by a stale RPATH. Only RPATH entries may be removed.
        validate_dependencies(p, root, load_commands, allow_external_rpath=True)
        rpaths = external_rpaths(load_commands)
        if rpaths:
            strip_external_rpaths(p, rpaths)
            modified += 1
            load_commands = commands(p)
        validate_dependencies(p, root, load_commands)
    print(f"Mach-O dependency scan passed; cleaned {modified} binaries.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    args = parser.parse_args()
    inspect_app(args.app)


if __name__ == "__main__":
    main()
