"""Conservative, read-only compatibility layer for old Kodi NFO files.

Use strict ElementTree first. If it fails, escape only literal/unrecognised
ampersands outside CDATA, comments and processing instructions, in memory.
No structural guesses, no replacement of valid XML entities, no file writes.
"""
from pathlib import Path
import codecs
import re
import xml.etree.ElementTree as ET

_PROTECTED = re.compile(r'<!--.*?-->|<!\[CDATA\[.*?\]\]>|<\?.*?\?>', re.S)
_BARE_AMP = re.compile(r'&(?!(?:amp|lt|gt|apos|quot|#(?:[0-9]+|x[0-9A-Fa-f]+));)')
_ENCODING = re.compile(rb'^\s*<\?xml\s+[^?]*?\bencoding\s*=\s*([\'"])([^\'"]+)\1', re.I)


def decode_xml(data):
    """Decode declared XML encodings and BOMs, retaining original newlines."""
    if isinstance(data, str):
        return data
    for bom, encoding in ((codecs.BOM_UTF32_LE, 'utf-32'), (codecs.BOM_UTF32_BE, 'utf-32'),
                          (codecs.BOM_UTF16_LE, 'utf-16'), (codecs.BOM_UTF16_BE, 'utf-16'),
                          (codecs.BOM_UTF8, 'utf-8-sig')):
        if data.startswith(bom):
            return data.decode(encoding)
    for prefix, encoding in ((b'\x00\x00\x00<', 'utf-32-be'), (b'<\x00\x00\x00', 'utf-32-le'),
                             (b'\x00<\x00?', 'utf-16-be'), (b'<\x00?\x00', 'utf-16-le')):
        if data.startswith(prefix):
            return data.decode(encoding)
    declared = _ENCODING.match(data[:1024])
    encoding = declared.group(2).decode('ascii') if declared else 'utf-8'
    return data.decode(encoding)


def read_text(path):
    try:
        return decode_xml(Path(path).read_bytes())
    except LookupError as exc:
        raise UnicodeError(str(exc)) from exc


def repair_ampersands(text):
    """Escape ampersands only outside lexically protected XML sections.

    Unknown named references are preserved as literal text, not guessed
    from HTML. A malformed document with a DTD is not repaired, so declared
    custom entities cannot be accidentally changed.
    """
    segments = []
    pos = 0
    for match in _PROTECTED.finditer(text):
        gap = text[pos:match.start()]
        if re.search(r'<!DOCTYPE\b', gap, re.I):
            return text
        segments.extend((_BARE_AMP.sub('&amp;', gap), match.group(0)))
        pos = match.end()
    gap = text[pos:]
    if re.search(r'<!DOCTYPE\b', gap, re.I):
        return text
    segments.append(_BARE_AMP.sub('&amp;', gap))
    return ''.join(segments)


def _strict(data, preserve_comments=False):
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True)) if preserve_comments else None
    return ET.fromstring(data, parser=parser)


def fromstring(data, *, preserve_comments=False):
    """Return a parsed root; still raise ParseError for structural corruption."""
    try:
        return _strict(data, preserve_comments)
    except ET.ParseError as first:
        try:
            text = decode_xml(data)
        except (UnicodeError, LookupError) as exc:
            raise first from exc
        repaired = repair_ampersands(text)
        if repaired == text:
            raise
        # A fresh parser is required after a failed parse.
        return _strict(repaired, preserve_comments)
    except LookupError as exc:
        raise ET.ParseError(str(exc)) from exc


def parse(path, *, preserve_comments=False):
    """Read an NFO without changing its bytes, returning an ElementTree."""
    return ET.ElementTree(fromstring(Path(path).read_bytes(), preserve_comments=preserve_comments))


def valid_xml_text(text):
    """For an explicitly generated XML output: validate, repairing only ampersands.
    Preserve the original lexical formatting and protected sections."""
    try:
        _strict(text)
        return text
    except ET.ParseError:
        repaired = repair_ampersands(text)
        _strict(repaired)
        return repaired
