"""Flat, verified music-video transfer; no Kodi-specific database writes."""
from collections import Counter
import fnmatch
import os
from pathlib import Path
import time

import nfo_reader
from gui_i18n import _ as gui_text
from log_text import log_message as _, exception_message
from library_paths import same_path, join_native, component, relative_parts, split_native, windows_unc
from movie_library_transfer import sources, install_verified_batch, EXT_ART
from series_library_api import query, check_import_cancel, wait_for_tracked_scan
from series_library_transfer import fingerprint

FEATURE = 'musicvideo_transfer_v1'

def compatible(state):
    return [c for c in state.clients_snapshot()
            if c.get('last_seen_seconds',999999)<20
            and FEATURE in c.get('features',[])
            and {'library.find','library.scan'} <= set(c.get('capabilities',[]))]

def current_client(state,cid):
    client=next((c for c in compatible(state) if c['client_id']==cid),None)
    if not client:raise RuntimeError(_('Client or media source changed. Please look up the music video sources again.'))
    return client

def native_overlap(a,b):
    """Compare native paths by components, including case-insensitive Windows paths."""
    try:return relative_parts(str(a),str(b)) is not None or relative_parts(str(b),str(a)) is not None
    except ValueError:return False

def automatic_root(source_path,local_client,windows=None):
    """Only reuse native drive paths for a client running on this computer."""
    if windows is None:windows=os.name=='nt'
    try:
        kind,_,_=split_native(source_path)
        if windows and kind[0]=='smb':return windows_unc(source_path)
        if windows and kind[0]=='unc':return source_path
        if local_client and kind[0]==('win' if windows else 'posix'):return source_path
    except ValueError:pass
    return ''

def excluded_source(target,working,local_client):
    # A configured source can point to the editor's very own staging folder.
    # This is not a library destination even if Kodi has indexed it already.
    if native_overlap(target.source_path,working):return True
    root=automatic_root(target.source_path,local_client)
    return bool(root and native_overlap(root,working))

def validate_destination(working,root):
    root=Path(root)
    if not root.is_absolute() or not root.is_dir():
        raise OSError(_('Media source is not accessible.'))
    source=Path(working).resolve();dest=root.resolve()
    if source==dest or source in dest.parents or dest in source.parents:
        raise ValueError(_('Working folder and library folder are identical or overlapping.'))
    return root

def discover(state,cid,stop=lambda:False,*,working=None,local_client=False):
    candidates=sources(current_client(state,cid))
    if not candidates:raise ValueError(_('No video sources configured.'))
    if working is not None:
        candidates=[t for t in candidates if not excluded_source(t,working,local_client)]
        if not candidates:raise ValueError(_('No library destination remains after excluding the working folder.'))
    matches=[]
    for lid in dict.fromkeys(t.library_id for t in candidates):
        group=[t for t in candidates if t.library_id==lid]
        reply=query(state,cid,lid,{'media_type':'musicvideo_sources','paths':[t.source_path for t in group]},stop)
        paths=reply.get('paths')
        if not isinstance(paths,list) or any(not isinstance(p,str) for p in paths):
            raise RuntimeError(_('Library lookup failed.'))
        matches.extend(t for t in group if any(same_path(t.source_path,p) for p in paths))
    return matches or candidates,bool(matches)

def identity(nfo):
    root=nfo_reader.parse(nfo).getroot()
    title=(root.findtext('title') or '').strip().casefold()
    artists=tuple(sorted({(n.text or '').strip().casefold() for n in root.findall('artist') if (n.text or '').strip()}))
    if root.tag!='musicvideo' or not title or not artists:
        raise ValueError(_('Music video NFO must contain an artist and a title.'))
    return title,artists

def sidecars(video,children):
    names={video.stem.casefold()+'-'+role for role in ('poster','thumb','fanart')}
    return [p for p in children if p.stem.casefold() in names and p.suffix.lower() in EXT_ART]

def is_video(p,patterns):
    return any(fnmatch.fnmatch(p.name.lower(),pat) for pat in patterns)
    
def transfer(working,video,root,patterns,progress,*,file_progress=None):
    working=Path(working).resolve();video=Path(video);root=validate_destination(working,root)
    if video.is_symlink() or not video.is_file() or working not in video.resolve().parents:
        raise ValueError(_('Source file is not a regular file inside the working folder.'))
    nfo=video.with_suffix('.nfo');children=list(video.parent.iterdir())
    if not nfo.is_file() or nfo.is_symlink():
        raise ValueError(_('Music video NFO must contain an artist and a title.'))
    source_identity=identity(nfo)
    if any(p!=video and p.stem.casefold()==video.stem.casefold() and is_video(p,patterns) for p in children):
        raise ValueError(_('Conflicting destination file names.'))
    files=[nfo,*sidecars(video,children),video]
    if any(p.is_symlink() or not p.is_file() for p in files):
        raise ValueError(_('Source file is not a regular file inside the working folder.'))
    if len({p.name.casefold() for p in files})!=len(files):raise ValueError(_('Conflicting destination file names.'))
    existing=list(root.iterdir())
    by_name={}
    for p in existing:
        if p.name.casefold() in by_name:
            by_name[p.name.casefold()]=None
        else:by_name[p.name.casefold()]=p
    def exact(p):
        key=p.name.casefold()
        if key not in by_name:return None
        match=by_name[key]
        if match is None or match.name!=p.name:
            raise ValueError(_('Conflicting destination file names.'))
        return match
    # Prevent shared sidecars when another container with the same base name exists.
    if any(p.stem.casefold()==video.stem.casefold() and is_video(p,patterns) and p.name!=video.name for p in existing):
        raise ValueError(_('Another video with the same base name already exists.'))
    old_nfo=exact(nfo);old_video=exact(video)
    olds=[exact(p) for p in files]
    # Even unmatched artwork is associated with this stem. Never overwrite an
    # unidentifiable destination, even if it is only a leftover support file.
    if any(olds) or sidecars(video,existing):
        if old_nfo is None or old_nfo.is_symlink() or not old_nfo.is_file() or identity(old_nfo)!=source_identity:
            raise ValueError(_('Existing music video files have no matching artist and title.'))
    planned=[]
    for src,old in zip(files,olds):
        if old is not None and (old.is_symlink() or not old.is_file()):
            raise FileExistsError(_('Destination already exists: {path}').format(path=old))
        dest=root/component(src.name)
        planned.append((src,dest,fingerprint(src),fingerprint(old) if old is not None else None))
    kept=install_verified_batch(planned,progress,file_progress)
    return root/video.name, bool(old_video), kept

