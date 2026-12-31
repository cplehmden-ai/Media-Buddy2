from app_paths import DATA_ROOT
from pathlib import Path
from datetime import datetime
from PySide6.QtCore import QSettings,QThread,Signal,Qt
from PySide6.QtWidgets import (QLineEdit,QFileDialog,QGroupBox,QVBoxLayout,QHBoxLayout,QRadioButton,QMessageBox,QPushButton,QTreeWidget,QTreeWidgetItem,QLabel,QAbstractItemView,QHeaderView,QSizePolicy,QButtonGroup)
from standard_entry_page import SingleFolderEntryPage
from gui_i18n import _
from activity_log import event
from check_orphaned_nfo import scan,delete_selected,extensions

class Worker(QThread):
    result=Signal(object,str,str)
    def __init__(self,root,items=None,parent=None):
        super().__init__(parent); self.root=root; self.items=items
    def run(self):
        log=DATA_ROOT / 'Log'/f'orphan_nfo_{datetime.now():%Y-%m-%d_%H-%M-%S_%f}.log'
        try:
            log.parent.mkdir(exist_ok=True)
            with log.open('x',encoding='utf-8') as out:
                def report(msg): out.write(str(msg)+'\n')
                report(f'Start: {self.root}')
                if self.items is None:
                    result=scan(self.root,extensions(),report)
                    for c in result: report(f'{c.kind}: {c.path}')
                else: result=delete_selected(self.items,extensions(),report)
                report(f'End: {datetime.now()}')
            self.result.emit(result,str(log),'')
        except Exception as exc: self.result.emit(None,str(log),str(exc))

