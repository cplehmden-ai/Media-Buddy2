"""Read-only output preflight shared by the batch and writer."""

def output_plan(path,cfg,stem=None):
    stem=path.stem if stem is None else stem
    if cfg['Master']:
        yield None, None, path.parent/'Master'/(stem+'.jxl')
    for prefix,key in (('', 'Color'),('SW_','BW'),('Sepia_','Sepia')):
        if cfg[key]:
            for w,h in dict.fromkeys(map(tuple,cfg['Sizes'])):
                if w and h:
                    yield prefix,(w,h),path.parent/(prefix+f'{w}x{h}')/(stem+'.jpg')

def existing_output(target):
    parent=target.parent
    if parent.is_symlink() or getattr(parent,'is_junction',lambda:False)():
        raise ValueError(f'Linked output directory: {parent}')
    if parent.exists() and not parent.is_dir():
        raise ValueError(f'Invalid output directory: {parent}')
    if target.is_symlink():
        raise ValueError(f'Linked output file: {target}')
    if not target.exists(): return False
    if not target.is_file() or target.stat().st_size==0:
        raise ValueError(f'Invalid existing output (preserved): {target}')
    return True

def missing_outputs(path,cfg,log,stem=None):
    missing=[]
    for item in output_plan(path,cfg,stem):
        if existing_output(item[2]): log(f'Existing output preserved: {item[2]}')
        else: missing.append(item)
    return missing
