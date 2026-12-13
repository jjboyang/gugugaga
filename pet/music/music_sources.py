"""Read the track currently playing in supported desktop music players."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
from pathlib import Path, PureWindowsPath
import shutil
import subprocess
import sys
import unicodedata
from urllib.parse import unquote, urlsplit

_FIELD_SEPARATOR = "\x1f"
_AUDIO_EXTENSIONS = {".aac", ".aif", ".aiff", ".alac", ".flac", ".m4a", ".mp3", ".ogg", ".opus", ".wav", ".wma"}
_HIDDEN_PROCESS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_QQ_MUSIC_BUNDLE = "com.tencent.QQMusicMac"
_WINDOWS_MUSIC_PLAYERS = {
    "903db504.qqwp_a99ra4d2cbcxa",  # QQ Music UWP package family
    "cloudmusic.exe", "spotify.exe", "itunes.exe", "foobar2000.exe",
    "aimp.exe", "musicbee.exe", "spotifyab.spotifymusic_zpdnekdrzrea0",
    "appleinc.applemusicwin_nzyj5cx40ttqa", "microsoft.zunemusic_8wekyb3d8bbwe",
}
_WINDOWS_QQ_MUSIC_PREFIXES = ("qqmusic", "qq音乐", "tencent.qqmusic", "com.tencent.qqmusic")
_MPRIS_MUSIC_PLAYERS = {
    "spotify", "rhythmbox", "clementine", "strawberry", "lollypop", "audacious", "elisa",
    "cmus", "mpd", "mopidy", "netease-cloud-music", "qqmusic", "yesplaymusic",
}


@dataclass(frozen=True)
class PlayingTrack:
    title: str
    artist: str
    player: str

    @property
    def key(self):
        return json.dumps([unicodedata.normalize("NFKC", item).casefold()
                           for item in (self.title, self.artist)], ensure_ascii=False)

    @property
    def playback_id(self):
        return self.player, self.key


def _track(title, artist, player):
    title, artist = (" ".join(value.split())[:250] for value in (title, artist))
    return PlayingTrack(title, artist, player) if title else None


def _command(args):
    result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3,
                            encoding="utf-8", errors="replace", creationflags=_HIDDEN_PROCESS)
    return result.stdout.rstrip("\r\n") if result.returncode == 0 else ""


async def _windows_track():
    from winrt.windows.media import MediaPlaybackType
    from winrt.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager,
        GlobalSystemMediaTransportControlsSessionPlaybackStatus,
    )

    manager = await GlobalSystemMediaTransportControlsSessionManager.request_async()
    current = manager.get_current_session()
    music_types = (None, MediaPlaybackType.UNKNOWN, MediaPlaybackType.MUSIC)
    sessions = [(session, session.get_playback_info()) for session in manager.get_sessions()]
    playing = [(session, info) for session, info in sessions
               if info is not None and info.playback_status == GlobalSystemMediaTransportControlsSessionPlaybackStatus.PLAYING]
    if current is not None:
        playing.sort(key=lambda pair: pair[0].source_app_user_model_id != current.source_app_user_model_id)
    for session, info in playing:
        player = session.source_app_user_model_id
        app = PureWindowsPath(player.partition("!")[0]).name.casefold()
        # Browsers can report music-style metadata, even for videos.
        music_player = app in _WINDOWS_MUSIC_PLAYERS or app.startswith(_WINDOWS_QQ_MUSIC_PREFIXES)
        if not music_player or info.playback_type not in music_types:
            continue
        media = await session.try_get_media_properties_async()
        if media is None or media.playback_type not in music_types:
            continue
        track = _track(media.title, media.artist or media.album_artist or "", player)
        if track is not None:
            return track
    return None


_MAC_METADATA = """
if application id "{app_id}" is running then
    set sep to character id 31
    tell application id "{app_id}"
        if player state is playing then
            return (name of current track) & sep & (artist of current track)
        end if
    end tell
end if
return ""
"""


def mac_media_control_path():
    # Finder launches may omit Homebrew from PATH, on both Apple Silicon and Intel.
    return shutil.which("media-control") or shutil.which("media-control", path="/opt/homebrew/bin:/usr/local/bin")


def _mac_qq_music_track():
    command = mac_media_control_path()
    if not command:
        return None
    try:
        sessions = json.loads(_command([command, "get", f"--bundle-id={_QQ_MUSIC_BUNDLE}", "--no-artwork"]))
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    if not isinstance(sessions, list):
        return None

    for session in sessions:
        if not isinstance(session, dict) or session.get("playing") is not True or session.get("isAdvertisement") is True:
            continue
        if _QQ_MUSIC_BUNDLE not in (session.get("bundleIdentifier"), session.get("parentApplicationBundleIdentifier")):
            continue
        title, artist = session.get("title"), session.get("artist")
        if not isinstance(title, str):
            continue
        track = _track(title, artist if isinstance(artist, str) else "", _QQ_MUSIC_BUNDLE)
        if track is not None:
            return track
    return None


def _mac_track():
    qq_music = _mac_qq_music_track()
    if qq_music is not None:
        return qq_music
    for app_id in ("com.apple.Music", "com.spotify.client"):
        fields = _command(["osascript", "-e", _MAC_METADATA.format(app_id=app_id)])
        if fields:
            title, artist = fields.split(_FIELD_SEPARATOR, 1)
            if not artist.strip() and app_id == "com.spotify.client":
                continue
            track = _track(title, artist, app_id)
            if track is not None:
                return track
    return None


def _linux_track():
    fields = ("status", "playerName", "title", "artist", "xesam:url")
    format_string = _FIELD_SEPARATOR.join("{{" + name + "}}" for name in fields)
    results = _command(["playerctl", "--all-players", "metadata", "--format", format_string])
    for line in results.splitlines():
        row = line.split(_FIELD_SEPARATOR, len(fields) - 1)
        if len(row) != len(fields) or row[0] != "Playing":
            continue
        _, player, title, artist, url = row
        source = urlsplit(url)
        path = Path(unquote(source.path)) if source.scheme == "file" and source.netloc in ("", "localhost") else None
        local_audio = path is not None and path.suffix.lower() in _AUDIO_EXTENSIONS
        music_player = player.casefold().partition(".")[0] in _MPRIS_MUSIC_PLAYERS
        if not local_audio and (path is not None or not music_player):
            continue
        track = _track(title, artist, player)
        if track is not None:
            return track
    return None


def read_playback():
    try:
        if sys.platform == "win32":
            return asyncio.run(asyncio.wait_for(_windows_track(), 3))
        if sys.platform == "darwin":
            return _mac_track()
        if sys.platform.startswith("linux"):
            return _linux_track()
    except (ImportError, OSError, RuntimeError, ValueError, subprocess.TimeoutExpired, asyncio.TimeoutError):
        pass
    return None
