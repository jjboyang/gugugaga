"""Parse an explicit share and read public video or music information."""
from __future__ import annotations

from dataclasses import replace
from html.parser import HTMLParser
from http.client import HTTPException
import json
import re
from urllib.parse import parse_qs, quote, urljoin

from pet.explore.exploration import read_url, video_page, within_website
from pet.explore.exploration_pictures import _PublicHTTPSConnection
from pet.explore.exploration_video import MEDIA_USER_AGENT, MusicUnavailable, collect_video, read_music_sample, timestamp_text
from pet.family.family_share_memory import SharedMessage, ShareReading
from pet.family.qq_music import lookup_track, song_key, track_url
from pet.family.shared_audio import describe_audio


LINK = re.compile(r"https?://[^\s<>「」『』【】。，“”！、；]+", re.IGNORECASE)
CLOCK = re.compile(r"(?<![\d:])(\d{1,3}):([0-5]\d)(?::([0-5]\d))?(?![\d:])")
MUSIC_LINE = re.compile(r"(?:分享\s*|^)([^《\r\n]{1,80}?)\s*的(?:单曲|歌曲|音乐)\s*《([^》]{1,120})》")
MAX_MESSAGE = 1200
MAX_PAGE = 768 * 1024
MAX_START_MS = 24 * 3600 * 1000


def compact(text, length):
    return " ".join(text.split())[:length] if isinstance(text, str) else ""


def shared_video_page(url):
    parts = read_url(url)
    if parts and parts.hostname == "m.bilibili.com":
        url = parts._replace(netloc="www.bilibili.com").geturl()
    return video_page(url)


def classify_link(url):
    parts = read_url(url)
    if not parts or parts.scheme not in {"http", "https"} or parts.port not in (None, 80, 443):
        return ""
    secure = parts._replace(scheme="https", netloc=parts.hostname).geturl()
    if shared_video_page(secure) or parts.hostname in {"b23.tv", "www.b23.tv"}:
        return "video"
    if within_website(parts.hostname, "y.qq.com"):
        return "music"
    return ""


def start_time(url, note):
    match = CLOCK.search(note)
    if match:
        first, second, third = match.groups()
        seconds = (int(first) * 60 + int(second)) if third is None else (
            int(first) * 3600 + int(second) * 60 + int(third))
        return min(seconds * 1000, MAX_START_MS)
    parts = read_url(url)
    if not parts:
        return None
    query = parse_qs(parts.query)
    raw = (query.get("t") or query.get("start") or [""])[0]
    if re.fullmatch(r"\d{1,7}s?", raw):
        return min(int(raw.removesuffix("s")) * 1000, MAX_START_MS)
    clock = re.fullmatch(r"(?:(\d{1,3})h)?(?:(\d{1,3})m)?(?:(\d{1,3})s)?", raw)
    if clock and raw:
        hours, minutes, seconds = [int(value or 0) for value in clock.groups()]
        return min((hours * 3600 + minutes * 60 + seconds) * 1000, MAX_START_MS)
    return None


NEXT_CLIP = re.compile(r"(?:继续|接着|往后|往下)(?:去)?[听看]|[听看](?:听|看)?(?:后面|下一段|下去)")


def media_request(kind, text):
    """Only replay an existing share for an action directed at this work."""
    if kind not in {"video", "music"}:
        return ""
    text = re.sub(r"\s+", "", text)
    if re.search(r"先别|不用|不必|别再|不要|不想|别去|别听|别看|如果|假如|我去|我来|我想听|我想看|我在|"
                 r"听我说|听听你|听你|听我的|听听我|你去听了|你去看了|听过|看过|我喜欢|我也想|我再听|我再看", text):
        return ""
    if match := NEXT_CLIP.search(text):
        return "audio" if "听" in match[0] else "video" if kind == "video" else ""
    if re.search(r"(?:去|再|继续|重新|接着|帮我|请你?|麻烦你|你来|试着)听|听听(?:看)?|听一(?:下|遍|段)|听下|听这首", text):
        return "audio"
    if kind == "video" and re.search(r"(?:去|再|继续|重新|接着|帮我|请你?|麻烦你|你来|试着)看|看一(?:下|遍)|看看|看下", text):
        return "video"
    if CLOCK.search(text) and re.search(r"旋律|曲调|配乐|调子", text):
        return "audio"
    if CLOCK.search(text) and re.search(r"听|看|这段|这里|这一段", text):
        return "audio" if kind == "music" or "听" in text else "video"
    return ""


