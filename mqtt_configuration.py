"""MQTT settings and local credentials. No network or Qt dependencies.

Only non-secret values and an opaque credential reference are stored in the
application configuration. A user's broker password is not a scraper API key.
"""
from __future__ import annotations

import re
import uuid
import hashlib
import json
from pathlib import Path

from configuration_store import load_raw, update_values
from configuration_defaults import MQTT_DEFAULT_CONFIG as DEFAULT_CONFIG

SERVICE_NAME = 'BuddyTools.MediaBuddy.MQTT'
_ID = re.compile(r'[a-f0-9]{32}\Z')
_TOPIC = re.compile(r'[A-Za-z0-9_/-]{1,128}\Z')


class MQTTConfigError(ValueError):
    """Code is translated in the GUI; never include passwords in errors."""


class MQTTDependencyError(RuntimeError):
    pass


class MQTTCredentialError(RuntimeError):
    pass


def parse_config(raw):
    if not isinstance(raw, dict):
        raise MQTTConfigError('invalid_config')
    cfg = {key: raw.get(key, value) for key, value in DEFAULT_CONFIG.items()}
    for key in ('Enabled', 'TLS', 'Discovery'):
        if type(cfg[key]) is not bool:
            raise MQTTConfigError('invalid_config')
    for key, maximum in (('DeviceName', 100), ('Host', 253), ('Username', 256),
                         ('CAFile', 4096), ('DiscoveryPrefix', 128)):
        value = cfg[key]
        if not isinstance(value, str) or len(value) > maximum or any(ord(c) < 32 for c in value):
            raise MQTTConfigError('invalid_config')
        cfg[key] = value.strip() if key != 'Username' else value
    if not cfg['DeviceName']:
        raise MQTTConfigError('invalid_name')
    host = cfg['Host']
    # Host name or IPv4/IPv6 literal, not a URL, credentials or a path.
    if not host or any(c.isspace() or c in '/\\@?#[]' for c in host):
        raise MQTTConfigError('invalid_host')
    if ':' in host:
        import ipaddress
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            raise MQTTConfigError('invalid_host') from None
    if type(cfg['Port']) is not int or not 1 <= cfg['Port'] <= 65535:
        raise MQTTConfigError('invalid_port')
    if type(cfg['Interval']) is not int or not 5 <= cfg['Interval'] <= 3600:
        raise MQTTConfigError('invalid_interval')
    prefix = cfg['DiscoveryPrefix']
    if not _TOPIC.fullmatch(prefix) or any(not part for part in prefix.split('/')):
        raise MQTTConfigError('invalid_prefix')
    for key in ('DeviceId', 'CredentialId'):
        if not isinstance(cfg[key], str) or (cfg[key] and not _ID.fullmatch(cfg[key])):
            raise MQTTConfigError('invalid_config')
    if cfg['CredentialId'] and not cfg['Username']:
        raise MQTTConfigError('invalid_auth')
    return cfg


def read_config(path):
    path = Path(path)
    raw = load_raw(path) if path.exists() else {}
    return parse_config(raw.get('MQTT', {}))


def auth_identity(cfg):
    # Do not silently use a saved password for a different broker or account.
    return (cfg['Host'].casefold(), cfg['Port'], cfg['Username'], cfg['TLS'], cfg['CAFile'])


def _keyring():
    try:
        import keyring
    except ImportError:
        raise MQTTDependencyError('keyring_missing') from None
    # Do not silently fall back to third-party plaintext file keyrings,
    # especially on a Linux system with no unlocked desktop keyring.
    try:
        selected = keyring.get_keyring()
        candidates = [selected]
        if type(selected).__module__ == 'keyring.backends.chainer':
            candidates = list(selected.backends)
        trusted = ('keyring.backends.Windows','keyring.backends.macOS',
                   'keyring.backends.SecretService','keyring.backends.kwallet',
                   'keyring.backends.libsecret')
        for candidate in candidates:
            if type(candidate).__module__ in trusted:return candidate
    except Exception:
        pass
    raise MQTTCredentialError('credential_backend')


