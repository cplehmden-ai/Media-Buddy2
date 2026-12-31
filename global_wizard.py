"""Sequential orchestration of the existing assistant pages."""
from app_paths import DATA_ROOT
from pathlib import Path
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget,QVBoxLayout,QCheckBox,QComboBox,QLabel,QPushButton,QMessageBox,QGroupBox,QGridLayout,QHBoxLayout
from gui_i18n import _,navigation_label
from configuration_store import effective,update_values
from system_actions import available_actions
from wizard_page import WizardPage
from standard_entry_page import _START_STYLE
from activity_log import event

PAGES=('Serien-Aufarbeitung','Spielfilme-Aufarbeitung','Musikvideo-Aufarbeitung','Video-Aufarbeitung','Audio-Aufarbeitung','Foto-Aufarbeitung')
KEYS=('Serien','Spielfilme','Musikvideos','Sonstige Videos','Assistenten/Audio-Aufarbeitung','Assistenten/Foto-Aufarbeitung')
CONFIG=(DATA_ROOT / 'Media-Buddy.json')

class GlobalWizard(QWidget):
    kind='Global assistant'
    def __init__(self,host):
        super().__init__(); self.host=host; self._running=False; self.active=None
        cfg=effective(CONFIG).get('GlobalWizard',{})
        layout=QVBoxLayout(self); layout.setContentsMargins(4,4,4,4); layout.setSpacing(5)
        heading=QLabel(_('Global assistant')); heading.setObjectName('wizardTitle'); layout.addWidget(heading)
        group=QGroupBox(_('Wizards')); grid=QGridLayout(group)
        self.checks=[]
        for i,page in enumerate(PAGES):
            c=QCheckBox(navigation_label(page)); c.setChecked(page in cfg.get('Selected',[]))
            grid.addWidget(c,i%3,i//3); self.checks.append(c)
        grid.setColumnStretch(0,1); grid.setColumnStretch(1,1); layout.addWidget(group)
        panel=QWidget(); row=QHBoxLayout(panel)
        self.start=QPushButton(_('Start')); self.start.setMinimumWidth(145); self.start.setMinimumHeight(38)
        self.start.setStyleSheet(_START_STYLE); self.start.clicked.connect(self.begin)
        row.addWidget(QLabel(_('End action'))); self.action=QComboBox()
        labels={'none':_('Do nothing'),'exit':_('Exit program'),'standby':_('Standby'),'shutdown':_('Shut down')}
        for k in available_actions():
            if k in labels:self.action.addItem(labels[k],k)
        self.action.setCurrentIndex(max(0,self.action.findData(cfg.get('Action','none')))); row.addWidget(self.action,1); row.addWidget(self.start)
        layout.addWidget(panel); layout.addStretch(1)
        for c in self.checks:c.toggled.connect(self.refresh)
        self.refresh()
    def refresh(self): self.start.setEnabled(any(c.isChecked() for c in self.checks) and not self._running)
    def begin(self):
        if self._running:return
        self.queue=[i for i,c in enumerate(self.checks) if c.isChecked()]
        if not self.queue:return
        self.end=self.action.currentData(); self.total=len(self.queue); self.done=0; self.results=[]
        try:
            update_values(CONFIG,{('GlobalWizard','Selected'):[PAGES[i] for i in self.queue],('GlobalWizard','Action'):self.end})
            from original_cleanup import start_run
            start_run()
        except Exception as exc:
            QMessageBox.warning(self,_('Global assistant'),str(exc));return
        self._running=True; self.refresh(); self.host._global_run=self
        WizardPage._set_navigation_locked(self,True); event('Global assistant: start')
        self.advance()
    def advance(self):
        if not self.queue:self.finish(False);return
        i=self.queue.pop(0); self.host.select_page(PAGES[i]); p=self.host.wizard_pages[KEYS[i]]; self.active=p
        p._global_controller=self
        try:
            if i==5:
                if getattr(p,'run_page',None) is not None:p.restore_setup()
                p.analyze(); started=getattr(p,'run_page',None) is not None
                if started:p.run_page.end_action.setEnabled(False)
            else:
                p._global_start_error=""; p.start_wizard(); started=p._running
                if started:p.end_action.setEnabled(False)
            if not started:self.completed(p,False,getattr(p,'_global_start_error','') or _('Assistant could not start'),0)
        except Exception as exc:self.completed(p,False,str(exc),0)
    def after_thread(self,thread,callback):
        if thread.isRunning(): QTimer.singleShot(30,lambda:self.after_thread(thread,callback))
        else: QTimer.singleShot(0,callback)
    def completed(self,p,aborted,fatal,errors):
        if p is not self.active:return
        self.active=None; self.done+=1
        self.results.append((getattr(p,'kind','Photos'),str(fatal or ''),errors))
        event(f'Global assistant: {self.done}/{self.total}; fatal={fatal}; errors={errors}; aborted={aborted}')
        if hasattr(p,'end_action'):p.end_action.setEnabled(True)
        if getattr(p,'run_page',None) is not None:p.restore_setup()
        p._global_controller=None
        WizardPage._set_navigation_locked(p,True)
        QTimer.singleShot(0,lambda:self.finish(True) if aborted else self.advance())
    def finish(self,aborted):
        self.host.select_page('Globale Aufarbeitung'); self._running=False; self.host._global_run=None
        WizardPage._set_navigation_locked(self,False); self.refresh()
        fatal=any(f for _,f,_ in self.results); errors=sum(e for _,_,e in self.results)
        box=QMessageBox(self); box.setWindowTitle(_('Global assistant'))
        box.setText((_('Global processing cancelled') if aborted else _('Global processing completed'))+'\n'+_('Assistants: {done}/{total} | Errors: {errors}').format(done=self.done,total=self.total,errors=errors)+''.join('\n'+navigation_label(k)+': '+f for k,f,e in self.results if f))
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        if not aborted and not fatal:
            timer=QTimer(box); timer.setSingleShot(True); timer.timeout.connect(box.accept); timer.start(8000)
            if self.end=='exit':box.finished.connect(lambda _:self.host.close())
            elif self.end in ('standby','shutdown'):box.finished.connect(lambda _:WizardPage._show_power_countdown(self,self.end))
        box.open(); self._box=box
