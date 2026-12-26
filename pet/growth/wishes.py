"""Persistent wishes, evidence, practice and feedback. Uses the diary's owning SQLite connection."""
from __future__ import annotations

from datetime import datetime, timedelta
import json
import re
import time

from pet.growth import aspirations
from pet.growth.practice import (CREATIVE, PROMPTS, TEXT_OPS, compile_lesson, method, practice, related,
                                 safe_name, text_work, topic_key)

STATES = {**aspirations.STATES, "seeking": "找方法", "ready": "准备练习", "review": "等你点评", "revisit": "换题再练",
          "blocked": "需要帮助", "mastered": "已验证", "paused": "先放下"}
DAILY_SEARCHES = 2
DAILY_PRACTICES = 3
MAX_ACTIVE = 3
SCHEMA = """
CREATE INDEX IF NOT EXISTS wish_interests ON exploration_impressions(subject,outing_id);
CREATE TABLE IF NOT EXISTS wish_options (
    id INTEGER PRIMARY KEY CHECK(id=1), automatic INTEGER, adapt INTEGER, reset REAL
);
INSERT OR IGNORE INTO wish_options VALUES(1,1,1,0);
CREATE TABLE IF NOT EXISTS wishes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, topic TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
    reason TEXT NOT NULL, created REAL NOT NULL, state TEXT NOT NULL, paused INTEGER DEFAULT 0,
    detail TEXT DEFAULT '', misses INTEGER DEFAULT 0, lesson INTEGER, due REAL DEFAULT 0,
    revision INTEGER DEFAULT 0, prompted INTEGER DEFAULT 0, kind TEXT NOT NULL DEFAULT 'skill'
);
CREATE TABLE IF NOT EXISTS wish_origins (
    wish INTEGER, ref TEXT, PRIMARY KEY(wish,ref)
);
CREATE INDEX IF NOT EXISTS wish_origins_by_ref ON wish_origins(ref);
CREATE TABLE IF NOT EXISTS wish_searches (
    outing INTEGER PRIMARY KEY, wish INTEGER, revision INTEGER, day TEXT, automatic INTEGER,
    prompt TEXT, status TEXT DEFAULT 'pending', note TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS wish_search_days ON wish_searches(day,automatic);
CREATE TABLE IF NOT EXISTS wish_lessons (
    id INTEGER PRIMARY KEY, wish INTEGER, ref TEXT NOT NULL, source TEXT NOT NULL,
    title TEXT, passage TEXT, steps TEXT, draft TEXT DEFAULT '', prompt TEXT DEFAULT '',
    UNIQUE(wish,ref)
);
CREATE TABLE IF NOT EXISTS wish_practice (
    id INTEGER PRIMARY KEY AUTOINCREMENT, wish INTEGER, lesson INTEGER, stamp REAL, day TEXT,
    exercise TEXT, output TEXT, check_note TEXT, verdict TEXT, picture BLOB, automatic INTEGER,
    feedback TEXT DEFAULT '', UNIQUE(wish,lesson,exercise)
);
CREATE INDEX IF NOT EXISTS wish_trials ON wish_practice(wish,id);
CREATE INDEX IF NOT EXISTS wish_trial_days ON wish_practice(day,automatic);
"""


def local_day(stamp):
    return datetime.fromtimestamp(stamp).date().isoformat()


def desired_skill(discovery):
    """A model may express curiosity. It cannot declare success or prescribe executable steps."""
    if discovery.share_need:
        name = safe_name(discovery.share_need.effect)
        if name and name not in {"motion", "comparison", "gif", "transcribe"}:
            return name
    topic = discovery.next_topic
    match = re.search(r"(?:想试试学|想学会|想学|学做|如何制作|怎么制作|怎么做|怎样学|怎么学|如何学)(.{2,24})", topic)
    proposal = safe_name(discovery.skill_wish or (match[1] if match else ""))
    if proposal and related(proposal, discovery.observation):
        return proposal
    return ""


