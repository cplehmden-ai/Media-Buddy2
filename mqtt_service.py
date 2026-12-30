"""Optional outbound MQTT service. No Qt or HTTP API dependency.

Test 291: broker connection, retained HA diagnostics, birth/Will and reconnect.
Test 292: read-only program work snapshot. Test 293b: resource needs and one-shot shutdown requests.
"""
from __future__ import annotations

import json
import socket
import ssl
import threading
import time
import uuid

from mqtt_configuration import (MQTTDependencyError, MQTTCredentialError,
    MQTTConfigError, parse_config, load_password, ensure_device_id, read_config)
from mqtt_discovery import (base_topic, discovery_messages, resource_discovery_topic,
                            legacy_resource_discovery_topic)
from resource_configuration import FILE_NAME, read_resources, parse_resources, ResourceDemand
from mqtt_work_status import idle, busy
from version import FILE_VERSION

KEEPALIVE = 30
CONNECT_TIMEOUT = 5.0
TEST_TIMEOUT = 10.0
STOP_TIMEOUT = 3.0
SHUTDOWN_PULSE_SECONDS = 5.0


def _mqtt_module():
    try:
        import paho.mqtt.client as mqtt
        if not hasattr(mqtt.CallbackAPIVersion, 'VERSION2'):
            raise ImportError
    except (ImportError, AttributeError):
        raise MQTTDependencyError('paho_missing') from None
    return mqtt


def _client(cfg, password, client_id, mqtt=None):
    mqtt = _mqtt_module() if mqtt is None else mqtt
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id,
                         clean_session=True, protocol=mqtt.MQTTv311)
    client.connect_timeout = CONNECT_TIMEOUT
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    # Only a small retained snapshot is published when connected. A broken
    # connection cannot cause an unbounded queue of old telemetry.
    client.max_queued_messages_set(64)
    if cfg['Username']:
        client.username_pw_set(cfg['Username'], password)
    if cfg['TLS']:
        try:
            context = ssl.create_default_context(cafile=cfg['CAFile'] or None)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            client.tls_set_context(context)
        except (OSError, ValueError, ssl.SSLError):
            raise MQTTConfigError('tls_error') from None
    return client


def _exception_code(exc):
    if isinstance(exc, (MQTTConfigError, MQTTDependencyError, MQTTCredentialError)):
        return str(exc)
    return 'connection_error'


def _abort_socket(client):
    """On failed graceful offline publish, do not suppress broker Last Will."""
    try:
        sock = client.socket()
        if sock is not None:
            try:sock.shutdown(socket.SHUT_RDWR)
            except OSError:pass
            sock.close()
    except (AttributeError, OSError):
        pass


def test_connection(raw, password='', *, mqtt=None, timeout=TEST_TIMEOUT):
    """Real CONNACK test with a temporary identity, no publications/subscriptions."""
    cfg = parse_config(raw)
    if password and not cfg['Username']:
        raise MQTTConfigError('invalid_auth')
    client = _client(cfg, password, 'mbtest-' + uuid.uuid4().hex[:16], mqtt)
    completed = threading.Event()
    outcome = {'state': 'connection_timeout'}
    def finish(state):
        if not completed.is_set():
            outcome['state'] = state
            completed.set()
    def connected(_client, _userdata, _flags, reason, _props):
        finish('connection_rejected' if reason.is_failure else 'connected')
    client.on_connect = connected
    client.on_connect_fail = lambda *_: finish('connection_error')
    client.on_disconnect = lambda *_: finish('connection_error')
    started = False
    try:
        client.connect_async(cfg['Host'], cfg['Port'], KEEPALIVE)
        if int(client.loop_start()) != 0:
            return 'connection_error'
        started = True
        completed.wait(timeout)
        return outcome['state']
    except Exception as exc:
        return _exception_code(exc)
    finally:
        try:client.disconnect()
        except Exception:pass
        if started:
            # The GUI invokes this in a daemon worker, never in the Qt thread.
            # On timeout abort the socket so the network loop can exit promptly.
            if not completed.is_set():
                _abort_socket(client)
                # DNS resolution can outlast the configured socket timeout on
                # some platforms. Return the test result without waiting for
                # the network thread's shutdown in that case.
                threading.Thread(target=client.loop_stop,daemon=True).start()
            else:
                try:client.loop_stop()
                except Exception:pass


