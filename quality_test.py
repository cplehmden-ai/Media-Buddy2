"""Seven quality levels from one losslessly extracted, keyframe-aligned sample."""
from app_paths import DATA_ROOT
from pathlib import Path
import json, random, tempfile, shutil, re, time
from datetime import datetime
from configuration_store import effective
from log_manager import debug_logging_enabled, should_log, _redact
from ffmpeg_manager import discover_from_config, probe_json, run_tool, run_ffmpeg, FFmpegCancelled, set_cancel_event
from recode_file import recode_file
from recode_mission import make_mission
from recode_controller import VIDEO_EXT
from video_output_policy import effective_suffix
ROOT = DATA_ROOT
MARK='_QualityTest_'

def sources(folder):
    return sorted((p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXT|{'.divx','.wtv','.dvr-ms'} and MARK.casefold() not in p.name.casefold()),key=lambda p:p.name.casefold())

def sample_start(tools, src, duration, origin):
    if duration<=30:return 0.0
    wanted=min(duration-30,random.uniform(.4,.6)*duration)
    # Seek near the requested position, then select an actual video keyframe.
    raw=run_tool(tools.ffprobe,['-v','error','-select_streams','v:0','-read_intervals',f'{wanted:.6f}%+45','-show_packets','-show_entries','packet=pts_time,flags','-of','json',str(src)])
    keys=[float(p['pts_time'])-origin for p in json.loads(raw.stdout).get('packets',[]) if 'K' in p.get('flags','') and p.get('pts_time') not in (None,'N/A')]
    valid=[k for k in keys if 0<=k<=duration-30]
    if not valid: raise ValueError('No suitable keyframe near sample position')
    return min(valid,key=lambda k:abs(k-wanted))

