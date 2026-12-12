"""Persistent logical source-to-output assignments; never adopt unrelated outputs."""
import json, re, string, unicodedata, os, tempfile
from pathlib import Path
DEFAULTS=dict(Mode='original', Pattern='{subfolders}_{number}', Separator='-', Digits=3, Start=1, Scope='folder', Mapping=True)
FIELDS=set('original root folder subfolders number year month day date camera'.split())
def settings(cfg): return {**DEFAULTS, **cfg}
def validate(c):
    if c['Mode'] not in ('original','structure','custom') or c['Scope'] not in ('folder','all') or c['Separator'] not in ('-','_',' ','.') or not 1<=c['Digits']<=6 or not 0<=c['Start']<=1000000: raise ValueError('Invalid photo naming settings')
    if c['Mode']=='custom':
        if not c['Pattern'].strip() or any(f not in FIELDS or s or v for _,f,s,v in string.Formatter().parse(c['Pattern']) if f is not None): raise ValueError('Invalid photo naming pattern')
def clean(s):
    s=re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_',s).strip(' .')
    if not s: raise ValueError('Empty photo filename')
    if re.fullmatch(r'(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])',s.split('.')[0],re.I): s='_'+s
    if len(s.encode('utf-8'))>240: raise ValueError('Photo filename too long')
    return s

def name(root,path,n,c,meta=None):
    rel=path.parent.relative_to(root); sub=c['Separator'].join(rel.parts); num=str(n).zfill(c['Digits'])
    if c['Mode']=='original': return path.stem
    if c['Mode']=='structure': return clean((sub+'_' if sub else '')+num)
    m=meta or {}; d=str(m.get('DateTimeOriginal','')); match=re.match(r'(\d{4}):(\d{2}):(\d{2})',d); y,mo,day=match.groups() if match else ('unknown',)*3
    return clean(c['Pattern'].format(original=path.stem,root=root.name,folder=path.parent.name,subfolders=sub,number=num,year=y,month=mo,day=day,date='-'.join((y,mo,day)),camera=m.get('Model','unknown')))
def atomic(path,content):
    if path.is_symlink(): raise ValueError(f'Linked mapping: {path}')
    fd,tmp=tempfile.mkstemp(dir=path.parent); 
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f: f.write(content); f.flush(); os.fsync(f.fileno())
        os.replace(tmp,path)
    finally: Path(tmp).unlink(missing_ok=True)
def key(s): return unicodedata.normalize('NFC',s).casefold()
DB = '.media-buddy-photo-names.json'
TXT = 'mapping.txt'
OLD_TXT = 'Media-Buddy-photo-mapping.txt'

