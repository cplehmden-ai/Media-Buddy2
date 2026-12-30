"""MQTT work telemetry (Test 292).

Only the GUI thread samples the actual run flags and progress widgets. The MQTT
thread receives plain snapshots, never Qt objects, paths, filenames or log text.
The known page adapters deliberately do not infer activity from the status label:
finished/error messages can remain there indefinitely.
"""
from __future__ import annotations

import math


def percent(value):
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
        return round(n, 1) if math.isfinite(n) and 0 <= n <= 100 else None
    except (TypeError, ValueError, OverflowError):
        return None


def idle(translate=lambda s: s):
    return {'state': 'idle', 'activity': translate('Idle'),
            'progress': None, 'step_progress': None}


def busy(activity, progress=None, step_progress=None):
    return {'state': 'busy', 'activity': str(activity)[:255],
            'progress': percent(progress), 'step_progress': percent(step_progress)}


def bar_percent(bar):
    """Qt indeterminate (0/0) and reset (-1) bars have no percentage."""
    if bar is None:
        return None
    low, high, value = bar.minimum(), bar.maximum(), bar.value()
    if high <= low or not low <= value <= high:
        return None
    return percent(100 * (value - low) / (high - low))


def _bar(obj, name):
    return bar_percent(getattr(obj, name, None))


def _thread_running(thread):
    if thread is None:
        return False
    try:
        return thread.isRunning()
    except RuntimeError:
        # Some completed QThreads have deleteLater() called and their Python
        # wrapper is still cached by the page.
        return False


_WIZARDS = {
    'Serien': 'Serien-Aufarbeitung', 'Spielfilme': 'Spielfilme-Aufarbeitung',
    'Musikvideos': 'Musikvideo-Aufarbeitung', 'Sonstige Videos': 'Video-Aufarbeitung',
    'Assistenten/Audio-Aufarbeitung': 'Audio-Aufarbeitung',
}
_PROCESSING = {'Recode', 'Remux', 'Audio-Normalisieren', 'Videos zusammenfügen',
               'Bearbeitung/Musik kodieren'}
_TOOL_PAGES = {
    'Hilfsmittel/VideoRepair': ('Repair videos', 'bar', 'file_bar'),
    'Hilfsmittel/ExifTransfer': ('Transfer EXIF data', 'bar', None),
    'Hilfsmittel/MkvExtract': ('Extract MKV contents', 'overall', 'current'),
    'Hilfsmittel/OrphanNFO': ('Find orphaned NFO files', None, None),
    'Hilfsmittel/Converter': ('Convert multi-episode NFOs', None, None),
}


def page_work(key, page, nav, tr):
    """Read each known page's real lifecycle, not its visibility or last text."""
    running = bool(getattr(page, '_running', False))
    if key in _WIZARDS or key in _PROCESSING:
        if running:
            label = nav(_WIZARDS.get(key, key.rsplit('/', 1)[-1]))
            phase = getattr(page, '_phase', '')
            if phase == 'Scraper' or 'Scraper' in phase:
                label += ' — ' + tr('Processing metadata')
            return busy(label, _bar(page, 'overall_progress'), _bar(page, 'current_progress'))
    elif key == 'Assistenten/Foto-Aufarbeitung':
        run = getattr(page, 'run_page', None)
        if run is not None and _thread_running(getattr(run, 'thread', None)):
            # These two widgets are named for the standard layout but the photo
            # page deliberately uses current_progress for the entire batch.
            return busy(nav('Foto-Aufarbeitung'), _bar(run, 'current_progress'), _bar(run, 'progress'))
        if _thread_running(getattr(page, 'thread', None)):
            return busy(nav('Foto-Aufarbeitung'))
    elif key.startswith('Metadaten/'):
        label = nav('Metadaten') + ': ' + nav(key.split('/', 1)[1])
        if key == 'Metadaten/Musik':
            if _thread_running(getattr(page, 'worker', None)):
                return busy(label, _bar(page, 'progress'))
        elif running:
            if key == 'Metadaten/Fotos':
                return busy(label, _bar(page, 'bar'))
            return busy(label, _bar(page, 'batch_progress'), _bar(page, 'file_progress'))
    elif key == 'Bearbeitung/Video-Qualitätstest' and running:
        return busy(nav('Video-Qualitätstest'), _bar(page, 'bar'), _bar(page, 'file_bar'))
    elif key in _TOOL_PAGES and running:
        label, whole, step = _TOOL_PAGES[key]
        return busy(tr(label), _bar(page, whole) if whole else None,
                    _bar(page, step) if step else None)
    elif key.startswith('Nacharbeiten/'):
        label = nav('Nacharbeiten') + ': ' + nav(key.split('/', 1)[1])
        if key == 'Nacharbeiten/Videos-Test' and getattr(page, 'running', False):
            return busy(nav('Videos-Test'), _bar(page, 'progress'))
        if key == 'Nacharbeiten/Fotos' and (running or getattr(page, 'import_pending', None)):
            return busy(label)
        if (running or _thread_running(getattr(page, 'tag_worker', None))
                or _thread_running(getattr(page, 'worker', None))
                or getattr(page, 'scrape_proc', None) is not None):
            return busy(label)
    return None


def transfer_stage(message, tr):
    """Convert known import messages into a fixed phase, never forward text."""
    import_messages = (
        'Import requested.', 'Import accepted by the library client.',
        'Database import running.', 'Checking imported episode in the library.',
        'Checking imported movies in the library.',
        'Checking imported music videos in the library.',
        'Checking imported audio tracks in the library.',
    )
    if any(message in (s, tr(s)) for s in import_messages):
        return tr('Database import')
    if any(message.startswith(tr(msg).split('{name}')[0]) for msg in (
            'Waiting for resource: {name}', 'Make the resource available: {name}', 'Resource requested: {name}')):
        return tr('Waiting for resource')
    if message in ('Waiting for library client. Start or reconnect your media system.',
                    tr('Waiting for library client. Start or reconnect your media system.')):
        return tr('Waiting for library client')
    if message.startswith(tr('Importing series: {name}').split('{name}')[0]):
        return tr('Database import')
    return tr('Library transfer')


def collect_work(host, nav, tr):
    """GUI-thread-only: one current snapshot, even during detached-page work."""
    jobs = []
    transfer = getattr(host, '_mqtt_transfer', None)
    if transfer is not None:
        dialog = transfer.mqtt_dialog
        try:
            if getattr(dialog, 'worker', None) is not None:
                jobs.append(busy(dialog.windowTitle() + ' — ' + transfer.mqtt_stage,
                                 step_progress=_bar(transfer, 'bar') if transfer.mqtt_file else None))
            else:
                host._mqtt_transfer = None
        except RuntimeError:
            host._mqtt_transfer = None

    for key, page in host.wizard_pages.items():
        job = page_work(key, page, nav, tr)
        if job is not None:
            jobs.append(job)

    global_run = getattr(host, '_global_run', None)
    if global_run is not None:
        prefix = tr('Global assistant') + f' {min(global_run.done + 1, global_run.total)}/{global_run.total}'
        if len(jobs) == 1:
            # Progress bars refer to the current assistant, not a fictional
            # time-weighted percentage of all assistants in the global run.
            return busy(prefix + ' — ' + jobs[0]['activity'], jobs[0]['progress'], jobs[0]['step_progress'])
        if not jobs:
            return busy(prefix)
    if not jobs:
        return idle(tr)
    if len(jobs) == 1:
        return jobs[0]
    # Concurrent workers do not have a meaningful common progress percentage.
    return busy(' | '.join(job['activity'] for job in jobs))
