"""The diary and chat share stills from the desktop animations."""
import os
import unittest
from unittest.mock import patch
from zipfile import BadZipFile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from pet.explore import exploration_ui as ui


class PanelPortraitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        ui._sprite.cache_clear()
        self.addCleanup(ui._sprite.cache_clear)

    def test_widget_sizes_alpha_and_cache(self):
        for phase, size in (("avatar", 30), ("avatar", 36), ("avatar", 37),
                            ("idle", 52), ("thinking", 87), ("reading", 70), ("wave", 74)):
            with self.subTest(phase=phase, size=size):
                widget = ui.character(phase, size)
                self.assertEqual(widget.accessibleName(), "大肥鱼")
                art = ui._sprite(phase, size)
                self.assertFalse(widget.pixmap().isNull())
                self.assertEqual(art.width(), size * 2)
                self.assertEqual(art.deviceIndependentSize().toSize(), widget.size())
                self.assertEqual(art.pixelColor(0, 0).alpha(), 0)
                self.assertGreater(art.pixelColor(size, size).alpha(), 200)
                self.assertIs(art, ui._sprite(phase, size))

    def test_missing_reading_animation_uses_new_idle_portrait(self):
        idle = ui._sprite("idle", 70)
        self.assertNotEqual(idle, ui._sprite("reading", 70))
        ui._sprite.cache_clear()
        archive = ui.zipfile.ZipFile
        def missing_read(path):
            if path.name == "read.zip":
                raise BadZipFile()
            return archive(path)
        with patch.object(ui.zipfile, "ZipFile", missing_read):
            self.assertEqual(ui._sprite("reading", 70), idle)