def topic_from(text):
    text = CLOCK.sub(" ", LINK.sub(" ", text)).strip(" ，。！：；-")
    text = re.sub(r"^(?:我(?:特别|很|最近|平时)?(?:喜欢|爱看|爱听|爱|想看)|我想分享)", "", text)
    topic = compact(text.strip(" ，。！：；-"), 80)
    return "" if topic in {"这个", "这段", "这首", "的镜头", "的画面", "这一幕", "这首歌", "这个视频"} else topic


def parse_shared_message(text):
    text = text.strip()
    if not text or len(text) > MAX_MESSAGE:
        raise ValueError(f"写点想说的话，或贴一个链接（最多 {MAX_MESSAGE} 字）。")
    match = LINK.search(text)
    if not match:
        return SharedMessage(text, topic=topic_from(text))
    raw = match[0].rstrip("),）.！!：:；;】]")
    kind = classify_link(raw)
    if not kind:
        raise ValueError("作品链接目前支持 B 站、YouTube 和 QQ 音乐。")
    parts = read_url(raw)
    url = parts._replace(scheme="https", netloc=parts.hostname, fragment="").geturl()
    note = f"{text[:match.start()]} {text[match.start()+len(raw):]}".strip(" ：:，。)）]")
    start = start_time(url, note)
    title = artist = ""
    if kind == "video":
        media = shared_video_page(url)
        if media:
            url = media[1]
    else:
        # Keep text before the share out of the artist field and catalogue query.
        song = MUSIC_LINE.search(note, max(0, note.find("分享")))
        if song:
            artist, title = map(lambda value: compact(value, 100), song.groups())
            note = (note[:song.start()] + note[song.end():]).strip(" \n：:，。")
    return SharedMessage(text, kind, url, note, topic_from(note), title, artist, start)


class TrackPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = {}
        self.in_title = False
        self.page_title = ""
        self.in_schema = False
        self.schema = []
        self.track = ("", "")

    def handle_starttag(self, tag, attrs):
        data = dict(attrs)
        if tag == "title":
            self.in_title = True
        elif tag == "link" and (data.get("rel") or "").casefold() == "canonical":
            self.tags["canonical"] = data.get("href") or ""
        elif tag == "meta":
            prop = data.get("property") or data.get("name") or data.get("itemprop")
            if prop:
                self.tags[prop.casefold()] = data.get("content") or ""
        elif tag == "script" and data.get("type") == "application/ld+json":
            self.in_schema = True
            self.schema = []

    def handle_data(self, data):
        if self.in_title:
            self.page_title += data
        if self.in_schema:
            self.schema.append(data)

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        elif tag == "script" and self.in_schema:
            self.in_schema = False
            try:
                self.track = song_data(json.loads("".join(self.schema))) or self.track
            except (ValueError, RecursionError):
                pass

    def names(self):
        title, artist = self.track
        if title:
            return title, artist
        value = self.tags.get("og:title") or self.tags.get("twitter:title") or self.page_title
        title = re.split(r"\s*[-_|·]\s*QQ音乐", value, maxsplit=1, flags=re.IGNORECASE)[0].strip()
        title, _, inferred = title.partition(" - ")
        artist = self.tags.get("music:artist") or self.tags.get("artist") or inferred
        if title.casefold().startswith(("qq音乐", "qq music")) or "播放器" == title:
            return "", ""
        return compact(title, 120), compact(artist, 100)


