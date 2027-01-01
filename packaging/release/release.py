"""Publish only the five verified Media-Buddy installer artifacts from one run."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import time
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]
PLATFORMS = {
    "windows-x64-Setup": "exe",
    "windows-arm64-hybrid-Setup": "exe",
    "linux-x64": "deb",
    "linux-arm64": "deb",
    "macOS-arm64": "dmg",
}


def release_version():
    version = os.environ["RELEASE_VERSION"]
    source_version = runpy.run_path(str(ROOT / "version.py"))["FILE_VERSION"]
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+", version) or version != source_version:
        raise RuntimeError(f"Requested version {version!r} does not match FILE_VERSION {source_version!r}")
    if os.environ["GITHUB_REF"] != "refs/heads/main":
        raise RuntimeError("Public releases must be dispatched from main")
    return version


def api(path, *, missing=False):
    repo = os.environ["GITHUB_REPOSITORY"]
    request = Request(f"https://api.github.com/repos/{repo}/{path}",
                      headers={"Accept": "application/vnd.github+json",
                               "Authorization": "Bearer " + os.environ["GH_TOKEN"],
                               "User-Agent": "Media-Buddy-release"})
    try:
        with urlopen(request, timeout=60) as response:
            return json.load(response)
    except HTTPError as exc:
        if missing and exc.code == 404:
            return None
        raise


def tag_commit(tag):
    ref = api("git/ref/tags/" + quote(tag, safe=""), missing=True)
    if ref is None:
        return None
    target = ref["object"]
    # Also handle an annotated tag without assuming that tag object SHA
    # equals the commit SHA. Never move or overwrite an existing tag.
    for _ in range(5):
        if target["type"] == "commit":
            return target["sha"]
        if target["type"] != "tag":
            break
        target = api("git/tags/" + target["sha"])["object"]
    raise RuntimeError(f"Not a commit tag: {tag}")


def source_context(key):
    return os.environ.get("MB_SOURCE_" + key) or os.environ["GITHUB_" + key]


def marker():
    return f"<!-- media-buddy-build:{source_context('RUN_ID')}:{source_context('SHA')} -->"


def find_release(tag):
    # Drafts may have a temporary untagged identity. Match our unique run
    # marker as well as the final tag, without adopting unrelated drafts.
    matches = []
    for page in range(1, 101):
        releases = api(f"releases?per_page=100&page={page}")
        matches.extend(r for r in releases if r["tag_name"] == tag or (
            r.get("draft") and marker() in (r.get("body") or "")))
        if len(releases) < 100:
            break
    else:
        raise RuntimeError("Release list unexpectedly large")
    if len(matches) > 1:
        raise RuntimeError(f"Multiple matching releases for {tag}; refusing to choose")
    return matches[0] if matches else None


def assert_owned(release):
    if marker() not in (release.get("body") or ""):
        raise RuntimeError("Release already exists and belongs to a different run. No changes made.")


def preflight():
    version = release_version()
    tag = "v" + version
    existing = find_release(tag)
    if existing is not None:
        assert_owned(existing)
        if not existing["draft"]:
            raise RuntimeError(f"Release {tag} is already public")
    target = tag_commit(tag)
    if target is not None and (target != source_context("SHA") or existing is None):
        raise RuntimeError(f"Tag {tag} already exists. Refusing to overwrite it.")
    print(f"Release {tag} verified for commit {source_context('SHA')}")


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def read_original_checksum(path):
    line = path.read_text(encoding="utf-8-sig").strip()
    match = re.fullmatch(r"([0-9a-fA-F]{64})[ \t]+\*?([^\r\n]+)", line)
    if not match:
        raise RuntimeError(f"Invalid checksum file: {path}")
    return match.group(1).lower(), match.group(2)


def collect(artifacts, output):
    version = release_version()
    run_id = source_context("RUN_ID")
    run_number = source_context("RUN_NUMBER")
    commit = source_context("SHA")
    output.mkdir(parents=True, exist_ok=False)
    directories = [p for p in artifacts.iterdir() if p.is_dir()]
    if len(directories) != 5:
        raise RuntimeError(f"Expected 5 separately downloaded tested artifacts, got {len(directories)}")
    seen = set()
    hashes = {}
    evidence = {}
    for directory in directories:
        if not directory.name.startswith("Media-Buddy-") or "-Installer-run-" not in directory.name:
            raise RuntimeError(f"Not a final tested artifact: {directory.name}")
        candidates = [p for p in directory.rglob("*")
                      if p.is_file() and p.suffix.lower() in (".exe", ".deb", ".dmg")]
        if len(candidates) != 1:
            raise RuntimeError(f"Expected exactly one installer in {directory.name}")
        source = candidates[0]
        platform = next((p for p, ext in PLATFORMS.items() if re.fullmatch(
            rf"Media-Buddy-{re.escape(version)}-{re.escape(p)}-run-{re.escape(run_number)}-attempt-[1-9][0-9]*\.{ext}",
            source.name)), None)
        if platform is None or platform in seen:
            raise RuntimeError(f"Wrong or duplicate platform/version/run: {source.name}")
        seen.add(platform)
        manifest_files = list(directory.rglob("installer-build.json"))
        if len(manifest_files) != 1:
            raise RuntimeError(f"Build metadata missing or ambiguous: {directory.name}")
        manifest = json.loads(manifest_files[0].read_text(encoding="utf-8-sig"))
        if (manifest.get("commit") != commit or str(manifest.get("run_id")) != run_id
                or str(manifest.get("run_number")) != run_number):
            raise RuntimeError(f"Stale or mismatched build metadata: {directory.name}")
        checksums = list(directory.rglob(source.name + ".sha256"))
        if len(checksums) != 1:
            raise RuntimeError(f"Expected one checksum for {source.name}")
        expected, original = read_original_checksum(checksums[0])
        if original != source.name or sha256(source) != expected:
            raise RuntimeError(f"Installer SHA-256 mismatch: {source.name}")
        target = output / f"Media-Buddy-{version}-{platform}.{PLATFORMS[platform]}"
        shutil.copyfile(source, target)
        if sha256(target) != expected:
            raise RuntimeError(f"Copied installer checksum mismatch: {target.name}")
        hashes[target.name] = expected
        evidence[platform] = {"artifact": directory.name, "original_filename": source.name,
                              "filename": target.name, "bytes": target.stat().st_size,
                              "sha256": expected}
        if platform == "macOS-arm64":
            sources = list(directory.rglob("tool-sources.json"))
            if len(sources) != 1:
                raise RuntimeError("Missing macOS bundled tool source inventory")
            evidence[platform]["bundled_tool_sources"] = json.loads(sources[0].read_text(encoding="utf-8-sig"))
        print(f"Verified {target.name}", flush=True)
    if seen != set(PLATFORMS):
        raise RuntimeError(f"Incomplete release: {seen}")
    (output / "SHA256SUMS.txt").write_text("".join(
        f"{digest}  {name}\n" for name, digest in sorted(hashes.items())), encoding="ascii")
    # Keep CI traceability without exposing any secret values.
    (output / "build-info.json").write_text(json.dumps({
        "version": version, "commit": commit, "workflow_run_id": run_id,
        "workflow_url": f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{run_id}",
        "installers": evidence}, indent=2) + "\n", encoding="utf-8")


def release_notes(version):
    return f"""# Media-Buddy V{version}

