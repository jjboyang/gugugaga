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
        """)

    def transcription_allowed(self):
        row = self.db.execute(
            "SELECT allowed FROM exploration_capability_preferences WHERE capability = ?", (TRANSCRIPTION_KEY,)
        ).fetchone()
        return bool(row and row[0])

    def set_transcription_allowed(self, allowed):
        self.db.execute("""
            INSERT INTO exploration_capability_preferences VALUES (?, ?)
            ON CONFLICT(capability) DO UPDATE SET allowed=excluded.allowed
        """, (TRANSCRIPTION_KEY, allowed))

    def remember(self, outing_id, question):
        key = goal_key(question)
        if not key or key in {"无", "暂无", "没有", "不想继续"}:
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
