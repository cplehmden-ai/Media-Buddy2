"""One-time movie sorting rules and one-button batch integration."""
from dataclasses import asdict
import json
from pathlib import Path
import threading

from PySide6.QtCore import QThread, Signal, Qt, QTimer
from PySide6.QtWidgets import (QDialog,QDialogButtonBox,QFormLayout,QHBoxLayout,QVBoxLayout,
    QLabel,QListWidget,QComboBox,QLineEdit,QPushButton,QSpinBox,QMessageBox,
    QInputDialog,QPlainTextEdit,QProgressBar,QFileDialog)
from gui_i18n import _
from log_text import log_message, display_message, exception_message
from activity_log import event as activity_event
from library_transfer_progress import TransferLog, import_wait_started, request_transfer_stop
from library_paths import component, scan_native, same_path
from movie_library_rules import Destination,Rule,route_movie
from movie_library_transfer import compatible,sources,all_sources,run_batch,source_for
from series_library_dialog import settings, local_root, mapping_key
from movie_destination_paths import local_parts, local_destination, matching_roots, universal_windows_path

def key(cid):return 'integration/movie_rules/'+cid

def load_rules(cid):
    raw=settings().value(key(cid),'[]')
    items=json.loads(str(raw))
    result=[]
    for item in items:
        data=dict(item);d=dict(data.pop('destination'))
        d['folders']=tuple(d.get('folders',()))
        for k in ('resolutions','genres','tags'):data[k]=tuple(data.get(k,()))
        result.append(Rule(destination=Destination(**d),**data))
    return result

def store_rules(cid,rules):
    settings().setValue(key(cid),json.dumps([asdict(r) for r in rules],ensure_ascii=False))

def load_filing_method(cid):
    cfg=settings()
    return str(cfg.value('integration/movie_filing_method/'+cid,'rules')), str(cfg.value('integration/movie_local_source/'+cid,''))


def rule_text(r):
    return r.name+' — '+scan_native(r.destination.source,r.destination.folders)

def choose_client(state,parent,eligible=compatible):
    clients=eligible(state)
    if not clients:raise RuntimeError(_('No compatible library client connected. Start your media system and check that its Media-Buddy integration is enabled and up to date.'))
    preferred=settings().value('integration/transfer_client','')
    chosen=next((c for c in clients if c['client_id']==preferred),None)
    if chosen:return chosen
    if preferred:raise RuntimeError(_('The configured library client is offline. Start it or select another client in integration settings.'))
    if len(clients)==1:chosen=clients[0]
    else:
        labels=[c['name']+' ('+c['client_id']+')' for c in clients]
        label,ok=QInputDialog.getItem(parent,_('Library client'),_('Choose the client for library transfers.'),labels,0,False)
        if not ok:return None
        chosen=clients[labels.index(label)]
    settings().setValue('integration/transfer_client',chosen['client_id'])
    return chosen