Media-Buddy processes videos, audio, photos and metadata for media libraries.

## Downloads

| Platform | Installer | Validation |
| --- | --- | --- |
| Windows x64 | EXE | CI tested; established x64 target |
| Windows 11 ARM64 | EXE (hybrid: x64 application runtime, native video tools) | CI tested; experimental |
| Linux x64 | DEB (Ubuntu 24.04 / compatible distributions) | CI tested; established x64 target |
| Linux ARM64 | DEB (Ubuntu 24.04 / compatible distributions) | CI tested; experimental |
| macOS 15+ Apple Silicon | DMG | CI tested; experimental |

- Windows: run Setup, with optional downloads for missing media tools.
- Linux: install the DEB with your package manager and launch Media-Buddy from the application menu.
- macOS: open the DMG and drag Media-Buddy to Applications. This build is ad-hoc signed, not Apple-notarized.
- PhotoLab AI models are downloaded separately when first required; previously verified local models are reused.
- Program updates preserve user data. Verify downloads using `SHA256SUMS.txt`.

Source and documentation are available in this repository. For more information see https://buddytools.de/media-buddy-v2/.

{marker()}
"""


def write_api(path, method, data=None):
    repo = os.environ["GITHUB_REPOSITORY"]
    request = Request(f"https://api.github.com/repos/{repo}/{path}",
                      data=json.dumps(data).encode() if data is not None else None,
                      method=method, headers={"Accept": "application/vnd.github+json",
                      "Authorization": "Bearer " + os.environ["GH_TOKEN"],
                      "Content-Type": "application/json", "User-Agent": "Media-Buddy-release"})
    with urlopen(request, timeout=60) as response:
        raw = response.read()
        return json.loads(raw) if raw else None


def upload_assets(release, files):
    rid = int(release["id"])
    remote = api(f"releases/{rid}/assets?per_page=100")
    if any(r["name"] not in {p.name for p in files} for r in remote):
        raise RuntimeError("Unexpected assets in draft; refusing to alter it")
    for p in files:
        matches = [r for r in remote if r["name"] == p.name]
        if len(matches) > 1:
            raise RuntimeError("Duplicate remote asset")
        if matches:
            r = matches[0]
            if (r.get("state") == "uploaded" and r["size"] == p.stat().st_size
                    and r.get("digest") == "sha256:" + sha256(p)):
                print(f"Reusing verified asset {p.name}", flush=True)
                continue
            write_api(f"releases/assets/{int(r['id'])}", "DELETE")
        repo = os.environ["GITHUB_REPOSITORY"]
        url = f"https://uploads.github.com/repos/{repo}/releases/{rid}/assets?" + urlencode({"name": p.name})
        # Stream large installers from disk; never put the whole DMG into RAM.
        # No automatic retry of POST: a rerun reconciles assets by ID/digest.
        result = subprocess.run(["curl", "--fail-with-body", "--silent", "--show-error", "--max-time", "900",
                        "--header", "Authorization: Bearer " + os.environ["GH_TOKEN"],
                        "--header", "Content-Type: application/octet-stream",
                        "--request", "POST", "--upload-file", str(p), "--output", os.devnull, url], check=False)
        if result.returncode:
            raise RuntimeError(f"Asset upload failed: {p.name}, curl exit {result.returncode}")
        print(f"Uploaded {p.name}", flush=True)


def check_remote_assets(release, files):
    remote = api(f"releases/{release['id']}/assets?per_page=100")
    by_name = {r["name"]: r for r in remote}
    if set(by_name) != {p.name for p in files} or len(remote) != len(files):
        raise RuntimeError("Remote draft asset list differs from the verified release files")
    for p in files:
        r = by_name[p.name]
        if (r.get("state") != "uploaded" or r["size"] != p.stat().st_size
                or r.get("digest") != "sha256:" + sha256(p)):
            raise RuntimeError(f"Remote asset size/digest mismatch: {p.name}")


def publish(output):
    version = release_version()
    tag = "v" + version
    sha = source_context("SHA")
    expected = {f"Media-Buddy-{version}-{p}.{ext}" for p, ext in PLATFORMS.items()}
    expected |= {"SHA256SUMS.txt", "build-info.json"}
    files = sorted(output.iterdir())
    if {p.name for p in files} != expected or not all(p.is_file() for p in files):
        raise RuntimeError("Release file set not exactly as expected")
    existing = find_release(tag)
    if existing:
        assert_owned(existing)
        if existing.get("target_commitish") != sha:
            raise RuntimeError("Existing draft targets a different commit")
    target = tag_commit(tag)
    if target is not None and (target != sha or existing is None):
        raise RuntimeError("Refusing to overwrite or reuse unrelated existing tag")
    if existing and not existing["draft"]:
        # An interrupted runner could have published just before losing its
        # connection. Verify rather than modifying the public release.
        check_remote_assets(existing, files)
        if tag_commit(tag) != sha:
            raise RuntimeError("Published tag points to wrong commit")
        print(f"Release already published and verified: {existing['html_url']}")
        return
    if existing is None:
        # REST create returns the numeric ID even when no public tag exists.
        existing = write_api("releases", "POST", {
            "tag_name": tag, "target_commitish": sha, "name": f"Media-Buddy V{version}",
            "body": release_notes(version), "draft": True, "prerelease": False})
    assert_owned(existing)
    if not existing["draft"] or existing.get("target_commitish") != sha:
        raise RuntimeError("Unexpected draft release state")
    rid = int(existing["id"])
    upload_assets(existing, files)
    check_remote_assets(existing, files)
    target = tag_commit(tag)
    if target is not None and target != sha:
        raise RuntimeError("Release tag changed before publishing; aborting")
    current = api(f"releases/{rid}")
    assert_owned(current)
    if not current["draft"] or current.get("target_commitish") != sha:
        raise RuntimeError("Draft changed before publishing")
    write_api(f"releases/{rid}", "PATCH", {"tag_name": tag, "target_commitish": sha,
               "draft": False, "prerelease": False, "make_latest": "true"})
    for _ in range(5):
        final = api(f"releases/{rid}", missing=True)
        if final and not final["draft"] and final["tag_name"] == tag and tag_commit(tag) == sha:
            print(f"Published {final['html_url']}", flush=True)
            if os.environ.get("GITHUB_STEP_SUMMARY"):
                with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
                    summary.write(f"## Published [{tag}]({final['html_url']})\n\n"
                                  "All five platform builds and their SHA-256 checks passed.\n")
            return
        time.sleep(2)
    raise RuntimeError("Could not verify published release/tag")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("preflight")
    collector = sub.add_parser("collect")
    collector.add_argument("--artifacts", type=Path, required=True)
    collector.add_argument("--output", type=Path, required=True)
    publisher = sub.add_parser("publish")
    publisher.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.action == "preflight":
        preflight()
    elif args.action == "collect":
        collect(args.artifacts, args.output)
    else:
        publish(args.output)


if __name__ == "__main__":
    main()