class OrphanNfoPage(SingleFolderEntryPage):
    def __init__(self):
        self.prefs=QSettings('BuddyTools','Media-Buddy-V2')
        field=QLineEdit(str(self.prefs.value('orphan_nfo/folder','')))
        super().__init__(_('Find orphaned NFO files'),_('Source folder'),field,self.browse,self.start, postprocess_layout=True)
        self.folder=field; self._running=False; self.items=[]; self.rows=[]
        self.main_layout.removeWidget(self.scroll); self.scroll.hide()
        for i in range(self.main_layout.count()):
            w=self.main_layout.itemAt(i).widget()
            if w is not None: w.setSizePolicy(QSizePolicy.Policy.Preferred,QSizePolicy.Policy.Fixed)
        self.empty_space=QLabel(); self.main_layout.addWidget(self.empty_space,1)
        self.results=QGroupBox(_('Scan results')); self.main_layout.addWidget(self.results,1); self.results.hide(); self.empty_space.show()
        layout=QVBoxLayout(self.results); modes=QHBoxLayout(); layout.addLayout(modes)
        self.none=QRadioButton(_('Keep both multi-episode formats')); self.old=QRadioButton(_('Delete old multi-NFOs')); self.new=QRadioButton(_('Delete new multi-NFOs'))
        self.mode_group=QButtonGroup(self); self.mode_group.setExclusive(True)
        for b in (self.none,self.old,self.new):
            modes.addWidget(b); self.mode_group.addButton(b)
        self.mode_group.buttonClicked.connect(self.mode_changed)
        self.none.setChecked(True)
        self.tree=QTreeWidget(); self.tree.setColumnCount(2); self.tree.setHeaderLabels([_('File'),_('Reason')]); self.tree.setRootIsDecorated(False); self.tree.setUniformRowHeights(True); self.tree.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Expanding); self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tree.header().setSectionResizeMode(0,QHeaderView.ResizeMode.Stretch); self.tree.header().setSectionResizeMode(1,QHeaderView.ResizeMode.ResizeToContents); self.tree.setTextElideMode(Qt.TextElideMode.ElideMiddle); layout.addWidget(self.tree,1)
        self.tree.itemChanged.connect(self.count)
        bar=QHBoxLayout(); layout.addLayout(bar)
        self.all=QPushButton(_('Select all eligible')); self.clear=QPushButton(_('Clear selection')); self.total=QLabel(); self.remove=QPushButton(_('Delete selected NFO files'))
        for w in (self.all,self.clear,self.total): bar.addWidget(w)
        bar.addStretch(); bar.addWidget(self.remove)
        self.folder.textChanged.connect(self.hide_results)
        self.all.clicked.connect(lambda:self.select_all(True)); self.clear.clicked.connect(lambda:self.select_all(False)); self.remove.clicked.connect(self.delete)
    def hide_results(self):
        self.results.hide(); self.empty_space.show()
    def browse(self):
        if self._running:return
        p=QFileDialog.getExistingDirectory(self,_('Source folder'),self.folder.text())
        if p:self.folder.setText(p)
    def start(self):
        if self._running:return
        root=Path(self.folder.text()).expanduser().absolute()
        if not self.folder.text().strip() or not root.is_dir(): QMessageBox.warning(self,_('Find orphaned NFO files'),_('Select a valid source folder'));return
        self.root=root; self.prefs.setValue('orphan_nfo/folder',str(root)); self.results.hide(); self.empty_space.show(); self.launch(None)
    def launch(self,items):
        self.host=self.window(); self._running=True; self.start_button.setEnabled(False); self.folder.setEnabled(False); self.results.setEnabled(False)
        self.host.set_work_status('phase',_('Scanning NFO files …') if items is None else _('Deleting selected NFO files …'))
        self.worker=Worker(self.root,items,self); self.worker.result.connect(self.completed); self.worker.finished.connect(self.finished); self.worker.start()
    def completed(self,result,log,error):
        if error:
            self.host.set_work_status('phase',error); QMessageBox.warning(self,_('Find orphaned NFO files'),error+'\n'+log);return
        if isinstance(result,tuple):
            msg=_('Deleted: {done} | Errors: {errors}').format(done=result[0],errors=result[1]); self.results.hide(); self.empty_space.show(); self.items=[]; self.rows=[]; self.tree.clear(); QMessageBox.information(self,_('Find orphaned NFO files'),msg+'\n'+log)
        else:
            self.rows=[]; self.items=[]; self.tree.clear(); self.none.setChecked(True); self.items=result
            reasons={'orphan':_('No matching media file'),'old':_('Redundant old multi-NFO'),'new':_('Redundant new multi-NFO'),'old_orphan':_('Old multi-NFO without media'),'new_orphan':_('New multi-NFO without media'),'protected_multi':_('Protected multi-NFO (no complete counterpart)')}
            self.tree.blockSignals(True)
            for c in result:
                row=QTreeWidgetItem([str(c.path.relative_to(self.root)),reasons[c.kind]]); row.setToolTip(0,str(c.path)); self.tree.addTopLevelItem(row); self.rows.append(row); row.setCheckState(0,Qt.CheckState.Checked if c.kind=='orphan' else Qt.CheckState.Unchecked)
            self.tree.blockSignals(False); self.mode_changed(); self.empty_space.hide(); self.results.show(); msg=_('NFO files found: {count}').format(count=len(result))
        self.host.set_work_status('phase',msg); event((f'Orphan NFO cleanup: deleted={result[0]}; errors={result[1]}' if isinstance(result,tuple) else f'Orphan NFO scan: found={len(result)}')+' | '+log)
    def finished(self):
        self._running=False; self.start_button.setEnabled(True); self.folder.setEnabled(True); self.results.setEnabled(True); self.count()
    def eligible(self,c): return c.kind=='orphan' or (self.old.isChecked() and c.kind.startswith('old')) or (self.new.isChecked() and c.kind.startswith('new'))
    def mode_changed(self,*args):
        if not hasattr(self,'tree'):return
        self.tree.blockSignals(True)
        for c,row in zip(self.items,self.rows):
            if c.kind=='orphan':continue
            row.setFlags(row.flags()|Qt.ItemFlag.ItemIsUserCheckable if self.eligible(c) else row.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
            row.setCheckState(0,Qt.CheckState.Checked if self.eligible(c) else Qt.CheckState.Unchecked)
        self.tree.blockSignals(False); self.count()
    def select_all(self,yes):
        for c,row in zip(self.items,self.rows):row.setCheckState(0,Qt.CheckState.Checked if yes and self.eligible(c) else Qt.CheckState.Unchecked)
    def selected(self):return [c for c,row in zip(self.items,self.rows) if self.eligible(c) and row.checkState(0)==Qt.CheckState.Checked]
    def count(self,*args):
        n=len(self.selected()); self.total.setText(_('{selected} of {total} selected').format(selected=n,total=len(self.items))); self.remove.setEnabled(bool(n) and not self._running)
    def delete(self):
        items=self.selected()
        if self._running or not items:return
        if QMessageBox.question(self,_('Find orphaned NFO files'),_('Permanently delete {count} selected NFO files?').format(count=len(items)),QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)==QMessageBox.StandardButton.Yes:self.launch(items)
