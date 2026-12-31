"""Durable per-master edit jobs; staged output and restartable publication."""
from app_paths import DATA_ROOT
import os, json, hashlib, re, tempfile
from pathlib import Path

def digest(p):
    with p.open('rb') as f: return hashlib.file_digest(f,'sha256').hexdigest()

def atomic(p,data):
    fd,n=tempfile.mkstemp(dir=p.parent,prefix='.edit-')
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f:
            json.dump(data,f); f.flush(); os.fsync(f.fileno())
        os.replace(n,p)
    finally: Path(n).unlink(missing_ok=True)

def job_path(p): return p.parent/('.'+p.name+'.edit.json')
def safe(p):
    if p.is_symlink() or p.parent.is_symlink() or getattr(p.parent,'is_junction',lambda:False)(): raise ValueError('Linked output: '+str(p))
    if not p.is_file(): raise ValueError('Missing output: '+str(p))

def current_distance():
    from configuration_store import effective
    value=float(effective((DATA_ROOT / "Media-Buddy.json")).get("PhotoWizard",{}).get("Distance",0.8))
    if not 0 <= value <= 15: raise ValueError("Invalid JXL distance")
    return value

def create(p,values,strokes=None,rebuild=None):
    safe(p); j=job_path(p)
    if j.exists() or j.is_symlink(): raise ValueError('Existing edit job: '+str(j))
    st=p.stat(); atomic(j,{'version':1,'source':[st.st_size,st.st_mtime_ns],'operations':(strokes or [])+[{'type':'adjustments','values':values}],'phase':'pending','distance':current_distance(),'rebuild':rebuild})

def normalize_master(a):
    """Keep 16-bit samples; accept opaque alpha from external photo editors."""
    import numpy as np
    if a.dtype!=np.uint16:
        raise ValueError('Expected 16-bit RGB master')
    if a.ndim==2:
        a=a[:,:,None]
    if a.ndim!=3 or a.shape[2] not in (1,2,3,4):
        raise ValueError('Unsupported master image channels')
    if a.shape[2] in (2,4):
        # The photo pipeline writes RGB, not RGBA. Never discard real transparency.
        if not np.all(a[:,:,-1]==np.iinfo(np.uint16).max):
            raise ValueError('Master contains non-opaque transparency; save an opaque photo instead')
        a=a[:,:,:-1]
    if a.shape[2]==1:
        a=np.repeat(a,3,axis=2)
    return np.ascontiguousarray(a)

def run(p):
    j=job_path(p); safe(p); safe(j); d=json.loads(j.read_text(encoding='utf-8'))
    if d['phase']=='pending':
        import pyjpegxl
        from PIL import Image
        from photo_adjustments import apply
        from photo_batch import fit, variants, save_output
        from photo_lab.photo_metadata import locate
        st=p.stat()
        if [st.st_size,st.st_mtime_ns]!=d['source']: raise ValueError('Master changed since edit was queued')
        exe=locate()
        if not exe: raise ValueError('ExifTool not found')
        _,a=pyjpegxl.read_to_numpy(str(p))
        a=normalize_master(a)
        from photo_geometry import apply_operations
        old_h,old_w=a.shape[:2]
        recipe=None
        if d.get('rebuild'):
            from photo_batch import develop, Orientation
            from photo_recipe import make
            r=d['rebuild']; original=Path(r['path']); st=original.stat()
            if [st.st_size,st.st_mtime_ns]!=r['identity']: raise ValueError('Original changed since selection')
            cfg=r['settings']; a=develop(original,cfg,Orientation() if cfg['Orientation'] else None,print,manual=r['points'],manual_shape=r.get('shape'))
            recipe=make(original,cfg); recipe['manual_crop']=r['points']
        for op in d['operations']:
            if op['type']=='adjustments': a=apply(a,op['values'])
            else: a=apply_operations(a,[op])
        targets=[(p,a)]; imgs=dict(variants(a,{'Color':True,'BW':True,'Sepia':True}))
        for folder in p.parent.parent.iterdir():
            m=re.fullmatch(r'(SW_|Sepia_)?(\d+)x(\d+)',folder.name,re.I)
            if not m or not folder.is_dir(): continue
            t=folder/(p.stem+'.jpg')
            if not t.exists(): continue
            safe(t); prefix={'sw_':'SW_','sepia_':'Sepia_','':''}[(m[1] or '').lower()]
            with Image.open(t) as im: oldsize=im.size
            w,h=map(int,m.groups()[1:]); targets.append((t,fit(imgs[prefix],w,h,oldsize[0]>old_w or oldsize[1]>old_h)))
        entries=[]
        for t,b in targets:
            safe(t); stage=t.with_name('.'+t.stem+'.edit-stage'+t.suffix)
            if stage.is_symlink(): raise ValueError('Linked stage')
            stage.unlink(missing_ok=True)
            save_output(b,stage,t,exe,d['distance'] if 'distance' in d else current_distance(),recipe=recipe if t==p else None)
            entries.append({'target':str(t.relative_to(p.parent.parent)),'old':digest(t),'new':digest(stage)})
        d.update(phase='publish',entries=entries); atomic(j,d)
    # Resume publication without applying adjustments twice. Each replacement is atomic.
    for e in d['entries']:
        rel=Path(e['target'])
        if len(rel.parts)!=2 or rel.is_absolute() or '..' in rel.parts or not (rel==Path('Master')/p.name or (re.fullmatch(r'(SW_|Sepia_)?\d+x\d+',rel.parts[0],re.I) and rel.name==p.stem+'.jpg')): raise ValueError('Invalid edit target')
        t=p.parent.parent/rel; safe(t); stage=t.with_name('.'+t.stem+'.edit-stage'+t.suffix)
        current=digest(t)
        if current==e['new']:
            if stage.exists() and not stage.is_symlink() and digest(stage)==e['new']: stage.unlink()
            continue
        if current!=e['old']: raise ValueError('Output changed externally: '+str(t))
        safe(stage)
        if digest(stage)!=e['new']: raise ValueError('Staged output damaged: '+str(stage))
        os.replace(stage,t)
    j.unlink()
