from app_paths import DATA_ROOT
from pathlib import Path
from datetime import datetime
from PySide6.QtCore import QSettings,QThread,Signal,Qt
from PySide6.QtWidgets import QLineEdit,QFileDialog,QGroupBox,QVBoxLayout,QCheckBox,QMessageBox,QProgressBar,QPushButton,QSizePolicy,QWidget,QLabel,QHBoxLayout,QStackedLayout
from standard_entry_page import SingleFolderEntryPage
from gui_i18n import _
from activity_log import event
from tool_manager import get_tool
from wizard_page import ContrastProgressBar
from mkv_extract import extract_file,Cancelled,linked_files

class ExtractWorker(QThread):
    progress=Signal(int,int,str,float,str)
    result=Signal(int,int,int,bool,str)
    def __init__(self,root,types,merge,extract,parent):
        super().__init__(parent); self.root=root; self.types=types; self.merge=merge; self.extract=extract; self.stop_after=False
    def run(self):
        done=skipped=errors=0; cancelled=False
        log=DATA_ROOT / 'Log'/f'mkv_extract_{datetime.now():%Y-%m-%d_%H-%M-%S_%f}.log'
        try:
            log.parent.mkdir(exist_ok=True)
            with log.open('x',encoding='utf-8') as out:
                def report(msg): out.write(str(msg)+'\n'); out.flush()
                def failure(exc):
                    nonlocal errors
                    errors+=1; report(f'ERROR: {exc}')
                report(f'Start: {self.root} | {self.types}')
                try:
                    files=[]
                    for p in linked_files(self.root,unique=True,on_error=failure):
                        if self.isInterruptionRequested(): raise Cancelled()
                        if p.suffix.lower()=='.mkv': files.append(p)
                    for i,p in enumerate(files):
                        if self.isInterruptionRequested(): raise Cancelled()
                        self.progress.emit(i,len(files),str(p),0,""); report(str(p))
                        try:
                            a,b,c=extract_file(p,self.types,self.merge,self.extract,self.isInterruptionRequested,report,lambda pct,name:self.progress.emit(i,len(files),str(p),pct,name)); done+=a; skipped+=b; errors+=c
                        except Cancelled: raise
                        except Exception as exc: failure(exc)
                        self.progress.emit(i,len(files),str(p),100,"")
                        if self.stop_after: raise Cancelled()
                except Cancelled: cancelled=True
                report(f'End: {done} extracted, {skipped} skipped, {errors} errors, cancelled={cancelled}')
        except Exception as exc: errors+=1; log=str(exc)
        self.result.emit(done,skipped,errors,cancelled,str(log))

