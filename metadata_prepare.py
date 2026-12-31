"""Offline creation of user-owned Kodi NFOs and optional video placeholders."""
from app_paths import DATA_ROOT
import nfo_header
from pathlib import Path
from datetime import date
import xml.etree.ElementTree as ET
from config_manager import ConfigManager


def prepare(folder, kind, title, year, premiered, id_type, id_value, ranges=(1,1,1,20), episode_label='Episode', stubs=True):
    from movie_scraper import clean_filename, target_movie_parts
    root = Path(folder)
    if not root.is_dir():
        raise ValueError('Target folder does not exist')
    title, id_type, id_value = title.strip(), id_type.strip(), id_value.strip()
    if not all((title,id_type,id_value)):
        raise ValueError('Title and both ID fields are required')
    if year and (not year.isdigit() or len(year)!=4 or int(year)==0):
        raise ValueError('Enter a four-digit year')
    if premiered:
        d=date.fromisoformat(premiered)
        if year and int(year)!=d.year:
            raise ValueError('Year and release date do not match')
        year=str(d.year)
    cfg=ConfigManager(DATA_ROOT, 'movie_scraper_config.json' if kind=='movie' else 'series_scraper_config.json')
    replacement=cfg.get('ReplaceChar',' ')
    def clean(s):
        result=clean_filename(s,replacement)
        if not result: raise ValueError('Empty file name')
        return result
    def info(tag):
        node=ET.Element(tag)
        ET.SubElement(node,'title').text=title
        if year: ET.SubElement(node,'year').text=year
        if premiered: ET.SubElement(node,'premiered').text=premiered
        ET.SubElement(node,'uniqueid',{'type':id_type.lower()}).text=id_value
        return node
    plan=[]
    def pair(base,node):
        plan.append((base.with_name(base.name+'.nfo'),node))
        if stubs: plan.append((base.with_name(base.name+'.stub'),None))
    naming=cfg.section('Filenaming').get('Rename',{})
    if kind=='movie':
        node=info('movie')
        parts=target_movie_parts(node,naming.get('Movie','{Title} ({Year})\\{Title}'),replacement)
        pair(root.joinpath(*parts),node)
    elif kind=='series':
        import series_scraper as ss
        ss.load_test15_config()
        a,b,c,d=ranges
        if not (0<=a<=b<=9999 and 0<=c<=d<=9999): raise ValueError('Invalid season or episode range')
        if (b-a+1)*(d-c+1)>10000: raise ValueError('Maximum 10000 episodes per run')
        series=root/clean(title)
        if root.name.casefold()==series.name.casefold(): series=root
        plan.append((series/'tvshow.nfo',info('tvshow')))
        for season in range(a,b+1):
            target=series/clean(ss.season_folder_name(season)) if ss.CREATE_SEASON_FOLDER else series
            for ep in range(c,d+1):
                node=ET.Element('episodedetails')
                label=f'{episode_label} {ep}'
                for tag,val in [('title',label),('showtitle',title),('season',str(season)),('episode',str(ep))]: ET.SubElement(node,tag).text=val
                pair(target/clean(ss.target_episode_stem([(season,ep)],label,node)),node)
    else: raise ValueError('Unknown media type')
    created=skipped=0; errors=[]
    for path,node in plan:
        try:
            path.parent.mkdir(parents=True,exist_ok=True)
            if path.suffix=='.stub' and any(path.with_suffix(ext).is_file() for ext in ('.mkv','.mp4','.avi','.mov','.ts','.m4v','.webm','.disc','.strm')):
                skipped+=1; continue
            if node is not None:
                ET.indent(node)
                data=nfo_header.serialize(node)
            else: data=b''
            with path.open('xb') as f: f.write(data)
            created+=1
        except FileExistsError: skipped+=1
        except OSError as exc: errors.append(f'{path}: {exc}')
    return created,skipped,errors
