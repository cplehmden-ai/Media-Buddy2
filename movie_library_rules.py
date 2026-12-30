"""Test 282: read-only movie classification and routing.
No filesystem moves, no Kodi changes. Designed independently of an adapter.
"""
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
import re
import unicodedata
from typing import Optional

from library_paths import component, join_native, relative_parts, same_path
import nfo_reader


def valid_ids(data):
    if not isinstance(data,dict):return {}
    ids={}
    for key,val in data.items():
        key=str(key).casefold(); val=str(val or '').strip().casefold()
        if key=='imdb' and re.fullmatch(r'tt\d+',val):ids[key]=val
        elif key=='tmdb' and val.isdigit() and int(val)>0:ids[key]=str(int(val))
    return ids


def resolution_class(width,height):
    """Use actual encoded pixel dimensions (not displayed aspect or filename).
    Recognise cropped scope and 4:3 formats, and leave QHD separate from UHD.
    """
    if not width or not height:return None
    if width>=3200 or height>=1800:return '4K'
    if width>=2500 or height>=1300:return '1440'
    if width>=1400 or height>=900:return '1080'
    if width>=1100 or height>=650:return '720'
    return 'SD'


def positive(value):
    try:
        n=int(value)
        return n if n>0 else None
    except (ValueError,TypeError):return None


def video_stream(probe):
    streams=[s for s in (probe or {}).get('streams',[])
        if s.get('codec_type')=='video' and not s.get('disposition',{}).get('attached_pic')
        and positive(s.get('width')) and positive(s.get('height'))]
    return max(streams,key=lambda s:(bool(s.get('disposition',{}).get('default')),
                     positive(s['width'])*positive(s['height'])),default={})


def stereo_status(root,stream,path):
    hints=[]
    for k,v in stream.get('tags',{}).items():
        if k.casefold() in ('stereo_mode','stereomode'):hints.append(str(v))
    for side in stream.get('side_data_list',[]):
        if str(side.get('side_data_type','')).casefold()=='stereo 3d':
            hints.append(str(side.get('type','')))
    for e in root.findall('.//stereomode'):
        hints.append(e.text or '')
    mono={'mono','2d','monoscopic','none','0'}
    stereo={'left_right','right_left','top_bottom','bottom_top','side by side',
            'side by side (inverted)','top and bottom','frame alternate','frame_alternate',
            'split_vertical','split_horizontal','row_interleaved','col_interleaved',
            'checkerboard','anaglyph','mvc','sbs','tab','hsbs','htab'}
    values={v.strip().casefold() for v in hints if v.strip()}
    if values & stereo or Path(path).suffix.casefold()=='.mk3d':return True
    if values & mono:return False
    return None


@dataclass(frozen=True)
class MovieFacts:
    title:str
    ids:dict
    year:Optional[int]
    genres:tuple
    tags:tuple
    width:Optional[int]
    height:Optional[int]
    resolution:Optional[str]
    stereo:Optional[bool]


def read_movie(nfo,video,probe=None):
    root=nfo_reader.parse(nfo).getroot()
    if root.tag!='movie':raise ValueError('Not a movie NFO')
    candidates={}
    for node in root.findall('uniqueid'):
        key=(node.get('type') or '').casefold()
        found=valid_ids({key:node.text})
        if key in candidates and found.get(key) and candidates[key]!=found[key]:
            raise ValueError('Conflicting movie IDs in NFO')
        candidates.update(found)
    for key,tag in (('imdb','imdbid'),('imdb','imdbnumber'),('imdb','id'),('tmdb','tmdbid')):
        if key not in candidates:candidates.update(valid_ids({key:root.findtext(tag)}))
    year=positive(root.findtext('year'))
    if year is None:
        m=re.match(r'(\d{4})-',root.findtext('premiered') or '')
        if m:year=positive(m.group(1))
    stream=video_stream(probe)
    w=positive(stream.get('width'));h=positive(stream.get('height'))
    return MovieFacts((root.findtext('title') or Path(video).stem).strip(),
           candidates,year,tuple((e.text or '').strip() for e in root.findall('genre') if (e.text or '').strip()),
           tuple((e.text or '').strip() for e in root.findall('tag') if (e.text or '').strip()),
           w,h,resolution_class(w,h),stereo_status(root,stream,video))


@dataclass(frozen=True)
class Destination:
    source:str
    folders:tuple=()
    layout:str='folder'
    @property
    def path(self):
        return join_native(self.source,tuple(component(p) for p in self.folders),folder=True)


def inside(root,path):
    try:return relative_parts(root,path) is not None
    except ValueError:return False


# Common aliases are used only for routing, never for rewriting the NFO.
# Additional user-defined aliases can be passed independently of built-ins.
GENRE_GROUPS={
    'documentary':(
        'doku','dokus','doku film','dokufilm','doku filme','dokufilme',
        'dokumentation','dokumentationen','dokumentarfilm','dokumentarfilme','dokumentar',
        'documentary','documentaries','documentary film','documentary films','documentaire','documentaires',
        'documental','documentales','documentario','documentarios',
        'documentazione','documentario','documentari',
    ),
}


