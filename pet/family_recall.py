"""Find earlier family conversations using the words the user remembers."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
import re
import unicodedata


PAST = r"(?:之前|以前|先前|早先|从前|当时|上次|上回|那次|那天|昨晚|昨天|前天|(?:上|这|本)(?:周|星期|个?月))"
TOLD = r"(?:说过|说的|聊过|聊到|聊的|提过|提到过?|讲过|发过|发的|发给你|给你发|分享过|分享的|分享给你|给你看)"
TOLD_AFTER_DATE = re.compile(rf".{{0,16}}{TOLD}")
IMPRESSION = r"(?:有没有印象|还有印象|有印象[吗么不]|有印象$)"
RECALL = re.compile(
    rf"记得|{IMPRESSION}|回忆(?:一下)?|想起|{PAST}[^，,。！？!?；;\n]{{0,16}}{TOLD}|"
    rf"{PAST}\s*(?:的\s*)?(?:那(?:个|段|首|部|条|张|件)|咱们聊|我们聊)|"
    rf"(?:跟你|和你|给你|咱们|我们)\s*{TOLD}|(?:翻|找)(?:一下|一翻|一找)?\s*{PAST}"
)
REMINDER = re.compile(r"^(?:(?:你|可要|要)\s*)?记得\s*(?:明天|后天|今晚|待会儿?|等会儿?|下次|以后|"
                      r"(?:要|帮我)?\s*(?:提醒|别忘|记下来|告诉我|给我发|来叫我))")
CLAUSE = re.compile(r"[，,。！？!?；;\n]+")
LINK = re.compile(r"https?://[^\s<>「」『』【】。，“”！、；]+", re.IGNORECASE)
WORDS = re.compile(r"[\u3400-\u9fff]+|[^\W_\u3400-\u9fff]+", re.UNICODE)
QUOTED = re.compile(r"《([^》]+)》|「([^」]+)」|“([^”]+)”")
WHEN = re.compile(r"(?<!\d)(?:\d{4}-\d{1,2}-\d{1,2}|(?:\d{4}年)?\d{1,2}月\d{1,2}[日号])|昨晚|昨天|前天|(?:上|这|本)(?:周|星期|个?月)")
MEDIA = re.compile(r"(?P<video>视频|短片|影片)|(?P<music>歌曲|音乐(?!节|会)|单曲|[那这]首歌?|发的歌)")
FILLER = re.compile(
    rf"{PAST}|{TOLD}|{IMPRESSION}|还记得|记不记得|记得|回忆(?:一下)?|想起|跟你|和你|给你|咱们|我们|"
    r"我说过?|我发过?|我分享过?|我提过?|我喜欢|我提到|我讲过?|我聊过?|你帮我|帮我|"
    r"那(?:一)?[个段首部条张件只]|这(?:一)?[个段首部条张件只]|关于|是不是|有没有|什么|喜欢|对了|吗|呀|呢|么"
)
EDGE_WORDS = " 你我他她它的了也还嘛吧有是说叫"


@dataclass(frozen=True)
class RecallQuery:
    phrases: tuple[str, ...]
    kind: str = ""
    days: tuple[date, date] | None = None


def plain(text):
    return " ".join(LINK.sub(" ", text).split())


def normalized(text):
    return unicodedata.normalize("NFKC", text).casefold()


def terms(text):
    for word in WORDS.findall(normalized(text)):
        if "\u3400" <= word[0] <= "\u9fff":
            yield from (word[i:i + 2] for i in range(len(word) - 1))
        elif len(word) > 1:
            yield word


def date_range(value, today):
    if value in {"前天", "昨天", "昨晚"}:
        start = today - timedelta(days=2 if value == "前天" else 1)
        return start, start + timedelta(days=1)
    if value.endswith(("周", "星期")):
        monday = today - timedelta(days=today.weekday())
        return (monday - timedelta(days=7), monday) if value.startswith("上") else (monday, monday + timedelta(days=7))
    if value.endswith("月"):
        first = today.replace(day=1)
        if value.startswith("上"):
            return (first - timedelta(days=1)).replace(day=1), first
        return first, (first + timedelta(days=32)).replace(day=1)
    try:
        parts = [int(part) for part in re.findall(r"\d+", value)]
        day = date(*parts) if len(parts) == 3 else date(today.year, *parts)
        return day, day + timedelta(days=1)
    except (OverflowError, ValueError):
        return None


def recall_query(message, *, today=None):
    message = normalized(plain(message))
    clauses = [clause.strip() for clause in CLAUSE.split(message) if clause.strip()]
    for i, clause in enumerate(clauses):
        unquoted = QUOTED.sub(" ", clause)
        when = WHEN.search(unquoted)
        if REMINDER.match(unquoted) or not (RECALL.search(unquoted) or when and TOLD_AFTER_DATE.match(unquoted, when.end())):
            continue
        # Let a cue stand alone before a comma, as in "你还记得吗，之前那个海鸥视频".
        detail = clause
        remainder = FILLER.sub(" ", clause).strip(EDGE_WORDS)
        if not remainder and i + 1 < len(clauses):
            detail += " " + clauses[i + 1]
        names = [next(group for group in match.groups() if group) for match in QUOTED.finditer(detail)]
        unquoted = QUOTED.sub(" ", detail)
        when = WHEN.search(unquoted)
        media = MEDIA.search(unquoted)
        keywords = FILLER.sub(" ", MEDIA.sub(" ", WHEN.sub(" ", unquoted)))
        words = [word for part in keywords.split() for word in WORDS.findall(part.strip(EDGE_WORDS))]
        phrases = tuple(dict.fromkeys(word for word in (*names, *words) if len(word) >= 2))
        return RecallQuery(phrases, media.lastgroup if media else "", date_range(when[0], today or date.today()) if when else None)
    return None


def excerpt(text, words, limit=150):
    text = plain(text)
    if len(text) <= limit:
        return text
    folded = normalized(text)
    offset = next((offset for word in words if (offset := folded.find(word)) >= 0), 0)
    start = max(0, offset - limit // 3)
    return ("…" if start else "") + text[start:start + limit] + ("…" if start + limit < len(text) else "")


class FamilyRecall:
    def __init__(self, db):
        self.db = db
        db.executescript("""
            CREATE TABLE IF NOT EXISTS family_recall_terms (
                share_id INTEGER NOT NULL, position INTEGER NOT NULL, term TEXT NOT NULL,
                PRIMARY KEY (share_id, position, term)
            ) WITHOUT ROWID;
            CREATE INDEX IF NOT EXISTS family_recall_by_term ON family_recall_terms(term);
            CREATE INDEX IF NOT EXISTS family_shares_by_created ON family_shares(created);
            CREATE TABLE IF NOT EXISTS family_recall_progress (
                id INTEGER PRIMARY KEY CHECK (id = 1), done_through INTEGER NOT NULL, legacy_last INTEGER NOT NULL
            );
            INSERT OR IGNORE INTO family_recall_progress SELECT 1, 0, COALESCE(MAX(id), 0) FROM family_shares;
        """)

    def _index(self, share_id, position, user_text, *sources):
        if user_text and recall_query(user_text) is None:
            sources += (user_text,)
        tokens = {token for source in sources for token in terms(plain(source))}
        self.db.executemany("INSERT OR IGNORE INTO family_recall_terms VALUES (?,?,?)",
                            ((share_id, position, token) for token in tokens))

    def index_turn(self, share_id, position, text):
        self._index(share_id, position, text)

    def index_share(self, share_id, *, replace=False):
        row = self.db.execute("""
            SELECT id, kind, text, note, title, artist, evidence FROM family_shares WHERE id=?
        """, (share_id,)).fetchone()
        if replace:
            self.db.execute("DELETE FROM family_recall_terms WHERE share_id=? AND position=0", (share_id,))
        self._index_share(row)

    def _index_share(self, row):
        message = row["text"] if row["kind"] == "text" else row["note"]
        self._index(row["id"], 0, message, row["title"], row["artist"], row["evidence"])

    def backfill(self, limit=100):
        """Index one batch of records from before the upgrade, with a resumable cursor."""
        done, last = self.db.execute("SELECT done_through, legacy_last FROM family_recall_progress").fetchone()
        if done >= last:
            return True
        with self.db:
            rows = self.db.execute("""
                SELECT id, kind, text, note, title, artist, evidence FROM family_shares
                WHERE id>? AND id<=? ORDER BY id LIMIT ?
            """, (done, last, limit)).fetchall()
            through = last if len(rows) < limit else rows[-1]["id"]
            for row in rows:
                self._index_share(row)
            turns = self.db.execute("""
                SELECT share_id, position, text FROM family_chat_turns
                WHERE share_id>? AND share_id<=? AND position>0 ORDER BY share_id, position
            """, (done, through))
            for share_id, position, text in turns:
                self.index_turn(share_id, position, text)
            self.db.execute("UPDATE family_recall_progress SET done_through=MAX(done_through,?)", (through,))
        return through == last

    def search(self, query, current_id):
        keywords = tuple(dict.fromkeys(token for phrase in query.phrases for token in terms(phrase)))[:32]
        filters = ["s.id<>?"]
        params = [current_id]
        if query.kind:
            filters.append("s.kind=?")
            params.append(query.kind)
        if query.days:
            created = "COALESCE(t.created, s.created)" if keywords else "s.created"
            filters.append(f"{created}>=? AND {created}<?")
            params.extend(datetime.combine(day, time.min).timestamp() for day in query.days)
        where = " AND ".join(filters)
        if keywords:
            placeholders = ",".join("?" for _ in keywords)
            rows = self.db.execute(f"""
                SELECT s.id, s.kind, s.title, s.artist, s.evidence, s.created,
                       t.created AS turn_created, p.position,
                       CASE WHEN p.position>0 THEN t.text WHEN s.kind='text' THEN s.text ELSE s.note END AS message,
                       COUNT(*) AS matches
                FROM family_recall_terms p JOIN family_shares s ON s.id=p.share_id
                LEFT JOIN family_chat_turns t ON p.position>0 AND t.share_id=p.share_id AND t.position=p.position
                WHERE p.term IN ({placeholders}) AND {where}
                GROUP BY p.share_id, p.position
                ORDER BY matches DESC, s.created DESC, p.position DESC LIMIT 64
            """, (*keywords, *params))
        elif query.days:
            rows = self.db.execute(f"""
                SELECT s.id, s.kind, s.title, s.artist, s.evidence, s.created, NULL AS turn_created, 0 AS position,
                       CASE WHEN s.kind='text' THEN s.text ELSE s.note END AS message, 0 AS matches
                FROM family_shares s WHERE {where}
                AND EXISTS (SELECT 1 FROM family_recall_terms p WHERE p.share_id=s.id AND p.position=0)
                ORDER BY s.created DESC, s.id DESC LIMIT 3
            """, params)
        else:
            return []

        ranked = []
        for row in rows:
            message = row["message"] if recall_query(row["message"]) is None else ""
            subtitle = row["evidence"] if row["position"] == 0 else ""
            fields = (row["title"], row["artist"], message, subtitle)
            folded = tuple(normalized(plain(field)) for field in fields)
            exact = [phrase for phrase in query.phrases if any(phrase in field for field in folded)]
            if keywords and not exact and row["matches"] < max(2, (len(keywords) + 2) // 3):
                continue
            # Past questions may be stored alongside the material they were about.
            # A question alone is not evidence of an earlier share.
            if not any(fields):
                continue
            stamp = row["turn_created"] if row["turn_created"] is not None else row["created"]
            date_key = "thread_date" if row["position"] and row["turn_created"] is None else "date"
            memory = {"kind": row["kind"], date_key: datetime.fromtimestamp(stamp).date().isoformat()}
            wanted = (*exact, *keywords)
            for name, source in zip(("title", "artist", "user_message", "subtitle"), fields):
                if value := excerpt(source, wanted):
                    memory[name] = value
            title_match = sum(phrase == field for phrase in exact for field in folded[:2])
            score = (title_match, sum(len(phrase) for phrase in exact), row["matches"], stamp)
            ranked.append((score, row["id"], memory))

        hits = {}
        for _, share_id, memory in sorted(ranked, key=lambda hit: hit[0], reverse=True):
            hits.setdefault(share_id, memory)
            if len(hits) == 3:
                break
        return list(hits.values())