def song_data(data):
    if isinstance(data, list):
        return next((track for item in data if (track := song_data(item)) and track[0]), None)
    if not isinstance(data, dict):
        return None
    kind = data.get("@type")
    if kind == "MusicRecording" or isinstance(kind, list) and "MusicRecording" in kind:
        artist = data.get("byArtist")
        names = artist if isinstance(artist, list) else [artist]
        names = [compact(item.get("name"), 80) for item in names if isinstance(item, dict)]
        return compact(data.get("name"), 120), compact("、".join(filter(None, names)), 100)
    graph = data.get("@graph")
    return song_data(graph) if isinstance(graph, list) else None


def public_landing(url, kind, cancelled):
    """Follow a short link only between supported public HTTPS sites."""
    identified = ""
    for _ in range(4):
        if cancelled.is_set() or classify_link(url) != kind:
            break
        if kind == "video" and shared_video_page(url):
            return url, b""
        parts = read_url(url)
        if parts.scheme != "https" or parts.port not in (None, 443):
            break
        if kind == "music" and song_key(url):
            identified = url
        connection = _PublicHTTPSConnection(parts.hostname, 443, timeout=3)
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        try:
            connection.request("GET", quote(path, safe="/%?&=:+,;@!$'()*[]-._~"), headers={
                "User-Agent": MEDIA_USER_AGENT if kind == "music" else "Mozilla/5.0 DaFeiYu-Share/1.0",
                "Accept": "text/html",
            })
            response = connection.getresponse()
            if response.status in {301, 302, 303, 307, 308}:
                target = response.getheader("Location")
                if target:
                    url = urljoin(url, target)
                    if kind == "music" and classify_link(url) == kind:
                        # Some mobile shares advertise an HTTP redirect. Only request HTTPS.
                        destination = read_url(url)
                        url = destination._replace(scheme="https", netloc=destination.hostname).geturl()
                        if song_key(url):
                            identified = url
                    continue
            if kind == "music" and response.status == 200 and "text/html" in response.getheader("Content-Type", ""):
                data = response.read(MAX_PAGE + 1)
                if identified and not song_key(url):
                    return identified, b""
                return url, data if len(data) <= MAX_PAGE else b""
        except (OSError, HTTPException, UnicodeError, ValueError):
            break
        finally:
            connection.close()
        break
    return identified, b""


def read_shared_media(row, cancelled):
    url, body = public_landing(row["url"], row["kind"], cancelled)
    if row["kind"] == "music":
        reading = read_track(row, url, body)
        track = music_page(url or row["url"], body, original=row["url"], reading=reading, cancelled=cancelled)
        if not track:
            if not url:
                reply = "这次没能打开 QQ 音乐的分享链接，还没听到声音。"
            elif song_key(url):
                reply = "找到了歌曲编号，但这次没查到对应的播放信息，还没听到声音。"
            else:
                reply = "我打开了分享页，还没确认是哪一首，怕听错了。"
            return replace(reading, url=row["url"], reply=reply + "可以点「再试着读」。")
        reading = replace(reading, url=track)
        try:
            if "continue_ms" in row.keys():
                sample = read_music_sample(track, cancelled, row["start_ms"], continue_ms=row["continue_ms"])
            else:
                sample = read_music_sample(track, cancelled, row["start_ms"])
        except MusicUnavailable as error:
            return replace(reading, reply=str(error))
        target = None if "continue_ms" in row.keys() else row["start_ms"]
        return with_audio(reading, sample, music=True, target_ms=target) if sample else reading
    source = shared_video_page(url) if url else None
    if source is None:
        return ShareReading("视频链接收好啦，这次没读到公开画面或字幕。")
    start = row["start_ms"]
    if start is None:
        start = start_time(url, "")
    material = collect_video(source, cancelled, timestamp_ms=start, include_audio=True)
    position = start if start is not None else 0
    caption = min(material.captions, default=None,
                  key=lambda cue: max(cue.start_ms - position, position - cue.end_ms, 0))
    frame = min(material.frames, default=None, key=lambda picture: abs((picture.timestamp_ms or 0) - (start or 0)))
    if caption:
        excerpt = compact(caption.text, 130)
        reply = f"我读到 {timestamp_text(caption.start_ms)} 的字幕啦：「{excerpt}」"
        reading = ShareReading(reply, material.title, url=source[1], evidence=excerpt, evidence_ms=caption.start_ms,
                               jpeg=frame.jpeg if frame else None, frame_ms=frame.timestamp_ms if frame else None)
    elif frame:
        moment = frame.timestamp_ms or 0
        reading = ShareReading(f"我翻到 {timestamp_text(moment)} 这一帧啦，留了一张给你。", material.title, url=source[1],
                               jpeg=frame.jpeg, frame_ms=moment)
    else:
        reading = ShareReading(material.status or "视频链接收好啦，这次没读到公开画面或字幕。",
                               material.title, url=source[1])
    if frame and frame.timestamp_ms is not None:
        nearby = [picture for picture in material.frames if picture.timestamp_ms is not None
                  and 0 < abs(picture.timestamp_ms - frame.timestamp_ms) <= 12_000]
        nearby.sort(key=lambda picture: abs(picture.timestamp_ms - frame.timestamp_ms))
        reading = replace(reading, extra_frames=tuple((picture.timestamp_ms, picture.jpeg) for picture in nearby[:2]))
    if material.audio:
        center = start if start is not None else material.audio[0].start_ms
        sample = min(material.audio, key=lambda audio: max(audio.start_ms - center, center - audio.end_ms, 0))
        return with_audio(reading, sample, for_speech=not caption,
                          music="music_requested" in row.keys() and row["music_requested"], target_ms=start)
    return reading