class MQTTService:
    def __init__(self, cfg, *, translate=lambda s:s, logger=lambda *_:None,
                 mqtt=None, password_loader=load_password, resources=None):
        self.cfg = parse_config(cfg)
        if not self.cfg['Enabled'] or not self.cfg['DeviceId']:
            raise MQTTConfigError('invalid_config')
        self.prefix = base_topic(self.cfg)
        resource_cfg = parse_resources(resources if resources is not None else {})
        self.resource_demand = ResourceDemand(resource_cfg['groups'])
        self._discovery = discovery_messages(self.cfg, translate, resource_cfg['groups'])
        retired = resource_cfg['retired']
        # Remove old binary sensors for existing as well as deleted groups.
        # Device and individual group identities remain unchanged.
        self._retired = ([legacy_resource_discovery_topic(self.cfg, gid)
                          for gid in sorted(set(resource_cfg['groups']) | set(retired))]
                         + [resource_discovery_topic(self.cfg, gid) for gid in retired])
        self._logger = logger
        self._mqtt = mqtt
        self._password_loader = password_loader
        self._stop = threading.Event()
        self._connected = threading.Event()
        self._resend = threading.Event()
        self._lock = threading.Lock()
        # A shutdown intent is scoped to the current connection/discovery
        # generation. Never allow one to survive disconnect or HA birth.
        self._resource_gate = threading.Lock()
        self._resource_generation = 0
        self._resource_ready = False
        self._status = 'starting'
        self._idle_work = idle(translate)
        self._work = dict(self._idle_work)
        self._client = None
        self._thread = None

    @classmethod
    def from_config(cls, path, **kwargs):
        cfg = read_config(path)
        if not cfg['Enabled']:
            return None
        from pathlib import Path
        if 'resources' not in kwargs:
            try:
                kwargs['resources'] = read_resources(Path(path).with_name(FILE_NAME))
            except Exception:
                # A malformed optional resource file must not disable base
                # telemetry. No needs are published for missing groups.
                kwargs['resources'] = {}
                try: kwargs.get('logger', lambda *_:None)('MQTT: invalid resource configuration', 'WARN')
                except Exception: pass
        return cls(ensure_device_id(path, cfg), **kwargs)

    @property
    def status(self):
        with self._lock:
            return self._status

    def _set_status(self, value):
        with self._lock:
            changed = self._status != value
            self._status = value
        if changed:
            try:self._logger('MQTT: ' + value, 'INFO' if value in ('connected','stopped','starting') else 'WARN')
            except Exception:pass

    def set_work(self, snapshot):
        """Replace the latest GUI snapshot. No I/O and no event backlog."""
        value = (busy(snapshot['activity'], snapshot.get('progress'), snapshot.get('step_progress'))
                 if snapshot.get('state') == 'busy' else dict(self._idle_work))
        with self._lock:
            self._work = value

    def work_snapshot(self):
        with self._lock:
            return dict(self._work)

    def _invalidate_resource_session(self):
        # Caller holds the resource gate. Pending shutdowns are not retried.
        self._resource_generation += 1
        self._resource_ready = False
        self.resource_demand.discard_shutdown_requests()

    def can_request_resource_shutdown(self, group_id, owner):
        with self._resource_gate:
            return (self._resource_ready and self._connected.is_set() and
                    not self._stop.is_set() and self.status == 'connected' and
                    self.resource_demand.can_request_shutdown(group_id, owner))

    def request_resource_shutdown(self, group_id, owner):
        """Explicitly release last owner and request one live shutdown pulse.

        Return True for a queued intent, not confirmation of delivery or of
        hardware shutdown. Offline/failing delivery is intentionally not retried.
        """
        with self._resource_gate:
            if (not self._resource_ready or not self._connected.is_set() or
                    self._stop.is_set() or self.status != 'connected'):
                return False
            return self.resource_demand.request_shutdown(group_id, owner)

    def start(self):
        if self._thread is not None:
            return self
        self._thread = threading.Thread(target=self._run, name='MediaBuddy-MQTT', daemon=True)
        self._thread.start()
        return self

    def stop(self):
        """Signal background cleanup; never block Qt indefinitely on a broker."""
        self._stop.set();self._resend.set()
        with self._resource_gate:
            self._invalidate_resource_session()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(STOP_TIMEOUT)

    def _on_connect(self, client, userdata, flags, reason, props):
        if self._stop.is_set():return
        with self._resource_gate:
            self._invalidate_resource_session()
            if reason.is_failure:
                self._connected.clear()
            else:
                self._connected.set()
                self._resend.set()
        if reason.is_failure:
            self._set_status('connection_rejected')
            return
        self._set_status('connected')
        if self.cfg['Discovery']:
            # This single standard HA birth topic is read only as a request
            # to resend discovery. It cannot cause media/filesystem actions.
            client.subscribe(self.cfg['DiscoveryPrefix'] + '/status', qos=1)

    def _on_connect_fail(self, *_):
        if not self._stop.is_set():
            with self._resource_gate:
                self._connected.clear()
                self._invalidate_resource_session()
            self._set_status('connection_error')

    def _on_disconnect(self, *_):
        with self._resource_gate:
            self._connected.clear()
            self._invalidate_resource_session()
        if not self._stop.is_set() and self.status != 'connection_rejected':
            self._set_status('reconnecting')

    def _on_message(self, client, userdata, message):
        if (self.cfg['Discovery'] and message.topic == self.cfg['DiscoveryPrefix']+'/status'
                and message.payload == b'online' and not self._stop.is_set()):
            with self._resource_gate:
                self._invalidate_resource_session()
                self._resend.set()

    def _publish(self, topic, payload, *, qos=1, retain=True):
        if not isinstance(payload, (str, bytes)):
            payload = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
        if not self._connected.is_set():
            return None
        info = self._client.publish(topic, payload, qos=qos, retain=retain)
        if int(info.rc) != 0:
            raise RuntimeError('publish_error')
        return info

    def _snapshot(self, discover, work, needs):
        if discover and self.cfg['Discovery']:
            # Bound outstanding QoS1 discovery messages even for many groups.
            # Empty retained config removes only our explicitly retired IDs.
            configs = [(topic, '') for topic in self._retired] + list(self._discovery.items())
            for i, (topic, payload) in enumerate(configs):
                info = self._publish(topic, payload)
                if info is None:
                    raise RuntimeError('publish_error')
                if (i + 1) % 16 == 0:
                    info.wait_for_publish(timeout=2.0)
                    if not info.is_published():
                        raise RuntimeError('publish_error')
        self._publish(self.prefix+'/version', FILE_VERSION)
        self._publish(self.prefix+'/work', work)
        resource_info = self._publish(self.prefix+'/resources', needs)
        self._publish(self.prefix+'/availability', 'online')
        return resource_info

    def _send_shutdowns(self, generation, requests, resource_info):
        # First confirm the retained, neutral demand snapshot has arrived.
        # Then transmit the transient state on the same topic with QoS 0:
        # Paho does not retransmit it on reconnection, and the broker does not
        # store this state. On failure it is deliberately discarded.
        try:
            if resource_info is None:
                return
            resource_info.wait_for_publish(timeout=2.0)
            if not resource_info.is_published():
                return
            with self._resource_gate:
                if (generation != self._resource_generation or not self._resource_ready or
                        not self._connected.is_set() or self._stop.is_set() or self._resend.is_set()):
                    return
                def publish(payload):
                    if self._publish(self.prefix+'/resources', payload, qos=0, retain=False) is None:
                        raise RuntimeError('publish_error')
                return self.resource_demand.emit_shutdown_requests(requests, publish)
        finally:
            self.resource_demand.discard_shutdown_requests(requests)

    def _run(self):
        client = None;loop_started = False
        try:
            password = self._password_loader(self.cfg)
            if self._stop.is_set():return
            client = _client(self.cfg, password, 'mb-' + self.cfg['DeviceId'], self._mqtt)
            self._client = client
            client.will_set(self.prefix + '/availability', 'offline', qos=1, retain=True)
            client.on_connect = self._on_connect
            client.on_connect_fail = self._on_connect_fail
            client.on_disconnect = self._on_disconnect
            client.on_message = self._on_message
            self._set_status('connecting')
            client.connect_async(self.cfg['Host'], self.cfg['Port'], KEEPALIVE)
            if int(client.loop_start()) != 0:
                raise RuntimeError('connection_error')
            loop_started = True
            next_snapshot = time.monotonic()
            discovery_pending = True
            last_identity = None
            while not self._stop.is_set():
                self._resend.wait(.2)
                if self._stop.is_set():break
                work = self.work_snapshot()
                with self._resource_gate:
                    triggered = self._resend.is_set()
                    if triggered:
                        self._resend.clear();discovery_pending=True
                    generation = self._resource_generation
                    requests = self.resource_demand.shutdown_requests()
                    needs = self.resource_demand.snapshot()
                identity = (work['state'], work['activity'], tuple(sorted(needs.items())))
                # Publish task transitions promptly, and progress at the
                # configured interval. Never queue data while disconnected.
                if self._connected.is_set() and (triggered or requests or identity != last_identity or time.monotonic() >= next_snapshot):
                    sent_shutdown = False
                    try:
                        resource_info = self._snapshot(discover=discovery_pending, work=work, needs=needs)
                        last_identity = identity
                        discovery_pending=False
                        if self._connected.is_set() and self.status=='publish_error':self._set_status('connected')
                        with self._resource_gate:
                            if (generation == self._resource_generation and self._connected.is_set()
                                    and not self._resend.is_set() and resource_info is not None):
                                self._resource_ready = True
                        if requests:
                            sent_shutdown = self._send_shutdowns(generation, requests, resource_info)
                    except Exception:
                        # Reconnect callbacks will resend complete state;
                        # shutdown intents must not be repeated.
                        self.resource_demand.discard_shutdown_requests(requests)
                        with self._resource_gate:
                            self._invalidate_resource_session()
                        self._set_status('publish_error')
                        last_identity = identity
                    # Even when ordinary telemetry uses a long interval,
                    # restore the live neutral display after a brief pulse.
                    next_snapshot = time.monotonic() + (min(self.cfg['Interval'], SHUTDOWN_PULSE_SECONDS)
                                                        if sent_shutdown else self.cfg['Interval'])
        except Exception as exc:
            if not self._stop.is_set():self._set_status(_exception_code(exc))
        finally:
            if client is not None:
                graceful = False
                if loop_started and self._connected.is_set():
                    try:
                        info = self._publish(self.prefix+'/availability', 'offline')
                        if info is not None:
                            info.wait_for_publish(timeout=1.5)
                            graceful = info.is_published()
                    except Exception:pass
                try:
                    if graceful or not self._connected.is_set():client.disconnect()
                    else:_abort_socket(client)
                except Exception:pass
                if loop_started:
                    try:client.loop_stop()
                    except Exception:pass
            self._connected.clear()
            if self._stop.is_set():self._set_status('stopped')
