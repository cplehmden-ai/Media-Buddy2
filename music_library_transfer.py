"""Audio library transfer (Test 288). Protocol- and database-independent.

The selected source is the sole destination. Files already organized by the
scraper keep their logical relative paths in local-structure mode.
"""
from app_paths import DATA_ROOT
from collections import Counter
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time
import unicodedata

from configuration_store import effective
from gui_i18n import _ as gui_text
from log_text import log_message as _, exception_message
from library_paths import component, same_path, join_native
from movie_library_transfer import install_verified_batch
from musicvideo_library_transfer import automatic_root, excluded_source, validate_destination
from series_library_api import query
from series_library_transfer import Target, fingerprint, copy_verified, install_exclusive, digest

FEATURE = 'music_transfer_v1'
EXTENSIONS = {'.mp3','.flac','.ogg','.opus','.m4a','.mp4','.wav','.aiff','.aif'}
LYRICS = {'.lrc','.txt','.cue'}
ARTIST_FILES = {'artist.nfo','folder.jpg','folder.jpeg','folder.png','fanart.jpg','banner.jpg','clearlogo.png'}
ALBUM_FILES = {'album.nfo','folder.jpg','folder.jpeg','folder.png','cover.jpg','cover.jpeg','cover.png',
               'discart.png','disc.png','cdart.png','front.jpg','front.jpeg','front.png',
               'back.jpg','back.png','booklet.jpg','booklet.png'}
# Only recognizable support types may be cleaned. Any remaining audio,
# archive, unrecognized file or linked directory blocks the entire cleanup.
# Extra support files are copied and verified before removal, not discarded.
ALBUM_SUPPORT_SUFFIXES = {'.nfo','.jpg','.jpeg','.png','.webp','.gif','.bmp','.tif','.tiff',
                          '.lrc','.txt','.cue','.log','.m3u','.m3u8','.sfv','.md5','.sha1',
                          '.sha256','.accurip','.pdf','.ico'}
ALBUM_CACHE_FILES = {'thumbs.db','desktop.ini','.ds_store'}
ROOT = DATA_ROOT

def sources(client):
    return [Target(lid,sid,i,p,source['name'],(),False)
            for lid,lib in client.get('libraries',{}).items() if lib.get('media_type')=='music'
            for sid,source in client.get('sources',{}).get(lid,{}).items()
            for i,p in enumerate(source.get('paths',[])) if same_path(p,p)]

def compatible(state):
    return [c for c in state.clients_snapshot()
            if c.get('last_seen_seconds',999999)<20 and FEATURE in c.get('features',[])
            and {'library.find','library.scan'} <= set(c.get('capabilities',[]))
            and any(lib.get('media_type')=='music' for lib in c.get('libraries',{}).values())]

def current_client(state,cid):
    client=next((c for c in compatible(state) if c['client_id']==cid),None)
    if not client:raise RuntimeError(_('Client or media source changed. Please look up the music sources again.'))
    return client

def read_tags(path):
    # Same centrally configured FFprobe used by the music scraper. No queries
    # to external services and no GUI imports in the worker.
    from tool_manager import get_tool
    reply=subprocess.run([str(get_tool('ffprobe')),'-v','error','-show_entries','format_tags:stream=codec_type:stream_disposition=attached_pic',
                          '-of','json',str(path)],capture_output=True,encoding='utf-8',
                         errors='replace',timeout=30,check=True)
    result=json.loads(reply.stdout)
    streams=result.get('streams',[])
    if not any(s.get('codec_type')=='audio' for s in streams) or any(
            s.get('codec_type')=='video' and not s.get('disposition',{}).get('attached_pic') for s in streams):
        raise ValueError(_('Unsupported audio format.'))
    data=result.get('format',{}).get('tags',{})
    return {str(k).lower():str(v).strip() for k,v in data.items()}

def tag(data,*keys):
    return next((str(data.get(k) or '').strip() for k in keys if data.get(k)),'')

def norm(value):
    return unicodedata.normalize('NFC',str(value)).strip().casefold()