def assign(root,photos,c,output_cfg,log,temporary=None):
    from photo_output_plan import output_plan
    from photo_scan import excluded
    from photo_archive import current
    archive=current()
    from linked_media_walk import linked_walk
    root=Path(root); c=settings(c); validate(c)
    if c['Mode']=='original': return {}
    temporary = [] if temporary is None else temporary
    folders={p.source.parent for p in photos}
    # Include archived assignments for collection-wide numbering.
    if c['Scope']=='all':
        for folder,dirs,files in linked_walk(root):
            dirs[:]=[d for d in dirs if not excluded(d,archive)]
            if TXT in files or OLD_TXT in files or DB in files: folders.add(Path(folder))
    records={}; used=set(); nums={}; by_folder={}
    for folder in sorted(folders):
        db=folder/DB; txt=folder/TXT; local={}
        old=folder/OLD_TXT
        if old.is_symlink(): raise ValueError("Linked legacy mapping")
        if old.exists():
            if txt.exists() and old.read_bytes()!=txt.read_bytes(): raise ValueError("Conflicting mapping files")
            if not txt.exists(): txt=old
        if db.is_symlink() or txt.is_symlink(): raise ValueError('Linked photo mapping')
        if txt.exists():
            for line in txt.read_text(encoding='utf-8').splitlines():
                src,sep,value=line.partition(' = ')
                if not sep or Path(src).name!=src: raise ValueError(f'Invalid local mapping: {txt}')
                stem,tab,number=value.partition('\t')
                if not tab:
                    match=re.search(r'(?:^|_)(\d+)$',stem)
                    if not match: raise ValueError(f'Missing sequence in mapping: {txt}')
                    number=match.group(1)
                local[src]={'name':stem,'number':int(number)}
        if db.exists():
            stored=json.loads(db.read_text(encoding='utf-8'))
            for src,r in stored.items():
                if Path(src).name!=src: raise ValueError(f'Legacy root mapping: {db}; review before removing')
                if src in local and local[src]!=r: raise ValueError(f'Conflicting mappings: {db}')
                local[src]=r
        by_folder[folder]=local
        parent=folder.relative_to(root).as_posix()
        for src,r in local.items():
            stem=r['name']; n=r['number']
            if clean(stem)!=stem: raise ValueError('Invalid stored photo name')
            k=key(parent+'/'+stem)
            if k in used: raise ValueError('Duplicate stored photo name')
            used.add(k); records[(folder,src)]=r
            for scope in (parent,'*'): nums[scope]=max(nums.get(scope,c['Start']-1),n)
    result={}
    for p in sorted(photos,key=lambda p:(key(p.source.parent.as_posix()),[int(x) if x.isdigit() else x.casefold() for x in re.split(r'(\d+)',p.source.name)])):
        path=p.source; folder=path.parent; src=path.name; parent=folder.relative_to(root).as_posix()
        if (folder,src) in records: result[path]=records[(folder,src)]['name']; continue
        scope=parent if c['Scope']=='folder' else '*'; n=nums.get(scope,c['Start']-1)+1
        meta={}
        if c['Mode']=='custom' and any('{'+f+'}' in c['Pattern'] for f in ('year','month','day','date','camera')):
            from photo_lab.photo_metadata import locate,read
            exe=locate()
            if not exe: raise ValueError('ExifTool required for photo naming metadata')
            meta={k.split(':')[-1]:v for k,v in read(exe,path).items()}
        stem=name(root,path,n,c,meta); k=key(parent+'/'+stem)
        if k in used: raise ValueError(f'Photo filename collision: {stem}')
        for directory in folder.iterdir():
            if directory.is_dir() and excluded(directory.name,archive) and directory.name.casefold() not in ('raw','original','originals','org'):
                if any(key(x.stem)==key(stem) for x in directory.iterdir()): raise ValueError(f'Unassigned existing output: {directory / stem}')
        for _,_,target in output_plan(path,output_cfg,stem):
            if target.parent.exists() and any(key(x.name)==key(target.name) for x in target.parent.iterdir()): raise ValueError(f'Unassigned existing output: {target}')
        r={'name':stem,'number':n}; by_folder[folder][src]=r; used.add(k); nums[parent]=max(nums.get(parent,n),n); nums['*']=max(nums.get('*',n),n); result[path]=stem
    for folder in {p.source.parent for p in photos}:
        local=by_folder[folder]; db=folder/DB; txt=folder/TXT
        atomic(db,json.dumps(local,ensure_ascii=False,indent=2)+'\n')
        if c['Mapping']:
            atomic(txt,''.join(f'{src} = {r["name"]}'+(f'\t{r["number"]}' if c['Mode']=='custom' or not re.search(r'(?:^|_)'+str(r['number']).zfill(c['Digits'])+'$',r['name']) else '')+'\n' for src,r in local.items()))
            old=folder/OLD_TXT
            if old.exists(): old.unlink()
            temporary.append(db)
        else:
            log(f'Naming recovery file retained (TXT disabled): {db}')
    return result

def cleanup(temporary):
    for db in temporary:
        if not db.is_symlink(): db.unlink(missing_ok=True)
