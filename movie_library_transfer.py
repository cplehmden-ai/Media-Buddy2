"""Film-specific transfer, independent of the media database adapter.
New films and same-path replacements only. Relocations require a separately
verified playback-state migration and are deliberately deferred.
"""
from app_paths import DATA_ROOT
from dataclasses import dataclass
from collections import defaultdict
from pathlib import Path
import errno
import fnmatch
import json
import os
import re
import stat
import xml.etree.ElementTree as ET
import nfo_reader
import subprocess
import tempfile
import time

from gui_i18n import _ as gui_text
from log_text import log_message as _, exception_message
from library_paths import component, relative_parts, join_native, same_path
from movie_library_rules import read_movie, route_movie, valid_ids
from series_library_api import query, check_import_cancel, wait_for_tracked_scan, ImportWaitCancelled
from series_library_transfer import (Target, fingerprint, copy_verified, install_exclusive,
                                     make_child_dirs, SIDE_EXT, STANDARD_ART)
from artwork_naming import names_for
from configuration_store import effective

ROOT = DATA_ROOT
EXT_ART={'.jpg','.jpeg','.png','.webp','.tbn'}
TRAILER_EXT={'.mkv','.mp4','.avi','.mov','.webm','.m4v','.ts','.mpg'}
ROLE_SUFFIXES={'poster','fanart','banner','landscape','thumb','clearlogo','clearart',
               'discart','disc','logo','keyart','folder','chapters','trailer'}

def compatible(state):
    return [c for c in state.clients_snapshot()
            if c.get('last_seen_seconds',999999)<20
            and {'movie_transfer_v1','native_scan_path_v1'} <= set(c.get('features',[]))
            and {'library.find','library.scan'} <= set(c.get('capabilities',[]))]

def all_sources(client):
    # Return every path from every video source, including currently
    # unsupported types. The UI can explain a limitation instead of hiding it.
    result=[]
    for lid,lib in client.get('libraries',{}).items():
        if lib.get('media_type')!='video':continue
        for sid,source in client.get('sources',{}).get(lid,{}).items():
            for idx,path in enumerate(source.get('paths',[])):
                result.append(Target(lid,sid,idx,path,source['name'],(),False))
    return result

def sources(client):
    return [t for t in all_sources(client) if same_path(t.source_path,t.source_path)]

def current_client(state,cid):
    client=next((c for c in compatible(state) if c['client_id']==cid),None)
    if not client:raise RuntimeError(_('Client or media source changed. Please look up the series again.'))
    return client

def source_for(client,path):
    candidates=[source for source in sources(client) if same_path(source.source_path,path)]
    if len(candidates)!=1:raise ValueError(_('Movie source is missing or ambiguous.'))
    return candidates[0]

def probe_video(path):
    from tool_manager import get_tool
    result=subprocess.run([str(get_tool('ffprobe')),'-v','error','-show_streams','-of','json',str(path)],
                          capture_output=True,timeout=60,check=True)
    return json.loads(result.stdout.decode('utf-8'))

def ids_match(a,b):
    common=set(a)&set(b)
    return bool(common) and all(a[k]==b[k] for k in common)

def art_names():
    cfg=effective(ROOT/'movie_scraper_config.json')
    names=cfg.get('Filenaming',{}).get('Movie',{})
    found=set(STANDARD_ART)|{'disc.png','logo.png','backdrop.jpg'}
    for k,v in names.items():
        if k.startswith('Image_') and isinstance(v,str) and Path(v).suffix.lower() in EXT_ART:
            found.add(component(v))
    for k in ('poster','clearlogo','discart'):found.update(names_for(k))
    return {name.casefold() for name in found}

@dataclass(frozen=True)
class Movie:
    video:Path
    nfo:Path
    facts:object
    support:tuple  # (path, role): nfo, prefixed, generic
    folder_name:str
    private_folder:bool=True

