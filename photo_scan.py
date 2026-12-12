"""Read-only photo discovery using logical link-aware paths."""
from pathlib import Path
import re
from linked_media_walk import linked_walk
from dataclasses import dataclass

from photo_formats import RAW_EXT, JPEG_EXT, IMAGE_EXT, kind, is_raw

def excluded(name, archive=None):
    if archive and name.casefold() in {archive[k].casefold() for k in ("Raw","Original")}: return True
    return name.casefold() in {'original','originals','raw','org','master','sw_master','sepia_master'} or bool(re.fullmatch(r'(?:(?:sw|sepia)_)?\d+(?:x\d+)?', name, re.I))

@dataclass(frozen=True)
class Photo:
    source: Path
    companions: tuple = ()

def scan(root, archive=None):
    if archive is None:
        from photo_archive import current
        archive=current()
    root = Path(root)
    if not root.is_dir():
        raise ValueError(str(root))
    photos, skipped, errors = [], [], []
    for folder, dirs, files in linked_walk(root, on_error=lambda e: errors.append(str(e))):
        folder = Path(folder)
        for name in dirs[:]:
            if excluded(name, archive):
                skipped.append(folder / name)
                dirs.remove(name)
        groups = {}
        for name in files:
            p = folder / name
            if kind(p):
                groups.setdefault(p.stem.casefold(), []).append(p)
        for group in groups.values():
            raw = [p for p in group if is_raw(p)]
            jpeg = [p for p in group if kind(p)=='jpeg']
            if len(raw) == 1 and len(jpeg) == 1:
                photos.append(Photo(raw[0], tuple(jpeg)))
                group = [p for p in group if p not in raw + jpeg]
            elif raw and jpeg:
                errors.append(str(folder / group[0].stem) + ': ambiguous RAW/JPEG group')
            photos.extend(Photo(p) for p in group)
    return photos, skipped, errors
