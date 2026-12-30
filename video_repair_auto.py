"""Test 15: conservative batch orchestration of tested repair engines."""
import os, signal, argparse, json, shutil, subprocess, sys, tempfile, re
from pathlib import Path
from datetime import datetime
from fractions import Fraction
from legacy import tools, EXT


class RepairCancelled(Exception): pass

def main(argv=None, report_parent=None, stop=lambda: False, progress=lambda *args: None, immediate=lambda: False, stage=lambda *args: None, phase_progress=lambda *args: None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('input',type=Path); p.add_argument('--output',required=True,type=Path)
    p.add_argument('--ffmpeg'); p.add_argument('--ffprobe'); a=p.parse_args(argv)
    root=a.input.resolve(); dest=a.output.resolve(); base=root if root.is_dir() else root.parent
    if not root.exists() or dest==base or base in dest.parents or dest in base.parents: p.error('Input and output must be separate, non-overlapping paths')
    files=[root] if root.is_file() else sorted(x for x in root.rglob('*') if x.is_file() and not x.is_symlink() and x.resolve().is_relative_to(root) and x.suffix.lower() in EXT|{'.divx','.vob'})
    if not files: p.error('No videos found')
    ff,fp=[x[0] for x in tools(a)]; dest.mkdir(parents=True,exist_ok=True)
    report=Path(report_parent or Path.cwd())/('video_repair_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f')); report.mkdir(parents=True)
    results=[]; scripts=Path(__file__).resolve().parent
    with (report/'repair.log').open('w',encoding='utf-8') as log:
        def check_cancel():
            if immediate(): raise RepairCancelled()
        def execute(cmd, progress_file=None, **kwargs):
            check_cancel()
            opts={'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP} if os.name=='nt' else {'start_new_session':True}
            with subprocess.Popen(cmd, **opts, **kwargs) as proc:
                while True:
                    try:
                        stdout,stderr=proc.communicate(timeout=.25)
                        return subprocess.CompletedProcess(cmd,proc.returncode,stdout,stderr)
                    except subprocess.TimeoutExpired:
                        if progress_file is not None:
                            try: phase_progress(int(progress_file.read_text()))
                            except (OSError,ValueError): pass
                        if immediate():
                            if os.name=='nt':
                                subprocess.run(['taskkill','/PID',str(proc.pid),'/T','/F'],capture_output=True)
                                if proc.poll() is None: proc.kill()
                            else:
                                try: os.killpg(proc.pid,signal.SIGKILL)
                                except ProcessLookupError: pass
                            proc.communicate()
                            raise RepairCancelled()
        def run(cmd):
            log.write(repr(cmd)+'\n'); log.flush()
            r=execute(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8',errors='replace'); log.write(r.stderr+'\n'); log.flush(); return r
        def probe(f):
            r=run([fp,'-v','warning','-show_streams','-show_format','-of','json',str(f)])
            if r.returncode: raise RuntimeError('Probe failed')
            return json.loads(r.stdout),r.stderr
        def scan(f, only=None):
            m,w=probe(f); checks=[]
            for s in m['streams']:
                if s['codec_type'] not in ('audio','video') or s.get('disposition',{}).get('attached_pic'): continue
                if only is not None and s['index'] not in only: continue
                v=s['codec_type']=='video'; cmd=[ff,'-nostdin','-hide_banner','-v','error','-threads','1','-i',str(f),'-map',f'0:{s["index"]}']
                if v: cmd+=['-fps_mode','passthrough','-enc_time_base','1:1000000']
                r=run(cmd+['-progress','pipe:1','-nostats','-f','null','-']); lines=[l for l in r.stderr.splitlines() if not ('[null @' in l and 'monoton' in l.lower())]
                frames=max([int(x) for x in re.findall(r'^frame=\s*(\d+)',r.stdout,re.M)] or [0]); checks.append(dict(index=s['index'],type=s['codec_type'],errors=len(lines),exit=r.returncode,frames=frames))
            return m,w,checks
        def bad(c): return bool(c['errors'] or c['exit'])
        def hashes(f,skip):
            m,_=probe(f); cmd=[ff,'-nostdin','-v','error','-i',str(f)]
            keep=[s for s in m['streams'] if s['index'] not in skip]
            if not keep:return ''
            for s in keep: cmd+=['-map',f'0:{s["index"]}']
            r=run(cmd+['-c','copy','-f','streamhash','-hash','sha256','-']); return r.stdout.strip() if not r.returncode else None
        def publish(src,target):
            target.parent.mkdir(parents=True,exist_ok=True)
            with target.open('xb') as o:
                try:
                    with src.open('rb') as i: 
                        while True:
                            check_cancel()
                            chunk=i.read(1024*1024)
                            if not chunk: break
                            o.write(chunk)
                            phase_progress(int(i.tell()*100/max(1,src.stat().st_size)))
                except BaseException:
                    o.close(); target.unlink(); raise
        def child(script,args,work):
            cmd=[sys.executable,str(scripts/script),*map(str,args),'--ffmpeg',ff,'--ffprobe',fp]
            log.write(repr(cmd)+'\n'); log.flush()
            with tempfile.TemporaryDirectory() as pd:
                marker=Path(pd)/'progress'; env=dict(os.environ,MB_REPAIR_PROGRESS=str(marker))
                return execute(cmd,cwd=work,env=env,progress_file=marker).returncode
        for i,f in enumerate(files):
            if stop(): break
            progress(i,len(files),str(f))
            e={'input':str(f),'attempts':[]}; results.append(e); print('\n'+str(f),flush=True)
            try:
                target=dest/f.relative_to(base)
                if target.exists(): raise FileExistsError(str(target))
                stage("Analyzing streams")
                m,w,c=scan(f); e.update(initial_checks=c,probe_warnings=w); current=f; changed=set(); warnings=[]
                w="\n".join(l for l in w.splitlines() if not re.search(r"Increasing reorder buffer to \d+\s*$",l))
                if not any(x['type']=='video' and x['frames'] for x in c): raise RuntimeError('No decodable video')
                with tempfile.TemporaryDirectory(dir=dest) as td:
                    work=Path(td)
                    # Only attempt container repair for container warnings, or video errors.
                    if w:
                        stage("Repairing container")
                        for n,flags in enumerate(([],['-fflags','+genpts+discardcorrupt+ignidx'])):
                            cand=work/f'remux{n}{f.suffix}'
                            r=run([ff,'-nostdin','-v','warning',*flags,'-i',str(f),'-map','0','-c','copy',str(cand)])
                            if r.returncode or not cand.exists(): continue
                            mm,ww,cc=scan(cand); h=hashes(f,set()); same=h is not None and h==hashes(cand,set())
                            duration_ok=abs(float(mm['format']['duration'])-float(m['format']['duration']))<=.1
                            e['attempts'].append(dict(method='remux',checks=cc,payload_equal=same,duration_ok=duration_ok))
                            if same and duration_ok and not ww and not any(map(bad,cc)):
                                current=cand; c=cc; break
                    for ordinal,s in enumerate(x for x in m['streams'] if x['codec_type']=='audio'):
                        if not any(x['index']==s['index'] and bad(x) for x in c): continue
                        stage("Repairing audio")
                        folder=work/f'audio{ordinal}'; folder.mkdir()
                        code=child('video_repair.py',[current,'--output',folder,'--stream',ordinal],report)
                        cand=folder/current.name
                        if code or not cand.exists(): warnings.append(f'Audio {ordinal}: recovery failed'); continue
                        skip={s['index']}; mm,ww,verified=scan(cand,skip); cc=[next((v for v in verified if v['index']==x['index']),x) for x in c]; h=hashes(current,skip)
                        if not verified or abs(float(mm['format']['duration'])-float(m['format']['duration']))> .1 or h is None or h!=hashes(cand,skip) or any(bad(x) for x in cc if x['index']==s['index']): warnings.append(f'Audio {ordinal}: validation failed'); continue
                        current=cand; changed.add(s['index']); c=cc; e['attempts'].append(dict(method='audio',stream=ordinal,checks=cc,unchanged_streams_verified_by_hash=True))
                    videos=[s for s in m['streams'] if s['codec_type']=='video' and not s.get('disposition',{}).get('attached_pic')]
                    for s in videos:
                        check=next(x for x in c if x['index']==s['index'])
                        if not bad(check): continue
                        rate=float(Fraction(s['r_frame_rate'])); duration=float(s.get('duration') or m['format']['duration']); expected=round(rate*duration); missing=max(0,1-check['frames']/expected) if expected else 1
                        e['missing_fraction']=missing
                        if missing>.4 or len(videos)!=1 or s.get('color_transfer') in ('smpte2084','arib-std-b67') or 'DOVI' in str(s.get('side_data_list',[])) or s.get('r_frame_rate')!=s.get('avg_frame_rate'):
                            warnings.append('Video repair refused: loss >40%, multiple streams, HDR/DV or uncertain frame rate'); continue
                        stage("Repairing video")
                        folder=work/'video'; folder.mkdir(); code=child('video_repair_preview.py',[current,'--output',folder],report); cand=folder/(current.stem+'_Test13.mkv')
                        if code or not cand.exists(): warnings.append('Video recovery failed'); continue
                        mm,ww,verified=scan(cand,{s['index']}); cc=[next((v for v in verified if v['index']==x['index']),x) for x in c]; h=hashes(current,{s['index']})
                        if not verified or h is None or h!=hashes(cand,{s['index']}) or any(bad(x) for x in cc if x['type']=='video'): warnings.append('Video validation failed'); continue
                        current=cand; changed.add(s['index']); c=cc; target=target.with_suffix('.mkv'); e['attempts'].append(dict(method='video',checks=cc,unchanged_streams_verified_by_hash=True))
                    if any(map(bad,c)): warnings.append('Remaining decoder errors; original or partial result retained')
                    if w and current==f: warnings.append('Container warnings remain')
                    stage("Writing output")
                    publish(current,target); e.update(output=str(target),final_checks=c,warnings=warnings,status='PARTIAL_REVIEW' if warnings else 'REPAIRED_REVIEW' if changed else 'REMUXED' if current!=f else 'COPIED_UNCHANGED')
            except FileExistsError as exc:
                e.update(status='SKIPPED',reason='Output file already exists',output=str(target)); stage('Output file already exists')
            except RepairCancelled: e.update(status='CANCELLED',reason='Cancelled immediately')
            except Exception as exc: e.update(status='FAILED',error=str(exc))
            log.write(e['status']+' | '+str(e.get('reason',e.get('error','')))+' | '+str(f)+'\n'); log.flush()
            print(e['status'],flush=True); (report/'repair.json').write_text(json.dumps({'results':results},indent=2),encoding='utf-8')
            progress(i+1,len(files),'')
            if immediate(): break
    print('Report:',report)
    return results, report
if __name__=='__main__': main()