def inspect_movie(working,video,nfo,patterns,probe=probe_video,*,local_structure=False):
    working=Path(working).absolute();video=Path(video).absolute();nfo=Path(nfo).absolute()
    if not video.is_relative_to(working) or not nfo.is_relative_to(working):
        raise ValueError(_('Movie is outside the working folder.'))
    if video.is_symlink() or nfo.is_symlink() or not video.is_file() or not nfo.is_file():
        raise ValueError(_('Movie or NFO is missing or is a link.'))
    # Never move from a linked folder in the working tree.
    for p in (video.parent,*video.parent.parents):
        if p==working:break
        if p.is_symlink() or getattr(p,'is_junction',lambda:False)():
            raise ValueError(_('Movie or NFO is missing or is a link.'))
    entries=list(video.parent.iterdir())
    count=sum(p.is_file() and any(fnmatch.fnmatch(p.name.lower(),pat.lower()) for pat in patterns)
              and not (p.stem.lower().endswith('-trailer') or p.stem.lower()=='trailer') for p in entries)
    private_folder=video.parent!=working and count==1
    if private_folder:
        # A category containing a single loose video is not necessarily a
        # private movie folder. Recognize actual film folders conservatively.
        from movie_scraper import target_movie_parts, has_movie_folder_suffix
        cfg=effective(ROOT/'movie_scraper_config.json')
        global_cfg=effective(ROOT/'Media-Buddy.json')
        naming=cfg.get('Filenaming',{}).get('Rename',{})
        try:
            tree=nfo_reader.parse(nfo).getroot()
            parts=target_movie_parts(tree,naming.get('Movie') or '{Title} ({Year})\\{Title}',global_cfg.get('ReplaceChar',' '))
            named=has_movie_folder_suffix(video.parent,working,parts[:-1])
        except (ValueError, OSError, ET.ParseError):
            named=False
        private_folder=(named or video.parent.name.casefold()==video.stem.casefold()
                        or nfo.name.casefold()=='movie.nfo'
                        or ((video.parent/'poster.jpg').is_file() and (video.parent/'fanart.jpg').is_file()))
    if nfo.stem.casefold()!=video.stem.casefold() and not (private_folder and nfo.name.casefold()=='movie.nfo'):
        raise ValueError(_('Movie NFO is not unambiguously associated with the video.'))
    try:info={} if local_structure else probe(video)
    except (OSError,ValueError,subprocess.SubprocessError):info={}
    facts=read_movie(nfo,video,info)
    if not facts.ids:raise ValueError(_('No IMDb or TMDB ID in the movie NFO.'))
    associated=[(nfo,'nfo')]
    art=art_names()
    role_suffixes=ROLE_SUFFIXES|{Path(a).stem.casefold() for a in art}
    for path in entries:
        if path in (video,nfo) or not path.is_file():continue
        name=path.name.casefold()
        prefix=video.stem.casefold()
        ext=path.suffix.lower()
        role=None
        if ext in SIDE_EXT and name.startswith(prefix+'.') and ext!='.nfo':role='prefixed'
        elif name.startswith(prefix+'-'):
            tail=name[len(prefix)+1:]
            if Path(tail).stem in role_suffixes and (ext in SIDE_EXT or (Path(tail).stem=='trailer' and ext in TRAILER_EXT)):
                role='prefixed'
        elif private_folder and (name in art or (path.stem.casefold()=='trailer' and ext in TRAILER_EXT)):
            role='generic'
        if role:
            if path.is_symlink():raise ValueError(_('Movie support file is a link.'))
            associated.append((path,role))
    return Movie(video,nfo,facts,tuple(associated),component(video.parent.name if private_folder else video.stem),private_folder)

def old_parent(path):
    sep='\\' if '://' not in path and ('\\' in path) else '/'
    return path.rsplit(sep,1)[0]+sep

