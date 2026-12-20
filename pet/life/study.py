"""Single-flight study of public excerpts. No page or model text can add a new tool."""
from dataclasses import dataclass, field
from datetime import datetime
import json
from queue import SimpleQueue
import re
from threading import Event, Thread
from time import monotonic, time

from PySide6.QtCore import QUrl
from PySide6.QtNetwork import QNetworkReply, QNetworkRequest

from pet.diagnostics import diagnostics
from pet.explore.exploration import video_page, within_website
from pet.explore.exploration_agents import DEEPSEEK_CHAT_ENDPOINT
from pet.life.learning import (
    METHODS, ROUTES, STATES, STUDY_DISABLED, TRANSLATION, StudyBook, find_lyric, parse_translation,
    subtitle_question, translation_body,
)


def details(row):
    song = row["kind"] == "song"
    purpose = f"读懂《{row['title']}》里的" + ("一句歌词" if song else "一句字幕")
    source = "QQ 音乐 · 歌词" if song else "视频 · 公开字幕"
    if row["line"]:
        seconds = row["at_ms"] // 1000
        source += f" · {row['lang']} · {seconds//60:02}:{seconds%60:02}\n「{row['line']}」"
    if row["state"] == "done":
        origin = METHODS[row["method"]]
        if row["learned_from"]:
            origin = "认出了上次学过的原句 · " + origin
        if row["route"] in ROUTES:
            origin = ROUTES[row["route"]] + " → " + origin
        label = "参考意思" if row["method"] == "model" else "意思"
        message = f"{label} · {row['answer']}\n\n{origin}。"
    else:
        message = row["gap"] or ("正在找原文和同一时间的中文歌词。" if not row["line"]
                                  else "先查我学过的句子，有需要再问你。")
    return dict(purpose=purpose, status=STATES[row["state"]], blocker=source, next_step=message)


@dataclass
class Attempt:
    task_id: int
    lease: float
    deadline: float
    cancel: Event = field(default_factory=Event)
    results: SimpleQueue = field(default_factory=SimpleQueue)
    reply: object = None
    agent: object = None
    secret: str = ""
    one_shot: bool = False


