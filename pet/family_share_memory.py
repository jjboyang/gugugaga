"""The preferences and works explicitly shared with Dafeiyu."""
from __future__ import annotations

from dataclasses import dataclass

from pet.exploration_growth import goal_key


@dataclass(frozen=True)
class SharedMessage:
    text: str
    kind: str = "text"
    url: str = ""
    note: str = ""
    topic: str = ""
    title: str = ""
    artist: str = ""
    start_ms: int | None = None


@dataclass(frozen=True)
class ShareReading:
    reply: str
    title: str = ""
    artist: str = ""
    url: str = ""
    evidence: str = ""
    evidence_ms: int | None = None
    jpeg: bytes | None = None
    frame_ms: int | None = None


class FamilyShares:
    def __init__(self, db):
        self.db = db
        db.executescript("""
            CREATE TABLE IF NOT EXISTS family_shares (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created REAL NOT NULL, text TEXT NOT NULL, kind TEXT NOT NULL, url TEXT NOT NULL,
                note TEXT NOT NULL, topic TEXT NOT NULL, title TEXT NOT NULL, artist TEXT NOT NULL, start_ms INTEGER,
                use_for_exploration INTEGER NOT NULL, reply TEXT NOT NULL, evidence TEXT NOT NULL DEFAULT '',
                evidence_ms INTEGER, jpeg BLOB, frame_ms INTEGER, revision INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS outings_family_shares (
                outing_id INTEGER PRIMARY KEY REFERENCES outings(id),
                share_id INTEGER NOT NULL REFERENCES family_shares(id)
            );
        """)

    def save(self, message, use_for_exploration, now):
        reply = "鲸鲸，记下来啦。" if message.kind == "text" else "链接收下啦。"
        with self.db:
            return self.db.execute("""
                INSERT INTO family_shares(created,text,kind,url,note,topic,title,artist,start_ms,use_for_exploration,reply)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """, (now, message.text, message.kind, message.url, message.note, message.topic, message.title,
                  message.artist, message.start_ms, use_for_exploration, reply)).lastrowid

    def recent(self):
        return self.db.execute("""
            SELECT id, text, kind, title, artist, reply, use_for_exploration
            FROM family_shares ORDER BY id DESC LIMIT 50
        """).fetchall()

    def get(self, share_id):
        return self.db.execute("SELECT * FROM family_shares WHERE id=?", (share_id,)).fetchone()

    def begin_read(self, share_id):
        with self.db:
            return self.db.execute("""
                UPDATE family_shares SET revision=revision+1 WHERE id=? AND kind IN ('video','music')
                RETURNING revision, kind, url, title, artist, start_ms
            """, (share_id,)).fetchone()

    def finish_read(self, share_id, revision, reading):
        with self.db:
            self.db.execute("""
                UPDATE family_shares SET reply=?,
                    title=COALESCE(NULLIF(?,''), title), artist=COALESCE(NULLIF(?,''), artist),
                    url=COALESCE(NULLIF(?,''), url),
                    evidence=COALESCE(NULLIF(?,''), evidence), evidence_ms=COALESCE(?, evidence_ms),
                    jpeg=COALESCE(?,jpeg), frame_ms=COALESCE(?,frame_ms)
                WHERE id=? AND revision=?
            """, (reading.reply, reading.title, reading.artist, reading.url, reading.evidence,
                  reading.evidence_ms, reading.jpeg, reading.frame_ms, share_id, revision))

    def set_use(self, share_id, enabled):
        with self.db:
            self.db.execute("UPDATE family_shares SET use_for_exploration=? WHERE id=?", (enabled, share_id))

    def candidates(self):
        return self.db.execute("""
            SELECT id, kind, url, note, topic, title, artist FROM family_shares
            WHERE use_for_exploration=1 ORDER BY id DESC LIMIT 24
        """).fetchall()

    def topics(self):
        seen = set()
        topics = []
        for row in self.candidates():
            title = " ".join(filter(None, (row["title"], row["artist"])))
            word = (title or row["topic"]) if row["kind"] == "music" else (row["topic"] or title)
            key = goal_key(word)
            if len(key) >= 2 and key not in seen:
                seen.add(key)
                topics.append((word, row["kind"], 4))
        return topics

    def relate(self, outing_id, discovery, source):
        subject = goal_key(discovery.subject)
        evidence = tuple(goal_key(value) for value in (discovery.title, discovery.observation, discovery.subject))
        for row in self.candidates():
            if row["url"] == source:
                continue
            keywords = [goal_key(value) for value in (row["topic"], row["title"])]
            matched = any(len(word) >= 2 and any(word in field for field in evidence) for word in keywords)
            note = goal_key(row["note"] or row["topic"])
            if matched or (len(subject) >= 3 and subject in note):
                self.db.execute("INSERT OR IGNORE INTO outings_family_shares VALUES (?,?)", (outing_id, row["id"]))
                break