def prepare_destination(client,rules,movie,lookup,resolve):
    if lookup.get('conflicts'):raise ValueError(_('Conflicting movie IDs or missing library paths.'))
    paths=[]
    for match in lookup.get('matches',[]):
        for path in match.get('paths',[]):
            if not any(same_path(path,p) for p in paths):paths.append(path)
    if len(paths)>1:raise ValueError(_('More than one existing movie matches; no automatic replacement.'))
    # Only sources explicitly designated in the film rules can be touched.
    allowed=[r.destination.source for r in rules]
    if paths and not any(relative_parts_safe(source,paths[0]) is not None for source in allowed):
        raise ValueError(_('Existing movie is outside configured movie sources; protected.'))
    plan=route_movie(movie.facts,rules,paths)
    if plan.action=='relocate':
        raise ValueError(_('Movie belongs in a different filing category. Relocation with playback-state preservation is not available in this test.'))
    if plan.action=='ask':
        dest=resolve(movie,rules)
        if dest is None:return None
    else:dest=plan.destination
    if paths:
        path=paths[0]
        candidates=[source_for(client,p) for p in dict.fromkeys(allowed) if relative_parts_safe(p,path)]
        # Select most specific source.
        if not candidates:raise ValueError(_('Existing movie is outside configured movie sources; protected.'))
        source=min(candidates,key=lambda t:len(relative_parts(t.source_path,path)))
        rel=relative_parts(source.source_path,path)
        if Path(rel[-1]).suffix.lower()!=movie.video.suffix.lower():
            raise ValueError(_('Existing movie has a different container. Replacement deferred.'))
        if plan.action=='keep' and dest is None:
            # Infer only an unambiguous layout from a matching explicit rule.
            matching=[r.destination for r in rules if relative_parts_safe(r.destination.path,path)]
            if not matching:raise ValueError(_('Existing movie is outside configured filing categories; protected.'))
            dest=max(matching,key=lambda d:len(d.folders))
        inner=relative_parts_safe(dest.path,path) if dest is not None else None
        if not inner or (dest.layout=='flat' and len(inner)!=1) or (dest.layout=='folder' and len(inner)<2):
            raise ValueError(_('Existing movie is outside configured filing categories; protected.'))
        return source,tuple(rel),dest.layout,True,old_parent(path)
    if dest is None or dest not in [r.destination for r in rules]:
        raise ValueError(_('Choose a configured movie filing destination.'))
    source=source_for(client,dest.source)
    parts=tuple(component(p) for p in dest.folders)
    rel=parts+((movie.folder_name,) if dest.layout=='folder' else ())+ (component(movie.video.name),)
    return source,rel,dest.layout,False,None


def prepare_local_destination(client,source_path,working,movie,lookup):
    """Mirror the exact relative work tree, without evaluating metadata rules."""
    source=source_for(client,source_path)
    rel=tuple(component(p) for p in movie.video.relative_to(Path(working).absolute()).parts)
    layout='folder' if movie.private_folder else 'flat'
    if lookup.get('conflicts'):
        raise ValueError(_('Conflicting movie IDs or missing library paths.'))
    paths=[]
    for match in lookup.get('matches',[]):
        for path in match.get('paths',[]):
            if not any(same_path(path,p) for p in paths):paths.append(path)
    if len(paths)>1:
        raise ValueError(_('More than one existing movie matches; no automatic replacement.'))
    if paths:
        old=relative_parts_safe(source.source_path,paths[0])
        if not old:
            raise ValueError(_('Existing movie is outside configured movie sources; protected.'))
        # Do not silently override the user's filing decision, or destroy
        # playback history by moving an indexed title to another directory.
        if not same_path(join_native(source.source_path,rel[:-1],folder=True),old_parent(paths[0])):
            raise ValueError(_('Movie belongs in a different filing category. Relocation with playback-state preservation is not available in this test.'))
        if Path(old[-1]).suffix.lower()!=movie.video.suffix.lower():
            raise ValueError(_('Existing movie has a different container. Replacement deferred.'))
        return source,tuple(old),layout,True,old_parent(paths[0])
    return source,rel,layout,False,None

def relative_parts_safe(root,path):
    try:return relative_parts(root,path)
    except ValueError:return None

