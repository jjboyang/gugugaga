"""Read short, timestamped samples from a publicly playable video."""
from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass, field
from html import unescape
from http.client import HTTPSConnection, HTTPException
import importlib.util
import json
import math
from pathlib import Path
import re
import shutil
from subprocess import DEVNULL, Popen, TimeoutExpired
import sys
from tempfile import TemporaryDirectory, TemporaryFile
from time import monotonic
from urllib.parse import parse_qs, urlencode
import wave

from pet.explore.exploration import read_url, video_page, within_website
from pet.explore.exploration_pictures import PictureCandidate, _memory_jpeg


VIDEO_TIMEOUT = 57
SAMPLE_SECONDS = 18
FRAME_STEP = 6
MAX_SUBTITLE_BYTES = 512 * 1024
# Bilibili's CDN rejects the default FFmpeg Lavf User-Agent.
MEDIA_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
CUE = re.compile(
    r"(?m)^((?:\d+:)?\d{2}:\d{2}[.,]\d{3})\s+-->\s+((?:\d+:)?\d{2}:\d{2}[.,]\d{3})[^\n]*\n"
)


@dataclass(frozen=True)
class TimedText:
    kind: str
    start_ms: int
    end_ms: int
    text: str


@dataclass(frozen=True)
class AudioSample:
    start_ms: int
    end_ms: int
    wav: bytes


@dataclass
class VideoMaterial:
    frames: list[PictureCandidate] = field(default_factory=list)
    captions: list[TimedText] = field(default_factory=list)
    audio: list[AudioSample] = field(default_factory=list)
    status: str = ""
    needs_ffmpeg: bool = False
    title: str = ""
    stream: tuple[str, float] | None = None
    access_failed: bool = False


