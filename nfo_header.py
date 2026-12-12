"""Shared NFO provenance header; independent of scraper versions."""
from datetime import datetime
from pathlib import Path
import xml.etree.ElementTree as ET
from version import FILE_VERSION


def header():
    stamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    return f'<?xml version="1.0" encoding="utf-8" standalone="yes"?>\n<!--created on {stamp} - Media-Buddy V2 v{FILE_VERSION}-->\n'


def serialize(node, short_empty_elements=True):
    root = node.getroot() if isinstance(node, ET.ElementTree) else node
    return (header() + ET.tostring(root, encoding='unicode', short_empty_elements=short_empty_elements) + '\n').encode('utf-8')


def write(node, target, short_empty_elements=True):
    data = serialize(node, short_empty_elements)
    if hasattr(target, 'write'):
        target.write(data)
    else:
        Path(target).write_bytes(data)