def indexed_movie_present(root,video_dest,layout):
    """Distinguish a missing indexed file from an unavailable destination.

    A missing leaf (or missing movie directory) is accepted only when its
    parent can actually be listed and the name is absent from that listing.
    Never recreate a missing source/category or a dangling link.
    """
    def unavailable():
        return OSError(_('Indexed movie destination is not accessible; transfer skipped.'))
    def absent_child(path,error):
        # Windows network errors can map to FileNotFoundError, too.
        if getattr(error,'winerror',None) not in (None,2,3):
            raise unavailable() from error
        try:
            with os.scandir(path.parent) as entries:
                if any(entry.name.casefold()==path.name.casefold() for entry in entries):
                    raise unavailable()
        except OSError as exc:
            raise unavailable() from exc

    try:
        info=video_dest.lstat()
    except FileNotFoundError as exc:
        missing=exc
    except OSError as exc:
        raise unavailable() from exc
    else:
        if not stat.S_ISREG(info.st_mode):
            raise unavailable()
        if getattr(info,'st_file_attributes',0)&stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(_('A linked destination file is not replaced.'))
        return True

    if getattr(missing,'winerror',None) not in (None,2,3):
        raise unavailable() from missing
    parent=video_dest.parent
    try:
        info=parent.stat()
    except FileNotFoundError as exc:
        # Only the actual movie folder may be missing, not its category.
        if (getattr(exc,'winerror',None) not in (None,2,3) or
                layout!='folder' or parent==root or not parent.is_relative_to(root)):
            raise unavailable() from exc
        try:
            parent.lstat()
        except FileNotFoundError as link_error:
            absent_child(parent,link_error)
        except OSError as link_error:
            raise unavailable() from link_error
        else:
            # Dangling symlink / junction, not a genuinely absent folder.
            raise unavailable() from exc
    except OSError as exc:
        raise unavailable() from exc
    else:
        if not stat.S_ISDIR(info.st_mode):
            raise unavailable()
        absent_child(video_dest,missing)
    return False


def transfer(movie,root,relative,layout,existing,progress,*,file_progress=None):
    root=Path(root)
    if not root.is_absolute() or not root.is_dir():raise OSError(_('Media source is not accessible.'))
    video_dest=root.joinpath(*relative)
    physical_from=movie.video.parent.resolve();physical_to=video_dest.parent.resolve()
    if (physical_from==physical_to or physical_from in physical_to.parents or
            physical_to in physical_from.parents):
        raise ValueError(_('Working folder and library folder are identical or overlapping.'))
    if video_dest.is_symlink():raise ValueError(_('A linked destination file is not replaced.'))
    indexed_present=indexed_movie_present(root,video_dest,layout) if existing else False
    if existing and not indexed_present:
        progress(gui_text('Indexed movie file is missing; restoring: {path}').format(path=video_dest))
    if not existing and os.path.lexists(video_dest):raise FileExistsError(_('Destination already exists: {path}').format(path=video_dest))
    if existing:
        for old_nfo in (video_dest.with_suffix('.nfo'),video_dest.parent/'movie.nfo'):
            if old_nfo.is_file():
                if not ids_match(movie.facts.ids,read_movie(old_nfo,video_dest).ids):
                    raise ValueError(_('Existing movie NFO has conflicting IDs.'))
    pairs=[]
    for src,role in movie.support:
        if role=='nfo':name=video_dest.stem+'.nfo'
        elif role=='prefixed':
            name=video_dest.stem+src.name[len(movie.video.stem):]
        elif layout=='flat':name=video_dest.stem+'-'+src.name
        else:name=src.name
        pairs.append((src,video_dest.parent/component(name)))
    pairs.append((movie.video,video_dest))
    if len({str(d).casefold() for _,d in pairs})!=len(pairs):
        raise ValueError(_('Conflicting destination file names.'))
    if not existing and layout=='folder' and video_dest.parent.is_dir():
        if any(video_dest.parent.iterdir()):
            raise FileExistsError(_('Destination already exists: {path}').format(path=video_dest.parent))
    planned=[]
    for src,dest in pairs:
        old=None
        if os.path.lexists(dest):
            # A previously missing file may have appeared since our check.
            # Do not silently overwrite it based solely on a stale DB row.
            if dest==video_dest and existing and not indexed_present:
                raise IOError(_('Destination changed during the transfer: {path}').format(path=dest))
            if not existing or not dest.is_file() or dest.is_symlink():raise FileExistsError(_('Destination already exists: {path}').format(path=dest))
            old=fingerprint(dest)
        planned.append((src,dest,fingerprint(src),old))
    if existing:
        if not video_dest.parent.is_dir():
            # Only the final movie folder can be recreated. Recheck just
            # before mkdir rather than recursively creating missing parents.
            if indexed_present or layout!='folder' or indexed_movie_present(root,video_dest,layout):
                raise OSError(_('Indexed movie destination is not accessible; transfer skipped.'))
            video_dest.parent.mkdir()
    else:
        make_child_dirs(root,tuple(relative[:-1]))
    return video_dest, install_verified_batch(planned,progress,file_progress)

