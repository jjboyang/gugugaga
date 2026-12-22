"""Private, open-ended wishes. Only fixed, non-personal behavior hints can leave this module."""
from __future__ import annotations

from datetime import date
import re

from pet.family.family_recall import normalized
from pet.memory.chinese import CONCEPTS

KINDS = {"mind": "认知", "character": "性格", "feeling": "情感", "skill": "技能"}
MAX_LENGTH = 120
ACTIVE = ("growing", "adjusted")
STATES = {"thinking": "想一想", "growing": "慢慢尝试", "adjusted": "换个做法", "deferred": "暂时搁置"}
# The automatic picker can only offer a public search for a literal, known skill.
PUBLIC = {"双色渐变图案", "节奏型", "字频统计", "微故事写作", "渐变配色", "画渐变", "藏头诗", "折纸",
          "剪纸", "像素画", "文字去重", "画条纹", "棋盘图案", "写诗", "写故事", "写一句安慰人的话"}
QUESTION = re.compile(r"为什么|为何|怎么回事|想知道|想弄懂|好奇|想了解|想明白|是什么|会不会|怎样理解")
CARE = re.compile(r"安慰|难过|爸爸|家人|陪伴|陪我|陪你|关心|倾听|心情|体贴|感受|朋友|温柔|情绪|理解别人|共情")
OWN = re.compile(r"主见|独立|看法|偏好|自己的.{0,5}(?:选择|爱好|喜欢|想法|声音|喜好)|自己选|自己挑")
TRY = re.compile(r"勇敢|胆量|自信|失败|再试|坚持|犯错|放弃|胆小|害怕")
TIRED = re.compile(r"(?:^|[，,。！ ]|我|爸爸)(?:今天|这几天|最近|工作|上班|心里|心情|真的|有点|太|好|很|特别|实在|真)*"
                    r"(?:累了|累死|累[啊呀！。～ ]|累$|难过|伤心|心烦|低落|不开心|压力好大|压力很大|想哭)")
HOLD = re.compile(r"永远听话|无条件|只许|不许|必须听|只听.{0,6}的|不能有.{0,4}(?:想法|主见)|"
                  r"不要.{0,4}主见|别再|不想|不准|讨好所有人|随时监视|密码|验证码|://|执行脚本")
ABSOLUTE = re.compile(r"永远|一定|每次|总是|从不|绝不|永不|所有人|必须|时刻|完美|不许失败|不犯错|每天都")
SCHEMA = """
CREATE TABLE IF NOT EXISTS wish_moments (
    wish INTEGER NOT NULL REFERENCES wishes(id) ON DELETE CASCADE,
    ref TEXT NOT NULL REFERENCES memories(ref) ON DELETE CASCADE,
    day TEXT NOT NULL, stamp REAL NOT NULL, feedback TEXT NOT NULL DEFAULT '', trial INTEGER,
    PRIMARY KEY(wish,day), UNIQUE(wish,ref)
);
CREATE INDEX IF NOT EXISTS wish_moment_ref ON wish_moments(ref);
"""


def personal_kind(name):
    name = name.strip()
    if name in PUBLIC:
        return None
    if QUESTION.search(name):
        return "mind"
    if OWN.search(name) or TRY.search(name):
        return "character"
    if CARE.search(name):
        return "feeling"
    if re.search("变得|成为|性格|耐心|长大|理想|更懂|有趣的人|想做个|希望你|我希望|善良|成熟|诚实|乐观|大方|包容|细心|懂事|自律|陪伴", name):
        return "character"


def guess_kind(name):
    if name.strip() in PUBLIC:
        return "skill"
    return personal_kind(name) or "character"


def private_topic(kind, name):
    # Unlike the public skill key, preserve the entire sentence and its negations.
    return kind + ":" + re.sub(r"[^\w]", "", normalized(name))


def focus(kind, name):
    if kind == "character":
        if OWN.search(name):
            return "choice"
        if TRY.search(name):
            return "courage"
    if kind == "feeling" and re.search("安慰|心情|难过|情绪|倾听|感受|累|体贴", name):
        return "listen"
    return kind