class RuleEditor(QDialog):
    def __init__(self,client,rule=None,parent=None,mappings=None):
        super().__init__(parent)
        self.client=client;self.cid=client['client_id'];self.targets=all_sources(client)
        self.mappings=dict(mappings or {});self.relative=None
        self.setWindowTitle(_('Movie filing rule'));self.resize(740,500);self.rule=None
        outer=QVBoxLayout(self);form=QFormLayout();outer.addLayout(form)
        self.name=QLineEdit();form.addRow(_('Name'),self.name)
        self.source=QComboBox()
        self.source.setMinimumContentsLength(12)
        self.source.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        for t in self.targets:
            # Show all source names, even when a native path is unsupported.
            # Display paths for multi-path/duplicate-label sources.
            label=t.source_name
            if sum(other.source_name==t.source_name for other in self.targets)>1:
                label+=' — '+t.source_path
            self.source.addItem(label,t.source_path)
            index=self.source.count()-1
            self.source.setItemData(index,t.source_path,Qt.ItemDataRole.ToolTipRole)
            if not same_path(t.source_path,t.source_path):
                self.source.setItemData(index,t.source_path+' — '+_('Unsupported media source path.'),Qt.ItemDataRole.ToolTipRole)
                self.source.model().item(index).setEnabled(False)
        self.source.setCurrentIndex(-1)
        self.map_button=QPushButton(_('Set local source path'));self.map_button.clicked.connect(self.map_root)
        source_row=QHBoxLayout();source_row.addWidget(self.source,1);source_row.addWidget(self.map_button)
        self.source_path=QLabel();self.source_path.setWordWrap(True);self.source_path.setTextFormat(Qt.TextFormat.PlainText)
        self.folder=QLineEdit()
        self.folder.setPlaceholderText(_('Select the actual destination folder.'))
        self.browse=QPushButton(_('Browse'));self.browse.clicked.connect(self.browse_target)
        dest_row=QHBoxLayout();dest_row.addWidget(self.folder,1);dest_row.addWidget(self.browse)
        form.addRow(_('Destination folder'),dest_row)
        form.addRow(_('Media source'),source_row)
        form.addRow('',self.source_path)
        self.source.currentIndexChanged.connect(self.source_changed)
        self.structure=QComboBox()
        self.structure.addItem(_('One folder per movie'),'folder');self.structure.addItem(_('Movies directly in destination folder'),'flat')
        form.addRow(_('Folder structure'),self.structure)
        self.res=QComboBox()
        for label,value in [(_('Any resolution'),()),('SD',('SD',)),('HD (720p)',('720',)),('FHD (1080p)',('1080',)),('QHD (1440p)',('1440',)),('4K',('4K',)),('FHD / QHD',('1080','1440'))]:
            self.res.addItem(label,value)
        form.addRow(_('Resolution'),self.res)
        self.genre=QLineEdit();self.genre.setPlaceholderText('Documentary; Doku')
        form.addRow(_('Genres (semicolon-separated)'),self.genre)
        self.tags=QLineEdit();form.addRow(_('Tags (semicolon-separated)'),self.tags)
        self.year1=QSpinBox();self.year2=QSpinBox()
        for w in (self.year1,self.year2):w.setRange(0,9999);w.setSpecialValueText(_('Any year'))
        row=QHBoxLayout();row.addWidget(self.year1);row.addWidget(QLabel('–'));row.addWidget(self.year2)
        form.addRow(_('Release year range'),row)
        self.stereo=QComboBox()
        for label,value in [(_('Any'),None),('3D',True),(_('Explicit 2D metadata'),False)]:self.stereo.addItem(label,value)
        form.addRow(_('Stereoscopic format'),self.stereo)
        self.group=QLineEdit();form.addRow(_('Filing group'),self.group)
        desc=QLabel(_('Rules are evaluated from top to bottom. Special categories should precede resolution rules. Rules in the same filing group belong together for quality upgrades.'))
        desc.setWordWrap(True);outer.addWidget(desc)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.approve);buttons.rejected.connect(self.reject);outer.addWidget(buttons)
        if rule is not None:
            self.name.setText(rule.name);self.source.setCurrentIndex(self.source.findData(rule.destination.source))
            target=self.selected_source()
            self.relative=rule.destination.folders
            if target and self.root_for(target):
                self.folder.setText(local_destination(self.root_for(target),self.relative))
            self.structure.setCurrentIndex(self.structure.findData(rule.destination.layout))
            for i in range(self.res.count()):
                if tuple(self.res.itemData(i) or ())==rule.resolutions:self.res.setCurrentIndex(i);break
            self.genre.setText('; '.join(rule.genres));self.tags.setText('; '.join(rule.tags))
            self.year1.setValue(rule.min_year or 0);self.year2.setValue(rule.max_year or 0)
            self.stereo.setCurrentIndex(0 if rule.stereo is None else 1 if rule.stereo else 2)
            self.group.setText(rule.group)
        self.update_source_label()

    def selected_source(self):
        i=self.source.currentIndex()
        return self.targets[i] if 0<=i<len(self.targets) else None

    def root_for(self,target):
        return self.mappings.get(target.source_path) or local_root(self.cid,target)

    def update_source_label(self):
        target=self.selected_source()
        self.map_button.setEnabled(target is not None and same_path(target.source_path,target.source_path))
        if target:
            root=self.root_for(target)
            self.source_path.setText(target.source_path+'\n'+(root or _('Local source path not mapped yet.')))
        else:self.source_path.setText('')

    def source_changed(self,*_args):
        self.relative=None
        self.folder.clear()
        self.update_source_label()

    def choose_dir(self,title,initial=''):
        return QFileDialog.getExistingDirectory(self,title,initial,
            QFileDialog.Option.ShowDirsOnly|QFileDialog.Option.DontResolveSymlinks)

    def map_root(self):
        target=self.selected_source()
        if target is None:return
        root=self.choose_dir(_('Select local root of this media source'),self.root_for(target))
        if not root:return
        try:root=local_destination(root,())
        except ValueError as exc:QMessageBox.warning(self,_('Movie filing rule'),str(exc));return
        self.mappings[target.source_path]=root
        if self.relative is not None:self.folder.setText(local_destination(root,self.relative))
        else:self.folder.clear()
        self.update_source_label()

    def browse_target(self):
        target=self.selected_source()
        initial=self.folder.text().strip() or (self.root_for(target) if target else '') or str(settings().value('integration/movie_last_destination/'+self.cid,''))
        chosen=self.choose_dir(_('Select destination folder'),initial)
        if chosen:self.apply_target(chosen)

    def apply_target(self,chosen,prefer_selected=False):
        target=self.selected_source()
        valid=sources(self.client)
        roots=[(t,self.root_for(t)) for t in valid]
        # Mapped drive aliases can be resolved without scanning a network share.
        # Try the exact selected path first, then its Windows UNC equivalent.
        selected=chosen
        def find_matches(value):
            if prefer_selected and target in valid:
                root=self.root_for(target)
                rel=local_parts(root,value) if root else None
                if rel is not None:return [(target,rel)]
            return matching_roots(value,roots)
        matches=find_matches(selected)
        if not matches:
            selected=universal_windows_path(chosen)
            matches=find_matches(selected)
        if not matches:
            QMessageBox.warning(self,_('Movie filing rule'),
                _('The selected folder is not inside a mapped media source. Select the corresponding media source and use “Set local source path” to choose its root folder.'))
            return False
        preferred=next((x for x in matches if x[0]==target),None)
        if preferred is not None:t,parts=preferred
        elif len(matches)==1:t,parts=matches[0]
        else:
            labels=[t.source_name+' — '+t.source_path for t,p in matches]
            choice,ok=QInputDialog.getItem(self,_('Media source'),_('Several sources match this folder. Select the intended source.'),labels,0,False)
            if not ok:return False
            t,parts=matches[labels.index(choice)]
        if len(parts)>30:
            QMessageBox.warning(self,_('Movie filing rule'),_('Invalid scan subdirectory.'));return False
        self.source.blockSignals(True)
        self.source.setCurrentIndex(self.targets.index(t))
        self.source.blockSignals(False)
        self.relative=parts
        self.folder.setText(local_destination(self.root_for(t),parts))
        self.update_source_label()
        return True

    def approve(self):
        try:
            name=self.name.text().strip()
            if not name:raise ValueError(_('Enter a rule name.'))
            folder=self.folder.text().strip()
            if not folder:raise ValueError(_('Select the actual destination folder.'))
            # Also accept a full path pasted directly into the field.
            if not self.apply_target(folder,prefer_selected=True):return
            source=self.source.currentData()
            parts=self.relative
            if not source or parts is None:raise ValueError(_('Select the actual destination folder.'))
            source_for(self.client,source)
            year1=self.year1.value() or None;year2=self.year2.value() or None
            if year1 and year2 and year1>year2:raise ValueError(_('Invalid year range.'))
            resolutions=tuple(self.res.currentData() or ())
            group=self.group.text().strip()
            if not group and resolutions:group='resolution'
            self.rule=Rule(name,Destination(source,parts,self.structure.currentData()),group,resolutions,
                tuple(x.strip() for x in self.genre.text().split(';') if x.strip()),
                tuple(x.strip() for x in self.tags.text().split(';') if x.strip()),
                year1,year2,self.stereo.currentData())
        except (ValueError,TypeError) as exc:QMessageBox.warning(self,_('Movie filing rule'),str(exc));return
        self.accept()

