"""Orchestrate the read-only library lookup and tracked import."""
import time
from gui_i18n import _ as gui_text
from log_text import log_message as _, exception_message
from library_paths import join_native

def eligible(state):
    return [c for c in state.clients_snapshot()
            if c.get('last_seen_seconds',999999)<20
            and 'series_transfer_v1' in c.get('features',[])
            and {'library.find','library.scan'} <= set(c.get('capabilities',[]))
            and any(lib.get('media_type')=='video' for lib in c.get('libraries',{}).values())]


def query(state,cid,lid,args,interrupted=lambda:False):
    cmd=state.queue_command(cid,'library.find',library_id=lid,arguments=args,ttl=180)
    deadline=time.monotonic()+180
    while time.monotonic()<deadline and not interrupted():
        answer=state.result(cmd)
        if answer:
            if answer['ok'] and isinstance(answer.get('result'),dict):return answer['result']
            raise RuntimeError(answer.get('error') or _('Library lookup failed.'))
        time.sleep(.2)
    raise RuntimeError(_('Library lookup stopped or timed out.'))


def run_import(state,cid,target,episode,progress,interrupted=lambda:False):
    cmd=state.queue_scan(cid,target.library_id,target.source_id,target.path_index,
                         relative_path=list(target.series_parts) or None,
                         native_path=target.native_series_path if target.series_parts else None)
    deadline=time.monotonic()+4*60*60
    previous=None
    labels={'queued':gui_text('Import requested.'),'accepted':gui_text('Import accepted by the library client.'),
            'started':gui_text('Database import running.'),'finished':gui_text('Checking imported episode in the library.')}
    while time.monotonic()<deadline and not interrupted():
        op=state.operation(cmd)
        if not op:raise RuntimeError(_('Import status is unavailable.'))
        phase=op['state']
        if phase!=previous:
            progress(labels.get(phase,phase));previous=phase
        if phase=='finished':
            expected=join_native(target.source_path,target.series_parts+episode.relative_video)
            result=query(state,cid,target.library_id,{
                'media_type':'episodes','ids':episode.ids,'path':expected,
                'episodes':[list(ep) for ep in episode.episodes]},interrupted)
            if result.get('verified') is not True:
                raise RuntimeError(_('The library client finished the import, but the episode could not be verified.'))
            state.mark_scan_verified(cmd)
            return
        if phase in ('failed','unknown'):
            raise RuntimeError(_('Import not confirmed: {detail}').format(detail=op.get('detail') or phase))
        time.sleep(.5)
    raise RuntimeError(_('Waiting for import stopped or timed out.'))




def episode_paths(state,cid,lid,ids,episodes,interrupted=lambda:False):
    """Bounded read-only lookup of actual files for episode numbers."""
    pairs=sorted({tuple(ep) for ep in episodes})
    result={'paths':[],'conflicts':0}
    for start in range(0,len(pairs),256):
        reply=query(state,cid,lid,{'media_type':'episode_paths','ids':ids,
                    'episodes':[list(ep) for ep in pairs[start:start+256]]},interrupted)
        result['conflicts']+=reply.get('conflicts',0)
        for row in reply.get('paths',[]):
            if row not in result['paths']:result['paths'].append(row)
    return result


class ImportWaitCancelled(RuntimeError):
    """The local wait ended; it does not assert that the client stopped."""
    
    
def check_import_cancel(cancel):
    if cancel():
        raise ImportWaitCancelled(_('Import wait cancelled. Transferred files remain at the destination. The library client may still be importing.'))


def wait_for_tracked_scan(state,cid,cmd,progress,labels,cancel=lambda:False):
    deadline=time.monotonic()+4*60*60
    previous=None
    while time.monotonic()<deadline:
        check_import_cancel(cancel)
        op=state.operation(cmd)
        if not op:raise RuntimeError(_('Import status is unavailable.'))
        phase=op['state']
        if phase!=previous:
            progress(labels.get(phase,phase));previous=phase
        if phase=='finished':return
        if phase in ('failed','unknown'):
            raise RuntimeError(_('Import not confirmed: {detail}').format(detail=op.get('detail') or phase))
        client=next((c for c in state.clients_snapshot() if c['client_id']==cid),None)
        if client is None or client.get('last_seen_seconds',999999)>60:
            raise RuntimeError(_('Library client stopped responding. Import not confirmed.'))
        time.sleep(.25)
    raise RuntimeError(_('Waiting for import stopped or timed out.'))


def run_batch_import(state,cid,target,items,progress,cancel=lambda:False):
    """One scan per series, then verify every actual path and episode pair."""
    from library_paths import same_path
    check_import_cancel(cancel)
    cmd=state.queue_scan(cid,target.library_id,target.source_id,target.path_index,
                         relative_path=list(target.series_parts) or None,
                         native_path=target.native_series_path if target.series_parts else None)
    labels={'queued':gui_text('Import requested.'),'accepted':gui_text('Import accepted by the library client.'),
            'started':gui_text('Database import running.'),'finished':gui_text('Checking imported episode in the library.')}
    try:
        wait_for_tracked_scan(state,cid,cmd,progress,labels,cancel)
        check_import_cancel(cancel)
        reply=episode_paths(state,cid,target.library_id,items[0][0].ids,
                            [ep for item,rel in items for ep in item.episodes],cancel)
        check_import_cancel(cancel)
        verified=[]
        for item,rel in items:
            expected=join_native(target.source_path,target.series_parts+tuple(rel))
            ok=not reply.get('conflicts') and any(
                same_path(expected,row['path']) and
                set(item.episodes)=={tuple(ep) for ep in row['episodes']}
                for row in reply.get('paths',[]))
            verified.append(ok)
        if all(verified):state.mark_scan_verified(cmd)
        return verified
    except Exception:
        state.abandon_scan(cmd,'local_wait_failed')
        check_import_cancel(cancel)
        raise
