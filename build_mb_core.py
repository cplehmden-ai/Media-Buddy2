"""Build mb_core from your private existing api_key_vault.py (Nuitka)."""
from pathlib import Path
import subprocess
import sys
import shutil

root = Path(__file__).resolve().parent
private = root / 'api_key_vault.py'
temporary = root / 'mb_core.py'
if not private.is_file():
    raise SystemExit('Private api_key_vault.py missing; copy it locally from your private Test 129a source.')
if temporary.exists():
    raise SystemExit('mb_core.py already exists; refusing to overwrite it.')
try:
    shutil.copyfile(private, temporary)
    subprocess.run([sys.executable, '-m', 'nuitka', '--module',
                    '--output-dir=' + str(root / 'vault_build'), str(temporary)],
                   cwd=root, check=True)
    candidates = sorted((root / 'vault_build').glob('mb_core*.pyd')) + sorted((root / 'vault_build').glob('mb_core*.so'))
    if not candidates:
        raise SystemExit('Compilation finished but no mb_core extension found.')
    target = root / candidates[0].name
    shutil.copy2(candidates[0], target)
    print('Created:', target)
    print('After verification, remove the old api_key_vault*.pyd from the release.')
finally:
    temporary.unlink(missing_ok=True)