class MovieRulesDialog(QDialog):
    def __init__(self,client,parent=None):
        super().__init__(parent);self.client=client;self.cid=client['client_id']
        self.setWindowTitle(_('Movie filing settings'));self.resize(740,450)
        self.rules=load_rules(self.cid);self.mappings={}
        outer=QVBoxLayout(self)
        method,stored_source=load_filing_method(self.cid)
        form=QFormLayout();outer.addLayout(form)
        self.method=QComboBox()
        self.method.addItem(_('Use automatic filing rules'),'rules')
        self.method.addItem(_('Use local folder structure'),'local')
        form.addRow(_('Filing method'),self.method)
        self.local_source=QComboBox();self.targets=sources(client)
        for t in self.targets:
            self.local_source.addItem(t.source_name+' — '+t.source_path,t.source_path)
        self.local_source.setCurrentIndex(-1)
        if not stored_source:
            distinct=list(dict.fromkeys(r.destination.source for r in self.rules))
            if len(distinct)==1:stored_source=distinct[0]
            elif len(self.targets)==1:stored_source=self.targets[0].source_path
        if stored_source:
            self.local_source.setCurrentIndex(self.local_source.findData(stored_source))
        self.map_button=QPushButton(_('Set local source path'));self.map_button.clicked.connect(self.map_local_source)
        row=QHBoxLayout();row.addWidget(self.local_source,1);row.addWidget(self.map_button)
        form.addRow(_('Media source'),row)
        self.local_path=QLabel();self.local_path.setWordWrap(True);self.local_path.setTextFormat(Qt.TextFormat.PlainText)
        form.addRow('',self.local_path)
        self.label=QLabel(_('Configure the actual movie destinations once. Only sources and folders assigned here may receive movies.'))
        self.label.setWordWrap(True);outer.addWidget(self.label)
        self.list=QListWidget();self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff);outer.addWidget(self.list,1)
        self.list.itemDoubleClicked.connect(lambda *_:self.change())
        row=QHBoxLayout();self.rule_buttons=[]
        for text,callback in [(_('Add'),self.add),(_('Edit'),self.change),(_('Remove'),self.remove),(_('Move up'),lambda:self.move(-1)),(_('Move down'),lambda:self.move(1))]:
            b=QPushButton(text);b.clicked.connect(callback);row.addWidget(b);self.rule_buttons.append(b)
        row.addStretch();outer.addLayout(row)
        self.method.currentIndexChanged.connect(self.update_method)
        self.local_source.currentIndexChanged.connect(self.update_method)
        self.method.setCurrentIndex(1 if method=='local' else 0)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.save);buttons.rejected.connect(self.reject);outer.addWidget(buttons)
        self.refresh();self.update_method()
    def update_method(self,*_args):
        local=self.method.currentData()=='local'
        t=self.local_source.currentData()
        target=self.targets[self.local_source.currentIndex()] if self.local_source.currentIndex()>=0 else None
        self.local_source.setEnabled(local);self.map_button.setEnabled(local and bool(t))
        self.list.setEnabled(not local)
        for b in self.rule_buttons:b.setEnabled(not local)
        self.local_path.setText((self.mappings.get(t) or local_root(self.cid,target) or _('Local source path not mapped yet.')) if local and t else '')
        self.label.setText(_('The relative folder structure in the working folder is copied to the selected media source. No filing rules are evaluated.') if local else
                           _('Configure the actual movie destinations once. Only sources and folders assigned here may receive movies.'))
    def map_local_source(self):
        path=self.local_source.currentData()
        if not path:return
        try:target=source_for(self.client,path)
        except ValueError as exc:QMessageBox.warning(self,_('Movie filing settings'),str(exc));return
        root=QFileDialog.getExistingDirectory(self,_('Select local root of this media source'),self.mappings.get(path) or local_root(self.cid,target),
                QFileDialog.Option.ShowDirsOnly|QFileDialog.Option.DontResolveSymlinks)
        if not root:return
        try:self.mappings[path]=local_destination(root,())
        except ValueError as exc:QMessageBox.warning(self,_('Movie filing settings'),str(exc));return
        self.update_method()
    def refresh(self,index=0):
        self.list.clear()
        for r in self.rules:
            self.list.addItem(rule_text(r));self.list.item(self.list.count()-1).setToolTip(rule_text(r))
        if self.rules:self.list.setCurrentRow(max(0,min(index,len(self.rules)-1)))
    def add(self):
        dlg=RuleEditor(self.client,parent=self,mappings=self.mappings)
        if dlg.exec():
            self.mappings.update(dlg.mappings)
            self.rules.append(dlg.rule);self.refresh(len(self.rules)-1)
    def change(self):
        i=self.list.currentRow()
        if i<0:return
        dlg=RuleEditor(self.client,self.rules[i],self,mappings=self.mappings)
        if dlg.exec():
            self.mappings.update(dlg.mappings)
            self.rules[i]=dlg.rule;self.refresh(i)
    def remove(self):
        i=self.list.currentRow()
        if i>=0:self.rules.pop(i);self.refresh(i)
    def move(self,delta):
        i=self.list.currentRow();j=i+delta
        if 0<=i<len(self.rules) and 0<=j<len(self.rules):
            self.rules[i],self.rules[j]=self.rules[j],self.rules[i];self.refresh(j)
    def save(self):
        try:
            method=self.method.currentData()
            source=self.local_source.currentData()
            if method=='local':
                if not source:raise ValueError(_('Select the movie media source.'))
                target=source_for(self.client,source)
                if not (self.mappings.get(source) or local_root(self.cid,target)):
                    raise ValueError(_('No local path is configured for this media source.'))
            else:
                for r in self.rules:source_for(self.client,r.destination.source)
            store_rules(self.cid,self.rules)
            cfg=settings()
            cfg.setValue('integration/movie_filing_method/'+self.cid,method)
            if source:cfg.setValue('integration/movie_local_source/'+self.cid,source)
            for source,root in self.mappings.items():cfg.setValue(mapping_key(self.cid,source),root)
            if method=='rules' and self.rules:
                rule=self.rules[-1]
                target=source_for(self.client,rule.destination.source)
                root=local_root(self.cid,target)
                if root:cfg.setValue('integration/movie_last_destination/'+self.cid,local_destination(root,rule.destination.folders))
        except (OSError,ValueError) as exc:QMessageBox.warning(self,_('Movie filing rules'),str(exc));return
        self.accept()

