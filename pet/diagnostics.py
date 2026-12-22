"""Local, size-bounded diagnostics. Only log codes and measurements, never payloads."""
from __future__ import annotations

from datetime import datetime
from itertools import count
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import platform
import re
import sys
import threading
import time
import uuid

import PySide6
from PySide6.QtCore import QIODevice, QSaveFile, QSysInfo, QtMsgType, qFormatLogMessage, qInstallMessageHandler, qVersion
from PySide6.QtNetwork import QNetworkRequest


MAX_BYTES = 512 * 1024
BACKUPS = 2
_WINDOW = re.compile(r"Window position QRect\((-?\d+),(-?\d+) (\d+)x(\d+)\) outside any known screen")


class Diagnostics:
    def __init__(self):
        self._handler = None
        self._requests = count(1)

    def start(self, directory=None):
        if self._handler is not None:
            return
        folder = Path(directory) if directory is not None else Path.home() / ".desktop-pet" / "logs"
        try:
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._handler = RotatingFileHandler(folder / "dafeiyu.log", maxBytes=MAX_BYTES,
                                                backupCount=BACKUPS, encoding="utf-8")
        except OSError:
            # A read-only home directory must not prevent the pet from starting.
            return
        self._session = uuid.uuid4().hex[:8]
        self._previous_exception = sys.excepthook
        self._previous_thread = threading.excepthook
        sys.excepthook = self._exception
        threading.excepthook = self._thread_exception
        self._previous_qt = qInstallMessageHandler(self._qt_message)
        self.record("app.start", os=sys.platform, version=QSysInfo.productVersion(),
                    arch=QSysInfo.currentCpuArchitecture(), python=platform.python_version(),
                    pyside=PySide6.__version__, qt=qVersion())

    def stop(self):
        if self._handler is None:
            return
        self.record("app.stop")
        qInstallMessageHandler(self._previous_qt)
        sys.excepthook = self._previous_exception
        threading.excepthook = self._previous_thread
        handler, self._handler = self._handler, None
        handler.close()

    def record(self, event, **fields):
        """Fields must be app-defined identifiers, booleans or numbers. No free text."""
        handler = self._handler
        if handler is None:
            return
        now = datetime.now().astimezone().isoformat(timespec="milliseconds")
        line = json.dumps(dict(time=now, session=self._session, event=event, **fields), separators=(",", ":"))
        handler.handle(logging.LogRecord("pet.diagnostics", logging.INFO, "", 0, line, (), None))

    def _trace(self, source, kind, tb):
        # Avoid formatting the exception: messages, source lines and absolute paths can contain secrets.
        frames = []
        while tb is not None:
            module = tb.tb_frame.f_globals.get("__name__", "")
            if module in {"__main__", "pet_app"} or module.startswith("pet."):
                frames.append(f"{module}:{tb.tb_lineno}")
            tb = tb.tb_next
        self.record("python.exception", source=source, error=kind.__name__, frames=frames[-12:])

    def _exception(self, kind, value, tb):
        try:
            self._trace("main", kind, tb)
        finally:
            self._previous_exception(kind, value, tb)

    def _thread_exception(self, args):
        try:
            self._trace("thread", args.exc_type, args.exc_traceback)
        finally:
            self._previous_thread(args)

    def _qt_message(self, level, context, message):
        # Qt diagnostics can include URLs, query strings or local filenames. Keep only known patterns.
        try:
            if level in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
                match = _WINDOW.search(message)
                if match:
                    self.record("qt.window_outside_screen", rect=list(map(int, match.groups())))
                elif "QIODevice::read (QNetworkReplyHttpImpl): device not open" in message:
                    self.record("qt.network_read_closed")
                elif level != QtMsgType.QtWarningMsg:
                    self.record("qt.error", level=level.name)
        finally:
            if self._previous_qt is not None:
                self._previous_qt(level, context, message)
            elif sys.stderr is not None and not sys.stderr.closed:
                print(qFormatLogMessage(level, context, message), file=sys.stderr, flush=True)

    def window(self, widget):
        if self._handler is None:
            return
        screen = widget.screen()
        self.record("window.show", panel=type(widget).__name__, rect=widget.frameGeometry().getRect(),
                    available=screen.availableGeometry().getRect() if screen else None,
                    scale=widget.devicePixelRatioF())

    def watch_reply(self, reply, stage, *, outing=None, timeout_ms=None, domain=None):
        if self._handler is None:
            return
        fields = dict(request=next(self._requests), stage=stage, outing=outing)
        if domain:
            fields["domain"] = domain
        started = time.monotonic()
        self.record("network.start", **fields, timeout_ms=timeout_ms)

        def finished():
            self.record("network.end", **fields, elapsed_ms=round((time.monotonic() - started) * 1000),
                        http=reply.attribute(QNetworkRequest.HttpStatusCodeAttribute),
                        error=reply.error().name, readable=reply.isReadable())

        reply.finished.connect(finished)

    def export(self, destination):
        """Snapshot just this logger's files, oldest first, even after a restart."""
        handler = self._handler
        if handler is None:
            raise OSError("diagnostics unavailable")
        path = Path(handler.baseFilename)
        target = Path(destination)
        if target.resolve().parent == path.parent.resolve():
            raise OSError("choose a location outside the log directory")
        handler.acquire()
        try:
            handler.flush()
            parts = [path.with_name(f"{path.name}.{i}") for i in range(BACKUPS, 0, -1)] + [path]
            data = b"".join(p.read_bytes() for p in parts if p.is_file() and not p.is_symlink())
        finally:
            handler.release()
        if not data:
            raise OSError("no records")
        output = QSaveFile(str(target))
        if not output.open(QIODevice.WriteOnly) or output.write(data) != len(data) or not output.commit():
            raise OSError("cannot save diagnostics")


diagnostics = Diagnostics()
