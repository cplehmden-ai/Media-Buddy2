"""Media-Buddy HTTP/JSON API v1. Standard library only, IPv4 LAN, opt-in.

Adapters poll commands and post results. Only local Media-Buddy code may
enqueue commands; HTTP requests never perform filesystem or shell actions.
"""
from __future__ import annotations

import copy
import ipaddress
import json
import math
import re
import socket
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from version import FILE_VERSION

API_VERSION = 1
PREFIX = '/api/v1'
COMMANDS = (
    'sources.read', 'library.find', 'library.scan', 'library.refresh',
    'library.clean', 'notification.show',
)
DEFAULT_CONFIG = {'Enabled': False, 'BindAddress': '127.0.0.1', 'Port': 8765}
MAX_BODY = 1024 * 1024
MAX_CLIENTS = 64
MAX_CLIENT_SOURCE_BYTES = 2 * MAX_BODY
MAX_PENDING = 64
MAX_RESPONSES = 256
CLIENT_TTL = 1800
COMMAND_TTL = 1800
SCAN_TTL = 4 * 60 * 60
SCAN_ACTIVE = frozenset(('queued','accepted','started'))
SCAN_FINAL = frozenset(('finished','failed','unknown'))
_ID = re.compile(r'[A-Za-z0-9._:-]{1,128}\Z')
_LOCAL_NETWORKS = tuple(ipaddress.IPv4Network(n) for n in
                        ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))


class APIError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code = status, code


def now_iso(epoch=None):
    return datetime.fromtimestamp(time.time() if epoch is None else epoch, timezone.utc).isoformat()


def identifier(value, key):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise APIError(400, 'invalid_field', f'Invalid {key}')
    return value


def string(value, key, limit=512, empty=False):
    if not isinstance(value, str) or len(value)>limit or (not empty and not value.strip()) or '\x00' in value:
        raise APIError(400, 'invalid_field', f'Invalid {key}')
    return value


def array(value, key, limit):
    if not isinstance(value, list) or len(value)>limit:
        raise APIError(400, 'invalid_field', f'Invalid {key}')
    return value


def obj(value, key):
    if not isinstance(value, dict):
        raise APIError(400, 'invalid_field', f'{key} must be an object')
    return value


def unique_ids(values, key):
    result = {}
    for value in values:
        item = obj(value, key)
        item_id = identifier(item.get(key), key)
        if item_id in result:
            raise APIError(400, 'duplicate_id', f'Duplicate {key}')
        result[item_id] = item
    return result


def numeric(value):
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
        return n if math.isfinite(n) and n>=0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def parse_config(config):
    if not isinstance(config, dict):
        raise ValueError('HttpAPI must be an object')
    c = {**DEFAULT_CONFIG, **config}
    if not isinstance(c['Enabled'], bool):
        raise ValueError('HttpAPI.Enabled must be true or false')
    if not c['Enabled']:
        return c
    try:
        ip = ipaddress.IPv4Address(c['BindAddress'])
    except (ValueError, TypeError) as exc:
        raise ValueError('HttpAPI.BindAddress must be an explicit IPv4 address') from exc
    if str(ip) != '127.0.0.1' and not any(ip in n for n in _LOCAL_NETWORKS):
        raise ValueError('HttpAPI.BindAddress must be 127.0.0.1 or a private LAN IPv4 address (not 0.0.0.0)')
    port = c['Port']
    if type(port) is not int or not 1<=port<=65535:
        raise ValueError('HttpAPI.Port must be an integer from 1 to 65535')
    c['BindAddress'] = str(ip)
    return c


def permitted_peer(bind_address, peer):
    """Only the chosen IPv4 /24, or the exact loopback address."""
    try:
        own, remote = ipaddress.IPv4Address(bind_address), ipaddress.IPv4Address(peer)
    except (ValueError, TypeError):
        return False
    if own.is_loopback:
        return remote == own
    return remote in ipaddress.IPv4Network(f'{own}/24', strict=False) and not remote.is_loopback


