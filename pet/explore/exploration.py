"""Local diary, connection preferences, and the fish's choice of what to explore."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from ipaddress import ip_address
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit

from pet.explore.exploration_growth import ExplorationGrowth, curiosity_key, goal_key
from pet.explore.exploration_methods import MethodNotebook, ShareNeed
from pet.family.family_experience import experience_context
from pet.family.family_share_memory import FamilyShares
from pet.growth.wishes import Wishes


OPENAI_ENDPOINT = "https://api.openai.com/v1/responses"
DIFY_ENDPOINT = "https://api.dify.ai/v1/chat-messages"
DEEPSEEK_SEARCH_ENDPOINT = "https://api.deepseek.com/v1/tools/search"
DEEPSEEK_MODEL = "deepseek-flash"
BILIBILI_DOMAIN = "bilibili.com"
DOMAIN_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
BILIBILI_PATH = re.compile(r"/video/(?:BV[0-9A-Za-z]+|av[0-9]+)/?")
YOUTUBE_ID = re.compile(r"[A-Za-z0-9_-]{11}")
TOPICS = (
    "海鸥在海边是怎么找吃的", "水獭在水里做什么", "雨天的老街长什么样",
    "周末出门能在早市吃到什么", "街边小吃摊怎么做招牌菜", "散步时会遇见哪些有意思的小事",
    "鸟是怎么选地方筑窝的", "窗边的光怎样影响照片", "潮水退下去能看到什么",
)
PENDING_OUTING_SECONDS = 260
MAX_DAILY_EXPLORATIONS = 30
DAILY_LIMIT_REACHED = "今天的探索次数用完啦。"
AFTERNOON_START = 12
AFTERNOON_SECOND_RELEASE = 15
AFTERNOON_END = 18
FIRST_AFTERNOON_RESERVATION = 4
MAX_AFTERNOON_RESERVATION = 10
AFTERNOON_ADJUSTMENT = 2
LOW_USE_AFTERNOONS = 3
QUESTION_LIMIT = 80


class ExplorationQuotaWait(ValueError):
    def __init__(self, message, retry_at: datetime, cause="quota_reserved"):
        super().__init__(message)
        self.retry_at = retry_at
        self.cause = cause


def read_url(value):
    if (not isinstance(value, str) or len(value) > 2048 or "\\" in value
            or any(c.isspace() or ord(c) < 32 for c in value)):
        return None
    try:
        parts = urlsplit(value)
        if not parts.hostname or "%" in parts.hostname or parts.username is not None:
            return None
        # Accessing port also rejects malformed or out-of-range ports.
        return parts if parts.port is None or 1 <= parts.port <= 65535 else None
    except ValueError:
        return None


def public_url(value):
    parts = read_url(value)
    if not parts or parts.scheme not in {"http", "https"}:
        return False
    host = parts.hostname.rstrip(".")
    try:
        return ip_address(host).is_global
    except ValueError:
        return "." in host and not host.endswith((".localhost", ".local", ".internal"))


def website_domain(value):
    """Normalize a website address, retaining distinct non-www subdomains."""
    if not isinstance(value, str):
        return None
    address = value.strip()
    if "://" not in address:
        address = "https://" + address
    parts = read_url(address)
    if not parts or parts.scheme not in {"http", "https"} or parts.port not in (None, 80, 443):
        return None
    try:
        host = parts.hostname.rstrip(".").encode("idna").decode("ascii").removeprefix("www.")
    except UnicodeError:
        return None
    labels = host.split(".")
    if (len(labels) < 2 or len(host) > 120 or not labels[-1][0:1].isalpha()
            or labels[-1] in {"localhost", "local", "internal", "lan", "onion", "test", "invalid"}
            or not all(DOMAIN_LABEL.fullmatch(label) for label in labels)):
        return None
    return host


def video_page(url):
    """Return the extractor and canonical video page. Preserve a Bilibili part number."""
    parts = read_url(url)
    if not parts or parts.scheme != "https" or parts.port not in (None, 443):
        return None
    query = parse_qs(parts.query)
    if parts.hostname in {"bilibili.com", "www.bilibili.com"} and BILIBILI_PATH.fullmatch(parts.path):
        part = query.get("p", [""])[0]
        query = {"p": part} if re.fullmatch(r"[1-9]\d{0,5}", part) and part != "1" else {}
        path = parts.path.rstrip("/") + "/"
        return "BiliBili", urlunsplit(("https", "www.bilibili.com", path, urlencode(query), ""))
    if parts.hostname in {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"}:
        if parts.hostname == "youtu.be":
            video_id = parts.path.strip("/")
        elif parts.path == "/watch":
            video_id = query.get("v", [""])[0]
        elif parts.path.startswith("/shorts/"):
            video_id = parts.path.removeprefix("/shorts/").strip("/")
        else:
            return None
        if YOUTUBE_ID.fullmatch(video_id):
            return "youtube", "https://www.youtube.com/watch?" + urlencode({"v": video_id})
    return None


def site_address(address):
    """Short links refer to a video, never a separate site to explore."""
    if not isinstance(address, str):
        return None, ""
    address = address.strip()
    domain = website_domain(address)
    if domain not in {"youtu.be", "youtube.com", "m.youtube.com"}:
        return domain, address
    url = address if "://" in address else "https://" + address
    parts = read_url(url)
    if parts.hostname.startswith("www.") and domain == "youtu.be":
        parts = parts._replace(netloc=domain)
    video = video_page(parts._replace(scheme="https").geturl())
    if video:
        return "youtube.com", video[1]
    if domain == "youtu.be":
        return ("youtube.com", "youtube.com") if parts.path in {"", "/"} else (None, "")
    return domain, address


def exploration_source(url):
    video = video_page(url)
    return video[1] if video else url.partition("#")[0]


def project_source(url):
    parts = urlsplit(url)
    query = sorted((key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
                   if not key.lower().startswith("utm_") and key.lower() not in {"spm_id_from", "fbclid", "gclid"})
    return parts._replace(scheme="", netloc=parts.netloc.lower().removeprefix("www."),
                          query=urlencode(query), fragment="").geturl()


def within_website(host, domain):
    return host == domain or host.endswith("." + domain)


@dataclass(frozen=True)
class ExplorationWebsite:
    domain: str
    kind: str = "preset"
    link_url: str = ""
    source_url: str = ""
    topic: str = ""
    last_visited: float = 0.0


def choose_website(sites, now):
    if not sites:
        return None
    presets = [site for site in sites if site.kind == "preset"]
    learned = [site for site in sites if site.kind == "learned"]
    due = [site for site in learned if site.last_visited <= now - 24 * 3600]
    if due and (not presets or max(sites, key=lambda site: site.last_visited).kind == "preset"):
        return min(due, key=lambda site: site.last_visited)
    return min(presets or learned, key=lambda site: site.last_visited)


@dataclass(frozen=True)
class AgentConnection:
    id: str
    name: str
    provider: str
    endpoint: str
    model: str
    capability: str
    enabled: bool
    background: bool
    has_key: bool

    def validate(self):
        if not self.name.strip() or (self.provider != "dify" and not self.model.strip()):
            raise ValueError("请填写名称和模型或 Agent 标识。")
        if self.capability not in {"web", "video"}:
            raise ValueError("请选择探索能力。")
        if self.provider == "openai":
            if self.endpoint != OPENAI_ENDPOINT or not self.has_key or self.capability != "web":
                raise ValueError("OpenAI 网页探索需要 API Key。")
        elif self.provider == "deepseek":
            if (self.endpoint, self.capability, self.model) != (DEEPSEEK_SEARCH_ENDPOINT, "video", DEEPSEEK_MODEL):
                raise ValueError("DeepSeek 网站探索使用内置的搜索配置。")
            if not self.has_key:
                raise ValueError("请填写 DeepSeek API Key。")
        elif self.provider in {"dify", "http"}:
            parts = read_url(self.endpoint)
            local_without_key = (self.provider == "http" and parts and parts.scheme == "http" and not self.has_key
                                 and parts.hostname in {"127.0.0.1", "::1", "localhost"})
            if not parts or parts.query or parts.fragment or (parts.scheme != "https" and not local_without_key):
                raise ValueError("请填写 HTTPS 地址。无密钥的本机连接可使用 HTTP。")
            if self.provider == "dify" and (not self.has_key or not parts.path.rstrip("/").endswith("/chat-messages")):
                raise ValueError("Dify 需要应用 API Key 和以 /chat-messages 结尾的地址。")
        else:
            raise ValueError("请选用支持的连接类型。")


@dataclass(frozen=True)
class ExplorationPicture:
    url: str
    kind: str
    reason: str
    jpeg: bytes


@dataclass(frozen=True)
class VideoMoment:
    start_ms: int | None = None
    end_ms: int | None = None
    picture_ms: int | None = None


@dataclass(frozen=True)
class Discovery:
    title: str
    url: str
    evidence_kind: str
    observation: str
    reaction: str
    next_topic: str = ""
    picture: ExplorationPicture | None = None
    video: VideoMoment | None = None
    liked_detail: str = ""
    subject: str = ""
    followup_answer: str = ""
    share_need: ShareNeed | None = None
    skill_wish: str = ""
    draft: str = ""


@dataclass(frozen=True)
class Activity:
    topic: str
    capability: str
    interest: str
    previous_url: str = ""
    previous_reaction: str = ""
    familiar_details: tuple[str, ...] = ()
    from_memory: bool = False
    question_id: int | None = None
    question: str = ""
    previous_observation: str = ""
    goal_id: int | None = None
    avoid_url: str = ""
    retry_url: str = ""
    wish_id: int | None = None
    wish_revision: int = 0
    exercise: str = ""


@dataclass(frozen=True)
class ExplorationSettings:
    automatic: bool = False
    daily_limit: int = 3
    invite_to_share: bool = True
    transcribe_public_video: bool = False
    browser: bool = False


def choose_activity(history, capabilities, rng, *, music=(), videos=(), tastes=(), shares=(), known_questions=()):
    """Revisit saved threads, with room for interests independent of the user."""
    if not capabilities:
        return None

    # Weights decide where to look. Only a reaction to evidence can form her taste.
    if music or videos or tastes or shares:
        pools = {"music": music, "video": videos, "taste": tastes}
        odds = {"explore": 3}
        if music:
            odds["music"] = 2
        if videos:
            odds["video"] = 2
        if tastes:
            strongest = max(weight for _, weight in tastes)
            odds["taste"] = min(6, 2 + strongest)
        if shares:
            pools["share"] = [(topic, weight) for topic, _, weight in shares]
            odds["share"] = 4
        group = rng.choices(list(odds), list(odds.values()), k=1)[0]
        if group != "explore":
            options = pools[group]
            recent_topics = {row["interest"] for row in history[:3]}
            pool = [(topic, weight) for topic, weight in options if topic not in recent_topics] or options
            topics, weights = zip(*pool)
            subject = rng.choices(topics, weights, k=1)[0]
            kind = next(kind for topic, kind, _ in shares if topic == subject) if group == "share" else group
            if kind == "music":
                topic = f"{subject} " + rng.choice(("现场演出", "创作故事", "翻唱"))
            elif kind == "video":
                topic = f"{subject} 相关视频"
            else:
                topic = f"{subject} " + rng.choice(("其他例子", "相关故事", "不同场景"))
            capability = "video" if kind == "video" and "video" in capabilities else rng.choice(capabilities)
            return Activity(topic, capability, subject, from_memory=True)

    recent_topics = {entry["topic"] for entry in history[:5]}
    recent_interests = {entry["interest"] for entry in history[:5]}
    new_topics = [topic for topic in TOPICS if topic not in recent_interests] or list(TOPICS)
    # Threads left open on separate visits make the fish more likely to return to them.
    followups = [entry for entry in history if entry["next_topic"]
                 and entry["next_topic"] not in recent_topics
                 and goal_key(entry["next_topic"]) not in known_questions]
    if followups and (len(history) == 1 or rng.random() < 0.7):
        visits = defaultdict(set)
        for item in history:
            if item["next_topic"]:
                visits[item["interest"]].add(item["local_day"])
        weights = [1 + len(visits[item["interest"]]) for item in followups]
        entry = rng.choices(followups, weights, k=1)[0]
        capability = entry["capability"] if entry["capability"] in capabilities else rng.choice(capabilities)
        return Activity(entry["next_topic"], capability, entry["interest"], entry["url"], entry["reaction"])
    topic = rng.choice(new_topics)
    return Activity(topic, rng.choice(capabilities), topic)


class ExplorationDiary:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=0.15)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    automatic INTEGER NOT NULL, daily_limit INTEGER NOT NULL,
                    share_after_work INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS agents (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, provider TEXT NOT NULL,
                    endpoint TEXT NOT NULL, model TEXT NOT NULL, capability TEXT NOT NULL,
                    enabled INTEGER NOT NULL, background INTEGER NOT NULL, has_key INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS outings (
                    id INTEGER PRIMARY KEY, local_day TEXT NOT NULL, started REAL NOT NULL,
                    agent_name TEXT NOT NULL, topic TEXT NOT NULL, capability TEXT NOT NULL, interest TEXT NOT NULL,
                    state TEXT NOT NULL, title TEXT, url TEXT, evidence_kind TEXT,
                    observation TEXT, reaction TEXT, next_topic TEXT, shared INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS outings_by_day ON outings(local_day);
                CREATE TABLE IF NOT EXISTS exploration_afternoons (
                    local_day TEXT PRIMARY KEY, target INTEGER NOT NULL, low_use_days INTEGER NOT NULL,
                    reserved INTEGER NOT NULL, outings INTEGER NOT NULL, blocked INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS exploration_impressions (
                    outing_id INTEGER PRIMARY KEY REFERENCES outings(id),
                    source TEXT NOT NULL, liked_detail TEXT NOT NULL, is_video INTEGER NOT NULL, subject TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS video_diary_reads (
                    outing_id INTEGER NOT NULL REFERENCES outings(id), day TEXT NOT NULL,
                    visits INTEGER NOT NULL, seconds REAL NOT NULL, last_read REAL NOT NULL,
                    PRIMARY KEY (day, outing_id)
                );
                CREATE TABLE IF NOT EXISTS exploration_pictures (
                    outing_id INTEGER PRIMARY KEY REFERENCES outings (id) ON DELETE CASCADE,
                    url TEXT NOT NULL, kind TEXT NOT NULL, reason TEXT NOT NULL, jpeg BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS exploration_video_moments (
                    outing_id INTEGER PRIMARY KEY REFERENCES outings (id) ON DELETE CASCADE,
                    start_ms INTEGER, end_ms INTEGER, picture_ms INTEGER
                );
                CREATE TABLE IF NOT EXISTS exploration_websites (
                    domain TEXT PRIMARY KEY, kind TEXT NOT NULL,
                    link_url TEXT NOT NULL DEFAULT '', source_url TEXT NOT NULL DEFAULT '',
                    topic TEXT NOT NULL DEFAULT '', last_visited REAL NOT NULL DEFAULT 0
                );
                INSERT OR IGNORE INTO exploration_websites (domain, kind) VALUES ('bilibili.com', 'preset');
                CREATE TABLE IF NOT EXISTS exploration_site_failures (
                    domain TEXT PRIMARY KEY, failures INTEGER NOT NULL, retry_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS exploration_invitations (
                    local_day TEXT PRIMARY KEY, attempts INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS shared_questions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, source_id INTEGER NOT NULL REFERENCES outings(id),
                    question TEXT NOT NULL, last_attempt INTEGER REFERENCES outings(id),
                    answer_id INTEGER UNIQUE REFERENCES outings(id), answer TEXT
                );
                CREATE UNIQUE INDEX IF NOT EXISTS one_open_question ON shared_questions((1)) WHERE answer_id IS NULL;
            """)
            self._upgrade_daily_limit()
            self._migrate_short_links()
            self.growth = ExplorationGrowth(self.db)
            self.methods = MethodNotebook(self.db)
            self.family_shares = FamilyShares(self.db)
            self.archive = self.family_shares.archive
            self.wishes = Wishes(self.db, self.archive)
        except sqlite3.Error:
            self.db.close()
            raise

    def _upgrade_daily_limit(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("PRAGMA user_version").fetchone()[0] >= 1:
                return
            self.db.execute("UPDATE settings SET daily_limit = ? WHERE daily_limit = 20",
                            (MAX_DAILY_EXPLORATIONS,))
            self.db.execute("PRAGMA user_version = 1")

    def close(self):
        self.db.close()

    def settings(self):
        # Keep the existing column so the user's sharing preference survives an upgrade.
        row = self.db.execute("SELECT automatic, daily_limit, share_after_work FROM settings").fetchone()
        return (ExplorationSettings(bool(row[0]), row[1], bool(row[2]), self.growth.transcription_allowed(),
                                    self.growth.allowed("private_browser"))
                if row else ExplorationSettings())

    def save_settings(self, settings):
        if not 1 <= settings.daily_limit <= MAX_DAILY_EXPLORATIONS:
            raise ValueError(f"每日探索上限需要在 1 到 {MAX_DAILY_EXPLORATIONS} 轮之间。")
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO settings VALUES (1, ?, ?, ?)",
                            (settings.automatic, settings.daily_limit, settings.invite_to_share))
            self.growth.set_transcription_allowed(settings.transcribe_public_video)
            self.growth.set_allowed("private_browser", settings.browser)

    def connections(self):
        return [AgentConnection(**dict(row)) for row in self.db.execute("SELECT * FROM agents ORDER BY rowid")]

    def save_connection(self, connection):
        connection.validate()
        with self.db:
            self.db.execute("""
                INSERT INTO agents VALUES (:id, :name, :provider, :endpoint, :model,
                                           :capability, :enabled, :background, :has_key)
                ON CONFLICT (id) DO UPDATE SET name = excluded.name, provider = excluded.provider,
                    endpoint = excluded.endpoint, model = excluded.model, capability = excluded.capability,
                    enabled = excluded.enabled, background = excluded.background, has_key = excluded.has_key
                """, vars(connection))

    def remove_connection(self, connection_id):
        with self.db:
            self.db.execute("DELETE FROM agents WHERE id = ?", (connection_id,))

    def _migrate_short_links(self):
        # Keep previous diary entries and respect an explicitly removed destination.
        with self.db:
            old = self.db.execute("SELECT * FROM exploration_websites WHERE domain='youtu.be'").fetchone()
            if old is None or old["kind"] == "removed":
                return
            _, url = site_address(old["link_url"] or "youtu.be")
            if video_page(url) or old["kind"] == "preset":
                self.db.execute("""
                    INSERT OR IGNORE INTO exploration_websites VALUES ('youtube.com', ?, ?, ?, ?, ?)
                """, (old["kind"], url if video_page(url) else "", old["source_url"], old["topic"], old["last_visited"]))
            self.db.execute("UPDATE exploration_websites SET kind='removed' WHERE domain='youtu.be'")

    def site_delays(self, now):
        return {row["domain"]: (row["failures"], row["retry_at"]) for row in self.db.execute(
            "SELECT * FROM exploration_site_failures WHERE retry_at>?", (now,)
        )}

    def available_websites(self, now):
        sites = self.websites()
        delays = self.site_delays(now)
        ready = [site for site in sites if site.domain not in delays]
        if ready:
            return ready
        retry = [site for site in sites if delays[site.domain][0] == 1]
        if sites and not retry:
            until = datetime.fromtimestamp(min(delays[site.domain][1] for site in sites))
            raise ExplorationQuotaWait(f"这些网站连续访问失败，{until:%H:%M} 后再试，不扣本轮次数。",
                                       until, "site_cooldown")
        return retry

    def record_site_access(self, domain, success, now):
        with self.db:
            if success:
                self.db.execute("DELETE FROM exploration_site_failures WHERE domain=?", (domain,))
                return 0
            row = self.db.execute("SELECT failures FROM exploration_site_failures WHERE domain=?", (domain,)).fetchone()
            count = min(2, row[0] + 1) if row else 1
            minutes = 30 if count == 1 else 60
            self.db.execute("INSERT OR REPLACE INTO exploration_site_failures VALUES (?, ?, ?)",
                            (domain, count, now + minutes * 60))
            return minutes

    def websites(self):
        return [ExplorationWebsite(**dict(row)) for row in self.db.execute(
            "SELECT * FROM exploration_websites WHERE kind != 'removed' ORDER BY rowid"
        )]

    def known_website_domains(self):
        return [row[0] for row in self.db.execute("SELECT domain FROM exploration_websites")]

    def add_website(self, address):
        domain, address = site_address(address)
        if not domain:
            raise ValueError("请输入公开网站的网址或域名。")
        link_url = ""
        if address.lower() != domain:
            parts = read_url(address if "://" in address else "https://" + address)
            link_url = parts._replace(path=parts.path or "/", fragment="").geturl()
        with self.db:
            self.db.execute("""
                INSERT INTO exploration_websites (domain, kind, link_url) VALUES (?, 'preset', ?)
                ON CONFLICT (domain) DO UPDATE SET kind = 'preset',
                    link_url = coalesce(nullif(excluded.link_url, ''), exploration_websites.link_url)
                """, (domain, link_url))

    def remove_website(self, domain):
        with self.db:
            self.db.execute("""UPDATE exploration_trials SET state='paused', lease=0
                WHERE domain=? AND state IN ('ready','running','waiting')""", (domain,))
            self.db.execute("UPDATE exploration_websites SET kind = 'removed' WHERE domain = ?", (domain,))
            self.db.execute("DELETE FROM exploration_site_failures WHERE domain=?", (domain,))

    def _afternoon_plan(self, day):
        last = self.db.execute("""
            SELECT * FROM exploration_afternoons WHERE local_day <= ? ORDER BY local_day DESC LIMIT 1
        """, (day,)).fetchone()
        if last is None:
            return 0, 0
        target, low_use_days = last["target"], last["low_use_days"]
        if last["local_day"] == day:
            return target, low_use_days
        if last["blocked"]:
            increased = target + AFTERNOON_ADJUSTMENT if target else FIRST_AFTERNOON_RESERVATION
            return min(MAX_AFTERNOON_RESERVATION, increased), 0
        if last["reserved"] and 2 * last["outings"] < last["reserved"]:
            if low_use_days + 1 == LOW_USE_AFTERNOONS:
                return max(0, target - AFTERNOON_ADJUSTMENT), 0
            return target, low_use_days + 1
        return target, 0

    def _record_afternoon(self, day, target, low_use_days, reserved, *, blocked=False):
        self.db.execute("""
            INSERT INTO exploration_afternoons (local_day, target, low_use_days, reserved, outings, blocked)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT (local_day) DO UPDATE SET reserved = excluded.reserved,
                outings = exploration_afternoons.outings + excluded.outings,
                blocked = max(exploration_afternoons.blocked, excluded.blocked)
        """, (day, target, low_use_days, reserved, int(not blocked), blocked))

    def _outing_pending(self, now):
        return self.db.execute(
            "SELECT 1 FROM outings WHERE state = 'pending' AND started > ? LIMIT 1",
            (now - PENDING_OUTING_SECONDS,),
        ).fetchone() is not None

    def reserve(self, agent, activity, now, day, allowance, *, website=None, automatic=False):
        """Count attempted outings and keep one in flight across pet instances."""
        local_time = datetime.fromtimestamp(now) if automatic else None
        afternoon = automatic and AFTERNOON_START <= local_time.hour < AFTERNOON_END
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            used = self.calls_on(day)
            if automatic:
                target, low_use_days = self._afternoon_plan(day)
                reserved = min(target, allowance // 3)

            if used < allowance:
                if automatic:
                    self._check_afternoon_release(local_time, used, allowance, reserved)
                if self._outing_pending(now):
                    raise ValueError("已经在逛啦。")
                outing_id = self._insert_outing(agent, activity, now, day, website)
                if activity.wish_id is not None:
                    self.wishes.reserve(activity, outing_id, day, automatic)
                if afternoon:
                    self._record_afternoon(day, target, low_use_days, reserved)
                return outing_id

            if afternoon:
                if self._outing_pending(now):
                    raise ValueError("已经在逛啦。")
                self._record_afternoon(day, target, low_use_days, reserved, blocked=True)

        # Commit the observation before reporting the exhausted quota to the caller.
        if automatic:
            if local_time.hour < AFTERNOON_START:
                retry_at = local_time.replace(hour=AFTERNOON_START, minute=0, second=0, microsecond=0)
            else:
                retry_at = (local_time + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            raise ExplorationQuotaWait(DAILY_LIMIT_REACHED, retry_at, "daily_limit")
        raise ValueError(DAILY_LIMIT_REACHED)

    @staticmethod
    def _check_afternoon_release(local_time, used, allowance, reserved):
        if local_time.hour < AFTERNOON_START and used >= allowance - reserved:
            hour, held = AFTERNOON_START, reserved
        elif local_time.hour < AFTERNOON_SECOND_RELEASE and used >= allowance - reserved // 2:
            hour, held = AFTERNOON_SECOND_RELEASE, reserved // 2
        else:
            return
        retry_at = local_time.replace(hour=hour, minute=0, second=0, microsecond=0)
        raise ExplorationQuotaWait(f"我还给下午留了 {held} 次，{hour}:00 后再去逛。", retry_at)

    def _insert_outing(self, agent, activity, now, day, website):
        if website:
            self._mark_site_visited(website, now)
        outing_id = self.db.execute("""
            INSERT INTO outings (local_day, started, agent_name, topic, capability, interest, state)
            VALUES (?, ?, ?, ?, ?, ?, 'pending')
            """, (day, now, agent.name, activity.topic, activity.capability, activity.interest)).lastrowid
        if activity.question_id is not None:
            if not self.db.execute("""
                UPDATE shared_questions SET last_attempt = ? WHERE id = ? AND answer_id IS NULL
                """, (outing_id, activity.question_id)).rowcount:
                raise ValueError("你刚刚换了个问题，我下次再去找。")
        if activity.goal_id is not None:
            self.growth.reserve(activity.goal_id, outing_id)
        return outing_id

    def _mark_site_visited(self, website, now):
        if not self.db.execute("""
            UPDATE exploration_websites SET last_visited = ? WHERE domain = ? AND kind != 'removed'
            """, (now, website.domain)).rowcount:
            raise ValueError("这个网站已移除，选一个别的网站再去逛吧。")

    def alternate_website(self, current, now):
        """Use the live site list and cooldowns without reserving another outing."""
        with self.db:
            sites = self.websites()
            delayed = self.site_delays(now)
            if not any(site.domain == current.domain for site in sites):
                return None
            other = choose_website([site for site in sites if site.domain != current.domain
                                    and site.domain not in delayed], now)
            if other:
                self._mark_site_visited(other, now)
            return other

    def pending_question(self):
        return self.db.execute("""
            SELECT q.*, o.title, o.url, o.reaction, o.observation, o.interest, o.capability
            FROM shared_questions q JOIN outings o ON o.id = q.source_id WHERE q.answer_id IS NULL
        """).fetchone()

    def remember_question(self, source_id, question, previous_id=None):
        question = " ".join(question.split())
        if not 1 <= len(question) <= QUESTION_LIMIT:
            raise ValueError(f"写 1 到 {QUESTION_LIMIT} 个字就好。")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            pending = self.pending_question()
            if pending:
                if pending["id"] != previous_id:
                    raise ValueError("已经记下另一个问题啦。")
                self.db.execute("DELETE FROM shared_questions WHERE id = ?", (previous_id,))
            if not self.db.execute("""
                INSERT INTO shared_questions(source_id, question)
                SELECT id, ? FROM outings WHERE id = ? AND state = 'done' AND shared = 1
            """, (question, source_id)).rowcount:
                raise ValueError("这条分享已经找不到了。")

    def question_activity(self, capabilities):
        pending = self.pending_question()
        if pending is None:
            return None
        # Leave at least one outing for her own interests between two attempts.
        if pending["last_attempt"] is not None and not self.db.execute(
                "SELECT 1 FROM outings WHERE id > ? LIMIT 1", (pending["last_attempt"],)).fetchone():
            return None
        capability = pending["capability"] if pending["capability"] in capabilities else capabilities[0]
        question = pending["question"]
        subject = pending["interest"][:20]
        title = pending["title"][:24]
        context = title if subject in title else f"{subject} {title}"
        return Activity(f"{context} {question}", capability, pending["interest"],
                        pending["url"], pending["reaction"], from_memory=True,
                        question_id=pending["id"], question=question, previous_observation=pending["observation"])

    def goal_activity(self, capabilities):
        goal = self.growth.next_goal()
        if goal is None:
            return None
        alternative = goal["state"] == "alternative"
        retry_url = goal["video_url"] if goal["install_choice"] in {"approved", "available"} else ""
        capability = ("web" if alternative and "web" in capabilities else
                      "video" if retry_url and "video" in capabilities else
                      goal["capability"] if goal["capability"] in capabilities else capabilities[0])
        return Activity(
            goal["question"], capability, goal["interest"], goal["url"], goal["reaction"],
            from_memory=True, question=goal["question"], previous_observation=goal["observation"],
            goal_id=goal["id"], avoid_url=goal["video_url"] if alternative else "",
            retry_url=retry_url,
        )

    def recent_videos(self, now):
        """Bound the lookup by local day, then apply a rolling 24 hours across midnight."""
        since = now - 24 * 3600
        first_day = datetime.fromtimestamp(since).date().isoformat()
        rows = self.db.execute("""
            SELECT url FROM outings WHERE local_day >= ? AND started > ? AND started <= ?
              AND state = 'done' AND url IS NOT NULL
        """, (first_day, since, now))
        return frozenset(video[1] for row in rows if (video := video_page(row["url"])))

    def calls_on(self, day):
        return self.db.execute("SELECT count(*) FROM outings WHERE local_day = ?", (day,)).fetchone()[0]

    def finish(self, outing_id, discovery=None, *, website=None, video_agent=False, question_id=None,
               goal_id=None, blocked_video="", alternative_tried=False, avoid_url="", method_agent="", method_domain="", automatic=False):
        # A summary can suggest what to try next, but must never become a memory.
        if discovery and discovery.evidence_kind not in {"article", "transcript", "subtitle", "audio_transcript", "video_frame"}:
            discovery = None
        with self.db:
            if self.wishes.stale(outing_id):
                discovery = website = None
            if not self.db.execute("""
                UPDATE outings SET state=? WHERE id=? AND state='pending'
            """, ("done" if discovery else "error", outing_id)).rowcount:
                return False
            if discovery is not None:
                self.db.execute("""
                    UPDATE outings SET title = ?, url = ?, evidence_kind = ?,
                        observation = ?, reaction = ?, next_topic = ? WHERE id = ?
                    """, (discovery.title, discovery.url, discovery.evidence_kind, discovery.observation,
                          discovery.reaction, discovery.next_topic, outing_id))
                video = video_page(discovery.url)
                source = exploration_source(discovery.url)
                is_video = bool(video or video_agent or discovery.video or discovery.evidence_kind == "transcript")
                self.db.execute("INSERT OR REPLACE INTO exploration_impressions VALUES (?, ?, ?, ?, ?)",
                                (outing_id, source, discovery.liked_detail, is_video, discovery.subject))
                if discovery.picture:
                    picture = discovery.picture
                    self.db.execute("""
                        INSERT OR REPLACE INTO exploration_pictures VALUES (?, ?, ?, ?, ?)
                        """, (outing_id, picture.url, picture.kind, picture.reason, picture.jpeg))
                if discovery.video:
                    video = discovery.video
                    self.db.execute("""
                        INSERT OR REPLACE INTO exploration_video_moments VALUES (?, ?, ?, ?)
                        """, (outing_id, video.start_ms, video.end_ms, video.picture_ms))
                if discovery.share_need and method_agent and (discovery.share_need.anchor_ms is None or video_page(discovery.url)):
                    self.methods.remember_need(outing_id, discovery.share_need, method_agent, method_domain, automatic)
                if question_id is not None:
                    answered = False
                    if discovery.followup_answer:
                        answered = self.db.execute("""
                            UPDATE shared_questions SET answer = ?, answer_id = ?
                            WHERE id = ? AND last_attempt = ? AND answer_id IS NULL
                        """, (discovery.followup_answer, outing_id, question_id, outing_id)).rowcount
                    if not answered:
                        # Still a diary entry, but there is no answer to bring back.
                        self.db.execute("UPDATE outings SET shared = 1 WHERE id = ?", (outing_id,))
            project_subject = (discovery.subject or discovery.liked_detail) if discovery else ""
            if discovery:
                self.family_shares.relate(outing_id, discovery, source)
                self.archive.outing(outing_id)
            study = self.wishes.receive(outing_id, discovery, time.time())
            if discovery and not study and question_id is None and goal_id is None:
                self.wishes.notice(outing_id, discovery, time.time())
            if goal_id is not None:
                answer = discovery.followup_answer if discovery and source != avoid_url else ""
                answered = self.growth.finish(goal_id, outing_id, answer=answer, blocked_video=blocked_video,
                                              alternative_tried=alternative_tried)
                if answered and self.growth.record_project_evidence(
                    outing_id, project_subject, project_source(source), answered_goal=goal_id,
                ):
                    self.growth.remember(outing_id, discovery.next_topic)
                elif discovery and not answered:
                    self.db.execute("UPDATE outings SET shared=1 WHERE id=?", (outing_id,))
            elif question_id is None and discovery and not study:
                if curiosity_key(discovery.next_topic) or curiosity_key(discovery.liked_detail):
                    self.growth.record_project_evidence(outing_id, project_subject, project_source(source))
                self.growth.remember(outing_id, discovery.next_topic)
            if discovery and website:
                inserted = self.db.execute("""
                    INSERT OR IGNORE INTO exploration_websites (domain, kind, link_url, source_url, topic)
                    VALUES (?, 'learned', ?, ?, ?)
                """, (website.domain, website.link_url, website.source_url, website.topic))
                return inserted.rowcount == 1
        return False

    def recent(self, limit=25):
        return self.db.execute(
            """SELECT outings.*, EXISTS (
                   SELECT 1 FROM exploration_pictures WHERE outing_id = outings.id
               ) AS has_picture, EXISTS (
                   SELECT 1 FROM exploration_trials WHERE outing_id=outings.id AND state='done'
               ) AS has_artifact, COALESCE(impression.is_video, (outings.capability = 'video' AND EXISTS (
                       SELECT 1 FROM agents WHERE agents.name = outings.agent_name AND agents.provider IN ('dify', 'http')
                   ))) AS is_video, video.start_ms AS video_start_ms, video.end_ms AS video_end_ms,
                   video.picture_ms AS picture_ms FROM outings LEFT JOIN exploration_video_moments AS video
                   ON video.outing_id = outings.id LEFT JOIN exploration_impressions AS impression
                   ON impression.outing_id = outings.id WHERE state = 'done' ORDER BY outings.id DESC LIMIT ?""", (limit,)
        ).fetchall()

    def chat_experience(self, message, *, work_url=""):
        return experience_context(self.db, message, datetime.now().date(),
                                  work_source=exploration_source(work_url), archive=self.archive)

    def personal_tastes(self, today):
        # Per detail, count a source once, even if it was opened again on another day.
        rows = self.db.execute("""
            WITH first_encounters AS (
                SELECT i.liked_detail, i.source, MIN(o.local_day) AS day
                FROM exploration_impressions i JOIN outings o ON o.id = i.outing_id
                WHERE i.liked_detail != '' AND o.state = 'done' AND o.evidence_kind != 'metadata'
                  AND NOT EXISTS (SELECT 1 FROM memory_exclusions WHERE ref='outing:'||o.id)
                GROUP BY i.liked_detail, i.source
            )
            SELECT liked_detail, MIN(5, COUNT(DISTINCT day)) AS weight
            FROM first_encounters WHERE day BETWEEN ? AND ?
            GROUP BY liked_detail ORDER BY weight DESC, MAX(day) DESC LIMIT 24
        """, ((today - timedelta(days=60)).isoformat(), (today - timedelta(days=1)).isoformat()))
        return [(row[0], row[1]) for row in rows]

    def record_video_read(self, entry_id, now, seconds):
        if seconds < 3:
            return
        with self.db:
            self.db.execute("""
                INSERT INTO video_diary_reads VALUES (?, ?, 1, ?, ?)
                ON CONFLICT(day, outing_id) DO UPDATE SET
                    visits = MIN(6, visits + (excluded.last_read - last_read >= 600)),
                    seconds = MIN(300, seconds + excluded.seconds), last_read = excluded.last_read
            """, (entry_id, now.date().isoformat(), min(90, seconds), now.timestamp()))

    def watched_topics(self, today):
        rows = self.db.execute("""
            SELECT COALESCE(NULLIF(i.subject, ''), o.title) AS topic, SUM(r.visits + r.seconds / 45.0) AS attention
            FROM video_diary_reads r JOIN outings o ON o.id = r.outing_id
            LEFT JOIN exploration_impressions i ON i.outing_id = o.id
            WHERE o.state='done' AND o.evidence_kind!='metadata' AND r.day BETWEEN ? AND ?
              AND NOT EXISTS (SELECT 1 FROM memory_exclusions WHERE ref='outing:'||o.id)
            GROUP BY COALESCE(NULLIF(i.subject, ''), o.title)
            ORDER BY attention DESC, MAX(r.last_read) DESC LIMIT 16
        """, ((today - timedelta(days=20)).isoformat(), today.isoformat()))
        return [(row[0][:80], row[1]) for row in rows]

    def picture(self, outing_id):
        row = self.db.execute(
            "SELECT url, kind, reason, jpeg FROM exploration_pictures WHERE outing_id = ?", (outing_id,)
        ).fetchone()
        return ExplorationPicture(**dict(row)) if row is not None else None

    def latest_unshared(self, *, now=None):
        return self.db.execute("""
            SELECT o.*, q.question, q.answer, g.question AS goal_question, g.answer AS goal_answer,
                   (h.id IS NOT NULL) AS held_for_later,
                   CASE WHEN g.id IS NOT NULL AND p.started_from <= o.id THEN p.title END AS project_title,
                   EXISTS (
                SELECT 1 FROM exploration_impressions past JOIN outings prev ON prev.id = past.outing_id
                WHERE i.liked_detail != '' AND past.liked_detail = i.liked_detail AND past.source != i.source
                    AND prev.local_day < o.local_day
            ) AS familiar
            FROM outings o LEFT JOIN shared_questions q ON q.answer_id = o.id
            LEFT JOIN exploration_impressions i ON i.outing_id = o.id
            LEFT JOIN exploration_goals g ON g.answer_id = o.id
            LEFT JOIN exploration_sharing_feedback h ON h.outing_id=o.id
            LEFT JOIN exploration_project_evidence e ON e.outing_id=o.id
            LEFT JOIN exploration_projects p ON p.subject_key=e.subject_key
            WHERE o.state = 'done' AND o.evidence_kind != 'metadata' AND o.shared = 0
            AND NOT EXISTS (SELECT 1 FROM memory_exclusions WHERE ref='outing:'||o.id)
            AND (h.hold_until IS NULL OR h.hold_until <= ?)
            AND NOT EXISTS (SELECT 1 FROM exploration_trials t WHERE t.outing_id=o.id AND t.state IN ('running','waiting','ready')
                AND EXISTS (SELECT 1 FROM agents a WHERE a.id=t.agent_id AND a.enabled AND a.provider='deepseek'
                AND (NOT t.automatic OR (a.background AND EXISTS(SELECT 1 FROM settings WHERE automatic)))))
            ORDER BY (q.id IS NOT NULL) DESC, (g.id IS NOT NULL) DESC, (h.id IS NOT NULL) DESC, o.id DESC LIMIT 1
        """, (time.time() if now is None else now,)).fetchone()

    def mark_shared(self, outing_id):
        with self.db:
            if not self.db.execute(
                "UPDATE outings SET shared = 1 WHERE id = ? AND state = 'done' AND shared = 0", (outing_id,)
            ).rowcount:
                return False
            self.db.execute("""UPDATE outings SET shared = 1 WHERE id < ? AND state = 'done' AND shared = 0
                AND id NOT IN (SELECT outing_id FROM exploration_trials WHERE state IN ('ready','running','waiting','done'))
                AND id NOT IN (SELECT answer_id FROM shared_questions WHERE answer_id IS NOT NULL)
                AND id NOT IN (SELECT answer_id FROM exploration_goals WHERE answer_id IS NOT NULL)
                AND id NOT IN (SELECT outing_id FROM exploration_sharing_feedback WHERE outing_id IS NOT NULL)
            """, (outing_id,))
            return True

    def reserve_invitation(self, day, limit, *, goal_id=None, trial_id=None):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if goal_id is not None or trial_id is not None:
                attempts = self.db.execute("SELECT attempts FROM exploration_invitations WHERE local_day=?",
                                           (day,)).fetchone()
                if attempts and attempts[0] >= limit:
                    return False
                if goal_id is not None and not self.growth.mark_prompted(goal_id):
                    return False
                if trial_id is not None and not self.db.execute("""UPDATE exploration_trials SET prompted=1
                    WHERE outing_id=? AND state='waiting' AND prompted=0""", (trial_id,)).rowcount:
                    return False
            return bool(self.db.execute("""
                INSERT INTO exploration_invitations (local_day, attempts) VALUES (?, 1)
                ON CONFLICT (local_day) DO UPDATE SET attempts = attempts + 1 WHERE attempts < ?
                """, (day, limit)).rowcount)
