"""Read-only discovery of developed masters, preserving logical paths."""
from pathlib import Path
from linked_media_walk import linked_walk
from photo_scan import excluded

def discover(root, archive, on_error=None):
    groups = {}
    for folder, dirs, files in linked_walk(root, on_error=on_error):
        p = Path(folder)
        if p.name.casefold() == 'master':
            dirs[:] = []
            masters = [p / n for n in files if Path(n).suffix.lower() == '.jxl' and not n.endswith('.edit-stage.jxl')]
            if masters:
                groups[p.parent] = masters
        else:
            dirs[:] = [n for n in dirs if n.casefold() == 'master' or not excluded(n, archive)]
    return groups
