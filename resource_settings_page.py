"""Integration settings for server-neutral resource groups (Tests 293–293b)."""
from __future__ import annotations

from app_paths import DATA_ROOT
from pathlib import Path
import queue
import threading

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QApplication, QComboBox, QFileDialog, QFormLayout,
    QFrame, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
    QMessageBox, QPushButton, QScrollArea, QSpinBox, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget)

from gui_i18n import _
from resource_configuration import (FILE_NAME, MAX_GROUPS, MAX_MARKERS, ResourceConfigError,
    add_marker, discovered_sources, empty_config, new_group_id, parse_resources, read_resources,
    save_resources)
from resource_marker import run_action, check_markers
from source_catalog import FILE_NAME as CATALOG_FILE, read_catalog

CONFIG = DATA_ROOT / FILE_NAME
TEST_OWNER = 'manual-resource-test'


def marker_status(result):
    states = {
        'ready': _('Recognition file is readable and valid.'),
        'missing': _('Recognition file or destination is not available.'),
        'inaccessible': _('Recognition file cannot be accessed.'),
        'already_exists': _('The file already exists. Nothing was overwritten.'),
        'not_file': _('The recognition path is not a regular file.'),
        'invalid_marker': _('This is not a valid Media-Buddy recognition file.'),
        'mismatch': _('Recognition file does not match the stored identifier.'),
        'invalid_marker_path': _('Enter an absolute local or network file path.'),
        'probe_timeout': _('File access timed out.'),
        'probe_stuck': _('File access could not be completed.'),
        'timeout': _('The resource did not become available within the configured time.'),
        'cancelled': _('Availability test cancelled.'),
    }
    return states.get(result.get('state'), _('Recognition file operation failed.'))


def button(text, callback):
    widget = QPushButton(text)
    widget.clicked.connect(callback)
    return widget


def plain_label(text=''):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


