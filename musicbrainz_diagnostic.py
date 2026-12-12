#!/usr/bin/env python3
"""Standalone MusicBrainz artist-MBID connection diagnostics, Media-Buddy V2 Test 60.
No private email, no credentials, no TLS verification bypass.
Usage: python musicbrainz_diagnostic.py
       python musicbrainz_diagnostic.py --artist "ABBA"
"""
from __future__ import annotations
import argparse
import os
import random
from datetime import datetime, timezone
from pathlib import Path
import json
import platform
import re
import ssl
import sys
import time
from difflib import SequenceMatcher
from urllib.parse import urlsplit
import requests
from config_manager import ConfigManager
from musicbrainz_rate_limit import mb_get

URL = 'https://musicbrainz.org/ws/2/artist/'
DEFAULT_UA = 'Media-Buddy/2.0 (https://buddytools.de/media-buddy/)'
ARTISTS = ['ABBA', 'Alisha Popat', 'Anna Depenbusch', 'Ilse DeLange', 'Loi', 'Loren Allred', 'The BossHoss']

def clean(value):
    return re.sub(r'[^a-z0-9]+', '', str(value).casefold())

def rank_candidates(data, artist):
    ranked = []
    for item in data.get('artists') or []:
        names = [item.get('name', '')] + [a.get('name', '') for a in item.get('aliases') or []]
        similarity = max([SequenceMatcher(None, clean(artist), clean(n)).ratio() for n in names if n] or [0])
        ranked.append((similarity, int(item.get('score') or 0), item))
    ranked.sort(key=lambda row: (row[0], row[1]), reverse=True)
    return ranked


def plausible_candidates(ranked, artist):
    """All exact-name/alias matches count, regardless of MusicBrainz score."""
    exact = [row for row in ranked if row[0] >= .999]
    if len(exact) > 1:
        return exact[:5]
    # Fuzzy fallback: only genuinely close alternatives within a modest score gap.
    if len(ranked) > 1 and ranked[0][0] >= .95:
        near = [row for row in ranked if row[0] >= .95 and row[1] >= ranked[0][1] - 15]
        if len(near) > 1: return near[:5]
    return []


def is_ambiguous(ranked, artist=None):
    return bool(plausible_candidates(ranked, artist))


def escape_lucene(value):
    # A quoted Lucene phrase; escape reserved punctuation and backslashes.
    return re.sub(r'([\\+\-!(){}\[\]^"~*?:/|&])', r'\\\1', str(value)).strip()


def verify_recording(session, candidate, song, timeout, attempts, interval, max_wait):
    mbid = candidate.get('id')
    if not mbid or not song: return None
    query = f'recording:"{escape_lucene(song)}" AND arid:{mbid}'
    response, error = request_with_retries(session, candidate.get('name', ''), timeout,
        attempts, interval, max_wait, endpoint='recording', query=query)
    if response is None or response.status_code != 200:
        print(f'[TRACK CHECK] {candidate.get("name")} | status=unavailable | error={error or (response.status_code if response is not None else "none")}')
        return None
    try: recordings = response.json().get('recordings') or []
    except ValueError: return None
    best = max([SequenceMatcher(None, clean(song), clean(rec.get('title', ''))).ratio()
                for rec in recordings] or [0.0])
    confirmed = best >= .95
    print(f'[TRACK CHECK] {candidate.get("name")} | song={song} | title_similarity={best:.2f} | result={"confirmed" if confirmed else "not_found"}')
    return confirmed


