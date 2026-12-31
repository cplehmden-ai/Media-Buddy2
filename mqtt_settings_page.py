"""MQTT settings + diagnostics; all network/keyring work off the Qt thread."""
from app_paths import DATA_ROOT
from pathlib import Path
import queue
import threading

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QCheckBox, QFileDialog, QFormLayout, QGroupBox, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QSpinBox,
    QVBoxLayout, QWidget)

from gui_i18n import _
from mqtt_configuration import (DEFAULT_CONFIG, MQTTConfigError,
    MQTTDependencyError, MQTTCredentialError, parse_config, read_config,
    save_config, test_password, auth_identity)
from mqtt_discovery import base_topic
from mqtt_service import test_connection

CONFIG = DATA_ROOT / 'Media-Buddy.json'


def status_text(code):
    messages = {
        'starting': _('Starting MQTT service.'),
        'connecting': _('Connecting to MQTT broker.'),
        'connected': _('Connected to MQTT broker.'),
        'reconnecting': _('MQTT connection lost. Reconnecting.'),
        'stopped': _('MQTT service stopped.'),
        'connection_error': _('MQTT connection failed. Check address, port and network.'),
        'connection_rejected': _('MQTT broker rejected the connection. Check credentials and permissions.'),
        'connection_timeout': _('MQTT connection test timed out.'),
        'publish_error': _('MQTT publication failed.'),
        'paho_missing': _('Install the Python package paho-mqtt (version 2.x) to use MQTT.'),
        'keyring_missing': _('Install the Python package keyring to store MQTT credentials securely.'),
        'credential_read': _('Could not read the MQTT password from the operating system credential store.'),
        'credential_write': _('Could not save the MQTT password in the operating system credential store.'),
        'credential_backend': _('No supported operating system credential store is available. Unlock or configure your system keyring.'),
        'credential_remove': _('Settings saved, but the previous password could not be removed from the credential store.'),
        'invalid_config': _('Invalid MQTT settings.'),
        'invalid_name': _('Enter a device name.'),
        'invalid_host': _('Enter a broker host name or IP address, without a URL prefix.'),
        'invalid_port': _('Enter a valid MQTT port.'),
        'invalid_interval': _('Enter an MQTT interval between 5 and 3600 seconds.'),
        'invalid_prefix': _('Invalid MQTT discovery prefix.'),
        'invalid_auth': _('Enter a username for password authentication. Do not select password removal and enter a new password at the same time.'),
        'auth_changed': _('Connection details changed. Enter the password again or remove the saved password explicitly.'),
        'tls_error': _('Could not configure MQTT TLS. Check the CA certificate file.'),
        'config_write': _('Could not save MQTT settings.'),
        'not_running': _('MQTT service is not running.'),
        'disabled': _('MQTT is disabled.'),
        'config_read': _('Could not load MQTT settings.'),
    }
    return messages.get(code, _('MQTT operation failed.'))