_SECTIONS = {'Assistenten':'wizards', 'Bearbeitung':'processing', 'Metadaten':'metadata',
             'Nacharbeiten':'postprocess', 'Hilfsmittel':'tools', 'Einstellungen':'settings'}
_PAGES = {'Serien':'tvshows', 'Spielfilme':'movies', 'Musikvideos':'musicvideos',
          'Sonstige Videos':'videos', 'Musik':'music', 'Fotos':'photos',
          'Serien-Aufarbeitung':'tvshows', 'Spielfilme-Aufarbeitung':'movies',
          'Musikvideo-Aufarbeitung':'musicvideos', 'Video-Aufarbeitung':'videos',
          'Audio-Aufarbeitung':'music', 'Foto-Aufarbeitung':'photos',
          'Globale Aufarbeitung':'global', 'Recode':'recode', 'Remux':'remux',
          'Audio-Normalisieren':'normalize_audio', 'Videos zusammenfügen':'join_videos',
          'Video-Qualitätstest':'quality_test', 'Musik kodieren':'encode_music',
          'Videos-Test':'video_test', 'Videos reparieren':'video_repair', 'Integration':'integration'}


class APIState:
    """Shared data only. No Qt objects, network I/O or adapter code in the lock."""
    def __init__(self, source_catalog=None):
        self.source_catalog = source_catalog
        self._source_catalog_sequence = 0
        self.instance_id = str(uuid.uuid4())
        self.started_at = now_iso()
        self.lock = threading.RLock()
        self.clients = {}
        self.pending = {}
        self.responses = {}
        self.operations = {}
        self._view = {'section':'', 'page':''}
        self._work = {'state':'idle', 'kind':'done', 'message':'', 'updated_at':now_iso()}
        self._progress = self.empty_progress()
        self._file_started = None

    @staticmethod
    def empty_progress():
        return {'file':None, 'index':None, 'total':None, 'percent':None,
                'fps':None, 'remaining_seconds':None}

    def set_view(self, section, page, reset=False):
        with self.lock:
            self._view = {'section':_SECTIONS.get(section, section), 'page':_PAGES.get(page, page)}
            if reset:self.update_work('done')

    def update_work(self, kind, value=None, index=0, total=0):
        """Called only by the GUI thread with already-existing status signals."""
        with self.lock:
            if kind in ('file','photo'):
                self._work.update(state='busy', kind=kind, message='')
                self._progress = self.empty_progress()
                self._progress.update(file=str(value or '').replace('\\','/').rsplit('/',1)[-1][:512],
                                      index=int(index or 0), total=int(total or 0))
                self._file_started = time.monotonic()
            elif kind == 'phase':
                self._work.update(state='busy', kind=kind, message=str(value or '')[:512])
                self._progress = self.empty_progress()
                self._file_started = None
            elif kind == 'progress' and isinstance(value, dict):
                self._work.update(state='busy', kind=kind)
                for key in ('percent','fps','remaining_seconds'):
                    val=numeric(value.get(key))
                    self._progress[key] = min(100,val) if key=='percent' and val is not None else val
                if value.get('phase')=='hdr':
                    self._progress['remaining_seconds']=numeric(value.get('hdr_remaining'))
                    self._work['message']=str(value.get('hdr_stage',''))[:512]
            elif kind == 'done':
                self._work.update(state='idle', kind=kind, message='')
                self._progress = self.empty_progress()
                self._file_started = None
            else:
                return  # Do not publish arbitrary log contents.
            self._work['updated_at']=now_iso()

    def info(self):
        return {'product':'Media-Buddy', 'version':FILE_VERSION, 'api_version':API_VERSION,
                'instance_id':self.instance_id, 'started_at':self.started_at,
                'commands':list(COMMANDS), 'poll_interval_seconds':2,
                'features':['tracked_scan_v1','series_transfer_v1','series_batch_v1','native_scan_path_v1','movie_transfer_v1','musicvideo_transfer_v1','music_transfer_v1']}

    def status(self):
        with self.lock:
            self._prune()
            op=next(reversed(self.operations.values()),None) if self.operations else None
            scan={k:op[k] for k in ('state','verified','updated_at')} if op else None
            return {**self._work, **self._view, 'registered_clients':len(self.clients),
                    'instance_id':self.instance_id, 'library_scan':scan}

    def progress(self):
        with self.lock:
            elapsed = None if self._file_started is None else round(time.monotonic()-self._file_started,1)
            return {**self._progress, 'elapsed_seconds':elapsed, 'state':self._work['state']}

    def _prune(self):
        t=time.monotonic()
        for cid,c in list(self.clients.items()):
            if t-c['last_seen']>CLIENT_TTL:
                del self.clients[cid]
                self.pending.pop(cid,None)
        for queue in self.pending.values():
            for cmd_id,entry in list(queue.items()):
                if t>=entry['deadline']:
                    del queue[cmd_id]
        for cmd_id,op in list(self.operations.items()):
            if op['state'] in SCAN_ACTIVE:
                if t>=op['deadline'] or (op['state']=='queued' and
                        cmd_id not in self.pending.get(op['client_id'],{})):
                    op.update(state='unknown', detail='ack_or_completion_timeout', updated_at=now_iso(),
                              deadline=t+SCAN_TTL)
            elif t>=op['deadline']:
                del self.operations[cmd_id]
        for cmd_id,entry in list(self.responses.items()):
            if t-entry['received_mono']>COMMAND_TTL:
                del self.responses[cmd_id]

    def _client(self, client_id, peer=None):
        self._prune()
        cid=identifier(client_id,'client_id')
        c=self.clients.get(cid)
        if c is None:
            raise APIError(404,'unknown_client','Register this client first')
        if peer is not None and peer!=c['peer']:
            raise APIError(403,'client_address_mismatch','Client is registered from another address')
        if peer is not None:c['last_seen']=time.monotonic()
        return c

    def register(self, data, peer):
        cid=identifier(data.get('client_id'),'client_id')
        name=string(data.get('name'),'name')
        system=string(data.get('system'),'system',128)
        roles=list(dict.fromkeys(identifier(r,'role') for r in array(data.get('roles',[]),'roles',16)))
        caps=list(dict.fromkeys(identifier(r,'capability') for r in array(data.get('capabilities',[]),'capabilities',64)))
        features=list(dict.fromkeys(identifier(f,'feature') for f in array(data.get('features',[]),'features',64)))
        libraries=unique_ids(array(data.get('libraries',[]),'libraries',128),'library_id')
        for library in libraries.values():
            string(library.get('name'),'library name')
        with self.lock:
            self._prune()
            previous=self.clients.get(cid)
            if previous is not None and previous['peer']!=peer:
                raise APIError(409,'client_id_in_use','Client ID is registered from another address')
            if previous is None and len(self.clients)>=MAX_CLIENTS:
                raise APIError(503,'client_limit','Too many registered clients')
            # A registration starts a fresh live source snapshot. The offline
            # catalog keeps the previous configuration, but must never grant
            # transfer authority while an adapter is still starting.
            self.clients[cid]={'client_id':cid,'name':name,'system':system,'roles':roles,'capabilities':caps,'features':features,
                               'libraries':copy.deepcopy(libraries),'peer':peer,'last_seen':time.monotonic(),
                               'sources':{}}
            # Do not deliver old commands that the renewed registration no longer supports.
            queue=self.pending.setdefault(cid,{})
            for cmd_id,entry in list(queue.items()):
                e=entry['event']
                if e['command'] not in caps or (e['library_id'] is not None and e['library_id'] not in libraries):
                    del queue[cmd_id]
            return {'registered':True, 'client_id':cid, 'instance_id':self.instance_id,
                    'poll_interval_seconds':2}

    def set_sources(self, data, peer):
        cid=identifier(data.get('client_id'),'client_id')
        lid=identifier(data.get('library_id'),'library_id')
        sources=unique_ids(array(data.get('sources'),'sources',1024),'source_id')
        for item in sources.values():
            string(item.get('name'),'source name')
            paths=array(item.get('paths'),'paths',64)
            if not paths:raise APIError(400,'invalid_field','A source requires at least one path')
            for path in paths:string(path,'path',4096)
        with self.lock:
            c=self._client(cid,peer)
            if lid not in c['libraries']:
                raise APIError(404,'unknown_library','Library is not registered by this client')
            # Full snapshot for one library; paths remain opaque to this API.
            snapshots={**c['sources'],lid:sources}
            if len(json.dumps(snapshots,ensure_ascii=False,allow_nan=False).encode('utf-8'))>MAX_CLIENT_SOURCE_BYTES:
                raise APIError(413,'sources_too_large','Combined source snapshots exceed the client limit')
            c['sources'][lid]=copy.deepcopy(sources)
            catalog = self.source_catalog
            if catalog is not None:
                self._source_catalog_sequence += 1
                sequence = self._source_catalog_sequence
                snapshot = {'client_id':cid, 'name':c['name'], 'system':c['system'],
                            'libraries':{lid:copy.deepcopy(c['libraries'][lid])},
                            'sources':{lid:copy.deepcopy(sources)}}
        if catalog is not None:
            # Persist only a validated complete sources POST; no GUI polling
            # or disconnect may remove a known source from this catalog.
            try:
                from source_catalog import records_for_library
                catalog.replace_library(cid, lid, records_for_library(snapshot, lid), sequence)
            except Exception:
                catalog._warn('Could not update the media source catalog.')
        return {'accepted':True,'client_id':cid,'library_id':lid,'count':len(sources)}

    def source_catalog_snapshot(self):
        """Local configuration view only; never included in registered clients."""
        return self.source_catalog.snapshot() if self.source_catalog is not None else {}

    def clients_snapshot(self):
        """Local application access; never return client details over HTTP."""
        with self.lock:
            self._prune()
            return [{**{k:copy.deepcopy(v) for k,v in c.items() if k not in ('peer','last_seen')},
                     'last_seen_seconds': max(0, time.monotonic()-c['last_seen'])}
                    for c in self.clients.values()]

    def client_is_local(self, client_id, bind_address):
        """Use the actual HTTP peer; local drive letters on remote hosts are not local paths."""
        with self.lock:
            try:c=self._client(client_id)
            except APIError:return False
            peer=ipaddress.IPv4Address(c['peer'])
            return peer.is_loopback or peer==ipaddress.IPv4Address(bind_address)

    def queue_command(self, client_id, command, *, library_id=None, source_id=None, arguments=None, ttl=COMMAND_TTL):
        """Local dispatch only: no HTTP endpoint can call this method."""
        if command not in COMMANDS:
            raise APIError(400,'unknown_command','Unsupported command')
        if type(ttl) is not int or not 1<=ttl<=COMMAND_TTL:
            raise APIError(400,'invalid_field','Invalid command lifetime')
        args={} if arguments is None else obj(arguments,'arguments')
        # Validate JSON and cap command payload before accepting it.
        try:
            if len(json.dumps(args,ensure_ascii=False,allow_nan=False).encode('utf-8'))>MAX_BODY//4:
                raise ValueError('Too large')
        except (TypeError, ValueError, UnicodeError) as exc:
            raise APIError(400,'invalid_arguments','Invalid command arguments') from exc
        with self.lock:
            c=self._client(client_id)
            if command not in c['capabilities']:
                raise APIError(409,'unsupported_command','Client did not advertise this command')
            if command.startswith('library.') and library_id is None:
                raise APIError(400,'library_required','A library command requires library_id')
            if library_id is not None:
                library_id=identifier(library_id,'library_id')
                if library_id not in c['libraries']:
                    raise APIError(404,'unknown_library','Unknown library for this client')
            if source_id is not None:
                source_id=identifier(source_id,'source_id')
                if library_id is None or source_id not in c['sources'].get(library_id,{}):
                    raise APIError(404,'unknown_source','Unknown source for this library')
            queue=self.pending[c['client_id']]
            if len(queue)>=MAX_PENDING:
                raise APIError(503,'queue_full','Too many pending commands for this client')
            cmd_id=str(uuid.uuid4())
            event={'type':'command','command_id':cmd_id,'command':command,'client_id':c['client_id'],
                   'library_id':library_id,'source_id':source_id,'arguments':copy.deepcopy(args),
                   'created_at':now_iso(),'expires_at':now_iso(time.time()+ttl)}
            queue[cmd_id]={'event':event,'deadline':time.monotonic()+ttl}
            return cmd_id

    def queue_scan(self, client_id, library_id, source_id, path_index, *, relative_path=None, native_path=None):
        """Explicit, local-only request for ONE configured source path. Do not scan all sources."""
        with self.lock:
            c=self._client(client_id)
            if any(op['state'] in SCAN_ACTIVE for op in self.operations.values()):
                raise APIError(409,'scan_active','An import is already being tracked')
            if 'library.scan' not in c['capabilities']:
                raise APIError(409,'unsupported_command','Client does not support imports')
            if c['libraries'].get(library_id,{}).get('media_type') not in ('video','music'):
                raise APIError(400,'invalid_library','Choose a video or music source')
            source=c['sources'].get(library_id,{}).get(source_id)
            if source is None or type(path_index) is not int or not 0<=path_index<len(source['paths']):
                raise APIError(400,'invalid_source','Choose a configured source path')
            args={'tracked':True,'path_index':path_index}
            if relative_path is not None:
                if not {'series_transfer_v1','native_scan_path_v1'}.intersection(c.get('features',[])):
                    raise APIError(409,'unsupported_feature','Client cannot scan a subdirectory')
                from library_paths import component
                try:
                    parts=[component(p) for p in array(relative_path,'relative_path',32)]
                    if not parts or any(len(p)>512 for p in parts):raise ValueError()
                except ValueError as exc:
                    raise APIError(400,'invalid_path','Invalid scan subdirectory') from exc
                args['relative_path']=parts
            if native_path is not None:
                if 'native_scan_path_v1' not in c.get('features',[]):
                    raise APIError(409,'unsupported_feature','Client must support native scan paths')
                from library_paths import scan_native
                try:
                    native_path=string(native_path,'native_path',4096)
                    if relative_path is None:raise ValueError()
                    scan_native(source['paths'][path_index],parts,native_path)
                except ValueError as exc:
                    raise APIError(400,'invalid_path','Native scan path does not match the target') from exc
                args['native_path']=native_path
            if len(self.operations)>=MAX_RESPONSES:
                oldest=next((k for k,v in self.operations.items() if v['state'] in SCAN_FINAL), None)
                if oldest is None:raise APIError(503,'scan_limit','Too many tracked imports')
                del self.operations[oldest]
            cmd_id=self.queue_command(client_id,'library.scan',library_id=library_id,
                source_id=source_id,arguments=args,ttl=30)
            self.operations[cmd_id]={'command_id':cmd_id,'client_id':client_id,
                'library_id':library_id,'source_id':source_id,'path_index':path_index,
                'state':'queued','detail':None,'verified':False,'updated_at':now_iso(),
                'deadline':time.monotonic()+SCAN_TTL}
            return cmd_id

    def operation(self, command_id):
        """Local query. A finished scan is not proof every expected item was imported."""
        with self.lock:
            self._prune()
            op=self.operations.get(command_id)
            return {k:copy.deepcopy(v) for k,v in op.items() if k!='deadline'} if op else None

    def abandon_scan(self, command_id, detail='local_wait_cancelled'):
        """Stop local tracking, without implying Kodi has stopped scanning.

        Withdraw a still-pending command where possible; it may already
        have been delivered. Late callbacks cannot mark it successful.
        Local only, never an externally callable HTTP operation.
        """
        with self.lock:
            self._prune()
            op=self.operations.get(command_id)
            if op is not None and op['state'] in SCAN_ACTIVE:
                self.pending.get(op['client_id'],{}).pop(command_id,None)
                op.update(state='unknown',detail=detail,verified=False,updated_at=now_iso(),
                          deadline=time.monotonic()+SCAN_TTL)

    def mark_scan_verified(self, command_id):
        """Only local transfer orchestration may verify a finished scan."""
        with self.lock:
            self._prune()
            op=self.operations.get(command_id)
            if op is None or op['state']!='finished':
                raise APIError(409,'scan_not_finished','No finished import to verify')
            op.update(verified=True,updated_at=now_iso())

    def report_operation(self, data, peer):
        cid=identifier(data.get('client_id'),'client_id')
        cmd_id=identifier(data.get('command_id'),'command_id')
        phase=data.get('state')
        detail=data.get('detail')
        if phase not in ('started','finished','failed','unknown'):
            raise APIError(400,'invalid_state','Invalid import state')
        if detail is not None:identifier(detail,'detail')
        with self.lock:
            self._client(cid,peer)
            if data.get('instance_id')!=self.instance_id:
                raise APIError(409,'instance_mismatch','Import belongs to a different server instance')
            op=self.operations.get(cmd_id)
            if op is None or op['client_id']!=cid:
                raise APIError(404,'unknown_operation','Import not tracked for this client')
            old=op['state']
            if old==phase and op['detail']==detail:
                return {'accepted':True,'duplicate':True,'state':old}
            # Never infer a successful end from a missing start or after a timeout.
            if old not in ('accepted','started') or (phase=='finished' and old!='started') or (
                    phase=='started' and old!='accepted'):
                raise APIError(409,'invalid_transition','Import state transition rejected')
            op.update(state=phase,detail=detail,updated_at=now_iso())
            if phase in SCAN_FINAL:op['deadline']=time.monotonic()+SCAN_TTL
            return {'accepted':True,'duplicate':False,'state':phase}

    def events(self, client_id, peer):
        with self.lock:
            c=self._client(client_id,peer)
            # At-least-once delivery: retry until an acknowledgement arrives.
            return {'instance_id':self.instance_id,'events':[copy.deepcopy(v['event']) for v in self.pending[c['client_id']].values()]}

    def response(self, data, peer):
        cid=identifier(data.get('client_id'),'client_id')
        cmd_id=identifier(data.get('command_id'),'command_id')
        ok=data.get('ok')
        if type(ok) is not bool:raise APIError(400,'invalid_field','ok must be true or false')
        result=data.get('result',None)
        error=data.get('error',None)
        if error is not None:string(error,'error',2048)
        answer={'client_id':cid,'command_id':cmd_id,'ok':ok,'result':copy.deepcopy(result),'error':error}
        if len(json.dumps(answer,ensure_ascii=False,allow_nan=False).encode('utf-8'))>MAX_BODY//4:
            raise APIError(413,'response_too_large','Command result exceeds the size limit')
        with self.lock:
            self._client(cid,peer)
            old=self.responses.get(cmd_id)
            if old is not None:
                if old['answer']!=answer:
                    raise APIError(409,'response_conflict','A different response has already been accepted')
                return {'accepted':True,'duplicate':True,'command_id':cmd_id}
            entry=self.pending[cid].pop(cmd_id,None)
            if entry is None:
                raise APIError(404,'unknown_command','Command is not pending for this client')
            if len(self.responses)>=MAX_RESPONSES:
                del self.responses[next(iter(self.responses))]
            self.responses[cmd_id]={'answer':answer,'received_mono':time.monotonic(),'received_at':now_iso()}
            op=self.operations.get(cmd_id)
            if op is not None and op['state']=='queued':
                accepted=ok and isinstance(result,dict) and result.get('accepted') is True
                # A failure says only that the request could not be confirmed;
                # it must never be treated as permission to switch off storage.
                phase='accepted' if accepted else 'failed'
                op.update(state=phase,detail=None if accepted else 'request_not_accepted',updated_at=now_iso())
            return {'accepted':True,'duplicate':False,'command_id':cmd_id}

    def result(self, command_id):
        """Local nonblocking lookup; a missing/expired result is None."""
        with self.lock:
            self._prune()
            entry=self.responses.get(command_id)
            return copy.deepcopy(entry['answer']) if entry else None