def artist_key(value):
    value=unicodedata.normalize('NFKD',str(value)).casefold()
    return ' '.join(re.sub(r'[\u2010-\u2015\u2212\u00ad-]',' ',
                           ''.join(c for c in value if not unicodedata.combining(c))).split())

def num(data,*keys):
    value=tag(data,*keys).split('/',1)[0].strip()
    return int(value) if value.isdigit() else None

def facts(data):
    artist=tag(data,'artist','performer','band')
    albumartist=tag(data,'album_artist','albumartist','album performer','album_performer') or artist
    return (artist,albumartist,tag(data,'album'),tag(data,'title'),
            num(data,'disc','discnumber'),num(data,'track','tracknumber'))

def same_track(a,b):
    # A same-path replacement is permitted only with matching embedded
    # metadata. Different containers and ambiguous titles are protected.
    for keys in (('musicbrainz_trackid','musicbrainz_recordingid','musicbrainz recording id'),
                 ('musicbrainz_albumid','musicbrainz_releaseid','musicbrainz album id')):
        x,y=tag(a,*keys),tag(b,*keys)
        if x and y and norm(x)!=norm(y):return False
    a,b=facts(a),facts(b)
    if not all(a[i] and b[i] and norm(a[i])==norm(b[i]) for i in (0,1,3)):return False
    if norm(a[2])!=norm(b[2]):return False
    if any(x is not None and y is not None and x!=y for x,y in zip(a[4:],b[4:])):return False
    return True

def part(value):
    value=re.sub(r'[<>:"/\\|?*\x00-\x1f]','_',str(value)).strip(' .')
    if not value:raise ValueError(_('Invalid music folder name.'))
    # Windows device names are invalid even in a component with extension.
    if value.split('.')[0].upper() in {'CON','PRN','AUX','NUL',*(f'COM{i}' for i in range(1,10)),*(f'LPT{i}' for i in range(1,10))}:
        raise ValueError(_('Invalid music folder name.'))
    return component(value)

def safe_component(value):
    # Local structure must be retained literally, not silently sanitized.
    if part(value)!=value:raise ValueError(_('Invalid music folder name.'))
    return value

def pattern(config,key,default,values):
    return part(str(config.get(key) or default).format(**values))

def regular(path):
    info=path.lstat()
    return stat.S_ISREG(info.st_mode) and not (getattr(info,'st_file_attributes',0)&stat.FILE_ATTRIBUTE_REPARSE_POINT)

def check_source(working,path):
    path=Path(path).absolute()
    if not path.is_relative_to(working) or not path.resolve().is_relative_to(working.resolve()) or not regular(path):
        raise ValueError(_('Source file is not a regular file inside the working folder.'))
    for parent in path.parents:
        if parent==working:break
        info=parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info,'st_file_attributes',0)&stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(_('Source file is not a regular file inside the working folder.'))
    return path

def nfo_name(path,kind,field):
    import nfo_reader
    if not os.path.lexists(path):return ''
    if not regular(path):raise ValueError(_('Source file is not a regular file inside the working folder.'))
    root=nfo_reader.parse(path).getroot()
    return (root.findtext(field) or '').strip() if root.tag==kind else ''

