"""Portable, lexical media-library paths. No filesystem/network probes."""
from urllib.parse import urlsplit, unquote, quote, urlunsplit
import re


def component(value):
    if (not isinstance(value, str) or not value or value in ('.','..') or
        any(x in value for x in ('/', '\\', '\x00')) or any(ord(x)<32 for x in value)):
        raise ValueError('Unsafe path component')
    return value


def split_native(path):
    if not isinstance(path,str) or not path:
        raise ValueError('Empty media path')
    if '://' in path:
        u=urlsplit(path)
        if not u.scheme or not u.netloc or u.query or u.fragment:
            raise ValueError('Unsupported media URI')
        host=u.netloc.rsplit('@',1)[-1].lower()
        parts=tuple(component(unquote(p)) for p in u.path.split('/') if p)
        return (u.scheme.lower(),host),parts,u.scheme.lower()=='smb'
    if re.match(r'^[A-Za-z]:[\\/]',path):
        return ('win',path[:2].lower()),tuple(component(p) for p in re.split(r'[\\/]+',path[3:]) if p),True
    if path.startswith(('\\\\','//')):
        parts=tuple(component(p) for p in re.split(r'[\\/]+',path[2:]) if p)
        if len(parts)<2:raise ValueError('Incomplete network path')
        return ('unc',parts[0].lower()),parts[1:],True
    if path.startswith('/'):
        return ('posix',''),tuple(component(p) for p in path.split('/') if p),False
    raise ValueError('Unsupported relative media path')


def relative_parts(root,path):
    """Match whole path components, not string prefixes or resolved symlinks."""
    a,aa,ci=split_native(root); b,bb,_=split_native(path)
    if a!=b or len(aa)>len(bb):return None
    if (tuple(x.casefold() for x in aa) if ci else aa) != (tuple(x.casefold() for x in bb[:len(aa)]) if ci else bb[:len(aa)]):
        return None
    return bb[len(aa):]


def same_path(a,b):
    try:return relative_parts(a,b)==()
    except ValueError:return False


def join_native(root,parts,folder=False):
    parts=tuple(component(p) for p in parts)
    split_native(root)
    if '://' in root:
        u=urlsplit(root)
        # Keep Kodi's original base (including local credentials if any).
        path=u.path.rstrip('/')+'/'+('/'.join(quote(p,safe='') for p in parts))
        if folder and not path.endswith('/'):path+='/'
        return urlunsplit((u.scheme,u.netloc,path,'',''))
    sep='\\' if root.startswith('\\\\') or re.match(r'^[A-Za-z]:',root) else '/'
    result=root.rstrip('/\\')+sep+sep.join(parts)
    if folder and not result.endswith(sep):result+=sep
    return result


def scan_native(root, parts, native_path=None):
    """Kodi scan target, not a generic RFC URL. Preserve Kodi's own spelling.

    Relative components are validated, and an exact database path may only
    identify the same location inside the selected configured source.
    Credentials, if needed, come exclusively from the local source.
    """
    parts=tuple(component(p) for p in parts)
    identity,_,ci=split_native(root)
    if native_path is not None:
        actual=relative_parts(root,native_path)
        def key(values):
            return tuple(p.casefold() for p in values) if ci else tuple(values)
        if actual is None or key(actual)!=key(parts):
            raise ValueError('Scan path does not match the selected source and subdirectory')
        if '://' in native_path:
            path=urlsplit(native_path)
            if '@' in path.netloc:
                raise ValueError('Remote scan path must not contain credentials')
            base=urlsplit(root)
            if '@' in base.netloc:
                # Restore locally configured credentials, retaining exact path spelling.
                return urlunsplit((path.scheme,base.netloc,path.path,'',''))
        return native_path
    if not parts:
        return root
    if identity[0]=='smb':
        # Kodi's SMB directory API uses native path components, e.g.
        # "Die Rosenheim-Cops", not "Die%20Rosenheim-Cops".
        safe_parts=tuple(p.replace('%','%25').replace('#','%23').replace('?','%3F') for p in parts)
        return root.rstrip('/')+'/'+'/'.join(safe_parts)+'/'
    return join_native(root,parts,folder=True)


def windows_unc(path):
    identity,parts,_=split_native(path)
    if identity[0]!='smb' or not parts:raise ValueError('Not an SMB share')
    # No port or credentials are translated into a Windows UNC path.
    host=identity[1]
    if ':' in host:raise ValueError('SMB port requires manual mapping')
    return '\\\\'+host+'\\'+'\\'.join(parts)
