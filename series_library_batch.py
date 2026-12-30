"""One-button transfer of all prepared series episodes, grouped by TV show."""
from collections import Counter
import fnmatch
from pathlib import Path

from gui_i18n import _ as gui_text
from log_text import log_message as _, exception_message
from linked_media_walk import linked_files
from series_library_transfer import inspect_episode, choose_targets, transfer, replacement_path
from series_library_api import eligible, query, episode_paths, run_batch_import, check_import_cancel


def compatible(state):
    return [c for c in eligible(state) if {'series_batch_v1','native_scan_path_v1'} <= set(c.get('features',[]))]


def current_client(state,cid):
    client=next((c for c in compatible(state) if c['client_id']==cid),None)
    if not client:raise RuntimeError(_('Client or media source changed. Please look up the series again.'))
    return client


def verify_target(state,cid,target):
    client=current_client(state,cid)
    paths=client.get('sources',{}).get(target.library_id,{}).get(target.source_id,{}).get('paths',[])
    if target.path_index>=len(paths) or paths[target.path_index]!=target.source_path:
        raise RuntimeError(_('Client or media source changed. Please look up the series again.'))


def run_batch(state,cid,working,patterns,root_for,resolve,progress,record,stop=lambda:False,*,file_progress=None,resources=None,on_import=lambda:None,cancel_import=lambda:False):
    """resolve(targets, series, reason) asks only for genuinely missing information.
    No confirmation for a single known series and a known local source path.
    record(path,message,warning) logs every individual outcome.
    """
    working=Path(working)
    summary={'moved':0,'verified':0,'replaced':0,'errors':0,'skipped':0,'stopped':False}
    scan=state.status().get('library_scan') or {}
    if scan.get('state') in ('queued','accepted','started'):
        raise RuntimeError(_('Another database import is already being tracked.'))
    current_client(state,cid)
    groups=[]
    for folder in sorted(working.iterdir(),key=lambda p:p.name.casefold()):
        if stop():break
        if not folder.is_dir():continue
        videos=sorted((p for p in linked_files(folder,unique=True) if any(
                    fnmatch.fnmatch(p.name.lower(),pat) for pat in patterns)),key=lambda p:str(p).casefold())
        if videos:groups.append((folder,videos))
    total=sum(len(videos) for folder,videos in groups)
    pending_imports={}
    seen={}
    progress(gui_text('Prepared episodes: {total}').format(total=total))
    for folder,videos in groups:
        if stop():break
        episodes=[]
        for video in videos:
            try:episodes.append(inspect_episode(folder,video))
            except Exception as exc:
                summary['errors']+=1;record(video,exception_message(exc),True)
        if not episodes:continue
        # A duplicate in the input must not cause a second unintentional
        # replacement. Keep those originals for manual resolution.
        numbers=Counter(ep for item in episodes for ep in item.episodes)
        work=[]
        for item in episodes:
            if any(numbers[ep]>1 for ep in item.episodes):
                summary['errors']+=1;record(item.video,_('Duplicate episode numbers in the working folder.'),True)
            else:work.append(item)
        episodes=work
        if not episodes:continue
        progress(gui_text('Looking up series in the library: {name}').format(name=folder.name))
        try:
            client=current_client(state,cid)
            lid=next(k for k,v in client['libraries'].items() if v.get('media_type')=='video')
            reply=query(state,cid,lid,{'media_type':'tvshows','ids':episodes[0].ids},stop)
            targets=choose_targets(client,reply,folder.name)
            if not targets:raise RuntimeError(_('No usable media source found.'))
            target=targets[0] if len(targets)==1 and targets[0].existing_series else None
            root=root_for(target) if target else ''
            create=False
            if target is None or not root:
                reason=(_('Series not in the library yet. Select the source containing the identically named series folder.')
                        if not targets[0].existing_series else
                        _('The series destination or local source path is not unambiguous.'))
                picked=resolve(targets,folder,reason)
                if picked is None:
                    summary['skipped']+=len(episodes)
                    for item in episodes:record(item.video,_('Series skipped.'),True)
                    continue
                target,root,create=picked
            verify_target(state,cid,target)
            if resources is not None:
                resources.ensure(state,cid,target,progress,stop)
                verify_target(state,cid,target)
            # One read-only lookup covers all existing files for this series.
            known=episode_paths(state,cid,target.library_id,episodes[0].ids,
                [ep for item in episodes for ep in item.episodes],stop) if target.existing_series else {'paths':[],'conflicts':0}
        except Exception as exc:
            summary['errors']+=len(episodes)
            for item in episodes:record(item.video,exception_message(exc),True)
            continue
        moved=[]
        for i,item in enumerate(episodes,1):
            # Stop after the entire current series, including its import.
            progress(gui_text('Transferring series: {name} ({index}/{total})').format(name=folder.name,index=i,total=len(episodes)))
            try:
                verify_target(state,cid,target)
                prior=seen.setdefault(target,set())
                if prior.intersection(item.episodes):
                    raise ValueError(_('Duplicate episode numbers in the working folder.'))
                rel,old=replacement_path(item,target,known)
                result=transfer(item,target,root,allow_create=create,progress=progress,
                                relative_video=rel,overwrite=True,indexed_existing=old,file_progress=file_progress)
                summary['moved']+=1;summary['replaced']+=int(result['replaced']>0)
                moved.append((item,result['relative_video']))
                if resources is not None:resources.moved(cid,target)
                prior.update(item.episodes)
                message=_('Transferred to: {path}').format(path=result['destination'])
                if result['replaced']:message+=' — '+_('Existing episode files replaced: {count}').format(count=result['replaced'])
                record(item.video,message,False)
                if result.get('retained_backups'):
                    summary['errors']+=1
                    record(item.video,_('Previous versions retained at: {paths}').format(paths=', '.join(result['retained_backups'])),True)
            except Exception as exc:
                summary['errors']+=1;record(item.video,exception_message(exc),True)
        if moved:
            pending_imports.setdefault(target,[]).extend(moved)
    # First finish sorting the whole batch. Then import only the affected
    # series folders, once per target, even if a stop was requested mid-batch.
    cannot_scan=False
    if pending_imports:on_import()
    for target,moved in pending_imports.items():
        progress(gui_text('Importing series: {name}').format(name='/'.join(target.series_parts) or target.source_name))
        try:
            check_import_cancel(cancel_import)
            if cannot_scan:raise RuntimeError(_('Previous import status is unknown; no further scans started.'))
            if resources is not None:resources.ensure(state,cid,target,progress,cancel_import,recheck=True)
            verify_target(state,cid,target)
            verdicts=run_batch_import(state,cid,target,moved,progress,cancel_import)
            for (item,rel),ok in zip(moved,verdicts):
                if ok:
                    summary['verified']+=1;record(item.video,_('Episode transferred and verified in the library.'),False)
                else:
                    summary['errors']+=1
                    record(item.video,_('The library client finished the import, but the episode could not be verified.'),True)
        except Exception as exc:
            summary['errors']+=len(moved)
            for item,rel in moved:
                record(item.video,_('Episode transferred, but import not verified: {error}').format(error=exc),True)
            if (state.status().get('library_scan') or {}).get('state') in ('queued','accepted','started','unknown'):
                cannot_scan=True
    summary['stopped']=stop() or cancel_import();summary['import_cancelled']=cancel_import()
    summary['remaining']=max(0,total-summary['moved'])
    return summary
