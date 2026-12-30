"""One readable activity log per Media-Buddy application run."""
from datetime import datetime
from pathlib import Path
from log_manager import debug_logging_enabled, should_log, _redact
_handle = None
_debug = False

def set_debug_logging(enabled):
    global _debug
    _debug = enabled is True

def start(root):
    global _handle
    set_debug_logging(debug_logging_enabled(root=root))
    path = Path(root) / 'Log' / 'Media-Buddy.log'
    path.parent.mkdir(parents=True, exist_ok=True)
    _handle = path.open('x', encoding='utf-8', buffering=1)
    event('Media-Buddy started')

def event(message, level='INFO'):
    if _handle is not None:
        level = str(level).upper()
        if level not in ('WARN', 'WARNING', 'ERROR', 'CRITICAL', 'FATAL') and not should_log(message, _debug, detail=level=='DEBUG'):
            return
        message = _redact(message).replace('\n',' ').replace('\r',' ')
        _handle.write(f'{datetime.now():%d.%m.%Y %H:%M:%S} - {level} - {message}\n')
        _handle.flush()

def stop():
    global _handle
    if _handle is not None:
        event('Media-Buddy stopped')
        _handle.close()
        _handle = None
