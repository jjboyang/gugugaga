"""Select Dafeiyu's own grounded exploration notes for a chat turn."""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
import re

from pet.family_recall import normalized, plain, related_query


ABOUT_DAFEIYU = re.compile(
    r"(?:你|大肥鱼|鲸鲸)[，, ]*"
    r"(?P<modifiers>(?:自己|最近|今天|昨天|刚刚|平时|现在|平常|更|最|比较|一般|都|以前|之前|又|"
    r"有点|是不是|有没有|有什么|有|在)*)"
    r"(?P<intent>喜欢看|喜欢读|喜欢|偏爱|爱看|爱读|爱逛|发现|看到过|看到|看过|看了|看|读过|读|刷到|刷了|逛到)"
)
QUESTION = re.compile(r"[?？]|(?:吗|么|嘛)[呀啊。！!\s]*$|什么|哪些|哪[个种类部篇]|啥|有没有|有没")
PREFERENCE = {"喜欢看", "喜欢读", "喜欢", "偏爱", "爱看", "爱读", "爱逛"}
VIDEO = r"(?:视频|短片|影片|片子)"
ARTICLE = r"(?:文章|网页|报道|正文)"
BROAD_QUESTION = re.compile(
    rf"(?:过|了)?(?:看|读|刷到)?(?:过|了)?(?:一?些|什么(?:样的)?|哪些|哪[个种类部篇]|啥)?"
    rf"(?:类型|风格|有趣|好玩|有意思|印象深的)?的?(?P<kind>{VIDEO}|{ARTICLE}|东西|内容)?"
    rf"[吗嘛么呀呢啊了？?。！!\s]*"
)
TRAILING_KIND = re.compile(rf"(?:的)?(?P<kind>{VIDEO}|{ARTICLE})[吗嘛么呀呢啊了？?。！!\s]*$")
EVIDENCE_LABELS = {
    "article": "网页正文", "transcript": "字幕或转写", "subtitle": "字幕",
    "audio_transcript": "音频转写", "video_frame": "视频画面",
}


def experience_context(db, message, today):
    """Return at most two recent, distinct sources and a bounded taste summary."""
    message = normalized(plain(message))
    own_question = ABOUT_DAFEIYU.search(message) if QUESTION.search(message) else None
    subject = message[own_question.end():].strip() if own_question else message
    broad = BROAD_QUESTION.fullmatch(subject) if own_question else None
    preference = bool(own_question and own_question["intent"] in PREFERENCE)
    tail = TRAILING_KIND.search(subject) if own_question and not broad else None
    # Bare "你看……怎么样" is often an invitation to give an opinion.
    if own_question and not (broad or tail) and own_question["intent"] in {"看", "读"}:
        own_question = None
        subject = message
    kind = broad["kind"] if broad else tail["kind"] if tail else ""
    is_video = 1 if kind and re.fullmatch(VIDEO, kind) else 0 if kind and re.fullmatch(ARTICLE, kind) else None
    query = related_query(subject[:tail.start()] if tail else subject) if not broad else None
    asks_about_notes = own_question and (broad or tail or not preference and query)
    context = {"question": "preference" if preference else "experience", "episodes": []} if asks_about_notes else {}
    if not broad and query is None:
        return context
    first_day, last_day = today - timedelta(days=59), today
    modifiers = own_question["modifiers"] if own_question else ""
    if not preference:
        if "昨天" in modifiers:
            first_day = last_day = today - timedelta(days=1)
        elif "今天" in modifiers:
            first_day = today

    rows = db.execute("""
        SELECT o.local_day, o.title, o.observation, o.reaction, o.evidence_kind,
               i.liked_detail, i.subject, i.source
        FROM outings o JOIN exploration_impressions i ON i.outing_id=o.id
        WHERE o.state='done' AND o.local_day BETWEEN ? AND ?
        AND length(trim(o.observation)) > 0 AND i.source != ''
        AND o.evidence_kind IN ('article','transcript','subtitle','audio_transcript','video_frame')
        AND (? IS NULL OR i.is_video = ?)
        ORDER BY o.local_day DESC, o.started DESC, o.id DESC LIMIT 360
    """, (first_day.isoformat(), last_day.isoformat(), is_video, is_video))

    matches = []
    for row in rows:
        if broad or any(phrase in normalized(plain(row[field] or "")) for phrase in query.phrases
                        for field in ("title", "subject", "liked_detail", "observation")):
            matches.append(row)
    if not matches:
        return context

    if own_question:
        context["question"] = "preference" if preference else "experience"
    if preference:
        liked = defaultdict(list)
        for row in matches:
            if detail := normalized(plain(row["liked_detail"])):
                liked[detail].append(row)
        if liked:
            # Count each work once. Recent independent encounters weigh more than older ones.
            recent = (today - timedelta(days=13)).isoformat()
            weights = {}
            for detail, group in liked.items():
                # The same source appearing later does not count as a new encounter.
                days = set({row["source"]: row["local_day"] for row in group}.values())
                weights[detail] = (sum(day >= recent for day in days), len(days), group[0]["local_day"])
            best = max(liked, key=weights.__getitem__)
            context["preference"] = {"detail": plain(liked[best][0]["liked_detail"])[:80],
                                     "repeated_across_works_and_days": weights[best][1] >= 2,
                                     "recent_encounter": liked[best][0]["local_day"] >= recent}
            earlier = [detail for detail, weight in weights.items()
                       if detail != best and weight[1] >= 2 and liked[detail][0]["local_day"] < recent]
            if weights[best][0] and earlier:
                previous = max(earlier, key=weights.__getitem__)
                context["previous_preference"] = plain(liked[previous][0]["liked_detail"])[:80]
            matches = [*liked[best], *matches]

    episodes = []
    seen = set()
    for row in matches:
        if row["source"] in seen:
            continue
        seen.add(row["source"])
        episode = {"date": row["local_day"], "title": plain(row["title"] or "")[:80],
                   "evidence": EVIDENCE_LABELS[row["evidence_kind"]], "evidence_kind": row["evidence_kind"],
                   "observation": plain(row["observation"])[:130]}
        for field in ("reaction", "liked_detail"):
            if value := plain(row[field] or "")[:85]:
                episode[field] = value
        episodes.append(episode)
        if len(episodes) == (2 if own_question else 1):
            break
    context["episodes"] = episodes
    return context