def layout(working,track,data,method,config):
    """Return relative track path and album/artist support folder mappings."""
    artist,albumartist,album,title,disc,number=facts(data)
    if not (artist and albumartist and title):raise ValueError(_('Audio file must contain artist and title tags.'))
    values={'artist':albumartist,'albumartist':albumartist,'album':album or 'Singles',
            'year':tag(data,'date','year','originaldate')[:4] or 'Unknown','disc':disc or 1}
    try:
        artist_part=pattern(config,'ArtistFolderPattern','{albumartist}',values)
        album_part=pattern(config,'AlbumFolderPattern','{year} - {album}',values) if album else 'Singles'
    except (ValueError,KeyError,IndexError):
        if method!='local':raise
        # Invalid naming templates do not change a user-selected local layout.
        artist_part=part(albumartist);album_part=part(album or 'Singles')
    parents=[]
    for parent in track.parents:
        if parent==working:break
        parents.append(parent)
    artist_folder=next((p for p in parents if artist_key(p.name) in
                        {artist_key(albumartist),artist_key(artist_part)} or
                        artist_key(nfo_name(p/'artist.nfo','artist','name'))==artist_key(albumartist)),None)
    album_folder=next((p for p in parents if p!=artist_folder and
                       (os.path.lexists(p/'album.nfo') or artist_key(p.name) in
                        {artist_key(album or 'Singles'),artist_key(album_part)})),None)
    if album_folder is None and os.path.lexists(working/'album.nfo') and working not in (artist_folder,):
        album_folder=working
    if album_folder is None and track.parent!=artist_folder and track.parent!=working:
        # A disc folder beneath a recognizable album directory must not
        # become an album in its own right.
        if (re.match(r'(?i)^(?:cd|disc|disk|bonus)(?:[\s_-]|\d|$)',track.parent.name)
                and track.parent.parent not in (working,artist_folder)):
            album_folder=track.parent.parent
        else:album_folder=track.parent
    if method=='local':
        rel=tuple(safe_component(p) for p in track.relative_to(working).parts)
        artist_dest=artist_folder.relative_to(working).parts if artist_folder else None
        album_dest=album_folder.relative_to(working).parts if album_folder else None
    elif method=='tags':
        artist_dest=(artist_part,)
        album_dest=artist_dest+(album_part,)
        inner=track.parent.relative_to(album_folder).parts if album_folder else ()
        if not inner and disc and disc>1 and album_folder is None:
            inner=(pattern(config,'DiscFolderPattern','CD {disc}',values),)
        rel=album_dest+tuple(safe_component(p) for p in inner)+(safe_component(track.name),)
    else:raise ValueError(_('Invalid music filing method.'))
    return rel,artist_folder,artist_dest,album_folder,album_dest

def child_dir(root,parts,working):
    """Allow existing intended junctions, never reach back into staging.
    No mkdir(parents=True) — an unavailable source is not created."""
    working=working.resolve()
    current=root
    for name in parts:
        name=safe_component(name)
        matches=[p for p in current.iterdir() if p.name.casefold()==name.casefold()]
        if matches:
            if len(matches)!=1 or matches[0].name!=name or not matches[0].is_dir():
                raise ValueError(_('Conflicting destination file names.'))
            current=matches[0]
        else:
            current=current/name
            current.mkdir()
        physical=current.resolve(strict=True)
        if physical==working or physical in working.parents or working in physical.parents:
            raise ValueError(_('Working folder and library folder are identical or overlapping.'))
    return current

def exact(folder,name):
    matches=[p for p in folder.iterdir() if p.name.casefold()==name.casefold()]
    if not matches:return None
    if len(matches)!=1 or matches[0].name!=name or not regular(matches[0]):
        raise ValueError(_('Conflicting destination file names.'))
    return matches[0]

def copy_support_file(working,src,destdir,progress,file_progress):
    check_source(working,src)
    name=safe_component(src.name)
    old=exact(destdir,name)
    if old is not None:return old  # Existing shared artwork is authoritative.
    fp=fingerprint(src)
    fd,tempname=tempfile.mkstemp(prefix='.mb-transfer-',suffix='.tmp',dir=destdir)
    temp=Path(tempname)
    try:
        copy_verified(src,temp,fp,fd,progress,file_progress)
        install_exclusive(temp,destdir/name)
    finally:temp.unlink(missing_ok=True)
    return destdir/name

def copy_support(working,source,root,parts,names,progress,file_progress):
    if source is None or parts is None:return
    files=[p for p in source.iterdir() if p.name.casefold() in names]
    if not files:return
    destdir=child_dir(root,parts,working)
    for src in files:
        copy_support_file(working,src,destdir,progress,file_progress)

