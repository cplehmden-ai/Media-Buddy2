"""Archive original directory entries without replacing or changing contents."""
from app_paths import DATA_ROOT
from photo_formats import is_raw
from pathlib import Path
import os
DEFAULTS={'Enabled':True,'Raw':'Raw','Original':'Original'}
def settings(c):
    c={**DEFAULTS,**c}
    from photo_naming import clean
    import re
    for k in ('Raw','Original'):
        s=c[k]
        if not isinstance(s,str) or clean(s)!=s or s in ('.','..') or re.fullmatch(r'(?:(?:sw|sepia)_)?(?:master|\d+(?:x\d+)?)',s,re.I): raise ValueError('Invalid photo archive folder: '+str(s))
    if c['Raw'].casefold()==c['Original'].casefold(): raise ValueError('Photo archive folders must differ')
    return c

def current():
    from configuration_store import effective
    return settings(effective((DATA_ROOT / 'Media-Buddy.json')).get('PhotoArchive',{}))

def archive(photo,cfg,log):
    from photo_scan import RAW_EXT
    if not cfg['Enabled']: return
    pairs=[]
    for src in (photo.source,*photo.companions):
        folder=src.parent/cfg['Raw' if is_raw(src) else 'Original']; dst=folder/src.name
        if folder.is_symlink() or getattr(folder,'is_junction',lambda:False)(): raise ValueError(f'Linked archive directory: {folder}')
        if folder.exists() and not folder.is_dir(): raise ValueError(f'Invalid archive directory: {folder}')
        if dst.exists() or dst.is_symlink() or (folder.exists() and any(x.name.casefold()==dst.name.casefold() for x in folder.iterdir())): raise FileExistsError(str(dst))
        if not src.is_file(): raise ValueError(f'Missing original: {src}')
        # Moving relative symbolic links can change their meaning. Preserve them in place.
        if src.is_symlink(): raise ValueError(f'Original symbolic link preserved: {src}')
        pairs.append((src,dst))
    created=[]
    try:
        for src,dst in pairs:
            dst.parent.mkdir(exist_ok=True)
            if dst.parent.is_symlink() or getattr(dst.parent,'is_junction',lambda:False)(): raise ValueError(f'Linked archive directory: {dst.parent}')
            os.link(src,dst); created.append((src,dst))
            if not src.samefile(dst): raise ValueError('Archive identity verification failed')
    except BaseException:
        for src,dst in created:
            if src.exists() and src.samefile(dst): dst.unlink()
        raise
    # All archive entries exist before any source entry is removed.
    for src,dst in created:
        if not src.samefile(dst): raise ValueError('Original identity changed')
        src.unlink(); log(f'Archived original: {src} -> {dst}')
