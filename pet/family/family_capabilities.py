"""Recognize bounded chat tasks and keep their progress with the original conversation."""
from __future__ import annotations

import re

from pet.explore.exploration_growth import INSTALL_LEASE_SECONDS, goal_key
from pet.explore.exploration_methods import available_results, resolve_effect
from pet.family.family_shares import CLOCK, LINK, compact, shared_video_page, start_time


TRANSCRIBE = 'transcribe'
TRANSCRIBE_WORDS = re.compile(r'转写|转成文字|转成文本|语音转文字')
SPOKEN_CONTENT = re.compile(r'说(?:了|的|什么|啥)|在说|听清|念(?:了|的|什么|啥)|音频|声音|字幕|台词|对白|唱词|歌词')
ACTION = re.compile(r'帮我|给我|能不能|可以|想让你|请|我想看|我要|能给|^把|^做(?:个|一|成|下)|做成|制成')
CANCEL_REQUEST = re.compile(r'不用|不必|别(?:做|帮|转写|画)|先不|不要|只是问|会不会|会.*[吗嘛么][？?。]*$')
SPOKEN_QUESTION = re.compile(r'(?:这段|这里|这句)(?:他|她|它|他们|她们)?(?:说了|在说)(?:什么|啥)')
REQUEST_EFFECTS = (
    (re.compile(r'动图|\bgif\b', re.I), 'motion'),
    (re.compile(r'对照图|并排对比|前后对照|前后对比'), 'comparison'),
    (re.compile(f'{TRANSCRIBE_WORDS.pattern}|{SPOKEN_QUESTION.pattern}'), TRANSCRIBE),
    (re.compile(r'画(?:张|一张|个)图|画画|绘画|画一幅|绘制'), 'drawing'),
)
TASK_NAMES = {'motion': '做一张动图', 'comparison': '做一张前后对照图', TRANSCRIBE: '转写公开视频片段',
              'drawing': '画一张图'}
STATUS_TEXT = {
    'queued': '准备试做', 'running': '正在试做', 'install': '一级 · 安装 FFmpeg 需要你确认',
    'permission': '二级 · 公共视频音频转写需要你在设置里授权', 'connection': '需要可用的 Agent 连接',
    'source': '把要做的事、公开视频链接和时间点一起发给我吧', 'unsupported': '手边还没有能做这件事的工具',
    'failed': '这次试做没成功', 'paused': '已先放下', 'done': '已经做好了',
}


def explicit_task(message):
    """Recognize a small set of direct requests even when the model is offline."""
    message = LINK.sub(' ', message)
    if CANCEL_REQUEST.search(message):
        return ''
    if ACTION.search(message) or SPOKEN_QUESTION.search(message):
        return next((effect for pattern, effect in REQUEST_EFFECTS if pattern.search(message)), '')
    return ''


