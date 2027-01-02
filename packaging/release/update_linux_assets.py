"""Replace only the two verified Linux DEBs in an existing mutable release."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import quote, urlencode

from release import (
    PLATFORMS, api, write_api, tag_commit, release_version,
    sha256, read_original_checksum,
)
from recover import pages

LINUX = {
    "x64": ("linux-x64", "amd64", "build_linux_installer.yml"),
    "arm64": ("linux-arm64", "arm64", "build_linux_arm64_installer.yml"),
}


def numeric_run(value):
    value = value.strip()
    if re.fullmatch(r"[1-9][0-9]*", value):
        return value
    if match := re.fullmatch(r"([1-9][0-9]*)/(?:job|attempts)/[0-9]+/?", value):
        return match.group(1)
    repo = re.escape(os.environ["GITHUB_REPOSITORY"])
    match = re.fullmatch(
        rf"https://github\.com/{repo}/actions/runs/([1-9][0-9]*)(?:/(?:job|attempts)/[0-9]+)?/?(?:\?[^#]*)?(?:#.*)?",
        value, re.IGNORECASE)
    if not match:
        raise RuntimeError("Enter a numeric build run ID or its GitHub run URL")
    return match.group(1)


def release_for(version):
    tag = "v" + version
    release = api("releases/tags/" + quote(tag, safe=""))
    if release["draft"] or release["tag_name"] != tag:
        raise RuntimeError("Expected an existing published release")
    if release.get("immutable"):
        raise RuntimeError("Release is immutable; its assets cannot be replaced")
    commit = tag_commit(tag)
    if not commit:
        raise RuntimeError("Release tag does not point to a commit")
    return release, commit


def canonical_names(version):
    return {p: f"Media-Buddy-{version}-{p}.{ext}" for p, ext in PLATFORMS.items()}


def build_source(arch, requested, version):
    platform, _, filename = LINUX[arch]
    run_id = numeric_run(requested)
    r = api(f"actions/runs/{run_id}")
    w = api("actions/workflows/" + filename)
    if (str(r["id"]) != run_id or r["workflow_id"] != w["id"]
            or r["head_branch"] != "main" or r["event"] != "workflow_dispatch"
            or r["status"] != "completed" or r["conclusion"] != "success"):
        raise RuntimeError(f"Not a successful standalone {platform} main-branch run")
    sha = r["head_sha"]
    number, attempt = str(r["run_number"]), str(r["run_attempt"])
    if (not re.fullmatch(r"[0-9a-f]{40}", sha)
            or not number.isdigit() or not attempt.isdigit()):
        raise RuntimeError("Invalid run metadata")
    jobs = pages(f"actions/runs/{run_id}/jobs?filter=latest", "jobs")
    correct = [j for j in jobs if j["name"] == platform]
    if len(correct) != 1 or correct[0]["conclusion"] != "success":
        raise RuntimeError(f"Installer build job did not pass: {platform}")
    name = f"Media-Buddy-{version}-{platform}-Installer-run-{number}-attempt-{attempt}"
    matches = [a for a in pages(f"actions/runs/{run_id}/artifacts", "artifacts")
               if a["name"] == name and not a["expired"]]
    if len(matches) != 1:
        raise RuntimeError(f"Expected a single unexpired artifact: {name}")
    a = matches[0]
    return {"run_id": run_id, "run_number": number, "run_attempt": attempt,
            "sha": sha, "artifact_id": str(int(a["id"])), "artifact": name}


def prepare():
    version = release_version()
    release_for(version)
    sources = {a: build_source(a, os.environ[f"LINUX_{a.upper()}_RUN"], version) for a in LINUX}
    if sources["x64"]["sha"] != sources["arm64"]["sha"]:
        raise RuntimeError("Both Linux builds must come from the same commit")
    if sources["x64"]["run_id"] == sources["arm64"]["run_id"]:
        raise RuntimeError("Two distinct standalone runs required")
    with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as f:
        for arch, data in sources.items():
            for k, v in data.items():
                f.write(f"MB_{arch.upper()}_{k.upper()}={v}\n")
            print(f"{arch}: {data['artifact']} at {data['sha']}")


def source_env(arch):
    return {k: os.environ[f"MB_{arch.upper()}_{k.upper()}"] for k in
            ("run_id", "run_number", "run_attempt", "sha", "artifact_id", "artifact")}


def collect_linux(root, version):
    output = root / "verified"
    output.mkdir()
    items = {}
    for arch, (platform, deb_arch, _) in LINUX.items():
        s = source_env(arch)
        dirs = list((root / arch).iterdir())
        # download-artifact may extract a single artifact directly into path
        # rather than wrap it in a directory, depending on action version.
        base = root / arch
        if len(dirs) == 1 and dirs[0].is_dir() and dirs[0].name == s["artifact"]:
            base = dirs[0]
        files = list(base.rglob("*.deb"))
        original = (f"Media-Buddy-{version}-{platform}-run-{s['run_number']}"
                    f"-attempt-{s['run_attempt']}.deb")
        if len(files) != 1 or files[0].name != original:
            raise RuntimeError(f"Unexpected installer in {s['artifact']}")
        f = files[0]
        manifests = list(base.rglob("installer-build.json"))
        checksums = list(base.rglob(original + ".sha256"))
        if len(manifests) != 1 or len(checksums) != 1:
            raise RuntimeError(f"Missing or ambiguous build metadata: {s['artifact']}")
        meta, checksum = manifests[0], checksums[0]
        doc = json.loads(meta.read_text(encoding="utf-8-sig"))
        if (doc["commit"] != s["sha"] or str(doc["run_id"]) != s["run_id"]
                or str(doc["run_number"]) != s["run_number"] or doc["architecture"] != arch
                or doc.get("installer_revision") != "Linux-Build02"
                or doc.get("python_runtime") != "python-build-standalone"):
            raise RuntimeError(f"Unexpected or stale Linux Build02 metadata: {meta}")
        digest, name = read_original_checksum(checksum)
        if name != original or sha256(f) != digest:
            raise RuntimeError(f"Checksum mismatch: {original}")
        # Inspect the actual .deb metadata, even on a runner of another architecture.
        def field(k):
            return subprocess.check_output(["dpkg-deb", "-f", str(f), k], text=True).strip()
        if (field("Package"), field("Architecture"), field("Version")) != ("media-buddy", deb_arch, version):
            raise RuntimeError(f"Wrong Debian package identity: {original}")
        if re.search(r"(^|[ ,|])python3(?:[.0-9]*)(?:[ ,|(:]|$)", field("Depends")):
            raise RuntimeError("Installer still requires system Python")
        target = output / canonical_names(version)[platform]
        shutil.copyfile(f, target)
        if sha256(target) != digest:
            raise RuntimeError("Copy checksum mismatch")
        items[platform] = {
            "artifact": s["artifact"], "artifact_id": s["artifact_id"],
            "original_filename": original, "filename": target.name,
            "bytes": target.stat().st_size, "sha256": digest,
            "commit": s["sha"], "workflow_run_id": s["run_id"],
            "workflow_run_number": s["run_number"],
            "workflow_run_attempt": s["run_attempt"],
            "workflow_url": f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{s['run_id']}",
            "installer_revision": doc["installer_revision"],
            "python_runtime": doc["python_runtime"], "python": doc.get("python", ""),
        }
        print("Verified", target.name, flush=True)
    return output, items


def assets(rid):
    rows = api(f"releases/{rid}/assets?per_page=100")
    result = {a["name"]: a for a in rows}
    if len(result) != len(rows) or len(rows) >= 100:
        raise RuntimeError("Ambiguous release asset list")
    return result


def same_asset(row, digest, size):
    return (row.get("state") == "uploaded" and row.get("size") == size
            and row.get("digest") == "sha256:" + digest)


def check_asset(row, file):
    if not same_asset(row, sha256(file), file.stat().st_size):
        raise RuntimeError(f"Asset checksum/size mismatch: {row.get('name')}")


def curl(args, *, label):
    result = subprocess.run(["curl", "--silent", "--show-error", "--fail-with-body",
                             "--max-time", "900", "--header",
                             "Authorization: Bearer " + os.environ["GH_TOKEN"], *args],
                            check=False)
    if result.returncode:
        raise RuntimeError(f"{label}: curl exit {result.returncode}")


def download_small(row, destination):
    if not 0 < row["size"] < 1024 * 1024:
        raise RuntimeError(f"Unexpected release metadata size: {row['name']}")
    repo = os.environ["GITHUB_REPOSITORY"]
    curl(["--location", "--header", "Accept: application/octet-stream", "--output",
          str(destination), f"https://api.github.com/repos/{repo}/releases/assets/{int(row['id'])}"],
         label=f"Download {row['name']}")
    check_asset(row, destination)


def read_metadata(remote, work, names, original_commit):
    info, sums = work / "old-build-info.json", work / "old-SHA256SUMS.txt"
    download_small(remote["build-info.json"], info)
    download_small(remote["SHA256SUMS.txt"], sums)
    doc = json.loads(info.read_text(encoding="utf-8"))
    if doc.get("commit") != original_commit or set(doc.get("installers", {})) != set(names):
        raise RuntimeError("Build-info does not identify this original release")
    hashes = {}
    for line in sums.read_text(encoding="ascii").splitlines():
        m = re.fullmatch(r"([0-9a-f]{64})  (\S+)", line)
        if not m or m[2] in hashes:
            raise RuntimeError("Invalid or duplicate SHA256SUMS line")
        hashes[m[2]] = m[1]
    if set(hashes) != set(names.values()):
        raise RuntimeError("SHA256SUMS does not cover exactly five installers")
    for p, name in names.items():
        item = doc["installers"][p]
        if (item["filename"] != name or hashes[name] != item["sha256"]
                or not same_asset(remote[name], item["sha256"], item["bytes"])):
            raise RuntimeError(f"Existing release metadata/digest mismatch: {name}")
    return doc


def rename(row, name):
    write_api(f"releases/assets/{int(row['id'])}", "PATCH", {"name": name})


def remove(row):
    write_api(f"releases/assets/{int(row['id'])}", "DELETE")


def upload_stage(release, file, name):
    rid = int(release["id"])
    found = assets(rid).get(name)
    if found:
        if same_asset(found, sha256(file), file.stat().st_size):
            print("Reusing verified staged asset", name, flush=True)
            return
        remove(found)  # Only an exact transaction-scoped temporary asset.
    expected = f"https://uploads.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/releases/{rid}/assets"
    if release["upload_url"].split("{", 1)[0] != expected:
        raise RuntimeError("Unexpected release upload URL")
    curl(["--header", "Content-Type: application/octet-stream", "--request", "POST",
          "--upload-file", str(file), "--output", os.devnull,
          expected + "?" + urlencode({"name": name})], label=f"Stage {file.name}")
    check_asset(assets(rid)[name], file)
    print("Staged and verified", file.name, flush=True)


def rollback(rid, stage, backup):
    # The originals are not deleted until all replacements AND notes pass.
    # This also repairs a previous interruption during the rename phase.
    for name in reversed(list(backup)):
        remote = assets(rid)
        if backup[name] not in remote:
            continue
        if name in remote:
            if stage[name] in remote:
                raise RuntimeError("Ambiguous interrupted update; no originals deleted")
            rename(remote[name], stage[name])
        rename(assets(rid)[backup[name]], name)
        print("Restored original", name, flush=True)


def update(root):
    version = release_version()
    release, original_commit = release_for(version)
    rid = int(release["id"])
    names = canonical_names(version)
    canonical = set(names.values()) | {"build-info.json", "SHA256SUMS.txt"}
    output, items = collect_linux(root, version)
    update_names = [items[p]["filename"] for p in ("linux-x64", "linux-arm64")] + ["build-info.json", "SHA256SUMS.txt"]
    key = "-".join(items[p]["workflow_run_id"] for p in ("linux-x64", "linux-arm64"))
    stage = {n: f"mb-update-{key}-{n}" for n in update_names}
    backup = {n: f"mb-backup-{key}-{n}" for n in update_names}
    marker = f"<!-- media-buddy-linux-assets:{key} -->"
    remote = assets(rid)
    if set(remote) - (canonical | set(stage.values()) | set(backup.values())):
        raise RuntimeError("Unexpected extra release assets; refusing to alter the release")
    if marker in (release.get("body") or ""):
        # A previous attempt completed the switch. Verify canonical assets
        # before cleaning any transaction-scoped remnants.
        if not canonical <= set(remote):
            raise RuntimeError("Previously completed update has missing assets")
        existing = read_metadata(remote, root, names, original_commit)
        for platform, item in items.items():
            if existing["installers"][platform] != item:
                raise RuntimeError("Previously updated Linux asset provenance differs")
        print("Linux update already committed; verifying and cleaning remnants")
    else:
        if any(n in remote for n in backup.values()):
            rollback(rid, stage, backup)
        remote = assets(rid)
        if not canonical <= set(remote):
            raise RuntimeError("Original release assets are incomplete")
        existing = read_metadata(remote, root, names, original_commit)
        # Keep the original release commit/tag, but record individual origins
        # for unchanged installers as well as the two new Linux installers.
        for item in existing["installers"].values():
            item.setdefault("commit", existing["commit"])
            item.setdefault("workflow_run_id", str(existing["workflow_run_id"]))
            item.setdefault("workflow_url", existing["workflow_url"])
        existing["installers"].update(items)
        existing["release_tag_commit"] = original_commit
        (output / "build-info.json").write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
        (output / "SHA256SUMS.txt").write_text("".join(
            f"{item['sha256']}  {item['filename']}\n"
            for item in sorted(existing["installers"].values(), key=lambda i: i["filename"])), encoding="ascii")
        unchanged = {n: remote[n]["id"] for n in canonical - set(update_names)}
        # Stage all four assets and verify them before changing visible names.
        for name in update_names:
            upload_stage(release, output / name, stage[name])
        before = assets(rid)
        if any(before[n]["id"] != remote[n]["id"] or before[n].get("digest") != remote[n].get("digest")
               for n in canonical):
            raise RuntimeError("Release changed during staging; refusing to switch")
        body = release.get("body") or ""
        note = ("\n\n## Linux installer update (Build 02)\n\n"
                "Both Linux installers now include a private CPython 3.12 runtime, "
                "independent of the distribution's Python. CI installation and GUI tests "
                "passed on Ubuntu 24.04 and Debian 13. "
                "The Windows and macOS installers are unchanged.\n\n"
                "The release tag remains at its original commit; the updated installer sources "
                f"are at [commit {items['linux-x64']['commit'][:12]}]"
                f"(https://github.com/{os.environ['GITHUB_REPOSITORY']}/tree/{items['linux-x64']['commit']}). "
                "Per-installer build origins and updated SHA-256 values are included in the release assets.\n\n"
                f"{marker}\n")
        try:
            for name in update_names:
                rename(assets(rid)[name], backup[name])
                rename(assets(rid)[stage[name]], name)
            after = assets(rid)
            for name in update_names:
                check_asset(after[name], output / name)
            for name, old_id in unchanged.items():
                if after[name]["id"] != old_id or after[name]["digest"] != remote[name]["digest"]:
                    raise RuntimeError("An unrelated platform asset changed")
            if tag_commit("v" + version) != original_commit:
                raise RuntimeError("The release tag changed; aborting")
            current = api(f"releases/{rid}")
            if (current.get("body") or "") != body or current.get("immutable"):
                raise RuntimeError("Release notes or mutability changed during update")
            write_api(f"releases/{rid}", "PATCH", {"body": body + note})
            # Commit point: canonical binaries + metadata + release notes verified.
            if marker not in (api(f"releases/{rid}").get("body") or ""):
                raise RuntimeError("Updated release notes were not confirmed")
        except Exception:
            # A request can succeed even if its response is lost. Never roll
            # back a committed update merely because its final response failed.
            if marker not in (api(f"releases/{rid}").get("body") or ""):
                rollback(rid, stage, backup)
            raise
    # Delete only this transaction's temporary/backup assets, never unrelated assets.
    # Check the final canonical set and digests before removing originals.
    remote = assets(rid)
    final = read_metadata(remote, root, names, original_commit)
    for platform, item in items.items():
        if final["installers"][platform] != item:
            raise RuntimeError("Final Linux provenance mismatch; backups retained")
    if tag_commit("v" + version) != original_commit:
        raise RuntimeError("Release tag changed; backups retained")
    for temp in (*stage.values(), *backup.values()):
        if temp in remote:
            remove(remote[temp])
    if set(assets(rid)) != canonical:
        raise RuntimeError("Unexpected final release asset set")
    print(f"Updated both Linux assets: {release['html_url']}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "update"))
    parser.add_argument("--root", type=Path)
    args = parser.parse_args()
    if args.action == "prepare":
        prepare()
    else:
        if args.root is None:
            parser.error("--root required")
        update(args.root)
