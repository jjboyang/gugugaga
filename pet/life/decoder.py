"""Learn that a local decoder is missing, without persisting an unheard song or search term."""
from pet.explore.exploration_growth import INSTALL_LEASE_SECONDS


class DecoderSkill:
    def __init__(self, db):
        self.db = db
        db.execute("""CREATE TABLE IF NOT EXISTS music_decoder_need (
            id INTEGER PRIMARY KEY CHECK(id=1), state TEXT NOT NULL, prompted INTEGER DEFAULT 0,
            lease REAL DEFAULT 0, successes INTEGER DEFAULT 0)""")

    def get(self):
        return self.db.execute("SELECT * FROM music_decoder_need WHERE id=1").fetchone()

    def missing(self):
        with self.db:
            self.db.execute("""INSERT INTO music_decoder_need(id,state) VALUES(1,'install')
                ON CONFLICT(id) DO UPDATE SET state='install',prompted=0 WHERE state='done'""")

    def decoded(self):
        with self.db:
            return self.db.execute("""UPDATE music_decoder_need SET state='done',successes=successes+1
                                    WHERE id=1 AND state!='paused'""").rowcount

    def pause(self, pause):
        with self.db:
            if pause:
                self.db.execute("UPDATE music_decoder_need SET state='paused' WHERE state='install'")
            else:
                self.db.execute("UPDATE music_decoder_need SET state='install' WHERE state='paused'")

    def installing(self, now):
        return bool(self.db.execute("SELECT 1 FROM music_decoder_need WHERE lease>?",
                                    (now - INSTALL_LEASE_SECONDS,)).fetchone())

    def reserve(self, now):
        return self.db.execute("""UPDATE music_decoder_need SET lease=?,prompted=1
                WHERE state='install' AND lease<=?""", (now, now - INSTALL_LEASE_SECONDS)).rowcount

    def finish_install(self, started):
        self.db.execute("UPDATE music_decoder_need SET lease=0 WHERE lease=?", (started,))

    def card(self, available):
        row = self.get()
        if not row:
            return None
        state = row["state"]
        if state == "install" and available:
            state = "validate"
        status, message = {
            "install": ("一级 · 安装需要确认", "这次试听缺少 FFmpeg，没能解码公开音乐。安装需要你确认。"),
            "paused": ("已先放下", "准备好后再试。"),
            "validate": ("等一次真实试听", "已经找到 FFmpeg。下次听歌时我会检查它能不能读出声音。"),
            "done": ("已学会", f"用 FFmpeg 读出公开音频并分析了声音，已经成功 {row['successes']} 次。"),
        }[state]
        return (("decoder", 1), state, dict(purpose="听懂音乐片段里的节奏", status=status,
                                           blocker="", next_step=message))
