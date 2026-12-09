"""Win32 integration: real hook lifecycle; synthetic records are not physical input."""
import ctypes
import importlib.util
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

path = Path(__file__).resolve().parents[1] / "Other_dev" / "screenshot.py"
spec = importlib.util.spec_from_file_location("np_shot_win32_integration", path)
shot = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = shot
spec.loader.exec_module(shot)


@unittest.skipUnless(sys.platform == "win32", "requires actual Win32 APIs")
class WindowsHookIntegration(unittest.TestCase):
    def test_native_lifecycle_and_event_bridge(self):
        app = QApplication.instance() or QApplication([])
        received = []
        hook = shot._WinHotkey(app, lambda: received.append("shot"))
        def cleanup():
            hook.unregister()
            app.removeNativeEventFilter(hook)
            if getattr(app, "_global_hotkey_filter", None) is hook:
                app._global_hotkey_filter = None
            app.aboutToQuit.disconnect(hook.unregister)
        self.addCleanup(cleanup)

        def until(predicate, seconds):
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                app.processEvents()
                if predicate():
                    return True
                time.sleep(0.02)
            return False

        self.assertTrue(hook._hook, hook.report)
        self.assertTrue(hook._hook_thread.is_alive())
        self.assertTrue(hook._hook_tid)
        # Simulate the OS silently removing the hook, without generating input
        # on the runner desktop or weakening the injected-event policy.
        old = hook._hook
        self.assertTrue(hook._u32.UnhookWindowsHookEx(old))
        self.assertTrue(until(lambda: bool(hook._hook) and hook._hook != old, 40),
                        "native timer did not renew hook")
        old_thread = hook._hook_thread
        self.assertTrue(hook._u32.PostThreadMessageW(hook._hook_tid, shot.WM_QUIT, 0, 0))
        old_thread.join(3)
        self.assertFalse(old_thread.is_alive())
        self.assertTrue(until(lambda: hook._hook_thread is not old_thread
                              and bool(hook._hook), 12), "watchdog did not recover")

        def event(msg, flags=0):
            info = shot._KBDLLHOOKSTRUCT()
            info.vkCode = shot.VK_SNAPSHOT
            info.flags = flags
            return hook._on_key(shot.HC_ACTION, msg, ctypes.addressof(info))

        # Directly feed the actual production callback and drain Qt queued
        # signals. No real keyboard event is injected into the OS.
        with patch.object(hook, "_modifiers_down", return_value=False):
            for i in range(10):
                self.assertEqual(event(shot.WM_KEYDOWN), 1)
                self.assertEqual(event(shot.WM_KEYDOWN), 1)
                self.assertEqual(event(shot.WM_KEYUP), 1)
                self.assertTrue(until(lambda: len(received) == i + 1, 2))
                time.sleep(0.32)
            event(shot.WM_KEYDOWN, shot.LLKHF_INJECTED)
            event(shot.WM_KEYUP, shot.LLKHF_INJECTED)
            app.processEvents()
            self.assertEqual(len(received), 10)
        hook.unregister()
        self.assertFalse(hook._hook)
        self.assertIsNone(hook._hook_thread)
        self.assertFalse(hook._hook_watchdog.isActive())


if __name__ == "__main__":
    unittest.main()