class _HTTPServer(ThreadingHTTPServer):
    daemon_threads=True
    address_family=socket.AF_INET
    request_queue_size=16
    allow_reuse_port=False
    allow_reuse_address=not hasattr(socket,'SO_EXCLUSIVEADDRUSE')

    def server_bind(self):
        # Windows SO_REUSEADDR can permit a second process to bind the same
        # address. Request exclusive ownership there.
        if hasattr(socket,'SO_EXCLUSIVEADDRUSE'):
            self.socket.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        super().server_bind()

    def __init__(self, address, state):
        self.state=state
        self.slots=threading.BoundedSemaphore(16)
        super().__init__(address, _Handler)
        bind,port=self.server_address
        self.allowed_hosts={f'{bind}:{port}'}
        if port==80:self.allowed_hosts.add(bind)
        if bind=='127.0.0.1':
            self.allowed_hosts.add(f'localhost:{port}')
            if port==80:self.allowed_hosts.add('localhost')

    def get_request(self):
        sock,peer=super().get_request()
        sock.settimeout(8)
        return sock,peer

    def verify_request(self,request,client_address):
        return permitted_peer(self.server_address[0],client_address[0])

    def process_request(self,request,client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:super().process_request(request,client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self,request,client_address):
        try:super().process_request_thread(request,client_address)
        finally:self.slots.release()


def _reject_constant(value):
    raise ValueError('Invalid JSON constant')


class _Handler(BaseHTTPRequestHandler):
    server_version='MediaBuddyAPI/1'
    sys_version=''
    protocol_version='HTTP/1.0'

    def log_message(self,*args):
        pass  # No paths, user content or credentials in access logs.

    def _send(self,status,body):
        encoded=json.dumps(body,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type','application/json; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Connection','close')
        self.send_header('Content-Length',str(len(encoded)))
        self.end_headers()
        if self.command!='HEAD':self.wfile.write(encoded)
        self.close_connection=True

    def _guard(self):
        if not permitted_peer(self.server.server_address[0],self.client_address[0]):
            raise APIError(403,'forbidden','Not in the allowed subnet')
        hosts=self.headers.get_all('Host') or []
        if len(hosts)!=1 or hosts[0].lower() not in self.server.allowed_hosts:
            raise APIError(403,'invalid_host','Use the configured API IPv4 address and port')
        # Direct browser GETs are fine; cross-origin browser scripts are not adapters.
        if self.headers.get('Origin') is not None or self.headers.get('Sec-Fetch-Site') in ('cross-site','same-site'):
            raise APIError(403,'browser_origin_rejected','Cross-origin requests are not supported')
        if self.headers.get('Transfer-Encoding') is not None:
            raise APIError(400,'unsupported_encoding','Transfer-Encoding is not supported')

    def _body(self):
        if self.headers.get_content_type()!='application/json':
            raise APIError(415,'unsupported_media_type','Use application/json')
        lengths=self.headers.get_all('Content-Length') or []
        if len(lengths)!=1 or not lengths[0].isdigit():
            raise APIError(411,'length_required','A single Content-Length is required')
        length=int(lengths[0])
        if length>MAX_BODY:raise APIError(413,'body_too_large','Request body exceeds 1 MiB')
        if length==0:raise APIError(400,'invalid_json','Empty JSON body')
        try:
            raw=self.rfile.read(length)
            if len(raw)!=length:raise ValueError('Incomplete body')
            result=json.loads(raw.decode('utf-8'),parse_constant=_reject_constant)
            # Strictly reject number overflow (1e999) and invalid Unicode surrogates.
            json.dumps(result,ensure_ascii=False,allow_nan=False).encode('utf-8')
            return obj(result,'JSON body')
        except (ValueError,UnicodeError,RecursionError) as exc:
            raise APIError(400,'invalid_json','Malformed UTF-8 JSON object') from exc

    def _dispatch(self):
        self._guard()
        url=urlsplit(self.path)
        if url.scheme or url.netloc or url.fragment:
            raise APIError(400,'invalid_path','Use a relative API path')
        state=self.server.state
        path=url.path
        peer=self.client_address[0]
        if self.command=='GET':
            if path==PREFIX+'/info' and not url.query:return state.info()
            if path==PREFIX+'/status' and not url.query:return state.status()
            if path==PREFIX+'/progress' and not url.query:return state.progress()
            if path==PREFIX+'/events':
                q=parse_qs(url.query,keep_blank_values=True,max_num_fields=4)
                if set(q)!={'client_id'} or len(q['client_id'])!=1:
                    raise APIError(400,'invalid_query','Specify one client_id')
                return state.events(q['client_id'][0],peer)
            if path in (PREFIX+'/clients',PREFIX+'/sources',PREFIX+'/responses',PREFIX+'/operations'):
                raise APIError(405,'method_not_allowed','Use POST')
        elif self.command=='POST':
            if url.query:raise APIError(400,'invalid_query','POST endpoints do not accept query parameters')
            if path==PREFIX+'/clients':return state.register(self._body(),peer)
            if path==PREFIX+'/sources':return state.set_sources(self._body(),peer)
            if path==PREFIX+'/responses':return state.response(self._body(),peer)
            if path==PREFIX+'/operations':return state.report_operation(self._body(),peer)
            if path in (PREFIX+'/info',PREFIX+'/status',PREFIX+'/progress',PREFIX+'/events'):
                raise APIError(405,'method_not_allowed','Use GET')
        else:
            raise APIError(405,'method_not_allowed','Only GET and POST are supported')
        raise APIError(404,'not_found','Unknown API endpoint')

    def _handle(self):
        try:
            body=self._dispatch()
            self._send(200,body)
        except APIError as exc:
            self._send(exc.status,{'error':{'code':exc.code,'message':str(exc)}})
        except (ValueError,RecursionError,UnicodeError):
            self._send(400,{'error':{'code':'invalid_request','message':'Invalid request'}})
        except (TimeoutError,ConnectionError,OSError):
            self.close_connection=True
        except Exception:
            self._send(500,{'error':{'code':'internal_error','message':'Internal API error'}})

    do_GET=_handle
    do_POST=_handle
    do_PUT=_handle
    do_DELETE=_handle
    do_PATCH=_handle
    do_OPTIONS=_handle
    do_HEAD=_handle


class MediaBuddyAPI:
    """One server per application process. Start/stop from the GUI thread."""
    def __init__(self, bind_address, port, state=None):
        # Port zero is reserved for the automated loopback test.
        cfg=parse_config({'Enabled':True,'BindAddress':bind_address,'Port':port if port else 8765})
        self.state=state if state is not None else APIState()
        self.server=_HTTPServer((cfg['BindAddress'],port),self.state)
        self.address=self.server.server_address
        self.thread=None

    @property
    def url(self):
        return f'http://{self.address[0]}:{self.address[1]}{PREFIX}'

    def start(self):
        if self.thread is not None:raise RuntimeError('API already started')
        self.thread=threading.Thread(target=self.server.serve_forever,kwargs={'poll_interval':.2},
                                     daemon=True,name='MediaBuddyHTTPAPI')
        self.thread.start()
        return self

    def stop(self):
        if self.thread is not None:
            self.server.shutdown()
            self.thread.join(timeout=3)
            self.thread=None
        self.server.server_close()

    @classmethod
    def from_config(cls, config, *, source_catalog=None):
        c=parse_config(config)
        return cls(c['BindAddress'],c['Port'],state=APIState(source_catalog=source_catalog)).start() if c['Enabled'] else None
