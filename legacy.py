from app_paths import DATA_ROOT
import argparse, collections, json, os, re, shutil, subprocess, threading, time, tempfile
from pathlib import Path
from datetime import datetime
EXT={'.mkv','.mp4','.mov','.avi','.ts','.m2ts','.webm','.mpg','.mpeg','.wmv','.m4v','.flv'}

def run(args):
    return subprocess.run(args,capture_output=True,text=True,encoding='utf-8',errors='replace')

def tools(args):
    config=DATA_ROOT / 'Media-Buddy.json'
    data=json.loads(config.read_text(encoding='utf-8-sig')) if config.exists() else {}
    result=[]
    for name in ('ffmpeg','ffprobe'):
        value=getattr(args,name) or (data.get('Tools') or {}).get(name) or data.get('FFmpeg_Path')
        if not value: raise ValueError(f'{name}: no configured path; use --{name} or Media-Buddy.json Tools')
        p=Path(value).expanduser()
        if not p.is_absolute(): p=config.parent/p
        if p.is_file() and p.stem.lower()!=name: p=p.parent
        if p.is_dir(): p=p/(name+('.exe' if os.name=='nt' else ''))
        if not p.is_file(): raise ValueError(f'{name}: configured executable not found: {p}')
        v=run([str(p),'-version'])
        if v.returncode: raise ValueError(f'{name}: version check failed')
        result.append((str(p.resolve()),v.stdout.splitlines()[0]))
    return result

def category(line):
    s=line.lower()
    if 'increasing reorder buffer' in s: return 'info'
    if 'udta parsing failed' in s: return 'container'
    if 'non monotonically increasing dts' in s and '[null @' in s: return 'analysis_timestamp'
    if 'non-monoton' in s or 'non monoton' in s: return 'timestamp'
    if any(x in s for x in ('file ended prematurely','invalid data','error','corrupt','exhausted','invalid band','exceeds limit','invalid nal','missing picture')): return 'error'
    return 'unknown'

def process(cmd,duration,log):
    counts=collections.Counter(); examples={}; progress={}; start=time.monotonic()
    p=subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8',errors='replace')
    def drain():
        for line in p.stderr:
            line=line.rstrip(); log.write(line+'\n'); k=category(line); counts[k]+=1
            if 'silence_start:' in line or 'silence_end:' in line: examples.setdefault('silence_events',[]).append(line)
            if len(examples.setdefault(k,[]))<5: examples[k].append(line)
    t=threading.Thread(target=drain); t.start()
    try:
        for line in p.stdout:
            if '=' not in line: continue
            k,v=line.strip().split('=',1); progress[k]=v
            if k=='progress':
                try: sec=int(progress.get('out_time_us','0'))/1e6
                except ValueError: sec=0
                elapsed=time.monotonic()-start; eta=max(0,(duration-sec)*elapsed/sec) if sec>0 and duration else 0
                print(f'\r    {min(100,sec/duration*100) if duration else 0:5.1f}%  FPS {progress.get("fps","-")}  {progress.get("speed","-")}  elapsed {elapsed:.0f}s  ETA {eta:.0f}s',end='',flush=True)
        code=p.wait()
    except BaseException:
        p.kill(); p.wait(); raise
    finally: t.join(); print()
    return dict(exit=code,counts=dict(counts),examples=examples,progress=progress)

def number(v):
    try: return float(v)
    except (ValueError,TypeError): return 0

def analyze(path,ff,fp,log):
    log.write(f'\nAnalyzing {path}\n'); p=run([fp,'-v','warning','-show_format','-show_streams','-show_chapters','-of','json',str(path)])
    try: meta=json.loads(p.stdout)
    except ValueError: meta={}
    counts=collections.Counter(category(l) for l in p.stderr.splitlines()); log.write(p.stderr+'\n')
    duration=number(meta.get('format',{}).get('duration')); checks=[]
    for s in meta.get('streams',[]):
        if s.get('codec_type') not in ('video','audio') or s.get('disposition',{}).get('attached_pic'): continue
        print(f'  Stream {s["index"]}: {s.get("codec_name")}')
        cmd=[ff,'-nostdin','-hide_banner','-v','warning','-i',str(path),'-map',f'0:{s["index"]}']
        if s['codec_type']=='video': cmd+=['-fps_mode','passthrough','-enc_time_base','1:1000000']
        c=process(cmd+['-progress','pipe:1','-nostats','-f','null','-'],duration,log); c.update(stream=s['index'],type=s['codec_type']); checks.append(c); counts.update(c['counts'])
    status='NO_DIAGNOSTICS'
    if p.returncode or not any(c['type']=='video' for c in checks): status='UNREADABLE'
    elif any(c['exit'] for c in checks) or counts['error']: status='DECODE_ERRORS'
    elif counts['container'] or counts['timestamp']: status='CONTAINER_OR_TIMESTAMP'
    elif counts['unknown'] or counts['analysis_timestamp']: status='REVIEW'
    elif counts['info']: status='INFO_ONLY'
    return dict(file=str(path),status=status,metadata=meta,checks=checks,counts=dict(counts),probe_examples=p.stderr.splitlines()[:5])

