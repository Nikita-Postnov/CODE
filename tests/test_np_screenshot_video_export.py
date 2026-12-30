"""Protect existing MP4/GIF destinations from failed or cancelled exports."""
import importlib.util
import os
import shutil
import subprocess
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox, QPushButton

SCRIPT = Path(__file__).resolve().parents[1] / "Other_dev" / "screenshot.py"
SPEC = importlib.util.spec_from_file_location("np_screenshot_video_export", SCRIPT)
shot = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = shot
SPEC.loader.exec_module(shot)


class VideoExportSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.editor = shot.VideoEditorWindow.__new__(shot.VideoEditorWindow)
        QMainWindow.__init__(self.editor)
        self.editor.src = str(self.root / "source.mp4")
        Path(self.editor.src).write_bytes(b"source")
        self.editor._native_w = 320
        self.editor._native_h = 240
        self.editor._in_ms = 0
        self.editor._out_ms = self.editor._duration_ms = 1000
        self.editor._overlay_png = None
        self.editor._export_proc = None
        self.editor._export_cancelled = False
        self.editor.censor = SimpleNamespace(rects=[], to_native=lambda *_: [])
        self.editor._stop_play = lambda: None
        for name in ("copy_btn", "saveas_btn", "gif_btn"):
            setattr(self.editor, name, QPushButton(self.editor))
        self.warning = patch.object(QMessageBox, "warning")
        self.warning.start()
        self.addCleanup(self.warning.stop)
        self.addCleanup(self.dispose)

    def dispose(self):
        self.editor.deleteLater()
        self.app.processEvents()

    def wait(self, predicate, timeout=6):
        end = time.monotonic() + timeout
        while not predicate() and time.monotonic() < end:
            self.app.processEvents()
            time.sleep(.01)
        self.assertTrue(predicate())

    @staticmethod
    def command(code, destination, delay=0):
        script = ("from pathlib import Path;import sys,time;"
                  "Path(sys.argv[1]).write_bytes(b'new-video');"
                  f"time.sleep({delay});sys.exit({code})")
        return [sys.executable, "-c", script, str(destination)]

    def test_mp4_failed_encoder_preserves_existing_destination(self):
        target = self.root / "important.mp4"
        target.write_bytes(b"previous")
        with patch.object(shot, "ffmpeg_path", return_value=sys.executable), \
             patch.object(shot, "build_export_cmd",
                          side_effect=lambda src, dst, *_: self.command(1, dst)):
            self.editor._export(dst=str(target))
            self.wait(self.editor.saveas_btn.isEnabled)
        self.assertEqual(target.read_bytes(), b"previous")
        self.assertEqual(set(self.root.iterdir()), {target, Path(self.editor.src)})

    def test_gif_failed_encoder_preserves_existing_destination(self):
        target = self.root / "important.gif"
        target.write_bytes(b"previous")
        with patch.object(shot, "ffmpeg_path", return_value=sys.executable), \
             patch.object(shot, "build_gif_export_cmd",
                          side_effect=lambda src, dst, *_: self.command(1, dst)):
            self.editor._convert_to_gif(self.editor.src, str(target), 0, 1)
            self.wait(self.editor.saveas_btn.isEnabled)
        self.assertEqual(target.read_bytes(), b"previous")
        self.assertEqual(set(self.root.iterdir()), {target, Path(self.editor.src)})

    def test_successful_mp4_publishes_only_completed_file(self):
        target = self.root / "important.mp4"
        target.write_bytes(b"previous")
        results = []
        with patch.object(shot, "ffmpeg_path", return_value=sys.executable), \
             patch.object(shot, "build_export_cmd",
                          side_effect=lambda src, dst, *_: self.command(0, dst)):
            self.editor._export(dst=str(target), after=results.append)
            self.wait(self.editor.saveas_btn.isEnabled)
        self.assertEqual(target.read_bytes(), b"new-video")
        self.assertEqual(results, [str(target)])
        self.assertEqual(set(self.root.iterdir()), {target, Path(self.editor.src)})

    def test_failed_copy_preserves_existing_video(self):
        target = self.root / "important.mp4"
        target.write_bytes(b"previous")
        def broken_copy(src, dst):
            Path(dst).write_bytes(b"partial")
            raise OSError("disk full")
        with patch.object(shot.QFileDialog, "getSaveFileName",
                          return_value=(str(target), "MP4 (*.mp4)")), \
             patch.object(shot.shutil, "copyfile", side_effect=broken_copy):
            self.editor._save_as()
        self.assertEqual(target.read_bytes(), b"previous")
        self.assertEqual(set(self.root.iterdir()), {target, Path(self.editor.src)})

    def test_close_cancels_gif_without_replacing_existing_file(self):
        target = self.root / "important.gif"
        target.write_bytes(b"previous")
        intermediate = self.root / "intermediate.mp4"
        intermediate.write_bytes(b"source")
        with patch.object(shot, "ffmpeg_path", return_value=sys.executable), \
             patch.object(shot, "build_gif_export_cmd",
                          side_effect=lambda src, dst, *_: self.command(0, dst, 10)), \
             patch.object(shot, "_question_ru", return_value=QMessageBox.Yes):
            self.editor._convert_to_gif(str(intermediate), str(target), 0, 1,
                                        cleanup_source=str(intermediate))
            self.wait(lambda: any(p.stat().st_size > 0 for p in self.root.iterdir()
                                  if p not in {target, intermediate, Path(self.editor.src)})
                      or target.read_bytes() != b"previous", timeout=5)
            self.editor.closeEvent(QCloseEvent())
            self.wait(lambda: self.editor._export_proc is None)
        self.assertEqual(target.read_bytes(), b"previous")
        self.assertFalse(intermediate.exists())
        self.assertEqual(set(self.root.iterdir()), {target, Path(self.editor.src)})

    def test_failed_process_start_cleans_temporary_output(self):
        target = self.root / "important.mp4"
        target.write_bytes(b"previous")
        with patch.object(shot, "ffmpeg_path", return_value=sys.executable), \
             patch.object(shot, "build_export_cmd",
                          return_value=[str(self.root / "nonexistent-executable")]):
            self.editor._export(dst=str(target))
            self.wait(self.editor.saveas_btn.isEnabled)
        self.assertEqual(target.read_bytes(), b"previous")
        self.assertEqual(set(self.root.iterdir()), {target, Path(self.editor.src)})

    def test_failed_atomic_replace_preserves_previous_video(self):
        target = self.root / "important.mp4"
        target.write_bytes(b"previous")
        with patch.object(shot, "ffmpeg_path", return_value=sys.executable), \
             patch.object(shot, "build_export_cmd",
                          side_effect=lambda src, dst, *_: self.command(0, dst)), \
             patch.object(shot.os, "replace", side_effect=OSError("locked")):
            self.editor._export(dst=str(target))
            self.wait(self.editor.saveas_btn.isEnabled)
        self.assertEqual(target.read_bytes(), b"previous")
        self.assertEqual(set(self.root.iterdir()), {target, Path(self.editor.src)})

    def test_gif_success_cleans_intermediate_and_publishes(self):
        target = self.root / "important.gif"
        target.write_bytes(b"previous")
        intermediate = self.root / "intermediate.mp4"
        intermediate.write_bytes(b"source")
        with patch.object(shot, "ffmpeg_path", return_value=sys.executable), \
             patch.object(shot, "build_gif_export_cmd",
                          side_effect=lambda src, dst, *_: self.command(0, dst)):
            self.editor._convert_to_gif(str(intermediate), str(target), 0, 1,
                                        cleanup_source=str(intermediate))
            self.wait(self.editor.saveas_btn.isEnabled)
        self.assertEqual(target.read_bytes(), b"new-video")
        self.assertFalse(intermediate.exists())
        self.assertEqual(set(self.root.iterdir()), {target, Path(self.editor.src)})