class Wishes:
    def __init__(self, db, archive):
        self.db, self.archive = db, archive
        db.executescript(SCHEMA)
        with self.db:
            if "kind" not in {r["name"] for r in db.execute("PRAGMA table_info(wishes)")}:
                db.execute("BEGIN IMMEDIATE")
                db.execute("ALTER TABLE wishes ADD COLUMN kind TEXT NOT NULL DEFAULT 'skill'")
                # Earlier versions treated even personal goals as tutorial searches.
                # Keep every existing lesson, trial, pause and public skill intact.
                for row in db.execute("""SELECT * FROM wishes WHERE lesson IS NULL
                        AND state IN ('seeking','blocked') AND NOT EXISTS
                        (SELECT 1 FROM wish_lessons l WHERE l.wish=wishes.id)""").fetchall():
                    kind = aspirations.personal_kind(row["name"])
                    if not kind:
                        continue
                    db.execute("""UPDATE wishes SET kind=?,topic=?,state='thinking',due=created,
                            detail='让我想一想，我想怎么试呢？',revision=revision+1 WHERE id=?""",
                               (kind, aspirations.private_topic(kind, row["name"]), row["id"]))
                    db.execute("""UPDATE wish_searches SET status='cancelled' WHERE wish=?
                                AND status='pending'""", (row["id"],))
        self.personal = aspirations.Aspirations(self)
        archive.on_forget = self.forget

    def options(self):
        return self.db.execute("SELECT * FROM wish_options").fetchone()

    @property
    def automatic(self):
        return bool(self.options()["automatic"])

    def configure(self, *, automatic=None, adapt=None, reset=None):
        with self.db:
            self.db.execute("""UPDATE wish_options SET automatic=COALESCE(?,automatic),
                            adapt=COALESCE(?,adapt), reset=COALESCE(?,reset)""", (automatic, adapt, reset))
            if automatic is False:
                self.db.execute("""UPDATE wish_searches SET status='cancelled',note='已关闭自主学习'
                                WHERE automatic AND status='pending'""")

    def rows(self):
        return self.db.execute("""SELECT * FROM wishes ORDER BY paused, state='mastered', state='blocked',
                                state='review' DESC, id DESC""").fetchall()

    def get(self, ident):
        return self.db.execute("SELECT * FROM wishes WHERE id=?", (ident,)).fetchone()

    def lesson(self, ident):
        return self.db.execute("SELECT * FROM wish_lessons WHERE id=?", (ident,)).fetchone()

    def trials(self, ident):
        return self.db.execute("""SELECT * FROM wish_practice WHERE wish=? ORDER BY id DESC LIMIT 16""",
                               (ident,)).fetchall()

    def practice_outcome(self, trial):
        return self.db.execute("""SELECT p.verdict, w.state FROM wish_practice p
                JOIN wishes w ON w.id=p.wish WHERE p.id=?""", (trial,)).fetchone()

    def searches(self, ident):
        return self.db.execute("""SELECT s.*,o.title,o.state FROM wish_searches s JOIN outings o ON s.outing=o.id
                                WHERE s.wish=? ORDER BY s.outing DESC LIMIT 6""", (ident,)).fetchall()

    def origins(self, ident):
        return self.db.execute("""SELECT m.* FROM memories m JOIN wish_origins w USING(ref)
                                WHERE w.wish=? ORDER BY m.stamp""", (ident,)).fetchall()

    def _add(self, name, reason, stamp, refs):
        name = safe_name(name)
        topic = topic_key(name)
        if not name or len(topic) < 2:
            return None
        old = self.db.execute("SELECT id FROM wishes WHERE topic=?", (topic,)).fetchone()
        if old:
            return None if refs else old[0]
        if refs:
            active = self.db.execute("""SELECT COUNT(*) FROM wishes WHERE kind='skill' AND NOT paused
                AND state NOT IN ('blocked','mastered')""").fetchone()[0]
            if active >= MAX_ACTIVE or not self.automatic:
                return None
            if not all(self.archive.get(ref) for ref in refs):
                return None
        ident = self.db.execute("""INSERT INTO wishes(topic,name,reason,created,state)
                VALUES (?,?,?,?,'seeking')""", (topic, name, reason, stamp)).lastrowid
        self.db.executemany("INSERT INTO wish_origins VALUES(?,?)", ((ident, ref) for ref in refs))
        return ident

    def suggest(self, name, now, kind=None):
        """The UI passes a resolved category. Preserve the original short skill API for callers."""
        if not isinstance(name, str):
            return
        if kind is None:
            kind = aspirations.personal_kind(name) or "skill"
        with self.db:
            if kind == "skill":
                return self._add(name, "你给我的新点子，我想动手试试看。", now, ())
            return self.personal.add(name, kind, now)

    def notice(self, outing, discovery, stamp):
        ref = f"outing:{outing}"
        if not self.automatic or not self.archive.get(ref):
            return
        name = desired_skill(discovery)
        if name and (kind := aspirations.personal_kind(name)):
            return self.personal.add(name, kind, stamp, refs=(ref,), reason="我读到了一种也想试试的做法。")
        if name:
            return self._add(name, "逛到这里的时候，我发现自己也想学着做一次。", stamp, (ref,))
        question = discovery.next_topic.strip()
        if (discovery.evidence_kind != "video_frame" and aspirations.QUESTION.search(question)
                and aspirations.relevant(question, discovery.observation)):
            return self.personal.add(question, "mind", stamp, refs=(ref,),
                                     reason="读到这里时，我又冒出了一个问题。")
        if not discovery.liked_detail or not discovery.subject:
            return
        return self._repeat_interest(outing, discovery.subject, stamp)

    def _repeat_interest(self, outing, subject, stamp):
        previous = self.db.execute("""SELECT i.outing_id FROM exploration_impressions i
            JOIN outings o ON o.id=i.outing_id JOIN exploration_impressions current ON current.outing_id=?
            JOIN memories m ON m.ref='outing:'||o.id JOIN outings today ON today.id=current.outing_id
            WHERE i.subject=? AND i.liked_detail!='' AND i.source!=current.source AND o.local_day<today.local_day
            ORDER BY i.outing_id DESC LIMIT 1""", (outing, subject)).fetchone()
        if previous:
            if re.search("配色|颜色|色彩|晚霞|风景|海边|光影|天空|绘画|美术|插画", subject):
                name = "双色渐变图案"
            elif re.search("音乐|鼓点|歌曲|节拍|舞蹈", subject):
                name = "节奏型"
            elif re.search("文字|汉字|语文|编程", subject):
                name = "字频统计"
            else:
                name = "微故事写作"
            return self._add(name, "隔了几天我又喜欢上同一类作品了，想试着自己做点东西。",
                             stamp, (f"outing:{previous[0]}", f"outing:{outing}"))

    def reflect(self, now):
        """Look back at a bounded history. Private listening and family messages are never search seeds."""
        if not self.automatic:
            return
        with self.db:
            personal_id = self.personal.reflect(now)
            rows = self.db.execute("""SELECT ref,source,stamp FROM memories WHERE kind='music'
                    AND evidence='picked' AND stamp BETWEEN ? AND ? ORDER BY stamp DESC LIMIT 64""",
                                   (now-45*86400, now)).fetchall()
            if rows:
                earlier = next((r for r in rows if r["source"] != rows[0]["source"]
                                and local_day(r["stamp"]) != local_day(rows[0]["stamp"])), None)
                if earlier and (ident := self._add("节奏型", "好几天都想自己挑歌，想学学怎么把强弱拍写下来。",
                                                 now, (earlier["ref"], rows[0]["ref"]))):
                    return ident
            for item in self.db.execute("""SELECT i.subject,i.outing_id FROM exploration_impressions i
                    JOIN memories m ON m.ref='outing:'||i.outing_id
                    WHERE i.liked_detail!='' AND i.subject!='' AND m.stamp BETWEEN ? AND ?
                    ORDER BY i.outing_id DESC LIMIT 12""", (now-45*86400, now)):
                if ident := self._repeat_interest(item["outing_id"], item["subject"], now):
                    return ident

            return personal_id

    def pause(self, ident, paused, now=None):
        with self.db:
            self.db.execute("""UPDATE wishes SET paused=?, revision=revision+1,
                    due=CASE WHEN kind!='skill' AND paused AND NOT ? THEN ? ELSE due END WHERE id=?""",
                            (paused, paused, time.time() if now is None else now, ident))
            self.db.execute("""UPDATE wish_searches SET status='cancelled', note='愿望已暂停'
                            WHERE wish=? AND status='pending'""", (ident,))

    def retry(self, ident):
        with self.db:
            self.db.execute("""UPDATE wishes SET state='seeking', detail='', misses=0, due=0,
                revision=revision+1 WHERE id=? AND NOT paused AND state='blocked'""", (ident,))

    def written(self, row):
        lesson = self.lesson(row["lesson"])
        return bool(lesson and lesson["steps"] == json.dumps(("written",)))

    def can_search(self, row, now=None):
        if not row or row["kind"] != "skill" or row["paused"]:
            return False
        if row["state"] == "revisit":
            return (time.time() if now is None else now) >= row["due"] and self.written(row)
        return row["state"] == "seeking"

    def _budget(self, day):
        return self.db.execute("SELECT COUNT(*) FROM wish_searches WHERE day=? AND automatic",
                               (day,)).fetchone()[0] < DAILY_SEARCHES

    def plan(self, capabilities, now, *, ident=None):
        from pet.explore.exploration import Activity
        day = local_day(now)
        if not capabilities:
            return None
        if ident is not None:
            row = self.get(ident)
            if not self.can_search(row, now):
                return None
        else:
            if not self.automatic or not self._budget(day):
                return None
            # Leave room for exploration unrelated to the current project.
            if self.db.execute("SELECT 1 FROM wish_searches WHERE outing=(SELECT MAX(id) FROM outings)").fetchone():
                return None
            candidates = self.db.execute("""SELECT * FROM wishes WHERE kind='skill' AND NOT paused
                        AND state IN ('seeking','revisit') AND due<=? ORDER BY due,id""", (now,))
            row = next((item for item in candidates if self.can_search(item, now)), None)
            if not row:
                return None
        attempts = self.db.execute("SELECT COUNT(*) FROM wish_searches WHERE wish=?", (row["id"],)).fetchone()[0]
        focus = ("入门 步骤 实例", "教程 具体做法", "基础练习 示例")[attempts % 3]
        count = self.db.execute("SELECT COUNT(*) FROM wish_practice WHERE wish=?", (row["id"],)).fetchone()[0]
        task = PROMPTS[count % len(PROMPTS)] if CREATIVE.search(row["name"]) else ""
        return Activity(f'{row["name"]} {focus}', "web" if "web" in capabilities else capabilities[0],
                        row["name"], from_memory=True, wish_id=row["id"], exercise=task,
                        wish_revision=row["revision"])

    def reserve(self, activity, outing, day, automatic):
        row = self.get(activity.wish_id)
        if (not self.can_search(row, datetime.fromisoformat(day).timestamp()) or row["revision"] != activity.wish_revision
                or automatic and (not self.automatic or not self._budget(day))):
            raise ValueError("这次学习计划已经变了，先看看新的安排。")
        self.db.execute("""INSERT INTO wish_searches(outing,wish,revision,day,automatic,prompt)
                        VALUES(?,?,?,?,?,?)""", (outing, row["id"], row["revision"], day, automatic, activity.exercise))

    def cancel(self, outing):
        with self.db:
            self.db.execute("""UPDATE wish_searches SET status='cancelled', note='已停止找方法'
                                WHERE outing=? AND status='pending'""", (outing,))

    def stale(self, outing):
        return self.db.execute("""SELECT 1 FROM wish_searches s LEFT JOIN wishes w ON w.id=s.wish
            WHERE outing=? AND (s.status!='pending' OR w.id IS NULL OR s.revision!=w.revision OR w.paused)""",
                               (outing,)).fetchone() is not None

    def _miss(self, wish, note, now, *, blocked=False):
        misses = wish["misses"]+1
        state = "blocked" if blocked or misses >= 3 else "seeking"
        if state == "blocked":
            note += " 先放下，等有新办法再试。"
        self.db.execute("""UPDATE wishes SET misses=?,state=?,detail=?,due=?,revision=revision+1
                         WHERE id=?""", (misses, state, note, now+1800*misses, wish["id"]))

    def receive(self, outing, discovery, now):
        """Called inside diary.finish. Reject stale results, duplicate sources and title-only hits."""
        task = self.db.execute("SELECT * FROM wish_searches WHERE outing=?", (outing,)).fetchone()
        if not task:
            return False
        wish = self.get(task["wish"])
        if task["status"] != "pending" or not wish or wish["revision"] != task["revision"] or wish["paused"]:
            return True
        ref = f"outing:{outing}"
        record = self.archive.get(ref)
        from pet.explore.exploration import project_source
        source = project_source(record["source"]) if record else ""
        note = ""
        if not record or not discovery or record["evidence"] not in ("article","transcript","subtitle","audio_transcript"):
            note = "没有找到可核对的正文或字幕。"
        elif not related(wish["name"], discovery.title + discovery.observation):
            note = "内容和想学的本领没对上。"
        elif self.db.execute("""SELECT 1 FROM wish_lessons WHERE wish=? AND source=?""",
                             (wish["id"], source)).fetchone():
            note = "又遇到了同一份教程，得换个来源。"
        else:
            passage = discovery.observation
            steps = compile_lesson(wish["name"], passage)
            if not steps:
                note = "读到了资料，还没找到能执行并核对的具体步骤。"
            else:
                lesson = self.db.execute("""INSERT INTO wish_lessons(wish,ref,source,title,passage,steps,draft,prompt)
                        VALUES(?,?,?,?,?,?,?,?)""", (wish["id"], ref, source, discovery.title, passage,
                    json.dumps(steps), discovery.draft if task["prompt"] else "", task["prompt"])).lastrowid
                self.db.execute("""UPDATE wishes SET state='ready',lesson=?,detail=?,revision=revision+1,due=0
                                 WHERE id=?""", (lesson, "找到方法了，下一步要自己试一遍。", wish["id"]))
        if note:
            self._miss(wish, note, now)
        self.db.execute("UPDATE wish_searches SET status=?,note=? WHERE outing=?",
                        ("miss" if note else "found", note or "找到能试做的步骤。", outing))
        return True

    def _progress(self, wish, now):
        days, exercises = self.db.execute("""SELECT COUNT(DISTINCT p.day),COUNT(DISTINCT p.exercise)
                    FROM wish_practice p JOIN wish_lessons l ON l.id=p.lesson
                    WHERE p.wish=? AND p.verdict='pass' AND l.steps=(SELECT steps FROM wish_lessons WHERE id=?)""",
                    (wish["id"], wish["lesson"])).fetchone()
        if min(days, exercises) >= 2:
            state, note = "mastered", "这套方法换题也做出来了，已经在两个不同的日子验证过啦。"
        else:
            state, note = "revisit", "这回对上啦。隔天换道题，看看还能不能做出来。"
        tomorrow = (datetime.fromtimestamp(now) + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        self.db.execute("""UPDATE wishes SET state=?, detail=?, misses=0, due=?, revision=revision+1,
                prompted=? WHERE id=?""", (state, note, tomorrow.timestamp(), wish["state"] == "mastered", wish["id"]))

    def run(self, ident, now, *, automatic=False):
        day = local_day(now)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            wish = self.get(ident)
            if (not wish or wish["kind"] != "skill" or wish["paused"]
                    or wish["state"] not in ("ready", "revisit", "mastered")):
                return
            if automatic and (not self.automatic or wish["state"] == "mastered" or wish["due"] > now or
                    self.db.execute("SELECT COUNT(*) FROM wish_practice WHERE automatic AND day=?",
                                    (day,)).fetchone()[0] >= DAILY_PRACTICES):
                return
            if wish["state"] == "revisit" and (wish["due"] > now or self.db.execute(
                    "SELECT 1 FROM wish_practice WHERE wish=? AND verdict='pass' AND day>=?", (ident, day)).fetchone()):
                return
            lesson = self.lesson(wish["lesson"])
            if not lesson or not self.archive.get(lesson["ref"]):
                return
            steps = compile_lesson(wish["name"], lesson["passage"])
            if not steps or json.dumps(steps) != lesson["steps"]:
                self._miss(wish, "保存的方法已经不能验证。", now, blocked=True)
                return
            if "written" in steps and wish["state"] != "ready":
                return
            seed = self.db.execute("SELECT COUNT(*) FROM wish_practice WHERE wish=?", (ident,)).fetchone()[0]
            result = practice(steps, seed, lesson["draft"], lesson["passage"])
            if result.verdict == "review" and self.db.execute(
                    "SELECT 1 FROM wish_practice WHERE wish=? AND output=?", (ident, result.output)).fetchone():
                self._miss(wish, "这次和上次的作品相同，不能算新练习。", now)
                return
            trial = self.db.execute("""INSERT OR IGNORE INTO wish_practice
                    (wish,lesson,stamp,day,exercise,output,check_note,verdict,picture,automatic)
                    VALUES(?,?,?,?,?,?,?,?,?,?)""", (ident, lesson["id"], now, day, result.exercise, result.output,
                    result.check, result.verdict, result.png or None, automatic))
            if not trial.rowcount:
                return
            if result.verdict == "pass":
                self._progress(wish, now)
            elif result.verdict == "review":
                self.db.execute("""UPDATE wishes SET state='review', detail=?,revision=revision+1,prompted=0
                    WHERE id=?""", (result.check, ident))
            else:
                self._miss(wish, result.check, now)
            return trial.lastrowid

    def evaluate(self, trial_id, passed):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            trial = self.db.execute("SELECT * FROM wish_practice WHERE id=?", (trial_id,)).fetchone()
            if not trial or trial["feedback"] or trial["verdict"] not in ("review", "pass"):
                return False
            wish = self.get(trial["wish"])
            if (not wish or wish["paused"] or wish["state"] not in ("review", "revisit", "mastered")
                    or trial_id != self.trials(wish["id"])[0]["id"]):
                return False
            self.db.execute("UPDATE wish_practice SET feedback=?, verdict=? WHERE id=?",
                            ("like" if passed else "redo", "pass" if passed else "fail", trial_id))
            if not passed:
                self._miss(wish, "你觉得这次还不太好，我再换种方法。", time.time())
            elif trial["verdict"] == "review":
                self._progress(wish, trial["stamp"])
            return True

    def next_practice(self, now):
        if not self.automatic:
            return
        rows = self.db.execute("""SELECT id FROM wishes WHERE NOT paused AND state IN ('ready','revisit')
                AND due<=? ORDER BY due,id""", (now,)).fetchall()
        for row in rows:
            if trial := self.run(row[0], now, automatic=True):
                return trial

    def _drop_trials(self, condition, ident):
        self.db.execute(f"""DELETE FROM wish_moments WHERE trial IN (
                SELECT id FROM wish_practice WHERE {condition}=?)""", (ident,))
        # A withdrawn source must not replenish the daily practice limit.
        self.db.execute(f"""UPDATE wish_practice SET wish=NULL,lesson=NULL,stamp=NULL,exercise='',output='',
                check_note='',verdict='removed',picture=NULL,feedback='' WHERE {condition}=? AND automatic""", (ident,))
        self.db.execute(f"DELETE FROM wish_practice WHERE {condition}=?", (ident,))

    def forget(self, ref):
        """Called in the same transaction as memory removal. Do not resurrect a withdrawn source."""
        self.db.execute("DELETE FROM wish_moments WHERE ref=?", (ref,))
        old = [r[0] for r in self.db.execute("SELECT wish FROM wish_origins WHERE ref=?", (ref,))]
        for ident in old:
            self.db.execute("UPDATE wish_searches SET wish=NULL,prompt='',status='removed',note='' WHERE wish=?",
                            (ident,))
            self._drop_trials("wish", ident)
            for table in ("wish_origins", "wish_lessons", "wish_moments"):
                self.db.execute(f"DELETE FROM {table} WHERE wish=?", (ident,))
            self.db.execute("DELETE FROM wishes WHERE id=?", (ident,))
        for lesson in self.db.execute("SELECT id,wish FROM wish_lessons WHERE ref=?", (ref,)).fetchall():
            self._drop_trials("lesson", lesson["id"])
            self.db.execute("DELETE FROM wish_lessons WHERE id=?", (lesson["id"],))
            self.db.execute("""UPDATE wishes SET state='seeking',lesson=NULL,revision=revision+1,due=0,misses=0,
                detail='以前的资料已移出记忆，等下次重新找。' WHERE id=?""", (lesson["wish"],))
        if ref.startswith("outing:"):
            self.db.execute("""UPDATE wish_searches SET note='已移出长期记忆',status='removed'
                WHERE outing=?""", (int(ref.split(":")[1]),))

    def apply_to_text(self, name, text):
        row = self.db.execute("SELECT * FROM wishes WHERE topic=? AND NOT paused AND state='mastered'",
                              (topic_key(name),)).fetchone()
        if not row:
            return "这个方法我还没练好，先让我再试试。"
        lesson = self.lesson(row["lesson"])
        steps = compile_lesson(name, lesson["passage"]) if lesson and self.archive.get(lesson["ref"]) else ()
        if not steps or json.dumps(steps) != lesson["steps"] or not set(steps) <= TEXT_OPS:
            return "这个本领还不能直接用在这段文字上。"
        result = text_work(steps, 0, text)
        if result.verdict == "pass":
            return f"我用了{method(steps)}，得到「{result.output}」。"
        return result.check

    def answer(self, message):
        if re.fullmatch(r"(?:鲸鲸[，, ]*)?你?(?:最近|现在|这阵子|今天)?(?:的愿望是什么|有什么新?愿望|"
                        r"有新愿望|许了什么愿|有什么心愿|有什么变化|愿望有进展|有什么成长)[吗嘛呀呢啦？?！!。 ]*", message):
            progress = bool(re.search("变化|进展|成长", message))
            if answer := self.personal.answer(progress):
                return answer
            if progress:
                return "还没攒到能讲给你听的新变化呢。"
            message = "你有什么愿望"
        use = re.fullmatch(r'(?:鲸鲸[，, ]*)?(?:帮我|请)?用[「“]?([^」”]{2,24}?)[」”]?(?:处理|试试)[「“](.{1,80})[」”][！。! ]*', message)
        if use:
            return self.apply_to_text(use[1], use[2])
        if not re.fullmatch(r"(?:鲸鲸[，, ]*)?你?(?:最近|现在|这阵子|今天|又|正在|还|都|有|想|在)*"
                            r"(?:有什么愿望|什么愿望|学什么|想学什么|学会了什么|学了什么|练什么|想学点什么)"
                            r"(?:新)?(?:本领|技能|东西)?[吗嘛呀呢啦？?！!。 ]*", message):
            return ""
        done = "学会" in message
        row = next((w for w in self.rows() if w["kind"] == "skill" and not w["paused"]
                    and (w["state"] == "mastered") == done), None)
        if not row:
            return "还没有通过换题验证的本领呢。" if done else "还没想好，等我再逛逛呀。"
        if done:
            lesson = self.lesson(row["lesson"])
            steps = compile_lesson(row["name"], lesson["passage"]) if lesson else ()
            return f'我练过「{row["name"]}」里的{method(steps)}，换了题也做出来啦！'
        return f'我想学「{row["name"]}」。{row["detail"] or row["reason"]}'