def coverage(r):
    return {c['stream']: (number(c['progress'].get('out_time_us'))/1e6,number(c['progress'].get('frame'))) for c in r['checks']}

def signature(r):
    return [(s.get('codec_type'),s.get('codec_name'),s.get('width'),s.get('height'),s.get('channels')) for s in r['metadata'].get('streams',[])]

def audio_repair(src,candidate,original,ff,fp,log,codec,bitrate):
    damaged=[c['stream'] for c in original['checks'] if c['type']=='audio' and (c['exit'] or c['counts'].get('error'))]
    if not damaged: return None
    cmd=[ff,'-nostdin','-hide_banner','-v','info','-copyts','-start_at_zero','-err_detect','ignore_err','-i',str(src),'-map','0','-map_metadata','0','-map_chapters','0','-c','copy']
    audio=[s for s in original['metadata']['streams'] if s['codec_type']=='audio']
    for i,s in enumerate(audio):
        if s['index'] not in damaged: continue
        target=codec if codec!='original' else s['codec_name']
        cmd += [f'-c:a:{i}',target,f'-b:a:{i}',bitrate,f'-filter:a:{i}','aresample=async=1:min_hard_comp=0.001,silencedetect=n=-60dB:d=2']
    cmd+=['-progress','pipe:1','-nostats',str(candidate)]
    print('  Audio repair (video stream copy)'); log.write(repr(cmd)+'\n')
    execution=process(cmd,number(original['metadata'].get('format',{}).get('duration')),log)
    if execution['exit'] or not candidate.exists(): return {'execution':execution,'accepted':False}
    r=analyze(candidate,ff,fp,log)
    old=original['metadata']['streams']; new=r['metadata'].get('streams',[])
    base=coverage(original); cov=coverage(r)
    same=len(old)==len(new) and all(a['codec_type']==b['codec_type'] and (a['index'] in damaged or a.get('codec_name')==b.get('codec_name')) for a,b in zip(old,new))
    retained=all(k in cov and cov[k][0]>=v[0]-0.25 and cov[k][1]>=v[1] for k,v in base.items())
    errors=lambda report: sum(c['counts'].get('error',0)+int(bool(c['exit'])) for c in report['checks'] if c['stream'] in damaged)
    accepted=same and retained and errors(r)<errors(original)
    return {'execution':execution,'analysis':r,'accepted':accepted,'damaged_streams':damaged,'audio_errors_before':errors(original),'audio_errors_after':errors(r),'manual_audio_review_required':True}

