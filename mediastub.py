"""Create Kodi discstub XML without replacing existing files."""
from pathlib import Path
import re
import xml.etree.ElementTree as ET
from configuration_store import effective


def stub_extensions(config_path):
    data = effective(config_path)
    configured = data.get('VideoSettings', {}).get('StubExtensions')
    if configured is None:
        configured = [x for x in data.get('FileExtensions', []) if x.lower().endswith(('.stub', '.disc'))]
    result = []
    for value in configured:
        ext = str(value).strip().removeprefix('*')
        if not ext.startswith('.'):
            ext = '.' + ext
        if re.fullmatch(r'\.[^\s<>:"/\\|?*\x00-\x1f]+', ext) and not ext.endswith('.') and ext.casefold() not in [x.casefold() for x in result]:
            result.append(ext)
    return result


def create_stub(folder, filename, extension, title, message):
    root = Path(folder)
    if not str(folder).strip() or not root.is_dir():
        raise ValueError('Select an existing target folder.')
    name = filename.strip()
    if not name or name in ('.', '..') or name.endswith('.') or re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or re.fullmatch(r'(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?', name, re.I):
        raise ValueError('Enter a valid file name.')
    if not re.fullmatch(r'\.[^\s<>:"/\\|?*\x00-\x1f]+', extension) or extension.endswith('.'):
        raise ValueError('Select a configured stub file extension.')
    if name.casefold().endswith(extension.casefold()):
        name = name[:-len(extension)]
    if not name or name.endswith(('.', ' ')):
        raise ValueError('Enter a valid file name.')
    node = ET.Element('discstub')
    ET.SubElement(node, 'title').text = title
    ET.SubElement(node, 'message').text = message
    ET.indent(node, space=' ')
    data = ET.tostring(node, encoding='utf-8', xml_declaration=True) + b'\n'
    ET.fromstring(data)  # Reject invalid XML characters before creating a file.
    path = root / (name + extension)
    with path.open('xb') as handle:
        handle.write(data)
    return path