class MkvExtractPage(QWidget):
    def __init__(self):
        self.prefs=QSettings('BuddyTools','Media-Buddy-V2'); field=QLineEdit(str(self.prefs.value('mkv_extract/folder','')))
        super().__init__()
        self.stack=QStackedLayout(self); self.stack.setContentsMargins(0,0,0,0)
        self.entry=SingleFolderEntryPage(_('Extract MKV contents'),_('Source folder'),field,self.browse,self.start, postprocess_layout=True)
        self.stack.addWidget(self.entry)
        self.start_button=self.entry.start_button
        self.folder=field; self._running=False; self.checks={}
        group=QGroupBox(_('Contents to extract')); layout=QVBoxLayout(group)
        for key,label,default in [('video',_('Video tracks'),False),('audio',_('Audio tracks'),True),('subtitles',_('Subtitles'),True),('chapters',_('Chapters'),False),('attachments',_('Attachments'),False)]:
            box=QCheckBox(label); box.setChecked(self.prefs.value('mkv_extract/'+key,default,type=bool)); layout.addWidget(box); self.checks[key]=box
        self.entry.add_option_widget(group); self.entry.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        panel=QWidget(); layout=QVBoxLayout(panel); layout.setContentsMargins(12,8,12,8); layout.setSpacing(5)
        heading=QLabel(_('Extract MKV contents')); heading.setStyleSheet('font-size:19px; font-weight:700; color:#183a5b;'); heading.setMinimumHeight(27); layout.addWidget(heading)
        self.stage=QLabel(); self.stage.setWordWrap(True); layout.addWidget(self.stage)
        for label,attr in [(_('Current file'),'current'),(_('Overall progress'),'overall')]:
            layout.addWidget(QLabel(label)); bar=ContrastProgressBar(); bar.setRange(0,100); bar.setFixedHeight(27); bar.setAlignment(Qt.AlignmentFlag.AlignCenter); bar.setFormat('%p %'); bar.setStyleSheet('QProgressBar {border:2px solid #8196a8; border-radius:7px; background:#e2eaf1; text-align:center; font-size:13px; font-weight:bold;} QProgressBar::chunk {background:#1774b8; border-radius:5px;}'); setattr(self,attr,bar); layout.addWidget(bar)
        row=QHBoxLayout(); self.after=QPushButton(_('Cancel after current file')); self.cancel=QPushButton(_('Cancel immediately')); self.after.clicked.connect(self.abort_after); self.cancel.clicked.connect(self.abort)
        for button in (self.after,self.cancel): button.setMinimumHeight(32); row.addWidget(button,1)
        layout.addLayout(row); self.summary=QLabel(); self.summary.setWordWrap(True); layout.addWidget(self.summary)
        layout.addStretch(1)
        back_row=QHBoxLayout(); back_row.addStretch(1)
        self.back=QPushButton(_('Back')); self.back.setFixedHeight(38); self.back.setMinimumWidth(145)
        self.back.setSizePolicy(QSizePolicy.Policy.Fixed,QSizePolicy.Policy.Fixed)
        self.back.clicked.connect(lambda:self.stack.setCurrentIndex(0)); back_row.addWidget(self.back)
        layout.addLayout(back_row); self.stack.addWidget(panel)
    def browse(self):
        if self._running:return
        p=QFileDialog.getExistingDirectory(self,_('Source folder'),self.folder.text())
        if p:self.folder.setText(p)
    def start(self):
        if self._running:return
        root=Path(self.folder.text()).expanduser().absolute(); types={k for k,b in self.checks.items() if b.isChecked()}
        if not self.folder.text().strip() or not root.is_dir(): QMessageBox.warning(self,_('Extract MKV contents'),_('Select a valid source folder'));return
        if not types: QMessageBox.warning(self,_('Extract MKV contents'),_('Select at least one content type'));return
        try: merge=get_tool('mkvmerge'); extract=get_tool('mkvextract')
        except Exception as exc: QMessageBox.warning(self,_('Extract MKV contents'),str(exc));return
        self.prefs.setValue('mkv_extract/folder',str(root))
        for k,b in self.checks.items(): self.prefs.setValue('mkv_extract/'+k,b.isChecked()); b.setEnabled(False)
        self._running=True; self.host=self.window(); self.folder.setEnabled(False); self.start_button.setEnabled(False)
        self.cancel.setEnabled(True); self.after.setEnabled(True); self.cancel.show(); self.after.show(); self.back.hide(); self.summary.clear(); self.current.setRange(0,0); self.overall.setRange(0,0); self.stage.setText(_('Scanning MKV files …')); self.stack.setCurrentIndex(1); self.host.set_work_status('phase',_('Scanning MKV files …'))
        self.worker=ExtractWorker(root,types,merge,extract,self); self.worker.progress.connect(self.update_progress); self.worker.result.connect(self.completed); self.worker.finished.connect(self.finished); self.worker.start()
    def update_progress(self,i,n,path,pct,name):
        self.current.setRange(0,100); self.current.setValue(round(pct)); self.overall.setRange(0,100); self.overall.setValue(round(100*(i+pct/100)/max(n,1)))
        msg=f'{i+1}/{n} | {Path(path).name}' + (f' | {name}' if name else '')
        self.stage.setText(msg); self.host.set_work_status('phase',msg)
    def abort_after(self):
        self.worker.stop_after=True; self.after.setEnabled(False)
    def abort(self):
        self.worker.requestInterruption(); self.cancel.setEnabled(False); self.after.setEnabled(False)
    def completed(self,done,skipped,errors,cancelled,log):
        msg=_('Extracted: {done} | Skipped: {skipped} | Errors: {errors}').format(done=done,skipped=skipped,errors=errors)
        if cancelled: msg=_('Cancelled')+' | '+msg
        for bar in (self.current,self.overall):
            if bar.maximum()==0: bar.setRange(0,100); bar.setValue(0)
            if not cancelled and not errors: bar.setValue(100)
        self.summary.setText(msg+'\n'+log); self.host.set_work_status('phase',msg); event(f'MKV extraction: extracted={done}; skipped={skipped}; errors={errors}; cancelled={cancelled} | {log}')
    def finished(self):
        self._running=False; self.folder.setEnabled(True); self.start_button.setEnabled(True); self.cancel.hide(); self.after.hide(); self.back.show()
        for b in self.checks.values(): b.setEnabled(True)
