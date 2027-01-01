"""Remove only the configured Media-Buddy MQTT credential during opt-in uninstall."""
from pathlib import Path
import os
import sys


def main():
    if sys.platform != "win32":
        return 2
    root = Path(os.environ["LOCALAPPDATA"]) / "Media-Buddy"
    config = root / "Media-Buddy.json"
    # Never read a redirected profile directory or configuration file.
    if root.is_symlink() or root.is_junction() or config.is_symlink():
        return 2
    if not config.is_file():
        return 0
    try:
        from mqtt_configuration import read_config, _keyring, _remove_password
        cfg = read_config(config)
        if cfg["CredentialId"]:
            _remove_password(cfg, _keyring())
    except Exception:
        # Never print credential data or identities.
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
