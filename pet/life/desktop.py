"""Small, closed set of desktop operations. No arbitrary command, URL or keyboard input."""
import asyncio
import base64
import ctypes
from functools import lru_cache
import json
import os
from pathlib import Path, PureWindowsPath
import subprocess
import sys
import time

from pet.music.music_sources import (PlayingTrack, mac_media_control_path, _QQ_MUSIC_BUNDLE,
                                     _WINDOWS_QQ_MUSIC_PREFIXES, _command)
from pet.family.qq_music import _artist, _name


@lru_cache(maxsize=1)
def _mac_idle():
    lib = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    idle = lib.CGEventSourceSecondsSinceLastEventType
    idle.restype = ctypes.c_double
    idle.argtypes = (ctypes.c_int32, ctypes.c_uint32)
    return idle


def idle_seconds():
    """Only elapsed time, no keys, mouse coordinates, window titles or screenshots."""
    try:
        if sys.platform == "win32":
            data = (ctypes.c_uint32 * 2)(8, 0)
            if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(data)):
                return ((ctypes.windll.kernel32.GetTickCount() - data[1]) & 0xffffffff) / 1000
        if sys.platform == "darwin":
            return _mac_idle()(1, 0xffffffff)
    except (OSError, AttributeError):
        pass
    return None


def away():
    idle = idle_seconds()
    return idle is not None and 300 <= idle < 86400


def matches(song, track):
    if not track or not song:
        return False
    player = PureWindowsPath(track.player.partition("!")[0]).name.casefold()
    qq = (player == _QQ_MUSIC_BUNDLE.casefold() or player.startswith(_WINDOWS_QQ_MUSIC_PREFIXES)
          or player == "903db504.qqwp_a99ra4d2cbcxa")
    return qq and _name(song.title) == _name(track.title) and _artist(song.artist) == _artist(track.artist)


async def _windows_sessions():
    from winrt.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as Manager,
        GlobalSystemMediaTransportControlsSessionPlaybackStatus as Status,
    )
    manager = await Manager.request_async()
    tracks = []
    for session in manager.get_sessions():
        info = session.get_playback_info()
        if not info or info.playback_status in (Status.CHANGING, Status.OPENED):
            return None
        if info.playback_status == Status.PLAYING:
            data = await session.try_get_media_properties_async()
            if not data:
                return None
            tracks.append(PlayingTrack(data.title or "", data.artist or data.album_artist or "",
                                       session.source_app_user_model_id))
    return tracks


def sessions():
    """Unknown is unsafe for audible playback, distinct from an empty session list."""
    try:
        if sys.platform == "win32":
            return asyncio.run(asyncio.wait_for(_windows_sessions(), 3))
        if sys.platform == "darwin" and (command := mac_media_control_path()):
            data = json.loads(_command([command, "get", "--no-artwork"]))
            if isinstance(data, dict):
                data = [data]
            if not isinstance(data, list):
                return None
            tracks = []
            for row in data:
                if not isinstance(row, dict) or type(row.get("playing")) is not bool:
                    return None
                if row["playing"]:
                    player = row.get("parentApplicationBundleIdentifier") or row.get("bundleIdentifier")
                    tracks.append(PlayingTrack(row.get("title") or "", row.get("artist") or "", player or ""))
            return tracks
    except (ImportError, ValueError, OSError, RuntimeError, AttributeError, subprocess.SubprocessError, asyncio.TimeoutError):
        pass
    return None


def _windows_app():
    import winreg
    key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\QQMusic.exe"
    paths = []
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, key) as entry:
                paths.append(Path(winreg.QueryValueEx(entry, "")[0].strip('"')))
        except OSError:
            continue
    for key in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        if key in os.environ:
            paths.append(Path(os.environ[key]) / "Tencent" / "QQMusic" / "QQMusic.exe")
    return next((p for p in paths if p.is_absolute() and p.name.lower() == "qqmusic.exe" and p.is_file()), None)


def launch():
    if sys.platform == "darwin":
        args = ["/usr/bin/open", "-b", _QQ_MUSIC_BUNDLE]
    elif sys.platform == "win32" and (path := _windows_app()):
        args = [str(path)]
    else:
        return False
    subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


def control(action, song, cancelled):
    """Scripts only inspect the QQ Music accessibility tree. Song data never enters code."""
    if action not in ("probe", "search", "play", "pause") or cancelled.is_set():
        return ""
    folder = Path(__file__).parent
    payload = json.dumps([action, song.title, song.artist], ensure_ascii=True)
    if sys.platform == "win32":
        script = (folder / "qq_windows.ps1").read_text(encoding="utf8")
        exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        cmd = [str(exe), "-NoProfile", "-NonInteractive", "-EncodedCommand",
               base64.b64encode(script.encode("utf-16-le")).decode("ascii")]
    elif sys.platform == "darwin":
        cmd = ["/usr/bin/osascript", "-l", "JavaScript", str(folder / "qq_mac.js"), payload]
    else:
        return ""
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.PIPE,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
        process.stdin.write(payload.encode("ascii") if sys.platform == "win32" else b"")
        process.stdin.close()
        until = time.monotonic() + 6
        while process.poll() is None:
            if cancelled.wait(.05) or time.monotonic() > until:
                process.kill()
                return ""
        return process.stdout.read(32).decode("ascii", "ignore").strip() if process.returncode == 0 else ""


def available(cancelled, free):
    return not cancelled.is_set() and (not free or away())


def operate(song, cancelled, free, progress, sent):
    """Already playing / indeterminate media / ambiguous result => do not press play."""
    def clear():
        return available(cancelled, free) and sessions() == [] and available(cancelled, free)

    if not clear():
        return "忙着播放别的内容，或没法确认播放状态。"
    state = control("probe", song, cancelled)
    if state == "absent":
        if not clear() or not launch():
            return "没有找到 QQ 音乐客户端。"
        progress("打开了 QQ 音乐，等搜索框出现。")
        for _ in range(4):
            if cancelled.wait(.8) or not available(cancelled, free):
                return "已让出电脑。"
            if control("probe", song, cancelled) == "ready":
                state = "ready"
                break
    if state != "ready" or not clear() or control("search", song, cancelled) != "sent":
        return "没找到可用的 QQ 音乐搜索框，已停止操作。"
    progress("已经输入歌名，正在核对歌手和播放按钮。")
    for _ in range(3):
        if cancelled.wait(.8) or not clear():
            return "已让出电脑。"
        result = control("play", song, cancelled)
        if result != "waiting":
            break
    if result != "sent":
        return "没找到唯一匹配的播放按钮，已停下。"
    sent.set()
    for _ in range(8):
        if cancelled.wait(.5):
            break
        tracks = sessions()
        if tracks:
            if len(tracks) == 1 and matches(song, tracks[0]):
                return ""
            break
    return "没有确认 QQ 音乐正在播放这首歌，请查看客户端。"


def pause_owned(song):
    # Never send a system-wide toggle or close a user's player.
    from threading import Event
    tracks = sessions()
    if tracks and len(tracks) == 1 and matches(song, tracks[0]):
        if control("pause", song, Event()) == "sent":
            time.sleep(.4)
            return sessions() == []
        return False
    return tracks == []