class MovieWorker(QThread):
    import_started=Signal()
    progress=Signal(str);file_progress=Signal(str,int);resolution=Signal(object);entry=Signal(str,object,bool);completed=Signal(object,object)
    def __init__(self,state,cid,working,entries,patterns,rules,parent,local_source=None,resources=None):
        super().__init__(parent);self.state=state;self.cid=cid;self.working=working;self.entries=entries
        self.patterns=patterns;self.rules=rules;self.local_source=local_source
        self.resources=resources;self.waiting_import=threading.Event();self.cancel_import=threading.Event()
    def resolve(self,movie,rules):
        request={'movie':movie,'rules':rules,'answer':None,'ready':threading.Event()}
        self.resolution.emit(request);request['ready'].wait();return request['answer']
    def begin_import(self):
        self.waiting_import.set()
        self.import_started.emit()
    def run(self):
        result=None;error=None
        try:
            result=run_batch(self.state,self.cid,self.working,self.entries,self.patterns,self.rules,
                lambda source:local_root(self.cid,source),self.resolve,lambda msg:self.progress.emit(display_message(msg)),
                lambda path,msg,warning:self.entry.emit(str(path),msg,warning),self.isInterruptionRequested,
                file_progress=lambda msg,pct:self.file_progress.emit(display_message(msg),pct),local_source=self.local_source,
                resources=self.resources,on_import=self.begin_import,cancel_import=self.cancel_import.is_set)
        except Exception as exc:error=exception_message(exc)
        finally:
            if self.resources is not None:self.resources.finish(result,self.progress.emit)
        self.completed.emit(result,error)