def album_cleanup_target(working,track,plan,data,config):
    """Never clean a staging root, artist or a fallback/ambiguous category."""
    _,artist,_,album,dest=plan
    if (album is None or not dest or album==working or album==artist or
            not album.is_relative_to(working) or album not in track.parents):return None
    _,albumartist,title,_,disc,_=facts(data)
    values={'artist':albumartist,'albumartist':albumartist,'album':title or 'Singles',
            'year':tag(data,'date','year','originaldate')[:4] or 'Unknown','disc':disc or 1}
    names={artist_key(title or 'Singles')}
    try:names.add(artist_key(pattern(config,'AlbumFolderPattern','{year} - {album}',values)))
    except (ValueError,KeyError,IndexError):pass
    if artist_key(album.name) not in names:
        try:
            if not nfo_name(album/'album.nfo','album','title'):return None
        except Exception:return None  # Invalid NFO is not evidence of an album.
    return album,tuple(dest)

def cleanup_directory(working,folder):
    """Validate the entire source path without traversing links/junctions."""
    if folder==working or not folder.is_relative_to(working):return False
    current=working
    for component_name in folder.relative_to(working).parts:
        if component_name=='..':return False
        current=current/component_name
        info=current.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info,'st_file_attributes',0)&stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return False
    physical_root=working.resolve(strict=True);physical=folder.resolve(strict=True)
    return physical!=physical_root and physical.is_relative_to(physical_root)

def cleanup_inventory(working,album):
    """Snapshot only a support-only album tree; fail closed on other contents."""
    stack=[album];files={};directories={}
    while stack:
        folder=stack.pop()
        if not cleanup_directory(working,folder):return None
        info=folder.lstat();directories[folder]=(info.st_dev,info.st_ino)
        for item in folder.iterdir():
            info=item.lstat()
            if getattr(info,'st_file_attributes',0)&stat.FILE_ATTRIBUTE_REPARSE_POINT:return None
            if stat.S_ISDIR(info.st_mode):stack.append(item);continue
            if (not stat.S_ISREG(info.st_mode) or item.name.casefold()=='artist.nfo' or
                    (item.suffix.lower() not in ALBUM_SUPPORT_SUFFIXES and
                     item.name.casefold() not in ALBUM_CACHE_FILES)):return None
            files[item]=fingerprint(item)
    return files,directories

def remove_transferred_album(working,album,root,album_dest,transferred,progress,file_progress):
    """After verified import, remove only copied support and empty directories.

    No recursive deletion, no guessed leftovers, no changes to artist folders.
    A new or unrecognized file blocks cleanup; extra support is preserved at
    the destination. Existing shared album assets remain authoritative.
    """
    snapshot=cleanup_inventory(working,album)
    if snapshot is None:return False
    files,dirs=snapshot
    root=validate_destination(working,root)
    def unchanged_targets(targets):
        return all(regular(path) and fingerprint(path)==fp for path,fp in targets)
    if not unchanged_targets(transferred):return False
    support_targets=[]
    for src,fp in files.items():
        check_source(working,src)
        if fingerprint(src)!=fp:return False
        if src.name.casefold() in ALBUM_CACHE_FILES:continue
        relative=src.relative_to(album)
        destdir=child_dir(root,album_dest+relative.parts[:-1],working)
        dest=copy_support_file(working,src,destdir,progress,file_progress)
        # Do not silently discard a distinct, extra booklet/marker/sidecar
        # just because the destination already contains the same file name.
        if src.name.casefold() not in ALBUM_FILES and digest(src)!=digest(dest):return False
        support_targets.append((dest,fingerprint(dest)))
    if (cleanup_inventory(working,album)!=snapshot or not unchanged_targets(transferred) or
            not unchanged_targets(support_targets)):return False
    for src,fp in files.items():
        check_source(working,src)
        if fingerprint(src)!=fp:return False
        src.unlink()
    for folder in sorted(dirs,key=lambda p:len(p.parts),reverse=True):
        if not cleanup_directory(working,folder):return False
        info=folder.lstat()
        if (info.st_dev,info.st_ino)!=dirs[folder]:return False
        folder.rmdir()  # Never removes a directory containing a new file.
    return True

