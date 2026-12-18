"""Public, short samples only. Never turn a search hit into an experience."""
from dataclasses import dataclass
from statistics import median
import wave

from pet.explore.exploration_video import DecoderMissing, MusicUnavailable, read_music_sample
from pet.family.melody import analyze
from pet.family.qq_music import search_songs, track_url
from pet.family.shared_audio import describe_audio


@dataclass(frozen=True)
class Song:
    mid: str
    title: str
    artist: str

    @classmethod
    def from_row(cls, row):
        return cls(row["mid"], row["title"], row["artist"])


@dataclass(frozen=True)
class Listen:
    song: Song
    note: str
    shape: str
    wav: bytes
    missing_decoder: bool = False


def pick_query(rows, topics, rng):
    """Mix novelty, opt-in family influences and returning to a familiar artist."""
    favorites = [row for row in rows if row["picked"] and row["shape"]]
    roll = rng.random()
    if favorites and roll < .42:
        row = rng.choices(favorites, weights=[min(r["picked"], 5) for r in favorites])[0]
        return Song.from_row(row) if roll < .14 else row["artist"]
    if topics and roll < .72:
        return rng.choices([name for name, _ in topics], weights=[w for _, w in topics])[0]
    return rng.choice(("轻快钢琴", "旅行 民谣", "游戏原声", "海边 吉他", "爵士 小号", "日系 摇滚"))


def listen(query, seen, preferred, cancelled, *, exclude="", client=False):
    """Try at most two candidates, favor new tracks and measured familiar contours."""
    if isinstance(query, Song):
        songs = [query]
    else:
        songs = [Song(*data) for data in search_songs(query, cancelled)]
        songs = [s for s in songs if s.mid != exclude]
        songs.sort(key=lambda s: s.mid in seen)
    if not songs:
        raise MusicUnavailable("没搜到可以试听的歌，可能是网络或曲库暂时不可用。")
    error = "没听清这段音乐，先不记进歌单。"
    best = None
    for song in songs[:2]:
        url = track_url(song.mid)
        if cancelled.is_set() or not url:
            break
        try:
            sample = read_music_sample(url, cancelled, None)
            if cancelled.is_set():
                break
            dynamics = describe_audio(sample)
            if not dynamics or "静音" in dynamics or sample.end_ms - sample.start_ms < 2000:
                continue
            phrase = analyze(sample)
        except DecoderMissing:
            if client:
                return Listen(song, "", "", b"", missing_decoder=True)
            raise
        except MusicUnavailable as exc:
            error = str(exc)
            continue
        except (EOFError, ValueError, wave.Error):
            continue
        shape = ""
        if phrase:
            notes = phrase["notes"]
            gap = median(b[0]-a[0] for a, b in zip(notes, notes[1:]))
            delta = notes[-1][2] - notes[0][2]
            shape = ("紧凑" if gap < 340 else "舒缓") + ("上扬" if delta >= 2 else "下落" if delta <= -2 else "回旋")
            dynamics = phrase["observation"] + "，我觉得" + phrase["impression"] + "。" + dynamics
        result = Listen(song, dynamics, shape, sample.wav)
        if not preferred or shape in preferred:
            return result
        if best is None or (not best.shape and shape):
            best = result
    if best is not None and not cancelled.is_set():
        return best
    if client and not cancelled.is_set() and track_url(songs[0].mid):
        # A native player can have its own license. This is only a candidate until verified.
        return Listen(songs[0], "", "", b"")
    raise MusicUnavailable(error)