def repair(src,dst,original,ff,fp,log,codec,bitrate):
    if dst.exists(): return {'status':'SKIPPED_EXISTS'}
    dst.parent.mkdir(parents=True,exist_ok=True)
    if original['status'] in ('NO_DIAGNOSTICS','INFO_ONLY'):
        with dst.open('xb') as out,src.open('rb') as inp: shutil.copyfileobj(inp,out)
        return {'status':'COPIED_UNCHANGED'}
    attempts=[]; best=None; base=coverage(original)
    with tempfile.TemporaryDirectory(dir=dst.parent) as tmp:
        for i,flags in enumerate(('', '+genpts+discardcorrupt+ignidx')):
            candidate=Path(tmp)/f'candidate{i}{dst.suffix}'
            cmd=[ff,'-nostdin','-hide_banner','-v','warning']+(['-fflags',flags] if flags else [])+['-i',str(src),'-map','0','-map_metadata','0','-map_chapters','0','-c','copy','-progress','pipe:1','-nostats',str(candidate)]
            print(f'  Repair attempt {i+1}'); log.write('\n'+repr(cmd)+'\n'); execution=process(cmd,number(original['metadata'].get('format',{}).get('duration')),log)
            if not candidate.exists() or not candidate.stat().st_size: attempts.append({'execution':execution}); continue
            r=analyze(candidate,ff,fp,log); attempts.append({'execution':execution,'analysis':r}); cov=coverage(r)
            if not any(c['type']=='video' and number(c['progress'].get('frame'))>0 for c in r['checks']): continue
            same=signature(r)==signature(original); retained=all(k in cov and cov[k][0]>=v[0]-0.1 and cov[k][1]>=v[1] for k,v in base.items()); duration=number(original['metadata'].get('format',{}).get('duration')); complete=not duration or max((v[0] for v in cov.values()),default=0)>=duration-0.1
            score=(same,retained,sum(v[0] for v in cov.values()),-r['counts'].get('error',0),-sum(r['counts'].values()))
            good=same and retained and complete and execution['exit']==0 and r['status'] in ('NO_DIAGNOSTICS','INFO_ONLY')
            if best is None or score>best[0] or good: best=(score,candidate,good)
            if good: break
        if not best or not best[2]:
            candidate=Path(tmp)/f'audio{dst.suffix}'
            audio=audio_repair(src,candidate,original,ff,fp,log,codec,bitrate)
            if audio:
                attempts.append({'audio_repair':audio})
                if audio['accepted']:
                    with dst.open('xb') as out,candidate.open('rb') as inp: shutil.copyfileobj(inp,out)
                    return {'status':'AUDIO_REPAIR_REVIEW','output':str(dst),'attempts':attempts}
        if best:
            with dst.open('xb') as out,best[1].open('rb') as inp: shutil.copyfileobj(inp,out)
            return {'status':'REPAIRED_CANDIDATE' if best[2] else 'PARTIAL_REVIEW','output':str(dst),'attempts':attempts}
    return {'status':'FAILED','attempts':attempts}

def main():
    a=argparse.ArgumentParser(description='VideoRepair Test 03'); a.add_argument('input',type=Path); a.add_argument('--ffmpeg'); a.add_argument('--ffprobe'); a.add_argument('--report',type=Path); a.add_argument('--output',type=Path,help='Enable stream-copy repair into separate folder'); a.add_argument('--audio-codec',choices=['original','aac','eac3'],default='eac3'); a.add_argument('--audio-bitrate',default='448k'); args=a.parse_args(); root=args.input.resolve()
    if not root.exists(): a.error('Input does not exist')
    try: toolinfo=tools(args)
    except (ValueError,OSError) as e: a.error(str(e))
    ff,fp=[t[0] for t in toolinfo]; print(*toolinfo,sep='\n'); base=root if root.is_dir() else root.parent
    if args.output:
        args.output=args.output.resolve()
        if args.output==base or base in args.output.parents or args.output in base.parents: a.error('Input/output must not overlap')
    files=[root] if root.is_file() else sorted(p for p in root.rglob('*') if p.is_file() and p.suffix.lower() in EXT)
    report=args.report or Path.cwd()/('video_analysis_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'.json'); logpath=report.with_suffix('.log'); results=[]
    with report.open('x',encoding='utf-8') as out,logpath.open('x',encoding='utf-8') as log:
        log.write(repr(toolinfo)+'\n')
        def save():
            out.seek(0); json.dump({'tools':toolinfo,'results':results},out,ensure_ascii=False,indent=2); out.truncate(); out.flush(); os.fsync(out.fileno()); log.flush()
        save()
        try:
            for f in files:
                print(f'Analyzing {f}',flush=True)
                try:
                    r=analyze(f,ff,fp,log)
                    if args.output: r['repair']=repair(f,args.output/f.relative_to(base),r,ff,fp,log,args.audio_codec,args.audio_bitrate)
                except OSError as e: r={'file':str(f),'status':'TOOL_ERROR','error':str(e)}
                results.append(r); save(); print(r['status'],r.get('repair',{}).get('status',''))
        except KeyboardInterrupt: print('Aborted; completed results saved')
    print(f'Report: {report}\nLog: {logpath}')
if __name__=='__main__': main()