def scan(state,cid,target,names,progress,cancel=lambda:False):
    check_import_cancel(cancel)
    cmd=state.queue_scan(cid,target.library_id,target.source_id,target.path_index)
    labels={'queued':gui_text('Import requested.'),'accepted':gui_text('Import accepted by the library client.'),
            'started':gui_text('Database import running.'),'finished':gui_text('Checking imported music videos in the library.')}
    try:
        wait_for_tracked_scan(state,cid,cmd,progress,labels,cancel)
        checks=[]
        for start in range(0,len(names),128):
            check_import_cancel(cancel)
            expected=[join_native(target.source_path,(name,)) for name in names[start:start+128]]
            answer=query(state,cid,target.library_id,{'media_type':'musicvideos','paths':expected},cancel)
            paths=answer.get('paths')
            if not isinstance(paths,list) or any(not isinstance(p,str) for p in paths):
                raise RuntimeError(_('Library lookup failed.'))
            checks.extend(any(same_path(p,found) for found in paths) for p in expected)
        check_import_cancel(cancel)
        if all(checks):state.mark_scan_verified(cmd)
        return checks
    except Exception:
        state.abandon_scan(cmd,'local_wait_failed')
        check_import_cancel(cancel)
        raise

def run_batch(state,cid,working,entries,patterns,resolve,progress,record,stop=lambda:False,*,file_progress=None,local_client=False,resources=None,on_import=lambda:None,cancel_import=lambda:False,destination_ready=lambda *_:None,resolve_root=None):
    entries=[Path(p) for p in entries]
    result=dict(moved=0,verified=0,replaced=0,remaining=len(entries),errors=0,skipped=0,stopped=False)
    if not entries:return result
    progress(gui_text('Looking up music video sources.'))
    choices,inferred=discover(state,cid,stop,working=working,local_client=local_client)
    if stop():result['stopped']=True;return result
    destination=resolve(choices,inferred)
    if destination is None:
        result['skipped']=len(entries);result['stopped']=stop();return result
    target,root=destination
    if target not in choices:raise ValueError(_('Client or media source changed. Please look up the music video sources again.'))
    if resources is not None:resources.ensure(state,cid,target,progress,stop)
    if not root and resolve_root is not None:
        root=resolve_root(target)
        if not root:
            result.update(skipped=len(entries),stopped=stop())
            return result
    root=validate_destination(working,root)
    destination_ready(target,root)
    progress(gui_text('Library destination: {path}').format(path=root))
    counts=Counter(p.stem.casefold() for p in entries)
    pending=[]
    for video in entries:
        if stop():break
        try:
            if target not in sources(current_client(state,cid)):
                raise RuntimeError(_('Client or media source changed. Please look up the music video sources again.'))
            if counts[video.stem.casefold()]>1:raise ValueError(_('Conflicting destination file names.'))
            progress(gui_text('Transferring music video: {name}').format(name=video.name))
            dest,replaced,kept=transfer(working,video,root,patterns,progress,file_progress=file_progress)
            result['moved']+=1;result['replaced']+=int(replaced);pending.append(video)
            if resources is not None:resources.moved(cid,target)
            record(video,_('Transferred to: {path}').format(path=dest),False)
            if kept:
                result['errors']+=1;record(video,_('Previous versions retained at: {paths}').format(paths=', '.join(kept)),True)
        except Exception as exc:
            result['errors']+=1;record(video,exception_message(exc),True)
    if pending:
        try:
            on_import()
            if resources is not None:resources.ensure(state,cid,target,progress,cancel_import,recheck=True)
            if target not in sources(current_client(state,cid)):
                raise RuntimeError(_('Client or media source changed. Please look up the music video sources again.'))
            checks=scan(state,cid,target,[p.name for p in pending],progress,cancel_import)
            for video,ok in zip(pending,checks):
                if ok:
                    result['verified']+=1;record(video,_('Music video transferred and verified in the library.'),False)
                else:
                    result['errors']+=1;record(video,_('The library client finished the import, but the music video could not be verified.'),True)
        except Exception as exc:
            for video in pending:record(video,exception_message(exc),True)
            result['errors']+=len(pending)
    result['remaining']=len(entries)-result['moved'];result['stopped']=stop() or cancel_import();result['import_cancelled']=cancel_import()
    return result
