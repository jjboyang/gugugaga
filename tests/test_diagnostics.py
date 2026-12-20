"""Shareable diagnostics must be useful without copying user or service content."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import qCritical, qInstallMessageHandler, qWarning
from PySide6.QtWidgets import QApplication, QPushButton

from pet.diagnostics import diagnostics
from pet.window import PetWindow


class DiagnosticsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.logs = Path(folder.name) / "logs"
        self.target = self.logs.parent / "大肥鱼_诊断日志.log"
        self.addCleanup(diagnostics.stop)

    def snapshot(self):
        diagnostics.export(self.target)
        return [json.loads(row) for row in self.target.read_text("utf-8").splitlines()]

    def test_qt_and_exception_hooks_keep_context_without_raw_text_and_restore_handlers(self):
        secret = "https://example.test/path?key=sk-secret"
        previous = Mock()
        old = qInstallMessageHandler(previous)
        try:
            with patch("sys.excepthook") as main_hook, patch("threading.excepthook") as thread_hook:
                diagnostics.start(self.logs)
                try:
                    qWarning("Window position QRect(663,-168 736x580) outside any known screen, using primary screen")
                    qWarning("QIODevice::read (QNetworkReplyHttpImpl): device not open")
                    qWarning(secret)
                    qCritical(secret)

                    def fail():
                        raise ValueError(secret)

                    try:
                        fail()
                    except ValueError:
                        sys.excepthook(*sys.exc_info())
                    worker = threading.Thread(target=fail, name=secret)
                    worker.start()
                    worker.join()
                    main_hook.assert_called_once()
                    thread_hook.assert_called_once()
                    self.assertEqual(previous.call_count, 4)
                    rows = self.snapshot()
                    self.assertEqual(rows[1]["rect"], [663, -168, 736, 580])
                    self.assertEqual(rows[2]["event"], "qt.network_read_closed")
                    errors = [r for r in rows if r["event"] == "python.exception"]
                    self.assertEqual([r["source"] for r in errors], ["main", "thread"])
                    self.assertEqual(errors[0]["error"], "ValueError")
                    for term in ("sk-secret", "example.test", str(Path.home())):
                        self.assertNotIn(term, str(rows))
                finally:
                    diagnostics.stop()
                self.assertIs(sys.excepthook, main_hook)
                self.assertIs(threading.excepthook, thread_hook)
                qWarning("restored")
                self.assertEqual(previous.call_count, 5)
        finally:
            qInstallMessageHandler(old)

    def test_restart_and_rollover_export_oldest_first_and_only_owned_files(self):
        with patch("pet.diagnostics.MAX_BYTES", 540):
            diagnostics.start(self.logs)
            for number in range(30):
                diagnostics.record("sequence", number=number)
            diagnostics.stop()
            diagnostics.start(self.logs)
        self.assertEqual(len(list(self.logs.glob("dafeiyu.log*"))), 3)
        (self.logs / "unrelated.log").write_text("private")
        rows = self.snapshot()
        indices = [r["number"] for r in rows if r["event"] == "sequence"]
        self.assertGreater(indices[0], 0)
        self.assertEqual(indices, list(range(indices[0], 30)))
        self.assertEqual(rows[-2]["event"], "app.stop")
        self.assertEqual(rows[-1]["event"], "app.start")
        self.assertNotEqual(rows[-1]["session"], rows[-2]["session"])
        with self.assertRaises(OSError):
            diagnostics.export(self.logs / "dafeiyu.log")
        self.assertEqual(rows, self.snapshot())

    def test_unavailable_storage_does_not_break_logging_or_create_an_empty_export(self):
        self.logs.touch()
        diagnostics.start(self.logs)
        diagnostics.record("app.ready")
        with self.assertRaises(OSError):
            diagnostics.export(self.target)
        self.assertFalse(self.target.exists())

    def test_both_characters_have_a_save_dialog_and_cancel_is_safe(self):
        diagnostics.start(self.logs)
        window = PetWindow()
        self.addCleanup(window.close)
        for character in ("dafeiyu", "penguin"):
            window.set_character(character)
            window.contextMenuEvent(None)
            menu = self.app.activePopupWidget()
            next(b for b in menu.findChildren(QPushButton) if b.text() == "设置").click()
            popup = window._settings_popup
            button = next(b for b in popup.findChildren(QPushButton) if b.text() == "导出诊断日志")
            filename = "" if character == "dafeiyu" else str(self.target)
            with patch("pet.window.QFileDialog.getSaveFileName", return_value=(filename, "")) as save:
                button.click()
                self.assertTrue(save.call_args.args[2].endswith(".log"))
                self.assertFalse(popup.isVisible())
                self.assertEqual(self.target.exists(), bool(filename))
        self.assertIn("menu.select", self.target.read_text("utf-8"))
