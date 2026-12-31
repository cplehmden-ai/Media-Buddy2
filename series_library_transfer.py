"""Plan/execute one manually approved episode transfer; no Kodi database access."""
from app_paths import DATA_ROOT
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import time
import xml.etree.ElementTree as ET
import nfo_reader

from library_paths import component, relative_parts, join_native, same_path
from gui_i18n import _ as gui_text
from log_text import log_message as _, exception_message
from configuration_store import effective
from artwork_naming import names_for

ROOT = DATA_ROOT
PROVIDERS=('imdb','tmdb','tvdb')
CHUNK=4*1024*1024
ART_EXT={'.jpg','.jpeg','.png','.webp','.tbn'}
SIDE_EXT=ART_EXT|{'.nfo','.srt','.ass','.ssa','.sub','.idx','.vtt','.sup','.txt','.xml','.smi'}
STANDARD_ART={'poster.jpg','fanart.jpg','banner.jpg','clearlogo.png','logo.png','clearart.png',
              'folder.jpg','landscape.jpg','thumb.jpg','discart.png','keyart.jpg'}


def series_ids(root):
    root=nfo_reader.parse(Path(root)/'tvshow.nfo').getroot()
    if root.tag!='tvshow':raise ValueError(_('Invalid TV show NFO.'))
    ids={}
    for e in root.findall('uniqueid'):
        k=e.get('type','').lower()
        v=(e.text or '').strip()
        if k in PROVIDERS and v:ids[k]=v
    return ids


def safe_relative(path,folder):
    rel=Path(path).relative_to(folder)
    return tuple(component(x) for x in rel.parts)


def episode_sidecar(video,path):
    if path == video or path.suffix.lower() not in SIDE_EXT or not path.is_file():return False
    if not path.name.casefold().startswith(video.stem.casefold()):return False
    tail=path.name[len(video.stem):]
    if tail.startswith('.'):
        return True
    # Kodi 22 multi-episode support and ordinary generated sidecars.
    return bool(re.fullmatch(r'(?i)-(?:thumb|poster|fanart|chapters|S\d+E\d+(?:-thumb)?)(?:\.[^.]+)+',tail))


def episode_records(path):
    text=nfo_reader.read_text(path)
    try:
        nodes=[nfo_reader.fromstring(text)]
    except ET.ParseError:
        # Legacy NFOs may contain multiple episodedetails roots.
        clean=re.sub(r'^\s*<\?xml[^?]*\?>','',text,count=1)
        wrapper=nfo_reader.fromstring('<episodes>'+clean+'</episodes>')
        if (wrapper.text or '').strip() or any((node.tail or '').strip() for node in wrapper):
            raise ValueError(_('Invalid episode NFO.'))
        nodes=list(wrapper)
    result=[]
    for node in nodes:
        if node.tag!='episodedetails':raise ValueError(_('Invalid episode NFO.'))
        season=int(node.findtext('season','-1')); episode=int(node.findtext('episode','-1'))
        if season<0 or episode<0:raise ValueError(_('Invalid episode NFO.'))
        result.append((season,episode))
    return result


@dataclass(frozen=True)
class Episode:
    series: Path
    video: Path
    ids: dict
    episodes: tuple
    moving: tuple
    copying: tuple

    @property
    def relative_video(self):
        return safe_relative(self.video,self.series)


