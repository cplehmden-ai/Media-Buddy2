"""Resolve existing, verified installer artifacts from a completed release run."""
import os
import re
from release import api, release_version, find_release, assert_owned, preflight


def pages(path, key):
    all_items = []
    for i in range(1, 101):
        sep = '&' if '?' in path else '?'
        items = api(f'{path}{sep}per_page=100&page={i}')[key]
        all_items.extend(items)
        if len(items) < 100:
            return all_items
    raise RuntimeError('Unexpectedly many API results')


def prepare():
    version = release_version()
    run_id = os.environ['SOURCE_RUN_ID'].strip()
    if not re.fullmatch(r'[1-9][0-9]*', run_id):
        raise RuntimeError('Provide the numeric ID of the original release workflow run')
    run = api(f'actions/runs/{run_id}')
    workflow = api('actions/workflows/release_media_buddy.yml')
    if (str(run['id']) != run_id or run['workflow_id'] != workflow['id']
            or run['head_branch'] != 'main' or run['event'] != 'workflow_dispatch'
            or run['status'] != 'completed' or run['conclusion'] not in ('failure', 'success', 'cancelled')):
        raise RuntimeError('Source must be a completed main-branch Release Media-Buddy run')
    sha = run['head_sha']; number = str(run['run_number'])
    if not re.fullmatch(r'[0-9a-f]{40}', sha) or not number.isdigit():
        raise RuntimeError('Invalid source run metadata')
    jobs = pages(f'actions/runs/{run_id}/jobs?filter=latest', 'jobs')
    required = ('macos-arm64','windows-x64','linux-x64','linux-arm64','build-x64-runtime','verify-arm64')
    for name in required:
        matched = [j for j in jobs if j['name'].split(' / ')[-1] == name]
        if len(matched) != 1 or matched[0]['conclusion'] != 'success':
            raise RuntimeError(f'Source job not uniquely successful: {name}')
    artifacts = pages(f'actions/runs/{run_id}/artifacts', 'artifacts')
    ids = []
    for platform in ('windows-x64','linux-x64','linux-arm64','macOS-arm64','windows-arm64-hybrid'):
        prefix = 'Media-Buddy-' + ('' if platform == 'windows-arm64-hybrid' else version + '-') + platform
        pattern = rf'{re.escape(prefix)}-Installer-run-{number}-attempt-([1-9][0-9]*)'
        options = [a for a in artifacts if not a['expired'] and re.fullmatch(pattern, a['name'])]
        if len(options) != 1:
            raise RuntimeError(f'Expected exactly one unexpired final artifact for {platform}, found {len(options)}')
        a = options[0]
        print(f'{platform}: {a["name"]} (ID {a["id"]})', flush=True)
        ids.append(str(int(a['id'])))
    if len(set(ids)) != 5:
        raise RuntimeError('Artifact IDs are not distinct')
    values = {'MB_SOURCE_RUN_ID':run_id,'MB_SOURCE_RUN_NUMBER':number,'MB_SOURCE_SHA':sha,
              'RECOVERY_ARTIFACT_IDS':','.join(ids)}
    os.environ.update(values)
    existing = find_release('v'+version)
    if existing is None:
        raise RuntimeError('Original release draft not visible; refusing to create a duplicate in recovery mode')
    assert_owned(existing)
    if existing.get('target_commitish') != sha:
        raise RuntimeError('Original release targets a different commit')
    if existing['draft']:
        preflight()
    with open(os.environ['GITHUB_ENV'], 'a', encoding='utf-8') as f:
        for k,v in values.items():
            f.write(f'{k}={v}\n')
    print(f'Recovering release for original commit {sha}', flush=True)


if __name__ == '__main__':
    prepare()
