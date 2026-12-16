"""Recognize bounded chat tasks and keep their progress with the original conversation."""
from __future__ import annotations

import re

from pet.explore.exploration_growth import INSTALL_LEASE_SECONDS, goal_key
from pet.explore.exploration_methods import available_results, resolve_effect
from pet.family.family_shares import CLOCK, LINK, compact, shared_video_page, start_time


TRANSCRIBE = 'transcribe'
VOICE_MESSAGE = 'voice_message'
HUM = 'humming'
HUM_REQUEST = re.compile(
    r'哼唱?(?:一?[段句遍下点首]|几句|两句|给我|这[首段个]|刚才|旋律|副歌|听听|出来)|模仿.{0,6}(?:旋律|曲调)|'
    r'想听你哼|你哼[吧呀嘛呗]|(?:帮我|试着|试试|跟着|请你?|你来|再)哼|发.{0,8}你哼的'
)
SING = 'singing'
SING_REQUEST = re.compile(
    r'(?:试着|试试|给我|帮我|想听你|你来|请你?|能不能|可不可以|可以|能|跟着|来|用语音|^)(?:小声)?(?:哼唱|唱|哼)(?:一?[段句首下遍]|两句|给我|这首|首歌|歌给我)'
    r'|(?:唱|哼)(?:一?[段句首遍]|两句)(?:给我)?听|(?:发|给我).{0,8}你(?:刚才)?(?:唱|哼)的'
    r'|(?:用语音|发语音).{0,10}(?:唱|哼)(?:的|给我|一|两)'
)
SING_GAP = '可以试着模仿清晰的短旋律，还缺少按歌词和曲调演唱的工具。'
REMINDER_HISTORY_LIMIT = 8
TRANSCRIBE_WORDS = re.compile(r'转写|转成文字|转成文本|语音转文字')
SPOKEN_CONTENT = re.compile(r'说(?:了|的|什么|啥)|在说|听清|念(?:了|的|什么|啥)|音频|声音|字幕|台词|对白|唱词|歌词')
ACTION = re.compile(r'帮我|给我|能不能|可以|想让你|请|我想看|我要|能给|^把|^做(?:个|一|成|下)|做成|制成')
CANCEL_REQUEST = re.compile(r'不用|不必|别(?:做|帮|转写|画)|先不|不要|只是问|会不会|会.*[吗嘛么][？?。]*$')
SPOKEN_QUESTION = re.compile(r'(?:这段|这里|这句)(?:他|她|它|他们|她们)?(?:说了|在说)(?:什么|啥)')
VOICE_REQUEST = re.compile(
    r'(?:发|回)(?:一?[条段句个])?语音(?:消息)?给我|给我(?:发|回)(?:一?[条段句个])?语音'
    r'|^(?:请[你她]?|[你她]|试试|记得|别忘了)?(?:发|回)(?:一?[条段句个])?语音(?:消息)?(?:吧|嘛|咯|呗)?[。！？!?]*$'
    r'|用语音(?:回|跟我说|说)|想听听?你的声音'
)
VOICE_INTENT = re.compile(r'试试|记得|别忘了|以后[你她]|想听你的声音|想听听你的声音')
VOICE_MENTION = re.compile(r'我(?:很|最|挺|也)?喜欢|如果|假如|比如')
VOICE_CANCEL = re.compile(r'(?:别|别再|先别|先不|不用|不必|不要|不想听)(?:给我)?(?:发|回|用)?(?:一?[条段句个])?语音')
CAPABILITY_REMINDER = re.compile(
    r'(?:好[的呀吧]?[，,。\s]*)?(?:可)?(?:别忘了?|记得)'
    r'(?:[刚方]才(?:说的)?)?(?:那件事|这件事)?[啊呀哦噢喔啦哈]*'
    r'(?:[，,。！!～~\s]*我(?:很|挺|非常|可)?期待[的哦呀噢]*)?[，,。！!～~\s]*'
)
REQUEST_EFFECTS = (
    (re.compile(r'动图|\bgif\b', re.I), 'motion'),
    (re.compile(r'对照图|并排对比|前后对照|前后对比'), 'comparison'),
    (re.compile(f'{TRANSCRIBE_WORDS.pattern}|{SPOKEN_QUESTION.pattern}'), TRANSCRIBE),
    (re.compile(r'画(?:张|一张|个)图|画画|绘画|画一幅|绘制'), 'drawing'),
)
TASK_NAMES = {SING: '用自己的声音唱一段', 'motion': '做一张动图', 'comparison': '做一张前后对照图', TRANSCRIBE: '转写公开视频片段',
              'drawing': '画一张图', VOICE_MESSAGE: '用自己的声音发语音'}