def inspect_episode(series,video):
    series=Path(series).absolute(); video=Path(video).absolute()
    safe_relative(video,series)
    if not video.is_file() or video.is_symlink():raise ValueError(_('Episode file is missing or is a link.'))
    ids=series_ids(series)
    if not ids:raise ValueError(_('No IMDb, TMDB or TVDB ID in tvshow.nfo.'))
    config=effective(ROOT/'series_scraper_config.json')
    art=config.get('Filenaming',{}).get('TVShow',{})
    moving={video}
    for path in video.parent.iterdir():
        if episode_sidecar(video,path):moving.add(path)
    nfos=sorted(p for p in moving if p.suffix.lower()=='.nfo')
    if not nfos:raise ValueError(_('No episode NFO found.'))
    eps=tuple(sorted(set(ep for nfo in nfos for ep in episode_records(nfo))))
    if not eps:raise ValueError(_('No episode numbers found.'))
    # Include explicitly configured thumbnail names, including multi-episode
    # variants, even where the artwork template is not the standard one.
    pattern=art.get('Image_Episode','{episodefile}-thumb.jpg')
    for stem in [video.stem]+[f'{video.stem}-S{s:02d}E{e:02d}' for s,e in eps]:
        name=component(pattern.replace('{episodefile}',stem))
        if '{episodefile}' in pattern and (video.parent/name).is_file():
            moving.add(video.parent/name)
    copying={series/'tvshow.nfo'}
    names=set(STANDARD_ART)
    for k in ('Image_Fanart','Image_Poster','Image_Banner','Image_ClearLogo','Image_ClearArt'):
        if art.get(k):names.add(component(art[k]))
    for kind in ('poster','clearlogo'):names.update(names_for(kind))
    # Series artwork and all season artworks in root; never grab other episodes.
    for path in series.iterdir():
        if path.is_file() and (path.name.casefold() in {n.casefold() for n in names} or
                (path.suffix.lower() in ART_EXT and re.fullmatch(r'(?i)season(?:-?[0-9]+|-specials|-all)-(?:poster|banner|fanart|landscape|thumb)',path.stem))):
            copying.add(path)
    for season in {s for s,e in eps}:
        for k,default in [('Image_Season_Poster','season{season}-poster.jpg'),('Image_Season_Banner','season{season}-banner.jpg')]:
            name=component(art.get(k,default).replace('{season}','specials' if season==0 else f'{season:02d}'))
            for folder in {series,video.parent}:
                if (folder/name).is_file():copying.add(folder/name)
    if video.parent!=series:
        for path in video.parent.iterdir():
            if path.name.casefold() in {n.casefold() for n in names} and path.is_file():copying.add(path)
    copying-=moving
    if any(p.is_symlink() for p in moving|copying):
        raise ValueError(_('Linked source files are not moved in this test.'))
    return Episode(series,video,ids,eps,tuple(sorted(moving)),tuple(sorted(copying)))


@dataclass(frozen=True)
class Target:
    library_id: str
    source_id: str
    path_index: int
    source_path: str
    source_name: str
    series_parts: tuple
    existing_series: bool
    native_series_path: str | None = None

    @property
    def kodi_series(self):
        return self.native_series_path or join_native(self.source_path,self.series_parts,folder=True)


def choose_targets(client,lookup,series_name):
    sources=[]
    for lid,lib in client.get('libraries',{}).items():
        if lib.get('media_type')!='video':continue
        for sid,source in client.get('sources',{}).get(lid,{}).items():
            for idx,path in enumerate(source.get('paths',[])):
                try:relative_parts(path,path)
                except ValueError:continue
                sources.append((lid,sid,idx,path,source['name']))
    if lookup.get('conflicts'):
        raise ValueError(_('Conflicting series IDs or missing library paths. No automatic transfer.'))
    if lookup.get('matches'):
        targets=[]
        for show in lookup['matches']:
            for path in show.get('paths',[]):
                options=[]
                for source in sources:
                    try:parts=relative_parts(source[3],path)
                    except ValueError:continue
                    if parts is not None:options.append((source,parts))
                if options:
                    # Prefer the most specific configured source root.
                    n=min(len(p) for _,p in options)
                    targets.extend(Target(*s,p,True,path) for s,p in options if len(p)==n)
        if not targets:raise ValueError(_('The library series path is not inside a configured video source.'))
        return list(dict.fromkeys(targets))
    # No disk probing here: select one source explicitly, then exact same name.
    return [Target(*s,(component(series_name),),False) for s in sources]