def playback_url(url, timestamp_ms):
    source = video_page(url)
    if source is None or timestamp_ms is None:
        return url
    extractor, canonical = source
    parts = read_url(canonical)
    query = {key: values[0] for key, values in parse_qs(parts.query).items()}
    seconds = max(0, timestamp_ms // 1000)
    query["t"] = f"{seconds}s" if extractor == "youtube" else str(seconds)
    return parts._replace(query=urlencode(query)).geturl()


def timestamp_text(ms):
    minutes, seconds = divmod(ms // 1000, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"


def _video_error(raw):
    # Only a local classification survives. Tool messages can contain URLs or tokens.
    message = raw.decode("utf-8", "ignore").lower()
    if any(marker in message for marker in ("timed out", "connection refused", "connection reset",
                                            "network is unreachable", "name resolution", "getaddrinfo failed",
                                            "unable to resolve", "failed to resolve", "no route to host",
                                            "nodename nor servname", "name or service not known")):
        return "network"
    if any(marker in message for marker in ("has been removed", "has been deleted", "视频已被删除",
                                            "视频内容已被up主删除", "视频不见了", "视频不存在")):
        return "missing"
    if any(marker in message for marker in ("login required", "sign in to confirm", "private video",
                                            "http error 403", "http error 412", "http error 429", "请先登录")):
        return "restricted"
    return ""


def _run(command, cancelled, deadline, *, capture=0, issues=None):
    """Run a single worker command with bounded output and cancellation."""
    if cancelled.is_set() or monotonic() >= deadline:
        return None
    try:
        errors = TemporaryFile() if issues is not None else nullcontext(DEVNULL)
        with TemporaryFile() as stdout, errors as stderr, Popen(
            command, stdin=DEVNULL, stdout=stdout if capture else DEVNULL, stderr=stderr,
        ) as process:
            while process.poll() is None:
                if cancelled.is_set() or monotonic() >= deadline or (capture and stdout.tell() > capture):
                    process.kill()
                    if issues is not None and not cancelled.is_set() and monotonic() >= deadline:
                        issues.append("timeout")
                    return None
                try:
                    process.wait(timeout=0.15)
                except TimeoutExpired:
                    pass
            if process.returncode != 0 or (capture and stdout.tell() > capture):
                if issues is not None:
                    stderr.seek(0)
                    issues.append(_video_error(stderr.read(8192)))
                return None
            if not capture:
                return b""
            stdout.seek(0)
            return stdout.read(capture)
    except OSError:
        return None


def _metadata(extractor, url, cancelled, deadline, *, issues=None):
    raw = _run([
        sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-plugin-dirs", "--no-cache-dir",
        "--use-extractors", extractor, "--no-playlist", "--no-warnings", "--quiet",
        "--socket-timeout", "6", "--retries", "0", "--extractor-retries", "0",
        "--write-subs", "--write-auto-subs", "--skip-download", "--dump-single-json", "--", url,
    ], cancelled, min(deadline, monotonic() + 15), capture=5 * 1024 * 1024, issues=issues)
    try:
        info = json.loads(raw or b"null")
    except (ValueError, RecursionError):
        return {}
    if issues is not None and isinstance(info, dict) and info.get("availability") in {
            "private", "subscriber_only", "premium_only", "needs_auth"}:
        issues.append("restricted")
    if (not isinstance(info, dict) or info.get("_type") not in {None, "video"}
            or info.get("is_live") or info.get("live_status") in {"is_live", "is_upcoming"}
            or info.get("availability") not in {None, "public", "unlisted"} or info.get("has_drm")):
        return {}
    return info


def _windows(duration, timestamp_ms=None):
    if type(duration) not in {int, float} or not math.isfinite(duration) or duration < 0.5:
        return []
    if timestamp_ms is not None:
        seconds = timestamp_ms / 1000
        if not 0 <= seconds < duration:
            return []
        length = min(duration, SAMPLE_SECONDS)
        return [(min(max(0, seconds - length / 2), duration - length), length)]
    if duration <= SAMPLE_SECONDS * 2:
        return [(0, duration)]
    late_start = min(int(duration * 0.58), int(duration - SAMPLE_SECONDS))
    early_start = min(int(duration * 0.12), late_start - SAMPLE_SECONDS)
    return [(early_start, SAMPLE_SECONDS), (late_start, SAMPLE_SECONDS)]


def _media_address(value, extractor, *, captions=False):
    parts = read_url(value)
    if not parts or parts.scheme != "https" or parts.port not in (None, 443):
        return None
    host = parts.hostname
    if extractor == "BiliBili":
        domains = ("bilivideo.com", "bilivideo.cn", "mcdn.bilivideo.cn")
        if captions:
            domains += ("hdslb.com", "bilibili.com", "biliapi.net")
        if host.startswith("upos-") and within_website(host, "akamaized.net"):
            return parts
    elif extractor == "qqmusic":
        domains = ("stream.qqmusic.qq.com", "ws.stream.qqmusic.qq.com")
    else:
        domains = ("googlevideo.com",)
        if captions:
            domains += ("youtube.com",)
    return parts if any(within_website(host, domain) for domain in domains) else None


def _media_formats(info, extractor):
    return [
        fmt for fmt in info.get("formats", [])
        if isinstance(fmt, dict) and not fmt.get("has_drm") and fmt.get("protocol") == "https"
        and fmt.get("ext") in {"mp4", "m4a", "webm", "mp3", "flac"}
        and _media_address(fmt.get("url"), extractor)
    ]


def _streams(info, extractor):
    media = _media_formats(info, extractor)
    videos = [fmt for fmt in media if fmt.get("vcodec") not in {None, "none"}
              and type(fmt.get("height")) is int and 0 < fmt["height"] <= 720]
    video = min(videos, key=lambda fmt: abs(fmt["height"] - 480), default=None)
    audio = next((fmt for fmt in media if fmt.get("vcodec") == "none"
                  and fmt.get("acodec") not in {None, "none"}), None)
    if audio is None:
        audio = next((fmt for fmt in media if fmt.get("acodec") not in {None, "none"}), None)
    return video, audio


def _time_ms(value):
    result = 0
    parts = value.replace(",", ".").split(":")
    for part in parts[:-1]:
        result = (result + int(part)) * 60
    return result * 1000 + int(parts[-1].replace(".", ""))


def _parse_captions(raw, windows):
    raw = raw.lstrip("\ufeff").replace("\r", "")
    matches = list(CUE.finditer(raw))
    cues = []
    for index, match in enumerate(matches):
        start, end = _time_ms(match[1]), _time_ms(match[2])
        if start >= end:
            continue
        next_start = matches[index + 1].start() if index + 1 < len(matches) else len(raw)
        text = raw[match.end():next_start].strip().split("\n\n", 1)[0]
        text = " ".join(unescape(re.sub(r"<[^>]*>", "", text)).split())[:160]
        if text and (not cues or cues[-1].text != text):
            cues.append(TimedText("subtitle", start, end, text))

    selected = {}
    for start, duration in windows:
        in_window = [cue for cue in cues if cue.end_ms > start * 1000
                     and cue.start_ms < (start + duration) * 1000]
        if len(in_window) > 8:
            in_window = [in_window[i * (len(in_window) - 1) // 7] for i in range(8)]
        selected.update({(cue.start_ms, cue.end_ms): cue for cue in in_window})
    return list(selected.values())


def _subtitle_text(track, extractor):
    data = track.get("data")
    if isinstance(data, str):
        return data[:MAX_SUBTITLE_BYTES]
    parts = _media_address(track.get("url"), extractor, captions=True)
    if parts is None:
        return ""
    try:
        connection = HTTPSConnection(parts.hostname, timeout=4)
        try:
            path = parts.path or "/"
            if parts.query:
                path += "?" + parts.query
            connection.request("GET", path)
            response = connection.getresponse()
            if response.status != 200:
                return ""
            raw = response.read(MAX_SUBTITLE_BYTES + 1)
            return raw.decode("utf-8", errors="replace") if len(raw) <= MAX_SUBTITLE_BYTES else ""
        finally:
            connection.close()
    except (OSError, HTTPException, ValueError):
        return ""


def _captions(info, extractor, windows, cancelled):
    for group in ("subtitles", "automatic_captions"):
        languages = info.get(group) or {}
        # Prefer Chinese, then an original track, then other available captions.
        def language_order(language):
            return (not language.removeprefix("ai-").startswith(("zh", "yue")),
                    not language.endswith("-orig"), len(language))

        tried = 0
        for language in sorted(languages, key=language_order):
            if cancelled.is_set() or tried >= 2:
                break
            track = next((item for item in languages[language] if item.get("ext") in {"srt", "vtt"}), None)
            if track:
                tried += 1
                cues = _parse_captions(_subtitle_text(track, extractor), windows)
                if cues:
                    return cues
    return []


def _input(ffmpeg, url, referer, start, *, remote):
    command = [ffmpeg, "-nostdin", "-loglevel", "error", "-y"]
    if remote:
        command += [
            "-protocol_whitelist", "https,tls,tcp", "-format_whitelist", "mov,matroska,webm,mp3,flac",
            "-tls_verify", "1", "-max_redirects", "0", "-rw_timeout", "6000000",
            "-referer", referer, "-user_agent", MEDIA_USER_AGENT,
        ]
    return command + ["-threads", "2", "-ss", str(start), "-i", str(url)]


def _frames(ffmpeg, url, page, start, duration, folder, cancelled, deadline, *, remote=True):
    pattern = folder / "frame-%02d.jpg"
    lead = 1 if duration > 2 else 0
    step = max(FRAME_STEP, int(duration / 3))
    command = _input(ffmpeg, url, page, start + lead, remote=remote) + [
        "-map", "0:v:0", "-an", "-t", str(duration - lead),
        "-vf", f"select='gte(t,selected_n*{step})',scale='min(768,iw)':-2",
        "-fps_mode", "passthrough", "-frames:v", "3", "-threads", "1", "-q:v", "4", str(pattern),
    ]
    _run(command, cancelled, min(deadline, monotonic() + 10))
    result = []
    for path in sorted(folder.glob("frame-*.jpg")):
        index = int(path.stem.rsplit("-", 1)[1]) - 1
        ms = round((start + lead + index * step) * 1000)
        jpeg = _memory_jpeg(path.read_bytes())
        if jpeg:
            result.append(PictureCandidate(page, "frame", "", jpeg, ms))
        path.unlink()
    return result


def _audio(ffmpeg, url, page, start, duration, folder, cancelled, deadline, *, remote=True):
    target = folder / "audio.wav"
    command = _input(ffmpeg, url, page, start, remote=remote) + [
        "-map", "0:a:0", "-vn", "-t", str(duration), "-ac", "1", "-ar", "16000",
        "-c:a", "pcm_s16le", str(target),
    ]
    if _run(command, cancelled, min(deadline, monotonic() + 10)) is None:
        return None
    try:
        with wave.open(str(target), "rb") as stream:
            elapsed = stream.getnframes() * 1000 // stream.getframerate()
        start_ms = round(start * 1000)
        return AudioSample(start_ms, start_ms + elapsed, target.read_bytes()) if elapsed >= 500 else None
    except (OSError, EOFError, wave.Error):
        return None


def collect_video(source, cancelled, *, timestamp_ms=None, include_audio=True):
    extractor, page = source
    ffmpeg = shutil.which("ffmpeg")
    if importlib.util.find_spec("yt_dlp") is None:
        return VideoMaterial(status="安装 yt-dlp 后，我就能试着读取视频片段。")
    deadline = monotonic() + VIDEO_TIMEOUT - 3
    issues = []
    info = _metadata(extractor, page, cancelled, deadline, issues=issues)
    if issues and issues[0]:
        messages = {"network": "读取视频时网络连接失败。", "timeout": "视频读取超时。",
                    "restricted": "视频访问受限，可能需要登录或验证。", "missing": "视频已删除或不存在。"}
        return VideoMaterial(status=messages[issues[0]], access_failed=issues[0] != "missing")
    title = info.get("title")
    title = " ".join(title.split())[:150] if isinstance(title, str) else ""
    duration = info.get("duration")
    windows = _windows(duration, timestamp_ms)
    if not windows:
        status = ("你标的时间超出视频长度了，我先收好链接。"
                  if timestamp_ms is not None and type(duration) in {int, float} and timestamp_ms / 1000 >= duration
                  else "这次没读到可公开播放的视频片段。")
        return VideoMaterial(status=status, title=title)
    material = VideoMaterial(captions=_captions(info, extractor, windows, cancelled), title=title)
    video, audio = _streams(info, extractor)
    if video:
        material.stream = (video["url"], duration)
    if ffmpeg is None:
        if video or audio:
            material.status = "这次读不到画面和音频片段。"
            material.needs_ffmpeg = not material.captions
        return material
    with TemporaryDirectory(prefix="dafeiyu-video-") as tmp:
        folder = Path(tmp)
        for start, duration in windows:
            if video:
                material.frames.extend(_frames(ffmpeg, video["url"], page, start, duration, folder, cancelled, deadline))
            if audio and include_audio:
                sample = _audio(ffmpeg, audio["url"], page, start, duration, folder, cancelled, deadline)
                if sample:
                    material.audio.append(sample)
    if not (material.frames or material.captions or material.audio):
        material.status = "这次没读到可公开播放的视频片段。"
    return material


class MusicUnavailable(Exception):
    """A public sample couldn't be obtained. Only expose a local explanation."""


class DecoderMissing(MusicUnavailable):
    """FFmpeg is absent. Distinguish a tool request from a network or rights issue."""


def read_music_sample(page, cancelled, timestamp_ms, *, continue_ms=None):
    """Try distinct public audio formats within one shared deadline."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise DecoderMissing("这台电脑上没找到 FFmpeg，我还没法把音乐解码出来。")
    if importlib.util.find_spec("yt_dlp") is None:
        raise MusicUnavailable("这台电脑上缺少 yt-dlp，我还取不到歌曲片段。")
    deadline = monotonic() + 32
    info = _metadata("qqmusic", page, cancelled, deadline)
    # QQMusicIE may mark an M4A as audio-only without naming its codec.
    streams = list(dict.fromkeys(
        fmt["url"] for fmt in _media_formats(info, "qqmusic")
        if fmt.get("vcodec") == "none" and fmt.get("acodec") != "none"
        and fmt["ext"] in {"m4a", "mp3", "flac"}
    ))
    if not streams:
        raise MusicUnavailable("这次从 QQ 音乐没拿到能公开播放的音频。")
    duration = info.get("duration")
    windows = _windows(duration, 0 if timestamp_ms is None else timestamp_ms)
    if continue_ms is not None and type(duration) in {int, float} and math.isfinite(duration):
        start = continue_ms / 1000
        if duration - start < 0.5:
            raise MusicUnavailable("上一段已经到曲尾啦，没有更靠后的片段了。")
        windows = [(start, min(SAMPLE_SECONDS, duration - start))]
    if not windows:
        if timestamp_ms is not None and isinstance(duration, (int, float)) and timestamp_ms >= duration * 1000:
            raise MusicUnavailable("你标的时间超过这首歌的长度啦，换个靠前的时间点试试？")
        raise MusicUnavailable("这次没读到曲目时长，我没能取到片段。")
    start, length = windows[0]
    with TemporaryDirectory(prefix="dafeiyu-music-") as folder:
        for url in streams[:2]:
            if cancelled.is_set() or monotonic() >= deadline:
                break
            sample = _audio(ffmpeg, url, page, start, min(length, SAMPLE_SECONDS), Path(folder), cancelled, deadline)
            if sample:
                return sample
    raise MusicUnavailable("找到了播放地址，但这次没能读出声音。")


def read_motion_frames(source, cancelled):
    """Read only the evidenced moment, re-resolving the public page after a restart."""
    page, anchor_ms, stream = source
    origin = video_page(page)
    ffmpeg = shutil.which("ffmpeg")
    if not origin or not ffmpeg:
        return []
    extractor, canonical = origin
    deadline = monotonic() + 25
    if stream is None:
        info = _metadata(extractor, canonical, cancelled, deadline)
        video, _ = _streams(info, extractor)
        if not video:
            return []
        stream = (video["url"], info.get("duration"))
    url, duration = stream
    if not _media_address(url, extractor) or not _windows(duration, anchor_ms):
        return []
    length = min(2.5, duration)
    start = min(max(0, anchor_ms / 1000 - length / 2), duration - length)
    command = _input(ffmpeg, url, canonical, start, remote=True)
    return _decode_sequence(command, length, cancelled, deadline)


def _decode_sequence(command, length, cancelled, deadline):
    from PIL import Image

    width, height = 256, 144
    size = width * height * 3
    command = command + ["-map", "0:v:0", "-an", "-t", str(length), "-vf",
                         "fps=8,scale=256:144:force_original_aspect_ratio=decrease,pad=256:144:(ow-iw)/2:(oh-ih)/2",
                         "-frames:v", "20", "-threads", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]
    raw = _run(command, cancelled, deadline, capture=20 * size)
    if not raw or len(raw) % size or len(raw) // size < max(4, int(length * 8) - 1):
        return []
    return [Image.frombytes("RGB", (width, height), raw[i:i + size]) for i in range(0, len(raw), size)]
