"""Small, reversible behavioral preferences, derived from evidence on different local days."""
from dataclasses import dataclass, field
from datetime import datetime
import time

from pet.growth.aspirations import PLANS, focus


@dataclass
class Habits:
    scores: dict = field(default_factory=dict)
    reasons: list = field(default_factory=list)
    guidance: list = field(default_factory=list)
    quiet: int = 0

    def add(self, activity, amount, why, hint=""):
        self.scores[activity] = min(9, max(-9, self.scores.get(activity, 0) + amount))
        self.reasons.append(why)
        if hint:
            self.guidance.append(hint)


def habits(wishes, now=None):
    options = wishes.options()
    out = Habits()
    if not options["adapt"]:
        return out
    now = time.time() if now is None else now
    since = max(now - 45 * 86400, options["reset"])
    groups = {}

    def observe(kind, stamp):
        day = datetime.fromtimestamp(stamp).date()
        # Multiple actions on one day cannot manufacture an enduring preference.
        weight = 1 if now - stamp <= 14 * 86400 else .45
        observed = groups.setdefault(kind, {})
        observed[day] = max(observed.get(day, 0), weight)

    for row in wishes.db.execute("""SELECT kind, stamp FROM memories WHERE stamp>? AND stamp<=?
            AND (kind='together' OR (kind='music' AND evidence='picked') OR kind='skill')""", (since, now)):
        observe(*row)
    for stamp, verdict, feedback in wishes.db.execute("""SELECT stamp,verdict,feedback FROM wish_practice
            WHERE stamp>? AND stamp<=?""", (since, now)):
        if verdict == "pass":
            observe("skill", stamp)
        if feedback == "like":
            observe("encouraged", stamp)
        if feedback == "redo":
            observe("reflect", stamp)
    for stamp, in wishes.db.execute("""SELECT recorded_at FROM exploration_sharing_feedback
            WHERE outing_id IS NOT NULL AND id>COALESCE((SELECT MAX(id) FROM exploration_sharing_feedback
            WHERE outing_id IS NULL), 0) AND recorded_at>? AND recorded_at<=?""", (since, now)):
        observe("defer", stamp)

    def value(kind):
        days = groups.get(kind, {})
        return min(8, sum(days.values()) * 2) if len(days) >= 2 else 0

    if n := value("skill"):
        out.add("explore", n, "好几天都学到了东西，我更愿意出去找新做法了。",
                "遇到值得琢磨的问题时，可以先说自己准备怎么验证。")
    if n := value("music"):
        out.add("music", n, "好几天都自己去挑歌，闲下来时更想听一小段。")
    if n := value("together"):
        out.add("company", n, "常常一起听歌，我更想在你身边待一会儿。",
                "聊到共同经历时，重视一起度过的时间，别虚构细节。")
    if n := value("encouraged"):
        out.add("share", n, "你肯定过我几次，我更愿意给你看自己的作品了。")
    if n := value("reflect"):
        out.quiet += int(30 * n)
        out.add("share", -n, "收到过几次修改意见，我会晚点再来分享。",
                "评价自己的作品时，具体指出还没验证的地方。")
    if n := value("defer"):
        out.quiet += int(60 * n)
        out.add("share", -n, "你几次让我晚点再来，我会多等一会儿。",
                "对方忙的时候说短一点，先不追问。")
    # Track a wish independently of skill mastery. One adjustment per activity,
    # with no raw wish, memory excerpt, title or feedback text in the chat context.
    latest = {}
    for row in wishes.db.execute("""SELECT w.id,w.kind,w.name,p.stamp,p.feedback AS response
            FROM wish_moments p JOIN wishes w ON w.id=p.wish
            WHERE w.state IN ('growing','adjusted') AND NOT w.paused AND p.stamp>? AND p.stamp<=?
            ORDER BY p.stamp DESC""", (since, now)):
        observe(row["id"], row["stamp"])
        latest.setdefault(row["id"], row)
    applied = set()
    for row in latest.values():
        track = focus(row["kind"], row["name"])
        _, _, activity, hint = PLANS[track]
        if activity in applied:
            continue
        if row["response"] == "change":
            if activity == "company":
                out.quiet += 120
            out.add(activity, -2, "你想让我换个做法，我先慢一点。", "尊重对方的节奏，不反复追问。")
        elif n := value(row["id"]):
            reason = {"music": "我想多挑几首歌，听听自己到底喜欢什么。",
                      "company": "我想多留一点时间，安静地陪陪你。",
                      "explore": "这几天有了新线索，我想再多看几个例子。"}[activity]
            out.add(activity, min(4, n / 2) + (row["response"] == "like"), reason, hint)
        else:
            continue
        applied.add(activity)
    return out
