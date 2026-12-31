"""One resource lease per library-transfer job (no Qt or adapter-specific logic)."""
from app_paths import DATA_ROOT
from pathlib import Path
import time
import uuid

from gui_i18n import _ as gui_text
from log_text import log_message as _
from resource_configuration import FILE_NAME, read_resources, source_key, parse_resources
from resource_marker import check_markers

CLIENT_WAIT = 180
ROOT = DATA_ROOT


class StopFlag:
    """Adapt a worker's interruption predicate to the marker probe API."""
    def __init__(self, stop):
        self.stop = stop

    def is_set(self):
        return bool(self.stop())

    def wait(self, seconds):
        deadline = time.monotonic() + seconds
        while not self.is_set() and time.monotonic() < deadline:
            time.sleep(min(.1, max(0, deadline - time.monotonic())))
        return self.is_set()


def configured_hint(state, cid, path):
    """Planning-only match with exact identity; never authorize a cached path."""
    if not cid or not path:
        return None
    catalog = state.source_catalog_snapshot()
    matches = []
    for key, row in catalog.items():
        if row.get('client_id') == cid:
            try:
                if key == source_key(cid, row['library_id'], row['source_id'], path):
                    matches.append(key)
            except ValueError:
                continue
    return matches[0] if len(matches) == 1 else None