def transfer(working,track,root,plan,data,copy_artist,progress,*,file_progress=None,reader=read_tags):
    working=Path(working).absolute();root=validate_destination(working,root)
    track=check_source(working,track)
    rel,artist,artist_dest,album,album_dest=plan
    destdir=child_dir(root,rel[:-1],working)
    dest=destdir/safe_component(rel[-1])
    source_files=list(track.parent.iterdir())
    # No ambiguous sidecar ownership across containers.
    def other_audio(path):return path.suffix.lower() in EXTENSIONS and path.stem.casefold()==track.stem.casefold()
    if any(p!=track and other_audio(p) for p in source_files):
        raise ValueError(_('Conflicting destination file names.'))
    if any(other_audio(p) and p.name!=dest.name for p in destdir.iterdir()):
        raise ValueError(_('Another audio file with the same base name already exists.'))
    old=exact(destdir,dest.name)
    old_fp=fingerprint(old) if old else None
    if old and not same_track(data,reader(old)):
        raise ValueError(_('Existing audio file has no matching artist, album and title.'))
    if old and fingerprint(old)!=old_fp:
        raise IOError(_('Destination changed during the transfer: {path}').format(path=old))
    lyrics=[p for p in source_files if p.suffix.lower() in LYRICS and p.stem.casefold()==track.stem.casefold()]
    pairs=[(p,destdir/safe_component(dest.stem+p.suffix)) for p in lyrics]+[(track,dest)]
    if len({p.name.casefold() for _,p in pairs})!=len(pairs):
        raise ValueError(_('Conflicting destination file names.'))
    planned=[]
    for src,dst in pairs:
        check_source(working,src)
        previous=exact(destdir,dst.name)
        if previous is not None and old is None:
            raise FileExistsError(_('Destination already exists: {path}').format(path=previous))
        planned.append((src,dst,fingerprint(src),old_fp if dst==dest else fingerprint(previous) if previous else None))
    # Shared resources are copied only if missing. Per-track transfer does
    # not remove them: other staged tracks may still need them. Album cleanup
    # is a separate step after all selected tracks have been imported.
    if copy_artist:copy_support(working,artist,root,artist_dest,ARTIST_FILES,progress,file_progress)
    copy_support(working,album,root,album_dest,ALBUM_FILES,progress,file_progress)
    if album is not None and album!=track.parent:
        copy_support(working,track.parent,root,rel[:-1],ALBUM_FILES-{'album.nfo'},progress,file_progress)
    kept=install_verified_batch(planned,progress,file_progress)
    return dest,bool(old),kept

class ImportWaitCancelled(RuntimeError):
    """The local wait ended; transferred files and Kodi remain untouched."""

