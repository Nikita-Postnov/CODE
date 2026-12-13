from __future__ import annotations

import ast
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "Other_dev" / "Language_indicator.py"
CODE = SOURCE.read_text(encoding="utf-8")


def load_pure_config():
    """Run pure settings in isolation: no Windows API or Qt GUI required."""
    tree = ast.parse(CODE, filename=str(SOURCE))
    selected = {"AppConfig", "_read_config_dict", "_parse_config", "_save_config", "_load_config",
                "small_indicator_width", "caps_notification_needed", "read_lock_states",
                "color_contrast", "color_contrast_warnings"}
    assignments = {"_BOOL_SETTINGS", "_COLOR_SETTINGS", "_INT_RANGES", "_FLOAT_RANGES"}
    nodes = []
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name in selected:
            nodes.append(node)
        elif isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id in assignments for t in node.targets
        ):
            nodes.append(node)
    ns = {
        "__name__": __name__, "dataclass": dataclass, "fields": fields,
        "replace": replace, "asdict": asdict, "Path": Path, "json": json,
        "os": os, "re": re, "shutil": shutil, "logging": logging,
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SOURCE), "exec"), ns)
    return ns


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.cfg = load_pure_config()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        folder = Path(self.temp.name)
        self.cfg["DATA_DIR"] = folder
        self.cfg["CONFIG_FILE"] = folder / "language_indicator_settings.json"

    def test_defaults(self):
        config = self.cfg["AppConfig"]()
        self.assertTrue(config.popup_enabled)
        self.assertFalse(config.popup_on_focus_change)
        self.assertTrue(config.indicators_visible)
        self.assertEqual(config.placement_mode, "taskbar")
        self.assertLessEqual(config.update_interval_ms, 100)

    def test_default_palette_is_consistent_and_readable(self):
        config = self.cfg["AppConfig"]()
        self.assertEqual(config.ru_text_color, "#FFFFFF")
        self.assertEqual(config.en_text_color, "#55AAFF")
        self.assertEqual(config.ru_popup_bg, config.ru_text_color)
        self.assertEqual(config.en_popup_bg, config.en_text_color)
        self.assertEqual(config.popup_text_color, "#000000")
        self.assertEqual(self.cfg["color_contrast_warnings"](config), [])
        self.assertEqual(self.cfg["color_contrast_warnings"](
            replace(config, show_caps_lock=True, show_num_lock=True)), [])

    def test_color_contrast_known_values_and_symmetry(self):
        contrast = self.cfg["color_contrast"]
        self.assertAlmostEqual(contrast("#FFFFFF", "#FFFFFF"), 1.0)
        self.assertAlmostEqual(contrast("#000000", "#FFFFFF"), 21.0)
        self.assertAlmostEqual(contrast("#FFFFFF", "#777777"), 4.478, places=2)
        self.assertAlmostEqual(contrast("#55AAFF", "#000000"),
                               contrast("#000000", "#55AAFF"))
        self.assertLess(contrast("#FFFFFF", "#55AAFF"), 4.5)

    def test_color_warnings_cover_shared_popup_and_tray(self):
        base = self.cfg["AppConfig"]()
        warning = self.cfg["color_contrast_warnings"]
        bad_popup = replace(base, popup_text_color="#FFFFFF")
        result = warning(bad_popup, "popup_text_color")
        self.assertEqual(len(result), 3)
        self.assertIn("Большой RU: 1.00:1", result)
        self.assertTrue(all(item.startswith("Большой") for item in result))
        bad_tray = replace(base, tray_icon_bg_color="#FFFFFF")
        self.assertEqual(len(warning(bad_tray, "tray_icon_bg_color")), 3)
        self.assertEqual(warning(bad_popup, "ru_text_color"), [])

    def test_color_warnings_cover_optional_locks(self):
        base = self.cfg["AppConfig"]()
        warning = self.cfg["color_contrast_warnings"]
        changed = replace(base, small_bg_color="#FFFFFF", show_num_lock=True)
        result = warning(changed, "small_bg_color")
        self.assertTrue(any(x.startswith("CAPS / NUM включён") for x in result))
        self.assertTrue(any(x.startswith("CAPS / NUM выключен") for x in result))
        self.assertFalse(any(x.startswith("CAPS / NUM") for x in
                             warning(replace(changed, show_num_lock=False), "small_bg_color")))

    def test_existing_custom_palette_not_migrated(self):
        base = self.cfg["AppConfig"]()
        custom = replace(base, ru_text_color="#FFFF00", en_text_color="#00FFFF",
                         popup_text_color="#FFFFFF", ru_popup_bg="#FFFFFF",
                         unknown_popup_bg="#404040", show_num_lock=True)
        self.assertTrue(self.cfg["_save_config"](custom))
        self.assertEqual(self.cfg["_load_config"](), custom)
        self.assertTrue(self.cfg["color_contrast_warnings"](custom))

    def test_keyboard_status_settings_are_opt_in_and_portable(self):
        base = self.cfg["AppConfig"]()
        self.assertFalse(base.show_caps_lock)
        self.assertFalse(base.show_num_lock)
        self.assertFalse(base.caps_lock_notification)
        changed = replace(base, show_caps_lock=True, show_num_lock=True,
                          caps_lock_notification=True)
        self.assertTrue(self.cfg["_save_config"](changed))
        self.assertEqual(self.cfg["_load_config"](), changed)
        invalid = self.cfg["_parse_config"]({"show_caps_lock": "true", "show_num_lock": 1,
                                             "caps_lock_notification": None})
        self.assertEqual(invalid, base)

    def test_width_preserves_original_language_segment(self):
        base = self.cfg["AppConfig"]()
        width = self.cfg["small_indicator_width"]
        for caps, num, count in ((False, False, 1), (True, False, 2),
                                 (False, True, 2), (True, True, 3)):
            cfg = replace(base, show_caps_lock=caps, show_num_lock=num)
            self.assertEqual(width(cfg), base.small_width * count)

    def test_lock_state_uses_toggle_bit_not_pressed_bit(self):
        api = Mock()
        self.cfg["user32"] = api
        self.cfg["VK_CAPITAL"] = 0x14
        self.cfg["VK_NUMLOCK"] = 0x90
        api.GetKeyState.side_effect = [-32768, -32767]
        self.assertEqual(self.cfg["read_lock_states"](), (False, True))
        self.assertEqual([call.args for call in api.GetKeyState.call_args_list],
                         [(0x14,), (0x90,)])

    def test_caps_notification_only_on_activation(self):
        notify = self.cfg["caps_notification_needed"]
        self.assertTrue(notify((False, False), (True, False), True, True, False))
        for previous, current, enabled, visible, suppressed in (
            (None, (True, False), True, True, False),
            ((True, False), (True, True), True, True, False),
            ((True, False), (False, False), True, True, False),
            ((False, False), (False, True), True, True, False),
            ((False, False), (True, False), False, True, False),
            ((False, False), (True, False), True, False, False),
            ((False, False), (True, False), True, True, True),
        ):
            self.assertFalse(notify(previous, current, enabled, visible, suppressed))

    def test_roundtrip_portable_json(self):
        config = replace(self.cfg["AppConfig"](), popup_duration_ms=1200,
                         placement_mode="corners", popup_enabled=False,
                         en_text_color="#123ABC", small_width=64,
                         small_height=32)
        self.assertTrue(self.cfg["_save_config"](config))
        self.assertEqual(self.cfg["_load_config"](), config)

    def test_corrupt_primary_restores_backup(self):
        base = replace(self.cfg["AppConfig"](), popup_duration_ms=400)
        newer = replace(base, popup_duration_ms=1200)
        self.assertTrue(self.cfg["_save_config"](base))
        self.assertTrue(self.cfg["_save_config"](newer))
        self.cfg["CONFIG_FILE"].write_text("{invalid JSON", encoding="utf-8")
        self.assertEqual(self.cfg["_load_config"](), base)

    def test_invalid_settings_ignored(self):
        conf = self.cfg["_parse_config"]({
            "small_width": True, "popup_duration_ms": -100,
            "normal_alpha": 1000, "en_text_color": "bad",
            "popup_enabled": "false", "placement_mode": "../../something",
            "unknown_key": "x", "popup_on_focus_change": True,
        })
        default = self.cfg["AppConfig"]()
        for key in ("small_width", "popup_duration_ms", "normal_alpha",
                    "en_text_color", "popup_enabled", "placement_mode"):
            self.assertEqual(getattr(conf, key), getattr(default, key))
        self.assertTrue(conf.popup_on_focus_change)

    def test_bom_settings_load(self):
        self.cfg["CONFIG_FILE"].write_text(
            "\ufeff" + json.dumps({"popup_enabled": False}), encoding="utf-8")
        self.assertFalse(self.cfg["_load_config"]().popup_enabled)

    def test_invalid_primary_not_saved_as_backup(self):
        path = self.cfg["CONFIG_FILE"]
        path.write_text("invalid json", encoding="utf-8")
        self.assertTrue(self.cfg["_save_config"](self.cfg["AppConfig"]()))
        self.assertFalse(path.with_suffix(".json.bak").exists())


