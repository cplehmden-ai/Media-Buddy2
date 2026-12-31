"""VideoRepair Test 13: conservative video decode and CFR repair preview."""
from app_paths import DATA_ROOT
from repair_encoding import video_options, progress
import argparse, json, os, subprocess, tempfile
from pathlib import Path
from datetime import datetime
from fractions import Fraction

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('input',type=Path); p.add_argument('--output',required=True,type=Path); p.add_argument('--ffmpeg'); p.add_argument('--ffprobe'); a=p.parse_args()
    cfg=DATA_ROOT / 'Media-Buddy.json'; data=json.loads(cfg.read_text(encoding='utf-8-sig')) if cfg.exists() else {}
    def tool(n):
        v=getattr(a,n) or (data.get('Tools') or {}).get(n) or data.get('FFmpeg_Path')
        if not v: return n
        q=Path(v).expanduser(); q=q if q.is_absolute() else cfg.parent/q
        if q.is_dir() or (q.is_file() and q.stem.lower()!=n): q=(q if q.is_dir() else q.parent)/(n+('.exe' if os.name=='nt' else ''))
        return str(q)
    ff,fp=tool('ffmpeg'),tool('ffprobe')
    if not a.input.exists(): p.error('Input does not exist')
    files=[a.input] if a.input.is_file() else sorted(x for x in a.input.iterdir() if x.is_file() and x.suffix.lower() in {'.mkv','.mp4','.avi','.mov','.ts','.m2ts','.mpg','.mpeg','.webm','.wmv','.m4v','.flv','.divx','.vob'})
    if not files: p.error('No videos found')
    a.output.mkdir(parents=True,exist_ok=True)
    out=Path.cwd()/('video_preview_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f')); out.mkdir()
    report=[]
    def run(cmd):
        r=subprocess.run(cmd,capture_output=True,text=True,encoding='utf-8',errors='replace')
        with (out/'preview.log').open('a',encoding='utf-8') as f: f.write('\n'+subprocess.list2cmdline(cmd)+'\n'+r.stderr+'\n')
        return r
    def probe(path):
        r=run([fp,'-v','error','-show_streams','-show_format','-of','json',str(path)])
        if r.returncode: raise RuntimeError(r.stderr)
        return json.loads(r.stdout)
    def audiohash(path):
        r=run([ff,'-nostdin','-v','error','-i',str(path),'-map','0:a?','-c','copy','-f','streamhash','-hash','sha256','-'])
        return r.stdout.strip() if r.returncode==0 else None
    for path in files:
        entry={'input':str(path)}; report.append(entry); print(path.name,flush=True)
        try:
            target=a.output/(path.stem+'_Test13.mkv')
            if target.exists(): raise RuntimeError('Output exists: '+str(target))
            meta=probe(path); vs=[s for s in meta['streams'] if s['codec_type']=='video' and not s.get('disposition',{}).get('attached_pic')]
            if len(vs)!=1: raise RuntimeError('Test requires exactly one video stream')
            v=vs[0]; rate=Fraction(v['r_frame_rate']); start=float(v.get('start_time',0)); duration=float(meta['format']['duration']); origin=float(meta['format'].get('start_time',0)); end=origin+duration
            if rate<=0 or rate>240 or end<=start: raise RuntimeError('Unsupported timeline')
            if v.get('color_transfer') in ('smpte2084','arib-std-b67') or any('DOVI' in str(s) for s in v.get('side_data_list',[])): raise RuntimeError('HDR/DV excluded from preview test')
            # CFR preview: fps fills timestamp gaps; tpad fills missing tail, trim bounds output.
            filt=f'fps=fps={rate}:start_time={start}:round=near,tpad=stop_mode=clone:stop_duration={duration},trim=end={end}'
            entry.update(rate=str(rate),source_duration=duration,video_start=start,filter=filt)
            with tempfile.TemporaryDirectory(dir=a.output) as td:
                tmp=Path(td)/'preview.mkv'
                entry['encoder_attempts']=[]
                for encoder, options in video_options(ff,v):
                    tmp.unlink(missing_ok=True)
                    r=run([ff,'-nostdin','-hide_banner','-loglevel','warning','-threads','1','-copyts','-i',str(path),'-map','0','-c','copy',*options,'-filter:v:0',filt,'-fps_mode:v:0','passthrough','-avoid_negative_ts','disabled',str(tmp)])
                    entry['encoder_attempts'].append({'encoder':encoder,'options':options,'exit':r.returncode})
                    if not r.returncode and tmp.exists(): break
                else: raise RuntimeError('No usable repair encoder')
                entry['encode_exit']=r.returncode
                if r.returncode or not tmp.exists(): raise RuntimeError('Encode failed')
                m=probe(tmp); check=run([ff,'-nostdin','-v','error','-i',str(tmp),'-map','0:v:0','-an','-f','null','-']); entry.update(validation_exit=check.returncode,validation_diagnostics=check.stderr,output_duration=float(m['format']['duration']))
                entry['duration_difference']=entry['output_duration']-duration
                h1,h2=audiohash(path),audiohash(tmp); entry['audio_hash_matches']=h1 is not None and h1==h2
                entry['output_video']=[s for s in m['streams'] if s['codec_type']=='video'][0]
                if check.returncode or check.stderr.strip(): raise RuntimeError('Output video validation failed')
                if any(s['codec_type']=='audio' for s in meta['streams']) and not entry['audio_hash_matches']: raise RuntimeError('Audio payload verification failed')
                if abs(entry['duration_difference'])>max(.1,2/float(rate)): raise RuntimeError('Duration mismatch')
                with target.open('xb') as dest, tmp.open('rb') as src:
                    import shutil; shutil.copyfileobj(src,dest)
                entry.update(status='PREVIEW_REVIEW',output=str(target))
        except Exception as e: entry.update(status='FAILED',error=str(e)); print(str(e),flush=True)
        (out/'preview.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    print('Report:',out)
if __name__=='__main__': main()
