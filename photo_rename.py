"""Rename developed photo families, retaining original assignments and numbers."""
from pathlib import Path
import json, re, os
from photo_naming import DB, TXT, OLD_TXT, settings, validate, name, clean, key, atomic
from photo_scan import excluded
from photo_formats import RAW_EXT, RASTER_EXT
from linked_media_walk import linked_walk

OUTPUT = re.compile(r'(?:(?:sw|sepia)_)?(?:master|\d+(?:x\d+)?)', re.I)

def records(folder):
    result={}
    for p in (folder/TXT,folder/OLD_TXT,folder/DB):
        if p.is_symlink(): raise ValueError(f'Linked mapping: {p}')
        if not p.exists(): continue
        if p.name==DB: data=json.loads(p.read_text(encoding='utf-8-sig'))
        else:
            data={}
            for line in p.read_text(encoding='utf-8-sig').splitlines():
                src,sep,value=line.partition(' = ')
                stem,tab,num=value.partition('\t')
                if not tab:
                    m=re.search(r'(?:^|_)(\d+)$',stem)
                    if not m: raise ValueError(f'Missing sequence: {line}')
                    num=m.group(1)
                if not sep or src in data: raise ValueError(f'Invalid mapping: {line}')
                data[src]={'name':stem,'number':int(num)}
        for src,r in data.items():
            if Path(src).name!=src or clean(r['name'])!=r['name'] or not isinstance(r['number'],int): raise ValueError(f'Invalid mapping: {src}')
            if src in result and result[src]!=r: raise ValueError(f'Conflicting mapping: {src}')
            result[src]=r
    return result

def natural(p):
    return tuple((1,int(x)) if x.isdigit() else (0,key(x)) for x in re.split(r'(\d+)',p.name))

def images(directory):
    return sorted((p for p in directory.iterdir() if p.is_file() and p.name.casefold()!='folder.jpg' and p.suffix.lower() in RASTER_EXT | {'.jxl','.psd','.tif','.tiff'} and p.suffix.lower() not in RAW_EXT),key=natural)

def rename_folder(root,folder,c,archive,log,next_number=None):
    local=records(folder)
    fresh=not local
    dirs=[p for p in folder.iterdir() if p.is_dir() and OUTPUT.fullmatch(p.name)]
    if any(p.is_symlink() or getattr(p,'is_junction',lambda:False)() for p in dirs): raise ValueError('Linked output directory')
    # Legacy collections can be flat or contain Master/resolution directories.
    if fresh:
        candidates=images(folder) if not dirs else []
        for d in sorted(dirs,key=lambda p: ('master' not in p.name.casefold(),natural(p))):
            candidates.extend(images(d))
        groups={}
        for p in candidates: groups.setdefault(key(p.stem),p)
        n=c['Start'] if next_number is None else next_number
        for p in sorted(groups.values(),key=natural):
            local[p.name]={'name':p.stem,'number':n}; n+=1
        if not local: return 0
    # Include flat photos only when they are the actual legacy collection,
    # not a developed folder with archived source assignments.
    flat=not dirs
    search_dirs=dirs+([folder] if flat else [])
    pairs=[]; updated={}; seen=set(); count=0
    for src,r in local.items():
        old=r['name']; meta={}; source=folder/src
        files=[p for d in search_dirs for p in d.iterdir() if p.is_file() and p.name.casefold()!='folder.jpg' and p.name not in (TXT,OLD_TXT,DB) and p.suffix.lower() not in RAW_EXT and (key(p.stem)==key(old) or key(p.name).startswith(key(old)+'.') or key(p.name).startswith(key(old)+'-'))]
        if c['Mode']=='custom' and any('{'+f+'}' in c['Pattern'] for f in ('year','month','day','date','camera')):
            from photo_lab.photo_metadata import locate,read
            candidates=[folder/archive['Raw']/src,folder/archive['Original']/src,source]+files
            original=next((p for p in candidates if p.is_file()),None)
            if not original or not locate(): raise ValueError(f'Metadata unavailable: {src}')
            meta={k.split(':')[-1]:v for k,v in read(locate(),original).items()}
        new=name(root,source,r['number'],c,meta)
        if key(new) in seen: raise ValueError(f'Duplicate target name: {new}')
        seen.add(key(new)); updated[src]={'name':new,'number':r['number']}
        if old==new: continue
        if not files: raise ValueError(f'No developed files for {src}: {old}')
        count+=1
        for p in files:
            if p.is_symlink(): raise ValueError(f'Linked file: {p}')
            if any(p==q for q,_ in pairs): raise ValueError(f'Ambiguous photo family: {p}')
            dst=p.with_name(new+p.name[len(old):]); pairs.append((p,dst))
    targets=set()
    for p,d in pairs:
        k=(d.parent,key(d.name))
        if k in targets or any(key(x.name)==key(d.name) and x!=p for x in d.parent.iterdir()): raise FileExistsError(str(d))
        targets.add(k)
    if not pairs and not fresh and (folder/TXT).exists():return 0
    # Exclusive hard links preserve file contents and prevent replacement; rollback on failure.
    created=[]; removed=[]; backups={p:p.read_text(encoding='utf-8-sig') for p in (folder/TXT,folder/OLD_TXT,folder/DB) if p.exists()}
    try:
        for p,d in pairs:
            if key(p.name)==key(d.name):
                raise ValueError(f'Case-only rename not supported: {p}')
            os.link(p,d); created.append((p,d))
        for p,d in created: p.unlink(); removed.append((p,d))
        for p in set(backups)|{folder/TXT}:
            content=json.dumps(updated,ensure_ascii=False,indent=2)+'\n' if p.name==DB else ''.join(f'{s} = {r["name"]}\t{r["number"]}\n' for s,r in updated.items())
            atomic(p,content)
    except BaseException:
        for p,d in removed: os.link(d,p)
        for p,d in created: d.unlink()
        if folder/TXT not in backups: (folder/TXT).unlink(missing_ok=True)
        for p,content in backups.items(): atomic(p,content)
        raise
    for p,d in pairs: log(f'{p} -> {d}')
    return count

def batch(root,c,archive,recursive=True,stop=lambda:False,log=print,progress=lambda *a:None):
    root=Path(root); c=settings(c); validate(c); folders=[]
    for path,dirs,files in linked_walk(root,recursive=recursive,unique=True):
        dirs[:]=[d for d in dirs if not excluded(d,archive)]
        if any(n in files for n in (TXT,OLD_TXT,DB)): folders.append(Path(path))
        elif images(Path(path)) or any(OUTPUT.fullmatch(p.name) and images(p) for p in Path(path).iterdir() if p.is_dir()): folders.append(Path(path))
    done=errors=0
    next_number=c['Start']
    if c['Scope']=='all':
        for folder in folders:
            try: next_number=max([next_number]+[r['number']+1 for r in records(folder).values()])
            except Exception: pass
    for i,folder in enumerate(folders):
        if stop():break
        try:
            done+=rename_folder(root,folder,c,archive,log,next_number if c['Scope']=='all' else None)
            if c['Scope']=='all': next_number=max([next_number]+[r['number']+1 for r in records(folder).values()])
        except Exception as e: errors+=1; log(f'ERROR {folder}: {e}')
        progress(i+1,len(folders),str(folder))
    return done,errors,len(folders)
