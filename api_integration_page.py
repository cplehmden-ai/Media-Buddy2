"""HTTP configuration and explicit integration diagnostics."""
from app_paths import DATA_ROOT
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QSettings
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QSpinBox, QInputDialog,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget, QTabWidget)

from configuration_store import load_raw, update_values
from gui_i18n import _
from media_buddy_api import DEFAULT_CONFIG, parse_config


CONFIG = DATA_ROOT / "Media-Buddy.json"


class APIIntegrationPage(QWidget):
    def __init__(self, api_getter, parent=None, *, mqtt_getter=lambda: None):
        super().__init__(parent)
        self.api_getter = api_getter
        self.pending = None
        self.scan_pending = None
        self.clients = {}
        self.last_tree = None
        wrapper = QVBoxLayout(self)
        wrapper.setContentsMargins(0, 0, 0, 0)
        self.tabs = QTabWidget()
        wrapper.addWidget(self.tabs)
        http_page = QWidget()
        self.tabs.addTab(http_page, _("HTTP API"))
        from mqtt_settings_page import MQTTSettingsPage
        self.mqtt_page = MQTTSettingsPage(mqtt_getter)
        self.tabs.addTab(self.mqtt_page, _("MQTT"))
        from resource_settings_page import ResourceSettingsPage
        self.resource_page = ResourceSettingsPage(api_getter, mqtt_getter)
        self.tabs.addTab(self.resource_page, _("Resources"))
        outer = QVBoxLayout(http_page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(6)
        config = QGroupBox(_("HTTP API"))
        form = QFormLayout(config)
        self.enabled = QCheckBox(_("Enable HTTP API"))
        self.address = QLineEdit()
        self.address.setPlaceholderText("192.168.1.2")
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        save = QPushButton(_("Save settings"))
        save.clicked.connect(self.save_config)
        form.addRow(self.enabled)
        form.addRow(_("Bind IPv4 address"), self.address)
        form.addRow(_("HTTP port"), self.port)
        form.addRow(save, self.status)
        outer.addWidget(config)
        self.notice = QLabel(_("Changes take effect after restarting Media-Buddy."))
        self.notice.setWordWrap(True)
        outer.addWidget(self.notice)
        group = QGroupBox(_("Registered clients and media sources"))
        layout = QVBoxLayout(group)
        row = QHBoxLayout()
        row.addWidget(QLabel(_("Client")))
        self.client = QComboBox()
        self.client.setMinimumWidth(0)
        self.client.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.client.setMinimumContentsLength(12)
        self.client.currentIndexChanged.connect(self.update_selected)
        row.addWidget(self.client, 1)
        self.last_seen = QLabel()
        row.addWidget(self.last_seen)
        self.preferred_button = QPushButton(_("Use for library transfers"))
        self.preferred_button.clicked.connect(self.set_transfer_client)
        row.addWidget(self.preferred_button)
        layout.addLayout(row)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.currentItemChanged.connect(self.update_scan_button)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tree.setMinimumHeight(80)
        layout.addWidget(self.tree, 1)
        buttons = QHBoxLayout()
        self.read_button = QPushButton(_("Read sources again"))
        self.read_button.clicked.connect(lambda: self.send("sources.read"))
        self.notify_button = QPushButton(_("Send test notification"))
        self.notify_button.clicked.connect(lambda: self.send("notification.show"))
        self.scan_button = QPushButton(_("Test library import"))
        self.scan_button.clicked.connect(self.send_scan)
        buttons.addWidget(self.read_button)
        buttons.addWidget(self.notify_button)
        buttons.addWidget(self.scan_button)
        self.mapping_button = QPushButton(_("Set local source path"))
        self.mapping_button.clicked.connect(self.set_source_mapping)
        buttons.addWidget(self.mapping_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        movie_row=QHBoxLayout()
        self.movie_rules_button=QPushButton(_("Movie filing settings"))
        self.movie_rules_button.clicked.connect(self.movie_rules)
        movie_row.addWidget(self.movie_rules_button)
        self.music_filing_button=QPushButton(_("Music filing settings"))
        self.music_filing_button.clicked.connect(self.music_filing)
        movie_row.addWidget(self.music_filing_button);movie_row.addStretch(1)
        layout.addLayout(movie_row)
        self.result = QLabel()
        self.result.setTextFormat(Qt.TextFormat.PlainText)
        self.result.setWordWrap(True)
        layout.addWidget(self.result)
        outer.addWidget(group, 1)
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.refresh)
        self.load_config()
        self.refresh()

    def load_config(self):
        try:
            raw = load_raw(CONFIG).get("HttpAPI", {})
            cfg = {**DEFAULT_CONFIG, **raw}
            self.enabled.setChecked(cfg["Enabled"] is True)
            self.address.setText(str(cfg["BindAddress"]))
            self.port.setValue(int(cfg["Port"]))
        except Exception:
            self.enabled.setChecked(False)
            self.address.setText(DEFAULT_CONFIG["BindAddress"])
            self.port.setValue(DEFAULT_CONFIG["Port"])
            self.notice.setText(_("Could not load HTTP API settings."))

    def save_config(self):
        cfg = {"Enabled": self.enabled.isChecked(), "BindAddress": self.address.text().strip(),
               "Port": self.port.value()}
        try:
            # Always validate the address, even when disabled.
            validated = parse_config({**cfg, "Enabled": True})
            cfg["BindAddress"] = validated["BindAddress"]
        except ValueError:
            QMessageBox.warning(self, _("Invalid settings"),
                _("Enter 127.0.0.1 or a private LAN IPv4 address."))
            return
        try:
            update_values(CONFIG, {("HttpAPI", key): value for key, value in cfg.items()})
        except Exception as exc:
            QMessageBox.warning(self, _("Save failed"), str(exc))
            return
        self.notice.setText(_("Settings saved. Restart Media-Buddy to apply them."))

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def refresh(self):
        api = self.api_getter()
        self.status.setText(_("Running: {url}").format(url=api.url) if api is not None
                            else _("HTTP API is not running."))
        snapshot = api.state.clients_snapshot() if api is not None else []
        self.clients = {c["client_id"]: c for c in snapshot}
        old = self.client.currentData()
        options = [(c["client_id"], "{} ({})".format(c["name"], c["system"])) for c in snapshot]
        previous = [(self.client.itemData(i), self.client.itemText(i)) for i in range(self.client.count())]
        if options != previous:
            self.client.blockSignals(True)
            self.client.clear()
            for cid, name in options:
                self.client.addItem(name, cid)
            index = self.client.findData(old)
            if index >= 0:
                self.client.setCurrentIndex(index)
            self.client.blockSignals(False)
        if self.pending is not None:
            pending_api, command_id, deadline = self.pending
            response = pending_api.state.result(command_id) if pending_api is api else None
            if response is not None:
                self.pending = None
                if response["ok"]:
                    self.result.setText(_("Command acknowledged successfully."))
                else:
                    self.result.setText(_("Command failed: {error}").format(error=response.get("error") or ""))
            elif pending_api is not api or time.monotonic() >= deadline:
                self.pending = None
                self.result.setText(_("No acknowledgement received."))
        if self.scan_pending is not None:
            pending_api, command_id = self.scan_pending
            op = pending_api.state.operation(command_id) if pending_api is api else None
            if op is None:
                self.scan_pending = None
                self.result.setText(_("Import status unknown; no automatic action."))
            else:
                phase = op["state"]
                label = {
                    "queued": _("Waiting for the library client to accept the import…"),
                    "accepted": _("Import accepted; waiting for scan start…"),
                    "started": _("Library import running…"),
                    "finished": _("The library client reports scan ended. Imported files are not yet verified."),
                    "failed": _("Import request failed."),
                    "unknown": _("Import status unknown; no automatic action."),
                }.get(phase, phase)
                if op.get("detail") and phase in ("failed", "unknown"):
                    label += " (" + op["detail"] + ")"
                self.result.setText(label)
                if phase in ("finished", "failed", "unknown"):
                    self.scan_pending = None
        self.update_selected()

    def update_selected(self, *_signal_args):
        cid = self.client.currentData()
        c = self.clients.get(cid, {})
        seconds = c.get("last_seen_seconds")
        self.last_seen.setText(_("Last contact: {seconds} s ago").format(seconds=int(seconds))
                               if seconds is not None else _("No registered client"))
        key = (cid, c.get("libraries"), c.get("sources"))
        if self.last_tree != key:
            self.last_tree = key
            self.tree.clear()
            for lid, lib in c.get("libraries", {}).items():
                media = lib.get("media_type")
                name = ({"video": _("Video"), "music": _("Music"), "pictures": _("Photos")}
                        .get(media, lib["name"]))
                sources = c.get("sources", {}).get(lid)
                label = name + " (" + (str(len(sources)) if sources is not None else "…") + ")"
                library = QTreeWidgetItem([label])
                self.tree.addTopLevelItem(library)
                for sid, source in (sources or {}).items():
                    node = QTreeWidgetItem([source["name"]])
                    node.setToolTip(0, source["name"])
                    library.addChild(node)
                    if len(source["paths"]) == 1:
                        node.setData(0, Qt.ItemDataRole.UserRole, (lid, sid, 0))
                    for index, path in enumerate(source["paths"]):
                        p = QTreeWidgetItem([path])
                        p.setToolTip(0, path)
                        p.setData(0, Qt.ItemDataRole.UserRole, (lid, sid, index))
                        node.addChild(p)
                library.setExpanded(True)
                for i in range(library.childCount()):
                    library.child(i).setExpanded(True)
        caps = c.get("capabilities", [])
        online = seconds is not None and seconds < 20
        self.read_button.setEnabled(online and self.pending is None and self.scan_pending is None and "sources.read" in caps)
        self.notify_button.setEnabled(online and self.pending is None and self.scan_pending is None and "notification.show" in caps)
        self.movie_rules_button.setEnabled(online and "movie_transfer_v1" in c.get("features",[]))
        self.music_filing_button.setEnabled(online and "music_transfer_v1" in c.get("features",[]))

        self.preferred_button.setEnabled(online and {"series_batch_v1","native_scan_path_v1"} <= set(c.get("features",[])) and
            QSettings("BuddyTools","Media-Buddy-V2").value("integration/transfer_client","") != cid)
        self.update_scan_button()

    def movie_rules(self):
        from movie_library_dialog import MovieRulesDialog
        client=self.clients.get(self.client.currentData())
        if not client:return
        try:MovieRulesDialog(client,self).exec()
        except (OSError,ValueError) as exc:QMessageBox.warning(self,_("Movie filing settings"),str(exc))

    def music_filing(self):
        from music_library_dialog import MusicFilingDialog
        client=self.clients.get(self.client.currentData())
        if not client:return
        try:MusicFilingDialog(client,self).exec()
        except (OSError,ValueError) as exc:QMessageBox.warning(self,_("Music filing settings"),str(exc))

    def set_transfer_client(self):
        cid=self.client.currentData()
        if cid and {"series_batch_v1","native_scan_path_v1"} <= set(self.clients.get(cid,{}).get("features",[])):
            QSettings("BuddyTools","Media-Buddy-V2").setValue("integration/transfer_client",cid)
            self.result.setText(_("Library transfer client saved."))
            self.update_selected()

    def set_source_mapping(self):
        selected=self.selected_scan_target()
        cid=self.client.currentData()
        if not cid or selected is None:return
        from series_library_dialog import mapping_key
        from series_library_transfer import Target, local_series_path
        from series_library_dialog import local_root
        lid,sid,index,path=selected
        target=Target(lid,sid,index,path,"",(),True)
        value,ok=QInputDialog.getText(self,_("Set local source path"),
            _("Local path to media source")+"\n"+path,text=local_root(cid,target))
        if not ok:return
        value=value.strip()
        if value:
            try:local_series_path(value,target)
            except ValueError as exc:
                self.result.setText(str(exc));return
        cfg=QSettings("BuddyTools","Media-Buddy-V2")
        if value:cfg.setValue(mapping_key(cid,target),value)
        else:cfg.remove(mapping_key(cid,target))
        self.result.setText(_("Local media source path saved."))

    def selected_scan_target(self):
        item = self.tree.currentItem()
        data = item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None
        if not isinstance(data, (tuple, list)) or len(data) != 3:
            return None
        lid, sid, index = data
        client = self.clients.get(self.client.currentData(), {})
        media = client.get("libraries", {}).get(lid, {}).get("media_type")
        source = client.get("sources", {}).get(lid, {}).get(sid)
        if media not in ("video", "music") or source is None or not 0 <= index < len(source["paths"]):
            return None
        return lid, sid, index, source["paths"][index]

    def update_scan_button(self, *_signal_args):
        if not hasattr(self, "scan_button"):
            return
        c = self.clients.get(self.client.currentData(), {})
        self.mapping_button.setEnabled(self.selected_scan_target() is not None and "series_batch_v1" in c.get("features",[]))
        self.scan_button.setEnabled(
            c.get("last_seen_seconds", 999999) < 20 and
            "library.scan" in c.get("capabilities", []) and
            self.pending is None and self.scan_pending is None and
            self.selected_scan_target() is not None)

    def send_scan(self):
        api = self.api_getter()
        target = self.selected_scan_target()
        if api is None or target is None or self.pending is not None or self.scan_pending is not None:
            return
        lid, sid, index, path = target
        cid = self.client.currentData()
        relative = None
        client = self.clients.get(cid, {})
        if "native_scan_path_v1" in client.get("features", []):
            value, ok = QInputDialog.getText(self, _("Test library import"),
                _("Subfolder relative to the selected source (empty = entire source):") + "\n" + path)
            if not ok:
                return
            if value.strip():
                from library_paths import component
                try:
                    relative = [component(p) for p in value.strip().replace("\\", "/").split("/")]
                    if len(relative) > 32:
                        raise ValueError()
                except ValueError:
                    self.result.setText(_("Invalid scan subdirectory."))
                    return
        from library_paths import scan_native
        try:
            scan_path = scan_native(path, relative or ())
        except ValueError:
            self.result.setText(_("Invalid scan subdirectory."))
            return
        dialog = QMessageBox(self)
        dialog.setWindowTitle(_("Test library import"))
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(_("Start a database import for this source path?") + "\n\n" + scan_path)
        dialog.setInformativeText(_("Make sure the source is online. No files are moved or deleted."))
        dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        dialog.setDefaultButton(QMessageBox.StandardButton.No)
        if dialog.exec() != QMessageBox.StandardButton.Yes:
            return
        # The confirmation dialog runs an event loop; revalidate after it closes.
        if self.api_getter() is not api or self.client.currentData() != cid or self.selected_scan_target() != target:
            return
        try:
            cmd_id = api.state.queue_scan(cid, lid, sid, index, relative_path=relative)
        except Exception as exc:
            self.result.setText(_("Command failed: {error}").format(error=str(exc)))
            return
        self.scan_pending = (api, cmd_id)
        self.refresh()

    def send(self, command):
        api = self.api_getter()
        if api is None or self.pending is not None or self.scan_pending is not None:
            return
        args = ({"title": "Media-Buddy", "message": _("Test message from Media-Buddy"),
                 "duration_ms": 5000} if command == "notification.show" else {})
        try:
            command_id = api.state.queue_command(self.client.currentData(), command,
                                                 arguments=args, ttl=30)
        except Exception as exc:
            self.result.setText(_("Command failed: {error}").format(error=str(exc)))
            return
        self.pending = (api, command_id, time.monotonic() + 31)
        self.result.setText(_("Waiting for acknowledgement…"))
        self.update_selected()