class StudyRunner:
    def __init__(self, controller):
        self.owner = controller
        self.book = StudyBook(controller.diary.db, controller.diary.archive)
        self.growth = controller.diary.growth
        self.active = None
        self.once = set()
        self.check_at = 0.

    @property
    def automatic(self):
        return not self.growth.allowed(STUDY_DISABLED)

    @property
    def cloud(self):
        return self.growth.allowed(TRANSLATION)

    def configure(self, *, automatic=None, cloud=None):
        with self.book.db:
            if automatic is not None:
                self.growth.set_allowed(STUDY_DISABLED, not automatic)
            if cloud is not None:
                self.growth.set_allowed(TRANSLATION, cloud)
        if cloud is False:
            self.once.clear()
        if self.active:
            row = self.book.get(self.active.task_id)
            if automatic is False and row["automatic"]:
                self.stop()
            elif cloud is False and self.active.reply:
                self.stop("permission")
        self.changed()

    def _permitted(self, row):
        if not row["automatic"]:
            return True
        c = self.owner
        if not self.automatic or not c.life or not c.life.settings.enabled:
            return False
        if row["kind"] == "song":
            return c.life.settings.music
        return c.diary.settings().automatic and any(
            within_website(QUrl(row["source"]).host(), site.domain) for site in c.diary.websites())

    def from_song(self, row, *, manual=False):
        if not row or not row["listens"]:
            return
        if not manual:
            s = self.owner.life.settings
            if not (self.automatic and s.enabled and s.music and row["picked"]
                    and (row["shape"] or row["picked"] >= 2)):
                return
        key = self.book.create("song", row["mid"], row["title"], datetime.now().date().isoformat(),
                               automatic=not manual)
        if key:
            self.changed()
            if manual:
                self.owner.open_capabilities(selected=("study", key))

    def from_video(self, outing, discovery):
        if not (self.automatic and self.owner.life and self.owner.life.settings.enabled and outing.automatic
                and discovery and video_page(outing.page_url) and video_page(discovery.url) == video_page(outing.page_url)):
            return
        question = subtitle_question(outing.timed_text)
        if question:
            self.book.create("subtitle", video_page(outing.page_url)[1], discovery.title,
                             datetime.now().date().isoformat(), automatic=True, question=question)
            self.changed()

    def changed(self):
        self.check_at = 0
        self.owner._refresh_capabilities()
        if self.owner.life:
            self.owner.life.refresh()

    def learned(self, key):
        row = self.book.get(key)
        self.once.discard(key)
        if self.owner.life:
            how = {"model": "我请 DeepSeek 帮我读懂了一句", "taught": "我记住了你教的那句",
                   "paired": "我对着中文歌词读懂了一句"}[row["method"]]
            if row["learned_from"]:
                how = "我认出了一句学过的"
            self.owner.life.report(f"在《{row['title']}》里，{how}{row['lang']}。", "explore")
        self.changed()

    def action(self, key, proceed):
        task = self.book.get(key)
        if not task or task["state"] == "done":
            return
        if not proceed:
            if self.active and self.active.task_id == key:
                self.stop()
            self.once.discard(key)
            self.book.change(key, "paused", "先不查这句了。")
        elif task["state"] == "connection":
            self.owner.open_settings()
        elif task["state"] in ("paused", "failed", "permission"):
            if task["state"] == "permission":
                self.once.add(key)
            self.book.change(key, "queued", manual=True)
        self.changed()

    def help(self, key, text):
        row = self.book.get(key)
        if not row:
            return "暂时找不到这条记录。"
        if not row["line"]:
            return "还没有找到原句。可以在能力清单里点「再试一次」。"
        if text.strip() in ("先放下", "先不学", "暂停学习") and row["state"] != "done":
            self.action(key, False)
            return "好，这句我先放下。"
        match = re.fullmatch(r"(?:这句(?:话)?的意思是|意思是|译文[：:]|应该是)\s*(.+)", text.strip())
        if match:
            if self.active and self.active.task_id == key:
                self.stop()
            if self.book.complete(key, "taught", match[1].strip("「」“”")):
                self.learned(key)
                return f"我记住啦，「{row['line']}」是这个意思。下次碰到同一句我会先想起来。"
            return "可以用一句简短的中文教我吗？最多 100 个字。"
        if row["state"] == "done":
            return f"「{row['line']}」我理解成「{row['answer']}」。要改的话，跟我说「意思是……」就行。"
        return f"我在琢磨「{row['line']}」。你可以直接告诉我「意思是……」，我会记在本机。"

    def invite(self, day, limit, hold_ms):
        c = self.owner
        if not self.automatic or self.cloud:
            return False
        row = self.book.db.execute("""SELECT * FROM study_tasks WHERE automatic AND state='permission'
            AND NOT prompted ORDER BY id DESC LIMIT 1""").fetchone()
        if (not row or not self._permitted(row) or self.book.db.execute(
                "SELECT 1 FROM study_tasks WHERE prompted AND state='permission' LIMIT 1").fetchone()):
            return False
        if not c.diary.reserve_invitation(day, limit):
            return False
        with self.book.db:
            self.book.db.execute("UPDATE study_tasks SET prompted=1 WHERE id=?", (row["id"],))
        c._show_invitation(c.window.ask_about_study(row["lang"],
                           lambda: c.open_capabilities(selected=("study", row["id"])), hold_ms))
        return True

    def _agent(self, task):
        return next((a for a in self.owner._available_agents(bool(task["automatic"]))
                     if a.provider == "deepseek" and a.has_key), None)

    def _wait(self, task, state, reason):
        if task["state"] != state or task["gap"] != reason:
            self.book.change(task["id"], state, reason)
            self.owner._refresh_capabilities()

    def tick(self, local):
        c = self.owner
        if not c.life or c.closing or not c.is_active() or c.life.occupied():
            if self.active:
                self.stop()
            return
        if self.active:
            self._poll()
            return
        if (monotonic() < self.check_at or c.outing or c.invitation or c.life.busy
                or c.practice_job or c.chat_trials.active):
            return
        self.check_at = monotonic() + 15
        day = local.date().isoformat()
        now = time()
        for task in sorted(self.book.pending(now), key=c.diary.archive.study_priority):
            if not self._permitted(task) or (task["automatic"] and not 7 <= local.hour < 23):
                continue
            if self.book.resolve(task):
                self.learned(task["id"])
                return
            agent = secret = None
            if task["line"]:
                if not self.cloud and task["id"] not in self.once:
                    self._wait(task, "permission", "我还不懂这句。你可以教我，或只把上面这句和语种发给 DeepSeek。")
                    continue
                if task["state"] == "later" and task["budget_day"] == day:
                    continue
                agent = self._agent(task)
                secret = c._read_key(agent) if agent else None
                if not secret:
                    required = "允许后台调用的 " if task["automatic"] else ""
                    self._wait(task, "connection", f"需要一个{required}DeepSeek 连接和可用的密钥。")
                    continue
            if not self.book.claim(task, now, day, model=bool(agent)):
                self.owner._refresh_capabilities()
                continue
            work = self.active = Attempt(task["id"], now+35, monotonic() + 22)
            if agent:
                self._translate(work, task, agent, secret)
            else:
                Thread(target=self._fetch, args=(work, task["source"], self.book.preferred_route()),
                       daemon=True, name="pet-lyrics").start()
            self.changed()
            return

    @staticmethod
    def _fetch(work, mid, preferred):
        try:
            result = find_lyric(mid, work.cancel, preferred)
        except (OSError, ValueError, TypeError, RecursionError):
            result = None
        if not work.cancel.is_set():
            work.results.put(result)

    def _translate(self, work, task, agent, secret):
        body = translation_body(agent.model, task)
        request = QNetworkRequest(QUrl(DEEPSEEK_CHAT_ENDPOINT))
        request.setRawHeader(b"Content-Type", b"application/json")
        request.setRawHeader(b"Authorization", ("Bearer " + secret).encode("ascii"))
        request.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.ManualRedirectPolicy)
        work.agent, work.secret = agent, secret
        work.one_shot = task["id"] in self.once
        reply = work.reply = self.owner.network.post(request, json.dumps(body).encode())
        diagnostics.watch_reply(reply, "translation", timeout_ms=22_000)
        reply.setReadBufferSize(32769)
        reply.readyRead.connect(lambda: reply.abort() if reply.bytesAvailable() > 32768 else None)
        self.once.discard(task["id"])

    def _poll(self):
        work = self.active
        task = self.book.get(work.task_id)
        if not task or task["state"] != "running" or task["lease"] != work.lease or not self._permitted(task):
            self.stop()
            return
        if monotonic() >= work.deadline:
            self.stop("failed", "这次等得有点久，暂时没有结果。")
            return
        if work.reply is None:
            if work.results.empty():
                return
            question = work.results.get()
            if not question:
                self.stop("failed", "没找到能核对的外语歌词。可能没有公开歌词，或这次没连上曲库。")
                return
            self.active = None
            if self.book.found(task["id"], question):
                self.learned(task["id"])
            else:
                self.changed()
            return
        reply = work.reply
        if not work.one_shot and not self.cloud:
            self.stop("permission", "短句翻译授权已关闭。")
            return
        if self._agent(task) != work.agent:
            self.stop("connection", "连接变了，这次的结果先不用。")
            return
        if not reply.isFinished():
            return
        status = reply.attribute(QNetworkRequest.HttpStatusCodeAttribute)
        if (status == 200 and reply.error() == QNetworkReply.NoError and reply.bytesAvailable() <= 32768
                and self.owner._read_key(work.agent) == work.secret):
            answer = parse_translation(bytes(reply.readAll()), work.secret)
            if self.book.complete(task["id"], "model", answer):
                self.active = None
                reply.deleteLater()
                self.learned(task["id"])
                return
        self.stop("failed", "这次没得到有把握的中文解释，可以教我或让我再试。")

    def stop(self, state="paused", reason="已停止，可以稍后接着做。"):
        work, self.active = self.active, None
        if not work:
            return
        work.cancel.set()
        if work.reply is not None:
            work.reply.abort()
            work.reply.deleteLater()
        task = self.book.get(work.task_id)
        if task and task["lease"] == work.lease and task["state"] == "running":
            self.book.change(work.task_id, state, reason)
        if not self.owner.closing:
            self.changed()
