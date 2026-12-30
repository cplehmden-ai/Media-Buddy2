"""Reinject saved HDR metadata into an existing encoded MKV, without recoding.

Supply converted P8.1 RPU data (not original P7 RPU) when using --p81.
Neither the encoded input nor the metadata files are modified.
"""
import argparse
import json
import os
from pathlib import Path
import tempfile
from ffmpeg_manager import discover
from hdr_pipeline import finish_hdr_best_effort, HDRPipelineError, _rpu_frame_count

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('encoded',type=Path,help='Existing MKV or .mkv.review')
    parser.add_argument('output',type=Path,help='New MKV filename; must not exist')
    parser.add_argument('--rpu',type=Path,help='Saved Dolby Vision RPU binary')
    parser.add_argument('--hdr10plus',type=Path,help='Saved HDR10+ JSON')
    parser.add_argument('--p81',action='store_true',help='Check P8.1 signaling (RPU must already be converted)')
    parser.add_argument('--ffmpeg',help='Override configured FFmpeg path')
    args=parser.parse_args()
    if not (args.rpu or args.hdr10plus):parser.error('Specify --rpu and/or --hdr10plus')
    if args.p81 and not args.rpu:parser.error('--p81 requires --rpu')
    for path in (args.encoded,args.rpu,args.hdr10plus):
        if path is not None and not path.is_file():parser.error(f'Input file not found: {path}')
    target=args.output.resolve()
    if target.suffix.lower()!='.mkv':parser.error('Output must have .mkv extension')
    if target.exists() or target.is_symlink():parser.error('Output already exists; choose a different filename')
    target.parent.mkdir(parents=True,exist_ok=True)
    root=Path(__file__).resolve().parent
    info={'dolby_vision':bool(args.rpu),'hdr10plus':bool(args.hdr10plus),
          'rpu':args.rpu,'hdr_json':args.hdr10plus,'convert_p7':args.p81}
    try:
        pair=discover(args.ffmpeg)
        print(f'FFmpeg: {pair.ffmpeg}\nFFprobe: {pair.ffprobe}\nNo video recoding will take place.',flush=True)
        source_count=None
        if args.rpu:
            try:source_count=_rpu_frame_count(root,args.rpu)
            except (HDRPipelineError,OSError,ValueError) as exc:print(f'WARNING: original RPU count not established: {exc}')
        with tempfile.TemporaryDirectory(prefix='mb-hdr-finish-',dir=target.parent) as tmp:
            candidate,result=finish_hdr_best_effort(args.encoded,info,pair.ffmpeg,pair.ffprobe,root,Path(tmp),
                source_count=source_count,reason='Manual metadata finishing; frame-to-metadata alignment may differ.')
            if not result['publishable']:
                target=target.with_name(target.name+'.review')
            if target.exists() or target.is_symlink():
                # Do not let a late filename conflict destroy a finished mux.
                import uuid
                target=target.with_name(f'{target.name}.{uuid.uuid4().hex[:12]}.review')
            os.replace(candidate,target)
            print(json.dumps(result,ensure_ascii=False,indent=2))
            print(f'Output retained: {target}')
            print('WARNING: Original picture-to-HDR-metadata alignment is not verified. Keep the original and inspect the output.')
            return 0 if result['publishable'] else 2
    except (HDRPipelineError,OSError,ValueError,RuntimeError) as exc:
        print(f'Finishing failed: {exc}. Original encoded video and supplied metadata remain unchanged.')
        return 1

if __name__=='__main__':
    raise SystemExit(main())
