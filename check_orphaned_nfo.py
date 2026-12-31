"""Conservative, read-only scan; explicit, revalidated deletion of NFOs only."""
from app_paths import DATA_ROOT
from pathlib import Path
from dataclasses import dataclass
import argparse
import hashlib
import re
import xml.etree.ElementTree as ET
import nfo_reader
from config_manager import _read_json, ConfigError
from linked_media_walk import linked_walk
from split_multi_episode_nfo import split_episode_blocks, episode_numbers

SUFFIX = re.compile(r'-S(\d{2,})E(\d{2,})$', re.I)
PROTECTED = {'tvshow','movie','artist','album','season','set','collection','musicvideo','folder'}

@dataclass(frozen=True)
class Candidate:
    path: Path
    kind: str
    identity: tuple


def extensions():
    values = _read_json(DATA_ROOT / 'Media-Buddy.json').get('FileExtensions')
    if not isinstance(values,list) or not values or not all(isinstance(v,str) and v.lstrip('*.') for v in values):
        raise ConfigError('Invalid FileExtensions')
    return {'.'+v.lstrip('*.').casefold() for v in values} | {'.stub'}


def identity(p):
    s=p.stat()
    return (str(p.resolve(strict=True)),s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,hashlib.sha256(p.read_bytes()).digest())


def inspect(p):
    text=nfo_reader.read_text(p)
    try:
        root=nfo_reader.fromstring(text)
    except ET.ParseError:
        _,blocks=split_episode_blocks(text)
        if len(blocks)<2: raise
        # Validate the entire document, not just matching fragments.
        clean=re.sub(r'<\?xml\s+[^?]*\?>','',text,flags=re.I)
        wrapper=nfo_reader.fromstring('<root>'+clean+'</root>')
        if any(c.tag!='episodedetails' or (c.tail or '').strip() for c in wrapper) or (wrapper.text or '').strip(): raise ValueError('Unexpected legacy XML')
        ids=[episode_numbers(b) for b in blocks]
        if len(ids)!=len(set(ids)) or len(ids)!=len(wrapper): raise ValueError('Duplicate or invalid episodes')
        return 'old',frozenset(ids)
    if root.tag=='episodedetails': return 'episode',frozenset([episode_numbers(text)])
    if root.tag in ('movie','musicvideo'): return 'video',frozenset()
    return 'protected',frozenset()


def directory_candidates(folder, exts, report=lambda msg:None):
    files=list(folder.iterdir())
    # Any unreadable or broken entry makes this directory unsafe to classify.
    if any(p.is_symlink() and not p.exists() for p in files):
        report(f'SKIP broken link in {folder}'); return []
    media={p.stem.casefold() for p in files if p.is_file() and p.suffix.casefold() in exts}
    infos={}; collisions=set()
    for p in files:
        if not p.is_file() or p.suffix.casefold()!='.nfo': continue
        key=p.stem.casefold()
        if key in infos: collisions.add(key); continue
        try:
            if p.stem.casefold() in PROTECTED or p.is_symlink():
                infos[key]=(p,'protected',frozenset()); continue
            kind,ids=inspect(p); infos[key]=(p,kind,ids)
        except Exception as exc:
            infos[key]=(p,'protected',frozenset()); report(f'SKIP {p}: {exc}')
    result=[]
    def add(key,kind):
        p=infos[key][0]
        if key not in collisions and not p.is_symlink(): result.append(Candidate(p,kind,identity(p)))
    for key,(p,kind,ids) in infos.items():
        if key in collisions or kind=='protected': continue
        match=SUFFIX.search(key)
        parent=key[:match.start()] if match else None
        if key not in media and parent not in media:
            # Missing media: multi-format entries remain opt-in, not ordinary orphans.
            add(key,'old_orphan' if kind=='old' else 'new_orphan' if kind=='episode' and match else 'orphan'); continue
        if kind!='old' or key not in media: continue
        # Only complete, unambiguous counterparts permit removal of either format.
        children=[]
        for child,(cp,ck,ci) in infos.items():
            m=SUFFIX.search(child)
            if m and child[:m.start()]==key and child not in media:
                if child in collisions or ck!='episode' or ci!=frozenset([(int(m[1]),int(m[2]))]):
                    children=[]; break
                children.append((child,ci))
        if children and len(children)==len(ids) and frozenset().union(*(ci for _,ci in children))==ids:
            add(key,'old')
            for child,_ in children: add(child,'new')
        else:
            report(f'SKIP incomplete or conflicting multi-NFO group: {p}')
            add(key,'protected_multi')
    listed={c.path for c in result}
    for key,(p,kind,ids) in infos.items():
        match=SUFFIX.search(key)
        if p not in listed and kind=='episode' and match and key not in media and key[:match.start()] in media:
            add(key,'protected_multi')
    return sorted(result,key=lambda c:str(c.path).casefold())


def scan(root,exts,report=lambda msg:None):
    result=[]
    for folder,_,_ in linked_walk(root,unique=True,on_error=lambda e:report(str(e))):
        try: result.extend(directory_candidates(Path(folder),exts,report))
        except Exception as exc: report(f'SKIP {folder}: {exc}')
    return result


def delete_selected(candidates,exts,report=lambda msg:None):
    candidates=list(candidates)
    if any(c.kind not in {'orphan','old','new','old_orphan','new_orphan'} for c in candidates):
        raise ValueError('Protected NFO cannot be deleted')
    if any(c.kind.startswith('old') for c in candidates) and any(c.kind.startswith('new') for c in candidates):
        raise ValueError('Mixed multi-episode deletion modes')
    done=errors=0
    # Revalidate each file, including its counterpart, immediately before unlink.
    # New-format groups may be partially removed: validate the whole group once,
    # then check surviving legacy identity and individual candidate before each unlink.
    groups={}
    for c in candidates: groups.setdefault(c.path.parent,[]).append(c)
    for folder,items in groups.items():
        try:
            current={c.path:c for c in directory_candidates(folder,exts,report)}
            if any(current.get(c.path)!=c for c in items): raise ValueError('Scan results changed; rescan required')
            guards={}
            for c in items:
                if c.kind=='new':
                    stem=SUFFIX.sub('',c.path.stem)
                    old=next(p for p in folder.iterdir() if p.suffix.casefold()=='.nfo' and p.stem.casefold()==stem.casefold())
                    guards[c.path]=(old,identity(old))
            for c in items:
                try:
                    if c.path.is_symlink() or identity(c.path)!=c.identity: raise ValueError('File changed')
                    if c.kind=='new':
                        old,sig=guards[c.path]
                        if identity(old)!=sig: raise ValueError('Legacy NFO changed')
                        # Recheck media and the remaining legacy episode identity.
                        if not any(p.is_file() and p.suffix.casefold() in exts and p.stem.casefold()==old.stem.casefold() for p in folder.iterdir()): raise ValueError('Media changed')
                    elif c not in directory_candidates(folder,exts,report): raise ValueError('Classification changed')
                    c.path.unlink(); done+=1; report(f'DELETED {c.path}')
                except Exception as exc: errors+=1; report(f'ERROR {c.path}: {exc}')
        except Exception as exc:
            errors+=len(items); report(f'ERROR {folder}: {exc}')
    return done,errors


def main():
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('folder',type=Path); args=parser.parse_args()
    if not args.folder.is_dir(): parser.error('Invalid folder')
    for c in scan(args.folder.absolute(),extensions(),print): print(c.kind,c.path)

if __name__=='__main__': main()
