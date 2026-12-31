from app_paths import DATA_ROOT
from photo_formats import is_raw
from pathlib import Path
from PySide6.QtWidgets import (QLineEdit, QFileDialog, QLabel, QComboBox, QCheckBox,
                               QSpinBox, QDoubleSpinBox, QSlider, QPushButton, QGridLayout, QVBoxLayout, QHBoxLayout, QMessageBox, QWidget, QSizePolicy)
from PySide6.QtCore import QThread, Signal, Qt
from standard_entry_page import SingleFolderEntryPage
from gui_i18n import _
from photo_scan import scan, RAW_EXT
from configuration_store import effective, update_values

from photo_adjustments import CONTROLS, enabled, values as adjustment_values

CONFIG = (DATA_ROOT / 'Media-Buddy.json')

class ScanThread(QThread):
    result = Signal(object)
    def __init__(self, root, parent):
        super().__init__(parent)
        self.root = root
    def run(self):
        try:
            self.result.emit(scan(self.root))
        except Exception as exc:
            self.result.emit(([], [], [str(exc)]))

class PhotoEntryPage(SingleFolderEntryPage):
    def __init__(self):
        field = QLineEdit()
        super().__init__(_('Photo processing'), _('Root folder'), field, self.browse, self.analyze, self.save)
        self.options_layout.setSpacing(5)
        self.folder = field
        self.summary = QLabel(_('Original files remain unchanged.'))
        self.summary.setWordWrap(True)
        self.add_option_widget(self.summary)
        cfg = effective(CONFIG).get('PhotoWizard', {})
        self.folder.setText(str(cfg.get('Folder', '')))
        self.mode = QComboBox()
        for code, label in [('positive', _('Normal photos (positives)')), ('bw', _('Black and white negatives')), ('color', _('Color negatives')), ('slide', _('Slides'))]:
            self.mode.addItem(label, code)
        self.mode.setCurrentIndex(max(0, self.mode.findData(cfg.get('Mode', 'positive'))))
        processing = self.add_group(_('Processing type'))
        processing.addWidget(self.mode)
        self.adjustments = {}
        controls = QGridLayout()
        labels = [_('Exposure'), _('Saturation'), _('Gradation'), _('Color temperature'), _('Optimization strength'), _('Tint')]
        initial = adjustment_values(cfg)
        for i, (key, low, high, default) in enumerate(CONTROLS):
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(low, high); slider.setValue(initial[key]); slider.setSingleStep(1)
            label = QLabel(labels[i]); number = QLabel()
            def display(v, n=number, k=key):
                n.setText(f'{v} %' if k=='Strength' else (f'{v/100:+.2f} EV' if k=='Exposure' else f'{v:+d}'))
            slider.valueChanged.connect(display); display(slider.value())
            row, column = divmod(i, 2)
            controls.addWidget(label,row,column*3)
            controls.addWidget(slider,row,column*3+1)
            controls.addWidget(number,row,column*3+2)
            controls.setColumnStretch(column*3+1,1)
            self.adjustments[key]=(slider,label,number)
        processing.addLayout(controls)
        reset=QPushButton(_('Reset image adjustments'))
        reset.clicked.connect(self.reset_adjustments)
        buttons=QHBoxLayout()
        reference=QPushButton(_('Adjust reference photo'))
        reference.clicked.connect(self.reference_photo)
        buttons.addWidget(reference,1); buttons.addWidget(reset,1)
        processing.addLayout(buttons)
        self.flags = {}
        def flag(layout, key, label, default):
            box = QCheckBox(label)
            box.setChecked(bool(cfg.get(key, default)))
            layout.addWidget(box)
            self.flags[key] = box
        group = self.add_group(_('Image processing and output variants'))
        columns = QGridLayout()
        columns.setHorizontalSpacing(12)
        columns.setVerticalSpacing(3)
        group.addLayout(columns)
        items = [
            [('Optimize',_('Automatic image optimization'),True),('Orientation',_('Automatic orientation'),True),('Lens',_('Lens correction'),True)],
            [('SensorDust',_('Remove sensor dust'),True),('Dust',_('Automatic dust removal'),True),('Crop',_('Frame detection and cropping'),True),('Technical',_('Technical processing only'),False)],
            [('Color',_('Color'),True),('BW',_('Black and white'),False),('Sepia',_('Sepia'),False)],
        ]
        for index, entries in enumerate(items):
            container = QWidget()
            container.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            column = QVBoxLayout(container)
            column.setContentsMargins(0,0,0,0)
            column.setSpacing(3)
            for key,label,default in entries:
                flag(column,key,label,default)
            column.addStretch(1)
            columns.addWidget(container,0,index)
            columns.setColumnStretch(index,1)
        group = self.add_group(_('Output sizes and formats'))
        flag(group,'Master',_('Master image – full resolution, JXL, 16 bit'),True)
        self.distance = QDoubleSpinBox(); self.distance.setRange(0,15); self.distance.setDecimals(2); self.distance.setSingleStep(.1); self.distance.setValue(float(cfg.get('Distance',.8)))
        grid = QGridLayout(); grid.addWidget(QLabel(_('JXL distance')),0,0); grid.addWidget(self.distance,0,1)
        grid.addWidget(QLabel(_('Maximum width')),1,1); grid.addWidget(QLabel(_('Maximum height')),1,2)
        self.sizes = []
        sizes = cfg.get('Sizes', [[3840,2160],[1024,768],[0,0],[0,0]])
        for i in range(4):
            grid.addWidget(QLabel(_('JPEG size {number}').format(number=i+1)),i+2,0)
            pair=[]
            for j in range(2):
                spin=QSpinBox(); spin.setRange(0,65535); spin.setValue(int(sizes[i][j]) if i<len(sizes) else 0); grid.addWidget(spin,i+2,j+1); pair.append(spin)
            self.sizes.append(pair)
        group.addLayout(grid)
        group.addWidget(QLabel(_('Both dimensions must be positive, or both zero to disable the output.')))
        flag(group,'Upscale',_('Upscale smaller images'),False)
        self.thread = None
        self.mode.currentIndexChanged.connect(self.mode_defaults)
        if 'SensorDust' not in cfg: self.mode_defaults()
        self.flags['Master'].toggled.connect(self.refresh)
        self.flags['Technical'].toggled.connect(self.refresh)
        self.flags['Optimize'].toggled.connect(self.refresh)
        self.refresh()
    def mode_defaults(self,*args):
        self.flags['SensorDust'].setChecked(True)
        self.flags['Dust'].setChecked(self.mode.currentData()!='positive')
        self.refresh()
    def refresh(self,*args):
        self.distance.setEnabled(self.flags['Master'].isChecked())
        self.flags['Crop'].setEnabled(self.mode.currentData()!='positive')
        self.flags['Optimize'].setEnabled(not self.flags['Technical'].isChecked())
        state={'Mode':self.mode.currentData(),'Technical':self.flags['Technical'].isChecked(),'Optimize':self.flags['Optimize'].isChecked()}
        for key, widgets in self.adjustments.items():
            for widget in widgets: widget.setEnabled(enabled(key,state))
    def reset_adjustments(self):
        for key, low, high, default in CONTROLS: self.adjustments[key][0].setValue(default)
    def adjustment_settings(self):
        return {key: widgets[0].value() for key,widgets in self.adjustments.items()}
    def reference_photo(self):
        path=self.folder.text().strip()
        if not path or not Path(path).is_dir():
            self.summary.setText(_('Select a valid folder.'))
            QMessageBox.warning(self, _('Adjust reference photo'), _('Select a valid folder.')); return
        try:
            from photo_reference import ReferenceDialog
            cfg={k:v.isChecked() for k,v in self.flags.items()}
            cfg.update(Folder=path,Mode=self.mode.currentData())
            cfg.update(self.adjustment_settings())
            dialog=ReferenceDialog(cfg,self)
            if dialog.exec():
                for k,v in dialog.settings().items(): self.adjustments[k][0].setValue(v)
        except Exception as exc:
            import traceback
            traceback.print_exc()
            QMessageBox.critical(self, _('Adjust reference photo'), str(exc))
    def browse(self):
        path = QFileDialog.getExistingDirectory(self, _('Root folder'), self.folder.text())
        if path: self.folder.setText(path)
    def save(self, silent=False):
        sizes=[[a.value(),b.value()] for a,b in self.sizes]
        if any(bool(a)!=bool(b) for a,b in sizes):
            self.summary.setText(_('Both dimensions must be positive, or both zero to disable the output.')); return False
        if not (self.flags['Master'].isChecked() or (any(self.flags[k].isChecked() for k in ('Color','BW','Sepia')) and any(a and b for a,b in sizes))):
            self.summary.setText(_('Select at least one output variant and format.')); return False
        values={k:v.isChecked() for k,v in self.flags.items()}
        values.update(Folder=self.folder.text(),Mode=self.mode.currentData(),Distance=self.distance.value(),Sizes=sizes)
        values.update(self.adjustment_settings())
        try: update_values(CONFIG,{('PhotoWizard',k):v for k,v in values.items()})
        except Exception as exc:
            self.summary.setText(_('Cannot save settings: {error}').format(error=exc)); return False
        if not silent: self.summary.setText(_('Settings saved'))
        return True
    def analyze(self):
        if self.thread is not None and self.thread.isRunning(): return
        path=self.folder.text().strip()
        if not path or not Path(path).is_dir():
            self.summary.setText(_('Select a valid folder.')); return
        if not self.save(True): return
        from photo_run_page import PhotoRunPage
        cfg={k:v.isChecked() for k,v in self.flags.items()}
        cfg.update(Folder=path,Mode=self.mode.currentData(),Distance=self.distance.value(),Sizes=[[a.value(),b.value()] for a,b in self.sizes])
        cfg.update(self.adjustment_settings())
        self.setup_widgets=[self.main_layout.itemAt(i).widget() for i in range(self.main_layout.count())]
        for widget in self.setup_widgets: widget.hide()
        self.run_page=PhotoRunPage(self,cfg); self.main_layout.addWidget(self.run_page)
        from wizard_page import WizardPage
        WizardPage._set_navigation_locked(self,True)
    def restore_setup(self):
        self.run_page.deleteLater(); self.run_page=None
        for widget in self.setup_widgets: widget.show()
        from wizard_page import WizardPage
        if not getattr(self,"_global_controller",None): WizardPage._set_navigation_locked(self,False)
    def finished(self):
        self.start_button.setEnabled(True); self.folder.setEnabled(True)
        self.thread.deleteLater(); self.thread=None
    def show_result(self,result):
        photos,skipped,errors=result
        self.summary.setText(_('Photos: {photos} | RAW/JPEG pairs: {pairs} | RAW photos: {raw} | Files: {files} | Excluded folders: {excluded} | Warnings: {warnings}').format(photos=len(photos),pairs=sum(bool(p.companions) for p in photos),raw=sum(is_raw(p.source) for p in photos),files=sum(1+len(p.companions) for p in photos),excluded=len(skipped),warnings=len(errors)))