def install_verified_batch(planned,progress,file_progress=None):
    """Shared verified copy/install/remove transaction. Caller validates paths and replacement identity."""
    staged=[];installed=[];backups=[];deleting=False
    try:
        for src,dest,fp,old in planned:
            fd,tempname=tempfile.mkstemp(prefix='.mb-transfer-',suffix='.tmp',dir=dest.parent)
            temp=Path(tempname);staged.append((src,dest,fp,old,temp))
            copy_verified(src,temp,fp,fd,progress,file_progress)
        for src,dest,fp,old,temp in staged:
            progress(gui_text('Installing: {name}').format(name=dest.name))
            if fingerprint(src)!=fp:raise IOError(_('File changed or verification failed: {name}').format(name=src.name))
            if old is not None:
                if dest.is_symlink() or fingerprint(dest)!=old:
                    raise IOError(_('Destination changed during the transfer: {path}').format(path=dest))
                fd,bname=tempfile.mkstemp(prefix='.mb-backup-',suffix='.tmp',dir=dest.parent);os.close(fd)
                backup=Path(bname)
                try:os.replace(dest,backup)
                except Exception:backup.unlink(missing_ok=True);raise
                backups.append((dest,backup))
            install_exclusive(temp,dest);installed.append((dest,fingerprint(dest)))
        for src,dest,fp,old,temp in staged:
            if fingerprint(src)!=fp:raise IOError(_('Source changed; remaining originals retained.'))
        progress(gui_text('Removing transferred source files.'))
        deleting=True
        for src,dest,fp,old,temp in staged:
            if fingerprint(src)!=fp:raise IOError(_('Source changed; remaining originals retained.'))
            src.unlink()
    except Exception as exc:
        if not deleting:
            for dest,fp in reversed(installed):
                try:
                    if fingerprint(dest)==fp:dest.unlink()
                except OSError:pass
            for dest,backup in reversed(backups):
                try:
                    if not os.path.lexists(dest):install_exclusive(backup,dest)
                except OSError:pass
        kept=[str(b) for d,b in backups if b.exists()]
        if kept:raise IOError(exception_message(exc)+' | '+_('Previous versions retained at: {paths}').format(paths=', '.join(kept))) from exc
        raise
    finally:
        for src,dest,fp,old,temp in staged:
            try:temp.unlink(missing_ok=True)
            except OSError:pass
    kept=[]
    for dest,backup in backups:
        try:backup.unlink()
        except OSError:kept.append(str(backup))
    return kept

