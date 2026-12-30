"""HA discovery for the optional MQTT bridge (Tests 291–293c). Pure payloads."""
import json
from version import FILE_VERSION


def base_topic(cfg):
    return f"mediabuddy/{cfg['DeviceId']}"


def discovery_messages(cfg, translate=lambda s: s, groups=None):
    """Stable diagnostics, work telemetry and read-only resource demand sensors."""
    uid = 'mediabuddy_' + cfg['DeviceId']
    base = base_topic(cfg)
    root = cfg['DiscoveryPrefix']
    device = {
        'identifiers': [uid], 'name': cfg['DeviceName'],
        'manufacturer': 'Buddy Tools', 'model': 'Media-Buddy V2',
        'sw_version': FILE_VERSION,
    }
    common = {'device': device, 'entity_category': 'diagnostic', 'qos': 1}
    # The connectivity sensor's state is itself availability, including LWT.
    # Version becomes unavailable while the program is offline.
    messages = {
        f'{root}/binary_sensor/{uid}_connection/config': {
            **common, 'name': translate('MQTT connection'),
            'unique_id': uid + '_connection', 'device_class': 'connectivity',
            'state_topic': base + '/availability', 'payload_on': 'online',
            'payload_off': 'offline',
        },
        f'{root}/sensor/{uid}_version/config': {
            **common, 'name': translate('Program version'), 'unique_id': uid + '_version',
            'state_topic': base + '/version', 'availability_topic': base + '/availability',
            'icon': 'mdi:information-outline',
        },
    }

    work = {'device': device, 'qos': 1, 'state_topic': base + '/work',
            'availability_topic': base + '/availability'}
    messages[f'{root}/binary_sensor/{uid}_program_status/config'] = {
        **work, 'name': translate('Program status'), 'unique_id': uid + '_program_status',
        'device_class': 'running', 'payload_on': 'busy', 'payload_off': 'idle',
        'value_template': '{{ value_json.state }}',
    }
    messages[f'{root}/sensor/{uid}_activity/config'] = {
        **work, 'name': translate('Current activity'), 'unique_id': uid + '_activity',
        'value_template': '{{ value_json.activity }}', 'icon': 'mdi:cog-outline',
    }
    for key, name, icon in (
        ('progress', 'Task progress', 'mdi:progress-check'),
        ('step_progress', 'Current step progress', 'mdi:progress-clock'),
    ):
        messages[f'{root}/sensor/{uid}_{key}/config'] = {
            **work, 'name': translate(name), 'unique_id': uid + '_' + key,
            'unit_of_measurement': '%', 'icon': icon,
            # HA's numeric MQTT sensor uses None for unknown; zero remains 0%.
            'value_template': '{{ value_json.' + key + ' if value_json.' + key + " is not none else 'None' }}",
        }
    # Keep wire values independent of UI language. HA receives the translated
    # state via its value template; the enum options match that template.
    resource_states = {
        'needed': translate('On'),
        'not_needed': translate('Free'),
        'shutdown_requested': translate('Off'),
    }
    state_map = json.dumps(resource_states, ensure_ascii=False)
    for gid, name in (groups or {}).items():
        messages[resource_discovery_topic(cfg, gid)] = {
            'device': device, 'qos': 1, 'name': name,
            'unique_id': uid + '_resource_' + gid,
            'state_topic': base + '/resources',
            'availability_topic': base + '/availability',
            'device_class': 'enum', 'options': list(resource_states.values()),
            'value_template': "{{ " + state_map + ".get(value_json.get('" + gid +
                              "', 'not_needed'), " + json.dumps(resource_states['not_needed'], ensure_ascii=False) + ") }}",
            'icon': 'mdi:lan-connect',
        }
    return messages


def resource_discovery_topic(cfg, group_id):
    return f"{cfg['DiscoveryPrefix']}/sensor/mediabuddy_{cfg['DeviceId']}_resource_{group_id}/config"


def legacy_resource_discovery_topic(cfg, group_id):
    return f"{cfg['DiscoveryPrefix']}/binary_sensor/mediabuddy_{cfg['DeviceId']}_resource_{group_id}/config"
