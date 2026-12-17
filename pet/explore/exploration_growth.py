"""Persistent personal goals and the capabilities desktop exploration can request."""
from __future__ import annotations

from dataclasses import dataclass
import re
import shutil
import sys


@dataclass(frozen=True)
class Capability:
    name: str
    level: int
    scope: str


PUBLIC_SOURCES = Capability("公开资料", 3, "读取已配置来源的公开网页、视频简介和字幕。")
PUBLIC_TRANSCRIPTION = Capability("公开视频转写", 2, "将公开短音频交给已配置的 DeepSeek 转写。")
INSTALL_FFMPEG = Capability("安装 FFmpeg", 1, "通过系统包管理器安装，用于截取公开视频的画面和音频。")
TRANSCRIPTION_KEY = "deepseek_public_transcription"
FFMPEG_HELP = "https://github.com/jjboyang/gugugaga#读取视频片段"
MAX_ACTIVE_GOALS = 3
MAX_ATTEMPTS = 3
INSTALL_LEASE_SECONDS = 3600
SHARE_HOLD_SECONDS = 30 * 60
SHARE_LEARN_DAYS = 2


def ffmpeg_install_command():
    if sys.platform == "win32":
        winget = shutil.which("winget.exe")
        return [winget, "install", "--exact", "--id", "Gyan.FFmpeg", "--source", "winget"] if winget else None
    if sys.platform == "darwin":
        brew = shutil.which("brew")
        return [brew, "install", "ffmpeg"] if brew else None
    return None


def goal_key(question):
    return re.sub(r"[\W_]+", "", question.casefold())


def curiosity_key(text):
    key = goal_key(text)
    return key if key not in {"无", "暂无", "没有", "不想继续", "其他", "未知"} else ""