def remove_empty_movie_folder(working,folder):
    """Remove only the transferred movie's empty source folder.

    Never remove the working root, follow linked/junction subfolders or
    recursively delete anything. A nonempty directory is a normal outcome.
    """
    working=Path(working).absolute()
    folder=Path(folder).absolute()
    if not folder.is_relative_to(working) or folder==working:return False
    parts=folder.relative_to(working).parts
    if '..' in parts:return False
    try:
        # lstat also detects Windows reparse points without following them.
        current=working
        for part in parts:
            current=current/part
            info=current.lstat()
            if (not stat.S_ISDIR(info.st_mode) or
                getattr(info,'st_file_attributes',0)&stat.FILE_ATTRIBUTE_REPARSE_POINT):
                return False
        physical_root=working.resolve(strict=True)
        physical_folder=folder.resolve(strict=True)
        if physical_folder==physical_root or not physical_folder.is_relative_to(physical_root):
            return False
        # rmdir checks emptiness atomically; even a hidden file prevents removal.
        folder.rmdir()
    except FileNotFoundError:
        return False
    except OSError as exc:
        if exc.errno in (errno.ENOTEMPTY,errno.EEXIST) or getattr(exc,'winerror',None)==145:
            return False
        raise
    return True


def lookup(state,cid,lid,movies,interrupted=lambda:False):
    result=[]
    for start in range(0,len(movies),128):
        chunk=movies[start:start+128]
        reply=query(state,cid,lid,{'media_type':'movies','ids_batch':[movie.facts.ids for movie in chunk]},interrupted)
        rows=reply.get('results')
        if not isinstance(rows,list) or len(rows)!=len(chunk):raise RuntimeError(_('Library lookup failed.'))
        result.extend(rows)
    return result

def scan_group(state,cid,source,relative,native,movies,progress,cancel=lambda:False):
    check_import_cancel(cancel)
    cmd=state.queue_scan(cid,source.library_id,source.source_id,source.path_index,
                         relative_path=list(relative) or None,native_path=native if relative else None)
    labels={'queued':gui_text('Import requested.'),'accepted':gui_text('Import accepted by the library client.'),
            'started':gui_text('Database import running.'),'finished':gui_text('Checking imported movies in the library.')}
    try:
        wait_for_tracked_scan(state,cid,cmd,progress,labels,cancel)
        check_import_cancel(cancel)
        results=lookup(state,cid,source.library_id,[m for m,rel in movies],cancel)
        check_import_cancel(cancel)
        checks=[]
        for (movie,rel),result in zip(movies,results):
            expected=join_native(source.source_path,rel)
            checks.append(not result.get('conflicts') and any(
                same_path(expected,p) for match in result.get('matches',[]) for p in match.get('paths',[])))
        if all(checks):state.mark_scan_verified(cmd)
        return checks
    except Exception:
        state.abandon_scan(cmd,'local_wait_failed')
        check_import_cancel(cancel)
        raise


