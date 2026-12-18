"""Bounded search, time-aware recall and opt-in connections between sources."""
from datetime import date, datetime, timedelta
from math import exp
import re
import time

from pet.family.family_recall import WHEN, date_range
from pet.memory.chinese import (FORGET, HISTORY, LEARNED, NAMED, QUESTION, TASTE,
                                TOGETHER, key, vector)
from pet.memory.store import EVIDENCE, Store

DAY = 86400


def strength(row, now):
    """Only salience fades. Even a faint memory can still be found by name."""
    age = max(0, now - max(row["stamp"], row["reinforced"])) / DAY
    base = row["importance"] + min(4, row["recalled"] * .7)
    return 15 if row["pinned"] else base * (.2 + .8 * exp(-age / (10 + base**2)))


def moment(row):
    return datetime.fromtimestamp(row["stamp"]).strftime("%Y-%m-%d") if row["stamp"] else "日期未知"


def describe(row):
    title = f'《{row["title"]}》' if row["title"] else ""
    detail = row["detail"]
    when = moment(row) + "，" if row["stamp"] else ""
    if row["kind"] == "together":
        return f"{when}我们一起听过{title}的片段。" + ("" if when else "那次的日期没记下来。")
    if row["kind"] == "music":
        return f"{when}我试听过{title}的片段。"
    if row["kind"] == "skill":
        method = {"taught": "你教过我", "model": "模型给的参考解释是", "paired": "我对照歌词学到"}[row["evidence"]]
        return f"{when}在{title}里，{method}{detail}。"
    if row["kind"] == "outing":
        return f'{when}我在{title}的{EVIDENCE[row["evidence"]]}里记下了「{detail[:90]}」。'
    if row["kind"] == "chat":
        return f"{when}你跟我说过「{detail[:100]}」。" if detail else f"{when}你分享过{title}。"
    return f"{when}我的日常里记着「{detail}」。"


def intent(text):
    if TOGETHER.search(text):
        return "together"
    if LEARNED.search(text):
        return "skill"
    if re.search(r"你.*(?:听过|听了|听的歌|挑过|选过)", text):
        return "music"
    if re.search(r"你.*(?:看过|读过|刷到|逛到|看到过)", text):
        return "outing"
    if re.search(r"你.*(?:休息|陪我)|日常活动", text):
        return "daily"
    return ""