def music_page(url, body, *, original="", reading=None, cancelled=None):
    """Keep explicit MIDs even if a redirect lands on a new numeric detail page."""
    page = TrackPage()
    page.feed(body.decode("utf-8", errors="replace"))
    keys = [song_key(original), song_key(url)]
    for key in keys:
        if track := track_url(key):
            return track
    song_id = next((key for key in keys if key.isdigit()), "")
    for tag in ("canonical", "og:url", "twitter:url"):
        if value := page.tags.get(tag):
            try:
                key = song_key(urljoin(url, value))
            except ValueError:
                continue
            if not song_id and (track := track_url(key)):
                return track
            if not song_id and key.isdigit():
                song_id = key
    if cancelled is None or cancelled.is_set() or not reading:
        return ""
    return lookup_track(song_id, reading.title, reading.artist, cancelled)


def with_audio(reading, sample, *, for_speech=False, music=False, target_ms=None):
    summary = describe_audio(sample)
    if not summary:
        return reading
    reply = reading.reply
    if not reading.evidence and not reading.jpeg:
        reply = f"我听了 {timestamp_text(sample.start_ms)} 到 {timestamp_text(sample.end_ms)} 这一小段。" + summary
    melody = None
    if music and sample.end_ms - sample.start_ms >= 1400:
        from pet.family.melody import analyze
        melody = analyze(sample, target_ms)
        if melody:
            reply = melody_reply(melody)
    return replace(reading, reply=reply, melody=melody, audio_summary=summary, audio_start_ms=sample.start_ms,
                   audio_end_ms=sample.end_ms, speech_sample=sample if for_speech else None)


def melody_reply(melody):
    return (f"{timestamp_text(melody['start_ms'])} 那几秒，{melody['observation']}。"
            f"我听着，{melody['impression']}。")


def read_track(row, url, body):
    page = TrackPage()
    page.feed(body.decode("utf-8", errors="replace"))
    title, artist = page.names()
    title, artist = row["title"] or title, row["artist"] or artist
    if title:
        track = f"{artist}的《{title}》" if artist else f"《{title}》"
        reply = f"{track}我收好啦！"
        if row["start_ms"] is not None:
            reply += f"你提到的 {timestamp_text(row['start_ms'])} 我也记下了。"
        return ShareReading(reply + "这次只读到了曲目信息，没拿到可分析的公开音频。", title, artist, url)
    return ShareReading("歌曲链接收好啦。这次没读到曲名，你分享时写的感想还在。", url=url)
