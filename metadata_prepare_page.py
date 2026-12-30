from pathlib import Path
from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (QLineEdit,QFileDialog,QGroupBox,QGridLayout,QLabel,QComboBox,QSpinBox,QCheckBox,QMessageBox)
from standard_entry_page import SingleFolderEntryPage
from gui_i18n import _
from metadata_prepare import prepare
from activity_log import event

class MetadataPreparePage(SingleFolderEntryPage):
    def __init__(self):
        self.prefs=QSettings('BuddyTools','Media-Buddy-V2')
        folder=QLineEdit(str(self.prefs.value('prepare/folder','')))
        super().__init__(_('Prepare metadata'),_('Target folder'),folder,self.browse,self.start)
        self.folder=folder
        group=QGroupBox(_('General metadata')); grid=QGridLayout(group)
        self.kind=QComboBox(); self.kind.addItem(_('Movie'),'movie'); self.kind.addItem(_('TV series'),'series')
        self.kind.setCurrentIndex(int(self.prefs.value('prepare/kind',0)))
        self.title=QLineEdit(); self.year=QLineEdit(); self.year.setMaxLength(4)
        self.date=QLineEdit(); self.date.setPlaceholderText('YYYY-MM-DD')
        self.idtype=QComboBox(); self.idtype.setEditable(True); self.idtype.addItems(['TMDB','IMDb','TVDB']); self.idtype.setCurrentText(str(self.prefs.value('prepare/idtype','TMDB')))
        self.idvalue=QLineEdit()
        for row,(label,widget) in enumerate([(_('Media type'),self.kind),(_('Title'),self.title),(_('Year'),self.year),(_('Release date (optional)'),self.date),(_('ID type'),self.idtype),(_('ID value'),self.idvalue)]):
            grid.addWidget(QLabel(label),row,0); grid.addWidget(widget,row,1)
        self.stubs=QCheckBox(_('Create stub files')); self.stubs.setChecked(str(self.prefs.value('prepare/stubs','true')).lower()=='true'); grid.addWidget(self.stubs,7,1)
        self.add_option_widget(group)
        self.series=QGroupBox(_('Seasons and episodes')); g=QGridLayout(self.series)
        g.addWidget(QLabel(_('From')),0,1); g.addWidget(QLabel(_('To')),0,2)
        self.ranges=[]
        for row,label in enumerate([_('Season'),_('Episode')],1):
            g.addWidget(QLabel(label),row,0)
            for col in (1,2):
                w=QSpinBox(); w.setRange(0,9999); i=len(self.ranges); w.setValue(int(self.prefs.value(f'prepare/range{i}',[1,1,1,20][i]))); g.addWidget(w,row,col); self.ranges.append(w)
        self.add_option_widget(self.series)
        self.kind.currentIndexChanged.connect(self.update_kind); self.update_kind()
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    def update_kind(self): self.series.setVisible(self.kind.currentData()=='series')
    def browse(self):
        path=QFileDialog.getExistingDirectory(self,_('Target folder'),self.folder.text())
        if path: self.folder.setText(path)
    def start(self):
        for key,value in [('folder',self.folder.text()),('kind',self.kind.currentIndex()),('idtype',self.idtype.currentText()),('stubs',self.stubs.isChecked())]: self.prefs.setValue('prepare/'+key,value)
        for i,w in enumerate(self.ranges): self.prefs.setValue(f'prepare/range{i}',w.value())
        try:
            if not self.folder.text().strip(): raise ValueError(_('Select a target folder'))
            created,skipped,errors=prepare(self.folder.text(),self.kind.currentData(),self.title.text(),self.year.text().strip(),self.date.text().strip(),self.idtype.currentText(),self.idvalue.text(),tuple(w.value() for w in self.ranges),_('Episode'),self.stubs.isChecked())
        except Exception as exc:
            QMessageBox.warning(self,_('Prepare metadata'),_(str(exc))); return
        msg=_('Created: {created} | Skipped: {skipped} | Errors: {errors}').format(created=created,skipped=skipped,errors=len(errors))
        self.window().set_work_status('phase',msg); event(f'Metadata preparation: created={created}; skipped={skipped}; errors={len(errors)}')
        if errors: QMessageBox.warning(self,_('Prepare metadata'),msg+'\n'+'\n'.join(errors[:10]))