class Memory(Store):
    def important(self, limit=12):
        candidates = self.db.execute("""SELECT * FROM memories
            WHERE pinned OR importance>=7 OR recalled>=2
            ORDER BY pinned DESC,importance DESC,stamp DESC LIMIT 128""")
        now = time.time()
        return sorted(candidates, key=lambda r: strength(r, now), reverse=True)[:limit]

    def search(self, text, *, kind="", days=None, limit=12, exclude="", now=None):
        now = time.time() if now is None else now
        args = []
        filters = []
        if kind:
            filters.append("m.kind=?")
            args.append(kind)
        if exclude:
            filters.append("m.ref!=?")
            args.append(exclude)
        if days:
            filters.append("m.stamp>=? AND m.stamp<?")
            args.extend(datetime.combine(d, datetime.min.time()).timestamp() for d in days)
        where = " AND ".join(filters) or "1"
        if not text.strip():
            return self.db.execute(f"""SELECT m.* FROM memories m WHERE {where}
                ORDER BY m.stamp DESC LIMIT ?""", (*args, limit)).fetchall()
        original = text
        aliases = []
        for name in (NAMED.findall(text) or [text])[:8]:
            aliases.extend(row[0] for row in self.db.execute(
                "SELECT name FROM memory_aliases WHERE alias=? LIMIT 4", (key(name),)))
        if aliases:
            text += " " + " ".join(f"《{name}》" for name in aliases)
        features = vector(text)
        if not features:
            return []
        # Per-term index seeks keep broad queries from scanning the entire diary.
        scores = {}
        matches = {}
        for token in sorted(features, key=features.get, reverse=True)[:32]:
            for ref, weight in self.db.execute(f"""SELECT v.ref,v.weight FROM memory_vectors v
                    JOIN memories m ON m.ref=v.ref WHERE v.term=? AND {where}
                    ORDER BY v.weight DESC LIMIT 96""", (token, *args)):
                scores[ref] = scores.get(ref, 0) + weight * features[token]
                matches.setdefault(ref, set()).add(token)
        quoted = {key(name) for name in NAMED.findall(text)}
        anchors = quoted | {key(original)} if aliases else quoted or {key(text)}
        for anchor in anchors:
            for ref, in self.db.execute(f"""SELECT l.ref FROM memory_links l JOIN memories m ON m.ref=l.ref
                    WHERE l.entity=? AND {where} ORDER BY stamp DESC LIMIT 64""", (anchor, *args)):
                scores[ref] = scores.get(ref, 0) + 1
        ranked = []
        for ref in sorted(scores, key=scores.get, reverse=True)[:128]:
            row = self.get(ref)
            haystack = key(row["title"]) + key(row["detail"])
            exact = any(a and a in haystack for a in anchors)
            matched = matches.get(ref, ())
            if quoted and not exact and scores[ref] < 1:
                continue
            if not exact and scores[ref] < 1 and len(matched) < 2 and not any(
                    t.startswith("c:") or len(t) > 4 for t in matched):
                continue
            score = scores[ref] + .45 * exact + .012 * strength(row, now)
            ranked.append((score, row["stamp"], ref, row))
        return [item[-1] for item in sorted(ranked, reverse=True)[:limit]]

    def taste(self, text):
        """Only the user's own statements can establish a preference."""
        historical = bool(HISTORY.search(text))
        subjects = [key(n) for n in NAMED.findall(text)]
        folded = key(text)
        facts = self.db.execute("""SELECT * FROM memory_preferences WHERE
            (? OR (until IS NULL AND stance!='past')) AND stance!='wish'
            AND (instr(?,subject)>0 OR ?) ORDER BY since DESC LIMIT 16""",
                                (historical, folded, not subjects and bool(re.search("什么|哪些|喜好|口味|偏好", text)))).fetchall()
        selected = [f for f in facts if f["subject"] in folded]
        if not selected and not subjects and re.search(r"什么|哪些|喜好|口味|偏好", text):
            selected = [f for f in facts if f["stance"] != "avoid"]
        if not selected:
            return ""
        if historical:
            selected.sort(key=lambda f: f["stance"] != "past" and f["until"] is None)
        fact = selected[0]
        self.reinforce(fact["ref"])
        result = f'你跟我说过「{fact["clause"]}」。'
        if fact["until"] is not None or fact["stance"] == "past":
            new = self.db.execute("""SELECT clause FROM memory_preferences WHERE subject=? AND
                until IS NULL AND stance!='past' AND since>=?""", (fact["subject"], fact["since"])).fetchone()
            result += f"后来你说「{new[0]}」。" if new else "现在还喜不喜欢，我就不知道啦。"
        return result

    def my_songs(self, text):
        # Do not copy passive media sessions into the long-term graph or use them for invitations.
        if not self.listening or not self.listening.enabled():
            return "你的听歌记忆没开，我没法从里面找歌。"
        when = WHEN.search(text)
        days = date_range(when[0], date.today()) if when else None
        if when and not days:
            return "这个日期我没看懂。"
        if "今天" in text or "最近" in text:
            days = (date.today() - timedelta(days=6 if "最近" in text else 0), date.today() + timedelta(days=1))
        for day in self.listening.days():
            if days and not days[0].isoformat() <= day < days[1].isoformat():
                continue
            titles = [f'《{track["title"][:48]}》' for track in self.listening.songs(day)[:3]]
            if titles:
                return day + " 的听歌记录里有" + "、".join(titles) + "。"
        return "你自己的听歌记录里没找到那天的歌。"

    def answer(self, text, current, explicit=None, *, has_hit=False):
        """Render local memories locally. Private daily events never enter the model prompt."""
        if FORGET.fullmatch(text) and not QUESTION.search(text):
            return "去「鲸鲸的日常 → 长期记忆」选中那一条，点「忘记这条」就好啦。"
        if not (explicit or QUESTION.search(text)):
            return ""
        if not TOGETHER.search(text) and re.search(
                r"(?:我|爸爸)(?:自己|最近|今天|昨天|前天|昨晚|上周|上个月|之前|刚才|都|又|曾经)*听[了过的]*(?:什么|哪[一几]?首|哪些)歌", text):
            return self.my_songs(text)
        if TASTE.search(text) and QUESTION.search(text):
            result = self.taste(text)
            if result:
                return result
        kind = intent(text)
        if kind in {"music", "together", "skill"} and not explicit and re.search("要不要|要不|想不想|能不能|一起听听|可以|明天|下次", text):
            return ""
        if not kind and (not explicit or has_hit or re.match(r"^(我|爸爸)(小时候|记得|以前|曾经)", text)
                         and not QUESTION.search(text)):
            return ""
        if not kind and re.search(r"跟你说|告诉你|发给你|给你发|我说过|我提过|分享过", text):
            kind = "chat"
        when = WHEN.search(NAMED.sub("", text))
        days = date_range(when[0], date.today()) if when else None
        if when and not days:
            return ""
        if "今天" in text or "最近" in text:
            days = (date.today() - timedelta(days=6 if "最近" in text else 0), date.today() + timedelta(days=1))
        if not kind and not (explicit.phrases or days):
            return ""
        if kind and re.search("第一次|首次|头一回", text) and not days and "《" not in text and re.search("什么|哪首|哪句", text):
            first = self.db.execute("SELECT * FROM memories WHERE kind=? ORDER BY stamp, rowid LIMIT 1",
                                    (kind,)).fetchone()
            if first:
                self.reinforce(first["ref"])
                prefix = "最早留下的记录是，" if first["stamp"] else "哪次最早记不清了，"
                return prefix + describe(first)
        query = text
        if explicit and explicit.phrases and not kind and "《" not in text:
            query = " ".join(explicit.phrases)
        if kind and re.search(r"什么|哪些|哪首|哪一首|哪一条|哪部", text) and "《" not in text:
            query = re.sub(r"上次|昨天|前天|最近|之前|我们|你|我|都|还|一起听过|一起听了|什么|哪些|哪首|歌[曲]?|学会了|学了|[呀呢吗？?]", "", text)
            if len(query.strip()) < 2:
                query = ""
        if kind in ("music", "together", "skill") and "《" not in text:
            # A shared verb such as 一起听 is not a match for an unknown song.
            query = WHEN.sub("", text)
            query = re.sub(r"还记得|记得|之前|以前|昨天|今天|上次|那次|最近|我们|咱们|一块|一同|一起|"
                           r"听[了过的]?|放过|陪我|教过|学会了?|学[过的了]|读懂|你|我|那首歌?|这首歌?|"
                           r"哪一首|哪首|什么|哪些|歌曲?|哪句|那句|歌词|的|吗|呀|呢|[。，！？?]", "", query)
            query = query.strip(" 还都了过")
            if len(key(query)) < 2:
                query = ""
        candidates = self.search(query, kind=kind, days=days, exclude=current, limit=4)
        if not candidates:
            return ""
        row = candidates[0]
        if kind in {"music", "together"} and query and not NAMED.search(query):
            if key(query) not in key(row["title"] + row["detail"]):
                return ""
        if kind == "outing" and not explicit:
            return ""  # Preserve the chat's evidence and preference handling.
        if not kind and row["kind"] == "chat" and "《" not in text:
            if not any(t.startswith("c:") for t in vector(query)):
                return ""
        self.reinforce(row["ref"])
        return describe(row)

    def enabled(self):
        return bool(self.db.execute("SELECT proactive FROM memory_settings").fetchone()[0])

    def enable(self, value):
        with self.db:
            self.db.execute("UPDATE memory_settings SET proactive=?", (value,))

    def connection(self, ref):
        """Require an exact entity or a single sourced, explicit bridge. Never promote vector hits."""
        row = self.get(ref)
        if not self.enabled() or not row:
            return
        links = self.db.execute("SELECT entity,name FROM memory_links WHERE ref=?", (ref,)).fetchall()
        for entity, name in links:
            if row["kind"] == "skill" and key(row["title"]) != entity:
                continue
            if self.db.execute("""SELECT 1 FROM memory_preferences WHERE subject=?
                    AND stance='avoid' AND until IS NULL""", (entity,)).fetchone():
                continue
            connections = [(entity, "")]
            if row["kind"] in ("music", "skill"):
                connections.extend(self.db.execute("""SELECT second,ref FROM memory_bridges
                    WHERE first=? LIMIT 8""", (entity,)))
            for target, bridge in connections:
                if bridge and self.db.execute("""SELECT 1 FROM memory_preferences WHERE subject=?
                        AND stance='avoid' AND until IS NULL""", (target,)).fetchone():
                    continue
                # Only a separately opted-in opening message can prompt an unsolicited reminder.
                match = self.db.execute("""SELECT p.name,p.ref FROM memory_preferences p
                    JOIN memories m ON p.ref=m.ref JOIN family_shares s ON m.family=s.id
                    WHERE p.subject=? AND p.stance!='avoid' AND p.until IS NULL AND m.stamp<?
                    AND s.use_for_exploration AND m.ref=('chat:'||s.id||':0')
                    ORDER BY p.since DESC LIMIT 1""", (target, row["stamp"])).fetchone()
                if match:
                    reminder = f'你之前提过「{match["name"][:40]}」。'
                    if bridge:
                        reminder += f'我在《{self.get(bridge)["title"][:30]}》里读到过它和《{name[:40]}》的联系。'
                    return target, match["ref"], reminder
            if row["source"].startswith("qq:"):
                related = self.db.execute("""SELECT * FROM memories WHERE source=? AND kind='together'
                    AND stamp<? ORDER BY stamp DESC LIMIT 1""", (row["source"], row["stamp"])).fetchone()
                if related:
                    return entity, related["ref"], "咱们一起听过这首歌的片段呢。"

    def invitation(self, day, now):
        if not self.enabled() or self.db.execute("SELECT 1 FROM memory_invitations WHERE day=?", (day,)).fetchone():
            return
        for row in self.db.execute("""SELECT * FROM memories WHERE fresh AND stamp BETWEEN ? AND ?
                AND kind IN ('music','skill') ORDER BY stamp DESC LIMIT 12""", (now - DAY, now)):
            link = self.connection(row["ref"])
            if link and not self.db.execute("SELECT 1 FROM memory_invitations WHERE entity=? OR ref=?",
                                            (link[0], row["ref"])).fetchone():
                return row["ref"], link[0], link[1]

    def accept(self, ticket):
        ref, entity, origin = ticket
        link = self.connection(ref)
        if link and link[:2] == (entity, origin):
            self.reinforce(origin)
            row = self.get(ref)
            if row["kind"] == "music":
                return f'爸爸，我听到《{row["title"][:40]}》的一小段，忽然想起你啦！\n{link[2]}'
            return link[2] + "\n" + describe(row)
        return ""

    def study_priority(self, row):
        """Break ties within automatic tasks only. Don't change quotas or permission checks."""
        if not row["automatic"] or not self.enabled():
            return 0
        if row["kind"] == "song" and self.db.execute(
                "SELECT 1 FROM memories WHERE kind='together' AND source=?", ("qq:" + row["source"],)).fetchone():
            return 1
        return 2