def fingerprint(p):
    s=p.stat()
    if not stat.S_ISREG(s.st_mode):raise OSError(f'Not a regular file: {p}')
    return (s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns)


def digest(path, on_bytes=None):
    h=hashlib.sha256()
    count=0
    with path.open('rb') as f:
        while chunk:=f.read(CHUNK):
            h.update(chunk)
            count+=len(chunk)
            if on_bytes is not None:on_bytes(count)
    return h.digest()


class FilePhase:
    """Byte-based progress, throttled to avoid flooding the GUI event queue."""
    def __init__(self,message,total,progress,file_progress):
        self.message=message;self.total=total;self.callback=file_progress
        self.last=0;self.last_time=time.monotonic()
        if self.callback is None:progress(message)
        else:self.callback(message,0)

    def update(self,count):
        if self.callback is None:return
        # 100% is reserved for a successfully finished phase (flush/hash).
        percent=min(99,max(0,count*100//max(1,self.total)))
        now=time.monotonic()
        if percent!=self.last and now-self.last_time>=1.0:
            self.callback(self.message,percent)
            self.last=percent;self.last_time=now

    def finish(self):
        if self.callback is not None:self.callback(self.message,100)


def copy_verified(src,temp,fp,fd,progress,file_progress=None):
    """Stage/check a file with distinct copy and read-back progress.

    The caller still owns rollback/installation; the source is never changed.
    """
    h=hashlib.sha256();count=0
    with os.fdopen(fd,'wb') as out,src.open('rb') as inp:
        copied=FilePhase(gui_text('Copying: {name}').format(name=src.name),fp[2],progress,file_progress)
        while chunk:=inp.read(CHUNK):
            h.update(chunk);out.write(chunk);count+=len(chunk)
            copied.update(count)
        out.flush();os.fsync(out.fileno())
    # Do not signal a successful copy or begin verification for a short file.
    if fingerprint(src)!=fp or temp.stat().st_size!=fp[2]:
        raise IOError(_('File changed or verification failed: {name}').format(name=src.name))
    copied.finish()
    checked=FilePhase(gui_text('Verifying: {name}').format(name=src.name),fp[2],progress,file_progress)
    if digest(temp,checked.update)!=h.digest():
        raise IOError(_('File changed or verification failed: {name}').format(name=src.name))
    shutil.copystat(src,temp)
    checked.finish()


def make_child_dirs(root,parts):
    p=root
    for part in parts:
        p=p/component(part)
        if not p.is_dir():
            if os.path.lexists(p):raise OSError(f'Not an available directory: {p}')
            p.mkdir()  # No parents=True; do not silently create a source root.
    return p


def local_series_path(local_root,target):
    root=Path(local_root)
    if not root.is_absolute():raise ValueError(_('Choose an absolute local path for the media source.'))
    if os.name=='nt' and any(re.search(r'[<>:"|?*]',part) or part.endswith((' ','.')) for part in target.series_parts):
        raise ValueError(_('Invalid Windows destination folder name.'))
    return root.joinpath(*target.series_parts)


def install_exclusive(temp,dest):
    """Atomic no-clobber on Windows/NTFS/SMB, hardlink on POSIX if supported.
    Portable exclusive-create fallback; never replace an existing object."""
    if os.name=='nt':
        os.rename(temp,dest)
        return
    try:
        os.link(temp,dest)
    except FileExistsError:raise
    except OSError:pass
    else:
        # Cleanup failure does not invalidate the verified installed file.
        try:temp.unlink()
        except OSError:pass
        return
    created=False
    try:
        with dest.open('xb') as out:
            created=True
            with temp.open('rb') as inp:shutil.copyfileobj(inp,out,CHUNK)
            out.flush();os.fsync(out.fileno())
        shutil.copystat(temp,dest)
        if digest(dest)!=digest(temp):raise IOError('Destination verification failed')
        temp.unlink()
    except Exception:
        if created:
            try:dest.unlink()
            except OSError:pass
        raise


def replacement_path(episode,target,lookup):
    """Match the exact set of episode numbers, not a title or a filename.
    Keep the indexed logical path if the container has not changed."""
    if lookup.get('conflicts'):
        raise ValueError(_('Conflicting series IDs or missing library paths. No automatic transfer.'))
    wanted=set(episode.episodes)
    matches=[]
    for row in lookup.get('paths',[]):
        pairs={tuple(ep) for ep in row.get('episodes',[])}
        if not pairs & wanted:continue
        path=row['path']
        if pairs!=wanted:
            raise ValueError(_('Existing multi-episode file covers different episodes; not replaced.'))
        if not any(same_path(path,other) for other in matches):matches.append(path)
    if not matches:return episode.relative_video,False
    if len(matches)!=1:
        raise ValueError(_('More than one existing file matches the episode; no replacement.'))
    parts=relative_parts(target.kodi_series,matches[0])
    if not parts:
        raise ValueError(_('Existing episode is outside the selected series directory.'))
    if Path(parts[-1]).suffix.lower()!=episode.video.suffix.lower():
        raise ValueError(_('Existing episode uses a different container. Replacement deferred to avoid duplicate library entries.'))
    return parts,True


def transfer(episode,target,local_root,allow_create=False,progress=lambda message:None,
             *, relative_video=None, overwrite=False, indexed_existing=False, file_progress=None):
    """Stage/verify all copies; securely replace episode-specific files only.
    Keep old versions as backups until the new copy is verified and installed."""
    root=Path(local_root)
    dest_series=local_series_path(root,target)
    if not root.is_dir():raise OSError(_('Media source is not accessible.'))
    if not dest_series.is_dir():
        if target.existing_series or not allow_create or len(target.series_parts)!=1 or os.path.lexists(dest_series):
            raise OSError(_('Series directory is not accessible. No directory was created.'))
        dest_series.mkdir()
    physical_source=episode.series.resolve()
    physical_target=dest_series.resolve()
    if (physical_target == physical_source or physical_source in physical_target.parents
            or physical_target in physical_source.parents):
        raise ValueError(_('Working folder and library folder are identical or overlapping.'))
    dest_nfo=dest_series/'tvshow.nfo'
    if dest_nfo.is_file():
        other=series_ids(dest_series)
        if any(other[k].casefold()!=episode.ids[k].casefold() for k in set(other)&set(episode.ids)):
            raise ValueError(_('Existing destination tvshow.nfo has conflicting IDs.'))
    relative_video=tuple(component(p) for p in (relative_video or episode.relative_video))
    video_dest=dest_series.joinpath(*relative_video)
    if indexed_existing and not video_dest.is_file():
        raise OSError(_('Indexed episode file is not accessible; replacement skipped.'))
    if video_dest.is_symlink():
        raise ValueError(_('A linked destination file is not replaced.'))
    if overwrite and video_dest.parent.is_dir():
        # Check available NFOs for exact episode identity, also when the old
        # file is not indexed in Kodi yet. Never overwrite another episode.
        records=set()
        for p in video_dest.parent.iterdir():
            if p.suffix.lower()=='.nfo' and episode_sidecar(video_dest,p):
                records.update(episode_records(p))
        if records and records!=set(episode.episodes):
            raise ValueError(_('Existing episode NFO has different episode numbers.'))
    plan=[];skipped=0
    for src in list(episode.copying)+[p for p in episode.moving if p!=episode.video]+[episode.video]:
        move=src in episode.moving
        rel=safe_relative(src,episode.series)
        if src==episode.video:
            dest=video_dest
        elif move:
            # Preserve the old Kodi path and adapt associated support names.
            name=src.name
            if episode.video.stem!=video_dest.stem:
                if episode.video.stem.casefold() in name.casefold():
                    start=name.casefold().index(episode.video.stem.casefold())
                    name=name[:start]+video_dest.stem+name[start+len(episode.video.stem):]
                else:
                    raise ValueError(_('Cannot safely rename an episode support file.'))
            dest=video_dest.parent/component(name)
        elif src.parent==episode.video.parent and src.parent!=episode.series:
            dest=video_dest.parent/src.name
        else:
            dest=dest_series.joinpath(*rel)
        old=None
        if os.path.lexists(dest):
            if move:
                if not overwrite or not dest.is_file() or dest.is_symlink():
                    raise FileExistsError(_('Destination already exists: {path}').format(path=dest))
                old=fingerprint(dest)
            else:
                if not dest.is_file():raise FileExistsError(_('Destination already exists: {path}').format(path=dest))
                skipped+=1;continue
        plan.append((src,dest,move,fingerprint(src),old))
    if not plan:raise ValueError(_('No files to transfer.'))
    if len({str(d).casefold() for src,d,move,fp,old in plan})!=len(plan):
        raise ValueError(_('Conflicting destination file names.'))
    staged=[];installed=[];backups=[];deleting=False;committed=False
    try:
        # Stage every new file before moving or touching any old version.
        for src,dest,move,fp,old in plan:
            make_child_dirs(dest_series,safe_relative(dest.parent,dest_series))
            handle,tempname=tempfile.mkstemp(prefix='.mb-transfer-',suffix='.tmp',dir=dest.parent)
            temp=Path(tempname)
            staged.append((src,dest,move,fp,old,temp))
            copy_verified(src,temp,fp,handle,progress,file_progress)
        for src,dest,move,fp,old,temp in staged:
            progress(gui_text('Installing: {name}').format(name=dest.name))
            if fingerprint(src)!=fp:raise IOError(_('File changed or verification failed: {name}').format(name=src.name))
            if old is not None:
                if dest.is_symlink() or fingerprint(dest)!=old:
                    raise IOError(_('Destination changed during the transfer: {path}').format(path=dest))
                handle,bname=tempfile.mkstemp(prefix='.mb-backup-',suffix='.tmp',dir=dest.parent)
                os.close(handle)
                backup=Path(bname)
                try:os.replace(dest,backup)
                except Exception:
                    backup.unlink(missing_ok=True)
                    raise
                backups.append((dest,backup))
            install_exclusive(temp,dest)
            installed.append((dest,fingerprint(dest)))
        for src,dest,move,fp,old,temp in staged:
            if fingerprint(src)!=fp:raise IOError(_('File changed or verification failed: {name}').format(name=src.name))
        progress(gui_text('Removing transferred source files.'))
        deleting=True
        for src,dest,move,fp,old,temp in staged:
            if move:
                if fingerprint(src)!=fp:raise IOError(_('Source changed; remaining originals retained.'))
                src.unlink()
        committed=True
    except Exception as exc:
        # Restore the complete prior version on an installation failure.
        # After deletion begins, retain new copies AND old backups.
        if not deleting:
            for dest,fp in reversed(installed):
                try:
                    if fingerprint(dest)==fp:dest.unlink()
                except OSError:pass
            for dest,backup in reversed(backups):
                try:
                    if not os.path.lexists(dest):install_exclusive(backup,dest)
                except OSError:pass
        retained=[str(backup) for dest,backup in backups if backup.exists()]
        if retained:
            raise IOError(exception_message(exc)+' | '+_('Previous versions retained at: {paths}').format(paths=', '.join(retained))) from exc
        raise
    finally:
        for src,dest,move,fp,old,temp in staged:
            try:temp.unlink(missing_ok=True)
            except OSError:pass
    retained=[]
    if committed:
        for dest,backup in backups:
            try:backup.unlink()
            except OSError:retained.append(str(backup))
    return {'destination':str(video_dest),'relative_video':relative_video,
            'moved':sum(move for src,dest,move,fp,old in plan),
            'copied':sum(not move for src,dest,move,fp,old in plan),
            'skipped':skipped,'replaced':sum(old is not None for src,dest,move,fp,old in plan),
            'retained_backups':retained}
