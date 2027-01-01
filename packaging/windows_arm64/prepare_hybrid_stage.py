"""Specialize the existing, tested x64 stage for Windows 11 on ARM.

The Python runtime, extensions, launcher and 7-Zip stay x64 (Windows emulation).
The CPU-intensive video tools use native ARM64 executables. No change is made to
the repository's x64 manifest, shared installer scripts or installed settings.
"""
from pathlib import Path
import argparse
import json
import os
import re
from urllib.request import Request, urlopen

# Fixed release assets; do not use a mutable "latest" link at installation time.
RELEASES = {
    "ffmpeg": ("FFmpeg-Builds/FFmpeg-Builds", "autobuild-2026-12-31-12-43",
               "ffmpeg-n9.1-70-g8012bd6348-winarm64-gpl-9.1.zip", "9.1-70", "zip"),
    "mpv": ("mpv-player/mpv", "v0.41.0", "mpv-v0.41.0-aarch64-pc-windows-msvc.zip", "0.41.0", "zip"),
    "dovi_tool": ("quietvoid/dovi_tool", "2.3.4", "dovi_tool-2.3.4-aarch64-pc-windows-msvc.zip", "2.3.4", "zip"),
    "hdr10plus_tool": ("quietvoid/hdr10plus_tool", "1.7.2", "hdr10plus_tool-1.7.2-aarch64-pc-windows-msvc.zip", "1.7.2", "zip"),
}


def resolve(repo, tag, asset):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "Media-Buddy-build"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
    req = Request(f"https://api.github.com/repos/{repo}/releases/tags/{tag}", headers=headers)
    with urlopen(req, timeout=60) as response:
        release = json.load(response)
    [entry] = [a for a in release["assets"] if a["name"] == asset]
    expected = f"https://github.com/{repo}/releases/download/{tag}/{asset}"
    digest = entry.get("digest") or ""
    if entry["browser_download_url"] != expected or not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
        raise RuntimeError(f"No verified upstream SHA-256 for {asset}")
    return expected, digest[7:]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", type=Path, required=True)
    parser.add_argument("--iss", type=Path, required=True)
    args = parser.parse_args()
    stage = args.stage.resolve()
    manifest = stage / "app/windows_tools.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    assert data["platform"] == "windows-x64"  # runtime, not the host OS
    data["target_platform"] = "windows-arm64"
    for p in data["packages"]:
        p["machine"] = "x64"
        if p["id"] in RELEASES:
            repo, tag, asset, version, fmt = RELEASES[p["id"]]
            url, digest = resolve(repo, tag, asset)
            p.update(url=url, sha256=digest, version=version, format=fmt,
                     machine="arm64", homepage=f"https://github.com/{repo}")
            p.pop("github_release_digest", None)
    manifest.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    (stage.parent / "windows-arm64-tools.json").write_text(json.dumps(data, indent=2) + "\n")
    # Keep the existing tool installation and ACL handling. For native tools,
    # add app-local native MSVC redistributable DLLs before validation so the
    # tools also start on an ARM computer without a separately installed CRT.
    installer = stage / "app/tool_install.py"
    source = installer.read_text(encoding="utf-8")
    anchor = '    if package["id"] == "exiftool":\n'
    assert source.count(anchor) == 1
    addition = '''    if package.get("machine") == "arm64":
        crt = APP_ROOT.parent / "runtime" / "arm64-crt"
        if not crt.is_dir():
            raise RuntimeError("Bundled ARM64 redistributable runtime is missing")
        for path in crt.glob("*.dll"):
            dest = output / path.name
            if not dest.exists():
                copy_inheriting_permissions(path, dest)
'''
    source = source.replace(anchor, addition + anchor)
    # ARM emulation/Windows scanners may keep a handle to an executable for
    # a short time after the version test has exited. Keep the existing
    # normal ACLs and atomic directory promotion; retry only sharing/access
    # failures, for a bounded time. Rollback uses the same retry mechanism.
    rename_helper = '''def rename_with_retry(source, destination, timeout=30.0):
    deadline = time.monotonic() + timeout
    delay = 0.25
    attempts = 0
    while True:
        try:
            return source.rename(destination)
        except OSError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            if destination.exists():
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            if attempts == 0:
                print(f"Waiting for Windows to release {source.name} (WinError {exc.winerror})",
                      flush=True)
            attempts += 1
            time.sleep(min(delay, remaining))
            delay = min(delay * 2, 2.0)


'''
    anchor_install = "def install(package, progress=lambda *_:None, cancel=None, *, force=False):"
    assert source.count(anchor_install) == 1
    source = source.replace(anchor_install, rename_helper + anchor_install)
    for old, new in (("final.rename(backup)", "rename_with_retry(final, backup)"),
                     ("staged.rename(final)", "rename_with_retry(staged, final)"),
                     ("final.rename(staged)", "rename_with_retry(final, staged)"),
                     ("backup.rename(final)", "rename_with_retry(backup, final)")):
        assert source.count(old) == 1, old
        source = source.replace(old, new)
    installer.write_text(source, encoding="utf-8")
    # Reuse the complete x64 installer including optional desktop shortcut,
    # normal uninstall and selective data cleanup. Only the host and output
    # filename differ. AppId stays the same to allow a normal upgrade.
    original = args.iss.read_text(encoding="utf-8-sig")
    for old in ("ArchitecturesAllowed=x64compatible", "ArchitecturesInstallIn64BitMode=x64compatible",
                "MinVersion=10.0", "windows-x64-Setup"):
        assert original.count(old) == 1, old
    modified = (original.replace("ArchitecturesAllowed=x64compatible", "ArchitecturesAllowed=arm64")
                .replace("ArchitecturesInstallIn64BitMode=x64compatible", "ArchitecturesInstallIn64BitMode=arm64")
                .replace("MinVersion=10.0", "MinVersion=10.0.22000")
                .replace("windows-x64-Setup", "windows-arm64-hybrid-Setup"))
    # Place next to original? The Inno script has no relative includes.
    (stage.parent / "MediaBuddyARM64.iss").write_text(modified, encoding="utf-8-sig")
    print("Prepared Windows ARM64 hybrid installer; main runtime x64, native video tools.")


if __name__ == "__main__":
    main()
