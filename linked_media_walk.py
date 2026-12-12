"""Link-aware media discovery; preserve logical paths, never modify files."""
import os
import warnings
from pathlib import Path


def _identity(folder):
    resolved = folder.resolve(strict=True)
    stat = folder.stat()
    return (stat.st_dev, stat.st_ino) if stat.st_ino else os.path.normcase(str(resolved))


def linked_walk(root: Path, *, unique=False, recursive=True, on_error=None):
    """Top-down walk with mutable dirs, ancestor cycle protection and optional
    physical-directory deduplication. Separate aliases are preserved by default.
    """
    root = Path(root)
    stack = [(root, frozenset())]
    seen = set()
    def report(exc):
        if on_error is not None:
            on_error(exc)
        else:
            warnings.warn(str(exc), RuntimeWarning, stacklevel=2)
    while stack:
        folder, ancestors = stack.pop()
        try:
            identity = _identity(folder)
            if identity in ancestors or (unique and identity in seen):
                continue
            entries = sorted(folder.iterdir(), key=lambda p: (p.name.casefold(), p.name))
        except (OSError, RuntimeError) as exc:
            report(exc)
            continue
        seen.add(identity)
        branch = ancestors | {identity}
        dirs, files = [], []
        for entry in entries:
            try:
                if entry.is_dir():
                    if recursive and _identity(entry) not in branch:
                        dirs.append(entry.name)
                elif entry.is_file():
                    files.append(entry.name)
                elif entry.is_symlink():
                    report(OSError(f'Broken link: {entry}'))
            except (OSError, RuntimeError) as exc:
                report(exc)
        yield str(folder), dirs, files
        for name in reversed(dirs):
            stack.append((folder / name, branch))


def linked_files(root: Path, **options):
    for folder, _, files in linked_walk(root, **options):
        for name in files:
            yield Path(folder) / name


def linked_dirs(root: Path, **options):
    for folder, _, _ in linked_walk(root, **options):
        path = Path(folder)
        if path != Path(root):
            yield path