class ResourceSettingsPage(QWidget):
    def __init__(self, api_getter, mqtt_getter, parent=None):
        super().__init__(parent)
        self.api_getter, self.mqtt_getter = api_getter, mqtt_getter
        self.draft = empty_config()
        self.catalog = {}
        self.live_keys = set()
        try:
            self._offline_catalog = read_catalog(CONFIG.with_name(CATALOG_FILE))
        except Exception:
            self._offline_catalog = {}
        self.marker_results = {}
        self.marker_items = {}
        self.rows = {}
        self.source = None
        self._loading = False
        self._bad_config = False
        self._results = queue.Queue()
        self._thread = None
        self._cancel = None
        self._operation = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll)
        body = QWidget()
        scroll.setWidget(body)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(5, 5, 5, 5)
        self.group_panel = QGroupBox(_('Resource groups'))
        group_layout = QVBoxLayout(self.group_panel)
        group_row = QHBoxLayout()
        self.groups = QComboBox()
        self._compact_combo(self.groups)
        self.groups.currentIndexChanged.connect(self.update_test_button)
        group_row.addWidget(self.groups, 1)
        group_row.addWidget(button(_('Add group'), self.add_group))
        self.rename_button = button(_('Rename'), self.rename_group)
        self.delete_button = button(_('Remove'), self.remove_group)
        group_row.addWidget(self.rename_button)
        group_row.addWidget(self.delete_button)
        group_layout.addLayout(group_row)
        self.mqtt_info = plain_label()
        self.mqtt_info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        group_layout.addWidget(self.mqtt_info)
        test_row = QHBoxLayout()
        self.test_need = button(_('Test: On'), self.signal_test)
        self.test_release = button(_('Test: Release'), self.release_test)
        self.test_shutdown = button(_('Test: Off'), self.shutdown_test)
        self.test_need.setToolTip(_('Signal test demand'))
        self.test_release.setToolTip(_('Release test demand'))
        self.test_shutdown.setToolTip(_('Request resource shutdown'))
        for test_button in (self.test_need, self.test_release, self.test_shutdown):
            test_button.setEnabled(False)
            test_row.addWidget(test_button)
        test_row.addStretch(1)
        group_layout.addLayout(test_row)
        layout.addWidget(self.group_panel)

        self.source_panel = QGroupBox(_('Media source assignments'))
        sources_layout = QVBoxLayout(self.source_panel)
        refresh_row = QHBoxLayout()
        refresh_row.addWidget(plain_label(_('Assign sources to a resource group. Unassigned sources remain independent.')))
        refresh_row.addStretch(1)
        refresh_row.addWidget(button(_('Refresh sources'), self.request_sources))
        sources_layout.addLayout(refresh_row)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels([_('Media source'), _('Resource group'), _('Recognition files')])
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tree.setRootIsDecorated(False)
        self.tree.setMinimumHeight(115)
        self.tree.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.tree.currentItemChanged.connect(self.select_source)
        sources_layout.addWidget(self.tree, 1)
        self.source_info = plain_label()
        sources_layout.addWidget(self.source_info)
        self.fields = QWidget()
        form = QFormLayout(self.fields)
        self.binding = QComboBox()
        self._compact_combo(self.binding)
        self.binding.currentIndexChanged.connect(self.edit_binding)
        form.addRow(_('Resource group'), self.binding)
        self.marker_list = QTreeWidget()
        self.marker_list.setColumnCount(2)
        self.marker_list.setHeaderLabels([_('Recognition file'), _('Availability')])
        self.marker_list.setRootIsDecorated(False)
        self.marker_list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.marker_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.marker_list.setMinimumHeight(124)
        self.marker_list.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.marker_list.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.marker_list.currentItemChanged.connect(self.select_marker)
        form.addRow(_('Recognition files'), self.marker_list)
        self.marker = QLineEdit()
        self.marker.setMaxLength(4096)
        self.marker.setPlaceholderText(_('Path of a recognition file to add'))
        self.marker.setToolTip(_('Use an absolute local path, UNC path or mounted network path. A symbolic link to the recognition file also works.'))
        marker_row = QHBoxLayout()
        marker_row.addWidget(self.marker, 1)
        marker_row.addWidget(button(_('Browse …'), self.browse_marker))
        form.addRow(_('Recognition file'), marker_row)
        operations = QHBoxLayout()
        operations.addWidget(button(_('Use existing file'), self.attach_marker))
        operations.addWidget(button(_('Create recognition file'), self.create_marker))
        self.remove_marker_button = button(_('Remove assignment'), self.clear_marker)
        self.remove_marker_button.setToolTip(_('Remove only the selected recognition file assignment, not the file itself.'))
        operations.addWidget(self.remove_marker_button)
        form.addRow('', operations)
        self.wait_seconds = QSpinBox()
        self.wait_seconds.setRange(1, 3600)
        self.wait_seconds.setValue(120)
        self.wait_seconds.setSuffix(' s')
        self.wait_seconds.valueChanged.connect(self.edit_binding)
        form.addRow(_('Availability timeout'), self.wait_seconds)
        check_row = QHBoxLayout()
        self.check_button = button(_('Check availability now'), lambda: self.start_check(False))
        self.wait_button = button(_('Test availability wait'), lambda: self.start_check(True))
        check_row.addWidget(self.check_button)
        check_row.addWidget(self.wait_button)
        form.addRow('', check_row)
        sources_layout.addWidget(self.fields)
        layout.addWidget(self.source_panel, 1)

        bottom = QHBoxLayout()
        self.save_button = button(_('Save settings'), self.save)
        self.cancel_button = button(_('Cancel test'), self.cancel_test)
        self.cancel_button.setEnabled(False)
        bottom.addWidget(self.save_button)
        bottom.addWidget(self.cancel_button)
        bottom.addStretch(1)
        layout.addLayout(bottom)
        self.notice = plain_label(_('Changes take effect after restarting Media-Buddy.'))
        layout.addWidget(self.notice)
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.refresh_sources)
        self.result_timer = QTimer(self)
        self.result_timer.setInterval(100)
        self.result_timer.timeout.connect(self.poll_result)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.stop_worker)
        try:
            self.draft = read_resources(CONFIG)
        except Exception:
            self._bad_config = True
            self.notice.setText(_('Could not load resource settings. Existing settings will not be overwritten.'))
        saved = self.draft['groups']
        self.refresh_groups(next(iter(saved), None))
        self.refresh_sources(force=True)
        if self._bad_config:
            self.save_button.setEnabled(False)

    @staticmethod
    def _compact_combo(combo):
        combo.setMinimumWidth(0)
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(12)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh_sources()
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def refresh_groups(self, selected=None):
        gid = selected if selected is not None else self.groups.currentData()
        self._loading = True
        self.groups.clear()
        for key, name in sorted(self.draft['groups'].items(), key=lambda p:p[1].casefold()):
            self.groups.addItem(name, key)
        if gid in self.draft['groups']:
            self.groups.setCurrentIndex(self.groups.findData(gid))
        self._loading = False
        self.load_source_fields()
        self.update_test_button()

    def group_name(self, old=''):
        value, ok = QInputDialog.getText(self, _('Resource group'), _('Name of the demand sensor'), text=old)
        if not ok:
            return None
        value = value.strip()
        if not value or len(value) > 100 or any(ord(c) < 32 for c in value):
            self.notice.setText(_('Enter a valid sensor name.'))
            return None
        if any(name.casefold() == value.casefold() and name != old for name in self.draft['groups'].values()):
            self.notice.setText(_('A resource group with this name already exists.'))
            return None
        return value

    def add_group(self):
        if len(self.draft['groups']) >= MAX_GROUPS:
            self.notice.setText(_('Too many resource groups.'))
            return
        name = self.group_name()
        if name is None:
            return
        gid = new_group_id()
        self.draft['groups'][gid] = name
        self.refresh_groups(gid)
        self.changed()

    def rename_group(self):
        gid = self.groups.currentData()
        if gid not in self.draft['groups']:
            return
        name = self.group_name(self.draft['groups'][gid])
        if name is None:
            return
        self.draft['groups'][gid] = name
        self.refresh_groups(gid)
        self.rebuild_sources()
        self.changed()

    def remove_group(self):
        gid = self.groups.currentData()
        if gid not in self.draft['groups']:
            return
        runtime = self.mqtt_getter()
        if runtime is not None and runtime.resource_demand.snapshot().get(gid) == 'needed':
            self.notice.setText(_('Release the active test demand before removing this group.'))
            return
        if QMessageBox.question(self, _('Remove resource group'),
                _('Remove this demand sensor and its source assignments? Recognition files will be kept.'),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        del self.draft['groups'][gid]
        for entry in self.draft['sources'].values():
            if entry['group'] == gid:
                entry['group'] = ''
        self.draft = parse_resources(self.draft)
        self.refresh_groups()
        self.rebuild_sources()
        self.changed()

    def request_sources(self):
        # The capability belongs to the neutral HTTP adapter protocol and is
        # optional. Refresh the local catalog even if no adapter supports it.
        api = self.api_getter()
        requested = 0
        if api is not None:
            for client in api.state.clients_snapshot():
                if client.get('last_seen_seconds', 999999) < 20 and 'sources.read' in client.get('capabilities', []):
                    try:
                        api.state.queue_command(client['client_id'], 'sources.read', ttl=30)
                        requested += 1
                    except Exception:
                        pass
        self.refresh_sources()
        if requested:
            self.notice.setText(_('Media source refresh requested.'))

    def refresh_sources(self, *_args, force=False):
        if self._operation is not None:
            return
        api = self.api_getter()
        if api is not None:
            saved = api.state.source_catalog_snapshot()
            self._offline_catalog = saved
            live = discovered_sources(c for c in api.state.clients_snapshot()
                                      if c.get('last_seen_seconds', 999999) < 20)
        else:
            saved, live = self._offline_catalog, {}
        catalog = {key: {k: row[k] for k in ('client','library','source','path')}
                   for key, row in saved.items()}
        catalog.update(live)
        live_keys = set(live)
        if force or catalog != self.catalog or live_keys != self.live_keys:
            self.catalog = catalog
            self.live_keys = live_keys
            self.rebuild_sources()
        self.update_test_button()

    def all_labels(self):
        labels = {key: {k: entry[k] for k in ('client', 'library', 'source', 'path')}
                  for key, entry in self.draft['sources'].items()}
        labels.update(self.catalog)
        return labels

    def rebuild_sources(self):
        old = self.source
        old_text = self.marker.text()
        old_marker = self.selected_marker_path()
        self._loading = True
        self.tree.clear()
        self.rows = {}
        for key, label in sorted(self.all_labels().items(),
                                 key=lambda p: tuple(p[1][k].casefold() for k in ('client','library','source','path'))):
            entry = self.draft['sources'].get(key, {})
            title = label['client'] + ' — ' + label['source']
            if key not in self.live_keys:
                title += ' (' + _('Not currently detected') + ')'
            group = self.draft['groups'].get(entry.get('group'), _('No assignment'))
            markers = entry.get('markers', [])
            marker = str(len(markers)) if markers else _('No assignment')
            row = QTreeWidgetItem([title, group, marker])
            row.setData(0, Qt.ItemDataRole.UserRole, key)
            row.setToolTip(0, '\n'.join((title, label['library'], label['path'])))
            row.setToolTip(1, group)
            row.setToolTip(2, '\n'.join(m['path'] for m in markers) or marker)
            self.tree.addTopLevelItem(row)
            self.rows[key] = row
        if old in self.rows:
            self.tree.setCurrentItem(self.rows[old])
        elif self.tree.topLevelItemCount():
            self.tree.setCurrentItem(self.tree.topLevelItem(0))
        self.source = self.tree.currentItem().data(0, Qt.ItemDataRole.UserRole) if self.tree.currentItem() else None
        self._loading = False
        self.load_source_fields(preferred_marker=old_marker if self.source == old else None)
        if self.source == old:
            self.marker.setText(old_text)

    def select_source(self, item, _previous):
        if self._loading:
            return
        self.source = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        self.load_source_fields()

    def load_source_fields(self, preferred_marker=None):
        self._loading = True
        self.binding.clear()
        self.binding.addItem(_('No assignment'), '')
        for gid, name in sorted(self.draft['groups'].items(), key=lambda p:p[1].casefold()):
            self.binding.addItem(name, gid)
        entry = self.draft['sources'].get(self.source, {})
        label = self.all_labels().get(self.source)
        self.fields.setEnabled(label is not None and self._operation is None)
        self.binding.setCurrentIndex(max(0, self.binding.findData(entry.get('group', ''))))
        self.load_markers(preferred_marker)
        self.wait_seconds.setValue(entry.get('timeout', 120))
        self.source_info.setText(label['library'] + ' — ' + label['path'] if label else _('No registered media sources.'))
        self._loading = False

    def selected_marker_path(self):
        item = self.marker_list.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item else None

    def select_marker(self, item, _previous):
        if self._loading:
            return
        self.marker.setText(item.data(0, Qt.ItemDataRole.UserRole) if item else '')
        self.remove_marker_button.setEnabled(item is not None)

    def load_markers(self, preferred=None):
        previous_loading = self._loading
        self._loading = True
        markers = self.draft['sources'].get(self.source, {}).get('markers', [])
        self.marker_list.clear()
        self.marker_items = {}
        for m in markers:
            path = m['path']
            row = QTreeWidgetItem([path, ''])
            row.setData(0, Qt.ItemDataRole.UserRole, path)
            row.setToolTip(0, path)
            self.marker_list.addTopLevelItem(row)
            self.marker_items[path] = row
        if preferred in self.marker_items:
            self.marker_list.setCurrentItem(self.marker_items[preferred])
        elif self.marker_list.topLevelItemCount():
            self.marker_list.setCurrentItem(self.marker_list.topLevelItem(0))
        self.marker.setText(self.selected_marker_path() or '')
        self.remove_marker_button.setEnabled(bool(markers))
        self.check_button.setEnabled(bool(markers))
        self.wait_button.setEnabled(bool(markers))
        self.apply_marker_statuses(self.source)
        self._loading = previous_loading

    def apply_marker_statuses(self, key, result=None):
        if result is not None:
            self.marker_results[key] = {r['path']:r['state'] for r in result.get('results', [])}
        if key != self.source:
            return
        states = self.marker_results.get(key, {})
        for path, row in self.marker_items.items():
            state = states.get(path, 'pending')
            label = _('Available') if state == 'ready' else _('Not tested') if state == 'pending' else (
                _('Not available') if state in ('missing','inaccessible','probe_timeout','timeout') else
                _('Cancelled') if state == 'cancelled' else _('Check failed'))
            row.setText(1, label)
            row.setToolTip(1, label if state == 'pending' else marker_status({'state':state}))

    def put_entry(self, key, *, group=None, markers=None, timeout=None):
        label = self.all_labels().get(key)
        if label is None:
            return
        entry = {**label, 'group':'', 'markers':[], 'timeout':120,
                 **self.draft['sources'].get(key, {})}
        entry.update(label)
        for k, value in (('group', group), ('markers', markers), ('timeout', timeout)):
            if value is not None:
                entry[k] = value
        if entry['group'] or entry['markers']:
            self.draft['sources'][key] = entry
        else:
            self.draft['sources'].pop(key, None)
        row = self.rows.get(key)
        if row is not None:
            name = self.draft['groups'].get(entry['group'], _('No assignment'))
            row.setText(1, name); row.setToolTip(1, name)
            paths = [m['path'] for m in entry['markers']]
            row.setText(2, str(len(paths)) if paths else _('No assignment'))
            row.setToolTip(2, '\n'.join(paths) if paths else _('No assignment'))
        self.changed()

    def edit_binding(self, *_args):
        if not self._loading and self.source is not None:
            self.put_entry(self.source, group=self.binding.currentData() or '', timeout=self.wait_seconds.value())

    def clear_marker(self):
        path = self.selected_marker_path()
        if self.source is None or path is None:
            return
        markers = self.draft['sources'].get(self.source, {}).get('markers', [])
        self.put_entry(self.source, markers=[m for m in markers if m['path'] != path])
        self.marker_results.get(self.source, {}).pop(path, None)
        self.load_markers()

    def browse_marker(self):
        path, _filter = QFileDialog.getOpenFileName(self, _('Select recognition file'),
                self.marker.text(), _('All files (*)'), options=QFileDialog.Option.DontResolveSymlinks)
        if path:
            self.start_marker('inspect', path)

    def attach_marker(self):
        self.start_marker('inspect', self.marker.text().strip())

    def create_marker(self):
        # The file chooser may point to a real disk or a mounted share. The
        # worker creates only the exact selected file with exclusive open.
        path, _filter = QFileDialog.getSaveFileName(self, _('Create recognition file'),
                self.marker.text() or 'Media-Buddy-Ready.txt', _('All files (*)'),
                options=QFileDialog.Option.DontConfirmOverwrite | QFileDialog.Option.DontResolveSymlinks)
        if path:
            self.start_marker('create', path)

    def start_check(self, wait):
        markers = self.draft['sources'].get(self.source, {}).get('markers', [])
        typed = self.marker.text().strip()
        if not markers or (typed and typed not in {m['path'] for m in markers}):
            self.notice.setText(_('Select or create a recognition file first.'))
            return
        self.start_marker('wait' if wait else 'check', '', markers=markers)

    def start_marker(self, action, path, *, markers=None):
        if self._operation is not None or self.source is None:
            return
        key = self.source
        if action == 'create' and len(self.draft['sources'].get(key, {}).get('markers', [])) >= MAX_MARKERS:
            self.notice.setText(_('Too many recognition files.'))
            return
        self._operation = (action, key, path)
        cancel = threading.Event()
        self._cancel = cancel
        seconds = self.wait_seconds.value()
        results = self._results
        # The worker owns an immutable snapshot, not mutable GUI state.
        checks = [dict(m) for m in (markers or [])]
        if action in ('wait','check'):
            self.marker_results[key] = {}
            self.apply_marker_statuses(key)

        def run():
            try:
                if action in ('wait','check'):
                    result = check_markers(checks, wait=action == 'wait', timeout=seconds,
                                           cancel=cancel, on_update=lambda r:results.put(('progress', r)))
                else:
                    # No cancellation during explicit file creation: avoid
                    # reporting cancelled immediately after creation succeeded.
                    result = run_action(action, path, cancel=None if action == 'create' else cancel)
            except Exception:
                result = {'state': 'probe_error'}
            results.put(('finished', result))
        self.group_panel.setEnabled(False)
        self.source_panel.setEnabled(False)
        self.save_button.setEnabled(False)
        self.cancel_button.setEnabled(action != 'create')
        self.notice.setText(_('Waiting for the resource…') if action == 'wait' else _('Checking recognition file…'))
        self._thread = threading.Thread(target=run, daemon=True, name='MediaBuddy-resource-check')
        self._thread.start()
        self.result_timer.start()

    def cancel_test(self):
        if self._cancel is not None:
            self._cancel.set()

    def stop_worker(self):
        self.cancel_test()
        if self._thread is not None:
            self._thread.join(.6)

    @staticmethod
    def check_summary(result):
        count = _('{ready} of {total} recognition files available.').format(
            ready=result.get('ready', 0), total=result.get('total', 0))
        state = result.get('state')
        if state == 'ready':
            return _('All recognition files are available.') + ' ' + count
        if state == 'waiting':
            return _('Waiting for the resource…') + ' ' + count
        if state == 'not_ready':
            return _('The resource is not fully available.') + ' ' + count
        return marker_status(result) + ' ' + count

    def poll_result(self):
        while True:
            try:
                kind, result = self._results.get_nowait()
            except queue.Empty:
                return
            action, key, path = self._operation
            if kind == 'progress':
                self.apply_marker_statuses(key, result)
                self.notice.setText(self.check_summary(result))
                continue
            self.result_timer.stop()
            self._operation = None
            self._thread = None
            self._cancel = None
            if action in ('wait','check'):
                self.apply_marker_statuses(key, result)
                self.notice.setText(self.check_summary(result))
            elif result.get('state') == 'ready' and action in ('inspect','create'):
                try:
                    current = self.draft['sources'].get(key, {}).get('markers', [])
                    markers = add_marker(current, path, result['token'])
                    self.put_entry(key, markers=markers, timeout=self.wait_seconds.value())
                    self.marker_results.setdefault(key, {})[path] = 'ready'
                    self.load_markers(path)
                    self.notice.setText(marker_status(result))
                except ResourceConfigError as exc:
                    self.notice.setText(_('Too many recognition files.') if str(exc) == 'too_many_markers'
                                        else _('Could not add recognition file. Check the existing assignments.'))
            else:
                self.notice.setText(marker_status(result))
            self.group_panel.setEnabled(True)
            self.source_panel.setEnabled(True)
            self.fields.setEnabled(self.source is not None)
            self.save_button.setEnabled(not self._bad_config)
            self.cancel_button.setEnabled(False)
            self.update_test_button()
            return

    def changed(self):
        self.notice.setText(_('Unsaved resource settings.'))

    def save(self):
        if self._bad_config:
            return
        entry = self.draft['sources'].get(self.source, {})
        typed = self.marker.text().strip()
        if self.source is not None and typed and typed not in {m['path'] for m in entry.get('markers', [])}:
            self.notice.setText(_('Use the existing file or remove the marker assignment before saving.'))
            return
        try:
            self.draft = save_resources(CONFIG, self.draft)
        except ResourceConfigError as exc:
            self.notice.setText(_('A resource group with this name already exists.') if str(exc) == 'duplicate_resource_name'
                                else _('Invalid resource settings.'))
            return
        except Exception:
            self.notice.setText(_('Could not save resource settings.'))
            return
        self.notice.setText(_('Settings saved. Restart Media-Buddy to apply them.'))
        self.rebuild_sources()
        self.update_test_button()

    def update_test_button(self, *_args):
        if self._loading:
            return
        gid = self.groups.currentData()
        runtime = self.mqtt_getter()
        active = runtime is not None and runtime.resource_demand.has_need(gid, TEST_OWNER)
        configured = runtime is not None and gid in runtime.resource_demand.groups
        self.rename_button.setEnabled(gid is not None)
        self.delete_button.setEnabled(gid is not None and not active)
        self.test_need.setEnabled(configured and not active and runtime.status == 'connected')
        self.test_release.setEnabled(configured and active)
        self.test_shutdown.setEnabled(configured and active and
                                      runtime.can_request_resource_shutdown(gid, TEST_OWNER))
        if configured:
            self.mqtt_info.setText(_('MQTT demand sensor: {name}').format(name=runtime.resource_demand.groups[gid]) +
                '\n' + _('MQTT topic: {topic}').format(topic=runtime.prefix + '/resources') +
                ('\n' + _('Test demand is active.') if active else ''))
        else:
            self.mqtt_info.setText(_('Save and restart to make new demand sensors available. MQTT must be enabled.'))

    def signal_test(self):
        runtime = self.mqtt_getter()
        gid = self.groups.currentData()
        if runtime is None or gid not in runtime.resource_demand.groups or runtime.status != 'connected':
            return
        if runtime.resource_demand.has_need(gid, TEST_OWNER):
            return
        if QMessageBox.question(self, _('Signal test demand'),
                _('This changes the demand sensor in Home Assistant and may trigger your automations. Continue?'),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        if self.mqtt_getter() is not runtime or runtime.status != 'connected':
            return
        runtime.resource_demand.set_need(gid, TEST_OWNER, True)
        self.update_test_button()

    def release_test(self):
        runtime = self.mqtt_getter()
        gid = self.groups.currentData()
        if runtime is not None and runtime.resource_demand.has_need(gid, TEST_OWNER):
            # Releasing need is a neutral operation, including while offline.
            runtime.resource_demand.set_need(gid, TEST_OWNER, False)
            self.notice.setText(_('Test demand released. No shutdown requested.'))
        self.update_test_button()

    def shutdown_test(self):
        runtime = self.mqtt_getter()
        gid = self.groups.currentData()
        if runtime is None or not runtime.can_request_resource_shutdown(gid, TEST_OWNER):
            return
        if QMessageBox.question(self, _('Request resource shutdown'),
                _('Home Assistant may switch this resource off. Make sure that no other application needs it. Send the one-time shutdown request?'),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        if self.mqtt_getter() is runtime and runtime.request_resource_shutdown(gid, TEST_OWNER):
            self.notice.setText(_('One-time shutdown request queued. Home Assistant controls the actual shutdown.'))
        else:
            self.notice.setText(_('Shutdown request not sent: resource still needed or MQTT not ready.'))
        self.update_test_button()
