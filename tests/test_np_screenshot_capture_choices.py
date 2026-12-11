"""Выбор действия и источника захвата NP Screenshot: две независимые группы."""
import importlib.util
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QRect
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

SOURCE = Path(__file__).resolve().parents[1] / "Other_dev" / "screenshot.py"
SPEC = importlib.util.spec_from_file_location("np_screenshot_capture_choices", SOURCE)
shot = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = shot
SPEC.loader.exec_module(shot)


class ActionTargetMapTests(unittest.TestCase):
    def test_all_nine_action_target_combinations(self):
        overlay = object.__new__(shot.SelectionOverlay)
        for kind, target, mode in (
            ("shot", "area", "shot"),
            ("shot", "window", "window"),
            ("record", "area", "record"),
            ("record", "window", "record_window"),
            ("ocr", "area", "ocr"),
            ("ocr", "window", "ocr_window"),
            ("shot", "screen", "screen"),
            ("record", "screen", "record_screen"),
            ("ocr", "screen", "ocr_screen"),
        ):
            with self.subTest(kind=kind, target=target):
                self.assertEqual(overlay.mode_for_choice(kind, target), mode)
                overlay.mode = mode
                self.assertEqual(overlay.capture_kind(), kind)
                self.assertEqual(overlay.capture_target(), target)

    def test_unsupported_choices_are_disabled(self):
        overlay = object.__new__(shot.SelectionOverlay)
        overlay.mode = overlay.MODE_SHOT
        overlay.record_available = False
        self.assertFalse(overlay.capture_button_enabled("kind:record"))
        with patch.object(shot.sys, "platform", "linux"):
            self.assertFalse(overlay.capture_button_enabled("target:window"))
            self.assertFalse(overlay.capture_button_enabled("kind:ocr"))
        self.assertFalse(overlay.capture_button_enabled("invalid:mode"))


class CaptureChoicesGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def make_overlay(self, mode="shot", ffmpeg=True):
        with patch.object(shot, "list_capturable_windows", return_value=[]):
            return shot.SelectionOverlay(
                frozen=False, switchable=True, mode=mode,
                record_available=ffmpeg,
            )

    def test_global_hotkey_bridge_routes_tab_and_shift_tab_to_separate_groups(self):
        overlay = Mock()
        bridge = shot._HookBridge(lambda: None)
        with patch.object(shot.SelectionOverlay, "active", overlay):
            bridge._on_overlay_key(shot.VK_TAB)
            bridge._on_overlay_key(-shot.VK_TAB)
        overlay.toggle_mode.assert_called_once_with()
        overlay.toggle_target.assert_called_once_with()
        overlay._cancel.assert_not_called()

    def test_area_and_window_are_always_visible_and_area_selected_by_default(self):
        overlay = self.make_overlay()
        try:
            pane = next(p for p in overlay._panes if p.has_bar)
            bar, buttons, _ = pane._bar_layout()
            keys = [key for key, _ in buttons]
            self.assertEqual(keys, [
                "kind:shot", "kind:record", "kind:ocr",
                "target:area", "target:window", "target:screen",
            ])
            self.assertTrue(bar.width() > 0)
            self.assertEqual(overlay.capture_kind(), "shot")
            self.assertEqual(overlay.capture_target(), "area")
            self.assertIn("Область", overlay._BAR_LABELS["target:area"])
            self.assertIn("Окно", overlay._BAR_LABELS["target:window"])
            positions = {key: rect for key, rect in buttons}
            self.assertLess(positions["target:area"].right(),
                            positions["target:window"].left())
            self.assertLess(positions["target:window"].right(), positions["target:screen"].left())
            self.assertTrue(overlay.capture_button_enabled("target:screen"))
            self.assertIn("Экран", overlay.bar_label("target:screen"))
            self.assertEqual(pane._bar_hit(positions["target:screen"].center()), "target:screen")
            self.assertEqual(
                pane._bar_hit(positions["target:area"].center()), "target:area")
            self.assertEqual(
                pane._bar_hit(positions["target:window"].center()), "target:window")
        finally:
            overlay.dispose()

    def test_switch_action_without_resetting_target_and_switch_target_without_action(self):
        overlay = self.make_overlay()
        try:
            with patch.object(shot.sys, "platform", "win32"):
                overlay.choose_bar_button("target:window")
                self.assertEqual(overlay.mode, "window")
                overlay.choose_bar_button("kind:record")
                self.assertEqual(overlay.mode, "record_window")
                overlay.choose_bar_button("target:area")
                self.assertEqual(overlay.mode, "record")
                overlay.choose_bar_button("kind:shot")
                self.assertEqual(overlay.mode, "shot")
                overlay.choose_bar_button("kind:ocr")
                self.assertEqual(overlay.mode, "ocr")
                overlay.choose_bar_button("target:window")
                self.assertEqual(overlay.mode, "ocr_window")
                overlay.choose_bar_button("kind:shot")
                self.assertEqual(overlay.mode, "window")
        finally:
            overlay.dispose()

    def test_ratio_button_cycles_fixed_aspect_ratios_and_selection_snaps_to_windows(self):
        overlay = self.make_overlay()
        try:
            overlay.choose_bar_button("ratio")
            self.assertAlmostEqual(overlay.aspect_ratio, 16 / 9)
            overlay.choose_bar_button("ratio")
            self.assertAlmostEqual(overlay.aspect_ratio, 4 / 3)
            overlay.choose_bar_button("ratio")
            self.assertEqual(overlay.aspect_ratio, 1.0)
            overlay.choose_bar_button("ratio")
            self.assertIsNone(overlay.aspect_ratio)

            overlay._windows = [shot.CapturableWindow(
                "Окно", QRect(100, 100, 400, 300), 123)]
            overlay._origin_g = QPoint(10, 10)
            overlay._on_move(QPoint(96, 97))
            self.assertEqual(overlay._current_g, QPoint(100, 100))

            overlay.aspect_ratio = 1.0
            overlay._origin_g = QPoint(10, 10)
            overlay._on_move(QPoint(70, 90))
            self.assertEqual(abs(overlay._current_g.x() - 10),
                             abs(overlay._current_g.y() - 10))
        finally:
            overlay.dispose()

    def test_tab_cycles_action_and_shift_tab_cycles_target(self):
        overlay = self.make_overlay()
        try:
            with patch.object(shot.sys, "platform", "win32"):
                overlay.toggle_mode()
                self.assertEqual(overlay.mode, "record")
                overlay.toggle_target()
                self.assertEqual(overlay.mode, "record_window")
                overlay.toggle_mode()
                self.assertEqual(overlay.mode, "ocr_window")
                overlay.toggle_mode()
                self.assertEqual(overlay.mode, "window")
                overlay.toggle_target()
                self.assertEqual(overlay.mode, "screen")
                overlay.toggle_mode()
                self.assertEqual(overlay.mode, "record_screen")
                overlay.toggle_mode()
                self.assertEqual(overlay.mode, "ocr_screen")
                overlay.toggle_mode()
                self.assertEqual(overlay.mode, "screen")
                overlay.toggle_target()
                self.assertEqual(overlay.mode, "shot")
        finally:
            overlay.dispose()

    def test_recording_unavailable_does_not_allow_switching_to_record(self):
        overlay = self.make_overlay(ffmpeg=False)
        try:
            with patch.object(shot.sys, "platform", "win32"):
                overlay.choose_bar_button("kind:record")
                self.assertEqual(overlay.mode, "shot")
                overlay.toggle_mode()
                self.assertEqual(overlay.mode, "ocr")
                overlay.toggle_target()
                self.assertEqual(overlay.mode, "ocr_window")
        finally:
            overlay.dispose()

    def test_screenshot_record_and_ocr_choose_corresponding_output(self):
        img = QImage(20, 20, QImage.Format_ARGB32)
        img.fill(0xFFFFFFFF)
        area = QRect(10, 15, 400, 300)

        def init_overlay(self, *args, **kwargs):
            self.mode = kwargs["mode"]
            self.selected_window_hwnd = 101
            self.selected_window_title = "Контрольное окно"
            self._panes = []

        scenarios = [
            ("shot", "image"),
            ("window", "image"),
            ("record", "record_area"),
            ("record_window", "record_window"),
            ("ocr", "ocr"),
            ("ocr_window", "ocr"),
            ("screen", "image"),
            ("record_screen", "record_area"),
            ("ocr_screen", "ocr"),
        ]
        for mode, expected in scenarios:
            with self.subTest(mode=mode), \
                 patch.object(shot.SelectionOverlay, "__init__", init_overlay), \
                 patch.object(shot.SelectionOverlay, "shots", return_value=[]), \
                 patch.object(shot.SelectionOverlay, "dispose"), \
                 patch.object(shot, "_run_selection", return_value=area), \
                 patch.object(shot, "preferred_capture_mode", side_effect=lambda mode: mode), \
                 patch.object(shot, "remember_capture_selection"), \
                 patch.object(shot, "ffmpeg_path", return_value="ffmpeg.exe"), \
                 patch.object(shot, "compose_region_from_shots", return_value=img), \
                 patch.object(shot, "_begin_recording") as record, \
                 patch.object(shot, "start_ocr") as ocr:
                result = shot.run_capture_flow(mode)
                if expected == "image":
                    self.assertIs(result, img)
                    record.assert_not_called()
                    ocr.assert_not_called()
                elif expected == "record_area":
                    self.assertIsNone(result)
                    record.assert_called_once_with(area, None)
                    ocr.assert_not_called()
                elif expected == "record_window":
                    self.assertIsNone(result)
                    record.assert_called_once_with(
                        area, None, window_hwnd=101, window_title="Контрольное окно")
                    ocr.assert_not_called()
                else:
                    self.assertIsNone(result)
                    record.assert_not_called()
                    ocr.assert_called_once_with(img, None)


    def test_screen_hover_and_click_select_only_monitor_under_cursor(self):
        overlay = self.make_overlay()
        left = QRect(-1920, -180, 1920, 1080)
        right = QRect(0, 0, 1280, 720)
        def screen_at(point):
            for rect in (left, right):
                if rect.contains(point):
                    return SimpleNamespace(geometry=lambda rect=rect: QRect(rect))
            return None
        try:
            with patch.object(shot.QGuiApplication, "screenAt", side_effect=screen_at), \
                 patch.object(shot, "remember_capture_selection"), \
                 patch.object(overlay, "hide") as hide:
                overlay.choose_bar_button("target:screen")
                self.assertEqual(overlay.mode, "screen")
                overlay._on_screen_hover(QPoint(-1000, 100))
                self.assertEqual(overlay._hover_screen_g, left)
                overlay._on_screen_hover(QPoint(500, 300))
                self.assertEqual(overlay._hover_screen_g, right)
                overlay._on_screen_hover(QPoint(5000, 5000))
                self.assertIsNone(overlay._hover_screen_g)
                overlay.selection_made = Mock()
                overlay._on_pick_screen(QPoint(5000, 5000))
                overlay.selection_made.assert_not_called()
                hide.assert_not_called()
                overlay._on_pick_screen(QPoint(-1000, 100))
                overlay.selection_made.assert_called_once_with(left)
                hide.assert_called_once()
                self.assertIsNone(overlay._origin_g)
                self.assertIsNone(overlay._hover_screen_g)
        finally:
            overlay.dispose()

    def test_screen_selection_ignores_aspect_ratio_and_preserves_area_ratio(self):
        overlay = self.make_overlay()
        try:
            with patch.object(shot, "remember_capture_selection"):
                overlay.cycle_aspect_ratio()
                self.assertAlmostEqual(overlay.aspect_ratio, 16 / 9)
                overlay.choose_bar_button("target:screen")
                self.assertFalse(overlay.capture_button_enabled("ratio"))
                overlay.cycle_aspect_ratio()
                self.assertAlmostEqual(overlay.aspect_ratio, 16 / 9)
                self.assertIn("монитор", overlay.bar_hint())
                overlay.choose_bar_button("target:area")
                self.assertIn("16:9", overlay.bar_hint())
        finally:
            overlay.dispose()

    def test_target_shortcut_skips_unsupported_window_on_linux(self):
        overlay = self.make_overlay()
        try:
            with patch.object(shot.sys, "platform", "linux"), \
                 patch.object(shot, "remember_capture_selection"):
                overlay.toggle_target()
                self.assertEqual(overlay.mode, "screen")
                overlay.toggle_target()
                self.assertEqual(overlay.mode, "shot")
        finally:
            overlay.dispose()


if __name__ == "__main__":
    unittest.main()
