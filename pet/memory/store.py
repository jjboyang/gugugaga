"""Incremental SQLite projection of grounded experiences. All writes use the owning UI thread."""
from datetime import date, datetime
import re
import time
from uuid import uuid4

from pet.family.family_recall import plain, recall_query
from pet.memory.chinese import BRIDGE, COMMON, FORGET, NAMED, QUESTION, key, preferences, vector

EVIDENCE = {"article": "正文", "subtitle": "字幕", "transcript": "转写", "audio_transcript": "音频转写",
            "video_frame": "画面"}
LABELS = {"chat": "你说过", "outing": "鲸鲸探索", "music": "鲸鲸试听", "together": "一起听",
          "skill": "学会了", "daily": "日常"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    ref TEXT PRIMARY KEY, kind TEXT, stamp REAL, actor TEXT, title TEXT, detail TEXT, evidence TEXT,
    importance INTEGER, source TEXT, family INTEGER, fresh INTEGER,
    recalled INTEGER DEFAULT 0, reinforced REAL DEFAULT 0, pinned INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS memories_time ON memories(kind,stamp DESC);
CREATE INDEX IF NOT EXISTS memories_recent ON memories(stamp DESC);
CREATE INDEX IF NOT EXISTS memories_source ON memories(source,kind);
CREATE INDEX IF NOT EXISTS memories_important ON memories(pinned DESC,importance DESC,stamp DESC);
CREATE TABLE IF NOT EXISTS memory_vectors (
    ref TEXT, term TEXT, weight REAL, PRIMARY KEY(ref,term)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS memory_terms ON memory_vectors(term,weight DESC);
CREATE TABLE IF NOT EXISTS memory_links (
    ref TEXT, entity TEXT, name TEXT, PRIMARY KEY(ref,entity)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS memory_entities ON memory_links(entity);
CREATE TABLE IF NOT EXISTS memory_bridges (
    ref TEXT, first TEXT, second TEXT, PRIMARY KEY(ref,first,second)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS memory_neighbors ON memory_bridges(first);
CREATE TABLE IF NOT EXISTS memory_preferences (
    ref TEXT, subject TEXT, name TEXT, stance TEXT, clause TEXT, since REAL, until REAL,
    PRIMARY KEY(ref,subject)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS memory_timeline ON memory_preferences(subject,since DESC);
CREATE INDEX IF NOT EXISTS memory_current ON memory_preferences(until,since DESC);
CREATE TABLE IF NOT EXISTS memory_exclusions (ref TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS memory_aliases (
    ref TEXT, alias TEXT, name TEXT, PRIMARY KEY(ref,alias,name)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS memory_alias_by_name ON memory_aliases(alias);
CREATE TABLE IF NOT EXISTS memory_local_turns (ref TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS memory_cursor (kind TEXT PRIMARY KEY, last INTEGER, ceiling INTEGER);
CREATE TABLE IF NOT EXISTS memory_invitations (day TEXT PRIMARY KEY, entity TEXT UNIQUE, ref TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS memory_settings (id INTEGER PRIMARY KEY CHECK(id=1), proactive INTEGER);
INSERT OR IGNORE INTO memory_settings VALUES (1,1);
"""


class Store:
    def __init__(self, db):
        self.db, self.music = db, None
        self.on_forget = None
        self.listening = None
        db.executescript(SCHEMA)

    def get(self, ref):
        return self.db.execute("SELECT * FROM memories WHERE ref=?", (ref,)).fetchone()

    def _remove(self, ref):
        for table in ("memory_vectors", "memory_links", "memory_bridges", "memory_preferences", "memory_aliases"):
            self.db.execute(f"DELETE FROM {table} WHERE ref=?", (ref,))

    def _write(self, ref, kind, stamp, actor, title, detail, evidence, importance, *, source="",
               family=None, fresh=False, entities=(), tags="", facts=(), bridges=()):
        if self.db.execute("SELECT 1 FROM memory_exclusions WHERE ref=?", (ref,)).fetchone():
            return
        if self.get(ref):
            self._remove(ref)
        elif kind in ("together", "skill") and not self.db.execute(
                "SELECT 1 FROM memories WHERE kind=? LIMIT 1", (kind,)).fetchone():
            importance = 12
        title, detail = plain(title or "")[:110], plain(detail or "")[:360]
        self.db.execute("""INSERT INTO memories
            (ref,kind,stamp,actor,title,detail,evidence,importance,source,family,fresh)
            VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(ref) DO UPDATE SET
            title=excluded.title, detail=excluded.detail, evidence=excluded.evidence,
            importance=excluded.importance, source=excluded.source, actor=excluded.actor""",
                        (ref, kind, stamp, actor, title, detail, evidence, importance, source, family, int(fresh)))
        features = vector(" ".join((title, detail, tags)))
        self.db.executemany("INSERT INTO memory_vectors VALUES(?,?,?)",
                            ((ref, term, weight) for term, weight in features.items()))
        links = {key(n): n for n in entities if n and 2 <= len(key(n)) <= 60 and n not in COMMON}
        self.db.executemany("INSERT INTO memory_links VALUES(?,?,?)",
                            ((ref, k, n) for k, n in links.items()))
        for a, b in bridges:
            if key(a) in links and key(b) in links and key(a) != key(b):
                self.db.executemany("INSERT OR IGNORE INTO memory_bridges VALUES(?,?,?)",
                                    ((ref, key(a), key(b)), (ref, key(b), key(a))))
        for name, stance, clause in facts:
            subject = key(name)
            # Backfill may arrive after a correction. Never let an older fact displace it.
            end = None
            if stance != "past":
                end = self.db.execute("""SELECT MIN(since) FROM memory_preferences
                    WHERE subject=? AND since>? AND stance!='past'""", (subject, stamp)).fetchone()[0]
                self.db.execute("""UPDATE memory_preferences SET until=?
                    WHERE subject=? AND since<=? AND (until IS NULL OR until>?) AND stance!='past'""",
                                (stamp, subject, stamp, stamp))
            self.db.execute("INSERT OR REPLACE INTO memory_preferences VALUES(?,?,?,?,?,?,?)",
                            (ref, subject, name, stance, clause, stamp, end))
        return ref

    def chat(self, share_id, position=0):
        row = self.db.execute("""SELECT s.kind,s.text,s.title,s.artist,s.note,s.created,t.text AS message,
            t.created AS spoken FROM family_shares s LEFT JOIN family_chat_turns t
            ON t.share_id=s.id AND t.position=? WHERE s.id=?""", (position, share_id)).fetchone()
        if not row or (not row["text"] and not position):
            return
        text = row["message"] if position else row["text"] if row["kind"] == "text" else row["note"]
        text = plain(text or "")
        title = row["title"] if not position else ""
        if not position and self.db.execute("""SELECT 1 FROM family_exploration_help_topics WHERE share_id=?
                UNION ALL SELECT 1 FROM family_study_help_topics WHERE share_id=?
                UNION ALL SELECT 1 FROM family_goal_help_topics WHERE share_id=?""",
                (share_id, share_id, share_id)).fetchone():
            return
        # “我小时候看过……，记得……” describes an experience even though it contains a recall cue.
        personal = re.match(r"^(我|爸爸)(?:小时候|以前|曾经|当时|记得|喜欢|不喜欢|去了|看过|听过)", text)
        if FORGET.match(text) or not title and (not text or QUESTION.search(text)
                or (not personal and recall_query(text)) or self.db.execute(
                    "SELECT 1 FROM family_capability_help WHERE share_id=? AND position=?",
                    (share_id, position)).fetchone()):
            return
        facts = list(preferences(text))
        importance = 9 if re.search(r"记住|记下|第一次|小时候", text) else 7 if facts else 4
        ref = self._write(f"chat:{share_id}:{position}", "chat", row["spoken"] or row["created"], "爸爸",
                           title, text, row["kind"] if not position else "text", importance,
                           family=share_id, entities=[title, *NAMED.findall(text), *(f[0] for f in facts)],
                           tags=row["artist"] if title else "", facts=facts)
        # Learn explicit alternate names from family only. Expand searches, never permissions.
        if ref and not QUESTION.search(text):
            for a, b in re.findall(r"《([^《》]{2,40})》(?:也叫|又名|又叫|的别名是)《([^《》]{2,40})》", text):
                self.db.executemany("INSERT OR IGNORE INTO memory_aliases VALUES(?,?,?)",
                                    ((ref, key(a), b), (ref, key(b), a)))
        return ref

    def outing(self, outing_id):
        row = self.db.execute("""SELECT o.state,o.started,o.evidence_kind,o.title,o.observation,
            i.source,i.liked_detail,i.subject FROM outings o JOIN exploration_impressions i ON i.outing_id=o.id
            WHERE o.id=?""", (outing_id,)).fetchone()
        if not row or row["state"] != "done" or row["evidence_kind"] not in EVIDENCE or not row["source"]:
            return
        body = plain(row["observation"] or "")
        if not body:
            return
        # Only an affirmative relationship in the actual note can connect differently named works.
        pairs = [pair for clause in re.split(r"[。！!；;\n]", body)
                 if not re.search(r"不|没|猜|可能|或许|好像|是否|[?？]", clause) for pair in BRIDGE.findall(clause)]
        return self._write(f"outing:{outing_id}", "outing", row["started"], "鲸鲸", row["title"], body,
                           row["evidence_kind"], 5 if row["liked_detail"] else 3,
                           source=row["source"], entities=[row["title"], row["subject"], *NAMED.findall(body)],
                           tags=" ".join((row["liked_detail"] or "", row["subject"] or "")), bridges=pairs)

    def skill(self, task_id, *, fresh=True):
        row = self.db.execute("SELECT * FROM study_tasks WHERE id=? AND state='done'", (task_id,)).fetchone()
        if row:
            try:
                stamp = time.time() if fresh else datetime.fromisoformat(row["day"]).timestamp()
            except (ValueError, OverflowError, OSError):
                stamp = 0
            return self._write(f"skill:{task_id}", "skill", stamp, "鲸鲸", row["title"],
                               f'{row["lang"]}「{row["line"]}」大意是「{row["answer"]}」', row["method"],
                               9 if row["method"] == "taught" else 7,
                               source=("qq:" if row["kind"] == "song" else "") + row["source"],
                               entities=[row["title"], row["line"], row["answer"]],
                               tags="学会 歌词" if row["kind"] == "song" else "学会 字幕",
                               fresh=fresh and bool(row["automatic"]))

    def song(self, song, stamp, *, together=False, picked=False, note=""):
        kind = "together" if together else "music"
        with self.db:
            return self._write(f"{kind}:{uuid4().hex}", kind, stamp, "我们" if together else "鲸鲸",
                               song.title, " ".join(filter(None, (song.artist, note))),
                               "confirmed" if together else "picked" if picked else "preview",
                               9 if together else 5 if picked else 3, source="qq:" + song.mid,
                               entities=[song.title], tags="一起听 歌曲" if together else "试听 歌曲",
                               fresh=picked and not together)

    def routine(self, action, stamp, detail):
        if action in {"company", "rest"}:
            ref = f"daily:{date.fromtimestamp(stamp)}:{action}"
            with self.db:
                if not self.get(ref):
                    self._write(ref, "daily", stamp, "鲸鲸", "陪伴" if action == "company" else "休息",
                                detail, action, 2)

    def _legacy_song(self, row):
        # Earlier versions only counted shared playback. Its date cannot be reconstructed.
        for kind in (("music", "together") if row["shared"] else ("music",)):
            joint = kind == "together"
            self._write(f'legacy:{kind}:{row["mid"]}', kind, 0 if joint else row["heard"] or 0,
                        "我们" if joint else "鲸鲸", row["title"], row["artist"] or "",
                        "aggregate", 8 if joint else 4, source="qq:" + row["mid"], entities=[row["title"]],
                        tags="一起听 歌曲" if joint else "试听 歌曲")

    def prepare(self, music=None):
        """Take high-water marks only. New events are written directly."""
        self.music = music
        tables = {row[0] for row in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        with self.db:
            for table in ("family_shares", "family_chat_turns", "outings", "study_tasks", "life_songs"):
                conn = music if table == "life_songs" else self.db if table in tables else None
                if conn is None or self.db.execute("SELECT 1 FROM memory_cursor WHERE kind=?", (table,)).fetchone():
                    continue
                last = conn.execute(f"SELECT COALESCE(MAX(rowid),0) FROM {table}").fetchone()[0]
                self.db.execute("INSERT INTO memory_cursor VALUES(?,0,?)", (table, last))

    def step(self, size=24):
        """Import one bounded page with the cursor and changes committed atomically."""
        cursor = self.db.execute("""SELECT * FROM memory_cursor WHERE last<ceiling AND
            (kind!='life_songs' OR ?) ORDER BY rowid LIMIT 1""", (self.music is not None,)).fetchone()
        if not cursor:
            return True
        table = cursor["kind"]
        columns = {"family_shares": "id", "family_chat_turns": "share_id,position", "outings": "id",
                   "study_tasks": "id", "life_songs": "mid,title,artist,shared,heard"}[table]
        conn = self.music if table == "life_songs" else self.db
        rows = conn.execute(f"""SELECT rowid AS rid,{columns} FROM {table}
            WHERE rowid>? AND rowid<=? ORDER BY rowid LIMIT ?""",
                            (cursor["last"], cursor["ceiling"], size)).fetchall()
        with self.db:
            for row in rows:
                if table == "family_chat_turns" and not row["position"]:
                    continue
                if table == "family_shares":
                    self.chat(row["id"])
                elif table == "family_chat_turns":
                    self.chat(row["share_id"], row["position"])
                elif table == "outings":
                    self.outing(row["id"])
                elif table == "study_tasks":
                    self.skill(row["id"], fresh=False)
                else:
                    self._legacy_song(row)
            last = rows[-1]["rid"] if len(rows) == size else cursor["ceiling"]
            self.db.execute("UPDATE memory_cursor SET last=? WHERE kind=?", (last, table))
        return False

    def pin(self, ref, pinned):
        with self.db:
            self.db.execute("UPDATE memories SET pinned=? WHERE ref=?", (pinned, ref))

    def reinforce(self, ref, now=None):
        now = time.time() if now is None else now
        with self.db:
            self.db.execute("""UPDATE memories SET recalled=MIN(8,recalled+1), reinforced=?
                WHERE ref=? AND (reinforced=0 OR reinforced<=?)""", (now, ref, now - 86400))

    def forget(self, ref):
        """Remove long-term recall and its indexes. Retain an exclusion to stop re-import."""
        with self.db:
            row = self.get(ref)
            if not row:
                return
            if self.on_forget:
                self.on_forget(ref)
            self._remove(ref)
            self.db.execute("DELETE FROM memories WHERE ref=?", (ref,))
            self.db.execute("INSERT OR IGNORE INTO memory_exclusions VALUES(?)", (ref,))
            self.db.execute("DELETE FROM memory_invitations WHERE ref=?", (ref,))
            if row["family"]:
                position = int(ref.split(":")[-1])
                self.db.execute("DELETE FROM family_recall_terms WHERE share_id=? AND position=?",
                                (row["family"], position))
                if not position:
                    self.db.execute("UPDATE family_shares SET use_for_exploration=0 WHERE id=?", (row["family"],))
