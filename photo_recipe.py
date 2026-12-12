"""Versioned processing recipe in a namespaced XMP identifier."""
import json
from pathlib import Path
from photo_lab import photo_metadata
PREFIX='Media-Buddy:photo-recipe:'
DEFAULT=dict(Mode='positive',Technical=False,Optimize=True,Orientation=True,Lens=True,Dust=True,SensorDust=True,Crop=True,Strength=100,Exposure=0,Gradation=0,Saturation=0,Temperature=0,Tint=0)
def make(path,cfg):
    return {'version':1,'original':Path(path).name,'settings':{k:cfg.get(k,v) for k,v in DEFAULT.items()}}
def identifiers(exe,path):
    v=photo_metadata.read(exe,path).get('XMP-dc:Identifier',[])
    return v if isinstance(v,list) else [v]
def read(exe,path):
    for v in identifiers(exe,path):
        if isinstance(v,str) and v.startswith(PREFIX):
            d=json.loads(v[len(PREFIX):]);
            if d.get('version')!=1: raise ValueError('Unsupported photo recipe version')
            return d
    return None
def write(exe,path,recipe):
    # Replace the list in one operation; +=/-= can be interpreted as shifts.
    values=[v for v in identifiers(exe,path) if isinstance(v,str) and v and not v.startswith(PREFIX)]
    values.append(PREFIX+json.dumps(recipe,ensure_ascii=True,separators=(',',':')))
    args=['-overwrite_original']+['-XMP-dc:Identifier='+v for v in values]
    photo_metadata.run(exe,*args,path)
    if read(exe,path)!=recipe: raise ValueError('Photo recipe verification failed')
def original_candidates(master,recipe):
    from photo_archive import current
    from photo_formats import kind
    root=master.parent.parent; names=[]
    if recipe: names=[recipe['original']]
    else:
        for name in ('mapping.txt','Media-Buddy-photo-mapping.txt'):
            p=root/name
            if p.is_file():
                for line in p.read_text(encoding='utf-8-sig').splitlines():
                    src,sep,dst=line.partition(' = ')
                    if sep and dst.split('\t')[0] in (master.stem,master.name): names.append(src)
    cfg=current(); result=[]
    for folder in dict.fromkeys([root,root/cfg['Raw'],root/cfg['Original'],root/'Raw',root/'Original']):
        if not folder.is_dir(): continue
        for p in folder.iterdir():
            if p.is_file() and (p.name.casefold() in {n.casefold() for n in names} if names else p.stem.casefold()==master.stem.casefold()) and kind(p): result.append(p)
    return result

def preview(path,cfg):
    from photo_lab import photo_negative as neg,photo_color_negative as col,photo_raw
    if cfg['Mode']=='bw': return neg.develop_rectified(neg.load_negative(path,0),'',neg.METHODS[1],0,100)[0]
    if cfg['Mode']=='color':
        a,d=col.load_color31(path,crop_frame=False); return col.develop31(a,d,0,100,0,0,tint=10)[0]
    return photo_raw.load(path,photo_raw.RAW_MODES[0],0,0,crop_frame=False)[0]