def run_batch(state,cid,working,entries,patterns,rules,root_for,resolve,progress,record,stop=lambda:False,probe=probe_video,*,file_progress=None,local_source=None,resources=None,on_import=lambda:None,cancel_import=lambda:False):
    client=current_client(state,cid)
    if not rules and not local_source:raise ValueError(_('Configure movie filing rules first.'))
    if local_source:
        source=source_for(client,local_source)
        root=root_for(source)
        if not root:raise ValueError(_('No local path is configured for this media source.'))
        work=Path(working).absolute();dest=Path(root).absolute()
        if work==dest or work in dest.parents or dest in work.parents:
            raise ValueError(_('Working folder and library folder are identical or overlapping.'))
    else:
        for rule in rules:source_for(client,rule.destination.source)
    if (state.status().get('library_scan') or {}).get('state') in ('queued','accepted','started'):
        raise RuntimeError(_('Another database import is already being tracked.'))
    result={'moved':0,'verified':0,'replaced':0,'errors':0,'skipped':0,'remaining':len(entries),'stopped':False}
    inspected=[]
    for video,nfo in entries:
        if stop():break
        try:
            progress(gui_text('Inspecting movie: {name}').format(name=Path(video).name))
            inspected.append(inspect_movie(working,video,nfo,patterns,probe,local_structure=bool(local_source)))
        except Exception as exc:result['errors']+=1;record(video,exception_message(exc),True)
    if not inspected:
        result['stopped']=stop();return result
    lid=source_for(client,local_source or rules[0].destination.source).library_id
    progress(gui_text('Looking up movies in the library.'))
    found=lookup(state,cid,lid,inspected,stop)
    pending=defaultdict(list)
    for i,(movie,answer) in enumerate(zip(inspected,found)):
        if stop():break
        # Reject duplicates in the same working batch, even when only one ID overlaps.
        if any(i!=j and ids_match(movie.facts.ids,other.facts.ids) for j,other in enumerate(inspected)):
            result['errors']+=1;record(movie.video,_('Duplicate movie IDs in the working folder.'),True);continue
        try:
            client=current_client(state,cid)
            plan=(prepare_local_destination(client,local_source,working,movie,answer) if local_source
                  else prepare_destination(client,rules,movie,answer,resolve))
            if plan is None:result['skipped']+=1;continue
            source,rel,layout,existing,native=plan
            local=root_for(source)
            if not local:raise ValueError(_('No local path is configured for this media source.'))
            if resources is not None:
                resources.ensure(state,cid,source,progress,stop)
                if source_for(current_client(state,cid),source.source_path)!=source:
                    raise RuntimeError(_('Client or media source changed. Please look up the series again.'))
            # Check overlap physically only after the actual source is ready.
            work=Path(working).resolve();destroot=Path(local).resolve()
            if work==destroot or work in destroot.parents or destroot in work.parents:
                raise ValueError(_('Working folder and library folder are identical or overlapping.'))
            progress(gui_text('Transferring movie: {name}').format(name=movie.facts.title))
            dest,backups=transfer(movie,local,rel,layout,existing,progress,file_progress=file_progress)
            result['moved']+=1;result['replaced']+=int(existing)
            record(movie.video,_('Transferred to: {path}').format(path=dest),False)
            pending[(source,rel[:-1],native)].append((movie,rel))
            if resources is not None:resources.moved(cid,source)
            # The verified file transfer succeeded. Folder cleanup is separate:
            # even if it cannot be removed, the transferred movie must be scanned.
            try:
                if movie.private_folder and remove_empty_movie_folder(working,movie.video.parent):
                    record(movie.video,_('Removed empty movie folder: {path}').format(path=movie.video.parent),False)
            except OSError as exc:
                record(movie.video,_('Could not remove movie folder: {path} ({error})').format(
                    path=movie.video.parent,error=exc),True)
            if backups:
                result['errors']+=1;record(movie.video,_('Previous versions retained at: {paths}').format(paths=', '.join(backups)),True)
        except Exception as exc:result['errors']+=1;record(movie.video,exception_message(exc),True)
    cannot_scan=False
    if pending:on_import()
    for (source,relative,native),movies in pending.items():
        try:
            check_import_cancel(cancel_import)
            if cannot_scan:raise RuntimeError(_('Previous import status is unknown; no further scans started.'))
            if resources is not None:resources.ensure(state,cid,source,progress,cancel_import,recheck=True)
            if source_for(current_client(state,cid),source.source_path)!=source:
                raise RuntimeError(_('Client or media source changed. Please look up the series again.'))
            checks=scan_group(state,cid,source,relative,native,movies,progress,cancel_import)
            for (movie,rel),ok in zip(movies,checks):
                if ok:result['verified']+=1;record(movie.video,_('Movie transferred and verified in the library.'),False)
                else:result['errors']+=1;record(movie.video,_('The library client finished the import, but the movie could not be verified.'),True)
        except Exception as exc:
            result['errors']+=len(movies)
            for movie,rel in movies:record(movie.video,exception_message(exc),True)
            if (state.status().get('library_scan') or {}).get('state') in ('queued','accepted','started','unknown'):cannot_scan=True
    result['remaining']=len(entries)-result['moved'];result['stopped']=stop() or cancel_import();result['import_cancelled']=cancel_import()
    return result
