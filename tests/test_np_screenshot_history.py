"""История скриншотов и быстрые действия: портативность, приватность и регрессии."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtGui import QImage, QColor
from PySide6.QtWidgets import QApplication, QMessageBox

SOURCE = Path(__file__).resolve().parents[1] / "Other_dev" / "screenshot.py"
SPEC = importlib.util.spec_from_file_location("np_screenshot_history_under_test", SOURCE)
shot = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = shot
SPEC.loader.exec_module(shot)


def sample_image(color="#a422cc"):
    img = QImage(100, 80, QImage.Format_ARGB32)
    img.fill(QColor(color))
    return img


class HistoryStorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.cfg = patch.object(shot, "SCREENSHOT_HISTORY_SETTINGS",
                                self.folder / "Data" / "screenshot_history_settings.json")
        self.hist = patch.object(shot, "SCREENSHOT_HISTORY_DIR",
                                 self.folder / "Data" / "ScreenshotHistory")
        self.cfg.start()
        self.hist.start()
        self.addCleanup(self.cfg.stop)
        self.addCleanup(self.hist.stop)

    def test_history_and_quick_actions_disabled_by_default(self):
        self.assertEqual(shot.load_capture_preferences(),
                         {"quick_actions": False, "history_enabled": False,
                          "edit_after_capture": True,
                          "capture_target": "area", "capture_kind": "shot"})
        self.assertFalse(shot.SCREENSHOT_HISTORY_DIR.exists())

    def test_preferences_are_portable_and_written_atomically(self):
        self.assertTrue(shot.save_capture_preferences(
            {"quick_actions": True, "history_enabled": False}))
        self.assertEqual(shot.load_capture_preferences(),
                         {"quick_actions": True, "history_enabled": False,
                          "edit_after_capture": True,
                          "capture_target": "area", "capture_kind": "shot"})
        self.assertEqual(list(shot.SCREENSHOT_HISTORY_SETTINGS.parent.glob("*.tmp")), [])

    def test_broken_preferences_fail_closed_without_dropping_history(self):
        shot.SCREENSHOT_HISTORY_SETTINGS.parent.mkdir(parents=True)
        shot.SCREENSHOT_HISTORY_SETTINGS.write_text("{not json", encoding="utf-8")
        self.assertFalse(shot.load_capture_preferences()["history_enabled"])
        self.assertEqual(shot.SCREENSHOT_HISTORY_SETTINGS.read_text(encoding="utf-8"), "{not json")

    def test_capture_action_is_requested_and_target_restored_after_restarting_capture(self):
        self.assertTrue(shot.remember_capture_selection("ocr", "window"))
        self.assertEqual(shot.load_capture_preferences()["capture_kind"], "ocr")
        self.assertEqual(shot.load_capture_preferences()["capture_target"], "window")
        self.assertEqual(shot.preferred_capture_mode(shot.SelectionOverlay.MODE_SHOT),
                         shot.SelectionOverlay.MODE_WINDOW)
        self.assertEqual(shot.preferred_capture_mode(shot.SelectionOverlay.MODE_OCR),
                         shot.SelectionOverlay.MODE_OCR_WINDOW)
        self.assertEqual(shot.preferred_capture_mode(shot.SelectionOverlay.MODE_RECORD),
                         shot.SelectionOverlay.MODE_RECORD_WINDOW)
        self.assertEqual(shot.preferred_capture_mode(shot.SelectionOverlay.MODE_WINDOW),
                         shot.SelectionOverlay.MODE_WINDOW)

    def test_screen_target_is_persisted_with_all_actions(self):
        for kind in ("shot", "record", "ocr"):
            with self.subTest(kind=kind):
                self.assertTrue(shot.remember_capture_selection(kind, "screen"))
                self.assertEqual(shot.load_capture_preferences()["capture_target"], "screen")
                self.assertEqual(shot.preferred_capture_mode(shot.SelectionOverlay.MODE_SHOT), "screen")
                self.assertEqual(shot.preferred_capture_mode(shot.SelectionOverlay.MODE_RECORD), "record_screen")
                self.assertEqual(shot.preferred_capture_mode(shot.SelectionOverlay.MODE_OCR), "ocr_screen")

    def test_switching_target_preserves_action_and_other_preferences(self):
        self.assertTrue(shot.save_capture_preferences({
            "quick_actions": True, "history_enabled": True,
            "edit_after_capture": False,
            "capture_kind": "record", "capture_target": "area",
        }))
        self.assertTrue(shot.remember_capture_target("window"))
        self.assertEqual(shot.load_capture_preferences(), {
            "quick_actions": True, "history_enabled": True,
            "edit_after_capture": False,
            "capture_kind": "record", "capture_target": "window",
        })

    def test_editor_preference_round_trip_and_legacy_default(self):
        self.assertTrue(shot.load_capture_preferences()["edit_after_capture"])
        self.assertTrue(shot.save_capture_preferences({
            "edit_after_capture": False, "history_enabled": True,
            "capture_kind": "shot", "capture_target": "window",
        }))
        saved = shot.load_capture_preferences()
        self.assertFalse(saved["edit_after_capture"])
        self.assertTrue(saved["history_enabled"])
        self.assertEqual(saved["capture_target"], "window")
        self.assertTrue(shot.save_capture_preferences({
            **saved, "edit_after_capture": True,
        }))
        self.assertTrue(shot.load_capture_preferences()["edit_after_capture"])

    def test_invalid_saved_capture_choice_uses_defaults(self):
        shot.SCREENSHOT_HISTORY_SETTINGS.parent.mkdir(parents=True)
        shot.SCREENSHOT_HISTORY_SETTINGS.write_text(
            '{"capture_kind":"bad","capture_target":"bad"}', encoding="utf-8")
        self.assertEqual(shot.load_capture_preferences()["capture_kind"], "shot")
        self.assertEqual(shot.load_capture_preferences()["capture_target"], "area")
        self.assertFalse(shot.remember_capture_selection("bad", "area"))

    def test_capture_archive_is_unique_and_persists_without_automatic_deletion(self):
        first = shot.archive_screenshot(sample_image())
        second = shot.archive_screenshot(sample_image("#11ccbb"))
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertNotEqual(first, second)
        self.assertEqual(len(shot.screenshot_history_files()), 2)
        self.assertEqual(len(shot.screenshot_history_files(limit=1)), 1)
        self.assertEqual(shot.screenshot_history_files(limit=0), [])
        self.assertEqual(QImage(str(first)).pixelColor(0, 0).name(), "#a422cc")
        self.assertEqual(QImage(str(second)).pixelColor(0, 0).name(), "#11ccbb")
        self.assertTrue(first.exists())

    def test_history_metadata_round_trip_and_ocr_search(self):
        path = shot.archive_screenshot(sample_image(), kind="scroll", project="NPCore")
        self.assertIsNotNone(path)
        self.assertTrue(shot.update_history_metadata(
            path, favorite=True, tags=["ошибка", "инструкция"],
            category="Тестирование", ocr_text="Номер заказа 96121209"))
        metadata = shot.load_history_metadata(path)
        self.assertTrue(metadata["favorite"])
        self.assertEqual(metadata["kind"], "scroll")
        self.assertEqual(metadata["project"], "NPCore")
        self.assertIn("ошибка", metadata["tags"])
        self.assertIn("96121209", metadata["ocr_text"])

    def test_ocr_paragraphs_and_table_layout_are_preserved(self):
        payload = {"lines": [
            {"text": "Наименование Количество", "y": 0, "height": 10,
             "words": [{"text": "Наименование", "x": 0, "height": 10},
                       {"text": "Количество", "x": 220, "height": 10}]},
            {"text": "Шампунь 4", "y": 12, "height": 10,
             "words": [{"text": "Шампунь", "x": 0, "height": 10},
                       {"text": "4", "x": 220, "height": 10}]},
            {"text": "Итого 4", "y": 42, "height": 10,
             "words": [{"text": "Итого", "x": 0, "height": 10},
                       {"text": "4", "x": 220, "height": 10}]},
        ]}
        paragraphs = shot.format_ocr_paragraphs(payload)
        self.assertIn("Наименование Количество\nШампунь 4", paragraphs)
        self.assertIn("\n\nИтого 4", paragraphs)
        table = shot.ocr_layout_to_markdown_table(payload)
        self.assertIn("| Наименование | Количество |", table)
        self.assertIn("| Шампунь | 4 |", table)

    def test_failed_archive_does_not_leave_partial_image(self):
        with patch.object(shot, "save_image_atomically", return_value=False):
            self.assertIsNone(shot.archive_screenshot(sample_image()))
        self.assertEqual(shot.screenshot_history_files(), [])


class HistoryGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.hist = patch.object(shot, "SCREENSHOT_HISTORY_DIR",
                                 Path(self.tmp.name) / "ScreenshotHistory")
        self.hist.start()
        self.addCleanup(self.hist.stop)

    def test_history_open_copy_and_explicit_delete(self):
        image = sample_image()
        path = shot.archive_screenshot(image)
        launcher = Mock()
        dialog = shot.ScreenshotHistoryDialog(launcher)
        self.addCleanup(dialog.close)
        self.assertEqual(sum(dialog.items.item(i).data(shot.Qt.UserRole) is not None
                             for i in range(dialog.items.count())), 1)
        dialog.open_selected()
        launcher._open_editor_image.assert_called_once()
        self.assertEqual(launcher._open_editor_image.call_args.args[0].size(), image.size())
        dialog.copy_selected()
        self.assertEqual(QApplication.clipboard().image().size(), image.size())
        with patch.object(shot, "_question_ru", return_value=QMessageBox.No):
            dialog.delete_selected()
        self.assertTrue(path.exists())
        with patch.object(shot, "_question_ru", return_value=QMessageBox.Yes):
            dialog.delete_selected()
        self.assertFalse(path.exists())
        self.assertEqual(dialog.items.count(), 0)

    def test_history_group_headers_span_full_width_above_thumbnail_grid(self):
        first = shot.archive_screenshot(sample_image(), project="NPCore")
        second = shot.archive_screenshot(sample_image("#11ccbb"), project="NPCore")
        dialog = shot.ScreenshotHistoryDialog(Mock())
        self.addCleanup(dialog.close)
        dialog.resize(1100, 720)
        dialog.show()
        self.app.processEvents()
        dialog.group_filter.setCurrentIndex(
            dialog.group_filter.findData("project"))
        headers = [
            dialog.items.item(i)
            for i in range(dialog.items.count())
            if dialog.items.item(i).data(
                shot.ScreenshotHistoryListWidget.HEADER_ROLE) is True
        ]
        thumbnails = [
            dialog.items.item(i)
            for i in range(dialog.items.count())
            if dialog.items.item(i).data(shot.Qt.UserRole)
        ]
        self.assertEqual(len(headers), 1)
        self.assertEqual(headers[0].text(), "NPCore")
        self.assertGreaterEqual(
            headers[0].sizeHint().width(),
            dialog.items.viewport().width() - 20)
        self.assertEqual(len(thumbnails), 2)
        self.assertEqual(thumbnails[0].sizeHint().width(), 190)
        self.assertFalse(dialog.items.gridSize().isValid())
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)

    def test_history_group_header_resizes_with_dialog(self):
        shot.archive_screenshot(sample_image(), project="NPCore")
        dialog = shot.ScreenshotHistoryDialog(Mock())
        self.addCleanup(dialog.close)
        dialog.show()
        dialog.resize(1200, 760)
        self.app.processEvents()
        header = next(
            dialog.items.item(i)
            for i in range(dialog.items.count())
            if dialog.items.item(i).data(
                shot.ScreenshotHistoryListWidget.HEADER_ROLE) is True)
        self.assertGreaterEqual(
            header.sizeHint().width(),
            dialog.items.viewport().width() - 20)

    def test_history_card_shows_capture_time_and_keeps_full_filename_in_tooltip(self):
        path = shot.archive_screenshot(sample_image())
        dialog = shot.ScreenshotHistoryDialog(Mock())
        self.addCleanup(dialog.close)
        entry = next(
            dialog.items.item(i)
            for i in range(dialog.items.count())
            if dialog.items.item(i).data(shot.Qt.UserRole))
        match = shot.re.search(
            r"_(\d{8})_(\d{6})(?:_|$)", path.stem)
        self.assertIsNotNone(match)
        stamp = match.group(2)
        self.assertEqual(
            entry.text(),
            f"{stamp[:2]}:{stamp[2:4]}:{stamp[4:6]}")
        self.assertIn(path.name, entry.toolTip())

    def test_history_cards_show_type_badges_for_all_capture_kinds(self):
        kinds = {
            "shot": "Снимок",
            "quick": "Быстрый захват",
            "scroll": "Длинный скриншот",
            "window": "Окно",
        }
        for kind in kinds:
            self.assertIsNotNone(shot.archive_screenshot(
                sample_image("#11ccbb"), kind=kind))
        dialog = shot.ScreenshotHistoryDialog(Mock())
        self.addCleanup(dialog.close)
        found = {}
        for index in range(dialog.items.count()):
            item = dialog.items.item(index)
            kind = item.data(shot.ScreenshotHistoryListWidget.KIND_ROLE)
            if kind:
                found[kind] = (
                    item.data(shot.ScreenshotHistoryListWidget.KIND_LABEL_ROLE),
                    dialog.items.itemWidget(item).badge_label.text())
        self.assertEqual(found, {
            kind: (label, label) for kind, label in kinds.items()
        })

    def test_quick_capture_is_stored_as_quick_type_and_filterable(self):
        quick_path = shot.archive_screenshot(sample_image(), kind="quick")
        shot.archive_screenshot(sample_image("#11ccbb"), kind="shot")
        dialog = shot.ScreenshotHistoryDialog(Mock())
        self.addCleanup(dialog.close)
        dialog.type_filter.setCurrentIndex(
            dialog.type_filter.findData("quick"))
        paths = [
            dialog.items.item(i).data(shot.Qt.UserRole)
            for i in range(dialog.items.count())
            if dialog.items.item(i).data(shot.Qt.UserRole)
        ]
        self.assertEqual(paths, [str(quick_path)])
        self.assertEqual(
            shot.load_history_metadata(quick_path)["kind"], "quick")

    def test_history_dialog_filters_by_type_favorite_and_ocr_text(self):
        path = shot.archive_screenshot(sample_image(), kind="scroll", project="NPCore")
        shot.update_history_metadata(path, favorite=True, ocr_text="Счёт-фактура")
        dialog = shot.ScreenshotHistoryDialog(Mock())
        self.addCleanup(dialog.close)
        dialog.search_input.setText("счёт")
        paths = [dialog.items.item(i).data(shot.Qt.UserRole)
                 for i in range(dialog.items.count())
                 if dialog.items.item(i).data(shot.Qt.UserRole)]
        self.assertEqual(paths, [str(path)])
        dialog.type_filter.setCurrentIndex(dialog.type_filter.findData("shot"))
        self.assertEqual(dialog.items.count(), 0)
        dialog.type_filter.setCurrentIndex(dialog.type_filter.findData("scroll"))
        dialog.favorites_only.setChecked(True)
        paths = [dialog.items.item(i).data(shot.Qt.UserRole)
                 for i in range(dialog.items.count())
                 if dialog.items.item(i).data(shot.Qt.UserRole)]
        self.assertEqual(paths, [str(path)])
        dialog.group_filter.setCurrentIndex(dialog.group_filter.findData("project"))
        self.assertIn("NPCore", dialog.items.item(0).text())

    def test_rejects_history_path_outside_capture_directory(self):
        path = shot.archive_screenshot(sample_image())
        outside = Path(self.tmp.name) / "outside.png"
        outside.write_bytes(path.read_bytes())
        dialog = shot.ScreenshotHistoryDialog(Mock())
        self.addCleanup(dialog.close)
        dialog.items.currentItem().setData(shot.Qt.UserRole, str(outside))
        self.assertIsNone(dialog._selected_path())
        with patch.object(shot, "_question_ru") as question:
            dialog.delete_selected()
        question.assert_not_called()
        self.assertTrue(outside.exists())

    def test_quick_actions_editor_keeps_original_image(self):
        launcher = Mock()
        image = sample_image()
        panel = shot.ScreenshotQuickActionsDialog(image, launcher)
        panel.edit_image()
        launcher._open_editor_image.assert_called_once()
        self.assertEqual(launcher._open_editor_image.call_args.args[0].size(), image.size())

    def test_quick_actions_can_store_image_without_enabling_auto_history(self):
        launcher = Mock()
        panel = shot.ScreenshotQuickActionsDialog(sample_image(), launcher)
        panel.to_history()
        self.assertEqual(len(shot.screenshot_history_files()), 1)
        launcher.open_history.assert_called_once()

    def test_quick_actions_do_not_duplicate_an_already_archived_capture(self):
        launcher = Mock()
        image = sample_image()
        original = shot.archive_screenshot(image)
        panel = shot.ScreenshotQuickActionsDialog(image, launcher, history_path=original)
        panel.to_history()
        self.assertEqual(shot.screenshot_history_files(), [original])
        launcher.open_history.assert_called_once()


class CaptureRoutingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = patch.object(shot, "SCREENSHOT_HISTORY_SETTINGS",
                                Path(self.tmp.name) / "preferences.json")
        self.hist = patch.object(shot, "SCREENSHOT_HISTORY_DIR",
                                 Path(self.tmp.name) / "ScreenshotHistory")
        self.cfg.start()
        self.hist.start()
        self.addCleanup(self.cfg.stop)
        self.addCleanup(self.hist.stop)
        with patch.object(shot.Launcher, "_install_global_hotkey"):
            self.launcher = shot.Launcher()
        self.addCleanup(self.close_launcher)

    def close_launcher(self):
        self.launcher._real_quit = True
        self.launcher.close()

    def test_overlay_button_changes_both_saved_action_and_target(self):
        with patch.object(shot.SelectionOverlay, "mode_enabled", return_value=True):
            overlay = shot.SelectionOverlay(frozen=False, switchable=True,
                                            mode=shot.SelectionOverlay.MODE_SHOT)
            try:
                overlay.set_capture_kind("ocr")
                self.assertEqual(shot.load_capture_preferences()["capture_kind"], "ocr")
                overlay.toggle_target()
                self.assertEqual(shot.load_capture_preferences()["capture_target"], "window")
                overlay.toggle_mode()
                self.assertEqual(shot.load_capture_preferences()["capture_kind"], "shot")
            finally:
                overlay.dispose()

    def test_printscreen_and_shift_printscreen_start_in_requested_mode(self):
        modes = []

        def record_initial_mode(overlay):
            modes.append(overlay.mode)
            self.assertTrue(overlay.switchable)
            # Selecting either action must not poison the next ordinary capture.
            overlay.choose_bar_button("kind:record")
            self.assertEqual(overlay.capture_kind(), "record")
            overlay.choose_bar_button("kind:ocr")
            self.assertEqual(overlay.capture_kind(), "ocr")
            return None

        # Use the actual callbacks registered by the launcher.
        with patch.object(shot.sys, "platform", "win32"), \
             patch.object(shot, "_WinHotkey") as hotkey:
            self.launcher._install_global_hotkey()
        _, normal, ocr = hotkey.call_args.args

        with patch.object(shot, "_run_selection", side_effect=record_initial_mode), \
             patch.object(shot.SelectionOverlay, "mode_enabled", return_value=True), \
             patch.object(shot, "list_capturable_windows", return_value=[]), \
             patch.object(shot.QTimer, "singleShot", side_effect=lambda delay, cb: cb()):
            for previous_kind in ("ocr", "record"):
                shot.remember_capture_selection(previous_kind, "window")
                normal()
                ocr()
                normal()
        self.assertEqual(modes, ["window", "ocr_window", "window"] * 2)

    def test_normal_printscreen_still_opens_editor_and_does_not_archive(self):
        with patch.object(shot, "run_capture_flow", return_value=sample_image()), \
             patch.object(self.launcher, "_open_editor_image") as editor:
            self.launcher._capture(shot.SelectionOverlay.MODE_SHOT)
        editor.assert_called_once()
        self.assertFalse(shot.SCREENSHOT_HISTORY_DIR.exists())

    def test_opt_in_history_stores_original_and_keeps_editor(self):
        self.launcher._capture_preferences["history_enabled"] = True
        with patch.object(shot, "run_capture_flow", return_value=sample_image()), \
             patch.object(self.launcher, "_open_editor_image") as editor:
            self.launcher._capture(shot.SelectionOverlay.MODE_WINDOW)
        editor.assert_called_once()
        self.assertEqual(len(shot.screenshot_history_files()), 1)

    def test_history_toggle_is_visible_in_launcher_and_controls_autosave(self):
        self.assertFalse(self.launcher.history_enabled_check.isChecked())
        self.assertEqual(
            self.launcher.history_enabled_check.objectName(),
            "np_history_enabled_toggle")
        self.launcher.history_enabled_check.setChecked(True)
        self.assertTrue(shot.load_capture_preferences()["history_enabled"])
        self.assertTrue(self.launcher._capture_preferences["history_enabled"])
        if hasattr(self.launcher, "act_tray_history_enabled"):
            self.assertTrue(self.launcher.act_tray_history_enabled.isChecked())
        with patch.object(shot, "run_capture_flow", return_value=sample_image()), \
             patch.object(self.launcher, "_open_editor_image"):
            self.launcher._capture(shot.SelectionOverlay.MODE_SHOT)
        self.assertEqual(len(shot.screenshot_history_files()), 1)
        self.launcher.history_enabled_check.setChecked(False)
        self.assertFalse(shot.load_capture_preferences()["history_enabled"])

    def test_history_refreshes_after_normal_and_quick_captures(self):
        self.launcher.history_enabled_check.setChecked(True)
        history = shot.ScreenshotHistoryDialog(self.launcher)
        self.addCleanup(history.close)
        self.launcher._history_dialog = history
        with patch.object(history, "isVisible", return_value=True), \
             patch.object(history, "refresh", wraps=history.refresh) as refresh, \
             patch.object(self.launcher, "_open_editor_image"):
            self.launcher._handle_captured_image(sample_image())
            self.assertEqual(refresh.call_count, 1)
            self.launcher._quick_finish_image(sample_image("#11ccbb"), "copy")
            self.assertEqual(refresh.call_count, 2)
        paths = [history.items.item(i).data(shot.Qt.UserRole)
                 for i in range(history.items.count())
                 if history.items.item(i).data(shot.Qt.UserRole)]
        self.assertEqual(len(paths), 2)
        kinds = {
            shot.load_history_metadata(Path(path))["kind"]
            for path in paths
        }
        self.assertEqual(kinds, {"shot", "quick"})

    def test_external_clipboard_image_is_archived_when_enabled(self):
        self.launcher.history_enabled_check.setChecked(True)
        image = sample_image("#1177aa")
        QApplication.clipboard().setImage(image)
        self.launcher._clipboard_history_timer.stop()
        self.launcher._archive_clipboard_image()
        paths = shot.screenshot_history_files()
        self.assertEqual(len(paths), 1)
        self.assertEqual(
            QImage(str(paths[0])).pixelColor(3, 4).name(), "#1177aa")

    def test_external_clipboard_text_is_not_archived(self):
        self.launcher.history_enabled_check.setChecked(True)
        QApplication.clipboard().setText("Обычный текст")
        self.launcher._clipboard_history_timer.stop()
        self.launcher._archive_clipboard_image()
        self.assertEqual(shot.screenshot_history_files(), [])

    def test_internal_capture_is_not_archived_twice_by_clipboard_watcher(self):
        self.launcher.history_enabled_check.setChecked(True)
        image = sample_image("#11ccbb")
        with patch.object(self.launcher, "_open_editor_image"):
            self.launcher._handle_captured_image(image)
        self.launcher._clipboard_history_timer.stop()
        self.launcher._archive_clipboard_image()
        self.assertEqual(len(shot.screenshot_history_files()), 1)

    def test_manual_history_import_uses_current_clipboard_image(self):
        image = sample_image("#aa2277")
        QApplication.clipboard().setImage(image)
        launcher = Mock()
        launcher._archive_capture.return_value = (
            Path(self.tmp.name) / "imported.png")
        dialog = shot.ScreenshotHistoryDialog(launcher)
        self.addCleanup(dialog.close)
        with patch.object(shot.QMessageBox, "information"):
            dialog.import_clipboard()
        launcher._archive_capture.assert_called_once()
        imported, kind = launcher._archive_capture.call_args.args
        self.assertEqual(imported.pixelColor(2, 3).name(), "#aa2277")
        self.assertEqual(kind, "shot")

    def test_quick_actions_opt_in_does_not_open_editor_automatically(self):
        self.launcher._capture_preferences["quick_actions"] = True
        with patch.object(shot, "run_capture_flow", return_value=sample_image()), \
             patch.object(self.launcher, "_open_editor_image") as editor:
            self.launcher._capture(shot.SelectionOverlay.MODE_SHOT)
        editor.assert_not_called()
        self.assertIsNotNone(self.launcher._quick_panel)
        self.launcher._quick_panel.close()

    def test_editor_checkbox_disables_editor_and_keeps_clipboard(self):
        self.assertTrue(self.launcher.edit_after_capture_check.isChecked())
        self.launcher.edit_after_capture_check.setChecked(False)
        self.assertFalse(shot.load_capture_preferences()["edit_after_capture"])
        image = sample_image()
        with patch.object(shot, "run_capture_flow", return_value=image), \
             patch.object(self.launcher, "_open_editor_image") as editor:
            self.launcher._capture(shot.SelectionOverlay.MODE_SHOT)
        editor.assert_not_called()
        self.assertEqual(QApplication.clipboard().image().size(), image.size())
        self.assertIsNone(self.launcher._quick_panel)
        self.assertFalse(shot.SCREENSHOT_HISTORY_DIR.exists())
        self.launcher.edit_after_capture_check.setChecked(True)
        self.assertTrue(shot.load_capture_preferences()["edit_after_capture"])
        with patch.object(shot, "run_capture_flow", return_value=image), \
             patch.object(self.launcher, "_open_editor_image") as editor:
            self.launcher._capture(shot.SelectionOverlay.MODE_SHOT)
        editor.assert_called_once()

    def test_disabled_editor_keeps_history_and_quick_actions_independent(self):
        self.launcher._set_capture_preference("edit_after_capture", False)
        self.launcher._set_capture_preference("history_enabled", True)
        image = sample_image()
        with patch.object(shot, "run_capture_flow", return_value=image), \
             patch.object(self.launcher, "_open_editor_image") as editor:
            self.launcher._capture(shot.SelectionOverlay.MODE_WINDOW)
        editor.assert_not_called()
        self.assertEqual(len(shot.screenshot_history_files()), 1)

        self.launcher._set_capture_preference("quick_actions", True)
        with patch.object(shot, "run_capture_flow", return_value=image), \
             patch.object(self.launcher, "_open_editor_image") as editor:
            self.launcher._capture(shot.SelectionOverlay.MODE_SHOT)
        editor.assert_not_called()
        self.assertIsNotNone(self.launcher._quick_panel)
        self.launcher._quick_panel.close()

    def test_capture_from_open_editor_respects_shared_preference(self):
        self.launcher._set_capture_preference("edit_after_capture", False)
        editor = shot.EditorWindow(sample_image())
        self.addCleanup(editor.close)
        image = sample_image("#11ccbb")
        with patch.object(shot, "_find_launcher", return_value=self.launcher), \
             patch.object(shot, "run_capture_flow", return_value=image), \
             patch.object(self.launcher, "_handle_captured_image") as handle:
            editor._do_capture()
        handle.assert_called_once_with(image)

    def test_cancelled_capture_creates_no_history(self):
        self.launcher._capture_preferences.update(
            {"quick_actions": True, "history_enabled": True})
        with patch.object(shot, "run_capture_flow", return_value=None), \
             patch.object(self.launcher, "_open_editor_image") as editor:
            self.launcher._capture(shot.SelectionOverlay.MODE_SHOT)
        editor.assert_not_called()
        self.assertFalse(shot.SCREENSHOT_HISTORY_DIR.exists())


if __name__ == "__main__":
    unittest.main()
