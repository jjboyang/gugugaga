"""Resolve QQ Music public shares to the song MID required by QQMusicIE."""
from __future__ import annotations

from http.client import HTTPException
import json
import re
import unicodedata
from urllib.parse import parse_qs

from pet.explore.exploration import read_url, within_website
from pet.explore.exploration_pictures import _PublicHTTPSConnection
from pet.explore.exploration_video import MEDIA_USER_AGENT


SONG_PATH = re.compile(r"/n/(?:ryqq(?:_v2)?/songDetail|yqq/song)/([a-z0-9]{5,30})(?:\.html)?/?", re.I)
MOBILE_PAGE = re.compile(r"/(?:play)?song(?:\.html)?/?$", re.I)
MAX_RESPONSE = 768 * 1024


def song_key(url):
    """Return only a song identifier. Album IDs and share codes are unrelated."""
    parts = read_url(url)
    if (not parts or parts.scheme != "https" or parts.port not in (None, 443)
            or not within_website(parts.hostname, "y.qq.com")):
        return ""
    if match := SONG_PATH.fullmatch(parts.path):
        return match[1]
    params = {k.casefold(): v[0] for k, v in parse_qs(parts.query).items()}
    for name in ("songmid", "song_mid", "songid", "song_id", "mid", "id"):
        if name in ("mid", "id") and not MOBILE_PAGE.search(parts.path):
            continue
        value = params.get(name, "")
        if re.fullmatch(r"[a-zA-Z0-9]{5,30}", value):
            return value
    return ""


def track_url(mid):
    if isinstance(mid, str) and re.fullmatch(r"[A-Za-z0-9]{5,30}", mid) and not mid.isdigit():
        return "https://y.qq.com/n/ryqq/songDetail/" + mid
    return ""


def _catalog(module, method, params, cancelled):
    """One bounded, anonymous lookup on QQ Music itself. Do not forward the chat."""
    if cancelled.is_set():
        return {}
    body = json.dumps({"comm": {"ct": 24, "cv": 0, "format": "json", "uin": 0},
                       "req_0": {"module": module, "method": method, "param": params}}).encode()
    connection = _PublicHTTPSConnection("u.y.qq.com", 443, timeout=4)
    try:
        connection.request("POST", "/cgi-bin/musicu.fcg", body=body, headers={
            "User-Agent": MEDIA_USER_AGENT, "Content-Type": "application/json", "Referer": "https://y.qq.com/",
        })
        response = connection.getresponse()
        if response.status != 200 or cancelled.is_set():
            return {}
        raw = response.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE or cancelled.is_set():
            return {}
        result = json.loads(raw)
        request = result.get("req_0") if isinstance(result, dict) and not result.get("code") else None
        if isinstance(request, dict) and not request.get("code") and isinstance(request.get("data"), dict):
            return request["data"]
    except (OSError, HTTPException, ValueError, RecursionError):
        pass
    finally:
        connection.close()
    return {}


def _name(value):
    if not isinstance(value, str):
        return ""
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _artist(value):
    return re.sub(r"\s*\([^()]+\)$", "", _name(value))


def _matches(track, title, artist):
    # Only strip a translated artist alias. Keep live/remix qualifiers in the title.
    names = track.get("singer")
    if not isinstance(names, list) or len(names) != 1 or not isinstance(names[0], dict):
        return False
    singer = _artist(names[0].get("name"))
    return (_name(track.get("title") or track.get("name")) == _name(title)
            and bool(singer) and singer == _artist(artist))


def lookup_track(song_id, title, artist, cancelled):
    """Never hand a numeric song ID to an extractor expecting an alphanumeric MID."""
    if song_id:
        if not re.fullmatch(r"[1-9][0-9]{0,11}", song_id):
            return ""
        data = _catalog("music.pf_song_detail_svr", "get_song_detail_yqq",
                        {"song_id": int(song_id), "song_type": 0}, cancelled)
        track = data.get("track_info")
        if isinstance(track, dict) and str(track.get("id")) == song_id:
            if url := track_url(track.get("mid")):
                return url
    if not title or not artist or cancelled.is_set():
        return ""
    singer = _artist(artist)
    data = _catalog("music.search.SearchCgiService", "DoSearchForQQMusicDesktop",
                    {"query": f"{title} {singer}", "num_per_page": 10, "page_num": 1, "search_type": 0}, cancelled)
    for field in ("body", "song", "list"):
        data = data.get(field) if isinstance(data, dict) else None
    if not isinstance(data, list):
        return ""
    matches = set()
    for track in data:
        if not isinstance(track, dict):
            continue
        if (str(track.get("id")) == song_id if song_id else _matches(track, title, artist)):
            if url := track_url(track.get("mid")):
                matches.add(url)
    return matches.pop() if len(matches) == 1 else ""


def search_songs(query, cancelled):
    """Return a bounded list of public catalog entries, never URLs from search results."""
    data = _catalog("music.search.SearchCgiService", "DoSearchForQQMusicDesktop",
                    {"query": query[:100], "num_per_page": 10, "page_num": 1, "search_type": 0}, cancelled)
    for key in ("body", "song", "list"):
        data = data.get(key) if isinstance(data, dict) else None
    found = {}
    for row in data[:10] if isinstance(data, list) else ():
        if not isinstance(row, dict) or not track_url(row.get("mid")):
            continue
        title, singers = row.get("title") or row.get("name"), row.get("singer")
        if not isinstance(title, str) or not isinstance(singers, list):
            continue
        artist = " / ".join(s["name"] for s in singers if isinstance(s, dict) and isinstance(s.get("name"), str))
        if all(x.strip() and x.isprintable() and len(x) <= 100 for x in (title, artist)):
            found[row["mid"]] = (row["mid"], title.strip(), artist.strip())
    return list(found.values())