class IntegrationSourceTests(unittest.TestCase):
    def test_valid_python(self):
        compile(CODE, str(SOURCE), "exec")

    def test_choice_process_owner(self):
        self.assertIn('if os.environ.get("CHOICE_PID"):', CODE)
        self.assertIn("Restart inside Choice: reload settings and recreate widgets in place", CODE)

    def test_layout_poll_and_geometry_split(self):
        self.assertIn('get_active_keyboard_lang(hwnd)', CODE)
        self.assertIn('self.should_force_topmost_now()', CODE)
        self.assertIn('if relayout:', CODE)

    def test_no_popup_on_focus_change_by_default(self):
        self.assertIn('and (CONFIG.popup_on_focus_change or not focus_changed)', CODE)

    def test_tray_settings(self):
        for item in ("Размер маленького индикатора", "Размер большого уведомления",
                     "Длительность большого уведомления", "Расположение индикатора",
                     "Перезагрузить настройки из файла", "Восстановить настройки по умолчанию",
                     "choose_color", "change_settings"):
            self.assertIn(item, CODE)

    @unittest.skipUnless(sys.platform == "win32", "Windows tray test")
    def test_windows_tray_menu_constructs(self):
        import importlib.util
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        spec = importlib.util.spec_from_file_location("np_language_indicator_menu", SOURCE)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        self.addCleanup(sys.modules.pop, spec.name, None)
        spec.loader.exec_module(module)
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        self.addCleanup(app.quit)
        controller = module.LanguageIndicatorApp.__new__(module.LanguageIndicatorApp)
        menu = controller.create_tray_menu()
        self.assertIn("Настройки", [action.text() for action in menu.actions()])
        settings = next(action.menu() for action in menu.actions()
                        if action.text() == "Настройки")
        self.assertIsNotNone(settings)
        self.assertGreaterEqual(len(settings.actions()), 8)
        self.assertTrue(any(action.isCheckable() and action.isChecked()
                            for action in settings.actions()))
        placement = next(action.menu() for action in settings.actions()
                         if action.text() == "Расположение индикатора")
        self.assertEqual([action.text() for action in placement.actions()],
                         ["На панели задач", "В правом нижнем углу"])
        self.assertFalse(any("В углах экранов" in action.text()
                             for action in placement.actions()))
        locks = next(action.menu() for action in settings.actions()
                     if action.text() == "Индикаторы клавиатуры")
        self.assertEqual([action.text() for action in locks.actions()],
                         ["Показывать Caps Lock", "Показывать Num Lock",
                          "Уведомлять при включении Caps Lock"])
        self.assertTrue(all(action.isCheckable() for action in locks.actions()))
        controller.change_settings = Mock()
        colors = next(action.menu() for action in settings.actions()
                      if action.text() == "Цвета")
        self.assertIn("Фон большого уведомления других языков",
                      [action.text() for action in colors.actions()])
        with patch.object(module, "CONFIG", module.AppConfig()), \
             patch.object(module.QColorDialog, "getColor", return_value=module.QColor("#FFFFFF")), \
             patch.object(module.QMessageBox, "question", return_value=module.QMessageBox.StandardButton.No) as prompt:
            controller.choose_color("popup_text_color", "Текст большого уведомления")
            prompt.assert_called_once()
            controller.change_settings.assert_not_called()
        with patch.object(module, "CONFIG", module.AppConfig()), \
             patch.object(module.QColorDialog, "getColor", return_value=module.QColor("#FFFFFF")), \
             patch.object(module.QMessageBox, "question", return_value=module.QMessageBox.StandardButton.Yes):
            controller.choose_color("popup_text_color", "Текст большого уведомления")
            controller.change_settings.assert_called_once_with(popup_text_color="#FFFFFF")
        controller.change_settings.reset_mock()
        with patch.object(module, "CONFIG", module.AppConfig()), \
             patch.object(module.QColorDialog, "getColor", return_value=module.QColor("#00FFFF")), \
             patch.object(module.QMessageBox, "question") as prompt:
            controller.choose_color("en_text_color", "Текст EN")
            prompt.assert_not_called()
            controller.change_settings.assert_called_once_with(en_text_color="#00FFFF")
        controller.change_settings.reset_mock()
        for action, key in zip(locks.actions(), ("show_caps_lock", "show_num_lock", "caps_lock_notification")):
            enabled = not action.isChecked()
            action.trigger()
            controller.change_settings.assert_called_with(**{key: enabled})

        screen = Mock()
        screen.name.return_value = "test"
        with patch.object(module, "CONFIG", replace(module.AppConfig(), show_caps_lock=True, show_num_lock=True)):
            widget = module.SmallIndicator(screen)
            try:
                self.assertEqual(widget.width(), module.CONFIG.small_width * 3)
                self.assertEqual(widget.label.width(), module.CONFIG.small_width)
                widget.set_lang("RU")
                widget.set_locks(True, False)
                self.assertEqual(widget.label.text(), "RU")
                self.assertIn("#FFFF00", widget._lock_labels["caps"].styleSheet())
                self.assertIn("#A0A0A0", widget._lock_labels["num"].styleSheet())
                widget.set_locks(False, True)
                self.assertIn("#A0A0A0", widget._lock_labels["caps"].styleSheet())
                self.assertIn("#FFFF00", widget._lock_labels["num"].styleSheet())
            finally:
                widget.close()

    @unittest.skipUnless(sys.platform == "win32", "Windows import smoke test")
    def test_windows_module_import(self):
        import importlib.util
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        spec = importlib.util.spec_from_file_location("np_language_indicator_smoke", SOURCE)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        self.addCleanup(sys.modules.pop, spec.name, None)
        spec.loader.exec_module(module)
        self.assertIsNotNone(module.LanguageIndicatorApp)


if __name__ == "__main__":
    unittest.main()
