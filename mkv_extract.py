"""Extract Matroska contents without modifying the source or existing outputs."""
import json, os, re, subprocess, tempfile, time, shutil
from pathlib import Path
from linked_media_walk import linked_files

EXT = {'V_MPEG4/ISO/AVC':'h264','V_MPEGH/ISO/HEVC':'hevc','V_AV1':'ivf','V_VP8':'ivf','V_VP9':'ivf','V_MPEG2':'m2v','V_MPEG1':'m1v','V_MPEG4/ISO/ASP':'avi','A_AAC':'aac','A_AC3':'ac3','A_EAC3':'eac3','A_DTS':'dts','A_TRUEHD':'thd','A_FLAC':'flac','A_OPUS':'opus','A_VORBIS':'ogg','A_MPEG/L3':'mp3','A_MPEG/L2':'mp2','A_PCM/INT/LIT':'wav','A_PCM/INT/BIG':'wav','A_PCM/FLOAT/IEEE':'wav','S_TEXT/UTF8':'srt','S_TEXT/ASS':'ass','S_TEXT/SSA':'ssa','S_TEXT/WEBVTT':'vtt','S_HDMV/PGS':'sup','S_VOBSUB':'idx','S_TEXT/USF':'usf','S_KATE':'ogg'}
class Cancelled(Exception): pass

def run(args, stop, report, progress=None):
    with tempfile.TemporaryDirectory() as tmp, open(Path(tmp)/"stdout", "w+b") as out, tempfile.TemporaryFile() as err:
        p=subprocess.Popen([str(a) for a in args],stdin=subprocess.DEVNULL,stdout=out,stderr=err,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        try:
            offset=0; tail=b''
            def poll_progress():
                nonlocal offset,tail
                if progress is None: return
                # Separate read handle: never seek the child output handle while it writes.
                # TemporaryFile uses a shared file offset, so use pread where available;
                # on Windows use a named file and independent handle instead.
                with open(out.name, "rb") as reader:
                    reader.seek(offset); chunk=reader.read(); offset+=len(chunk)
                data=tail+chunk
                for match in re.finditer(rb"(?:#GUI#progress|Progress:)\s*(\d{1,3})%",data):
                    progress(min(100,int(match.group(1))))
                tail=data[-40:]
            while p.poll() is None:
                poll_progress()
                if stop(): raise Cancelled()
                time.sleep(.1)
        finally:
            if p.poll() is None:
                p.kill(); p.wait()
        poll_progress()
        out.seek(0); err.seek(0); data=out.read(); message=err.read().decode('utf-8','replace')
        if message: report(message)
        if p.returncode not in (0,1): raise RuntimeError(f'{args[0]}: exit {p.returncode}: {message or data.decode("utf-8","replace")}')
        if p.returncode==1: report('MKVToolNix warning: '+data.decode('utf-8','replace')[:4000])
        return data

def safe_name(name):
    name=re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_',str(name)).strip(' .') or 'attachment'
    if re.match(r'^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)',name,re.I): name='_'+name
    return name

def extract_file(src, types, merge, extract, stop, report, progress=lambda pct, name: None):
    info=json.loads(run([merge,'-J',src],stop,report)); done=skipped=errors=0
    total=sum(t.get("type") in types for t in info.get("tracks",[])) + int("chapters" in types and bool(info.get("chapters"))) + (len(info.get("attachments",[])) if "attachments" in types else 0)
    completed=0
    def output(mode, target, ident=None, extra=(), paired=False):
        nonlocal done,skipped,errors,completed
        if stop(): raise Cancelled()
        progress(100*completed/max(1,total),target.name)
        targets=[target,target.with_suffix('.sub')] if paired else [target]
        if any(os.path.lexists(t) for t in targets):
            skipped+=1; completed+=1; progress(100*completed/max(1,total),target.name); report(f'SKIP existing: {target}'); return
        try:
            target.parent.mkdir(exist_ok=True)
            with tempfile.TemporaryDirectory(prefix='.mkvextract-',dir=target.parent) as tmp:
                stage=Path(tmp)/target.name
                arg=str(stage) if ident is None else f'{ident}:{stage}'
                run([extract,"--gui-mode",src,mode,*extra,arg],stop,report,lambda pct: progress(100*(completed+0.95*pct/100)/max(1,total),target.name))
                stages=[stage,stage.with_suffix('.sub')] if paired else [stage]
                if not all(s.is_file() and s.stat().st_size for s in stages): raise RuntimeError('Missing or empty extraction output')
                if stop(): raise Cancelled()
                published=[]
                try:
                    for s,t in zip(stages,targets):
                        with t.open('xb') as f:
                            published.append(t)
                            with s.open('rb') as inp: shutil.copyfileobj(inp,f,1024*1024)
                except Exception:
                    for t in published: t.unlink()
                    raise
            done+=1; report(f'OK: {target}')
        except Cancelled: raise
        except Exception as exc: errors+=1; report(f'ERROR {target}: {exc}')
        completed+=1; progress(100*completed/max(1,total),target.name)
    for track in info.get('tracks',[]):
        kind=track.get('type'); props=track.get('properties',{}); codec=props.get('codec_id',''); ident=track['id']
        if kind not in types: continue
        ext=EXT.get(codec) or ('aac' if codec.startswith('A_AAC/') else None)
        if not ext: errors+=1; completed+=1; report(f'Unsupported codec: {codec} track {ident}'); continue
        lang=safe_name(props.get('language') or 'und'); suffix=f'-{lang}' if kind!='video' else ''
        output('tracks',src.with_name(f'{src.stem}-{kind}-{ident}{suffix}.{ext}'),ident,paired=codec=='S_VOBSUB')
    if 'chapters' in types and info.get('chapters'): output('chapters',src.with_name(src.stem+'-chapters.txt'),extra=('--simple',))
    if 'attachments' in types:
        folder=src.with_name(src.stem+'-attachments'); used=set()
        if folder.is_symlink() or getattr(folder,'is_junction',lambda:False)(): raise RuntimeError(f'Linked attachment directory: {folder}')
        for a in info.get('attachments',[]):
            name=safe_name(a.get('file_name','attachment')); key=name.casefold()
            if key in used: name=f'{a["id"]}-{name}'
            used.add(name.casefold()); output('attachments',folder/name,a['id'])
    return done,skipped,errors
