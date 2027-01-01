"""Reject build-machine absolute dependencies in the delivered app."""
import argparse
from pathlib import Path
from bundle_tools import commands, system

MACHO = {b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xca\xfe\xba\xbe",
         b"\xbe\xba\xfe\xca", b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca"}

parser = argparse.ArgumentParser()
parser.add_argument("app", type=Path)
args = parser.parse_args()
for p in args.app.rglob("*"):
    if p.is_symlink() or not p.is_file():
        continue
    with p.open("rb") as f:
        magic = f.read(4)
    if magic not in MACHO:
        continue
    for cmd, value in commands(p):
        if cmd == "LC_ID_DYLIB":
            continue
        if value.startswith("/") and not system(value):
            raise RuntimeError(f"Absolute non-system dependency: {p}: {value}")
        if value.startswith("@loader_path/"):
            target = (p.parent / value.removeprefix("@loader_path/")).resolve()
            if not target.is_relative_to(args.app.resolve()):
                raise RuntimeError(f"Dependency escapes app: {p}: {value}")
print("Mach-O dependency scan passed")