class MovieLibraryDialog(QDialog):
    def __init__(self,api,cid,working,entries,patterns,rules,parent=None,*,local_source=None,resources=None):
        super().__init__(parent);self.result_message='';self.has_errors=False
        self.setWindowTitle(_('Transfer all movies to library'));self.resize(760,360)
        layout=QVBoxLayout(self)
        self.status=QLabel(_('Preparing movie transfer.'));self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText);layout.addWidget(self.status)
        self.bar=QProgressBar();self.bar.setRange(0,0);layout.addWidget(self.bar)
        self.details=QPlainTextEdit();self.details.setReadOnly(True);layout.addWidget(self.details,1)
        self.transfer_log=TransferLog(self.status,self.bar,self.details,self)
        row=QHBoxLayout();row.addStretch();self.close_button=QPushButton(_('Stop after current movie'))
        row.addWidget(self.close_button);layout.addLayout(row);self.close_button.clicked.connect(self.reject)
        self.worker=MovieWorker(api.state,cid,working,entries,patterns,rules,self,local_source,resources)
        self.worker.progress.connect(self.report);self.worker.file_progress.connect(self.report_file,Qt.ConnectionType.QueuedConnection)
        self.worker.resolution.connect(self.resolve)
        self.worker.entry.connect(self.entry);self.worker.completed.connect(self.complete);self.worker.finished.connect(self.worker_done)
        self.worker.import_started.connect(self.begin_import)
        QTimer.singleShot(0,self.worker.start)

    def begin_import(self):
        import_wait_started(self)
    def report(self,message):
        self.transfer_log.phase(message)
        host=self.parent().window() if self.parent() is not None else None
        if hasattr(host,'set_work_status'):host.set_work_status('phase',message)
    def report_file(self,message,percent):
        text=self.transfer_log.file(message,percent)
        host=self.parent().window() if self.parent() is not None else None
        if hasattr(host,'set_work_status'):host.set_work_status('phase',text)
    def resolve(self,request):
        try:
            if self.worker.isInterruptionRequested():return
            movie=request['movie'];rules=request['rules'];labels=[rule_text(r) for r in rules]
            label,ok=QInputDialog.getItem(self,_('Select movie destination'),
                 movie.facts.title+'\n'+_('No filing rule matched. Select a destination or cancel to skip.'),labels,0,False)
            if ok:request['answer']=rules[labels.index(label)].destination
        finally:request['ready'].set()
    def entry(self,path,message,warning):
        activity_event(f'Movie library transfer: {path} — {message}','WARN' if warning else 'INFO')
        self.transfer_log.append(Path(path).name+' — '+display_message(message))
    def complete(self,result,error):
        if error:message=log_message('Transfer failed. Check source and destination: {error}').format(error=error);self.has_errors=True
        else:
            message=log_message('Movies transferred: {moved}; verified: {verified}; replaced: {replaced}; remaining: {remaining}; errors: {errors}.').format(**result)
            self.has_errors=bool(result['errors'] or result['skipped'] or result['stopped'])
        if result and result.get('import_cancelled'):
            message=message+' '+log_message('Import wait cancelled. Transferred files remain at the destination. The library client may still be importing.')
        activity_event(message,'WARN' if self.has_errors else 'INFO')
        self.result_message=display_message(message);self.status.setText(display_message(message));self.bar.setRange(0,1);self.bar.setValue(1)
        # The result can arrive just before QThread.finished. Do not allow
        # destruction of a still-running worker, even on an error.
        self.close_button.setText(_('Close'));self.close_button.setEnabled(False)
    def worker_done(self):
        # Never override QDialog.done(int): accept() and reject() call it.
        worker=self.worker;self.worker=None
        if worker:worker.deleteLater()
        self.status.setText(self.result_message)
        self.close_button.setText(_('Close'));self.close_button.setEnabled(True)
        host=self.parent().window() if self.parent() is not None else None
        if hasattr(host,'set_work_status'):host.set_work_status('done');host.set_work_status('log',self.result_message)
        if not self.has_errors:self.accept()
    def reject(self):
        if self.worker is not None:
            request_transfer_stop(self,_('Stopping after the current movie. Already transferred movies will still be imported.'))
            return
        super().reject()