class RedactionGeometryTests(unittest.TestCase):
    def test_odd_edges_expand_and_tiny_blur_uses_safe_pixelation(self):
        masks = [
            {"x": 11, "y": 13, "w": 3, "h": 3, "mode": "blur"},
            {"x": 10, "y": 10, "w": 2, "h": 2, "mode": "blur"},
        ]
        with patch.object(shot, "ffmpeg_path", return_value="ffmpeg"):
            cmd = shot.build_export_cmd("source.mp4", "out.mp4", 0, 1,
                                        masks, None, (320, 240))
        graph = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("crop=4:4:10:12", graph)
        self.assertIn("overlay=10:12", graph)
        self.assertIn("crop=2:2:10:10,scale=1:1:flags=area", graph)
        self.assertIn("scale=2:2:flags=neighbor", graph)

    def test_small_edge_mask_stays_within_video(self):
        with patch.object(shot, "ffmpeg_path", return_value="ffmpeg"):
            cmd = shot.build_export_cmd("source.mp4", "out.mp4", 0, 1,
                                        [{"x": 317, "y": 237, "w": 3, "h": 3,
                                          "mode": "blur"}], None, (320, 240))
        graph = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("crop=4:4:316:236", graph)
        self.assertIn("overlay=316:236", graph)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),
                         "FFmpeg/ffprobe unavailable")
    def test_real_ffmpeg_tiny_and_multiple_masks_and_gif(self):
        from PySide6.QtGui import QImage, QColor, QPainter
        from PySide6.QtCore import Qt

        def run(command):
            result = subprocess.run(command, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0,
                             result.stderr.decode("utf-8", "replace")[-2000:])

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.mp4"
            ff = shutil.which("ffmpeg")
            run([ff, "-y", "-f", "lavfi", "-i", "testsrc2=s=160x128:r=12",
                 "-f", "lavfi", "-i", "anullsrc=channel_layout=mono:sample_rate=44100",
                 "-t", "1.5", "-c:v", "libx264", "-threads", "1", "-pix_fmt",
                 "yuv420p", "-c:a", "aac", str(source)])
            overlay = root / "overlay.png"
            canvas = QImage(160, 128, QImage.Format_ARGB32)
            canvas.fill(Qt.transparent)
            painter = QPainter(canvas)
            painter.fillRect(4, 4, 12, 12, QColor("red"))
            painter.end()
            self.assertTrue(canvas.save(str(overlay)))

            cases = [
                ("trim.mp4", [], None),
                ("tiny.mp4", [{"x": 10, "y": 10, "w": 3, "h": 3, "mode": "blur"}], None),
                ("combined.mp4", [{"x": 21, "y": 19, "w": 31, "h": 25, "mode": "pixelate"},
                                  {"x": 70, "y": 32, "w": 28, "h": 10, "mode": "blur"}],
                 str(overlay)),
            ]
            for name, masks, image in cases:
                with self.subTest(name=name):
                    out = root / name
                    run(shot.build_export_cmd(str(source), str(out), .25, 1.25,
                                              masks, image, (160, 128)))
                    width, height, duration = shot.probe_media(str(out))
                    self.assertEqual((width, height), (160, 128))
                    self.assertAlmostEqual(duration, 1.0, delta=.15)
                    audio = subprocess.check_output([shutil.which("ffprobe"), "-v", "error",
                                                     "-select_streams", "a:0", "-show_entries",
                                                     "stream=codec_name", "-of", "csv=p=0",
                                                     str(out)], text=True)
                    self.assertIn("aac", audio)
            gif = root / "out.gif"
            run(shot.build_gif_export_cmd(str(source), str(gif), .25, 1.25))
            self.assertGreater(gif.stat().st_size, 100)
            self.assertEqual(shot.probe_media(str(gif))[:2], (960, 768))
