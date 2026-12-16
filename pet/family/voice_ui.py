"""Voice message controls. Qt Multimedia is loaded only after a click."""
import sys
from pathlib import Path

from PySide6.QtCore import (
    QBuffer,
    QIODevice,
    QObject,
    QProcess,
    QSize,
    Qt,
    QUrl,
    Signal,
)
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QDialog, QFileDialog, QHBoxLayout, QWidget

from pet.explore.exploration_ui import Toggle, button, label, themed_layout
from pet.family.voice import SCRIPTS, duration


class VoicePlayer(QObject):
    changed = Signal()
    error = Signal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self.player = self.buffer = self.current = None

    def stop(self):
        if self.player:
            self.player.stop()
            self.player.setSource(QUrl())
        self.current = self.buffer = None
        self.changed.emit()

    def _failure(self, *_):
        if self.current is not None:
            self.current = None
            self.changed.emit()
            self.error.emit("暂时播放不了，请检查音频输出。可以点「文字」查看内容。")

    def _status(self, status):
        if status == self.player.MediaStatus.EndOfMedia:
            self.current = None
            self.changed.emit()

    def toggle(self, key, data):
        same = key == self.current
        self.stop()
        if same:
            return
        self.current = key
        try:
            from PySide6.QtMultimedia import QAudioOutput, QMediaDevices, QMediaPlayer
            if QMediaDevices.defaultAudioOutput().isNull() or not duration(data):
                self._failure()
                return
            if self.player is None:
                self.player = QMediaPlayer(self)
                self.output = QAudioOutput(self)
                self.player.setAudioOutput(self.output)
                self.player.errorOccurred.connect(self._failure)
                self.player.mediaStatusChanged.connect(self._status)
            self.buffer = QBuffer()
            self.buffer.setData(data)
            self.buffer.open(QIODevice.ReadOnly)
            self.player.setSourceDevice(self.buffer, QUrl("file:///voice.wav"))
            self.player.play()
            self.changed.emit()
        except (ImportError, RuntimeError, OSError):
            self._failure()


def voice_icon(active):
    pixmap = QPixmap(96, 36)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(QPen(QColor("#2865b5"), 4, Qt.SolidLine, Qt.RoundCap))
    for i, h in enumerate((3, 9, 5, 12, 7, 4, 10, 6, 3, 8, 5, 2)):
        x = 4 + i * 8
        painter.drawLine(x, 18 - h, x, 18 + h)
    if active:
        painter.fillRect(0, 0, 96, 36, QColor("#eff6ff"))
        for x in (40, 56):
            painter.drawLine(x, 7, x, 29)
    painter.end()
    pixmap.setDevicePixelRatio(2)
    return QIcon(pixmap)


class VoiceBar(QWidget):
    def __init__(self, controller, transcript):
        super().__init__()
        self.controller = controller
        self.transcript = transcript
        self.ticket = None
        self.play = button("")
        self.play.setObjectName("listenVoice")
        self.play.setIconSize(QSize(48, 18))
        self.play.clicked.connect(lambda: controller.play_voice(self.ticket))
        self.show_text = button("文字")
        self.show_text.setObjectName("voiceText")
        self.show_text.setCheckable(True)
        self.show_text.toggled.connect(self._toggle)
        controls = QHBoxLayout(self)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(6)
        controls.addWidget(self.play)
        controls.addWidget(self.show_text)
        controls.addStretch()
        controller.player.changed.connect(self._update)

    def _toggle(self, show):
        self.transcript.setVisible(show)
        self.show_text.setText("收起" if show else "文字")

    def bind(self, ticket, ms, *, is_hum=False):
        self.is_hum = is_hum
        self.show_text.setVisible(not is_hum)
        if self.ticket != ticket or is_hum:
            self.show_text.setChecked(False)
        self.ticket = ticket
        self.seconds = max(1, round(ms / 1000)) if ms else 0
        self._toggle(is_hum or self.show_text.isChecked())
        self._update()

    def _update(self):
        if self.ticket is None:
            return
        active = self.ticket == self.controller.player.current
        self.play.setEnabled(self.seconds > 0)
        self.play.setIcon(voice_icon(active))
        prefix = "哼唱 " if self.is_hum else ""
        self.play.setText(f"  {prefix}{self.seconds}″" if self.seconds else "  正在合成…")
        self.play.setAccessibleName(("停止" if active else "播放") + f"鲸鲸的{prefix or '语音'}，{self.seconds}秒"
                                    if self.seconds else "鲸鲸正在合成语音")


