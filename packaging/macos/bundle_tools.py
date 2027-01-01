"""Bundle native command-line tools and their non-system Mach-O dependencies.

Homebrew is used on the builder only. Libraries are relocated per tool family
so mpv's FFmpeg and ffmpeg-full cannot conflict. Unresolvable dependencies
fail the build rather than leaving hidden dependencies on the build machine.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import urllib.request
import zipfile


def out(*cmd):
    return subprocess.check_output([str(x) for x in cmd], text=True).strip()


def run(*cmd):
    subprocess.run([str(x) for x in cmd], check=True)


def system(name):
    return name.startswith(("/usr/lib/", "/System/Library/"))


def commands(path):
    result = []
    cmd = None
    for line in out("otool", "-arch", "arm64", "-l", path).splitlines():
        line = line.strip()
        if line.startswith("cmd "):
            cmd = line[4:]
        match = re.match(r"(?:name|path) (.*?) \(offset \d+\)$", line)
        if match and cmd:
            result.append((cmd, match[1]))
    return result


class Bundle:
    def __init__(self, base, cellar, notices):
        self.base = base
        self.cellar = cellar
        self.notices = notices
        self.done = {}
        self.kegs = set()
        (base / "lib").mkdir(parents=True, exist_ok=True)

    def note(self, src):
        if src.is_relative_to(self.cellar):
            parts = src.relative_to(self.cellar).parts
            if len(parts) >= 3:
                keg = self.cellar.joinpath(*parts[:2])
                self.kegs.add(keg)
                dest = self.notices.joinpath(*parts[:2])
                if not dest.exists():
                    dest.mkdir(parents=True)
                    for path in keg.iterdir():
                        if path.is_file() and path.name.lower().startswith(
                                ("license", "copying", "copyright", "notice", "install_receipt")):
                            shutil.copy2(path, dest / path.name)
                    formula = keg / ".brew"
                    if formula.is_dir():
                        shutil.copytree(formula, dest / "formula", dirs_exist_ok=True)

    def resolve(self, name, src, executable, rpaths):
        if system(name):
            return None
        def expand(path, owner):
            return Path(path.replace("@loader_path", str(owner.parent))
                        .replace("@executable_path", str(executable.parent)))
        if name.startswith("@rpath/"):
            suffix = name[len("@rpath/"):]
            cached_swift = False
            for owner, rpath in rpaths:
                candidate = expand(rpath, owner) / suffix
                if system(str(candidate)):
                    # A directory being a system directory does not make
                    # every hypothetical file inside it a system library.
                    # E.g. /usr/lib/swift/libbrotlicommon.1.dylib is absent.
                    if candidate.is_file():
                        return None
                    if (candidate.parent == Path("/usr/lib/swift")
                            and candidate.name.startswith("libswift")
                            and candidate.suffix == ".dylib"):
                        cached_swift = True
                    continue
                if candidate.is_file():
                    return candidate.resolve()
            # Homebrew libraries in the same keg may use an @rpath install
            # name for a sibling .dylib. The source sibling is a safe exact
            # fallback if the inherited search paths did not resolve it.
            sibling = src.parent / suffix
            if sibling.is_file():
                return sibling.resolve()
            # Apple Swift runtime libraries may live only in the dyld shared
            # cache and not appear as files. Do not treat other missing files
            # in /usr/lib/swift as system dependencies.
            if cached_swift:
                return None
            raise RuntimeError(f"Unresolved rpath {name} in {src}")
        candidate = expand(name, src)
        if system(str(candidate)):
            return None
        if not candidate.is_absolute() or not candidate.is_file():
            raise RuntimeError(f"Unresolved library {name} in {src}")
        return candidate.resolve()

    def copy_macho(self, src, dest=None, executable=None, inherited=()):
        src = src.resolve()
        if src in self.done:
            return self.done[src]
        self.note(src)
        if dest is None:
            dest = self.base / "lib" / src.name
            if dest.exists():
                prefix = hashlib.sha256(str(src).encode()).hexdigest()[:10]
                dest = dest.with_name(prefix + "-" + dest.name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        # Homebrew bottles may mark binaries read-only. When reworking an
        # already staged file, grant write access before copy2 opens it.
        # Never chmod the original Homebrew keg.
        if dest.exists():
            if dest.is_symlink() or not dest.is_file():
                raise RuntimeError(f"Unexpected staged binary: {dest}")
            dest.chmod(dest.stat().st_mode | stat.S_IWUSR)
        shutil.copy2(src, dest)
        dest.chmod(dest.stat().st_mode | stat.S_IWUSR)
        self.done[src] = dest
        executable = executable or src
        cmds = commands(src)
        rpaths = [(src, value) for cmd, value in cmds if cmd == "LC_RPATH"] + list(inherited)
        changes = []
        for cmd, value in cmds:
            if cmd == "LC_ID_DYLIB":
                changes.extend(["-id", "@rpath/" + dest.name])
            elif cmd in {"LC_LOAD_DYLIB", "LC_LOAD_WEAK_DYLIB", "LC_REEXPORT_DYLIB",
                         "LC_LOAD_UPWARD_DYLIB", "LC_LAZY_LOAD_DYLIB"}:
                dep = self.resolve(value, src, executable, rpaths)
                if dep is not None:
                    mapped = self.copy_macho(dep, executable=executable, inherited=rpaths)
                    relative = os.path.relpath(mapped, dest.parent)
                    changes.extend(["-change", value, "@loader_path/" + relative])
            elif cmd == "LC_RPATH" and not system(value):
                # All non-system libraries use explicit @loader_path now.
                changes.extend(["-delete_rpath", value])
        if changes:
            run("install_name_tool", *changes, dest)
        run("codesign", "--force", "--sign", "-", dest)
        return dest


def upstream_tool(name, tag, tools, token):
    repo = f"quietvoid/{name}"
    asset = f"{name}-{tag}-universal-macOS.zip"
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/releases/tags/{tag}",
                                 headers={"User-Agent": "Media-Buddy-build",
                                          "Accept": "application/vnd.github+json"})
    if token:
        req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=60) as response:
        release = json.load(response)
    [entry] = [a for a in release["assets"] if a["name"] == asset]
    digest = entry.get("digest", "")
    url = f"https://github.com/{repo}/releases/download/{tag}/{asset}"
    if not re.fullmatch("sha256:[0-9a-f]{64}", digest) or entry["browser_download_url"] != url:
        raise RuntimeError(f"Missing validated release digest: {asset}")
    with tempfile.TemporaryDirectory() as work:
        archive = Path(work) / asset
        with urllib.request.urlopen(url, timeout=90) as response, archive.open("wb") as file:
            shutil.copyfileobj(response, file)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != digest[7:]:
            raise RuntimeError(f"Checksum mismatch: {asset}")
        with zipfile.ZipFile(archive) as z:
            [member] = [n for n in z.namelist() if Path(n).name == name and not n.endswith("/")]
            target = tools / "bin" / name
            target.write_bytes(z.read(member))
            target.chmod(0o755)
            assert "arm64" in out("lipo", "-archs", target).split()
            run("codesign", "--force", "--sign", "-", target)
            for member in z.namelist():
                if Path(member).name.lower().startswith(("license", "copying", "notice")) and not member.endswith("/"):
                    (tools / "notices" / f"{name}-{Path(member).name}").write_bytes(z.read(member))
    return {"name": name, "version": tag, "url": url, "sha256": digest[7:]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tools", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    tools = args.tools.resolve()
    (tools / "bin").mkdir(parents=True)
    notices = tools / "notices"
    notices.mkdir()
    cellar = Path(out("brew", "--cellar")).resolve()
    kegs = set()
    for formula, names in (("ffmpeg-full", ("ffmpeg", "ffprobe")),
                           ("mkvtoolnix", ("mkvmerge", "mkvextract", "mkvpropedit")),
                           ("mpv", ("mpv",))):
        prefix = Path(out("brew", "--prefix", formula)).resolve()
        bundle = Bundle(tools / formula, cellar, notices)
        for name in names:
            src = prefix / "bin" / name
            target = bundle.copy_macho(src, bundle.base / "bin" / name)
            (tools / "bin" / name).symlink_to(os.path.relpath(target, tools / "bin"))
        kegs.update(bundle.kegs)
    # ExifTool's full Perl modules (including optional Brotli/JXL support).
    prefix = Path(out("brew", "--prefix", "exiftool")).resolve()
    bundle = Bundle(tools / "exiftool-package", cellar, notices)
    bundle.note(prefix / "libexec/bin/exiftool")
    # Native Perl extensions are copied/relocated by copy_macho below.
    # Do not first populate them as read-only duplicates with copytree.
    staged_perl = bundle.base / "libexec"
    shutil.copytree(prefix / "libexec", staged_perl, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("*.bundle"))
    # copytree preserves directory modes too. Make only the staging tree
    # owner-writable before adding or rewriting native modules.
    for directory, _, _ in os.walk(staged_perl):
        directory = Path(directory)
        directory.chmod(directory.stat().st_mode | stat.S_IWUSR | stat.S_IXUSR)
    for src in (prefix / "libexec").rglob("*.bundle"):
        dest = staged_perl / src.relative_to(prefix / "libexec")
        bundle.copy_macho(src, dest)
    wrapper = tools / "bin/exiftool"
    wrapper.write_text('#!/bin/sh\nset -eu\nroot="$(CDPATH= cd -- "$(dirname -- "$0")/../exiftool-package/libexec" && pwd)"\n'
                       'export PERL5LIB="$root/lib/perl5"\nexec /usr/bin/perl "$root/bin/exiftool" "$@"\n')
    wrapper.chmod(0o755)
    kegs.update(bundle.kegs)
    sources = [upstream_tool("dovi_tool", "2.3.4", tools, os.environ.get("GITHUB_TOKEN")),
               upstream_tool("hdr10plus_tool", "1.7.2", tools, os.environ.get("GITHUB_TOKEN"))]
    formulae = sorted({p.parent.name for p in kegs})
    report = {"brew": json.loads(out("brew", "info", "--json=v2", *formulae)),
              "bundled_kegs": [str(p.relative_to(cellar)) for p in sorted(kegs)],
              "upstream_tools": sources}
    for path in (args.report, notices / "tool-sources.json"):
        path.write_text(json.dumps(report, indent=2) + "\n")
    print("Bundled all nine tools")


if __name__ == "__main__":
    main()