def norm_genre(value):
    text=unicodedata.normalize('NFKD',str(value)).casefold()
    text=''.join(c for c in text if not unicodedata.combining(c))
    return ' '.join(text.replace('-',' ').replace('–',' ').split())


def genre_values(values):
    # Older NFOs sometimes combine multiple genres in one tag. Keep the
    # whole label as well as separate labels. Never split the literal '&'.
    result=set()
    for value in values:
        result.add(norm_genre(value))
        result.update(norm_genre(v) for v in re.split(r'[,;|/]',str(value)) if v.strip())
    return result


def genre_matches(patterns,values,groups=None):
    if not patterns:return True
    choices=genre_values(values)
    aliases={key:tuple(norm_genre(v) for v in members)
             for key,members in (groups or GENRE_GROUPS).items()}
    for pattern in patterns:
        pat=norm_genre(pattern)
        if any(fnmatchcase(v,pat) for v in choices):return True
        # A rule using an exact alias recognises other spellings in its group.
        # Avoid fuzzy substrings like "mockumentary", which is not documentary.
        for key,members in aliases.items():
            family={norm_genre(key),*members}
            if pat in family and choices&family:return True
    return False


@dataclass(frozen=True)
class Rule:
    name:str
    destination:Destination
    # Group is optional: existing films only change classification within
    # the configured group, unless the user explicitly overrides their aim.
    group:str=''
    resolutions:tuple=()
    genres:tuple=()
    tags:tuple=()
    min_year:Optional[int]=None
    max_year:Optional[int]=None
    stereo:Optional[bool]=None

    def matches(self,facts):
        def pattern_matches(patterns,values):
            return not patterns or any(fnmatchcase(v.casefold(),p.casefold()) for p in patterns for v in values)
        return (not self.resolutions or facts.resolution in self.resolutions) and \
            genre_matches(self.genres,facts.genres) and pattern_matches(self.tags,facts.tags) and \
            (self.min_year is None or facts.year is not None and facts.year>=self.min_year) and \
            (self.max_year is None or facts.year is not None and facts.year<=self.max_year) and \
            (self.stereo is None or facts.stereo is self.stereo)


@dataclass(frozen=True)
class Plan:
    action:str  # 'new', 'keep', 'relocate', 'ask', 'protected'
    destination:Optional[Destination]
    reason:str


def route_movie(facts,rules,existing_paths=(),excluded_sources=(),override=None):
    """Resolve a safe proposed category, not an actual move.
    No name-only identity matches: the caller supplies validated DB paths.
    """
    for r in rules:
        # Validate all destinations before selection and never allow protected targets.
        dest=r.destination.path
        if r.destination.layout not in ('folder','flat'):
            raise ValueError('Invalid movie folder layout')
        if any(inside(p,dest) for p in excluded_sources):
            raise ValueError('Rule targets an excluded source')
        if r.min_year is not None and r.max_year is not None and r.min_year>r.max_year:
            raise ValueError('Invalid year range')
    paths=[]
    for path in existing_paths:
        if not any(same_path(path,old) for old in paths):paths.append(path)
    if any(inside(excluded,path) for excluded in excluded_sources for path in paths):
        return Plan('protected',None,'matched film is in a protected source')
    if len(paths)>1:return Plan('ask',None,'multiple existing movie paths')
    if override is not None:
        if any(inside(p,override.path) for p in excluded_sources):
            return Plan('protected',None,'manual target is a protected source')
        return Plan('relocate' if paths and not inside(override.path,paths[0]) else 'keep' if paths else 'new',override,'manual target')
    if not paths:
        for rule in rules:
            if rule.matches(facts):return Plan('new',rule.destination,rule.name)
        return Plan('ask',None,'no rule matches the new film')
    # Identify the known current filing category by most-specific root.
    old=paths[0]
    matches=[r for r in rules if inside(r.destination.path,old)]
    if not matches:return Plan('keep',None,'existing path, no filing group configured')
    # Use lexical component depth, independent of path encoding and string length.
    from library_paths import split_native
    depth=max(len(split_native(r.destination.path)[1]) for r in matches)
    matches=[r for r in matches if len(split_native(r.destination.path)[1])==depth]
    groups={r.group for r in matches}
    if len(groups)!=1 or not next(iter(groups)):
        return Plan('keep',None,'existing filing category is fixed or ambiguous')
    group=next(iter(groups))
    for rule in rules:
        if rule.group==group and rule.matches(facts):
            if inside(rule.destination.path,old):return Plan('keep',rule.destination,rule.name)
            return Plan('relocate',rule.destination,rule.name)
    return Plan('keep',None,'no replacement rule matches in the current group')