class ExplorationGrowth:
    def __init__(self, db):
        self.db = db
        db.executescript("""
            CREATE TABLE IF NOT EXISTS exploration_capability_preferences (
                capability TEXT PRIMARY KEY, allowed INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS exploration_goals (
                id INTEGER PRIMARY KEY,
                origin_id INTEGER NOT NULL UNIQUE REFERENCES outings(id),
                question TEXT NOT NULL, question_key TEXT NOT NULL UNIQUE,
                state TEXT NOT NULL DEFAULT 'open',
                last_attempt INTEGER REFERENCES outings(id),
                answer_id INTEGER UNIQUE REFERENCES outings(id), answer TEXT,
                misses INTEGER NOT NULL DEFAULT 0,
                video_url TEXT NOT NULL DEFAULT '',
                install_choice TEXT NOT NULL DEFAULT '',
                prompted INTEGER NOT NULL DEFAULT 0,
                install_started REAL
            );
            CREATE TABLE IF NOT EXISTS exploration_sharing_feedback (
                id INTEGER PRIMARY KEY,
                outing_id INTEGER UNIQUE REFERENCES outings(id),
                local_day TEXT NOT NULL,
                recorded_at REAL NOT NULL,
                hold_until REAL
            );
            CREATE TABLE IF NOT EXISTS exploration_project_evidence (
                outing_id INTEGER PRIMARY KEY REFERENCES outings(id),
                subject_key TEXT NOT NULL,
                subject TEXT NOT NULL,
                source TEXT NOT NULL,
                own_answer INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS project_evidence_by_subject ON exploration_project_evidence(subject_key);
            CREATE TABLE IF NOT EXISTS exploration_projects (
                subject_key TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                started_from INTEGER NOT NULL REFERENCES outings(id)
            );
        """)

    def hold_discovery(self, outing_id, now):
        with self.db:
            return bool(self.db.execute("""
                INSERT INTO exploration_sharing_feedback(outing_id, local_day, recorded_at, hold_until)
                SELECT id, ?, ?, ? FROM outings WHERE id=? AND state='done' AND shared=0
                ON CONFLICT(outing_id) DO UPDATE SET hold_until=excluded.hold_until
            """, (now.date().isoformat(), now.timestamp(), now.timestamp() + SHARE_HOLD_SECONDS, outing_id)).rowcount)

    def sharing_feedback_days(self):
        return self.db.execute("""
            SELECT COUNT(DISTINCT local_day) FROM exploration_sharing_feedback
            WHERE outing_id IS NOT NULL AND id > COALESCE(
                (SELECT MAX(id) FROM exploration_sharing_feedback WHERE outing_id IS NULL), 0
            )
        """).fetchone()[0]

    def reset_sharing(self, now):
        with self.db:
            self.db.execute("""
                INSERT INTO exploration_sharing_feedback(local_day, recorded_at) VALUES (?, ?)
            """, (now.date().isoformat(), now.timestamp()))

    def record_project_evidence(self, outing_id, subject, source, *, answered_goal=None):
        """An answer follows the subject that originally prompted her question."""
        if answered_goal is not None:
            origin = self.db.execute("""
                SELECT e.subject FROM exploration_goals g
                JOIN exploration_project_evidence e ON e.outing_id=g.origin_id WHERE g.id=?
            """, (answered_goal,)).fetchone()
            if origin:
                subject = origin["subject"]
        key = curiosity_key(subject)
        if not key:
            return False
        self.db.execute("""
            INSERT OR IGNORE INTO exploration_project_evidence VALUES (?, ?, ?, ?, ?)
        """, (outing_id, key, subject, source, answered_goal is not None))
        self.db.execute("""
            WITH independent AS (
                SELECT MIN(o.local_day) AS first_day, MAX(e.own_answer) AS own_answer
                FROM exploration_project_evidence e JOIN outings o ON o.id=e.outing_id
                WHERE e.subject_key=:key GROUP BY e.source
            )
            INSERT OR IGNORE INTO exploration_projects(subject_key, title, started_from)
            SELECT :key, :title, :outing WHERE EXISTS (
                SELECT COUNT(*) FROM independent
                HAVING COUNT(*)>=3 AND COUNT(DISTINCT first_day)>=2 AND MAX(own_answer)=1
            )
        """, {"key": key, "title": f"我的{subject}观察册", "outing": outing_id})
        return self.db.execute("SELECT 1 FROM exploration_projects WHERE subject_key=?", (key,)).fetchone() is not None

    def transcription_allowed(self):
        return self.allowed(TRANSCRIPTION_KEY)

    def set_transcription_allowed(self, allowed):
        self.set_allowed(TRANSCRIPTION_KEY, allowed)

    def allowed(self, capability):
        row = self.db.execute(
            "SELECT allowed FROM exploration_capability_preferences WHERE capability = ?", (capability,)
        ).fetchone()
        return bool(row and row[0])

    def set_allowed(self, capability, allowed):
        self.db.execute("""
            INSERT INTO exploration_capability_preferences VALUES (?, ?)
            ON CONFLICT(capability) DO UPDATE SET allowed=excluded.allowed
        """, (capability, allowed))

    def remember(self, outing_id, question):
        key = curiosity_key(question)
        if not key:
            return
        self.db.execute("""
            INSERT OR IGNORE INTO exploration_goals(origin_id, question, question_key)
            SELECT ?, ?, ? WHERE (SELECT COUNT(*) FROM exploration_goals
                                  WHERE state IN ('open', 'alternative', 'waiting')) < ?
        """, (outing_id, question, key, MAX_ACTIVE_GOALS))

    def known_questions(self):
        return {row[0] for row in self.db.execute("SELECT question_key FROM exploration_goals")}

    def next_goal(self):
        return self.db.execute("""
            SELECT g.*, o.url, o.reaction, o.observation, o.interest, o.capability
            FROM exploration_goals g JOIN outings o ON o.id=g.origin_id
            WHERE g.state IN ('open', 'alternative') AND (
                g.last_attempt IS NULL OR EXISTS (SELECT 1 FROM outings WHERE id > g.last_attempt)
            )
            AND (NOT EXISTS (
                SELECT 1 FROM exploration_project_evidence e JOIN exploration_projects p USING(subject_key)
                WHERE e.outing_id=g.origin_id AND e.own_answer=1
            ) OR EXISTS (SELECT 1 FROM outings WHERE id > g.origin_id))
            ORDER BY (g.install_choice = 'approved') DESC, (g.state = 'alternative') DESC,
                     COALESCE(g.last_attempt, 0), g.id LIMIT 1
        """).fetchone()

    def reserve(self, goal_id, outing_id):
        if not self.db.execute("""
            UPDATE exploration_goals SET last_attempt=?
            WHERE id=? AND state IN ('open', 'alternative') AND (
                last_attempt IS NULL OR EXISTS (SELECT 1 FROM outings WHERE id > last_attempt AND id < ?)
            )
        """, (outing_id, goal_id, outing_id)).rowcount:
            raise ValueError("这个问题稍后再找。")

    def finish(self, goal_id, outing_id, *, answer="", blocked_video="", alternative_tried=False):
        goal = self.db.execute("""
            SELECT * FROM exploration_goals WHERE id=? AND last_attempt=? AND state IN ('open', 'alternative')
        """, (goal_id, outing_id)).fetchone()
        if goal is None:
            return False
        if answer:
            self.db.execute("""
                UPDATE exploration_goals SET state='done', answer_id=?, answer=? WHERE id=?
            """, (outing_id, answer, goal_id))
            return True
        if blocked_video and goal["state"] == "open" and not goal["install_choice"]:
            self.db.execute("""
                UPDATE exploration_goals SET state='alternative', video_url=?, misses=0 WHERE id=?
            """, (blocked_video, goal_id))
        elif goal["state"] == "alternative" and alternative_tried and not goal["install_choice"]:
            self.db.execute("UPDATE exploration_goals SET state='waiting' WHERE id=?", (goal_id,))
        else:
            self.db.execute("""
                UPDATE exploration_goals SET misses=misses+1,
                    state=CASE WHEN misses+1>=? THEN 'paused' ELSE state END WHERE id=?
            """, (MAX_ATTEMPTS, goal_id))
        return False

    def rows(self):
        return self.db.execute("""
            SELECT g.*, o.title, o.url FROM exploration_goals g JOIN outings o ON o.id=g.origin_id
            ORDER BY CASE g.state WHEN 'waiting' THEN 0 WHEN 'alternative' THEN 1 WHEN 'open' THEN 2
                                  WHEN 'paused' THEN 3 ELSE 4 END, g.id DESC LIMIT 12
        """).fetchall()

    def pending_install(self):
        return self.db.execute("""
            SELECT id FROM exploration_goals WHERE state='waiting' AND prompted=0 AND install_choice=''
            ORDER BY id LIMIT 1
        """).fetchone()

    def capability_items(self):
        return self.db.execute("""SELECT id, question AS purpose FROM exploration_goals
            WHERE state='waiting' ORDER BY id DESC""").fetchall()

    def mark_prompted(self, goal_id):
        return bool(self.db.execute("""
            UPDATE exploration_goals SET prompted=1
            WHERE id=? AND state='waiting' AND prompted=0 AND install_choice=''
        """, (goal_id,)).rowcount)

    def begin_install(self, goal_id, now):
        return bool(self.db.execute("""
            UPDATE exploration_goals SET install_choice='approved', install_started=?
            WHERE id=? AND state='waiting' AND NOT EXISTS (
                SELECT 1 FROM exploration_goals WHERE install_started > ?
            )
        """, (now, goal_id, now - INSTALL_LEASE_SECONDS)).rowcount)

    def finish_install(self, goal_id, started):
        self.db.execute("UPDATE exploration_goals SET install_started=NULL WHERE id=? AND install_started=?",
                        (goal_id, started))

    def install_running(self, now):
        return self.db.execute("SELECT 1 FROM exploration_goals WHERE install_started > ? LIMIT 1",
                               (now - INSTALL_LEASE_SECONDS,)).fetchone() is not None

    def ffmpeg_ready(self):
        return self.db.execute("""
            UPDATE exploration_goals SET state='open', misses=0,
                install_choice=CASE WHEN install_choice='' THEN 'available' ELSE install_choice END,
                last_attempt=NULL, install_started=NULL
            WHERE state='waiting' OR (state='alternative' AND install_choice='')
        """).rowcount

    def choose(self, goal_id, action):
        if action == "alternative":
            return self.db.execute("""
                UPDATE exploration_goals SET state='alternative', install_choice='skipped', last_attempt=NULL, misses=0
                WHERE id=? AND state='waiting'
            """, (goal_id,)).rowcount
        if action == "pause":
            return self.db.execute("""
                UPDATE exploration_goals SET state='paused',
                    install_choice=CASE WHEN state='waiting' AND install_choice='' THEN 'skipped' ELSE install_choice END
                WHERE id=? AND state IN ('waiting', 'open', 'alternative')
            """, (goal_id,)).rowcount
        if action == "resume":
            return self.db.execute("""
                UPDATE exploration_goals SET state=CASE WHEN video_url!='' AND
                        install_choice IN ('','skipped') THEN 'alternative' ELSE 'open' END,
                    misses=0, last_attempt=NULL WHERE id=? AND state='paused'
                    AND (SELECT COUNT(*) FROM exploration_goals WHERE state IN ('open','alternative','waiting'))<?
            """, (goal_id, MAX_ACTIVE_GOALS)).rowcount
        raise ValueError("未知的清单操作。")