VOICE_MESSAGE_GAP = '已选定鲸鲸的参考音色。请在「跟她聊聊 → 语音」中导入音色包并开启语音。'
STATUS_TEXT = {
    'queued': '准备试做', 'running': '正在试做', 'install': '一级 · 安装 FFmpeg 需要你确认',
    'permission': '二级 · 公共视频音频转写需要你在设置里授权', 'connection': '需要可用的 Agent 连接',
    'source': '把要做的事、公开视频链接和时间点一起发给我吧', 'unsupported': '手边还没有能做这件事的工具',
    'failed': '这次试做没成功', 'paused': '已先放下', 'done': '已经做好了',
}


def explicit_task(message):
    """Recognize a small set of direct requests even when the model is offline."""
    message = LINK.sub(' ', message).strip()
    if CANCEL_REQUEST.search(message) or VOICE_CANCEL.search(message):
        return ''
    if HUM_REQUEST.search(message) and not re.search(
            r'别哼|别给我哼|不想|不需要|如果|假如|我来|我在|我想哼|用语音说|朗读|只是|谁哼|你哼的.{0,5}吗', message):
        return HUM
    if (SING_REQUEST.search(message) and not re.search(
            r'不用|先别|别再|别唱|别哼|不想|不需要|如果|假如|我来|我在|我想唱|用语音说|朗读|谁唱的', message)):
        return SING
    if (VOICE_REQUEST.fullmatch(message)
            or VOICE_REQUEST.search(message) and not VOICE_MENTION.search(message)
            and (ACTION.search(message) or VOICE_INTENT.search(message) or "用语音" in message)):
        return VOICE_MESSAGE
    if ACTION.search(message) or SPOKEN_QUESTION.search(message):
        return next((effect for pattern, effect in REQUEST_EFFECTS if pattern.search(message)), '')
    return ''


def has_capability_tool(effect):
    return effect in available_results() or effect == TRANSCRIBE


