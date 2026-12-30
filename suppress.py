"""Conservative experimental detector; no absolute timestamps or peak values."""
from collections import Counter
import wave, array, sys

def detect(metrics, segments):
    def contiguous(a,b): return abs(b['time']-a['time']-1)<.01
    def errors(a,b): return any(s['start']<b and s['end']>a and s['diagnostics'] for s in segments)
    def support(m): return m['peak']>128 and m['zero_crossing_fraction']<=.03 and m['difference_energy_ratio']<=.015
    seeds=[]; i=0
    while i<len(metrics):
        j=i+1
        while j<len(metrics) and contiguous(metrics[j-1],metrics[j]) and metrics[j]['peak']==metrics[i]['peak']: j+=1
        block=metrics[i:j]
        if len(block)>=8 and block[0]['peak']>128 and errors(block[0]['time'],block[-1]['time']+1):
            seeds.append((i,j))
        i=j
    runs=[]
    for i,j in seeds:
        a,b=i,j
        # At most four seconds of adjacent supporting evidence on either side.
        while a>max(0,i-4) and contiguous(metrics[a-1],metrics[a]) and support(metrics[a-1]) and errors(metrics[a-1]['time'],metrics[a-1]['time']+1): a-=1
        while b<min(len(metrics),j+4) and contiguous(metrics[b-1],metrics[b]) and support(metrics[b]) and errors(metrics[b]['time'],metrics[b]['time']+1): b+=1
        start,end=metrics[a]['time'],metrics[b-1]['time']+1
        if runs and start<=runs[-1]['end']:
            runs[-1]['end']=max(end,runs[-1]['end']); runs[-1]['seconds']=runs[-1]['end']-runs[-1]['start']
            runs[-1]['seed_ranges'].append([metrics[i]['time'],metrics[j-1]['time']+1])
        else:
            runs.append(dict(start=start,end=end,seconds=end-start,seed_ranges=[[metrics[i]['time'],metrics[j-1]['time']+1]],reason='constant_nonzero_peak_with_decoder_diagnostics'))
    merged=[]
    for r in runs:
        if merged:
            prev=merged[-1]; a,b=prev['end'],r['start']
            if 0<b-a<=8 and all(errors(t,t+1) for t in range(round(a),round(b))):
                prev.setdefault('bridged_ranges',[]).append([a,b])
                prev['end']=r['end']; prev['seconds']=prev['end']-prev['start']
                prev['seed_ranges'].extend(r['seed_ranges'])
                continue
        merged.append(r)
    padded=[]
    for r in merged:
        r['detected_range']=[r['start'],r['end']]
        r['start']=max(metrics[0]['time'],r['start']-2)
        r['end']=min(metrics[-1]['time']+1,r['end']+1)
        r['seconds']=r['end']-r['start']
        if padded and r['start']<=padded[-1]['end']:
            prev=padded[-1]; prev['end']=max(prev['end'],r['end']); prev['seconds']=prev['end']-prev['start']; prev['seed_ranges'].extend(r['seed_ranges'])
        else: padded.append(r)
    return padded

def write_filtered(src,dst,runs,origin):
    with wave.open(str(src),'rb') as inp, dst.open('xb') as f, wave.open(f,'wb') as out:
        out.setparams(inp.getparams()); rate=inp.getframerate(); ch=inp.getnchannels(); total=inp.getnframes(); fade=max(1,round(rate*.01)); pos=0
        bounds=[(max(0,round((r['start']-origin)*rate)),min(total,round((r['end']-origin)*rate))) for r in runs]
        while pos<total:
            raw=inp.readframes(min(rate,total-pos)); v=array.array('h'); v.frombytes(raw)
            if sys.byteorder!='little': v.byteswap()
            n=len(v)//ch
            for a,b in bounds:
                for k in range(max(pos,a-fade),min(pos+n,b+fade)):
                    gain=0 if a<=k<b else (a-k)/fade if k<a else (k-b+1)/fade
                    gain=min(1,gain)
                    for c in range(ch): idx=(k-pos)*ch+c; v[idx]=round(v[idx]*gain)
            if sys.byteorder!='little': v.byteswap()
            out.writeframesraw(v.tobytes()); pos+=n
