"""Translate a folder selected on this computer into a registered source path.
No scanning of other media sources, no resolution of symlinks or junctions.
"""
import os
from pathlib import PureWindowsPath,PurePosixPath
from library_paths import component


def path_class(windows=None):
    if windows is None:windows=os.name=='nt'
    return PureWindowsPath if windows else PurePosixPath


def local_parts(root,selected,windows=None):
    """Return logical components below a local source, or None if outside.
    Compare complete components; preserve the selected spelling. Windows
    supports UNC and case-insensitive paths, POSIX is case-sensitive.
    """
    cls=path_class(windows)
    a=cls(root);b=cls(selected)
    if not a.is_absolute() or not b.is_absolute() or '..' in a.parts or '..' in b.parts:
        return None
    try:parts=b.relative_to(a).parts
    except ValueError:return None
    try:return tuple(component(p) for p in parts)
    except ValueError:return None


def local_destination(root,parts,windows=None):
    cls=path_class(windows)
    p=cls(root)
    if not p.is_absolute() or '..' in p.parts:raise ValueError('Invalid local source path')
    return str(p.joinpath(*(component(x) for x in parts)))


def matching_roots(selected,roots,windows=None):
    """All equally most-specific matches, with source identity and exact
    relative components. Never silently choose an ambiguous source."""
    found=[]
    for source,root in roots:
        if not root:continue
        rel=local_parts(root,selected,windows)
        if rel is not None:found.append((source,rel))
    if not found:return []
    shortest=min(len(parts) for source,parts in found)
    return [(source,parts) for source,parts in found if len(parts)==shortest]


def universal_windows_path(path):
    """Translate a mapped Windows network drive to UNC if possible.
    A failure is not an error: explicit local source mappings still work.
    No network discovery, only the mapping already known to Windows.
    """
    if os.name!='nt':return path
    p=PureWindowsPath(path)
    if not p.is_absolute() or p.drive.startswith('\\\\'):return path
    try:
        import ctypes
        from ctypes import wintypes
        mpr=ctypes.WinDLL('mpr')
        get=mpr.WNetGetUniversalNameW
        get.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.LPVOID,ctypes.POINTER(wintypes.DWORD)]
        get.restype=wintypes.DWORD
        size=wintypes.DWORD(0)
        if get(str(p),1,None,ctypes.byref(size))!=234 or not 0<size.value<=65536:return path
        buf=ctypes.create_string_buffer(size.value)
        if get(str(p),1,buf,ctypes.byref(size))!=0:return path
        value=ctypes.cast(buf,ctypes.POINTER(ctypes.c_wchar_p)).contents.value
        return value or path
    except (OSError,ValueError,TypeError):
        return path