def inspect_response(response, artist, song=None, session=None, timeout=None,
                     attempts=4, interval=2.0, max_wait=30.0):
    print(f'[HTTP] {response.status_code} {response.reason} | artist={artist} | final_host={urlsplit(response.url).hostname}')
    for name in ('Content-Type', 'Retry-After', 'Server', 'Via'):
        value = response.headers.get(name)
        if value: print(f'[HEADER] {name}: {value[:160]}')
    if response.status_code != 200:
        print('[RESPONSE] ' + re.sub(r'\s+', ' ', response.text[:220]).strip())
        return None
    try: data = response.json()
    except ValueError as exc:
        print(f'[ERROR] Non-JSON response: {exc}')
        return None
    ranked = rank_candidates(data, artist)
    for similarity, score, item in ranked[:5]:
        print(f'[CANDIDATE] {item.get("name")} | MBID={item.get("id")} | similarity={similarity:.2f} | MB_score={score} | type={item.get("type")}')
    if not ranked or ranked[0][0] < .95:
        print(f'[UNRESOLVED] No sufficiently exact match for {artist}')
        return None
    ambiguous = is_ambiguous(ranked, artist)
    best = ranked[0][2]
    verified = False
    status = 'ambiguous' if ambiguous else 'unique'
    if ambiguous and song and session:
        print(f'[AMBIGUOUS] {artist} | checking song={song}')
        # All exact-name candidates must be checked even when their MB scores
        # differ greatly. A unique recording match outranks the artist score.
        confirmed = []
        for similarity, score, candidate in plausible_candidates(ranked, artist):
            outcome = verify_recording(session, candidate, song, timeout, attempts, interval, max_wait)
            if outcome is True: confirmed.append(candidate)
        if len(confirmed) == 1:
            best = confirmed[0]; verified = True; status = 'track_verified'
            print(f'[TRACK VERIFIED] {artist} | MBID={best.get("id")}')
        else:
            status = 'ambiguous'
            print(f'[TRACK UNRESOLVED] {artist} | confirmed_candidates={len(confirmed)} | provisional MBID={best.get("id")}')
    elif ambiguous:
        print(f'[AMBIGUOUS] {artist} | no song provided; provisional selection')
    return {'artist': artist, 'matched_artist': best.get('name'), 'mbid': best.get('id'),
            'mb_score': best.get('score'), 'verified_by_track': verified,
            'match_status': status, 'checked_song': song if ambiguous and song else None}

CACHE_VERSION = 1
DEFAULT_CACHE = Path(__file__).resolve().parent / 'Cache' / 'musicbrainz_artist_mbids.json'


def load_cache(path):
    if not path.exists():
        return {}
    try:
        data=json.loads(path.read_text(encoding='utf-8'))
        if data.get('version') != CACHE_VERSION or not isinstance(data.get('artists'), dict):
            print('[CACHE] Unsupported format; starting with empty cache')
            return {}
        return data['artists']
    except (OSError, ValueError, TypeError) as exc:
        print(f'[CACHE] Could not read cache: {type(exc).__name__}: {exc}')
        return {}


def save_cache(path, artists):
    path.parent.mkdir(parents=True, exist_ok=True)
    payload={'version':CACHE_VERSION, 'artists':artists}
    temporary=path.with_name(path.name+'.tmp')
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    temporary.replace(path)


def request_with_retries(session, artist, timeout, attempts, interval, max_wait, clock=time.monotonic, sleep=time.sleep, endpoint='artist', query=None):
    for attempt in range(1, attempts+1):
        print(f'[SEARCH] {artist} | attempt={attempt}/{attempts}')
        try:
            response=mb_get(session, 'https://musicbrainz.org/ws/2/' + endpoint + '/', params={'query': query if query is not None else 'artist:"'+artist.replace('"','')+'"', 'fmt':'json','limit':5},timeout=timeout,allow_redirects=True)
        except requests.exceptions.SSLError as exc:
            print(f'[TLS_ERROR] {type(exc).__name__}: {exc}')
            return None, 'tls'
        except requests.exceptions.RequestException as exc:
            print(f'[NETWORK_ERROR] {type(exc).__name__}: {exc}')
            if attempt==attempts: return None, 'network'
            delay=min(max_wait, 3 * (2 ** (attempt-1)))
            print(f'[RETRY] Network error; waiting {delay:.1f}s')
            sleep(delay)
            continue
        if response.status_code not in (429, 503):
            return response, None
        print(f'[HTTP] {response.status_code} {response.reason} | artist={artist}')
        if attempt==attempts:
            print('[RETRY] Maximum attempts reached; continuing with next artist')
            return response, 'busy'
        retry_after=response.headers.get('Retry-After', '').strip()
        try: requested=float(retry_after)
        except ValueError: requested=0
        delay=min(max_wait, max(3 * (2 ** (attempt-1)), requested))
        print(f'[RETRY] Waiting {delay:.1f}s after HTTP {response.status_code}')
        sleep(delay)
    return None, 'unknown'