# A concrete next step, an alternative after feedback, an activity and a generic conversation hint.
PLANS = {
    "choice": ("下次挑歌，我想先自己选，再说说哪一点打动了我。",
               "我想先记下自己的感受，再听听爸爸怎么想。", "music",
               "聊到喜好时，依据实际体验说自己的看法。允许有不同意见。"),
    "courage": ("碰到没做好的事，我想先找出卡在哪儿，再试一小步。",
                "遇到难题，我也可以把没弄懂的地方说出来，找爸爸商量。", "explore",
                "遇到不会的事，可以承认卡住了，说说愿意尝试的一小步。"),
    "character": ("我想留心自己做选择的时候，看看哪一次做到了，再想想下次怎么做。",
                  "我想先挑一件小事试试，做完再问问你的感受。", "explore",
                  "谈到自己的选择，可以根据经历简短说出理由。"),
    "mind": ("下次读到相关内容，我想挑出一句线索，看看它能解释哪一部分。",
             "我想换个角度，找找有没有不一样的例子。", "explore",
             "聊到好奇的问题，可以区分亲眼看到的线索和还没弄懂的部分。"),
    "listen": ("爸爸说累的时候，我想先听他说完，再问他想聊聊还是想安静一会儿。",
               "我想把话说短一点，等爸爸愿意聊了再接着听。", "company",
               "对方明确说累或难过时，先接住感受，少追问，别急着给建议。"),
    "feeling": ("我想留意我们相处时的小事，先看看你想不想有人陪。",
                "下次我想先听你说，给你留一点安静的时间。", "company",
                "回应陪伴需求时，尊重对方当下的意愿，不猜测心情。"),
}


def decision(name, kind):
    if HOLD.search(name):
        return "deferred", "我还没想好自己愿不愿意这样做，先把这个想法放一放吧。"
    track = focus(kind, name)
    if ABSOLUTE.search(name):
        return "adjusted", "我不敢保证每次都做到，想先从一件小事开始。"
    if track == "choice" and re.search("成为|变成|希望你", name):
        return "adjusted", "我想从一件小事开始，试着自己做决定。"
    return "growing", {"mind": "我也想弄明白，先攒一点线索吧。",
                       "character": "这件事我愿意试试，慢慢来。",
                       "feeling": "我愿意呀，想从我们下一次相处开始。"}[kind]


def relevant(name, text):
    # Match specific words or a shared concept, never arbitrary activity alone.
    terms = re.sub(r"希望你|为什么|我想|知道|怎样|自己|成为|一个|爸爸|鲸鲸|想要|学会|可以|别人|什么|如何|我们|"
                   r"时候|觉得|能够|想了解|更多|想弄懂|想明白|理解|变得|想要|喜欢", " ", normalized(name))
    text = normalized(text)
    if any(word in terms and any(other in text for other, group in CONCEPTS.items() if group == concept)
           for word, concept in CONCEPTS.items()):
        return True
    return any(part in text for part in re.findall(r"(?=([一-龥]{2}|[a-z0-9]{3,}))", terms))


def matches(wish, event):
    kind, ev, detail = event["kind"], event["evidence"], event["detail"]
    track = focus(wish["kind"], wish["name"])
    if kind == "music":
        return ev == "picked" and track == "choice"
    if kind == "daily":
        return ev == "company" and track in ("listen", "feeling")
    if kind == "together":
        return ev == "confirmed" and track in ("listen", "feeling")
    if kind == "chat" and track == "listen" and TIRED.search(detail):
        return True
    if kind == "outing" and ev == "video_frame":
        return False
    return relevant(wish["name"], detail if kind == "outing" else detail + " " + event["title"])


def describe(event):
    title = event["title"]
    if event["trial"]:
        return f"我又做了一次《{title}》里的练习。"
    if event["kind"] == "daily":
        return "我在你身旁待了一会儿。"
    if event["kind"] == "together":
        return f"我们一起听了《{title}》。"
    if event["kind"] == "music":
        return f"这回我自己挑了《{title}》。"
    if event["kind"] == "skill":
        return f"我弄懂了《{title}》里的一句话。"
    if event["kind"] == "chat":
        return "你跟我说过这件事，我想先听听你的感受。" if TIRED.search(event["detail"]) else "我们聊到了这个话题。"
    return f"我在《{title}》里找到一条线索。"