class TransferResources:
    """Owned until file transfers, imports and post-import cleanup have ended.

    One object is used by one batch. The optional preflight runs to completion
    before the transfer worker starts. No local power switching or HA API.
    """
    def __init__(self, resources=None, mqtt=None, shutdown=False, *, checker=check_markers):
        self.config = parse_resources(read_resources(ROOT / FILE_NAME) if resources is None else resources)
        self.mqtt = mqtt
        self.shutdown = bool(shutdown and mqtt is not None)
        self.owner = 'transfer-' + uuid.uuid4().hex
        self.checker = checker
        self.held = set()
        self.woken = set()
        self.used = set()
        self.ready = set()
        self.failed = {}
        self.finished = False

    def binding(self, cid, target):
        key = source_key(cid, target.library_id, target.source_id, target.source_path)
        return key, self.config['sources'].get(key)

    def label(self, binding):
        return self.config['groups'].get(binding.get('group'), binding['source'])

    def _fail(self, key, message):
        self.failed[key] = message
        raise RuntimeError(message)

    def _request(self, key, binding, progress, stop):
        """For a known exact binding only. This does not access any destination."""
        if self.finished or stop():
            raise RuntimeError(_('Resource wait cancelled. No further files transferred.'))
        gid = binding.get('group')
        markers = binding['markers']
        name = self.label(binding)
        if gid and not markers:
            self._fail(key, _('No recognition files configured for resource {name}. Transfer blocked.').format(name=name))
        if not gid or gid in self.held or self.mqtt is None:
            return
        if gid not in self.mqtt.resource_demand.groups:
            self._fail(key, _('Resource settings changed. Restart Media-Buddy before transferring.'))
        # Only a resource not fully ready BEFORE our own request is eligible
        # for automatic shutdown. Do not claim one already requested by another
        # owner or one initially unreachable because of an invalid marker.
        awake_by_us = False
        if self.shutdown and self.mqtt.status == 'connected' and self.mqtt.resource_demand.snapshot().get(gid) == 'not_needed':
            initial = self.checker(markers, wait=False, cancel=StopFlag(stop))
            states = [r['state'] for r in initial.get('results', [])]
            if states and any(s not in ('ready','missing','inaccessible','probe_timeout','cancelled') for s in states):
                self._fail(key, _('Resource {name} recognition file check failed. Verify the configured files.').format(name=name))
            awake_by_us = bool(states and any(s in ('missing','inaccessible','probe_timeout') for s in states)
                               and all(s in ('ready','missing','inaccessible','probe_timeout') for s in states))
        if stop():
            raise RuntimeError(_('Resource wait cancelled. No further files transferred.'))
        if self.mqtt.status != 'connected' or self.mqtt.resource_demand.snapshot().get(gid) != 'not_needed':
            awake_by_us = False
        self.mqtt.resource_demand.set_need(gid, self.owner, True)
        self.held.add(gid)
        if awake_by_us:
            self.woken.add(gid)
        progress(gui_text('Resource requested: {name}').format(name=name))
        if self.mqtt.status != 'connected':
            progress(gui_text('MQTT is not connected. Start or make available: {name}').format(name=name))

    def prime(self, key, progress, stop):
        """Early request only for a uniquely known explicit, cached binding.

        No destination is trusted until ensure() verifies a LIVE source and
        its recognition files. Called while the user starts the adapter.
        """
        binding = self.config['sources'].get(key)
        if binding:
            self._request(key, binding, progress, stop)

    def ensure(self, state, cid, target, progress, stop=lambda:False, *, recheck=False):
        if self.finished or stop():
            raise RuntimeError(_('Resource wait cancelled. No further files transferred.'))
        key, binding = self.binding(cid, target)
        if key in self.failed:
            raise RuntimeError(self.failed[key])
        if binding:
            self._request(key, binding, progress, stop)
            markers = binding['markers']
            if markers and (key not in self.ready or recheck):
                name = self.label(binding)
                progress(gui_text('Waiting for resource: {name}').format(name=name))
                if self.mqtt is None or not binding.get('group'):
                    progress(gui_text('Make the resource available: {name}').format(name=name))
                def update(result):
                    progress(gui_text('Waiting for resource: {name} ({ready}/{total})').format(
                        name=name, ready=result['ready'], total=result['total']))
                result = self.checker(markers, wait=True, timeout=binding['timeout'],
                                      cancel=StopFlag(stop), on_update=update)
                if result['state'] != 'ready':
                    if result['state'] == 'cancelled':
                        self._fail(key, _('Resource wait cancelled. No further files transferred.'))
                    self._fail(key, _('Resource {name} not available ({ready}/{total} recognition files). No transfer to this source.').format(
                        name=name, ready=result.get('ready',0), total=result.get('total',len(markers))))
                self.ready.add(key)
                progress(gui_text('Resource available: {name}').format(name=name))
        # Never use the cached catalog as an authorization. Re-check the exact
        # client/library/source/path after every potentially long resource wait.
        self.wait_live_target(state, cid, target, progress, stop)

    @staticmethod
    def wait_live_target(state, cid, target, progress, stop):
        deadline = time.monotonic() + CLIENT_WAIT
        notified = False
        while not stop() and time.monotonic() < deadline:
            client = next((c for c in state.clients_snapshot()
                           if c['client_id'] == cid and c.get('last_seen_seconds',999999) < 20), None)
            if client is not None and target.library_id in client.get('sources',{}):
                paths = client['sources'][target.library_id].get(target.source_id,{}).get('paths',[])
                if (target.path_index < len(paths) and paths[target.path_index] == target.source_path and
                        {'library.find','library.scan'} <= set(client.get('capabilities',[]))):
                    return
                raise RuntimeError(_('Client or media source changed. Transfer blocked.'))
            if not notified:
                progress(gui_text('Waiting for library client. Start or reconnect your media system.'))
                notified = True
            time.sleep(.25)
        if stop():
            raise RuntimeError(_('Resource wait cancelled. No further files transferred.'))
        raise RuntimeError(_('Library client did not become available. Transfer blocked.'))

    def moved(self, cid, target):
        key, binding = self.binding(cid, target)
        if binding and binding.get('group') in self.held:
            self.used.add(binding['group'])

    def finish(self, result=None, progress=lambda *_:None):
        """Idempotent. Explicit off only after an entirely verified batch.

        A cancelled/failed/unknown import is a neutral release, not off. New
        or remaining owners veto an off request in the MQTT service itself.
        """
        if self.finished:
            return
        self.finished = True
        verified = bool(result and result.get('moved',0) > 0
                        and result.get('moved') == result.get('verified')
                        and not any(result.get(key) for key in ('errors','skipped','stopped','remaining','import_cancelled')))
        for gid in sorted(self.held):
            name = self.config['groups'][gid]
            try:
                if (self.shutdown and verified and gid in self.woken and gid in self.used and
                        self.mqtt.request_resource_shutdown(gid, self.owner)):
                    progress(gui_text('Resource shutdown requested: {name}').format(name=name))
                else:
                    self.mqtt.resource_demand.set_need(gid, self.owner, False)
                    progress(gui_text('Resource released: {name}').format(name=name))
            except Exception:
                # A non-deliverable shutdown must never become a retry. Still
                # try a neutral release, and do not mask the batch result.
                try:self.mqtt.resource_demand.set_need(gid,self.owner,False)
                except Exception:pass
                progress(gui_text('Resource release could not be reported: {name}').format(name=name))
        self.held.clear()