class VoiceSettings(QDialog):
    def __init__(self, controller):
        super().__init__(controller.panel)
        self.voice = controller.voice
        self.process = None
        self.setWindowTitle("鲸鲸的语音")
        layout = themed_layout(self, 424, 310)
        layout.addWidget(label("鲸鲸的语音", "heading"))
        self.toggle = Toggle("允许鲸鲸发语音")
        self.toggle.setChecked(self.voice.enabled)
        self.toggle.clicked.connect(self._toggle)
        layout.addWidget(self.toggle)
        layout.addWidget(label("收到后点语音条才播放。工作或专注时，只有你主动要求才会发语音。", "muted", wrap=True))
        row = QHBoxLayout()
        self.load = button("导入音色包", "primary")
        self.load.clicked.connect(self._load)
        self.listen = button("试听「鲸鲸来也」")
        self.listen.clicked.connect(lambda: controller.player.toggle("preview", self.voice.clip("arrival")))
        row.addWidget(self.load)
        row.addWidget(self.listen)
        layout.addLayout(row)
        layout.addWidget(label("音色包里有 8 句常用语。要让她说新句子，可安装本地合成。首次下载模型和依赖，请预留约 6 GB 磁盘空间。", "muted", wrap=True))
        self.install = button("安装本地合成")
        self.install.clicked.connect(self._install)
        layout.addWidget(self.install)
        self.status = label(wrap=True)
        layout.addWidget(self.status)
        layout.addStretch()
        self.finished.connect(lambda: controller.player.stop())
        self.voice.changed.connect(self.refresh)
        self.refresh()

    def refresh(self):
        self.listen.setEnabled(self.voice.installed)
        self.install.setEnabled(self.voice.installed and not self.process and not self.voice.dynamic)
        self.install.setText("本地合成已安装" if self.voice.dynamic else "安装本地合成")
        self.load.setEnabled(not self.process)
        if self.process:
            return
        if not self.voice.installed:
            self.status.setText("请选择 JingjingVoice.zip，无需解压。")
        elif not self.voice.enabled:
            self.status.setText("已暂停发送，旧语音仍然可以播放。")
        elif self.voice.dynamic:
            self.status.setText("已就绪 · 常用语和新句子都会用鲸鲸的音色。")
        else:
            self.status.setText("常用语已就绪，试试对她说「给我发条语音」。")

    def _toggle(self, checked):
        try:
            self.voice.set_enabled(checked)
        except OSError:
            self.toggle.setChecked(self.voice.enabled)
            self.status.setText("无法保存语音设置，请检查目录权限。")

    def _load(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择鲸鲸音色包", str(Path.home()), "音色包 (*.zip)")
        if path:
            try:
                self.voice.import_pack(path)
            except (ValueError, OSError) as error:
                self.status.setText(str(error))

    def _install(self):
        if self.process or self.voice.dynamic:
            return
        proc = self.process = QProcess(self)
        proc.setStandardErrorFile(str(self.voice.home / "install.log"))
        proc.readyReadStandardOutput.connect(self._progress)
        proc.finished.connect(self._finished)
        proc.errorOccurred.connect(self._error)
        self.refresh()
        self.status.setText("正在准备安装，聊天可以继续使用。")
        proc.start(sys.executable, ["-X", "utf8", "-u", str(SCRIPTS / "install.py"), str(self.voice.home)])

    def _progress(self):
        while self.process and self.process.canReadLine():
            self.status.setText(bytes(self.process.readLine()).decode("utf-8", "replace").strip())

    def _error(self, error):
        if error == QProcess.FailedToStart:
            self._finished(1)

    def _finished(self, code, *_):
        if not self.process:
            return
        self.process.deleteLater()
        self.process = None
        self.refresh()
        if code or not self.voice.dynamic:
            self.status.setText(f"安装没有完成，常用语仍可用。可重试或查看 {self.voice.home / 'install.log'}")

    def shutdown(self):
        if self.process:
            proc = self.process
            proc.kill()
            proc.waitForFinished(1500)
        self.close()