class ChatCapabilities:
    def __init__(self, db):
        self.db = db
        self.voice_available = lambda: False
        db.execute('''CREATE TABLE IF NOT EXISTS family_capability_tasks (
            id INTEGER PRIMARY KEY, share_id INTEGER NOT NULL REFERENCES family_shares(id),
            position INTEGER NOT NULL, effect TEXT NOT NULL, purpose TEXT NOT NULL, gap TEXT NOT NULL,
            source TEXT NOT NULL, anchor_ms INTEGER NOT NULL, state TEXT NOT NULL,
            result_text TEXT NOT NULL DEFAULT '', artifact BLOB,
            lease REAL NOT NULL DEFAULT 0, install_lease REAL NOT NULL DEFAULT 0,
            UNIQUE(share_id,effect,source,anchor_ms)
        )''')
        db.execute('CREATE INDEX IF NOT EXISTS family_capability_by_state ON family_capability_tasks(state, id)')
        with db:
            db.execute("""UPDATE family_capability_tasks SET gap=? WHERE effect=? AND state='unsupported'
                          AND gap LIKE '还没有选定参考音色%'""", (VOICE_MESSAGE_GAP, VOICE_MESSAGE))
            db.execute("""UPDATE family_capability_tasks SET gap=? WHERE effect=? AND state='unsupported'
                          AND gap LIKE '现在的语音只能朗读文字%'""", (SING_GAP, SING))

    def voice_sent(self):
        with self.db:
            self.db.execute("""UPDATE family_capability_tasks SET state='done',gap='',result_text=?
                             WHERE effect=? AND state='unsupported'""",
                            ("已经用鲸鲸的音色发过语音啦，可以在聊天记录里点开听。", VOICE_MESSAGE))

    def record(self, row, position, latest, suggestion=None):
        effect = explicit_task(latest)
        if effect == HUM:
            return None
        purpose = gap = ''
        if not effect and not suggestion and row["kind"] == "video" and CLOCK.fullmatch(latest.strip()):
            missing = self.db.execute('''SELECT effect, purpose, gap FROM family_capability_tasks
                WHERE share_id=? AND state='source' ORDER BY id DESC LIMIT 1''', (row["id"],)).fetchone()
            if missing:
                effect, purpose, gap = missing
        if suggestion and not effect:
            message = LINK.sub(' ', latest)
            if CANCEL_REQUEST.search(message) or VOICE_CANCEL.search(message):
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
        if not effect or (effect in (VOICE_MESSAGE, "tts", "语音合成", "发语音") and self.voice_available()):
            return None
        purpose = purpose or TASK_NAMES[effect]
        gap = gap or {VOICE_MESSAGE: VOICE_MESSAGE_GAP, SING: SING_GAP}.get(effect, '完成这次对话里提到的具体操作。')
        supported = has_capability_tool(effect)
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

    def record_reminder(self, row, earlier, *, recovering=False):
        """Resolve a reminder against explicit requests in the same topic."""
        candidates = {}
        for position, message in earlier:
            if VOICE_CANCEL.search(message):
                candidates.pop((VOICE_MESSAGE, ''), None)
            effect = explicit_task(message)
            if effect and effect != HUM and (effect != TRANSCRIBE or TRANSCRIBE_WORDS.search(message)):
                reference = '' if effect in {VOICE_MESSAGE, SING, 'drawing'} else compact(message, 1200)
                candidates[effect, reference] = position, message
        if len(candidates) != 1:
            return None
        (effect, _), (position, message) = next(iter(candidates.items()))
        if recovering and (has_capability_tool(effect) or self.db.execute(
                'SELECT 1 FROM family_capability_tasks WHERE share_id=? AND effect=? LIMIT 1',
                (row["id"], effect)).fetchone()):
            return None
        return self.record(row, position, message)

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

    def install_running(self, now):
        return self.db.execute("SELECT 1 FROM family_capability_tasks WHERE install_lease>? LIMIT 1",
                               (now - INSTALL_LEASE_SECONDS,)).fetchone() is not None

    def begin_install(self, task_id, now):
        return self.db.execute("UPDATE family_capability_tasks SET install_lease=? WHERE id=? AND state='install'",
                               (now, task_id)).rowcount

    def finish_install(self, task_id, started):
        self.db.execute("UPDATE family_capability_tasks SET install_lease=0 WHERE id=? AND install_lease=?",
                        (task_id, started))

    def supply_source(self, task_id, message, start_ms):
        if not message and start_ms is None:
            return False
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            task = self.get(task_id)
            if not task or task["state"] not in {"source", "failed"}:
                return False
            target = shared_video_page(message.url) if message and message.kind == "video" else None
            if message and message.url and not target:
                return False
            source = target[1] if target else task["source"]
            anchor = start_ms if start_ms is not None else task["anchor_ms"]
            if (source, anchor) == (task["source"], task["anchor_ms"]):
                return False
            if self.db.execute("""SELECT 1 FROM family_capability_tasks
                    WHERE share_id=? AND effect=? AND source=? AND anchor_ms=? AND id<>?""",
                    (task["share_id"], task["effect"], source, anchor, task_id)).fetchone():
                return False
            state = "queued" if source and anchor >= 0 else "source"
            self.db.execute("UPDATE family_capability_tasks SET source=?, anchor_ms=?, state=? WHERE id=?",
                            (source, anchor, state, task_id))
            return True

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

    def items(self):
        return self.db.execute("""SELECT id, share_id, purpose, gap, state, effect, source, anchor_ms, result_text
            FROM family_capability_tasks ORDER BY state='done', id DESC""").fetchall()