def main(argv=None):
    parser=argparse.ArgumentParser(description='MusicBrainz artist MBID diagnostics; no NFO changes')
    parser.add_argument('--artist', action='append', help='Search a specific artist (repeatable)')
    parser.add_argument('--song', help='Song title to cross-check ambiguous artist matches (requires one --artist)')
    parser.add_argument('--timeout', type=float, default=None, help='Override read timeout (seconds)')
    parser.add_argument('--refresh', action='store_true', help='Ignore cache and query MusicBrainz again')
    parser.add_argument('--no-cache', action='store_true', help='Do not read or write cache')
    parser.add_argument('--attempts', type=int, default=4, help='Maximum requests per artist (default 4)')
    parser.add_argument('--interval', type=float, default=2.0, help='Minimum interval between HTTP requests (default 2 seconds)')
    parser.add_argument('--max-wait', type=float, default=30.0, help='Maximum retry delay (default 30 seconds)')
    args=parser.parse_args(argv)
    if args.song and (not args.artist or len(args.artist) != 1):
        parser.error('--song requires exactly one --artist')
    if args.attempts<1 or args.interval<1.1 or args.max_wait<1:
        parser.error('--attempts >= 1, --interval >= 1.1, --max-wait >= 1 required')
    cfg=ConfigManager(Path(__file__).resolve().parent,'musicvideo_scraper_config.json')
    settings=cfg.section('MusicVideos')
    ua=settings.get('MusicBrainzUserAgent') or DEFAULT_UA
    print('[TEST] Media-Buddy V2 MusicBrainz diagnostics 63')
    print(f'[ENV] Python={platform.python_version()} | OpenSSL={ssl.OPENSSL_VERSION} | requests={requests.__version__}')
    print(f'[ENV] User-Agent={ua}')
    print(f'[ENV] HTTPS_PROXY configured={bool(os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy"))}')
    artists=list(dict.fromkeys(args.artist or ARTISTS))
    timeout=cfg.network_timeout()
    if args.timeout is not None:
        if args.timeout<=0: parser.error('--timeout must be positive')
        timeout=(timeout[0],args.timeout)
    cache={} if args.no_cache else load_cache(DEFAULT_CACHE)
    results=[]; last_request=0.0
    with requests.Session() as session:
        session.headers.update({'User-Agent':ua,'Accept':'application/json'})
        # Session wrapper guarantees rate limiting across retries AND different artists.
        original_get=session.get
        def throttled_get(*a, **kw):
            nonlocal last_request
            wait=args.interval-(time.monotonic()-last_request)
            if last_request and wait>0: time.sleep(wait)
            last_request=time.monotonic()
            return original_get(*a, **kw)
        session.get=throttled_get
        for artist in artists:
            key=clean(artist)
            if not args.refresh and not args.no_cache and key in cache:
                item=cache[key]
                # A cached 'unique' from older versions may hide identical-name
                # candidates. Recheck whenever a new song needs verification.
                song_already_checked = (item.get('match_status') == 'track_verified'
                                        and clean(item.get('checked_song') or '') == clean(args.song or ''))
                if item.get('mbid') and item.get('artist')==artist and (not args.song or song_already_checked):
                    print(f'[CACHE HIT] {artist} | MBID={item["mbid"]} | verified_by_track={item.get("verified_by_track",False)}')
                    results.append(item)
                    continue
            response,error=request_with_retries(session,artist,timeout,args.attempts,args.interval,args.max_wait)
            if response is not None:
                result=inspect_response(response,artist,song=args.song,session=session,timeout=timeout,attempts=args.attempts,interval=args.interval,max_wait=args.max_wait)
                if result:
                    results.append(result)
                    if not args.no_cache:
                        cache[key]=result
                        try: save_cache(DEFAULT_CACHE,cache)
                        except OSError as exc: print(f'[CACHE ERROR] {exc}')
                if response.status_code in (401,403):
                    print('[STOP] Access denied; stopping requests')
                    break
            if error=='tls':
                print('[STOP] TLS verification remains enabled; check antivirus, proxy, CA store and system clock')
                break
    print(f'[SUMMARY] {len(results)}/{len(artists)} artist MBIDs resolved')
    for item in results: print('[MBID] '+json.dumps(item,ensure_ascii=False))
    print(f'[CACHE] {"disabled" if args.no_cache else str(DEFAULT_CACHE)}')
    return 0 if len(results)==len(artists) else 1

if __name__=='__main__':
    from log_manager import run_with_file_logging
    sys.exit(run_with_file_logging(main,sys.argv[1:],scraper_name='musicbrainz_diagnostic'))