def scan(state,cid,target,paths,progress,cancel=lambda:False):
    def check_cancel():
        if cancel():
            raise ImportWaitCancelled(_('Import wait cancelled. Transferred files remain at the destination. Kodi may still be importing.'))
    check_cancel()
    cmd=state.queue_scan(cid,target.library_id,target.source_id,target.path_index)
    deadline=time.monotonic()+4*60*60
    previous=None
    labels={'queued':gui_text('Import requested.'),'accepted':gui_text('Import accepted by the library client.'),
            'started':gui_text('Database import running.'),'finished':gui_text('Checking imported audio tracks in the library.')}
    try:
        while time.monotonic()<deadline:
            check_cancel()
            op=state.operation(cmd)
            if not op:raise RuntimeError(_('Import status is unavailable.'))
            phase=op['state']
            if phase!=previous:progress(labels.get(phase,phase));previous=phase
            if phase=='finished':
                checks=[]
                for start in range(0,len(paths),128):
                    check_cancel()
                    expected=[join_native(target.source_path,p) for p in paths[start:start+128]]
                    try:
                        answer=query(state,cid,target.library_id,{'media_type':'songs','paths':expected},cancel)
                    except Exception:
                        check_cancel()
                        raise
                    found=answer.get('paths')
                    if not isinstance(found,list) or any(not isinstance(p,str) for p in found):
                        raise RuntimeError(_('Library lookup failed.'))
                    checks.extend(any(same_path(p,f) for f in found) for p in expected)
                check_cancel()
                if checks and all(checks):state.mark_scan_verified(cmd)
                return checks
            if phase in ('failed','unknown'):raise RuntimeError(_('Import not confirmed: {detail}').format(detail=op.get('detail') or phase))
            # The normal connector polls every two seconds, even while Kodi
            # scans. A minute without contact gives no confirmation.
            client=next((c for c in state.clients_snapshot() if c['client_id']==cid),None)
            if client is None or client.get('last_seen_seconds',999999)>60:
                state.abandon_scan(cmd,'library_client_unreachable')
                raise RuntimeError(_('Library client stopped responding. Import not confirmed.'))
            time.sleep(.25)
        state.abandon_scan(cmd,'local_wait_timeout')
        raise RuntimeError(_('Waiting for import stopped or timed out.'))
    except ImportWaitCancelled:
        state.abandon_scan(cmd)
        raise
    except Exception:
        # Even unexpected local polling/verification errors cannot leave an
        # active scan blocking all subsequently requested imports indefinitely.
        state.abandon_scan(cmd,'local_wait_failed')
        raise

