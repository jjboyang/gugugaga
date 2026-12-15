"""Compose local video tools for an evidenced sharing need and remember successful methods."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from io import BytesIO
import json
import re
from typing import Callable

from PIL import Image, ImageChops, ImageStat

from pet.explore.exploration_growth import INSTALL_LEASE_SECONDS


@dataclass(frozen=True)
class ShareNeed:
    purpose: str
    gap: str
    effect: str
    anchor_ms: int | None


@dataclass(frozen=True)
class Tool:
    input: str
    output: str
    label: str
    run: Callable
    requires: str = ""


def sample_frames(source, cancelled):
    from pet.explore.exploration_video import read_motion_frames
    return read_motion_frames(source, cancelled)


def encode_loop(frames, cancelled):
    output = BytesIO()
    # GIF stores time in centiseconds. Alternating delays preserve 8 frames per second.
    delays = [120 if i % 2 == 0 else 130 for i in range(len(frames))]
    frames[0].save(output, 'GIF', save_all=True, append_images=frames[1:], duration=delays, loop=0)
    return output.getvalue()


def compare_frames(frames, cancelled):
    first, last = frames[0], frames[-1]
    if not visibly_different(first, last):
        return None
    result = Image.new('RGB', (first.width * 2, first.height))
    result.paste(first, (0, 0))
    result.paste(last, (first.width, 0))
    output = BytesIO()
    result.save(output, 'JPEG', quality=85)
    return output.getvalue()


def visibly_different(first, second):
    difference = ImageChops.difference(first.resize((48, 32)), second.resize((48, 32)))
    return max(ImageStat.Stat(difference).mean) >= 1.5


TOOLS = {
    'sample_frames': Tool('video_moment', 'frames', '截取连续画面', sample_frames, 'ffmpeg'),
    'loop_frames': Tool('frames', 'motion', '把连续画面做成动图', encode_loop),
    'place_side_by_side': Tool('frames', 'comparison', '把前后画面并排对照', compare_frames),
}


def method_description(encoded_steps):
    return " → ".join(TOOLS[key].label for key in json.loads(encoded_steps) if key in TOOLS)


def available_results():
    intermediate_types = {tool.input for tool in TOOLS.values()}
    return {tool.output: tool.label for tool in TOOLS.values() if tool.output not in intermediate_types}


EFFECT_ALIASES = {
    "gif": "motion",
    "动图": "motion",
    "短动图": "motion",
    "动态片段": "motion",
    "连续动作": "motion",
    "动作过程": "motion",
    "先后顺序": "motion",
    "先后变化": "motion",
    "前后对照": "comparison",
    "前后对比": "comparison",
    "并排对比": "comparison",
    "对照图": "comparison",
}
STILL_IMAGE = re.compile(r"(?:单张|一张|静态)(?:的)?(?:图(?:片)?|截图|画面)|单帧")
ACTION_ORDER = re.compile(r"先后|动作顺序|连续动作|连贯动作|动作过程")


def resolve_effect(effect, gap):
    """Map a described viewing need to an existing output when the match is clear."""
    code = effect.strip(" 。.!！`").casefold()
    if code in available_results():
        return code
    if code in EFFECT_ALIASES:
        return EFFECT_ALIASES[code]
    if STILL_IMAGE.search(gap) and ACTION_ORDER.search(gap):
        return "motion"
    return effect


def plan(effect, saved=(), *, source="video_moment"):
    # Re-check stored steps against the currently installed tools on every use.
    if effect not in available_results():
        return ()
    kind = source
    for key in saved:
        tool = TOOLS.get(key)
        if tool is None or tool.input != kind:
            break
        kind = tool.output
    else:
        if saved and kind == effect:
            return tuple(saved)
    queue = deque([(source, ())])
    visited = {source}
    while queue:
        kind, steps = queue.popleft()
        for key, tool in TOOLS.items():
            if tool.input != kind or tool.output in visited:
                continue
            path = (*steps, key)
            if tool.output == effect:
                return path
            visited.add(tool.output)
            queue.append((tool.output, path))
    return ()


def practice(steps, source, cancelled):
    frames = None
    value = source
    for key in steps:
        if cancelled.is_set():
            return None
        tool = TOOLS[key]
        value = tool.run(value, cancelled)
        if not value:
            return None
        if tool.output == 'frames':
            frames = value
            if not any(visibly_different(frames[0], frame) for frame in frames[1:]):
                return None
    if not frames or cancelled.is_set() or len(value) > 1024 * 1024:
        return None
    with Image.open(BytesIO(value)) as image:
        if tool.output == 'motion':
            if image.format != 'GIF' or image.size != frames[0].size or image.n_frames < 2:
                return None
            duration = 0
            for i in range(image.n_frames):
                image.seek(i)
                image.load()
                duration += image.info.get('duration', 0)
            if abs(duration - 125 * len(frames)) > 125 or duration < 500:
                return None
        elif tool.output == 'comparison':
            image.load()
            if image.format != 'JPEG' or image.size != (frames[0].width * 2, frames[0].height):
                return None
        else:
            return None
    return value


class MethodNotebook:
    def __init__(self, db):
        self.db = db
        db.executescript('''
            CREATE TABLE IF NOT EXISTS exploration_methods (
                effect TEXT PRIMARY KEY, steps TEXT NOT NULL, learned_on INTEGER NOT NULL, uses INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS exploration_trials (
                outing_id INTEGER PRIMARY KEY REFERENCES outings(id), purpose TEXT NOT NULL, gap TEXT NOT NULL,
                effect TEXT NOT NULL, anchor_ms INTEGER, state TEXT NOT NULL,
                agent_id TEXT NOT NULL, domain TEXT NOT NULL, automatic INTEGER NOT NULL, lease REAL NOT NULL DEFAULT 0,
                prompted INTEGER NOT NULL DEFAULT 0, artifact BLOB
            );
            CREATE INDEX IF NOT EXISTS trials_by_state ON exploration_trials(state, outing_id);
        ''')
        if not any(row[1] == 'chat_purpose' for row in db.execute('PRAGMA table_info(exploration_methods)')):
            with db:
                db.execute('ALTER TABLE exploration_methods ADD COLUMN chat_purpose TEXT')

        self._match_pending_needs()

    def _match_pending_needs(self):
        pending = self.db.execute("""SELECT outing_id, gap, effect, anchor_ms FROM exploration_trials
            WHERE state='unsupported'""").fetchall()
        with self.db:
            for row in pending:
                effect = resolve_effect(row["effect"], row["gap"])
                ready = row["anchor_ms"] is not None and bool(plan(effect))
                if ready or effect != row["effect"]:
                    self.db.execute("""UPDATE exploration_trials SET effect=?, state=?
                        WHERE outing_id=? AND state='unsupported'""",
                        (effect, 'ready' if ready else 'unsupported', row["outing_id"]))

    def remember_need(self, outing_id, need, agent_id, domain, automatic):
        effect = resolve_effect(need.effect, need.gap)
        can_attempt = need.anchor_ms is not None and bool(plan(effect))
        state = 'ready' if can_attempt else 'unsupported'
        self.db.execute('''INSERT OR IGNORE INTO exploration_trials
            (outing_id, purpose, gap, effect, anchor_ms, state, agent_id, domain, automatic) VALUES (?,?,?,?,?,?,?,?,?)''',
            (outing_id, need.purpose, need.gap, effect, need.anchor_ms, state, agent_id, domain, automatic))

    def claim(self, now, ffmpeg):
        if not self.db.execute("""SELECT 1 FROM exploration_trials
                WHERE state='ready' OR (state='running' AND lease<=?) OR (state='waiting' AND ?) LIMIT 1""",
                (now, ffmpeg)).fetchone():
            return None
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            self.db.execute("UPDATE exploration_trials SET state='ready' WHERE state='running' AND lease<=?", (now,))
            if ffmpeg:
                self.db.execute("UPDATE exploration_trials SET state='ready' WHERE state='waiting'")
            row = self.db.execute('''SELECT t.*, o.url, m.steps FROM exploration_trials t
                JOIN outings o ON o.id=t.outing_id JOIN agents a ON a.id=t.agent_id
                JOIN exploration_websites w ON w.domain=t.domain AND w.kind!='removed'
                LEFT JOIN exploration_methods m ON m.effect=t.effect
                WHERE t.state='ready' AND a.enabled AND a.provider='deepseek'
                AND (NOT t.automatic OR (a.background AND EXISTS(SELECT 1 FROM settings WHERE automatic)))
                ORDER BY t.outing_id LIMIT 1''').fetchone()
            if row is None:
                return None
            steps = plan(row['effect'], json.loads(row['steps']) if row['steps'] else ())
            state = 'running'
            if not steps:
                state = 'unsupported'
            elif not ffmpeg and any(TOOLS[key].requires == 'ffmpeg' for key in steps):
                state = 'waiting'
            lease = now + 90
            self.db.execute('UPDATE exploration_trials SET state=?, lease=? WHERE outing_id=?',
                            (state, lease if state == 'running' else 0, row['outing_id']))
            if state == 'running':
                return row, steps, lease

    def finish(self, row, steps, lease, artifact):
        with self.db:
            changed = self.db.execute('''UPDATE exploration_trials SET state=?, lease=0, artifact=?
                WHERE outing_id=? AND state='running' AND lease=?''',
                ('done' if artifact else 'failed', artifact, row['outing_id'], lease)).rowcount
            if changed and artifact:
                self._learn(row['effect'], steps, row['outing_id'])

    def _learn(self, effect, steps, outing_id, *, chat_purpose=None):
        self.db.execute('''INSERT INTO exploration_methods(effect,steps,learned_on,uses,chat_purpose)
            VALUES (?,?,?,1,?) ON CONFLICT(effect) DO UPDATE SET steps=excluded.steps, uses=uses+1''',
            (effect, json.dumps(steps), outing_id, chat_purpose))

    def learn_from_chat(self, effect, steps, purpose):
        self._learn(effect, steps, 0, chat_purpose=purpose)

    def steps_for(self, effect):
        row = self.db.execute('SELECT steps FROM exploration_methods WHERE effect=?', (effect,)).fetchone()
        return plan(effect, json.loads(row['steps']) if row else ())

    def release(self, outing_id, lease):
        with self.db:
            self.db.execute("UPDATE exploration_trials SET state='ready', lease=0 WHERE outing_id=? AND lease=? AND state='running'",
                            (outing_id, lease))

    def artifact(self, outing_id):
        return self.db.execute("SELECT purpose, effect, anchor_ms, artifact FROM exploration_trials WHERE outing_id=? AND state='done'",
                               (outing_id,)).fetchone()

    def learned(self):
        return self.db.execute('''SELECT steps, uses, COALESCE(t.purpose, m.chat_purpose, '') AS purpose
            FROM exploration_methods m LEFT JOIN exploration_trials t ON t.outing_id=m.learned_on
            ORDER BY learned_on''').fetchall()

    def items(self):
        return self.db.execute("""SELECT outing_id, purpose, gap, state, effect, anchor_ms
            FROM exploration_trials ORDER BY state='done', outing_id DESC""").fetchall()

    def recent_needs(self):
        return self.db.execute("""SELECT purpose, gap, state, effect, anchor_ms FROM exploration_trials
            WHERE state!='done' ORDER BY outing_id DESC LIMIT 3""").fetchall()

    def get(self, outing_id):
        return self.db.execute("SELECT * FROM exploration_trials WHERE outing_id=?", (outing_id,)).fetchone()

    def supply_time(self, outing_id, start_ms):
        from pet.explore.exploration import video_page

        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            source = self.db.execute("SELECT url FROM outings WHERE id=?", (outing_id,)).fetchone()
            if source is None or not video_page(source["url"]):
                return False
            return bool(self.db.execute("""UPDATE exploration_trials SET anchor_ms=?, state='ready'
                WHERE outing_id=? AND effect IN ('motion','comparison')
                    AND ((state='unsupported' AND anchor_ms IS NULL) OR (state='failed' AND anchor_ms<>?))""",
                (start_ms, outing_id, start_ms)).rowcount)

    def retry(self, outing_id):
        with self.db:
            self.db.execute("""UPDATE exploration_trials SET state='ready'
                WHERE outing_id=? AND state IN ('failed','paused')""", (outing_id,))

    def waiting(self, *, unprompted=False):
        return self.db.execute('''SELECT t.outing_id, t.purpose FROM exploration_trials t
            JOIN agents a ON a.id=t.agent_id AND a.enabled AND a.provider='deepseek'
            WHERE t.state='waiting' AND (NOT t.automatic OR (a.background AND EXISTS(SELECT 1 FROM settings WHERE automatic)))
            AND (?=0 OR t.prompted=0) ORDER BY t.outing_id LIMIT 1''', (unprompted,)).fetchone()

    def install_running(self, now):
        return self.db.execute("SELECT 1 FROM exploration_trials WHERE state='waiting' AND lease>? LIMIT 1",
                               (now - INSTALL_LEASE_SECONDS,)).fetchone() is not None

    def pause_waiting(self, trial_id, now):
        with self.db:
            self.db.execute("""UPDATE exploration_trials SET state='paused', lease=0
                WHERE outing_id=? AND state='waiting' AND lease<=?""", (trial_id, now - INSTALL_LEASE_SECONDS))

    def finish_install(self, trial_id, started):
        self.db.execute("UPDATE exploration_trials SET lease=0 WHERE outing_id=? AND lease=?", (trial_id, started))

    def begin_install(self, trial_id, now):
        return self.db.execute("UPDATE exploration_trials SET lease=? WHERE outing_id=? AND state='waiting'",
                               (now, trial_id)).rowcount