class MQTTSettingsPage(QWidget):
    def __init__(self, service_getter, parent=None):
        super().__init__(parent)
        self.service_getter = service_getter
        self._results = queue.Queue()
        self._busy = False
        self._saved = dict(DEFAULT_CONFIG)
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
        group = QGroupBox(_('MQTT settings'))
        self.form_group = group
        form = QFormLayout(group)
        self.enabled = QCheckBox(_('Enable MQTT'))
        self.name = QLineEdit();self.name.setMaxLength(100)
        self.host = QLineEdit();self.host.setMaxLength(253)
        self.port = QSpinBox();self.port.setRange(1,65535)
        hostrow = QHBoxLayout();hostrow.addWidget(self.host,1);hostrow.addWidget(QLabel(_('Port')));hostrow.addWidget(self.port)
        self.username = QLineEdit();self.username.setMaxLength(256)
        self.password = QLineEdit();self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.remove_password = QCheckBox(_('Remove saved MQTT password'))
        self.remove_password.toggled.connect(lambda checked:self.password.setEnabled(not checked))
        self.tls = QCheckBox(_('Use TLS'))
        self.tls_note = QLabel(_('Without TLS, MQTT credentials are transmitted unencrypted. Use a trusted local network.'))
        self.tls_note.setWordWrap(True)
        self.ca = QLineEdit();self.ca.setPlaceholderText(_('System CA certificates'))
        self.ca_button = QPushButton(_('Browse …'));self.ca_button.clicked.connect(self.browse_ca)
        ca_row = QHBoxLayout();ca_row.addWidget(self.ca,1);ca_row.addWidget(self.ca_button)
        self.tls.toggled.connect(self.ca.setEnabled);self.tls.toggled.connect(self.ca_button.setEnabled)
        self.tls.toggled.connect(lambda _:self.update_tls_note())
        self.username.textChanged.connect(lambda _:self.update_tls_note())
        self.discovery = QCheckBox(_('Enable Home Assistant discovery'))
        self.discovery_prefix = QLineEdit();self.discovery_prefix.setMaxLength(128)
        self.discovery.toggled.connect(self.discovery_prefix.setEnabled)
        self.interval = QSpinBox();self.interval.setRange(5,3600);self.interval.setSuffix(' s')
        form.addRow(self.enabled)
        form.addRow(_('Device name'),self.name)
        form.addRow(_('MQTT broker'),hostrow)
        form.addRow(_('Username'),self.username)
        form.addRow(_('Password'),self.password)
        form.addRow('',self.remove_password)
        form.addRow(self.tls)
        form.addRow(self.tls_note)
        form.addRow(_('Custom CA certificate'),ca_row)
        form.addRow(self.discovery)
        form.addRow(_('Discovery prefix'),self.discovery_prefix)
        form.addRow(_('Update interval'),self.interval)
        layout.addWidget(group)
        status = QGroupBox(_('MQTT diagnostics'))
        status_layout = QVBoxLayout(status)
        self.status = QLabel();self.status.setWordWrap(True);self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.topic = QLabel();self.topic.setWordWrap(True);self.topic.setTextFormat(Qt.TextFormat.PlainText)
        self.topic.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        status_layout.addWidget(self.status);status_layout.addWidget(self.topic)
        buttons = QHBoxLayout()
        self.test_button = QPushButton(_('Test MQTT connection'));self.test_button.clicked.connect(self.test)
        self.save_button = QPushButton(_('Save settings'));self.save_button.clicked.connect(self.save)
        buttons.addWidget(self.test_button);buttons.addWidget(self.save_button);buttons.addStretch(1)
        status_layout.addLayout(buttons)
        self.notice = QLabel(_('Changes take effect after restarting Media-Buddy.'))
        self.notice.setWordWrap(True);self.notice.setTextFormat(Qt.TextFormat.PlainText)
        status_layout.addWidget(self.notice)
        layout.addWidget(status);layout.addStretch(1)
        self.timer = QTimer(self);self.timer.setInterval(250);self.timer.timeout.connect(self.refresh)
        self.load()
        self.refresh()

    def browse_ca(self):
        value,_filter=QFileDialog.getOpenFileName(self,_('Select CA certificate'),self.ca.text(),
                                                _('CA certificates (*.pem *.crt *.cer);;All files (*)'))
        if value:self.ca.setText(value)

    def load(self):
        try:cfg = read_config(CONFIG)
        except Exception:
            cfg = dict(DEFAULT_CONFIG)
            self.notice.setText(status_text('config_read'))
        self.apply(cfg)

    def apply(self,cfg):
        self._saved = dict(cfg)
        self.enabled.setChecked(cfg['Enabled']);self.name.setText(cfg['DeviceName'])
        self.host.setText(cfg['Host']);self.port.setValue(cfg['Port']);self.username.setText(cfg['Username'])
        self.password.clear();self.remove_password.setChecked(False)
        self.remove_password.setEnabled(bool(cfg['CredentialId']))
        self.password.setPlaceholderText(_('Stored securely; leave empty to keep it.') if cfg['CredentialId'] else '')
        self.tls.setChecked(cfg['TLS']);self.ca.setText(cfg['CAFile'])
        self.ca.setEnabled(cfg['TLS']);self.ca_button.setEnabled(cfg['TLS'])
        self.discovery.setChecked(cfg['Discovery']);self.discovery_prefix.setText(cfg['DiscoveryPrefix'])
        self.discovery_prefix.setEnabled(cfg['Discovery']);self.interval.setValue(cfg['Interval'])
        self.update_tls_note()

    def update_tls_note(self):
        self.tls_note.setVisible(bool(self.username.text()) and not self.tls.isChecked())

    def values(self):
        return parse_config({**self._saved, 'CredentialId':'', 'Enabled':self.enabled.isChecked(),
            'DeviceName':self.name.text(),'Host':self.host.text(),'Port':self.port.value(),
            'Username':self.username.text(),'TLS':self.tls.isChecked(),'CAFile':self.ca.text(),
            'Discovery':self.discovery.isChecked(),'DiscoveryPrefix':self.discovery_prefix.text(),
            'Interval':self.interval.value()})

    def begin(self,operation):
        if self._busy:return
        try:
            values=self.values();entered=self.password.text();remove=self.remove_password.isChecked()
            if entered and (remove or not values['Username']):raise MQTTConfigError('invalid_auth')
            if (self._saved['CredentialId'] and auth_identity(values)!=auth_identity(self._saved)
                    and not entered and not remove):raise MQTTConfigError('auth_changed')
        except MQTTConfigError as exc:
            self.notice.setText(status_text(str(exc)));return
        self._busy=True
        self.form_group.setEnabled(False)
        self.test_button.setEnabled(False);self.save_button.setEnabled(False)
        self.notice.setText(_('Testing MQTT connection…') if operation=='test' else _('Saving MQTT settings…'))
        results=self._results
        # All input is captured on the GUI thread. The worker never touches a
        # QWidget, and closing the application cannot destroy a running QThread.
        def work():
            try:
                if operation=='save':
                    result=save_config(CONFIG,values,entered,remove)
                else:
                    secret=test_password(values,read_config(CONFIG),entered,remove)
                    result=test_connection(values,secret)
                results.put((operation,result,None))
            except (MQTTConfigError,MQTTDependencyError,MQTTCredentialError) as exc:
                results.put((operation,None,str(exc)))
            except Exception:
                results.put((operation,None,'config_read' if operation=='test' else 'config_write'))
        threading.Thread(target=work,daemon=True,name='MediaBuddy-MQTT-settings').start()

    def test(self):self.begin('test')
    def save(self):self.begin('save')

    def refresh(self):
        runtime=self.service_getter()
        self.status.setText(status_text(runtime.status if runtime is not None else
                                        ('not_running' if self._saved['Enabled'] else 'disabled')))
        topic=runtime.prefix if runtime is not None else (base_topic(self._saved) if self._saved['DeviceId'] else '')
        self.topic.setText(_('MQTT topic: {topic}').format(topic=topic) if topic else '')
        try:operation,result,error=self._results.get_nowait()
        except queue.Empty:return
        self._busy=False;self.test_button.setEnabled(True);self.save_button.setEnabled(True)
        self.form_group.setEnabled(True)
        if error:
            if error=='credential_remove':
                try:self.apply(read_config(CONFIG))
                except Exception:pass
            self.notice.setText(status_text(error))
        elif operation=='save':
            self.apply(result)
            self.notice.setText(_('Settings saved. Restart Media-Buddy to apply them.'))
        elif result=='connected':
            self.notice.setText(_('MQTT connection test successful. No test messages were published.'))
        else:
            self.notice.setText(status_text(result))

    def showEvent(self,event):
        super().showEvent(event);self.refresh();self.timer.start()
    def hideEvent(self,event):
        self.timer.stop();super().hideEvent(event)
