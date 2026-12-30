"""Experimental segmented audio recovery; standard library only."""
from legacy import tools, run, number, process
from repair_encoding import audio_options, progress
from suppress import detect, write_filtered
import wave, statistics, argparse, json, math, os, subprocess, tempfile, shutil, array, sys
from pathlib import Path
from datetime import datetime

def main():
    p=argparse.ArgumentParser(description='VideoRepair Test 09 - full audio recovery')
    p.add_argument('input',type=Path); p.add_argument('--output',type=Path,required=True)
    p.add_argument('--ffmpeg'); p.add_argument('--ffprobe'); p.add_argument('--stream',type=int,default=0,help='Audio stream ordinal, default 0'); p.add_argument('--segment',type=int,default=60); p.add_argument('--minimum',type=int,default=5); p.add_argument('--audio-bitrate',type=int,help='Original bitrate override in bits/s')
    a=p.parse_args(); src=a.input.resolve(); dst=a.output.resolve()/src.name
    if not src.is_file() or dst==src or dst.exists() or a.minimum<1 or a.segment<a.minimum: p.error('Use a single input file, new output file and valid segment lengths')
    ff,fp=[x[0] for x in tools(a)]; dst.parent.mkdir(parents=True,exist_ok=True)
    stem=Path.cwd()/('video_analysis_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f')); report=stem.with_suffix('.json')
    meta=json.loads(run([fp,'-v','error','-show_format','-show_streams','-of','json',str(src)]).stdout)
    audio=[s for s in meta['streams'] if s['codec_type']=='audio']; s=audio[a.stream]; rate=int(s['sample_rate']); ch=int(s['channels']); duration=number(meta['format']['duration']); origin=number(meta['format'].get('start_time')); codec=s['codec_name']; layout=s.get('channel_layout'); stride=ch*2
    bitrate=a.audio_bitrate or int(number(s.get('bit_rate')))
    if not bitrate:
        # Measure compressed packet payload, not container overhead.
        q=subprocess.Popen([fp,'-v','error','-select_streams',f'a:{a.stream}','-show_entries','packet=size','-of','csv=p=0',str(src)],stdout=subprocess.PIPE,text=True)
        total=sum(int(x.strip().split(',')[0]) for x in q.stdout if x.strip().split(',')[0].isdigit()); q.wait(); bitrate=round(total*8/duration) if duration else 0
    if not bitrate or duration<=0: p.error('Cannot determine original bitrate or duration; use --audio-bitrate if needed')
    codec,bitrate=audio_options(s,bitrate)
    a.start=0; a.end=duration
    if round(duration*rate)*stride >= 2**32-128: p.error("PCM exceeds WAV size limit in this test")
    if not 0<=a.start<a.end: p.error('Invalid excerpt range')
    info=dict(excerpt_start=a.start,excerpt_end=a.end,metrics=[],input=str(src),output=str(dst),stream=s,bitrate=bitrate,duration=duration,segments=[],status='RUNNING')
    def save(): report.write_text(json.dumps(info,indent=2),encoding='utf-8')
    save(); print(f'{codec}, {rate} Hz, {ch} channels, {bitrate} bit/s; duration {duration:.2f}s')
    with tempfile.TemporaryDirectory(dir=dst.parent) as tmp, stem.with_suffix('.log').open('x',encoding='utf-8') as log:
        tmp=Path(tmp); pcm=tmp/'audio.pcm'; candidate=tmp/('candidate'+dst.suffix); rawwav=tmp/'raw.wav'; filtered=tmp/'filtered.wav'
        def decode(start,end):
            # Seek before target for decoder preroll. Preserve input timestamps;
            # shift target start to zero, trim preroll and fill timestamp gaps.
            seek=max(0,start-2); n=round(end*rate)-round(start*rate)
            filt=f'atrim=start={origin+start:.9f}:end={origin+end:.9f},asetpts=PTS-({origin+start:.9f})/TB,aresample={rate}:async=1:first_pts=0,apad=whole_len={n},atrim=end_sample={n}'
            cmd=[ff,'-nostdin','-hide_banner','-v','warning','-ss',str(seek),'-copyts','-err_detect','ignore_err','-i',str(src),'-map',f'0:{s["index"]}','-vn','-sn','-dn','-af',filt,'-t',str(end-start),'-ac',str(ch),'-ar',str(rate),'-f','s16le','pipe:1']
            r=subprocess.run(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE); log.write(f'\n{start:.3f}-{end:.3f}\n'+r.stderr.decode('utf-8','replace')); raw=r.stdout[:n*stride]; raw=raw[:len(raw)//stride*stride]; raw+=bytes(n*stride-len(raw))
            # Score non-silent 100ms blocks; this is a heuristic, not proof of recovered speech.
            block=max(1,rate//10)*stride
            def activity(data):
                values=array.array('h'); values.frombytes(data)
                if sys.byteorder!='little': values.byteswap()
                return max((abs(v) for v in values),default=0)>32
            active=[activity(raw[i:i+block]) for i in range(0,len(raw),block)]
            errors=len(r.stderr.splitlines()); info['segments'].append(dict(start=start,end=end,exit=r.returncode,diagnostics=errors,active_blocks=sum(active),blocks=len(active)))
            if end-start>=2*a.minimum and (errors or r.returncode or sum(active)<0.8*len(active)):
                mid=round((start+end)/2*rate)/rate; alternative=decode(start,mid)+decode(mid,end)
                info['segments'][-1].setdefault('comparison_note','See parent comparison records')
                info.setdefault('comparisons',[]).append(dict(start=start,end=end, differing_blocks=sum(raw[i:i+block]!=alternative[i:i+block] for i in range(0,len(raw),block)),blocks=len(active)))
                # Preserve existing audible blocks, only fill silent blocks from fresh decoders.
                raw=b''.join(raw[i:i+block] if active[j] else alternative[i:i+block] for j,i in enumerate(range(0,len(raw),block)))
            return raw
        def metrics(raw,start):
            # One-second windows; per-channel temporal differences avoid stereo interleave artifacts.
            for i in range(0,len(raw),rate*stride):
                v=array.array('h'); v.frombytes(raw[i:i+rate*stride])
                if sys.byteorder!='little': v.byteswap()
                if not v: continue
                n=len(v); energy=sum(x*x for x in v); diff=sum((v[j]-v[j-ch])**2 for j in range(ch,n)); rms=math.sqrt(energy/n)
                crossings=sum((v[j]>=0)!=(v[j-ch]>=0) for j in range(ch,n))
                info['metrics'].append(dict(time=start+i/(rate*stride),rms_dbfs=round(20*math.log10(max(rms,1)/32768),2),peak=max(map(abs,v)),clipped_fraction=sum(abs(x)>=32760 for x in v)/n,zero_crossing_fraction=crossings/max(1,n-ch),difference_energy_ratio=diff/max(1,energy)))
        with rawwav.open('xb') as wavfile, wave.open(wavfile,'wb') as out:
            out.setnchannels(ch); out.setsampwidth(2); out.setframerate(rate)
            start=a.start
            while start<a.end:
                end=min(a.end,start+a.segment); raw=decode(start,end); metrics(raw,start); out.writeframes(raw)
                print(f'Audio recovery: {end:.1f}/{duration:.1f}s ({end/duration:.1%})',flush=True); save(); progress(end/duration*100); start=end
        info['muted_ranges']=detect(info['metrics'],info['segments']); save()
        print('Muted ranges:',info['muted_ranges'],flush=True)
        write_filtered(rawwav,filtered,info['muted_ranges'],0)
        rawwav.unlink()
        progress(0)
        cmd=[ff,'-nostdin','-hide_banner','-v','warning','-i',str(src),'-i',str(filtered)]
        for st in meta['streams']: cmd+=['-map','1:a:0' if st['index']==s['index'] else f'0:{st["index"]}']
        cmd+=['-map_metadata','0','-map_chapters','0','-c','copy',f'-c:a:{a.stream}',codec,*([f'-b:a:{a.stream}',str(bitrate)] if codec!='flac' else []),f'-ar:a:{a.stream}',str(rate),f'-ac:a:{a.stream}',str(ch)]
        if layout: cmd += [f'-channel_layout:a:{a.stream}',layout]
        if codec=='aac' and s.get('profile')=='LC': cmd+= [f'-profile:a:{a.stream}','aac_low']
        for k,v in s.get('tags',{}).items():
            if k.lower() not in ('duration','bps','number_of_frames','number_of_bytes','encoder') and not k.lower().startswith('_statistics'): cmd += [f'-metadata:s:a:{a.stream}',f'{k}={v}']
        disp='+'.join(k for k,v in s.get('disposition',{}).items() if v); cmd += [f'-disposition:a:{a.stream}',disp or '0']
        print('Final remux (video stream copy)',flush=True)
        info['remux']=process(cmd+['-progress','pipe:1','-nostats',str(candidate)],duration,log); save()
        if info['remux']['exit']==0 and candidate.exists():
            check=run([ff,'-nostdin','-hide_banner','-v','info','-i',str(candidate),'-map',f'0:a:{a.stream}','-af','silencedetect=n=-60dB:d=2','-f','null','-']); log.write(check.stderr)
            info['validation_exit']=check.returncode; info['silence_events']=[l for l in check.stderr.splitlines() if 'silence_start:' in l or 'silence_end:' in l]
            probe=run([fp,'-v','error','-show_format','-show_streams','-show_chapters','-of','json',str(candidate)])
            if probe.returncode==0:
                output=json.loads(probe.stdout); info['output_metadata']=output
                sig=lambda streams:[(st.get('codec_type'),st.get('codec_name'),st.get('width'),st.get('height'),st.get('channels'),st.get('sample_rate')) for st in streams]
                info['stream_signature_matches']=sig([dict(st,codec_name=codec) if st['index']==s['index'] else st for st in meta['streams']])==sig(output['streams'])
                info['duration_difference']=number(output['format'].get('duration'))-duration
                if check.returncode==0 and info['stream_signature_matches'] and abs(info['duration_difference'])<2:
                    with dst.open('xb') as out,candidate.open('rb') as inp: shutil.copyfileobj(inp,out)
                    info['status']='AUDIO_REPAIR_REVIEW'
        if info['status']=='RUNNING': info['status']='FAILED'
        save(); print(info['status'],report)
if __name__=='__main__': main()
