"""Build and validate the existing Media-Buddy mb_core CPython extension."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import platform
import shutil
import struct
import subprocess
import sys
import sysconfig
import tempfile

PROVIDERS = ("TVDB", "TMDB", "FANART_TV", "LASTFM", "THEAUDIODB")
SECRET_NAMES = {name: name + "_API_KEY" for name in PROVIDERS}
TEMPLATE = Path(__file__).with_name("mb_core_template.py")
MARKER = "__MB_CORE_KEYS__"


def collect_keys(test_keys: bool) -> dict[str, str]:
    if test_keys:
        # Deliberately fake values; test quoting, backslashes and Unicode.
        return {name: f"demo-{name}-'\\" + chr(34) + "-ä" for name in PROVIDERS}
    keys = {name: os.environ.get(env, "") for name, env in SECRET_NAMES.items()}
    missing = [SECRET_NAMES[name] for name, value in keys.items() if not value.strip()]
    if missing:
        raise SystemExit("Missing or empty GitHub Secrets: " + ", ".join(missing))
    return keys


def render_source(keys: dict[str, str]) -> str:
    template = TEMPLATE.read_text(encoding="utf-8")
    if template.count(MARKER) != 1:
        raise SystemExit("Invalid mb_core template.")
    return template.replace(MARKER, ascii(keys), 1)


def clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items()
            if k.upper() not in SECRET_NAMES.values()}


def validate_platform(expected_os: str, expected_arch: str) -> str:
    if sys.implementation.name != "cpython" or sys.version_info[:2] != (3, 12):
        raise SystemExit("CPython 3.12 is required.")
    if struct.calcsize("P") != 8:
        raise SystemExit("A 64-bit Python interpreter is required.")
    machine = platform.machine().lower()
    if sys.platform == "win32":
        machine = sysconfig.get_platform().lower().removeprefix("win-")
    arch = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64",
            "aarch64": "arm64"}.get(machine)
    if sys.platform != expected_os or arch != expected_arch:
        raise SystemExit(f"Wrong Python platform: {sys.platform}/{machine}.")
    suffix = sysconfig.get_config_var("EXT_SUFFIX")
    if not suffix or not suffix.endswith((".pyd", ".so")):
        raise SystemExit("Unexpected CPython extension suffix.")
    print(f"CPython {sys.version.split()[0]} / {sys.platform} / {arch}", flush=True)
    return suffix


VERIFY = r"""
import importlib.util
import os
import pathlib
import sys

path = pathlib.Path(sys.argv[1]).resolve()
spec = importlib.util.spec_from_file_location("mb_core", path)
if spec is None or spec.loader is None:
    raise SystemExit(1)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
if pathlib.Path(module.__file__).resolve() != path:
    raise SystemExit(1)
for name in ("TVDB", "TMDB", "FANART_TV", "LASTFM", "THEAUDIODB"):
    value = module.get_key(name)
    if type(value) is not str or value != os.environ[name + "_API_KEY"]:
        raise SystemExit(1)
if module.get_key("UNKNOWN_PROVIDER") != "":
    raise SystemExit(1)
"""


def build(args: argparse.Namespace) -> None:
    suffix = validate_platform(args.platform, args.arch)
    keys = collect_keys(args.test_keys)
    env = clean_env()
    target_dir = args.output_dir.resolve()
    # Do not publish a stale extension from a previous build.
    if target_dir.exists():
        raise SystemExit("Output directory already exists; choose a fresh directory.")

    with tempfile.TemporaryDirectory(prefix="mb-core-") as work:
        root = Path(work)
        source = root / "mb_core.py"
        source.write_text(render_source(keys), encoding="utf-8")
        output = root / "compiled"
        output.mkdir()
        cmd = [sys.executable, "-m", "nuitka", "--module",
               "--assume-yes-for-downloads", f"--output-dir={output}"]
        if sys.platform == "win32":
            cmd.append("--msvc=latest")
        cmd.append(str(source))
        # The real build never forwards compiler output: generated C and
        # compiler diagnostics could contain data derived from the secrets.
        quiet = {} if args.test_keys else {
            "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        result = subprocess.run(cmd, cwd=root, env=env, **quiet)
        if result.returncode:
            raise SystemExit(f"Nuitka compilation failed (exit {result.returncode}).")
        binary = output / ("mb_core" + suffix)
        if not binary.is_file() or binary.stat().st_size == 0:
            raise SystemExit("Expected compiled mb_core extension not found.")
        verify_env = env | {SECRET_NAMES[name]: value for name, value in keys.items()}
        result = subprocess.run(
            [sys.executable, "-I", "-c", VERIFY, str(binary)],
            cwd=root, env=verify_env, **quiet)
        if result.returncode:
            raise SystemExit("Compiled mb_core failed the import or key validation.")
        # Copy only the exact extension after validation, never stubs or C sources.
        target_dir.mkdir(parents=True, exist_ok=False)
        shutil.copy2(binary, target_dir / binary.name)
        print(f"Validated all five providers. Created {binary.name}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", required=True, choices=["win32", "linux", "darwin"])
    parser.add_argument("--arch", required=True, choices=["x64", "arm64"])
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--test-keys", action="store_true")
    args = parser.parse_args()
    try:
        build(args)
    except Exception:
        if args.test_keys:
            raise
        # Even unexpected runtime exceptions must not echo source or key values.
        raise SystemExit("Unexpected build failure; no secret-bearing diagnostics emitted.") from None


if __name__ == "__main__":
    main()