def run_batch(state,cid,working,entries,resolve,progress,record,stop=lambda:False,*,file_progress=None,
              local_client=False,method='local',artwork='auto',reader=read_tags,config=None,
              on_import=lambda:None,cancel_import=lambda:False,resources=None,destination_ready=lambda *_:None,resolve_root=None):
    working=Path(working).absolute();entries=[Path(p).absolute() for p in entries]
    result=dict(moved=0,verified=0,replaced=0,remaining=len(entries),errors=0,skipped=0,stopped=False,import_cancelled=False)
    if not entries:return result
    config=effective(ROOT/'Media-Buddy.json').get('Audio',{}).get('Music',{}) if config is None else config
    choices=[t for t in sources(current_client(state,cid)) if not excluded_source(t,working,local_client)]
    if not choices:raise ValueError(_('No music library destination remains after excluding the working folder.'))
    if method not in ('local','tags'):raise ValueError(_('Invalid music filing method.'))
    destination=resolve(choices,len(choices)==1)
    if destination is None:
        result.update(skipped=len(entries),stopped=stop());return result
    target,root=destination
    if target not in choices:raise ValueError(_('Client or media source changed. Please look up the music sources again.'))
    if resources is not None:resources.ensure(state,cid,target,progress,stop)
    if not root and resolve_root is not None:
        root=resolve_root(target)
        if not root:
            result.update(skipped=len(entries),stopped=stop())
            return result
    root=validate_destination(working,root)
    destination_ready(target,root)
    if stop():result['stopped']=True;return result
    reply=query(state,cid,target.library_id,{'media_type':'music_settings'},stop)
    central=reply.get('artist_information_folder')
    if central not in (True,False,None) or (central is not None and type(central) is not bool):
        raise RuntimeError(_('Library lookup failed.'))
    if reply.get('download_additional_info') is True:
        progress(gui_text('Kodi is configured to fetch additional music information during imports. This may start an online scraper.'))
    copy_artist=artwork!='skip' and central is False
    progress(gui_text('Library destination: {path}').format(path=root))
    if central is True:progress(gui_text('Central artist folder is configured. Artist artwork is not copied.'))
    elif central is None:progress(gui_text('Central artist folder status is unknown. Artist artwork is not copied.'))
    elif not copy_artist:progress(gui_text('Artist artwork stays in the working or central artist folder.'))
    # Plan every item before moving anything; detect collisions across multiple
    # source directories, including case-only differences.
    plans=[]
    for track in entries:
        if stop():break
        try:
            check_source(working,track)
            fp=fingerprint(track)
            data=reader(track)
            plan=layout(working,track,data,method,config)
            plans.append((track,fp,data,plan))
        except Exception as exc:
            result['errors']+=1;record(track,exception_message(exc),True)
    counts=Counter(tuple(p.casefold() for p in plan[0]) for _,_,_,plan in plans)
    identities=Counter(fp[:2] for _,fp,_,_ in plans if fp[1])
    # Identify albums before any source audio disappears. Group by original
    # album, not by the destination or a single CD directory.
    albums={}
    protected_artists={plan[1] for _,_,_,plan in plans if plan[1] is not None}
    for track,_fp,data,plan in plans:
        candidate=album_cleanup_target(working,track,plan,data,config)
        if candidate:
            album,parts=candidate
            albums.setdefault(album,set()).add(parts)
    pending=[];installed={};verified=set()
    for track,fp,data,plan in plans:
        if stop():break
        try:
            if target not in sources(current_client(state,cid)):
                raise RuntimeError(_('Client or media source changed. Please look up the music sources again.'))
            if counts[tuple(p.casefold() for p in plan[0])]>1 or (fp[1] and identities[fp[:2]]>1):
                raise ValueError(_('Conflicting destination file names.'))
            if fingerprint(track)!=fp:raise IOError(_('Source changed; remaining originals retained.'))
            progress(gui_text('Transferring audio track: {name}').format(name=track.name))
            dest,replaced,kept=transfer(working,track,root,plan,data,copy_artist,progress,file_progress=file_progress,reader=reader)
            result['moved']+=1;result['replaced']+=int(replaced);pending.append((track,plan[0]))
            if resources is not None:resources.moved(cid,target)
            record(track,_('Transferred to: {path}').format(path=dest),False)
            if kept:
                result['errors']+=1;record(track,_('Previous versions retained at: {paths}').format(paths=', '.join(kept)),True)
            else:
                installed[track]=(dest,fingerprint(dest))
        except Exception as exc:
            result['errors']+=1;record(track,exception_message(exc),True)
    if pending:
        try:
            on_import()
            if resources is not None:resources.ensure(state,cid,target,progress,cancel_import,recheck=True)
            if target not in sources(current_client(state,cid)):
                raise RuntimeError(_('Client or media source changed. Please look up the music sources again.'))
            checks=scan(state,cid,target,[p for _,p in pending],progress,cancel_import)
            for (track,_path),ok in zip(pending,checks):
                if ok:
                    result['verified']+=1;record(track,_('Audio track transferred and verified in the library.'),False)
                    verified.add(track)
                else:
                    result['errors']+=1;record(track,_('The library client finished the import, but the audio track could not be verified.'),True)
        except Exception as exc:
            result['import_cancelled']=isinstance(exc,ImportWaitCancelled) or cancel_import()
            result['errors']+=len(pending)
            for track,_path in pending:record(track,exception_message(exc),True)
    # Clean only fully verified albums. A failed, skipped or unselected track
    # must not cause deletion of album support needed for a later retry.
    # Also protect any nested recognized artist or distinct album directories.
    for album,targets in albums.items():
        if cancel_import():break
        if (len(targets)!=1 or any(p.is_relative_to(album) for p in protected_artists) or
                any(other!=album and (other.is_relative_to(album) or album.is_relative_to(other)) for other in albums)):
            continue
        selected={track for track in entries if track.is_relative_to(album)}
        if not selected or not selected.issubset(verified) or not selected.issubset(installed):continue
        try:
            progress(gui_text('Cleaning transferred album: {name}').format(name=album.name))
            if remove_transferred_album(working,album,root,next(iter(targets)),
                                        [installed[track] for track in selected],progress,file_progress):
                record(album,_('Removed transferred album folder: {path}').format(path=album),False)
            else:
                record(album,_('Album folder retained: remaining, changed or conflicting files.'),False)
        except Exception as exc:
            result['errors']+=1;record(album,exception_message(exc),True)
    result['remaining']=len(entries)-result['moved'];result['stopped']=stop() or result['import_cancelled']
    return result
