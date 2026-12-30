"""Compile private api_key_vault.py to a Nuitka extension module.

Usage: python -m pip install nuitka
       python build_api_key_vault.py
"""
from pathlib import Path
import subprocess
import sys

root = Path(__file__).resolve().parent
source = root / 'api_key_vault.py'
if not source.is_file():
    raise SystemExit('Missing api_key_vault.py: copy api_key_vault_template.py and fill locally.')
result = subprocess.run([
    sys.executable, '-m', 'nuitka', '--module', '--output-dir=' + str(root / 'vault_build'),
    str(source),
], cwd=root, check=False)
if result.returncode:
    raise SystemExit(result.returncode)
print('Build completed. Copy the generated api_key_vault*.pyd or *.so next to api_keys.py.')
print('Do not distribute api_key_vault.py or vault_build source/intermediate files.')
