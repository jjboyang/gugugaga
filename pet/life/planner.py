"""Local decisions. All time inputs are explicit so sleep and restarts are reproducible."""
from dataclasses import asdict, dataclass, fields
import json


@dataclass
class Settings:
    enabled: bool = True
    mode: str = "background"
    music: bool = False
    client: bool = False
    sound: bool = False


@dataclass
class Mood:
    curiosity: float = 68
    boredom: float = 28
    energy: float = 85
    sharing: float = 14
    attachment: float = 35
    satisfaction: float = 48

    def adjust(self, **changes):
        for name, amount in changes.items():
            setattr(self, name, min(100, max(0, getattr(self, name) + amount)))

    def elapse(self, minutes, resting):
        minutes = min(240, max(0, minutes))
        self.adjust(curiosity=minutes * .37, boredom=minutes * .74,
                    energy=minutes * (1.5 if resting else .15),
                    sharing=-minutes * .08, attachment=minutes * .34,
                    satisfaction=-minutes * .26)

    def feedback(self, event):
        self.adjust(**{
            "explore": dict(curiosity=-30, boredom=-36, energy=-18, sharing=28, satisfaction=20),
            "music": dict(curiosity=-9, boredom=-32, energy=-6, sharing=18, satisfaction=15),
            "together": dict(attachment=-48, boredom=-20, sharing=-30, satisfaction=23),
            "touch": dict(attachment=-23, boredom=-5, satisfaction=7),
            "invite": dict(sharing=-18),
            "failed": dict(energy=-5, satisfaction=-6, curiosity=3),
            "company": dict(attachment=-15, boredom=-8, satisfaction=5),
        }[event])

    def decide(self, allowed, last, rng, preferences=None):
        # A quiet spell competes with every activity, even with quota left.
        if self.energy < 25:
            return "rest"
        interest = self.curiosity * .65 + self.boredom * .45
        scores = {
            "explore": interest + self.energy * .16,
            "music": self.boredom * .55 + (100 - self.satisfaction) * .45 + self.curiosity * .26,
            "company": self.attachment * .63 + self.sharing * .3,
            "share": self.sharing * .82 + self.attachment * .38,
            "rest": 85 - self.energy,
            "quiet": 16 + self.satisfaction * .55,
        }
        for activity, bonus in (preferences or {}).items():
            if activity in allowed:
                scores[activity] += max(-9, min(9, bonus))
        return max(sorted(set(allowed) | {"quiet", "rest"}),
                   key=lambda k: scores[k] + rng.uniform(-7, 7) - (18 if k == last else 0))


REASONS = {
    "rest": "有点累了，趴一会儿再出门。",
    "quiet": "刚才挺开心的，发会儿呆也好。",
    "company": "想你啦，在旁边陪你一会儿。",
    "explore": "有点好奇，想出去找点新东西。",
    "music": "想换个心情，去挑一首歌。",
    "share": "攒了点有意思的东西，想跟你说说。",
}


class Journal:
    """Uses the existing local music DB on its owning Qt thread, with independent tables."""

    def __init__(self, db, now):
        self.db = db
        db.executescript("""
            CREATE TABLE IF NOT EXISTS life_state (
                id INTEGER PRIMARY KEY CHECK(id=1), preferences TEXT, mood TEXT,
                updated REAL, due REAL, last TEXT, music_day TEXT, attempts INTEGER, music_due REAL
            );
            CREATE TABLE IF NOT EXISTS life_log (at REAL, detail TEXT);
            CREATE TABLE IF NOT EXISTS life_songs (
                mid TEXT PRIMARY KEY, title TEXT, artist TEXT, note TEXT, shape TEXT,
                listens INTEGER DEFAULT 0, picked INTEGER DEFAULT 0, shared INTEGER DEFAULT 0,
                heard REAL, invited INTEGER DEFAULT 0
            );
        """)
        self.settings, self.mood = Settings(), Mood()
        self.updated, self.due, self.last = now, now + 60, ""
        self.music_day, self.attempts, self.music_due = "", 0, 0
        row = db.execute("SELECT * FROM life_state WHERE id=1").fetchone()
        if row:
            _, prefs, mood, self.updated, self.due, self.last, self.music_day, self.attempts, self.music_due = row
            for obj, data in ((self.settings, prefs), (self.mood, mood)):
                values = json.loads(data)
                for field in fields(obj):
                    value = values.get(field.name)
                    if field.type is float and type(value) in (float, int):
                        setattr(obj, field.name, min(100., max(0., float(value))))
                    elif type(value) is field.type:
                        setattr(obj, field.name, value)
            if self.settings.mode not in ("background", "free", "together"):
                self.settings.mode = "background"
            self.advance(now, offline=True)

    def advance(self, now, offline=False):
        self.mood.elapse((now - self.updated) / 60, offline or self.last == "rest")
        self.updated = now

    def save(self, detail=""):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO life_state VALUES (1,?,?,?,?,?,?,?,?)",
                            (json.dumps(asdict(self.settings)), json.dumps(asdict(self.mood)),
                             self.updated, self.due, self.last, self.music_day, self.attempts, self.music_due))
            if detail:
                self.db.execute("INSERT INTO life_log VALUES (?,?)", (self.updated, detail))
                self.db.execute("DELETE FROM life_log WHERE rowid NOT IN "
                                "(SELECT rowid FROM life_log ORDER BY rowid DESC LIMIT 40)")

    def log(self):
        return self.db.execute("SELECT * FROM life_log ORDER BY rowid DESC").fetchall()

    def music_available(self, day, now):
        return self.settings.music and now >= self.music_due and (day != self.music_day or self.attempts < 6)

    def reserve_music(self, day, now):
        if not self.music_available(day, now):
            return False
        self.attempts = self.attempts + 1 if self.music_day == day else 1
        self.music_day, self.music_due = day, now + 1800
        self.save()
        return True

    def heard(self, song, note, shape, picked):
        # Decoded audio or verified playback only. A user replay is not a personal pick.
        with self.db:
            self.db.execute("""
                INSERT INTO life_songs(mid,title,artist,note,shape,listens,picked,heard)
                VALUES (?,?,?,?,?,1,?,?) ON CONFLICT(mid) DO UPDATE SET
                    listens=listens+1, picked=picked+excluded.picked,
                    note=CASE WHEN excluded.shape='' AND shape!='' THEN note ELSE excluded.note END,
                    shape=CASE WHEN excluded.shape='' THEN shape ELSE excluded.shape END, heard=excluded.heard
            """, (song.mid, song.title, song.artist, note, shape, int(picked), self.updated))

    def songs(self):
        return self.db.execute("SELECT * FROM life_songs ORDER BY heard DESC LIMIT 200").fetchall()

    def shared(self, mid):
        with self.db:
            self.db.execute("UPDATE life_songs SET shared=shared+1 WHERE mid=?", (mid,))

    def invite(self, mid):
        with self.db:
            self.db.execute("UPDATE life_songs SET invited=1 WHERE mid=?", (mid,))
