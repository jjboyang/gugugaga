"""The preferences and works explicitly shared with Dafeiyu."""
from __future__ import annotations

from dataclasses import dataclass
import json
from time import time
from typing import TYPE_CHECKING

from pet.explore.exploration_growth import goal_key
from pet.family.family_recall import FamilyRecall
from pet.memory.recall import Memory

if TYPE_CHECKING:
    from pet.explore.exploration_video import AudioSample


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
    audio_summary: str = ""
    audio_start_ms: int | None = None
    audio_end_ms: int | None = None
    transcript: str = ""
    melody: dict | None = None
    speech_sample: AudioSample | None = None
    extra_frames: tuple[tuple[int, bytes], ...] = ()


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
            CREATE TABLE IF NOT EXISTS family_chat_turns (
                share_id INTEGER NOT NULL REFERENCES family_shares(id),
                position INTEGER NOT NULL,
                text TEXT NOT NULL,
                reply TEXT NOT NULL DEFAULT '',
                created REAL,
                PRIMARY KEY (share_id, position)
            );
            CREATE TABLE IF NOT EXISTS family_voice_messages (
                share_id INTEGER NOT NULL, position INTEGER NOT NULL,
                duration_ms INTEGER NOT NULL, audio BLOB NOT NULL,
                PRIMARY KEY (share_id, position),
                FOREIGN KEY (share_id, position) REFERENCES family_chat_turns(share_id, position)
            );
            CREATE TABLE IF NOT EXISTS family_capability_help (
                share_id INTEGER NOT NULL, position INTEGER NOT NULL,
                origin TEXT NOT NULL, task_id INTEGER NOT NULL,
                PRIMARY KEY (share_id, position),
                FOREIGN KEY (share_id, position) REFERENCES family_chat_turns(share_id, position)
            );
            CREATE INDEX IF NOT EXISTS family_capability_help_by_task
                ON family_capability_help(origin, task_id, position);
            CREATE TABLE IF NOT EXISTS family_exploration_help_topics (
                outing_id INTEGER PRIMARY KEY REFERENCES exploration_trials(outing_id),
                share_id INTEGER UNIQUE NOT NULL REFERENCES family_shares(id)
            );
            CREATE TABLE IF NOT EXISTS family_study_help_topics (
                study_id INTEGER PRIMARY KEY REFERENCES study_tasks(id),
                share_id INTEGER UNIQUE NOT NULL REFERENCES family_shares(id)
            );
            CREATE TABLE IF NOT EXISTS family_goal_help_topics (
                goal_id INTEGER PRIMARY KEY REFERENCES exploration_goals(id),
                share_id INTEGER UNIQUE NOT NULL REFERENCES family_shares(id)
            );
        """)
        if not any(c["name"] == "is_hum" for c in db.execute("PRAGMA table_info(family_voice_messages)")):
            db.execute("ALTER TABLE family_voice_messages ADD COLUMN is_hum INTEGER NOT NULL DEFAULT 0")
        if not any(column["name"] == "created" for column in db.execute("PRAGMA table_info(family_chat_turns)")):
            db.execute("ALTER TABLE family_chat_turns ADD COLUMN created REAL")
        db.execute("""CREATE TABLE IF NOT EXISTS family_share_audio (
            share_id INTEGER PRIMARY KEY REFERENCES family_shares(id),
            summary TEXT NOT NULL, start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL,
            transcript TEXT NOT NULL
        )""")
        if not any(c["name"] == "melody" for c in db.execute("PRAGMA table_info(family_share_audio)")):
            db.execute("ALTER TABLE family_share_audio ADD COLUMN melody TEXT")
        db.execute("""CREATE TABLE IF NOT EXISTS family_share_context (
            share_id INTEGER PRIMARY KEY REFERENCES family_shares(id), messages TEXT NOT NULL
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS family_share_frames (
            share_id INTEGER NOT NULL REFERENCES family_shares(id), time_ms INTEGER NOT NULL, jpeg BLOB NOT NULL,
            PRIMARY KEY(share_id, time_ms)
        )""")
        self.recall = FamilyRecall(db)
        self.archive = Memory(db)

    def save(self, message, use_for_exploration, now, *, context=()):
        with self.db:
            share_id = self._insert(message, use_for_exploration, now)
            self.archive.chat(share_id)
            if context:
                self.db.execute("INSERT INTO family_share_context VALUES (?,?)",
                                (share_id, json.dumps(context, ensure_ascii=False)))
            return share_id

    def share_context(self, share_id):
        row = self.db.execute("SELECT messages FROM family_share_context WHERE share_id=?", (share_id,)).fetchone()
        return json.loads(row["messages"]) if row else []

    def local_only(self, share_id, position):
        ref = f"chat:{share_id}:{position}"
        return bool(self.db.execute("""SELECT 1 FROM memory_local_turns WHERE ref=?
            UNION ALL SELECT 1 FROM memory_exclusions WHERE ref=?""", (ref, ref)).fetchone())

    def extra_frames(self, share_id):
        return self.db.execute("SELECT time_ms, jpeg FROM family_share_frames WHERE share_id=? ORDER BY time_ms",
                               (share_id,)).fetchall()

    def _insert(self, message, use_for_exploration, now):
        reply = "" if message.kind == "text" else "链接收下啦。"
        share_id = self.db.execute("""
            INSERT INTO family_shares(created,text,kind,url,note,topic,title,artist,start_ms,use_for_exploration,reply)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
        """, (now, message.text, message.kind, message.url, message.note, message.topic, message.title,
              message.artist, message.start_ms, use_for_exploration, reply)).lastrowid
        self.recall.index_share(share_id)
        return share_id

    def exploration_help_topic(self, origin, task_id, purpose):
        table, key = {"goal": ("family_goal_help_topics", "goal_id"),
                      "exploration": ("family_exploration_help_topics", "outing_id"),
                      "study": ("family_study_help_topics", "study_id")}[origin]
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            topic = self.db.execute(f"SELECT share_id FROM {table} WHERE {key}=?", (task_id,)).fetchone()
            if topic:
                return topic["share_id"]
            share_id = self._insert(SharedMessage(purpose, title=purpose), False, time())
            intro = "这件事我还在想办法。你有什么线索可以直接跟我说呀。"
            if origin == "study":
                row = self.db.execute("SELECT line FROM study_tasks WHERE id=?", (task_id,)).fetchone()
                intro = f"「{row['line']}」这句，你可以直接跟我说「意思是……」，我会记住的。"
            self.db.execute("INSERT INTO family_chat_turns(share_id,position,text,reply) VALUES (?,0,'',?)",
                            (share_id, intro))
            self.db.execute(f"INSERT INTO {table}({key},share_id) VALUES (?,?)", (task_id, share_id))
            return share_id

    def recent(self, include_id=None):
        return self.db.execute("""
            SELECT id, text, kind, title, artist, reply, use_for_exploration
            FROM family_shares WHERE id IN (SELECT id FROM family_shares ORDER BY id DESC LIMIT 50)
                OR id=? ORDER BY id DESC
        """, (include_id,)).fetchall()

    def get(self, share_id):
        return self.db.execute("""SELECT s.*, a.summary AS audio_summary, a.start_ms AS audio_start_ms,
            a.end_ms AS audio_end_ms, a.transcript AS audio_transcript, a.melody FROM family_shares s
            LEFT JOIN family_share_audio a ON a.share_id=s.id WHERE s.id=?""", (share_id,)).fetchone()

    def append_turn(self, share_id, text, help_item=None):
        with self.db:
            position, = self.db.execute("""
                INSERT INTO family_chat_turns(share_id,position,text,created)
                SELECT ?, COALESCE(MAX(position),0)+1, ?, ? FROM family_chat_turns WHERE share_id=?
                RETURNING position
            """, (share_id, text, time(), share_id)).fetchone()
            self.recall.index_turn(share_id, position, text)
            if help_item:
                self.db.execute("INSERT INTO family_capability_help VALUES (?,?,?,?)",
                                (share_id, position, *help_item))
            else:
                self.archive.chat(share_id, position)
            return position

    def help_for_turn(self, share_id, position):
        return self.db.execute("SELECT origin, task_id FROM family_capability_help WHERE share_id=? AND position=?",
                               (share_id, position)).fetchone()

    def help_notes(self, origin, task_id, *, before=None, limit=3):
        return self.db.execute("""
            SELECT t.text FROM family_capability_help h
            JOIN family_chat_turns t ON t.share_id=h.share_id AND t.position=h.position
            WHERE h.origin=? AND h.task_id=? AND (? IS NULL OR h.position<?)
            ORDER BY h.position DESC LIMIT ?
        """, (origin, task_id, before, before, limit)).fetchall()[::-1]

    def turns(self, share_id, *, before=None, limit=50):
        return self.db.execute("""
            SELECT position,text,reply FROM family_chat_turns WHERE share_id=? AND position>0
            AND (? IS NULL OR position<?) ORDER BY position DESC LIMIT ?
        """, (share_id, before, before, limit)).fetchall()[::-1]

    def root_reply(self, share_id):
        row = self.db.execute("""
            SELECT reply FROM family_chat_turns WHERE share_id=? AND position=0
        """, (share_id,)).fetchone()
        return row["reply"] if row else ""

    def finish_turn(self, share_id, position, reply, *, local=False):
        with self.db:
            if local:
                self.db.execute("INSERT OR IGNORE INTO memory_local_turns VALUES(?)",
                                (f"chat:{share_id}:{position}",))
                self.db.execute("DELETE FROM family_recall_terms WHERE share_id=? AND position=?",
                                (share_id, position))
                if position == 0:
                    self.db.execute("UPDATE family_shares SET use_for_exploration=0 WHERE id=?", (share_id,))
            if position == 0:
                self.db.execute("DELETE FROM family_voice_messages WHERE share_id=? AND position=0", (share_id,))
                self.db.execute("""
                    INSERT INTO family_chat_turns(share_id,position,text,reply) VALUES (?,0,'',?)
                    ON CONFLICT(share_id,position) DO UPDATE SET reply=excluded.reply
                """, (share_id, reply))
            else:
                self.db.execute("""
                    UPDATE family_chat_turns SET reply=? WHERE share_id=? AND position=? AND reply=''
                """, (reply, share_id, position))

    def save_discovery_voice(self, text, line, duration_ms, audio):
        # No invented user turn, preference or exploration clue.
        with self.db:
            share_id = self.db.execute("""
                INSERT INTO family_shares(created,text,kind,url,note,topic,title,artist,use_for_exploration,reply)
                VALUES (?,'','text','','','',?,'',0,?)
            """, (time(), text[:40] or "鲸鲸的小发现", text)).lastrowid
            self.db.execute("INSERT INTO family_chat_turns(share_id,position,text,reply) VALUES (?,0,'',?)",
                            (share_id, line))
            self.db.execute("INSERT INTO family_voice_messages(share_id,position,duration_ms,audio) VALUES (?,0,?,?)", (share_id, duration_ms, audio))
        return share_id, 0

    def attach_voice(self, ticket, reply, duration_ms, audio, *, is_hum=False):
        # A reread can replace the opening reply during inference.
        with self.db:
            return self.db.execute("""
                INSERT OR REPLACE INTO family_voice_messages(share_id,position,duration_ms,audio,is_hum)
                SELECT share_id,position,?,?,? FROM family_chat_turns
                WHERE share_id=? AND position=? AND reply=?
            """, (duration_ms, audio, is_hum, *ticket, reply)).rowcount

    def voice_lengths(self, share_id):
        return dict(self.db.execute(
            "SELECT position,duration_ms FROM family_voice_messages WHERE share_id=?", (share_id,)))

    def hum_positions(self, share_id):
        return {row[0] for row in self.db.execute(
            "SELECT position FROM family_voice_messages WHERE share_id=? AND is_hum=1", (share_id,))}

    def audio(self, ticket):
        row = self.db.execute("SELECT audio FROM family_voice_messages WHERE share_id=? AND position=?", ticket).fetchone()
        return row[0] if row else b""

    def begin_read(self, share_id):
        with self.db:
            return self.db.execute("""
                UPDATE family_shares SET revision=revision+1 WHERE id=? AND kind IN ('video','music')
                RETURNING revision, kind, url, title, artist, start_ms
            """, (share_id,)).fetchone()

    def finish_read(self, share_id, revision, reading, *, moment=None):
        with self.db:
            if reading.audio_summary or reading.evidence or reading.jpeg:
                # Keep the displayed samples from one read together, even when the new
                # clip has a different set of available tracks.
                changed = self.db.execute("""
                    UPDATE family_shares SET start_ms=COALESCE(?,start_ms),
                        evidence='', evidence_ms=NULL, jpeg=NULL, frame_ms=NULL
                    WHERE id=? AND revision=?
                """, (moment, share_id, revision)).rowcount
                if not changed:
                    return
                self.db.execute("DELETE FROM family_share_audio WHERE share_id=?", (share_id,))
                self.db.execute("DELETE FROM family_share_frames WHERE share_id=?", (share_id,))
            updated = self.db.execute("""
                UPDATE family_shares SET reply=?,
                    title=COALESCE(NULLIF(?,''), title), artist=COALESCE(NULLIF(?,''), artist),
                    url=COALESCE(NULLIF(?,''), url),
                    evidence=COALESCE(NULLIF(?,''), evidence), evidence_ms=COALESCE(?, evidence_ms),
                    jpeg=COALESCE(?,jpeg), frame_ms=COALESCE(?,frame_ms)
                WHERE id=? AND revision=?
            """, (reading.reply, reading.title, reading.artist, reading.url, reading.evidence,
                  reading.evidence_ms, reading.jpeg, reading.frame_ms, share_id, revision)).rowcount
            if updated:
                if reading.jpeg:
                    self.db.executemany("INSERT OR IGNORE INTO family_share_frames VALUES (?,?,?)",
                                        ((share_id, ms, jpeg) for ms, jpeg in reading.extra_frames))
                if reading.audio_summary and reading.audio_start_ms is not None and reading.audio_end_ms is not None:
                    self.db.execute("""INSERT OR REPLACE INTO family_share_audio
                                    (share_id,summary,start_ms,end_ms,transcript,melody) VALUES (?,?,?,?,?,?)""",
                                    (share_id, reading.audio_summary, reading.audio_start_ms,
                                     reading.audio_end_ms, reading.transcript,
                                     json.dumps(reading.melody, ensure_ascii=False) if reading.melody else None))
                self.recall.index_share(share_id, replace=True)
                self.archive.chat(share_id)

    def set_use(self, share_id, enabled):
        with self.db:
            self.db.execute("UPDATE family_shares SET use_for_exploration=? WHERE id=?", (enabled, share_id))

    def candidates(self):
        return self.db.execute("""
            SELECT id, kind, url, note, topic, title, artist FROM family_shares
            WHERE use_for_exploration=1 AND NOT EXISTS (
                SELECT 1 FROM memory_preferences p WHERE p.ref='chat:'||family_shares.id||':0'
                AND (p.stance='avoid' OR p.until IS NOT NULL OR EXISTS (
                SELECT 1 FROM memory_preferences n WHERE n.subject=p.subject AND n.until IS NULL AND n.stance='avoid')))
            ORDER BY id DESC LIMIT 24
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
        # Bring a small number of older, explicitly authorized memories back into rotation.
        if self.archive.enabled():
            for memory in self.archive.important():
                if memory["kind"] != "chat" or not memory["ref"].endswith(":0"):
                    continue
                row = self.db.execute("""SELECT p.name FROM memory_preferences p JOIN family_shares s
                    ON p.ref='chat:'||s.id||':0' WHERE p.ref=? AND s.use_for_exploration
                    AND p.stance IN ('like','wish') AND p.until IS NULL LIMIT 1""", (memory["ref"],)).fetchone()
                if row and goal_key(row[0]) not in seen:
                    seen.add(goal_key(row[0]))
                    topics.append((row[0], "text", 3 if memory["pinned"] else 1))
        return topics

    def share_for_outing(self, outing_id):
        return self.db.execute("""
            SELECT s.topic, s.title FROM outings_family_shares o
            JOIN family_shares s ON s.id=o.share_id
            WHERE o.outing_id=? AND s.use_for_exploration=1 AND NOT EXISTS (
                SELECT 1 FROM memory_preferences p WHERE p.ref='chat:'||s.id||':0'
                AND (p.stance='avoid' OR p.until IS NOT NULL OR EXISTS (
                SELECT 1 FROM memory_preferences n WHERE n.subject=p.subject AND n.until IS NULL AND n.stance='avoid')))
        """, (outing_id,)).fetchone()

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