def batch(folder, progress, phase, stop, immediate):
    files=sources(folder); total=len(files)*7; done=failed=0; cancelled=False
    logdir=ROOT/'Log'; logdir.mkdir(parents=True, exist_ok=True)
    logfile=logdir/f'quality_test_{datetime.now():%Y-%m-%d_%H-%M-%S_%f}.log'
    cfg=effective(ROOT/'Media-Buddy.json'); opt=cfg['Recode']; opt['AutoQualityStepDown']=False; opt['VideoMode']='recode'; opt['ForceStreamCopy']=False; opt['ForceAudioRecode']=False; opt.setdefault('Cutlist',{})['Enabled']=False
    debug=debug_logging_enabled(cfg)
    set_cancel_event(immediate)
    try:
        with logfile.open('x',encoding='utf-8') as f, tempfile.TemporaryDirectory(prefix='mb-quality-') as tmp:
            def log(s):
                if should_log(s,debug):
                    f.write(_redact(s)+'\n'); f.flush()
            log(f"Logging: {'DEBUG' if debug else 'NORMAL'}")
            config=Path(tmp)/'config.json'; config.write_text(json.dumps(cfg,ensure_ascii=False),encoding='utf-8'); tools=discover_from_config(config)
            for i,src in enumerate(files):
                if stop() or immediate.is_set():cancelled=True; break
                try:
                    phase(-1); progress(i*7,total,src.name)
                    info=probe_json(tools,src); video=next(s for s in info['streams'] if s['codec_type']=='video' and not s.get('disposition',{}).get('attached_pic'))
                    duration=float(info['format']['duration']); origin=float(info['format'].get('start_time',0)); start=sample_start(tools,src,duration,origin)
                    length=min(30,duration-start); stamp=f'{int(start)//3600:02d}-{int(start)//60%60:02d}-{int(start)%60:02d}'
                    with tempfile.TemporaryDirectory(prefix='mb-quality-',dir=tmp) as work:
                        # Keep the compressed source streams; use MP4 for DV profile 20.
                        clip=Path(work)/('sample.mp4' if effective_suffix(cfg,video)=='.mp4' and src.suffix.lower() in ('.mp4','.mov','.m4v') else 'sample.mkv')
                        log(f'{src}: start={start:.6f}, length={length:.6f}')
                        rawclip=clip.with_name('raw'+clip.suffix)
                        run_ffmpeg(tools,['-ss',f'{start+(.25 if start else 0):.6f}','-copyts','-i',str(src),'-to',f'{origin+start+length:.6f}','-map','0','-map_chapters','-1','-c','copy','-avoid_negative_ts','disabled',str(rawclip)])
                        packet=run_tool(tools.ffprobe,['-v','error','-select_streams','v:0','-read_intervals','%+#1','-show_packets','-show_entries','packet=pts_time,flags','-of','json',str(rawclip)])
                        first=json.loads(packet.stdout)['packets'][0]; actual=float(first['pts_time'])-origin
                        if 'K' not in first.get('flags','') or abs(actual-start)>.05:raise ValueError('Sample did not start at selected keyframe')
                        stamp=f'{int(max(0,actual))//3600:02d}-{int(max(0,actual))//60%60:02d}-{int(max(0,actual))%60:02d}'
                        log(f'Actual sample start: {actual:.6f}')
                        run_ffmpeg(tools,['-i',str(rawclip),'-map','0','-c','copy','-avoid_negative_ts','make_zero',str(clip)])
                        ci=probe_json(tools,clip); cv=next(s for s in ci['streams'] if s['codec_type']=='video' and not s.get('disposition',{}).get('attached_pic'))
                        if abs(float(ci['format']['duration'])-length)>2:raise ValueError('Sample duration differs from requested length')
                        if video.get('color_transfer') in ('smpte2084','arib-std-b67') and cv.get('color_transfer')!=video.get('color_transfer'):raise ValueError('HDR transfer metadata changed during extraction')
                        if any('DOVI' in str(x.get('side_data_type','')).upper() for x in video.get('side_data_list',[])) and not any('DOVI' in str(x.get('side_data_type','')).upper() for x in cv.get('side_data_list',[])):raise ValueError('Dolby Vision metadata missing after extraction')
                        suffix=effective_suffix(cfg,cv); base=f'{src.stem}{MARK}{stamp}'; n=1
                        while any((folder/f'{base}_Q{q}{suffix}').exists() for q in range(1,8)):
                            n+=1; base=f'{src.stem}{MARK}{stamp}_{n:02d}'
                        for q in range(1,8):
                            if immediate.is_set():raise FFmpegCancelled('Cancelled')
                            progress(i*7+q-1,total,f'{src.name} | Q{q}'); phase(-1)
                            dst=folder/f'{base}_Q{q}{suffix}'; staged=Path(work)/dst.name
                            try:
                                t=time.monotonic(); mission=make_mission(clip,staged,video_mode='recode',audio_mode=opt.get('AudioMode','recode'),quality_level=q)
                                result=recode_file(clip,staged,config_path=config,mission=mission,on_plan=log,on_progress=lambda d:phase(int(float(d['percent'])) if d.get('percent') is not None else -1))
                                if result.get('quality_mode')=='copy':raise ValueError('Safety policy prevented video re-encoding')
                                with dst.open('xb') as out:
                                    try:
                                        with staged.open('rb') as inp:shutil.copyfileobj(inp,out)
                                    except BaseException:
                                        out.close(); dst.unlink(missing_ok=True); raise
                                done+=1; log(f'Q{q}: {dst.name}; {dst.stat().st_size} bytes; {time.monotonic()-t:.2f}s; {result.get("quality_parameter")}')
                            except FFmpegCancelled:raise
                            except Exception as e:failed+=1; log(f'Q{q} ERROR: {e}')
                            progress(i*7+q,total,'')
                except FFmpegCancelled:cancelled=True; break
                except Exception as e:failed+=7; log(f'{src}: ERROR: {e}'); progress((i+1)*7,total,'')
            cancelled=cancelled or stop() or immediate.is_set(); log(f'Completed={done}; errors={failed}; cancelled={cancelled}')
    finally:set_cancel_event(None)
    return done,failed,cancelled,str(logfile)