class ChatCapabilities:
    def __init__(self, db):
        self.db = db
        db.execute('''CREATE TABLE IF NOT EXISTS family_capability_tasks (
            id INTEGER PRIMARY KEY, share_id INTEGER NOT NULL REFERENCES family_shares(id),
            position INTEGER NOT NULL, effect TEXT NOT NULL, purpose TEXT NOT NULL, gap TEXT NOT NULL,
            source TEXT NOT NULL, anchor_ms INTEGER NOT NULL, state TEXT NOT NULL,
            result_text TEXT NOT NULL DEFAULT '', artifact BLOB,
            lease REAL NOT NULL DEFAULT 0, install_lease REAL NOT NULL DEFAULT 0,
            UNIQUE(share_id,effect,source,anchor_ms)
        )''')
        db.execute('CREATE INDEX IF NOT EXISTS family_capability_by_state ON family_capability_tasks(state, id)')

    def record(self, row, position, latest, suggestion=None):
        effect = explicit_task(latest)
        purpose = gap = ''
        if not effect and not suggestion and row["kind"] == "video" and CLOCK.fullmatch(latest.strip()):
            missing = self.db.execute('''SELECT effect, purpose, gap FROM family_capability_tasks
                WHERE share_id=? AND state='source' ORDER BY id DESC LIMIT 1''', (row["id"],)).fetchone()
            if missing:
                effect, purpose, gap = missing
        if suggestion and not effect:
            if CANCEL_REQUEST.search(LINK.sub(' ', latest)):
                return None
            purpose = compact(LINK.sub(' ', suggestion.purpose), 90)
            gap = compact(LINK.sub(' ', suggestion.gap), 100)
            effect = resolve_effect(compact(LINK.sub(' ', suggestion.effect), 40), gap)
            if TRANSCRIBE_WORDS.fullmatch(effect):
                effect = TRANSCRIBE
            if effect == TRANSCRIBE and not (TRANSCRIBE_WORDS.search(latest) or SPOKEN_CONTENT.search(latest)):
                return None
            if not (purpose and gap and goal_key(effect)):
                return None
        if not effect:
            return None
        purpose = purpose or TASK_NAMES[effect]
        gap = gap or '完成这次对话里提到的具体操作。'
        supported = effect in available_results() or effect == TRANSCRIBE
        target = shared_video_page(row['url']) if supported and row['kind'] == 'video' else None
        anchor = None
        if target:
            anchor = start_time(row['url'], latest)
            if anchor is None:
                anchor = next((row[key] for key in ('start_ms', 'frame_ms', 'evidence_ms') if row[key] is not None), None)
        source = target[1] if target else ''
        if target and anchor is None and effect == TRANSCRIBE:
            anchor = 0
        state = 'queued' if source and anchor is not None else ('source' if supported else 'unsupported')
        anchor = anchor if anchor is not None else -1
        key = (row['id'], effect, source, anchor)
        with self.db:
            self.db.execute('''INSERT INTO family_capability_tasks
                (share_id,position,effect,purpose,gap,source,anchor_ms,state) VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(share_id,effect,source,anchor_ms) DO NOTHING''',
                (row['id'], position, effect, purpose, gap, source, anchor, state))
            task = self.db.execute('''SELECT id, state FROM family_capability_tasks
                WHERE share_id=? AND effect=? AND source=? AND anchor_ms=?''', key).fetchone()
            if state == 'queued':
                self.db.execute("DELETE FROM family_capability_tasks WHERE share_id=? AND effect=? AND state='source'",
                                (row['id'], effect))
        return task['id']

    def pending(self, now):
        return self.db.execute("""
            SELECT * FROM family_capability_tasks
            WHERE state IN ('queued','install','permission','connection')
                OR (state='running' AND lease<=?) ORDER BY id
        """, (now,)).fetchall()

    def get(self, task_id):
        return self.db.execute('SELECT * FROM family_capability_tasks WHERE id=?', (task_id,)).fetchone()

    def transition(self, task, state, *, lease=0):
        with self.db:
            return self.db.execute('''UPDATE family_capability_tasks SET state=?, lease=?
                WHERE id=? AND state=? AND lease=?''', (state, lease, task['id'], task['state'], task['lease'])).rowcount

    def waiting_install(self, task_id=None):
        if task_id is not None:
            task = self.db.execute("SELECT id, purpose FROM family_capability_tasks WHERE state='install' AND id=?",
                                   (task_id,)).fetchone()
            if task is not None:
                return task
        return self.db.execute("SELECT id, purpose FROM family_capability_tasks WHERE state='install' ORDER BY id LIMIT 1").fetchone()

    def install_running(self, now):
        return self.db.execute("SELECT 1 FROM family_capability_tasks WHERE install_lease>? LIMIT 1",
                               (now - INSTALL_LEASE_SECONDS,)).fetchone() is not None

    def begin_install(self, task_id, now):
        return self.db.execute("UPDATE family_capability_tasks SET install_lease=? WHERE id=? AND state='install'",
                               (now, task_id)).rowcount

    def finish_install(self, task_id, started):
        self.db.execute("UPDATE family_capability_tasks SET install_lease=0 WHERE id=? AND install_lease=?",
                        (task_id, started))

    def finish(self, task, methods, steps, *, result='', artifact=None):
        with self.db:
            changed = self.db.execute('''UPDATE family_capability_tasks SET state=?, result_text=?, artifact=?, lease=0
                WHERE id=? AND state='running' AND lease=?''', ('done' if result or artifact else 'failed',
                                                              result, artifact, task['id'], task['lease'])).rowcount
            if changed and artifact:
                methods.learn_from_chat(task['effect'], steps, task['purpose'])

    def for_conversation(self, share_id):
        return self.db.execute('SELECT * FROM family_capability_tasks WHERE share_id=? ORDER BY id',
                               (share_id,)).fetchall()

    def context(self, share_id, position):
        return [dict(task) for task in self.db.execute('''
            SELECT purpose, state, result_text FROM family_capability_tasks
            WHERE share_id=? AND position<? ORDER BY id DESC LIMIT 3
        ''', (share_id, position))]

    def recent_needs(self):
        return self.db.execute("""SELECT purpose, gap, state FROM family_capability_tasks
            WHERE state!='done' ORDER BY id DESC LIMIT 3""").fetchall()