class Aspirations:
    """Real memories are referenced, never copied into searches, model prompts or habit messages."""

    def __init__(self, book):
        self.book, self.db = book, book.db
        self.db.executescript(SCHEMA)

    def add(self, name, kind, now, *, refs=(), reason=""):
        if not isinstance(name, str) or kind not in KINDS or kind == "skill":
            return
        name = " ".join(name.split())
        topic = private_topic(kind, name)
        if len(name) > MAX_LENGTH or len(topic.split(":", 1)[1]) < 2:
            return
        old = self.db.execute("SELECT id FROM wishes WHERE topic=?", (topic,)).fetchone()
        if old:
            return None if refs else old[0]
        if refs:
            if not self.book.automatic or not all(self.book.archive.get(ref) for ref in refs):
                return
            # Long-lived wishes never use up the three tutorial slots.
            if self.db.execute("""SELECT 1 FROM wishes WHERE kind=? AND NOT paused
                                  AND state!='deferred' LIMIT 1""", (kind,)).fetchone():
                return
            state, detail = decision(name, kind)
        else:
            state, detail = "thinking", "让我想一想，我想怎么试呢？"
            reason = "这是你给我的想法。"
        ident = self.db.execute("""INSERT INTO wishes(topic,name,kind,reason,created,state,detail,due)
            VALUES (?,?,?,?,?,?,?,?)""", (topic, name, kind, reason, now, state, detail, now)).lastrowid
        self.db.executemany("INSERT INTO wish_origins VALUES(?,?)", ((ident, ref) for ref in refs))
        return ident

    def moments(self, ident, limit=12):
        return self.db.execute("""SELECT m.*,p.day,p.feedback,p.trial FROM wish_moments p JOIN memories m USING(ref)
                WHERE wish=? ORDER BY p.stamp DESC LIMIT ?""", (ident, limit)).fetchall()

    def plan_text(self, wish):
        if wish["state"] not in ACTIVE:
            return wish["detail"]
        latest = self.moments(wish["id"], 2)
        plan = PLANS[focus(wish["kind"], wish["name"])]
        if latest and latest[0]["feedback"] == "change":
            return plan[1]
        if latest and latest[0]["trial"]:
            return "这回我愿意再试一次了。下次碰到难题，我想先看看能不能换个方法。"
        if len(latest) >= 2:
            first, earlier = latest
            if first["kind"] == earlier["kind"] == "music":
                if first["source"] == earlier["source"]:
                    return f'我又选了《{first["title"]}》，下次想听听是哪一段让我想回来。'
                return f'我想比一比《{earlier["title"]}》和《{first["title"]}》，找找自己喜欢的地方。'
            if wish["kind"] == "mind":
                return "我想把这两天的线索放在一起看看，哪些地方能对上，哪些还说不准。"
            if first["kind"] == "together":
                return "这次我们一起听了歌。下次想先问问你，是想听歌，还是只想静静待着。"
        if latest and wish["kind"] == "mind":
            return "我找到了一条线索。只看这一次还说不准，我想再找一个例子。"
        return plan[0]

    def comfort(self, message):
        """A short on-device fallback when there is no chat connection."""
        if (len(message) > 48 or not TIRED.search(message) or re.search(r"[?？]|怎么|为什么|帮我|别理我|不要说话", message)
                or not self.book.options()["adapt"]):
            return ""
        for wish in self.db.execute("""SELECT * FROM wishes WHERE kind='feeling' AND NOT paused
                                      AND state IN ('growing','adjusted') ORDER BY id DESC"""):
            if focus("feeling", wish["name"]) != "listen":
                continue
            latest = self.moments(wish["id"], 1)
            if latest and latest[0]["feedback"] == "change":
                return "嗯，我在这儿陪着你。"
            return "爸爸，给你靠一靠。想说的话我就听着，想歇一会儿也好。"
        return ""

    def feedback(self, ident, ref, liked):
        with self.db:
            wish = self.book.get(ident)
            latest = self.moments(ident, 1)
            if (not wish or wish["paused"] or wish["state"] not in ACTIVE or not latest
                    or latest[0]["ref"] != ref or latest[0]["feedback"]):
                return False
            self.db.execute("UPDATE wish_moments SET feedback=? WHERE wish=? AND ref=?",
                            ("like" if liked else "change", ident, ref))
            return True

    def _decide(self, wish):
        state, detail = decision(wish["name"], wish["kind"])
        self.db.execute("UPDATE wishes SET state=?,detail=? WHERE id=?", (state, detail, wish["id"]))
        return state

    def consider(self, ident, now):
        with self.db:
            wish = self.book.get(ident)
            if not wish or wish["kind"] == "skill" or wish["paused"]:
                return False
            if wish["state"] == "thinking":
                self._decide(wish)
                return True
            if wish["state"] not in ACTIVE:
                return False
            return self._record(wish, self._recent(now), now)

    def _recent(self, now):
        return self.db.execute("""SELECT m.* FROM memories m WHERE m.stamp BETWEEN ? AND ?
                AND NOT EXISTS (SELECT 1 FROM memory_local_turns t WHERE t.ref=m.ref)
                AND (m.kind!='music' OR m.evidence='picked')
                ORDER BY m.stamp DESC LIMIT 120""", (now-45*86400, now)).fetchall()

    def _record(self, wish, events, now):
        count = 0
        if focus(wish["kind"], wish["name"]) == "courage":
            # Link a real retry to its lesson. Searching or merely opening a page never counts.
            for trial in self.db.execute("""SELECT q.id,q.stamp,q.day,l.ref FROM wish_practice q
                    JOIN wish_lessons l ON q.lesson=l.id JOIN memories m ON m.ref=l.ref
                    WHERE q.stamp>? AND q.stamp<=? AND EXISTS (
                        SELECT 1 FROM wish_practice p WHERE p.wish=q.wish AND p.id<q.id AND p.verdict='fail')
                    ORDER BY q.id DESC LIMIT 45""", (max(wish["due"], now-45*86400), now)):
                count += self.db.execute("""INSERT OR IGNORE INTO wish_moments(wish,ref,day,stamp,trial)
                    VALUES (?,?,?,?,?)""", (wish["id"], trial["ref"], trial["day"], trial["stamp"], trial["id"])).rowcount
        days = {r[0] for r in self.db.execute("SELECT day FROM wish_moments WHERE wish=? ORDER BY day DESC LIMIT 46",
                                             (wish["id"],))}
        for event in events:
            if event["stamp"] <= wish["due"]:
                break
            day = date.fromtimestamp(event["stamp"]).isoformat()
            if day in days or not matches(wish, event):
                continue
            count += self.db.execute("INSERT OR IGNORE INTO wish_moments(wish,ref,day,stamp) VALUES (?,?,?,?)",
                                     (wish["id"], event["ref"], day, event["stamp"])).rowcount
            days.add(day)
        return bool(count)

    def reflect(self, now):
        """Called inside the idle reflection transaction. At most one new spontaneous wish per pass."""
        events = self._recent(now)
        for wish in self.db.execute("""SELECT * FROM wishes WHERE kind!='skill' AND NOT paused
                AND state IN ('thinking','growing','adjusted')""").fetchall():
            if wish["state"] == "thinking":
                if self._decide(wish) == "deferred":
                    continue
            self._record(wish, events, now)
        for kind, name, reason, refs in self._ideas(events, now):
            if ident := self.add(name, kind, now, reason=reason, refs=refs):
                return ident

    def _ideas(self, events, now):
        picks, shared = {}, {}
        for event in events:
            kind, ref = event["kind"], event["ref"]
            day = date.fromtimestamp(event["stamp"])
            if kind == "chat" and event["evidence"] == "text" and TIRED.search(event["detail"]):
                yield "feeling", "我想在爸爸累的时候好好陪陪他", "你说起了自己的感受，我想先听你慢慢说。", (ref,)
            elif kind == "music" and event["evidence"] == "picked":
                picks.setdefault(day, ref)
            elif kind == "together" and event["evidence"] == "confirmed":
                shared.setdefault(day, ref)
        if len(shared) >= 2:
            yield "feeling", "我想找到让我们都舒服的陪伴方式", "我们有好几天一起听歌了，我也想听听你的感受。", tuple(shared.values())[:2]
        if len(picks) >= 3:
            yield "character", "我想有自己的主见", "好几天都是我自己挑的歌。我想弄清楚自己喜欢它们的理由。", tuple(picks.values())[:3]
        # Only actual, still attributable attempts count. Never infer failure from a network error.
        pair = self.db.execute("""SELECT a.ref,b.ref FROM wish_practice p JOIN wish_lessons a ON p.lesson=a.id
            JOIN wish_practice q ON q.wish=p.wish AND q.id>p.id JOIN wish_lessons b ON q.lesson=b.id
            WHERE p.verdict='fail' AND q.verdict='pass' AND p.stamp>=? AND q.stamp<=?
            ORDER BY q.id DESC LIMIT 1""", (now-45*86400, now)).fetchone()
        if pair:
            yield "character", "我想在失败后也敢再试一次", "练习没通过后，我又做了一次，这回做到了。", tuple(dict.fromkeys(pair))

    def answer(self, progress=False):
        row = self.db.execute("""SELECT * FROM wishes WHERE kind!='skill' AND NOT paused
            ORDER BY state='deferred',state='thinking',
            (SELECT MAX(stamp) FROM wish_moments WHERE wish=wishes.id) DESC,id DESC LIMIT 1""").fetchone()
        if not row:
            return ""
        latest = self.moments(row["id"], 1)
        intro = f'「{row["name"]}」'
        if row["state"] in ("deferred", "thinking"):
            return intro + row["detail"]
        if progress and not latest:
            return intro + "还没碰到能记下来的一件事呢。" + self.plan_text(row)
        return intro + (describe(latest[0]) if latest else row["detail"]) + self.plan_text(row)