def _account(cfg, ref=None):
    # Also bind stored passwords to the endpoint/account if a person edits
    # Media-Buddy.json by hand instead of using the settings page.
    binding = hashlib.sha256(json.dumps(auth_identity(cfg),ensure_ascii=False).encode()).hexdigest()[:20]
    return (ref or cfg['CredentialId']) + ':' + binding


def load_password(cfg, backend=None):
    ref = cfg['CredentialId']
    if not ref:
        return ''
    backend = _keyring() if backend is None else backend
    try:
        password = backend.get_password(SERVICE_NAME, _account(cfg))
    except Exception:
        raise MQTTCredentialError('credential_read') from None
    if not isinstance(password, str):
        raise MQTTCredentialError('credential_read')
    return password


def _remove_password(cfg, backend, ref=None):
    if not (ref or cfg['CredentialId']):
        return
    account = _account(cfg,ref)
    if backend.get_password(SERVICE_NAME,account) is not None:
        backend.delete_password(SERVICE_NAME,account)
    if backend.get_password(SERVICE_NAME,account) is not None:
        raise MQTTCredentialError('credential_remove')


def test_password(cfg, previous, entered='', remove=False, backend=None):
    if entered:
        if not cfg['Username'] or remove:
            raise MQTTConfigError('invalid_auth')
        return entered
    if remove or auth_identity(cfg) != auth_identity(previous):
        return ''
    return load_password(previous, backend)


def save_config(path, raw, entered='', remove=False, backend=None):
    """Atomic config update, new secret reference written before old is retired.

    If JSON writing fails, the previous credential still works. A changed
    connection/account requires an explicit new password. Do not write a
    plaintext password or import keyring on an anonymous setup.
    """
    previous = read_config(path)
    cfg = parse_config({**raw, 'CredentialId': '', 'DeviceId': previous['DeviceId']})
    cfg['DeviceId'] = previous['DeviceId'] or uuid.uuid4().hex
    old_ref = previous['CredentialId']
    new_ref = ''
    if entered and remove:
        raise MQTTConfigError('invalid_auth')
    if entered:
        if not cfg['Username']:
            raise MQTTConfigError('invalid_auth')
        backend = _keyring() if backend is None else backend
        new_ref = uuid.uuid4().hex
        try:
            backend.set_password(SERVICE_NAME, _account(cfg,new_ref), entered)
            if backend.get_password(SERVICE_NAME, _account(cfg,new_ref)) != entered:
                raise MQTTCredentialError('credential_write')
        except Exception:
            try:_remove_password(cfg,backend,new_ref)
            except Exception:pass
            raise MQTTCredentialError('credential_write') from None
        cfg['CredentialId'] = new_ref
    elif not remove and auth_identity(previous) == auth_identity(cfg):
        cfg['CredentialId'] = old_ref
    # Changing connection details while leaving the password blank must
    # never silently transmit the old password to a new server.
    try:
        update_values(path, {('MQTT', key): value for key, value in cfg.items()})
    except Exception:
        if new_ref:
            try:_remove_password(cfg,backend,new_ref)
            except Exception:pass
        raise MQTTConfigError('config_write') from None
    # Retire a superseded credential only *after* successful config writing.
    if old_ref and old_ref != cfg['CredentialId']:
        try:_remove_password(previous, _keyring() if backend is None else backend)
        except Exception:raise MQTTCredentialError('credential_remove') from None
    return cfg


def ensure_device_id(path, cfg):
    if not cfg['Enabled'] or cfg['DeviceId']:
        return cfg
    existing = read_config(path)
    if existing['DeviceId']:
        return {**cfg, 'DeviceId': existing['DeviceId']}
    device_id = uuid.uuid4().hex
    update_values(path, {('MQTT', 'DeviceId'): device_id})
    return {**cfg, 'DeviceId': device_id}
