from __future__ import annotations

import ctypes
import hashlib
import json
import logging
import math
import base64
import os
import re
import shutil
import socket
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import threading
import time
import tempfile
import traceback
import uuid
import zipfile
from array import array
from ctypes import wintypes
from enum import Enum, auto
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from PySide6.QtCore import (
    Qt,
    QRect,
    QRectF,
    QPoint,
    QPointF,
    QSize,
    QEvent,
    QTimer,
    QEventLoop,
    QAbstractNativeEventFilter,
    QObject,
    QThread,
    Slot,
    QProcess,
    QUrl,
    QMimeData,
    QStandardPaths,
    QBuffer,
    QIODevice,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QCursor,
    QGuiApplication,
    QImage,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPen,
    QPixmap,
    QFontMetrics,
    QRegion,
    QShortcut,
    QTransform,
    QFont,
    QWheelEvent,
    QClipboard,
    QIcon,
    QImageReader,
    QDesktopServices,
)
from PySide6.QtWidgets import (
    QApplication,
    QMainWindow,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QGridLayout,
    QGroupBox,
    QSplitter,
    QScrollArea,
    QPushButton,
    QLabel,
    QToolBar,
    QColorDialog,
    QSlider,
    QFileDialog,
    QGraphicsView,
    QGraphicsScene,
    QGraphicsItem,
    QInputDialog,
    QMessageBox,
    QToolButton,
    QSystemTrayIcon,
    QMenu,
    QSizePolicy,
    QComboBox,
    QDialog,
    QListWidget,
    QListWidgetItem,
    QAbstractItemView,
    QCheckBox,
    QDialogButtonBox,
    QFormLayout,
    QSpinBox,
    QLineEdit,
    QPlainTextEdit,
    QFontComboBox,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView,
)

log = logging.getLogger(__name__)


def _question_ru(parent, title, message, buttons, default):
    dialog = QMessageBox(QMessageBox.Question, title, message, buttons, parent)
    captions = {
        QMessageBox.Save: "Сохранить",
        QMessageBox.Discard: "Не сохранять",
        QMessageBox.Cancel: "Отмена",
        QMessageBox.Yes: "Да",
        QMessageBox.No: "Нет",
    }
    for standard_button, caption in captions.items():
        button = dialog.button(standard_button)
        if button is not None:
            button.setText(caption)
    dialog.setDefaultButton(default)
    return dialog.exec()


def _is_launcher_dir(p: Path) -> bool:
    # Choice.pyw — portable-лаунчер (может быть без Choice.exe, если вместо него Choice.bat)
    return any((p / n).exists() for n in ("launcher_config.json", "Choice.exe", "Choice.pyw"))


def _not_data_dir(p: Path) -> Path:
    """Если корнем оказалась сама папка Data — берём её родителя.

    Иначе при запуске с рабочей папкой Data (или LAUNCHER_ROOT=...\\Data)
    все файлы уезжали в Data\\Data, и, например, ffmpeg из Data не находился.
    """
    if p.name.lower() == "data" and _is_launcher_dir(p.parent):
        return p.parent
    return p


def launcher_root() -> Path:
    env = (os.environ.get("LAUNCHER_ROOT") or "").strip()
    if env:
        return _not_data_dir(Path(env).resolve())
    cwd = Path.cwd().resolve()
    if _is_launcher_dir(cwd):
        return _not_data_dir(cwd)
    if getattr(sys, "frozen", False):
        here = Path(sys.executable).resolve()
    else:
        here = Path(__file__).resolve()
    for p in [here.parent] + list(here.parents):
        if _is_launcher_dir(p):
            return _not_data_dir(p)
    return here.parent

ROOT_DIR = launcher_root()
DATA_DIR = ROOT_DIR / "Data"
NOTES_DIR = ROOT_DIR / "Notes"
PASSWORDS_DIR = ROOT_DIR / "Passwords"
SCREENSHOT_STATE_PATH = DATA_DIR / "screenshot_editor_state.json"
SCREENSHOT_HISTORY_DIR = DATA_DIR / "ScreenshotHistory"
SCREENSHOT_HISTORY_SETTINGS = DATA_DIR / "screenshot_history_settings.json"
SCREENSHOT_QUICK_REGION_SETTINGS = DATA_DIR / "screenshot_quick_region.json"
SCREENSHOT_HISTORY_DISPLAY_LIMIT = 150


def _quick_region_data(rect) -> Optional[list[int]]:
    """Возвращает безопасную область экрана для повторного захвата."""
    if isinstance(rect, QRect):
        rect = list(rect.getRect())
    if (not isinstance(rect, (list, tuple)) or len(rect) != 4 or
            any(type(value) is not int for value in rect)):
        return None
    x, y, width, height = rect
    if (not -100_000 <= x <= 100_000 or not -100_000 <= y <= 100_000 or
            not 4 <= width <= 50_000 or not 4 <= height <= 50_000):
        return None
    return [x, y, width, height]


def _quick_screen_layout() -> list[list[int]]:
    """Снимок геометрии мониторов для проверки сохранённой области."""
    result = [list(screen.geometry().getRect())
              for screen in QGuiApplication.screens()]
    return sorted(result)


def _quick_region_is_visible(rect, screens: Optional[list[list[int]]] = None) -> bool:
    values = _quick_region_data(rect)
    if values is None:
        return False
    geometries = screens if screens is not None else _quick_screen_layout()
    if not geometries:
        return False
    visible = QRegion()
    for geometry in geometries:
        if _quick_region_data(geometry) is not None:
            visible = visible.united(QRegion(QRect(*geometry)))
    return QRegion(QRect(*values)).subtracted(visible).isEmpty()


def load_quick_region() -> dict:
    """Отдельные координаты — существующий формат настроек захвата неизменен."""
    empty = {"last_region": None, "last_screens": []}
    try:
        data = json.loads(SCREENSHOT_QUICK_REGION_SETTINGS.read_text(
            encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return empty
    if not isinstance(data, dict):
        return empty
    region = _quick_region_data(data.get("last_region"))
    screens = data.get("last_screens")
    if not isinstance(screens, list) or len(screens) > 16 or any(
            _quick_region_data(item) is None for item in screens):
        screens = []
    return {"last_region": region, "last_screens": [list(x) for x in screens]}


def save_quick_region(region: QRect, screens: list[list[int]]) -> bool:
    values = _quick_region_data(region)
    if (values is None or not isinstance(screens, list) or
            not 1 <= len(screens) <= 16 or any(
                _quick_region_data(item) is None for item in screens) or
            not _quick_region_is_visible(values, screens)):
        return False
    path = SCREENSHOT_QUICK_REGION_SETTINGS
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(
            prefix=".quick_region_", suffix=".tmp", dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"last_region": values, "last_screens": screens},
                      stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        temporary = None
        return True
    except (OSError, ValueError, TypeError):
        log.exception("quick capture: ошибка записи координат")
        return False
    finally:
        if temporary is not None:
            try:
                Path(temporary).unlink(missing_ok=True)
            except OSError:
                log.debug("quick capture: ошибка удаления временного файла",
                          exc_info=True)


def load_capture_preferences() -> dict:
    defaults = {"quick_actions": False, "history_enabled": False,
                "edit_after_capture": True, "capture_target": "area",
                "capture_kind": "shot"}
    try:
        data = json.loads(SCREENSHOT_HISTORY_SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return defaults
    if not isinstance(data, dict):
        return defaults
    result = {name: data.get(name, name == "edit_after_capture") is True
              for name in ("quick_actions", "history_enabled", "edit_after_capture")}
    target = data.get("capture_target", "area")
    result["capture_target"] = target if target in ("area", "window", "screen") else "area"
    kind = data.get("capture_kind", "shot")
    result["capture_kind"] = kind if kind in ("shot", "record", "ocr") else "shot"
    return result


def save_capture_preferences(preferences: dict) -> bool:
    payload = {name: preferences.get(name, name == "edit_after_capture") is True
               for name in ("quick_actions", "history_enabled", "edit_after_capture")}
    target = preferences.get("capture_target", "area")
    payload["capture_target"] = target if target in ("area", "window", "screen") else "area"
    kind = preferences.get("capture_kind", "shot")
    payload["capture_kind"] = kind if kind in ("shot", "record", "ocr") else "shot"
    path = SCREENSHOT_HISTORY_SETTINGS
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".capture_prefs_", suffix=".tmp",
                                        dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        temporary = None
        return True
    except (OSError, ValueError, TypeError):
        log.exception("Не удалось сохранить настройки захвата")
        return False
    finally:
        if temporary is not None:
            try:
                Path(temporary).unlink(missing_ok=True)
            except OSError:
                log.debug("Не удалось удалить временные настройки", exc_info=True)


def remember_capture_selection(kind: str, target: str) -> bool:
    """Сохраняет действие и объект захвата после выбора на панели."""
    if kind not in ("shot", "record", "ocr") or target not in ("area", "window", "screen"):
        return False
    preferences = load_capture_preferences()
    if preferences["capture_kind"] == kind and preferences["capture_target"] == target:
        return True
    preferences["capture_kind"] = kind
    preferences["capture_target"] = target
    return save_capture_preferences(preferences)


def remember_capture_target(target: str) -> bool:
    """Совместимость со старым вызовом сохранения только объекта."""
    return remember_capture_selection(load_capture_preferences()["capture_kind"], target)


def preferred_capture_mode(initial_mode: str) -> str:
    """Обычный PrintScreen восстанавливает оба выбора; отдельные команды — своё действие."""
    preferences = load_capture_preferences()
    mode_cls = SelectionOverlay
    if initial_mode == mode_cls.MODE_SHOT:
        return (mode_cls.mode_for_choice(
            preferences["capture_kind"], preferences["capture_target"])
            or initial_mode)
    if initial_mode in (mode_cls.MODE_RECORD, mode_cls.MODE_OCR):
        kind = "record" if initial_mode == mode_cls.MODE_RECORD else "ocr"
        return (mode_cls.mode_for_choice(kind, preferences["capture_target"])
                or initial_mode)
    return initial_mode


def _history_metadata_path(path: Path) -> Optional[Path]:
    candidate = Path(path)
    try:
        if (candidate.is_symlink() or candidate.suffix.lower() != ".png"
                or candidate.parent.resolve() != SCREENSHOT_HISTORY_DIR.resolve()):
            return None
        return candidate.with_suffix(".json")
    except OSError:
        return None


def load_history_metadata(path: Path) -> dict:
    defaults = {"favorite": False, "tags": [], "category": "",
                "project": "", "kind": "shot", "ocr_text": ""}
    metadata_path = _history_metadata_path(path)
    if metadata_path is None:
        return defaults
    try:
        data = json.loads(metadata_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return defaults
        result = defaults.copy()
        result["favorite"] = data.get("favorite") is True
        raw_tags = data.get("tags", [])
        result["tags"] = [str(x)[:48] for x in raw_tags
                          if isinstance(x, str)][:30] if isinstance(raw_tags, list) else []
        for key, limit in (("category", 120), ("project", 120), ("ocr_text", 200_000)):
            value = data.get(key, "")
            result[key] = str(value)[:limit] if isinstance(value, str) else ""
        kind = data.get("kind", "shot")
        result["kind"] = kind if kind in ("shot", "quick", "scroll", "window") else "shot"
        return result
    except (OSError, ValueError, TypeError):
        return defaults


def save_history_metadata(path: Path, metadata: dict) -> bool:
    metadata_path = _history_metadata_path(path)
    if metadata_path is None or not isinstance(metadata, dict):
        return False
    current = load_history_metadata(path)
    current.update({key: value for key, value in metadata.items()
                    if key in ("favorite", "tags", "category", "project", "kind", "ocr_text")})
    if not isinstance(current.get("tags"), list):
        current["tags"] = []
    current["tags"] = [str(x)[:48] for x in current["tags"] if str(x).strip()][:30]
    current["favorite"] = current.get("favorite") is True
    if current.get("kind") not in ("shot", "quick", "scroll", "window"):
        current["kind"] = "shot"
    for key, limit in (("category", 120), ("project", 120), ("ocr_text", 200_000)):
        current[key] = str(current.get(key, ""))[:limit]
    temporary = None
    try:
        metadata_path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".history_meta_", suffix=".tmp",
                                         dir=str(metadata_path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(current, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, metadata_path)
        temporary = None
        return True
    except (OSError, ValueError, TypeError):
        log.exception("Не удалось сохранить метаданные истории: %s", metadata_path)
        return False
    finally:
        if temporary is not None:
            try:
                Path(temporary).unlink(missing_ok=True)
            except OSError:
                log.debug("Не удалось удалить временные метаданные", exc_info=True)


def update_history_metadata(path: Path, **updates) -> bool:
    return save_history_metadata(path, updates)


def _screenshot_image_digest(image: QImage) -> str:
    """Стабильный отпечаток изображения для защиты от повторного импорта."""
    if image.isNull():
        return ""
    buffer = QBuffer()
    if not buffer.open(QIODevice.WriteOnly) or not image.save(buffer, "PNG"):
        return ""
    payload = bytes(buffer.data())
    buffer.close()
    return hashlib.sha256(payload).hexdigest()


def archive_screenshot(image: QImage, kind: str = "shot", project: str = "") -> Optional[Path]:
    """Сохраняем оригинал снимка и метаданные в портативной истории."""
    if image.isNull():
        return None
    try:
        SCREENSHOT_HISTORY_DIR.mkdir(parents=True, exist_ok=True)
        filename = ("Screenshot_" + time.strftime("%Y%m%d_%H%M%S")
                    + "_" + uuid.uuid4().hex[:12] + ".png")
        destination = SCREENSHOT_HISTORY_DIR / filename
        if save_image_atomically(image, destination, "PNG"):
            save_history_metadata(destination, {
                "kind": kind if kind in ("shot", "quick", "scroll", "window") else "shot",
                "project": str(project or "")[:120],
            })
            return destination
    except (OSError, RuntimeError):
        log.exception("Не удалось записать историю снимков")
    return None


def screenshot_history_files(limit: int = SCREENSHOT_HISTORY_DISPLAY_LIMIT) -> List[Path]:
    if limit <= 0 or not SCREENSHOT_HISTORY_DIR.is_dir():
        return []
    try:
        files = [p for p in SCREENSHOT_HISTORY_DIR.iterdir()
                 if p.is_file() and p.suffix.lower() == ".png"
                 and not p.is_symlink()]
        files.sort(key=lambda p: (p.stat().st_mtime_ns, p.name), reverse=True)
        return files[:limit]
    except OSError:
        log.exception("Не удалось получить историю скриншотов")
        return []


def save_image_atomically(image: QImage, path: Path, image_format: str, quality: int = -1) -> bool:
    """Записывает изображение во временный файл рядом с целевым и заменяет его после успеха."""
    target = Path(path)
    temporary = None
    try:
        fd, temporary = tempfile.mkstemp(
            prefix="." + target.stem + ".", suffix=target.suffix + ".tmp",
            dir=str(target.parent),
        )
        os.close(fd)
        if not image.save(temporary, image_format, quality):
            log.error("Image encoder returned false: %s", target)
            return False
        os.replace(temporary, target)
        temporary = None
        return True
    except (OSError, RuntimeError, ValueError):
        log.exception("Atomic image save failed: %s", target)
        return False
    finally:
        if temporary is not None:
            try:
                Path(temporary).unlink(missing_ok=True)
            except OSError:
                log.warning("Cannot remove temporary screenshot: %s", temporary)


EDITABLE_PROJECT_EXTENSION = ".npshot"
EDITABLE_PROJECT_VERSION = 1
PROJECT_MAX_IMAGE_PIXELS = 60_000_000
PROJECT_MAX_SCENE_ITEMS = 2000
PROJECT_MAX_ARCHIVE_ENTRY_BYTES = 80_000_000


def _project_png_bytes(image: QImage) -> bytes:
    if image.isNull() or image.width() * image.height() > PROJECT_MAX_IMAGE_PIXELS:
        raise ValueError("Недопустимый размер изображения проекта")
    buffer = QBuffer()
    if not buffer.open(QIODevice.OpenModeFlag.WriteOnly):
        raise OSError("Не удалось создать буфер проекта")
    if not image.save(buffer, "PNG"):
        raise OSError("Не удалось закодировать слой проекта")
    raw = bytes(buffer.data())
    buffer.close()
    if len(raw) > PROJECT_MAX_ARCHIVE_ENTRY_BYTES:
        raise ValueError("Слишком большой слой проекта")
    return raw


def _validate_project_records(records: list) -> list:
    if not isinstance(records, list) or len(records) > PROJECT_MAX_SCENE_ITEMS:
        raise ValueError("Превышено допустимое количество элементов")
    checked = []
    for rec in records:
        if not isinstance(rec, dict) or rec.get("type") not in (
                "rect", "ellipse", "arrow", "sticker", "text"):
            raise ValueError("Неизвестный тип элемента проекта")
        typ = rec["type"]
        keys = ("pos", "z") + (
            ("a", "b", "color", "width") if typ == "arrow"
            else ("rect", "pen", "brush") if typ in ("rect", "ellipse")
            else ("rect", "pix") if typ == "sticker"
            else ("rect", "text", "font_size", "color")
        )
        if not all(key in rec for key in keys):
            raise ValueError("Отсутствуют обязательные поля элемента")
        for field, count in (("pos", 2), ("rect", 4), ("a", 2), ("b", 2)):
            if field not in rec:
                continue
            values = rec[field]
            if not isinstance(values, (tuple, list)) or len(values) != count:
                raise ValueError("Неправильная геометрия проекта")
            if any(not isinstance(v, (int, float)) or not math.isfinite(v)
                   or abs(v) > 1_000_000 for v in values):
                raise ValueError("Недопустимые координаты элемента")
        if not isinstance(rec["z"], (int, float)) or not math.isfinite(rec["z"]):
            raise ValueError("Недопустимый порядок элементов")
        if typ in ("rect", "ellipse"):
            pen = rec["pen"]
            if (not isinstance(pen, (list, tuple)) or len(pen) != 2 or
                    not isinstance(pen[0], int) or
                    not isinstance(pen[1], (int, float)) or
                    not math.isfinite(pen[1]) or not 0 <= pen[1] <= 200):
                raise ValueError("Неверные параметры линии")
            if rec["brush"] is not None and not isinstance(rec["brush"], int):
                raise ValueError("Неверная заливка")
        if typ == "arrow" and (not isinstance(rec["color"], int)
                               or not isinstance(rec["width"], int)
                               or not 1 <= rec["width"] <= 200):
            raise ValueError("Неверная стрелка")
        if typ == "text":
            if (not isinstance(rec["text"], str) or
                    len(rec["text"]) > 100_000 or
                    not isinstance(rec["font_size"], int) or
                    not 5 <= rec["font_size"] <= 300 or
                    not isinstance(rec["color"], int) or
                    not isinstance(rec.get("font_family", ""), str) or
                    len(rec.get("font_family", "")) > 120 or
                    not isinstance(rec.get("bold", False), bool) or
                    not isinstance(rec.get("italic", False), bool) or
                    rec.get("alignment", "left") not in ("left", "center", "right") or
                    not isinstance(rec.get("auto_fit", True), bool)):
                raise ValueError("Неверные параметры текста")
        if typ == "sticker":
            raw = rec["pix"]
            if not isinstance(raw, str) or len(raw) > 40_000_000:
                raise ValueError("Слишком большой стикер")
        checked.append(rec)
    return checked


def save_editable_project(path: Path, view: "CanvasView") -> bool:
    """ZIP-проект с двумя исходными слоями и редактируемыми элементами."""
    path = Path(path)
    temporary = None
    try:
        records = []
        for item in view._snapshot_scene():
            record = dict(item)
            if record["type"] == "sticker":
                raw = _project_png_bytes(record["pix"].toImage())
                record["pix"] = base64.b64encode(raw).decode("ascii")
            records.append(record)
        _validate_project_records(records)
        manifest = {
            "format": "NP_Screenshot", "version": EDITABLE_PROJECT_VERSION,
            "step_counter": int(view.step_counter), "items": records,
        }
        json_data = json.dumps(manifest, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(json_data) > PROJECT_MAX_ARCHIVE_ENTRY_BYTES:
            raise ValueError("Проект превышает допустимый размер")
        background = _project_png_bytes(view.bg_img)
        overlay = _project_png_bytes(view.ov_img)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix="." + path.stem + ".",
                                        suffix=".tmp", dir=str(path.parent))
        os.close(fd)
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED,
                             compresslevel=3) as archive:
            archive.writestr("project.json", json_data)
            archive.writestr("background.png", background)
            archive.writestr("overlay.png", overlay)
        os.replace(temporary, path)
        temporary = None
        return True
    except (OSError, ValueError, TypeError, zipfile.BadZipFile, RuntimeError):
        log.exception("Не удалось сохранить проект: %s", path)
        return False
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)


def load_editable_project(path: Path) -> tuple[QImage, QImage, list, int]:
    """Загрузка только данных: никаких pickle, исполняемых скриптов и извлечения ZIP на диск."""
    with zipfile.ZipFile(path, "r") as archive:
        names = archive.namelist()
        if (len(names) != 3 or set(names) !=
                {"project.json", "background.png", "overlay.png"}):
            raise ValueError("Неизвестная структура проекта")
        for item in archive.infolist():
            if item.file_size > PROJECT_MAX_ARCHIVE_ENTRY_BYTES:
                raise ValueError("Слишком большой файл внутри проекта")
        manifest = json.loads(archive.read("project.json"))
        if (not isinstance(manifest, dict) or manifest.get("format") != "NP_Screenshot"
                or manifest.get("version") != EDITABLE_PROJECT_VERSION):
            raise ValueError("Неподдерживаемая версия проекта")
        scene = _validate_project_records(manifest.get("items"))
        bg = QImage.fromData(archive.read("background.png"), "PNG")
        ov = QImage.fromData(archive.read("overlay.png"), "PNG")
    if (bg.isNull() or ov.isNull() or bg.size() != ov.size()
            or bg.width() * bg.height() > PROJECT_MAX_IMAGE_PIXELS):
        raise ValueError("Повреждённые или несовместимые слои проекта")
    restored = []
    for record in scene:
        entry = dict(record)
        if entry["type"] == "sticker":
            raw = base64.b64decode(entry["pix"], validate=True)
            if len(raw) > PROJECT_MAX_ARCHIVE_ENTRY_BYTES:
                raise ValueError("Слишком большой стикер")
            img = QImage.fromData(raw, "PNG")
            if img.isNull() or img.width() * img.height() > PROJECT_MAX_IMAGE_PIXELS:
                raise ValueError("Повреждённое изображение стикера")
            entry["pix"] = QPixmap.fromImage(img)
        restored.append(entry)
    counter = manifest.get("step_counter", 1)
    if not isinstance(counter, int) or not 1 <= counter <= 1_000_000:
        raise ValueError("Некорректный счётчик шагов")
    return (_normalized_image(bg), _normalized_image(ov), restored, counter)



def qpixmap_from_qimage(img: QImage) -> QPixmap:
    return QPixmap.fromImage(img)


def _normalized_image(img: QImage) -> QImage:
    """ARGB32 с devicePixelRatio = 1.

    Снимок с HiDPI-экрана приходит с DPR 1.5/2. Редактор везде работает в
    пикселях картинки, поэтому DPR сбрасываем, чтобы Qt не масштабировал
    слои «за кадром».
    """
    out = img.convertToFormat(QImage.Format_ARGB32)
    if out.devicePixelRatio() != 1.0:
        out = out.copy()
        out.setDevicePixelRatio(1.0)
    return out


def draw_spotlight(p: QPainter, rect: QRect, canvas_size: QSize) -> None:
    """Затемняет изображение вокруг выбранного прямоугольника."""
    bounds = QRect(0, 0, canvas_size.width(), canvas_size.height())
    hole = QRect(rect).normalized().intersected(bounds)
    if hole.isEmpty():
        return
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(0, 0, 0, 158))
    if hole.top() > 0:
        p.drawRect(QRect(bounds.left(), bounds.top(), bounds.width(), hole.top()))
    if hole.bottom() < bounds.bottom():
        p.drawRect(QRect(bounds.left(), hole.bottom() + 1, bounds.width(), bounds.bottom() - hole.bottom()))
    if hole.left() > 0:
        p.drawRect(QRect(bounds.left(), hole.top(), hole.left(), hole.height()))
    if hole.right() < bounds.right():
        p.drawRect(QRect(hole.right() + 1, hole.top(), bounds.right() - hole.right(), hole.height()))
    p.setPen(QPen(QColor(255, 210, 70, 235), 2))
    p.setBrush(Qt.NoBrush)
    p.drawRect(hole)
    p.restore()


def draw_ruler(p: QPainter, start: QPoint, end: QPoint, color: QColor, width: int = 2) -> None:
    """Линейка с засечками и точной длиной в пикселях."""
    dx, dy = end.x() - start.x(), end.y() - start.y()
    distance = math.hypot(dx, dy)
    if distance < 1:
        return
    nx, ny = -dy / distance, dx / distance
    tick = max(5.0, float(width) * 2.5)
    p.save()
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setPen(QPen(color, max(1, width), Qt.SolidLine, Qt.RoundCap))
    p.drawLine(QPointF(start), QPointF(end))
    for point in (start, end):
        p.drawLine(QPointF(point.x() - nx * tick, point.y() - ny * tick),
                   QPointF(point.x() + nx * tick, point.y() + ny * tick))
    label = f"{distance:.1f} px"
    font = QFont(); font.setBold(True); font.setPointSize(10)
    metrics = QFontMetrics(font)
    text_rect = QRectF((start.x() + end.x()) / 2 - metrics.horizontalAdvance(label) / 2 - 7,
                       (start.y() + end.y()) / 2 - metrics.height() - 10,
                       metrics.horizontalAdvance(label) + 14, metrics.height() + 8)
    p.setFont(font); p.setPen(Qt.NoPen); p.setBrush(QColor(20, 24, 32, 220))
    p.drawRoundedRect(text_rect, 5, 5)
    p.setPen(QColor(255, 255, 255)); p.drawText(text_rect, Qt.AlignCenter, label)
    p.restore()


def draw_callout(p: QPainter, rect: QRect, text: str, color: QColor) -> None:
    """Рисует поясняющую выноску с текстом и указателем."""
    r = QRect(rect).normalized()
    if r.width() < 24 or r.height() < 22:
        return
    p.save(); p.setRenderHint(QPainter.Antialiasing, True)
    tail = QPainterPath()
    tail.moveTo(r.left() + 24, r.bottom() - 1)
    tail.lineTo(r.left() + 8, r.bottom() + 18)
    tail.lineTo(r.left() + 48, r.bottom() - 1)
    tail.closeSubpath()
    p.setPen(QPen(QColor(70, 58, 25), 2)); p.setBrush(QColor(255, 244, 190, 245))
    p.drawPath(tail); p.drawRoundedRect(r, 8, 8)
    p.setPen(QColor(45, 42, 32))
    font = QFont(); font.setPointSize(11); p.setFont(font)
    p.drawText(r.adjusted(12, 8, -12, -8),
               Qt.AlignLeft | Qt.AlignVCenter | Qt.TextWordWrap, text)
    p.restore()


def draw_arrow(p: QPainter, start: QPointF, end: QPointF, color: QColor, width: int):
    p.save()
    pen = QPen(color, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.drawLine(start, end)

    angle = math.atan2(-(end.y() - start.y()), end.x() - start.x())
    head_len = max(10, width * 3)
    a1 = angle + math.radians(25)
    a2 = angle - math.radians(25)
    p.drawLine(
        end,
        QPointF(end.x() - head_len * math.cos(a1), end.y() + head_len * math.sin(a1)),
    )
    p.drawLine(
        end,
        QPointF(end.x() - head_len * math.cos(a2), end.y() + head_len * math.sin(a2)),
    )
    p.restore()


def apply_pixelate(img: QImage, center: QPoint, radius: int, px_size: int = 8):
    r = max(2, radius)
    rect = QRect(center.x() - r, center.y() - r, 2 * r, 2 * r).intersected(img.rect())
    if rect.isEmpty():
        return
    region = img.copy(rect)
    small = region.scaled(
        max(1, region.width() // px_size),
        max(1, region.height() // px_size),
        Qt.IgnoreAspectRatio,
        Qt.FastTransformation,
    )
    pixelated = small.scaled(region.size(), Qt.IgnoreAspectRatio, Qt.FastTransformation)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.SmoothPixmapTransform, False)
    painter.drawImage(rect.topLeft(), pixelated)
    painter.end()


def apply_gaussian_like_blur(img: QImage, center: QPoint, radius: int, kernel: int = 9):
    """Размытие круга радиуса radius средствами Qt (на C++, а не попиксельно в Python).

    Участок уменьшается в factor раз со сглаживанием (усреднение блоков) и
    растягивается обратно билинейно. По силе это примерно прежний двойной
    box-blur с ядром kernel, но работает за миллисекунды, а не секунды.
    """
    r = max(2, radius)
    rect = QRect(center.x() - r, center.y() - r, 2 * r, 2 * r).intersected(img.rect())
    if rect.isEmpty():
        return
    sub = img.copy(rect)
    factor = max(3, (kernel * 2) // 3)
    small = sub.scaled(
        max(1, sub.width() // factor),
        max(1, sub.height() // factor),
        Qt.IgnoreAspectRatio,
        Qt.SmoothTransformation,
    )
    blurred = small.scaled(sub.size(), Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    painter = QPainter(img)
    try:
        painter.setClipRect(rect, Qt.ReplaceClip)
        path = QPainterPath()
        path.addEllipse(QPointF(center), r, r)
        painter.setClipPath(path, Qt.IntersectClip)
        painter.drawImage(rect.topLeft(), blurred)
    finally:
        painter.end()


def flood_fill_into(
    sample: QImage, target: QImage, seed: QPoint, new_color: QColor, tol: int = 30
):
    """Заливка «ведром»: область похожих на seed пикселей sample закрашивается в target.

    Похожесть — как раньше: |ΔR|+|ΔG|+|ΔB| ≤ 3·tol (альфа не учитывается),
    пиксели target заменяются цветом new_color (вместе с его альфой).
    Работает по сырым 32-битным пикселям вместо QColor на каждую точку и
    пишет целые отрезки строк за раз — в разы быстрее на больших областях.
    """
    w, h = sample.width(), sample.height()
    sx, sy = seed.x(), seed.y()
    if not (0 <= sx < w and 0 <= sy < h):
        return
    if target.size() != sample.size():
        return
    if sample.format() != QImage.Format_ARGB32:
        sample = sample.convertToFormat(QImage.Format_ARGB32)
    if target.format() != QImage.Format_ARGB32:
        # Редактор держит слои в ARGB32; писать в другой формат напрямую нельзя.
        log.warning("flood_fill_into: unsupported target format %s", target.format())
        return

    src = memoryview(sample.constBits()).cast("I")       # 0xAARRGGBB, строка = w пикселей
    dst = memoryview(target.bits()).cast("I")
    v0 = src[sy * w + sx]
    r0, g0, b0 = (v0 >> 16) & 255, (v0 >> 8) & 255, v0 & 255
    lim = tol * 3
    fill_value = int(new_color.rgba()) & 0xFFFFFFFF
    visited = bytearray(w * h)

    def similar(i: int) -> bool:
        v = src[i]
        return (abs(((v >> 16) & 255) - r0) + abs(((v >> 8) & 255) - g0) + abs((v & 255) - b0)) <= lim

    stack = [(sx, sy)]
    while stack:
        x, y = stack.pop()
        row = y * w
        if visited[row + x] or not similar(row + x):
            continue
        xl = x
        while xl > 0 and not visited[row + xl - 1] and similar(row + xl - 1):
            xl -= 1
        xr = x
        while xr < w - 1 and not visited[row + xr + 1] and similar(row + xr + 1):
            xr += 1
        n = xr - xl + 1
        visited[row + xl:row + xr + 1] = b"\x01" * n
        dst[row + xl:row + xr + 1] = array("I", [fill_value]) * n
        for ny in (y - 1, y + 1):
            if not (0 <= ny < h):
                continue
            nrow = ny * w
            xi = xl
            while xi <= xr:
                if not visited[nrow + xi] and similar(nrow + xi):
                    stack.append((xi, ny))
                    while xi <= xr and not visited[nrow + xi] and similar(nrow + xi):
                        xi += 1
                xi += 1


def center_on_screen(win: QWidget, prefer_cursor: bool = True):
    screen = QGuiApplication.screenAt(QCursor.pos()) if prefer_cursor else None
    if screen is None:
        screen = win.screen() or QGuiApplication.primaryScreen()

    geo = screen.availableGeometry()
    fg = win.frameGeometry()
    if fg.isEmpty():
        win.ensurePolished()
        win.adjustSize()
        fg = win.frameGeometry()

    fg.moveCenter(geo.center())
    win.move(fg.topLeft())

class CapturableWindow(tuple):
    """Совместимая со снимками пара (заголовок, QRect) с HWND для записи видео."""

    def __new__(cls, title: str, rect: QRect, hwnd: int):
        entry = super().__new__(cls, (title, rect))
        entry.hwnd = int(hwnd)
        return entry


def window_entry_at_point(point: QPoint, windows: List[Tuple[str, QRect]]):
    """Верхнее подходящее окно вместе с HWND, если его предоставил Win32."""
    for entry in windows:
        rect = entry[1]
        if rect.contains(point) and rect.width() >= 40 and rect.height() >= 30:
            return entry
    return None


def window_at_point(point: QPoint, windows: List[Tuple[str, QRect]]) -> Optional[QRect]:
    """Возвращает первое подходящее окно; входной список упорядочен по Z-order."""
    entry = window_entry_at_point(point, windows)
    return QRect(entry[1]) if entry is not None else None


def _native_window_to_qt_rect(native_rect: QRect) -> QRect:
    """Переводит физические координаты Win32 в логические координаты Qt."""
    screens = QGuiApplication.screens()
    if not screens:
        return native_rect
    best = None
    best_overlap = 0
    for screen in screens:
        geo = screen.geometry()
        scale = max(1.0, float(screen.devicePixelRatio()))
        physical = QRect(geo.topLeft(), QSize(
            int(round(geo.width() * scale)),
            int(round(geo.height() * scale)),
        ))
        inter = physical.intersected(native_rect)
        overlap = max(0, inter.width()) * max(0, inter.height())
        if overlap > best_overlap:
            best, best_overlap = (geo, scale), overlap
    if best is None:
        return native_rect
    geo, scale = best
    return QRect(
        geo.left() + int(round((native_rect.left() - geo.left()) / scale)),
        geo.top() + int(round((native_rect.top() - geo.top()) / scale)),
        max(1, int(round(native_rect.width() / scale))),
        max(1, int(round(native_rect.height() / scale))),
    )


def list_capturable_windows() -> List[Tuple[str, QRect]]:
    """Снимок списка видимых окон в порядке Windows Z-order, до показа оверлея."""
    if sys.platform != "win32":
        return []
    windows: List[Tuple[str, QRect]] = []
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = ctypes.c_long
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL
        try:
            dwm = ctypes.WinDLL("dwmapi")
            dwm.DwmGetWindowAttribute.argtypes = [
                wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
            dwm.DwmGetWindowAttribute.restype = ctypes.c_long
        except OSError:
            dwm = None
        own_pid = os.getpid()

        @callback_type
        def visit(hwnd, _param):
            try:
                if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                    return True
                if user32.GetWindowLongW(hwnd, -20) & 0x80:
                    return True
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value == own_pid:
                    return True
                length = user32.GetWindowTextLengthW(hwnd)
                if length <= 0 or length > 2048:
                    return True
                name = ctypes.create_unicode_buffer(length + 1)
                if not user32.GetWindowTextW(hwnd, name, length + 1):
                    return True
                rect = wintypes.RECT()
                if dwm is not None:
                    cloaked = wintypes.DWORD()
                    if dwm.DwmGetWindowAttribute(
                            hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0:
                        if cloaked.value:
                            return True
                    if dwm.DwmGetWindowAttribute(
                            hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect)) != 0:
                        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                            return True
                elif not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                    return True
                raw = QRect(
                    rect.left, rect.top,
                    max(0, rect.right - rect.left),
                    max(0, rect.bottom - rect.top),
                )
                logical = _native_window_to_qt_rect(raw)
                if logical.width() >= 40 and logical.height() >= 30:
                    windows.append(CapturableWindow(name.value, logical, int(hwnd)))
            except (OSError, ValueError, RuntimeError, AttributeError):
                log.debug("Не удалось прочитать геометрию окна", exc_info=True)
            return True

        user32.EnumWindows(visit, 0)
    except (OSError, ValueError, AttributeError):
        log.exception("Получение списка окон недоступно")
    return windows


class SelectionOverlay:
    """Затемнённый слой выбора области поверх всех мониторов.

    frozen=True (скриншот): экраны снимаются ДО показа слоя, слой показывает
    этот «замороженный» кадр, а картинка вырезается из него же. Так в снимок не
    попадает затемнение, а открытые меню и подсказки остаются на кадре.
    frozen=False: живой рабочий стол под слоем.

    switchable=True: сверху две группы переключателей — действие
    («Скриншот», «Запись экрана», «Текст») и объект («Область», «Окно», «Экран»).
    Tab переключает действие, Shift+Tab — объект. Режимы совместимы
    с прежними вызовами через атрибут mode ("shot", "window", "record" и др.).

    ЛКМ — выделить, ПКМ или Esc — отмена. Клик без перетаскивания (в режиме
    frozen или switchable) берёт весь монитор под курсором.
    """

    _DIM = QColor(0, 0, 0, 150)
    # Открытый сейчас слой. Хук клавиатуры шлёт ему Esc/Tab напрямую: окно слоя
    # часто не получает фокус (Windows не отдаёт передний план), и обычные
    # keyPressEvent до него не доходят.
    active: Optional["SelectionOverlay"] = None
    MODE_SHOT = "shot"
    MODE_RECORD = "record"
    MODE_RECORD_WINDOW = "record_window"
    MODE_OCR = "ocr"
    MODE_OCR_WINDOW = "ocr_window"
    MODE_WINDOW = "window"
    MODE_SCREEN = "screen"
    MODE_RECORD_SCREEN = "record_screen"
    MODE_OCR_SCREEN = "ocr_screen"
    _MODES = (MODE_SHOT, MODE_WINDOW, MODE_RECORD, MODE_RECORD_WINDOW,
              MODE_OCR, MODE_OCR_WINDOW, MODE_SCREEN, MODE_RECORD_SCREEN, MODE_OCR_SCREEN)
    _ACTIONS = (MODE_SHOT, MODE_RECORD, MODE_OCR)
    _TARGETS = ("area", "window", "screen")
    _ASPECT_RATIOS = (None, 16 / 9, 4 / 3, 1.0)
    _ASPECT_LABELS = ("Свободно", "16:9", "4:3", "1:1")
    _BAR_BUTTONS = (
        "kind:shot", "kind:record", "kind:ocr", "target:area", "target:window", "target:screen",
    )
    _BAR_LABELS = {
        "kind:shot": "📷  Скриншот",
        "kind:record": "⏺  Запись экрана",
        "kind:ocr": "🔤  Текст",
        "target:area": "▧  Область",
        "target:window": "▣  Окно",
        "target:screen": "▣  Экран",
    }

    class _Pane(QWidget):
        def __init__(self, mgr: "SelectionOverlay", screen, frozen: Optional[QPixmap]):
            super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
            self.setAttribute(Qt.WA_TranslucentBackground)
            self.setMouseTracking(True)
            self.setCursor(Qt.CrossCursor)
            self.setFocusPolicy(Qt.StrongFocus)
            self.mgr = mgr
            self.scr = screen
            self._frozen = frozen
            self.has_bar = False
            self._bar_font = QFont(self.font())
            self._bar_font.setPointSize(max(10, self._bar_font.pointSize() + 1))
            self._bar_font.setBold(True)
            self._hint_font = QFont(self.font())
            self.setGeometry(screen.geometry())

        def showPane(self):
            self.show()
            self.raise_()

        # ── панель режимов ──
        def _bar_layout(self) -> Tuple[QRect, List[Tuple[str, QRect]], QRect]:
            """Кнопки действия и объекта в двух подписанных группах."""
            fm = QFontMetrics(self._bar_font)
            fm_hint = QFontMetrics(self._hint_font)
            pad_x, pad_y, gap, margin, group_gap = 14, 7, 4, 8, 20
            groups = (
                SelectionOverlay._BAR_BUTTONS[:3],
                SelectionOverlay._BAR_BUTTONS[3:],
            )
            labels = {key: self.mgr.bar_label(key)
                      for key in SelectionOverlay._BAR_BUTTONS}
            h_btn = fm.height() + 2 * pad_y
            widths = {
                key: fm.horizontalAdvance(labels[key]) + 2 * pad_x
                for group in groups for key in group
            }
            groups_width = [
                sum(widths[key] for key in group) + gap * (len(group) - 1)
                for group in groups
            ]
            buttons_w = sum(groups_width) + group_gap
            hint = self.mgr.bar_hint()
            inner_w = max(buttons_w, fm_hint.horizontalAdvance(hint) + 8)
            header_h = fm_hint.height() + 2
            bar_h = header_h + h_btn + fm_hint.height() + 3 * margin
            bar = QRect(0, 0, inner_w + 2 * margin, bar_h)
            bar.moveTopLeft(QPoint((self.width() - bar.width()) // 2, 16))
            x = bar.left() + margin + (inner_w - buttons_w) // 2
            button_top = bar.top() + margin + header_h
            buttons: List[Tuple[str, QRect]] = []
            for group_index, group in enumerate(groups):
                for index, key in enumerate(group):
                    w = widths[key]
                    buttons.append((key, QRect(x, button_top, w, h_btn)))
                    x += w
                    if index + 1 < len(group):
                        x += gap
                if group_index + 1 < len(groups):
                    x += group_gap
            hint_rect = QRect(
                bar.left() + margin,
                button_top + h_btn + margin // 2,
                inner_w,
                fm_hint.height() + 2,
            )
            return bar, buttons, hint_rect

        def _bar_visible(self) -> bool:
            return self.has_bar and self.mgr.switchable and self.mgr._origin_g is None

        def _paint_bar(self, p: QPainter) -> None:
            bar, buttons, hint_rect = self._bar_layout()
            p.setRenderHint(QPainter.Antialiasing, True)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(32, 33, 36, 235))
            p.drawRoundedRect(bar, 10, 10)
            p.setFont(self._bar_font)
            current_kind = self.mgr.capture_kind()
            current_target = self.mgr.capture_target()
            for key, rect in buttons:
                selected = (
                    (key == f"kind:{current_kind}")
                    or (key == f"target:{current_target}")
                )
                enabled = self.mgr.capture_button_enabled(key)
                bg = QColor(26, 115, 232) if selected else QColor(60, 64, 67)
                if not enabled:
                    bg = QColor(48, 50, 53)
                p.setPen(Qt.NoPen)
                p.setBrush(bg)
                p.drawRoundedRect(rect, 7, 7)
                p.setPen(QColor(255, 255, 255) if enabled else QColor(130, 130, 130))
                p.drawText(rect, Qt.AlignCenter, self.mgr.bar_label(key))

            p.setFont(self._hint_font)
            p.setPen(QColor(185, 192, 206))
            action_buttons = [rect for key, rect in buttons if key.startswith("kind:")]
            target_buttons = [rect for key, rect in buttons if key.startswith("target:")]
            for caption, group in (("ДЕЙСТВИЕ", action_buttons),
                                   ("ОБЪЕКТ", target_buttons)):
                area = QRect(group[0].left(), bar.top() + 4,
                             group[-1].right() - group[0].left() + 1,
                             self._hint_font.pointSize() + 8)
                p.drawText(area, Qt.AlignCenter, caption)
            p.setPen(QColor(200, 200, 200))
            p.drawText(hint_rect, Qt.AlignCenter, self.mgr.bar_hint())
            p.setRenderHint(QPainter.Antialiasing, False)

        def _bar_hit(self, pos: QPoint) -> Optional[str]:
            """Возвращает кнопку действия/объекта или 'bar' для пустой панели."""
            if not self._bar_visible():
                return None
            bar, buttons, _hint = self._bar_layout()
            for key, rect in buttons:
                if rect.contains(pos):
                    return key
            return "bar" if bar.contains(pos) else None

        # ── события ──
        def event(self, e):
            #НП: Tab меняет действие, Shift+Tab — объект (область/окно).
            if e.type() == QEvent.KeyPress and e.key() in (Qt.Key_Tab, Qt.Key_Backtab):
                if e.key() == Qt.Key_Backtab or e.modifiers() & Qt.ShiftModifier:
                    self.mgr.toggle_target()
                else:
                    self.mgr.toggle_mode()
                return True
            if (e.type() == QEvent.KeyPress and e.key() == Qt.Key_R
                    and not (e.modifiers() & (Qt.ControlModifier | Qt.AltModifier))
                    and self.mgr._origin_g is None):
                self.mgr.cycle_aspect_ratio()
                return True
            return super().event(e)

        def mousePressEvent(self, e: QMouseEvent):
            if e.button() == Qt.LeftButton:
                hit = self._bar_hit(e.position().toPoint())
                if hit is not None:
                    if hit in SelectionOverlay._BAR_BUTTONS:
                        self.mgr.choose_bar_button(hit)
                    return
                g = e.globalPosition().toPoint()
                if self.mgr.capture_target() == "window":
                    self.mgr._on_pick_window(g)
                    return
                if self.mgr.capture_target() == "screen":
                    self.mgr._on_pick_screen(g)
                    return
                self.mgr._on_press(g)
                for p in self.mgr._panes:
                    p.update()
            elif e.button() == Qt.RightButton:
                self.mgr._cancel()

        def mouseMoveEvent(self, e: QMouseEvent):
            if self.mgr._origin_g is not None:
                g = e.globalPosition().toPoint()
                self.mgr._on_move(g)
                for p in self.mgr._panes:
                    p.update()
            else:
                if self.mgr.capture_target() == "window":
                    self.mgr._on_window_hover(e.globalPosition().toPoint())
                elif self.mgr.capture_target() == "screen":
                    self.mgr._on_screen_hover(e.globalPosition().toPoint())
                if self.has_bar:
                    over_bar = self._bar_hit(e.position().toPoint()) is not None
                    self.setCursor(Qt.ArrowCursor if over_bar else Qt.CrossCursor)

        def mouseReleaseEvent(self, e: QMouseEvent):
            if e.button() == Qt.LeftButton and self.mgr._origin_g is not None:
                g = e.globalPosition().toPoint()
                self.mgr._on_release(g)

        def keyPressEvent(self, e):
            if e.key() == Qt.Key_Escape:
                self.mgr._cancel()

        def _paint_magnifier(self, painter: QPainter) -> None:
            if (self._frozen is None or self.mgr._origin_g is None
                    or self.mgr._current_g is None):
                return
            dpr = max(1.0, float(self._frozen.devicePixelRatio()))
            local = self.mapFromGlobal(self.mgr._current_g)
            cx = round(local.x() * dpr)
            cy = round(local.y() * dpr)
            side = max(24, round(42 * dpr))
            source = QRect(cx - side // 2, cy - side // 2, side, side).intersected(
                QRect(0, 0, self._frozen.width(), self._frozen.height()))
            if source.width() < 4 or source.height() < 4:
                return
            crop = self._frozen.copy(source)
            size = 144
            x = min(max(8, local.x() + 22), max(8, self.width() - size - 8))
            y = min(max(8, local.y() + 22), max(8, self.height() - size - 8))
            target = QRect(x, y, size, size)
            painter.save()
            painter.setRenderHint(QPainter.SmoothPixmapTransform, False)
            painter.setPen(QPen(QColor(0, 0, 0, 230), 4))
            painter.setBrush(QColor(24, 26, 30, 235))
            painter.drawRoundedRect(target.adjusted(-3, -3, 3, 3), 7, 7)
            painter.drawPixmap(target, crop)
            painter.setPen(QPen(QColor(255, 255, 255, 220), 1))
            painter.drawRect(target)
            painter.setPen(QPen(QColor(255, 65, 65, 230), 1))
            painter.drawLine(target.center().x(), target.top() + 5,
                             target.center().x(), target.bottom() - 5)
            painter.drawLine(target.left() + 5, target.center().y(),
                             target.right() - 5, target.center().y())
            painter.restore()

        def paintEvent(self, _):
            p = QPainter(self)
            p.setRenderHint(QPainter.Antialiasing, False)
            r_global: Optional[QRect] = None
            r_local = QRect()
            inter = QRect()
            if self.mgr.capture_target() == "window":
                r_global = self.mgr._hover_window_g
            elif self.mgr.capture_target() == "screen":
                r_global = self.mgr._hover_screen_g
            elif self.mgr._origin_g is not None and self.mgr._current_g is not None:
                r_global = QRect(self.mgr._origin_g, self.mgr._current_g).normalized()
            if r_global is not None:
                r_local = r_global.translated(-self.geometry().topLeft())
                inter = r_local.intersected(self.rect())

            if self._frozen is not None and self.mgr.capture_kind() != "record":
                p.drawPixmap(self.rect(), self._frozen)
                dim = QRegion(self.rect())
                if not inter.isEmpty():
                    dim = dim.subtracted(QRegion(inter))
                p.setClipRegion(dim)
                p.fillRect(self.rect(), SelectionOverlay._DIM)
                p.setClipping(False)
            else:
                # живой рабочий стол: полупрозрачное затемнение, выделение — «дырка»
                p.setCompositionMode(QPainter.CompositionMode_Source)
                p.fillRect(self.rect(), SelectionOverlay._DIM)
                if not inter.isEmpty():
                    p.fillRect(inter, Qt.transparent)
                p.setCompositionMode(QPainter.CompositionMode_SourceOver)

            if r_global is not None and not inter.isEmpty():
                record = self.mgr.capture_kind() == "record"
                # направляющие от краёв выделения до краёв экрана
                p.setPen(QPen(QColor(255, 255, 255, 80), 1, Qt.DashLine))
                sr = self.rect()
                p.drawLine(r_local.left(), sr.top(), r_local.left(), sr.bottom())
                p.drawLine(r_local.right(), sr.top(), r_local.right(), sr.bottom())
                p.drawLine(sr.left(), r_local.top(), sr.right(), r_local.top())
                p.drawLine(sr.left(), r_local.bottom(), sr.right(), r_local.bottom())
                p.setPen(QPen(QColor(0, 0, 0, 200), 1))  # 1px, снаружи
                p.drawRect(r_local.adjusted(-1, -1, 1, 1))
                ocr = self.mgr.capture_kind() == "ocr"
                frame = QColor(234, 67, 53) if record else (QColor(52, 168, 83) if ocr else QColor(255, 255, 255))
                p.setPen(QPen(frame, 1))
                p.drawRect(r_local)
                p.setBrush(Qt.NoBrush)
                info = (f"X: {r_global.left()}  Y: {r_global.top()}  "
                        f"W: {r_global.width()}  H: {r_global.height()}")
                if record:
                    info = "⏺ Запись · " + info
                elif ocr:
                    info = "🔤 Текст · " + info
                elif self.mgr.capture_target() == "window":
                    info = "▣ Окно · " + info
                elif self.mgr.capture_target() == "screen":
                    info = "▣ Экран · " + info
                metrics = p.fontMetrics()
                label_h = metrics.height() + 8
                label_y = r_local.top() - label_h
                if label_y < sr.top():  # у верхнего края экрана — подпись внутрь выделения
                    label_y = r_local.top() + 2
                rect = QRect(r_local.left(), label_y, metrics.horizontalAdvance(info) + 12, label_h)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(0, 0, 0, 200))
                p.drawRect(rect)
                p.setPen(QColor(255, 255, 255))
                p.drawText(rect.adjusted(6, 4, -6, -4), Qt.AlignLeft | Qt.AlignVCenter, info)

            self._paint_magnifier(p)
            if self._bar_visible():
                self._paint_bar(p)
            p.end()

    def __init__(
        self,
        frozen: bool = False,
        switchable: bool = False,
        mode: str = MODE_SHOT,
        record_available: bool = True,
        record_unavailable_reason: str = "",
    ):
        self._frozen = frozen
        self._windows = list_capturable_windows() if sys.platform == "win32" else []
        self._hover_window_g: Optional[QRect] = None
        self._hover_screen_g: Optional[QRect] = None
        self.selected_window_hwnd: Optional[int] = None
        self.selected_window_title = ""
        self.switchable = switchable
        self.record_available = record_available
        self._record_unavailable_reason = record_unavailable_reason
        self.mode = mode if self.mode_enabled(mode) else self.MODE_SHOT
        self._shots: List[Tuple[QRect, QPixmap]] = []
        self._panes: List[SelectionOverlay._Pane] = []
        bar_screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        for screen in QGuiApplication.screens():
            shot: Optional[QPixmap] = None
            if frozen:
                pm = screen.grabWindow(0)
                if not pm.isNull():
                    shot = pm
                    self._shots.append((QRect(screen.geometry()), pm))
            pane = SelectionOverlay._Pane(self, screen, shot)
            pane.has_bar = screen is bar_screen
            self._panes.append(pane)
        if self._panes and not any(p.has_bar for p in self._panes):
            self._panes[0].has_bar = True
        self._origin_g: Optional[QPoint] = None
        self._current_g: Optional[QPoint] = None
        self.aspect_ratio: Optional[float] = None
        self.selection_made = lambda rect: None

    @classmethod
    def mode_for_choice(cls, kind: str, target: str) -> Optional[str]:
        """Режим выполнения определяется независимыми действием и объектом."""
        return {
            ("shot", "area"): cls.MODE_SHOT,
            ("shot", "window"): cls.MODE_WINDOW,
            ("shot", "screen"): cls.MODE_SCREEN,
            ("record", "area"): cls.MODE_RECORD,
            ("record", "window"): cls.MODE_RECORD_WINDOW,
            ("record", "screen"): cls.MODE_RECORD_SCREEN,
            ("ocr", "area"): cls.MODE_OCR,
            ("ocr", "window"): cls.MODE_OCR_WINDOW,
            ("ocr", "screen"): cls.MODE_OCR_SCREEN,
        }.get((kind, target))

    def capture_kind(self) -> str:
        if self.mode in (self.MODE_RECORD, self.MODE_RECORD_WINDOW, self.MODE_RECORD_SCREEN):
            return "record"
        if self.mode in (self.MODE_OCR, self.MODE_OCR_WINDOW, self.MODE_OCR_SCREEN):
            return "ocr"
        return "shot"

    def capture_target(self) -> str:
        if self.mode in (self.MODE_SCREEN, self.MODE_RECORD_SCREEN, self.MODE_OCR_SCREEN):
            return "screen"
        return ("window" if self.mode in (
            self.MODE_WINDOW, self.MODE_RECORD_WINDOW, self.MODE_OCR_WINDOW,
        ) else "area")

    def capture_button_enabled(self, key: str) -> bool:
        if key == "ratio":
            return self.capture_target() == "area"
        group, _, choice = key.partition(":")
        if group == "kind" and choice in self._ACTIONS:
            return self.mode_enabled(self.mode_for_choice(choice, self.capture_target()))
        if group == "target" and choice in self._TARGETS:
            return self.mode_enabled(self.mode_for_choice(self.capture_kind(), choice))
        return False

    def bar_label(self, key: str) -> str:
        if key == "ratio":
            index = self._ASPECT_RATIOS.index(self.aspect_ratio)
            return "⤢  " + self._ASPECT_LABELS[index]
        return self._BAR_LABELS.get(key, key)

    def cycle_aspect_ratio(self) -> None:
        if self.capture_target() != "area":
            return
        current = self._ASPECT_RATIOS.index(self.aspect_ratio)
        self.aspect_ratio = self._ASPECT_RATIOS[(current + 1) % len(self._ASPECT_RATIOS)]
        for pane in self._panes:
            pane.update()

    def choose_bar_button(self, key: str) -> None:
        group, _, value = key.partition(":")
        if key == "ratio":
            self.cycle_aspect_ratio()
        elif group == "kind" and value in self._ACTIONS:
            self.set_capture_kind(value)
        elif group == "target" and value in self._TARGETS:
            self.set_capture_target(value)

    def set_capture_kind(self, kind: str) -> None:
        mode = self.mode_for_choice(kind, self.capture_target())
        if mode is not None:
            self.set_mode(mode)

    def set_capture_target(self, target: str) -> None:
        mode = self.mode_for_choice(self.capture_kind(), target)
        if mode is not None:
            self.set_mode(mode)

    def bar_hint(self) -> str:
        if self.capture_target() == "window":
            action = "Наведите на окно и нажмите ЛКМ"
        elif self.capture_target() == "screen":
            action = "Выберите монитор и нажмите ЛКМ"
        else:
            index = self._ASPECT_RATIOS.index(self.aspect_ratio)
            action = "Выделите область · R: " + self._ASPECT_LABELS[index]
        if not self.record_available:
            warning = self._record_unavailable_reason or "Запись недоступна"
            return f"{action} · {warning} · Esc — отмена"
        return f"{action} · Tab — действие · Shift+Tab — объект · Esc — отмена"

    def mode_enabled(self, mode: Optional[str]) -> bool:
        if mode in (self.MODE_RECORD, self.MODE_RECORD_SCREEN):
            return self.record_available
        if mode == self.MODE_RECORD_WINDOW:
            return self.record_available and sys.platform.startswith("win")
        if mode in (self.MODE_OCR, self.MODE_OCR_WINDOW, self.MODE_OCR_SCREEN):
            return sys.platform.startswith("win")
        if mode == self.MODE_WINDOW:
            return sys.platform.startswith("win")
        return mode in (self.MODE_SHOT, self.MODE_SCREEN)

    def set_mode(self, mode: str) -> None:
        if not self.mode_enabled(mode):
            return
        if mode != self.mode:
            self.mode = mode
            if self.switchable:
                remember_capture_selection(self.capture_kind(), self.capture_target())
            self.selected_window_hwnd = None
            self.selected_window_title = ""
            self._hover_window_g = (
                window_at_point(QCursor.pos(), self._windows)
                if self.capture_target() == "window" else None
            )
            self._hover_screen_g = (
                self._screen_rect_at(QCursor.pos())
                if self.capture_target() == "screen" else None
            )
            for p in self._panes:
                p.update()

    def toggle_mode(self) -> None:
        """Tab: меняем действие, оставляя выбор объекта неизменным."""
        if self.switchable and self._origin_g is None:
            current = self.capture_kind()
            index = self._ACTIONS.index(current)
            for step in range(1, len(self._ACTIONS) + 1):
                candidate = self._ACTIONS[(index + step) % len(self._ACTIONS)]
                mode = self.mode_for_choice(candidate, self.capture_target())
                if self.mode_enabled(mode):
                    self.set_mode(mode)
                    return

    def toggle_target(self) -> None:
        """Shift+Tab: меняем объект, оставляя действие неизменным."""
        if self.switchable and self._origin_g is None:
            index = self._TARGETS.index(self.capture_target())
            for step in range(1, len(self._TARGETS) + 1):
                target = self._TARGETS[(index + step) % len(self._TARGETS)]
                if self.mode_enabled(self.mode_for_choice(self.capture_kind(), target)):
                    self.set_capture_target(target)
                    return

    def shots(self) -> List[Tuple[QRect, QPixmap]]:
        """Замороженные кадры экранов: (логическая геометрия экрана, снимок)."""
        return list(self._shots)

    def begin(self):
        self._origin_g = self._current_g = None
        self.selected_window_hwnd = None
        self.selected_window_title = ""
        if self.capture_target() == "window":
            self._hover_window_g = window_at_point(QCursor.pos(), self._windows)
        self._hover_screen_g = (self._screen_rect_at(QCursor.pos())
                                if self.capture_target() == "screen" else None)
        SelectionOverlay.active = self
        bar_pane = None
        for p in self._panes:
            p.showPane()
            if p.has_bar:
                bar_pane = p
        # Фокус (для Tab и Esc) — окну на экране под курсором.
        for p in ([bar_pane] if bar_pane is not None else self._panes[-1:]):
            p.activateWindow()
            p.setFocus(Qt.ActiveWindowFocusReason)

    def isVisible(self) -> bool:
        return any(p.isVisible() for p in self._panes)

    def hide(self):
        if SelectionOverlay.active is self:
            SelectionOverlay.active = None
        for p in self._panes:
            p.hide()

    def dispose(self) -> None:
        """Удаляет окна слоя, чтобы они не копились в памяти после каждого снимка."""
        if SelectionOverlay.active is self:
            SelectionOverlay.active = None
        for p in self._panes:
            p.hide()
            p.deleteLater()
        self._panes = []

    @staticmethod
    def _screen_rect_at(global_pos: QPoint) -> Optional[QRect]:
        screen = QGuiApplication.screenAt(global_pos)
        if screen is None:
            return None
        rect = QRect(screen.geometry())
        return rect if rect.isValid() else None

    def _on_screen_hover(self, global_pos: QPoint) -> None:
        candidate = self._screen_rect_at(global_pos)
        if candidate != self._hover_screen_g:
            self._hover_screen_g = candidate
            for pane in self._panes:
                pane.update()

    def _on_pick_screen(self, global_pos: QPoint) -> None:
        rect = self._screen_rect_at(global_pos)
        if rect is None:
            return
        self._origin_g = self._current_g = None
        self._hover_screen_g = None
        self.hide()
        self.selection_made(rect)

    def _on_window_hover(self, global_pos: QPoint) -> None:
        candidate = window_at_point(global_pos, self._windows)
        if candidate != self._hover_window_g:
            self._hover_window_g = candidate
            for pane in self._panes:
                pane.update()

    def _on_pick_window(self, global_pos: QPoint) -> None:
        entry = window_entry_at_point(global_pos, self._windows)
        if entry is None:
            return
        if getattr(self, "mode", self.MODE_WINDOW) == self.MODE_RECORD_WINDOW:
            hwnd = getattr(entry, "hwnd", None)
            if not hwnd:
                log.warning("Не удалось определить HWND выбранного окна для записи")
                return
            self.selected_window_hwnd = hwnd
            self.selected_window_title = entry[0]
        self._hover_window_g = None
        self.hide()
        self.selection_made(QRect(entry[1]))

    def _on_press(self, g: QPoint):
        self._origin_g = g
        self._current_g = g

    def _snap_point_to_window(self, point: QPoint) -> QPoint:
        if self.capture_target() != "area" or not self._windows:
            return QPoint(point)
        x, y = point.x(), point.y()
        threshold = 9
        best_x = (threshold + 1, x)
        best_y = (threshold + 1, y)
        for entry in self._windows:
            rect = entry[1]
            for edge in (rect.left(), rect.right()):
                distance = abs(x - edge)
                if distance < best_x[0]:
                    best_x = (distance, edge)
            for edge in (rect.top(), rect.bottom()):
                distance = abs(y - edge)
                if distance < best_y[0]:
                    best_y = (distance, edge)
        if best_x[0] <= threshold:
            x = best_x[1]
        if best_y[0] <= threshold:
            y = best_y[1]
        return QPoint(x, y)

    def _constrain_selection_point(self, point: QPoint) -> QPoint:
        ratio = self.aspect_ratio
        if ratio is None or self._origin_g is None:
            return QPoint(point)
        dx, dy = point.x() - self._origin_g.x(), point.y() - self._origin_g.y()
        if dx == 0 and dy == 0:
            return QPoint(point)
        width, height = abs(dx), abs(dy)
        if width / max(1, height) > ratio:
            height = max(1, round(width / ratio))
        else:
            width = max(1, round(height * ratio))
        return QPoint(self._origin_g.x() + (width if dx >= 0 else -width),
                      self._origin_g.y() + (height if dy >= 0 else -height))

    def _on_move(self, g: QPoint):
        point = self._snap_point_to_window(g)
        self._current_g = self._constrain_selection_point(point)

    def _on_release(self, g: QPoint):
        self._on_move(g)
        g = self._current_g
        rect = QRect(self._origin_g, self._current_g).normalized()
        if (self._frozen or self.switchable) and rect.width() < 4 and rect.height() < 4:
            screen = QGuiApplication.screenAt(g)
            if screen is not None:
                rect = QRect(screen.geometry())  # клик без выделения — весь монитор
        self._origin_g = self._current_g = None
        self.hide()
        self.selection_made(rect)

    def _cancel(self):
        self._origin_g = self._current_g = None
        self.hide()
        self.selection_made(None)


class Tool(Enum):
    PAN = auto()
    PEN = auto()
    HIGHLIGHT = auto()
    RECT = auto()
    ARROW = auto()
    ELLIPSE = auto()
    TEXT = auto()
    BLUR = auto()
    PIXELATE = auto()
    CROP = auto()
    REDACT = auto()
    STEP = auto()
    FILL = auto()
    ERASER = auto()
    SPOTLIGHT = auto()
    CALLOUT = auto()
    RULER = auto()


class StickerItem(QGraphicsItem):
    HANDLE = 7

    def __init__(self, pix: QPixmap, max_size: QSize):
        super().__init__()
        self.setFlags(
            QGraphicsItem.ItemIsMovable
           | QGraphicsItem.ItemIsSelectable
            | QGraphicsItem.ItemSendsGeometryChanges
            | QGraphicsItem.ItemIsFocusable
        )
        self.setAcceptHoverEvents(True)
        self._pix = pix
        w, h = pix.width(), pix.height()
        scale = min(1.0, min(max_size.width() / max(1, w), max_size.height() / max(1, h)))
        self._rect = QRectF(0, 0, max(1, w * scale), max(1, h * scale))
        self._hover_handle = None
        self._resize_handle = None
        self._start_rect = QRectF()
        self._start_pos = QPointF()
        self._show_handles: bool = False
        self.setZValue(2)

    def boundingRect(self) -> QRectF:
        hs = self.HANDLE
        return self._rect.adjusted(-hs, -hs, hs, hs)

    def _handles(self):
        r = self._rect
        hs = self.HANDLE
        return {
            "tl": QRectF(r.left()-hs,  r.top()-hs,    2*hs, 2*hs),
            "tr": QRectF(r.right()-hs, r.top()-hs,    2*hs, 2*hs),
            "bl": QRectF(r.left()-hs,  r.bottom()-hs, 2*hs, 2*hs),
            "br": QRectF(r.right()-hs, r.bottom()-hs, 2*hs, 2*hs),
            "l":  QRectF(r.left()-hs,  r.center().y()-hs, 2*hs, 2*hs),
            "r":  QRectF(r.right()-hs, r.center().y()-hs, 2*hs, 2*hs),
            "t":  QRectF(r.center().x()-hs, r.top()-hs,    2*hs, 2*hs),
            "b":  QRectF(r.center().x()-hs, r.bottom()-hs, 2*hs, 2*hs),
        }

    def _cursor_for(self, h):
        return {
            "tl": Qt.SizeFDiagCursor, "br": Qt.SizeFDiagCursor,
            "tr": Qt.SizeBDiagCursor, "bl": Qt.SizeBDiagCursor,
            "l": Qt.SizeHorCursor, "r": Qt.SizeHorCursor,
            "t": Qt.SizeVerCursor, "b": Qt.SizeVerCursor
        }.get(h, Qt.ArrowCursor)

    def paint(self, p: QPainter, opt, widget=None):
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        p.drawPixmap(self._rect, self._pix, self._pix.rect())
        if self._show_handles:
            p.setPen(QPen(QColor(0, 0, 0, 160), 1, Qt.DashLine))
            p.setBrush(Qt.NoBrush)
            p.drawRect(self._rect)
            p.setPen(QPen(QColor(255, 255, 255), 1))
            for rc in self._handles().values():
                p.setBrush(QColor(0, 0, 0))
                p.drawRect(rc)

    def hoverMoveEvent(self, e):
        pos = e.pos()
        self._hover_handle = None
        if self._show_handles:
            for name, rc in self._handles().items():
                if rc.contains(pos):
                    self._hover_handle = name
                    break
            self.setCursor(self._cursor_for(self._hover_handle))
        else:
            self.setCursor(Qt.ArrowCursor)
        super().hoverMoveEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self._show_handles:
            for name, rc in self._handles().items():
                if rc.contains(e.pos()):
                    self._resize_handle = name
                    self._start_rect = QRectF(self._rect)
                    self._start_pos = e.scenePos()
                    e.accept()
                    return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._resize_handle:
            delta = e.scenePos() - self._start_pos
            r = QRectF(self._start_rect)
            if "l" in self._resize_handle: r.setLeft(r.left() + delta.x())
            if "r" in self._resize_handle: r.setRight(r.right() + delta.x())
            if "t" in self._resize_handle: r.setTop(r.top() + delta.y())
            if "b" in self._resize_handle: r.setBottom(r.bottom() + delta.y())
            if QApplication.keyboardModifiers() & Qt.ShiftModifier:
                ar = self._pix.width() / max(1.0, self._pix.height())
                if r.width() / max(1.0, r.height()) > ar:
                    r.setWidth(max(1.0, r.height() * ar))
                else:
                    r.setHeight(max(1.0, r.width() / ar))
            if r.width() < 8:  r.setWidth(8)
            if r.height() < 8: r.setHeight(8)
            self.prepareGeometryChange()
            self._rect = r.normalized()
            self.update()
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self._resize_handle and e.button() == Qt.LeftButton:
            self._resize_handle = None
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def rasterize_to(self, painter: QPainter):
        # _rect может начинаться не в (0,0) — после растяжения за левый или
        # верхний край. Раньше это смещение терялось и стикер «прыгал».
        target = self.mapRectToScene(self._rect)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.drawPixmap(target, self._pix, QRectF(self._pix.rect()))


class _HandleMixin:
    HANDLE = 7

    def _cursor_for(self, h: str | None):
        return {
            "tl": Qt.SizeFDiagCursor, "br": Qt.SizeFDiagCursor,
            "tr": Qt.SizeBDiagCursor, "bl": Qt.SizeBDiagCursor,
            "l": Qt.SizeHorCursor, "r": Qt.SizeHorCursor,
            "t": Qt.SizeVerCursor, "b": Qt.SizeVerCursor
        }.get(h, Qt.ArrowCursor)

    def _handles_for_rect(self, r: QRectF):
        hs = self.HANDLE
        return {
            "tl": QRectF(r.left()-hs,  r.top()-hs,    2*hs, 2*hs),
            "tr": QRectF(r.right()-hs, r.top()-hs,    2*hs, 2*hs),
            "bl": QRectF(r.left()-hs,  r.bottom()-hs, 2*hs, 2*hs),
            "br": QRectF(r.right()-hs, r.bottom()-hs, 2*hs, 2*hs),
            "l":  QRectF(r.left()-hs,  r.center().y()-hs, 2*hs, 2*hs),
            "r":  QRectF(r.right()-hs, r.center().y()-hs, 2*hs, 2*hs),
            "t":  QRectF(r.center().x()-hs, r.top()-hs,    2*hs, 2*hs),
            "b":  QRectF(r.center().x()-hs, r.bottom()-hs, 2*hs, 2*hs),
        }


class ResizableRectItem(QGraphicsItem, _HandleMixin):
    def __init__(self, rect: QRectF, pen: QPen, brush):
        super().__init__()
        self._rect = QRectF(rect).normalized()
        self._pen = QPen(pen)
        self._brush = brush
        self._hover_handle: str | None = None
        self._resize_handle: str | None = None
        self._start_rect = QRectF()
        self._start_pos = QPointF()
        self._show_handles: bool = False
        self.setFlags(
            QGraphicsItem.ItemIsMovable
            | QGraphicsItem.ItemIsSelectable
            | QGraphicsItem.ItemSendsGeometryChanges
            | QGraphicsItem.ItemIsFocusable
        )
        self.setAcceptHoverEvents(True)
        self.setZValue(2)

    def boundingRect(self) -> QRectF:
        hs = self.HANDLE
        w = max(1.0, float(self._pen.widthF()))
        return self._rect.adjusted(-hs - w, -hs - w, hs + w, hs + w)

    def rasterize_to(self, painter: QPainter):
        tl = self.mapToScene(self._rect.topLeft())
        br = self.mapToScene(self._rect.bottomRight())
        target = QRectF(tl, br).normalized()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(self._pen)
        painter.setBrush(self._brush)
        painter.drawRect(target)

    def paint(self, p: QPainter, opt, widget=None):
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(self._pen)
        p.setBrush(self._brush)
        p.drawRect(self._rect)
        if self._show_handles:
            p.setPen(QPen(QColor(0, 0, 0, 160), 1, Qt.DashLine))
            p.setBrush(Qt.NoBrush)
            p.drawRect(self._rect)
            p.setPen(QPen(QColor(255, 255, 255), 1))
            for rc in self._handles_for_rect(self._rect).values():
                p.setBrush(QColor(0, 0, 0))
                p.drawRect(rc)

    def hoverMoveEvent(self, e):
        if self._show_handles:
            self._hover_handle = None
            for name, rc in self._handles_for_rect(self._rect).items():
                if rc.contains(e.pos()):
                    self._hover_handle = name
                    break
            self.setCursor(self._cursor_for(self._hover_handle))
        else:
            self._hover_handle = None
            self.setCursor(Qt.ArrowCursor)
        super().hoverMoveEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            for name, rc in self._handles_for_rect(self._rect).items():
                if rc.contains(e.pos()):
                    self._resize_handle = name
                    self._start_rect = QRectF(self._rect)
                    self._start_pos = e.scenePos()
                    e.accept()
                    return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._resize_handle:
            delta = e.scenePos() - self._start_pos
            r = QRectF(self._start_rect)
            if "l" in self._resize_handle:
                r.setLeft(r.left() + delta.x())
            if "r" in self._resize_handle:
                r.setRight(r.right() + delta.x())
            if "t" in self._resize_handle:
                r.setTop(r.top() + delta.y())
            if "b" in self._resize_handle:
                r.setBottom(r.bottom() + delta.y())

            if QApplication.keyboardModifiers() & Qt.ShiftModifier:
                side = max(1.0, min(abs(r.width()), abs(r.height())))
                sign_w = 1.0 if r.width() >= 0 else -1.0
                sign_h = 1.0 if r.height() >= 0 else -1.0
                r.setWidth(side * sign_w)
                r.setHeight(side * sign_h)

            if abs(r.width()) < 8:
                r.setWidth(8 if r.width() >= 0 else -8)
            if abs(r.height()) < 8:
                r.setHeight(8 if r.height() >= 0 else -8)

            self.prepareGeometryChange()
            self._rect = r.normalized()
            self.update()
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self._resize_handle and e.button() == Qt.LeftButton:
            self._resize_handle = None
            e.accept()
            return
        super().mouseReleaseEvent(e)



class TextEditorDialog(QDialog):
    """Многострочный ввод с типографикой; одинаков для создания и правки."""

    def __init__(self, item: Optional["EditableTextItem"] = None, parent=None,
                 default_size: int = 18):
        super().__init__(parent)
        self.setWindowTitle("Редактирование текста" if item else "Добавить текст")
        self.resize(520, 430)
        layout = QVBoxLayout(self)

        self.text_edit = QPlainTextEdit(self)
        self.text_edit.setObjectName("np_text_multiline")
        self.text_edit.setPlaceholderText("Введите текст. Enter — новая строка.")
        self.text_edit.setPlainText(item.text if item else "")
        self.text_edit.setMinimumHeight(160)
        layout.addWidget(self.text_edit, 1)

        options = QFormLayout()
        self.family_combo = QFontComboBox(self)
        self.family_combo.setObjectName("np_text_font_family")
        self.family_combo.setCurrentFont(QFont(item.font_family) if item
                                         else QFont())
        options.addRow("Шрифт:", self.family_combo)

        self.size_box = QSpinBox(self)
        self.size_box.setObjectName("np_text_font_size")
        self.size_box.setRange(5, 300)
        self.size_box.setValue(item.font_size if item else
                               max(8, min(300, int(default_size))))
        options.addRow("Размер, pt:", self.size_box)

        style_row = QHBoxLayout()
        self.bold_check = QCheckBox("Полужирный", self)
        self.bold_check.setChecked(item.bold if item else False)
        self.italic_check = QCheckBox("Курсив", self)
        self.italic_check.setChecked(item.italic if item else False)
        style_row.addWidget(self.bold_check)
        style_row.addWidget(self.italic_check)
        style_row.addStretch(1)
        options.addRow("Начертание:", style_row)

        self.align_combo = QComboBox(self)
        for label, key in (("По левому краю", "left"),
                           ("По центру", "center"),
                           ("По правому краю", "right")):
            self.align_combo.addItem(label, key)
        if item is not None:
            index = self.align_combo.findData(item.alignment)
            self.align_combo.setCurrentIndex(max(0, index))
        options.addRow("Выравнивание:", self.align_combo)

        self.auto_fit_check = QCheckBox("Подгонять размеры блока под текст", self)
        self.auto_fit_check.setChecked(item.auto_fit if item else True)
        self.auto_fit_check.setToolTip(
            "При включении рамка автоматически увеличивается под абзацы. "
            "Перетаскивание маркеров размера переключает на ручной режим.")
        options.addRow("Размер блока:", self.auto_fit_check)
        layout.addLayout(options)

        buttons = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel, self)
        buttons.button(QDialogButtonBox.Ok).setText(
            "Применить" if item else "Добавить")
        buttons.button(QDialogButtonBox.Cancel).setText("Отмена")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def accept(self):
        text = self.text_edit.toPlainText()
        if not text.strip() or len(text) > 100_000:
            QMessageBox.warning(
                self, "Текст", "Введи текст длиной от 1 до 100 000 символов.")
            return
        super().accept()

    def values(self) -> dict:
        return {
            "text": self.text_edit.toPlainText(),
            "font_size": self.size_box.value(),
            "font_family": self.family_combo.currentFont().family(),
            "bold": self.bold_check.isChecked(),
            "italic": self.italic_check.isChecked(),
            "alignment": self.align_combo.currentData(),
            "auto_fit": self.auto_fit_check.isChecked(),
        }


class EditableTextItem(ResizableRectItem):
    """Редактируемый текст: абзацы, переносы, шрифт и ручная рамка."""

    def __init__(self, text: str, font_size: int, color: QColor, *,
                 font_family: str = "", bold: bool = False,
                 italic: bool = False, alignment: str = "left",
                 auto_fit: bool = True):
        self.text = text
        self.font_size = int(font_size)
        self.text_color = QColor(color)
        self.font_family = font_family or QFont().family()
        self.bold = bool(bold)
        self.italic = bool(italic)
        self.alignment = alignment if alignment in ("left", "center", "right") else "left"
        self.auto_fit = bool(auto_fit)
        super().__init__(QRectF(0, 0, 80, 30), QPen(Qt.NoPen), Qt.NoBrush)
        self.fit_content()

    def _font(self) -> QFont:
        font = QFont(self.font_family)
        font.setPointSize(self.font_size)
        font.setBold(self.bold)
        font.setItalic(self.italic)
        return font

    def _text_flags(self):
        alignment = {"left": Qt.AlignLeft, "center": Qt.AlignHCenter,
                     "right": Qt.AlignRight}[self.alignment]
        return alignment | Qt.AlignTop | Qt.TextWordWrap

    def fit_content(self, max_width: Optional[int] = None) -> None:
        """Подбор габаритов по реальному QFontMetrics без обрезанных абзацев."""
        if not self.auto_fit:
            return
        metrics = QFontMetrics(self._font())
        lines = self.text.split("\n") or [""]
        longest = max(metrics.horizontalAdvance(line.expandtabs(4))
                      for line in lines)
        limit = max(80, min(700, int(max_width) if max_width else 700))
        width = min(limit, max(80, longest + 18))
        bounds = metrics.boundingRect(
            QRect(0, 0, max(1, width - 12), 100000),
            self._text_flags(), self.text or " ")
        height = max(30, min(100000, bounds.height() + 14))
        self.prepareGeometryChange()
        self._rect = QRectF(self._rect.x(), self._rect.y(), width, height)
        self.update()

    def mouseReleaseEvent(self, e):
        resizing = bool(self._resize_handle and e.button() == Qt.LeftButton)
        super().mouseReleaseEvent(e)
        if resizing:
            self.auto_fit = False

    def _draw_text(self, painter: QPainter, rect: QRectF):
        painter.save()
        painter.setRenderHint(QPainter.TextAntialiasing, True)
        painter.setFont(self._font())
        painter.setPen(self.text_color)
        painter.drawText(rect.adjusted(6, 4, -6, -4),
                         self._text_flags(), self.text)
        painter.restore()

    def paint(self, painter: QPainter, option, widget=None):
        self._draw_text(painter, self._rect)
        if self._show_handles:
            super().paint(painter, option, widget)

    def rasterize_to(self, painter: QPainter):
        self._draw_text(painter, self.mapRectToScene(self._rect))


class ResizableEllipseItem(ResizableRectItem):
    def paint(self, p: QPainter, opt, widget=None):
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(self._pen)
        p.setBrush(self._brush)
        p.drawEllipse(self._rect)
        if self._show_handles:
            p.setPen(QPen(QColor(0, 0, 0, 160), 1, Qt.DashLine))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(self._rect)
            p.setPen(QPen(QColor(255, 255, 255), 1))
            for rc in self._handles_for_rect(self._rect).values():
                p.setBrush(QColor(0, 0, 0))
                p.drawRect(rc)

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        path.addEllipse(self._rect)
        return path

    def rasterize_to(self, painter: QPainter):
        tl = self.mapToScene(self._rect.topLeft())
        br = self.mapToScene(self._rect.bottomRight())
        target = QRectF(tl, br).normalized()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(self._pen)
        painter.setBrush(self._brush)
        painter.drawEllipse(target)


class ResizableArrowItem(QGraphicsItem, _HandleMixin):
    def __init__(self, a: QPointF, b: QPointF, color: QColor, width: int):
        super().__init__()
        self._a = QPointF(a)
        self._b = QPointF(b)
        self._color = QColor(color)
        self._width = max(1, int(width))
        self._hover_handle: str | None = None
        self._resize_handle: str | None = None
        self._start_a = QPointF()
        self._start_b = QPointF()
        self._start_pos = QPointF()
        self._show_handles: bool = False
        self.setFlags(
            QGraphicsItem.ItemIsMovable
            | QGraphicsItem.ItemIsSelectable
            | QGraphicsItem.ItemSendsGeometryChanges
            | QGraphicsItem.ItemIsFocusable
        )
        self.setAcceptHoverEvents(True)
        self.setZValue(2)

    def rasterize_to(self, painter: QPainter):
        a = self.mapToScene(self._a)
        b = self.mapToScene(self._b)
        painter.setRenderHint(QPainter.Antialiasing, True)
        draw_arrow(painter, a, b, self._color, self._width)

    def _line_rect(self) -> QRectF:
        return QRectF(self._a, self._b).normalized()

    def boundingRect(self) -> QRectF:
        r = self._line_rect()
        pad = float(self._width * 3 + self.HANDLE + 2)
        return r.adjusted(-pad, -pad, pad, pad)

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        path.moveTo(self._a)
        path.lineTo(self._b)

        stroker = QPainterPathStroker()
        stroker.setWidth(max(6.0, float(self._width) + 6.0))
        stroker.setCapStyle(Qt.RoundCap)
        stroker.setJoinStyle(Qt.RoundJoin)
        return stroker.createStroke(path)

    def _handles(self):
        hs = self.HANDLE
        return {
            "a": QRectF(self._a.x()-hs, self._a.y()-hs, 2*hs, 2*hs),
            "b": QRectF(self._b.x()-hs, self._b.y()-hs, 2*hs, 2*hs),
        }

    def paint(self, p: QPainter, opt, widget=None):
        p.setRenderHint(QPainter.Antialiasing, True)
        draw_arrow(p, self._a, self._b, self._color, self._width)
        if self._show_handles:
            p.setPen(QPen(QColor(255, 255, 255), 1))
            for rc in self._handles().values():
                p.setBrush(QColor(0, 0, 0))
                p.drawRect(rc)

    def hoverMoveEvent(self, e):
        if self._show_handles:
            self._hover_handle = None
            for name, rc in self._handles().items():
                if rc.contains(e.pos()):
                    self._hover_handle = name
                    break
            self.setCursor(Qt.SizeAllCursor if self._hover_handle is None else Qt.CrossCursor)
        else:
            self._hover_handle = None
            self.setCursor(Qt.ArrowCursor)
        super().hoverMoveEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            for name, rc in self._handles().items():
                if rc.contains(e.pos()):
                    self._resize_handle = name
                    self._start_a = QPointF(self._a)
                    self._start_b = QPointF(self._b)
                    self._start_pos = e.scenePos()
                    e.accept()
                    return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._resize_handle:
            delta = e.scenePos() - self._start_pos
            self.prepareGeometryChange()
            if self._resize_handle == "a":
                self._a = self._start_a + delta
                self._b = QPointF(self._start_b)
            else:
                self._b = self._start_b + delta
                self._a = QPointF(self._start_a)
            self.update()
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self._resize_handle and e.button() == Qt.LeftButton:
            self._resize_handle = None
            e.accept()
            return
        super().mouseReleaseEvent(e)


class _CompositeItem(QGraphicsItem):
    """Готовая картинка «фон + слой рисования» в виде QPixmap-кэша.

    Раньше после каждого движения мыши пером вся картинка заново собиралась
    из двух слоёв и целиком конвертировалась в QPixmap — на 4K-скриншоте это
    десятки мегабайт на каждое движение. Теперь пересобирается только
    изменившийся прямоугольник, а при перерисовке выводится только видимая
    часть.
    """

    def __init__(self):
        super().__init__()
        self._pm = QPixmap()
        self.setFlag(QGraphicsItem.ItemUsesExtendedStyleOption, True)

    def size(self) -> QSize:
        return self._pm.size()

    def rebuild(self, bg: QImage, ov: QImage) -> None:
        out = QImage(bg.size(), QImage.Format_ARGB32_Premultiplied)
        out.fill(Qt.transparent)
        p = QPainter(out)
        p.drawImage(0, 0, bg)
        p.drawImage(0, 0, ov)
        p.end()
        if out.size() != self._pm.size():
            self.prepareGeometryChange()
        self._pm = QPixmap.fromImage(out)
        self.update()

    def refresh_region(self, bg: QImage, ov: QImage, rect: QRect) -> None:
        r = QRect(rect).intersected(QRect(QPoint(0, 0), self._pm.size()))
        if r.isEmpty():
            return
        p = QPainter(self._pm)
        p.setCompositionMode(QPainter.CompositionMode_Source)
        p.fillRect(r, Qt.transparent)
        p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        p.drawImage(r, bg, r)
        p.drawImage(r, ov, r)
        p.end()
        self.update(QRectF(r))

    def boundingRect(self) -> QRectF:
        return QRectF(0, 0, self._pm.width(), self._pm.height())

    def paint(self, p: QPainter, opt, widget=None):
        if self._pm.isNull():
            return
        full = QRect(0, 0, self._pm.width(), self._pm.height())
        r = opt.exposedRect.toAlignedRect().intersected(full)
        if r.isEmpty():
            r = full
        p.drawPixmap(r, self._pm, r)


class _ShapePreviewItem(QGraphicsItem):
    """Превью фигуры во время перетаскивания (прямоугольник, овал, стрелка, кадр обрезки).

    Раньше превью — это копия всей картинки с нарисованной фигурой,
    пересобиравшаяся на каждое движение мыши. Теперь рисуется только сама
    фигура, поверх всех объектов.
    """

    def __init__(self):
        super().__init__()
        self._draw: Optional[Callable[[QPainter], None]] = None
        self._rect = QRectF()
        self.setZValue(10)

    def set_shape(self, bounds: QRectF, draw: Callable[[QPainter], None]) -> None:
        self.prepareGeometryChange()
        self._rect = QRectF(bounds)
        self._draw = draw
        self.update()

    def clear(self) -> None:
        if self._draw is not None or not self._rect.isEmpty():
            self.prepareGeometryChange()
        self._draw = None
        self._rect = QRectF()

    def has_shape(self) -> bool:
        return self._draw is not None

    def boundingRect(self) -> QRectF:
        return self._rect

    def paint(self, p: QPainter, opt, widget=None):
        if self._draw is not None:
            p.setRenderHint(QPainter.Antialiasing, True)
            self._draw(p)


_UNDO_MAX_STEPS = 60
_UNDO_MAX_BYTES = 768 * 1024 * 1024
_STATE_SAVE_DELAY_MS = 400
_REDACT_COLOR = QColor(0, 0, 0, 255)  # непрозрачно: полупрозрачная заливка не скрывает текст


class CanvasView(QGraphicsView):
    def __init__(self, image: QImage, parent=None):
        super().__init__(parent)
        self.setRenderHints(QPainter.Antialiasing)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.setResizeAnchor(QGraphicsView.NoAnchor)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.bg_img: QImage = _normalized_image(image)
        self.ov_img: QImage = QImage(self.bg_img.size(), QImage.Format_ARGB32)
        self.ov_img.fill(Qt.transparent)
        self.base_item = _CompositeItem()
        self.base_item.rebuild(self.bg_img, self.ov_img)
        self.preview_item = _ShapePreviewItem()
        self._scene.addItem(self.base_item)
        self._scene.addItem(self.preview_item)
        self.last_save_dir: str = ""
        self._state_timer = QTimer(self)
        self._state_timer.setSingleShot(True)
        self._state_timer.setInterval(_STATE_SAVE_DELAY_MS)
        self._state_timer.timeout.connect(self.flush_editor_state)
        self.setDragMode(QGraphicsView.NoDrag)
        self.setMouseTracking(True)
        self.tool: Tool = Tool.PEN
        self.color: QColor = QColor(0, 0, 0)
        self.thickness: int = 4
        self.fill_enabled: bool = False
        self.fill_alpha: int = 80
        self.fill_color: QColor = QColor(0, 0, 0)
        self.fill_tolerance: int = 30
        self.step_counter: int = 1
        self._load_editor_state()
        self._drawing = False
        self._last_pos: Optional[QPoint] = None
        self._start_pos: Optional[QPoint] = None
        self.undo_stack: list[tuple[QImage, QImage, list[dict]]] = []
        self.redo_stack: list[tuple[QImage, QImage, list[dict]]] = []
        self._panning = False
        self._dragging_item: Optional[QGraphicsItem] = None
        self._drag_scene_start = QPointF()
        self._drag_item_start = QPointF()
        self._status_hook: Optional[Callable[[dict], None]] = None
        self._cursor_pos: Optional[QPoint] = None
        self._pan_start = QPoint()
        self._zoom = 1.0
        self._update_smoothing()
        self.update_scene_rect()
        self.stickers: List[StickerItem] = []
        self._dirty: bool = False
        self._dirty_hook: Optional[Callable[[bool], None]] = None
        self._scene_edit_pre: Optional[tuple[QImage, QImage, list[dict]]] = None
        self._scene_edit_items: list[tuple[QGraphicsItem, tuple]] = []
        self._paste_count = 0

    def _load_editor_state(self) -> None:
        try:
            path = SCREENSHOT_STATE_PATH
            if not path.exists():
                return
            raw = path.read_text(encoding="utf-8")
            data = json.loads(raw)

            tool_name = data.get("tool", None)
            if isinstance(tool_name, str) and hasattr(Tool, tool_name):
                self.tool = getattr(Tool, tool_name)

            line_rgba = data.get("line_rgba", None)
            if isinstance(line_rgba, int):
                self.color = QColor.fromRgba(int(line_rgba))

            thickness = data.get("thickness", None)
            if isinstance(thickness, int):
                self.thickness = max(1, min(200, int(thickness)))

            fill_enabled = data.get("fill_enabled", None)
            if isinstance(fill_enabled, bool):
                self.fill_enabled = bool(fill_enabled)

            fill_rgba = data.get("fill_rgba", None)
            if isinstance(fill_rgba, int):
                self.fill_color = QColor.fromRgba(int(fill_rgba))

            fill_alpha = data.get("fill_alpha", None)
            if isinstance(fill_alpha, int):
                self.fill_alpha = max(0, min(255, int(fill_alpha)))

            fill_tolerance = data.get("fill_tolerance", None)
            if isinstance(fill_tolerance, int):
                self.fill_tolerance = max(0, min(255, int(fill_tolerance)))

            last_dir = data.get("last_save_dir", None)
            if isinstance(last_dir, str) and last_dir and Path(last_dir).is_dir():
                self.last_save_dir = last_dir

        except Exception:
            log.debug("editor state load failed", exc_info=True)

    def focusOutEvent(self, e):
        if self._drawing:
            self._drawing = False
            self._last_pos = None

        if self._start_pos is not None:
            self._start_pos = None
            self.cancel_preview()

        if self._panning:
            self._panning = False

        if self._dragging_item is not None:
            self._commit_scene_edit_undo_if_changed()
            self._dragging_item = None

        super().focusOutEvent(e)

    def _item_state(self, it: QGraphicsItem) -> Optional[tuple]:
        if it in (self.base_item, self.preview_item):
            return None

        if isinstance(it, StickerItem):
            return (
                "sticker",
                float(it.pos().x()), float(it.pos().y()),
                float(it._rect.x()), float(it._rect.y()), float(it._rect.width()), float(it._rect.height()),
                float(it.zValue()),
            )

        if isinstance(it, EditableTextItem):
            return ("text", it.text, it.font_size, int(it.text_color.rgba()),
                    it.font_family, it.bold, it.italic, it.alignment, it.auto_fit,
                    float(it.pos().x()), float(it.pos().y()),
                    float(it._rect.width()), float(it._rect.height()), float(it.zValue()))

        if isinstance(it, ResizableEllipseItem):
            return (
                "ellipse",
                float(it.pos().x()), float(it.pos().y()),
                float(it._rect.x()), float(it._rect.y()), float(it._rect.width()), float(it._rect.height()),
                int(it._pen.color().rgba()), float(it._pen.widthF()),
                None if it._brush == Qt.NoBrush else int(QColor(it._brush).rgba()),
                float(it.zValue()),
            )

        if isinstance(it, ResizableRectItem):
            return (
                "rect",
                float(it.pos().x()), float(it.pos().y()),
                float(it._rect.x()), float(it._rect.y()), float(it._rect.width()), float(it._rect.height()),
                int(it._pen.color().rgba()), float(it._pen.widthF()),
                None if it._brush == Qt.NoBrush else int(QColor(it._brush).rgba()),
                float(it.zValue()),
            )

        if isinstance(it, ResizableArrowItem):
            return (
                "arrow",
                float(it.pos().x()), float(it.pos().y()),
                float(it._a.x()), float(it._a.y()),
                float(it._b.x()), float(it._b.y()),
                int(it._color.rgba()), int(it._width),
                float(it.zValue()),
            )

        return None


    def _active_shape_items(self) -> list:
        """Return items with visible handles (the user-selected shapes)."""
        return [it for it in self._resizable_items() if it._show_handles]

    def _begin_scene_edit_undo(self, target_item: Optional[QGraphicsItem]) -> None:
        if target_item is None or target_item in (self.base_item, self.preview_item):
            return
        st = self._item_state(target_item)
        if st is None:
            return
        self._scene_edit_pre = self._undo_entry()
        self._scene_edit_items = [(target_item, st)]


    def _commit_scene_edit_undo_if_changed(self) -> None:
        if self._scene_edit_pre is None:
            return

        changed = False
        for it, st0 in self._scene_edit_items:
            st1 = self._item_state(it)
            if st1 is None or st1 != st0:
                changed = True
                break

        if changed:
            self.undo_stack.append(self._scene_edit_pre)
            self.redo_stack.clear()
            self._set_dirty(True)
            self._trim_undo()

        self._scene_edit_pre = None
        self._scene_edit_items = []


    def _save_editor_state(self) -> None:
        """Сохраняет настройки инструментов с задержкой.

        Раньше файл переписывался на каждый шаг ползунка — десятки записей на
        диск за одно движение. Теперь — один раз после паузы (и при закрытии).
        """
        self._state_timer.start()

    def flush_editor_state(self) -> None:
        self._state_timer.stop()
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            data = {
                "tool": self.tool.name,
                "line_rgba": int(self.color.rgba()),
                "thickness": int(self.thickness),
                "fill_enabled": bool(self.fill_enabled),
                "fill_rgba": int(self.fill_color.rgba()),
                "fill_alpha": int(self.fill_alpha),
                "fill_tolerance": int(self.fill_tolerance),
                "last_save_dir": self.last_save_dir,
            }
            tmp = SCREENSHOT_STATE_PATH.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, SCREENSHOT_STATE_PATH)
        except Exception:
            log.debug("editor state save failed", exc_info=True)

    def show_original_size(self):
        self._zoom = 1.0
        self.setTransform(QTransform())
        self._update_smoothing()
        self.horizontalScrollBar().setValue(0)
        self.verticalScrollBar().setValue(0)

    def _snapshot_scene(self, only_items=None) -> list[dict]:
        out: list[dict] = []
        for it in self._scene.items():
            if it in (self.base_item, self.preview_item):
                continue
            if only_items is not None and it not in only_items:
                continue

            if isinstance(it, StickerItem):
                out.append({
                    "type": "sticker",
                    "pos": (float(it.pos().x()), float(it.pos().y())),
                    "rect": (float(it._rect.x()), float(it._rect.y()), float(it._rect.width()), float(it._rect.height())),
                    "z": float(it.zValue()),
                    "pix": it._pix,
                })
                continue

            if isinstance(it, EditableTextItem):
                out.append({
                    "type": "text",
                    "text": it.text, "font_size": int(it.font_size),
                    "color": int(it.text_color.rgba()),
                    "font_family": it.font_family, "bold": it.bold,
                    "italic": it.italic, "alignment": it.alignment,
                    "auto_fit": it.auto_fit,
                    "pos": (float(it.pos().x()), float(it.pos().y())),
                    "rect": (float(it._rect.x()), float(it._rect.y()),
                             float(it._rect.width()), float(it._rect.height())),
                    "z": float(it.zValue()),
                })
                continue

            if isinstance(it, ResizableEllipseItem):
                out.append({
                    "type": "ellipse",
                    "pos": (float(it.pos().x()), float(it.pos().y())),
                    "rect": (float(it._rect.x()), float(it._rect.y()), float(it._rect.width()), float(it._rect.height())),
                    "pen": (it._pen.color().rgba(), float(it._pen.widthF())),
                    "brush": None if it._brush == Qt.NoBrush else QColor(it._brush).rgba(),
                    "z": float(it.zValue()),
                })
                continue

            if isinstance(it, ResizableRectItem):
                out.append({
                    "type": "rect",
                    "pos": (float(it.pos().x()), float(it.pos().y())),
                    "rect": (float(it._rect.x()), float(it._rect.y()), float(it._rect.width()), float(it._rect.height())),
                    "pen": (it._pen.color().rgba(), float(it._pen.widthF())),
                    "brush": None if it._brush == Qt.NoBrush else QColor(it._brush).rgba(),
                    "z": float(it.zValue()),
                })
                continue

            if isinstance(it, ResizableArrowItem):
                out.append({
                    "type": "arrow",
                    "pos": (float(it.pos().x()), float(it.pos().y())),
                    "a": (float(it._a.x()), float(it._a.y())),
                    "b": (float(it._b.x()), float(it._b.y())),
                    "color": it._color.rgba(),
                    "width": int(it._width),
                    "z": float(it.zValue()),
                })
                continue

        return out


    def _restore_scene(self, snap: list[dict]) -> None:
        for it in list(self._scene.items()):
            if it in (self.base_item, self.preview_item):
                continue
            self._scene.removeItem(it)

        self.stickers.clear()

        for d in snap:
            t = d.get("type")
            if t == "text":
                item = EditableTextItem(
                    d["text"], int(d["font_size"]), QColor.fromRgba(int(d["color"])),
                    font_family=d.get("font_family", ""),
                    bold=d.get("bold", False), italic=d.get("italic", False),
                    alignment=d.get("alignment", "left"),
                    auto_fit=d.get("auto_fit", True))
                x, y, w, h = d["rect"]
                item._rect = QRectF(x, y, w, h)
                px, py = d["pos"]
                item.setPos(QPointF(px, py))
                item.setZValue(d.get("z", 2.0))
                self._scene.addItem(item)
                item.setFlag(QGraphicsItem.ItemIsMovable, self.tool == Tool.PAN)
                continue
            if t == "sticker":
                pix = d["pix"] if isinstance(d["pix"], QPixmap) else QPixmap.fromImage(d["pix"])
                item = StickerItem(pix, QSize(self.bg_img.width(), self.bg_img.height()))
                x, y, w, h = d["rect"]
                item._rect = QRectF(x, y, w, h)
                px, py = d["pos"]
                item.setPos(QPointF(px, py))
                item.setZValue(d.get("z", 2.0))
                self._scene.addItem(item)
                item.setFlag(QGraphicsItem.ItemIsMovable, self.tool == Tool.PAN)
                self.stickers.append(item)
                continue

            if t in ("rect", "ellipse"):
                pen_rgba, pen_w = d["pen"]
                pen = QPen(QColor.fromRgba(int(pen_rgba)), float(pen_w), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
                brush_rgba = d.get("brush")
                brush = Qt.NoBrush if brush_rgba is None else QColor.fromRgba(int(brush_rgba))
                x, y, w, h = d["rect"]

                if t == "rect":
                    item = ResizableRectItem(QRectF(x, y, w, h), pen, brush)
                else:
                    item = ResizableEllipseItem(QRectF(x, y, w, h), pen, brush)

                px, py = d["pos"]
                item.setPos(QPointF(px, py))
                item.setZValue(d.get("z", 2.0))
                self._scene.addItem(item)
                item.setFlag(QGraphicsItem.ItemIsMovable, self.tool == Tool.PAN)
                continue

            if t == "arrow":
                ax, ay = d["a"]
                bx, by = d["b"]
                color = QColor.fromRgba(int(d["color"]))
                item = ResizableArrowItem(QPointF(ax, ay), QPointF(bx, by), color, int(d["width"]))
                px, py = d["pos"]
                item.setPos(QPointF(px, py))
                item.setZValue(d.get("z", 2.0))
                self._scene.addItem(item)
                item.setFlag(QGraphicsItem.ItemIsMovable, self.tool == Tool.PAN)
                continue

        self._scene.clearSelection()
        self.viewport().update()

    def fit_to_view(self):
        self.fitInView(self._scene.sceneRect(), Qt.KeepAspectRatio)
        t = self.transform()
        self._zoom = float(t.m11()) if abs(t.m11()) > 1e-9 else 1.0
        self._update_smoothing()

    def _update_smoothing(self):
        if abs(self._zoom - 1.0) < 1e-3:
            self.setRenderHints(QPainter.Antialiasing)
        else:
            self.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)

    def update_scene_rect(self):
        self._scene.setSceneRect(QRectF(QPointF(0, 0), self.bg_img.size()))

    def _refresh(self, dirty: Optional[QRect] = None):
        """Обновляет картинку на экране.

        dirty — изменившийся прямоугольник в пикселях картинки: пересобирается
        только он. Без dirty (или при смене размера) — полная пересборка.
        """
        if dirty is None or self.base_item.size() != self.bg_img.size():
            self.base_item.rebuild(self.bg_img, self.ov_img)
            self.viewport().update()
        else:
            self.base_item.refresh_region(self.bg_img, self.ov_img, dirty)

    def set_tool(self, t: Tool):
        self.tool = t
        self._save_editor_state()

        is_pan = (t == Tool.PAN)

        self.setInteractive(True)  # always interactive so items can receive resize events

        # Update per-item flags based on tool
        for item in self._resizable_items():
            item.setFlag(QGraphicsItem.ItemIsMovable, is_pan)
            if not is_pan and item._show_handles:
                item._show_handles = False
                item.update()

        self.setCursor(Qt.OpenHandCursor if is_pan else Qt.CrossCursor)

        if not is_pan:
            self._scene.clearSelection()

        if t == Tool.PAN:
            self.setDragMode(QGraphicsView.NoDrag)

        if t != Tool.ERASER:
            self._cursor_pos = None

        self.viewport().update()

    # ── handle-management helpers ─────────────────────────────────────────────

    def _resizable_items(self):
        """Return all resizable shape items in the scene."""
        return [
            it for it in self._scene.items()
            if isinstance(it, (ResizableRectItem, ResizableEllipseItem,
                                ResizableArrowItem, StickerItem))
        ]

    def selected_objects(self) -> list:
        selectable = self._resizable_items()
        selected = [it for it in selectable if it.isSelected()]
        for it in selectable:
            if it._show_handles and it not in selected:
                selected.append(it)
        return selected

    def copy_selected_objects(self) -> bool:
        chosen = self.selected_objects()
        if not chosen:
            return False
        records = []
        try:
            for item in self._snapshot_scene(chosen):
                record = dict(item)
                if record["type"] == "sticker":
                    record["pix"] = base64.b64encode(
                        _project_png_bytes(record["pix"].toImage())).decode("ascii")
                records.append(record)
            _validate_project_records(records)
            raw = json.dumps(records, ensure_ascii=False, allow_nan=False).encode("utf-8")
            if len(raw) > PROJECT_MAX_ARCHIVE_ENTRY_BYTES:
                return False
            mime = QMimeData()
            mime.setData("application/x-np-screenshot-objects+json", raw)
            QApplication.clipboard().setMimeData(mime, QClipboard.Clipboard)
            self._paste_count = 0
            return True
        except (ValueError, RuntimeError, TypeError, OSError):
            log.exception("Не удалось скопировать объекты скриншота")
            return False

    def paste_selected_objects(self) -> bool:
        mime = QApplication.clipboard().mimeData(QClipboard.Clipboard)
        if mime is None or not mime.hasFormat("application/x-np-screenshot-objects+json"):
            return False
        try:
            raw = bytes(mime.data("application/x-np-screenshot-objects+json"))
            if len(raw) > PROJECT_MAX_ARCHIVE_ENTRY_BYTES:
                return False
            records = _validate_project_records(json.loads(raw.decode("utf-8")))
            pasted = []
            for data in records:
                rec = dict(data)
                if rec["type"] == "sticker":
                    png = base64.b64decode(rec["pix"], validate=True)
                    if len(png) > PROJECT_MAX_ARCHIVE_ENTRY_BYTES:
                        return False
                    img = QImage.fromData(png, "PNG")
                    if img.isNull() or img.width() * img.height() > PROJECT_MAX_IMAGE_PIXELS:
                        return False
                    rec["pix"] = QPixmap.fromImage(img)
                pasted.append(rec)
        except (ValueError, KeyError, RuntimeError, TypeError, UnicodeError,
                base64.binascii.Error):
            log.warning("Некорректные объекты в буфере обмена", exc_info=True)
            return False
        if not pasted or len(self._resizable_items()) + len(pasted) > PROJECT_MAX_SCENE_ITEMS:
            return False
        offset = 16 * (self._paste_count + 1)
        for record in pasted:
            px, py = record["pos"]
            record["pos"] = (px + offset, py + offset)
        self.push_undo()
        self.set_tool(Tool.PAN)
        existing = self._snapshot_scene()
        self._restore_scene(existing + pasted)
        self._paste_count += 1
        objects = self._resizable_items()[:len(pasted)]
        self._scene.clearSelection()
        self._clear_all_handles()
        for item in objects:
            item.setSelected(True)
            item._show_handles = True
            item.update()
        return True

    def nudge_selected_objects(self, dx: float, dy: float) -> bool:
        chosen = self.selected_objects()
        if not chosen or (dx == 0 and dy == 0):
            return False
        self.push_undo()
        for item in chosen:
            item.setPos(item.pos() + QPointF(dx, dy))
        self.viewport().update()
        return True

    @staticmethod
    def _visible_object_rect(item: QGraphicsItem) -> QRectF:
        if isinstance(item, ResizableArrowItem):
            local = QRectF(item._a, item._b).normalized()
        else:
            local = item._rect
        return item.mapRectToScene(local)

    def align_selected_objects(self, mode: str) -> bool:
        chosen = self.selected_objects()
        if not chosen or mode not in (
                "left", "right", "top", "bottom", "hcenter", "vcenter"):
            return False
        rects = [self._visible_object_rect(item) for item in chosen]
        if len(rects) == 1:
            target = QRectF(0, 0, self.bg_img.width(), self.bg_img.height())
        else:
            target = QRectF(rects[0])
            for rect in rects[1:]:
                target = target.united(rect)
        offsets = []
        for rect in rects:
            if mode == "left":
                delta = QPointF(target.left() - rect.left(), 0)
            elif mode == "right":
                delta = QPointF(target.right() - rect.right(), 0)
            elif mode == "top":
                delta = QPointF(0, target.top() - rect.top())
            elif mode == "bottom":
                delta = QPointF(0, target.bottom() - rect.bottom())
            elif mode == "hcenter":
                delta = QPointF(target.center().x() - rect.center().x(), 0)
            else:
                delta = QPointF(0, target.center().y() - rect.center().y())
            offsets.append(delta)
        if all(abs(d.x()) < 0.001 and abs(d.y()) < 0.001 for d in offsets):
            return False
        self.push_undo()
        for item, delta in zip(chosen, offsets):
            item.setPos(item.pos() + delta)
        self.viewport().update()
        return True

    def apply_selected_properties(self, color: Optional[QColor] = None,
                                  line_width: Optional[int] = None,
                                  font_size: Optional[int] = None) -> bool:
        chosen = self.selected_objects()
        if len(chosen) != 1:
            return False
        item = chosen[0]
        if (color is not None and not color.isValid() or
                line_width is not None and not 1 <= line_width <= 200 or
                font_size is not None and not 5 <= font_size <= 300):
            return False
        current = self._item_state(item)
        if color is None and line_width is None and font_size is None:
            return False
        was_dirty = self.is_dirty()
        previous_redo = list(self.redo_stack)
        self.push_undo()
        if isinstance(item, EditableTextItem):
            if color is not None:
                item.text_color = QColor(color)
            if font_size is not None:
                item.font_size = font_size
                item.fit_content()
        elif isinstance(item, ResizableArrowItem):
            if color is not None:
                item._color = QColor(color)
            if line_width is not None:
                item.prepareGeometryChange()
                item._width = line_width
        elif isinstance(item, ResizableRectItem):
            if color is not None:
                if item._pen.style() != Qt.NoPen:
                    item._pen.setColor(color)
                if item._brush != Qt.NoBrush:
                    fill = QColor(color)
                    fill.setAlpha(QColor(item._brush).alpha())
                    item._brush = fill
            if line_width is not None and item._pen.style() != Qt.NoPen:
                item.prepareGeometryChange()
                item._pen.setWidthF(line_width)
        if self._item_state(item) == current:
            self.undo_stack.pop()
            self.redo_stack = previous_redo
            self._set_dirty(was_dirty)
            return False
        item.update()
        self.viewport().update()
        return True

    def _clear_all_handles(self):
        """Hide handles on every resizable item."""
        for it in self._resizable_items():
            if it._show_handles:
                it._show_handles = False
                it.update()

    def _hit_handle(self, scene_pos: QPointF):
        """Return (item, handle_name) if scene_pos is over a visible handle, else (None, None)."""
        for it in self._resizable_items():
            if not it._show_handles:
                continue
            local = it.mapFromScene(scene_pos)
            if isinstance(it, (StickerItem, ResizableArrowItem)):
                handles = it._handles()
            else:
                handles = it._handles_for_rect(it._rect)
            for name, rc in handles.items():
                if rc.contains(local):
                    return it, name
        return None, None

    def _hit_resizable_item(self, scene_pos: QPointF):
        """Return the best resizable item for a click at scene_pos.

        Priority:
        1. The currently active item (_show_handles=True) if the click is on it.
        2. The topmost item whose *border* the click is near (within BORDER_TOL px).
        3. The topmost item that merely contains the point (fill hit).
        """
        BORDER_TOL = 8.0
        candidates = [
            it for it in self._scene.items(scene_pos)
            if isinstance(it, (ResizableRectItem, ResizableEllipseItem,
                                ResizableArrowItem, StickerItem))
        ]
        if not candidates:
            return None

        # Priority 1: active item (handles visible) — keep using it if clicked anywhere on it
        for it in candidates:
            if it._show_handles:
                return it

        # Priority 2: border hit — click is within BORDER_TOL of the item's outline
        # Check in stacking order (candidates are already top-to-bottom)
        for it in candidates:
            local = it.mapFromScene(scene_pos)
            if isinstance(it, ResizableArrowItem):
                # Arrow: always a "border" (thin line)
                return it
            r = it._rect
            # Distance to each edge
            dist = min(
                abs(local.x() - r.left()),
                abs(local.x() - r.right()),
                abs(local.y() - r.top()),
                abs(local.y() - r.bottom()),
            )
            if dist <= BORDER_TOL:
                return it

        # Priority 3: plain fill hit — return topmost
        return candidates[0]

    def _hit_border_item(self, scene_pos: QPointF):
        """Return the topmost resizable item whose *border* (not fill) is at scene_pos.
        Returns None for pure fill hits — those should fall through to drawing."""
        BORDER_TOL = 8.0
        candidates = [
            it for it in self._scene.items(scene_pos)
            if isinstance(it, (ResizableRectItem, ResizableEllipseItem,
                                ResizableArrowItem, StickerItem))
        ]
        if not candidates:
            return None

        # Check each candidate for a true border hit (active or not)
        for it in candidates:
            local = it.mapFromScene(scene_pos)
            if isinstance(it, ResizableArrowItem):
                return it
            r = it._rect
            dist = min(
                abs(local.x() - r.left()),
                abs(local.x() - r.right()),
                abs(local.y() - r.top()),
                abs(local.y() - r.bottom()),
            )
            if dist <= BORDER_TOL:
                return it

        # Pure fill — caller decides what to do
        return None

    def set_color(self, c: QColor):
        self.color = c
        self._save_editor_state()

    def set_thickness(self, v: int):
        self.thickness = max(1, v)
        self._save_editor_state()
        if self.tool == Tool.ERASER:
            self.viewport().update()

    def set_fill_enabled(self, flag: bool):
        self.fill_enabled = bool(flag)
        self._save_editor_state()

    def set_fill_alpha(self, alpha: int):
        self.fill_alpha = max(0, min(255, int(alpha)))
        self._save_editor_state()

    def set_fill_color(self, c: QColor):
        self.fill_color = c
        self._save_editor_state()

    def set_fill_tolerance(self, v: int):
        self.fill_tolerance = max(0, min(255, int(v)))
        self._save_editor_state()

    def set_image(self, img: QImage):
        # Замену картинки можно отменить (Ctrl+Z), а фигуры и стикеры старой
        # картинки больше не остаются висеть поверх новой.
        self.push_undo()
        for it in self._resizable_items():
            self._scene.removeItem(it)
        self.stickers.clear()
        self.cancel_preview()
        self.bg_img = _normalized_image(img)
        self.ov_img = QImage(self.bg_img.size(), QImage.Format_ARGB32)
        self.ov_img.fill(Qt.transparent)
        self.update_scene_rect()
        self._refresh()
        self._zoom = 1.0
        self.setTransform(QTransform())
        self._update_smoothing()
        self.show_original_size()
        self._scene.clearSelection()
        self.mark_clean()

    def cancel_preview(self):
        self.preview_item.clear()

    def viewport_to_image(self, pos: QPoint) -> QPoint:
        sp = self.mapToScene(pos)
        return QPoint(int(sp.x()), int(sp.y()))

    def _erase_line(self, a: QPoint, b: QPoint, radius: int) -> QRect:
        """Стирает слой рисования по отрезку a→b кистью радиуса radius. Возвращает затронутую область."""
        r = max(1, radius)
        p = QPainter(self.ov_img)
        p.setCompositionMode(QPainter.CompositionMode_Clear)
        if a == b:
            p.setPen(Qt.NoPen)
            p.setBrush(Qt.black)
            p.drawEllipse(QRect(a - QPoint(r, r), QSize(2 * r, 2 * r)))
        else:
            p.setPen(QPen(Qt.black, 2 * r, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawLine(a, b)
        p.end()
        return QRect(a, b).normalized().adjusted(-r - 2, -r - 2, r + 2, r + 2)

    @staticmethod
    def _brush_rect(center: QPoint, radius: int) -> QRect:
        r = max(2, radius) + 2
        return QRect(center.x() - r, center.y() - r, 2 * r, 2 * r)

    def _stroke_pen(self) -> QPen:
        color = (
            self.color
            if self.tool == Tool.PEN
            else QColor(self.color.red(), self.color.green(), self.color.blue(), 120)
        )
        return QPen(color, self.thickness, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)

    def _stroke_rect(self, a: QPoint, b: QPoint) -> QRect:
        pad = self.thickness // 2 + 3
        return QRect(a, b).normalized().adjusted(-pad, -pad, pad, pad)

    def _rect_from_points(
        self, a: QPoint, b: QPoint, constrain_square: bool = False
    ) -> QRect:
        r = QRect(a, b).normalized()
        if not constrain_square:
            return r
        side = min(r.width(), r.height())
        x = a.x() - side if b.x() < a.x() else a.x()
        y = a.y() - side if b.y() < a.y() else a.y()
        return QRect(QPoint(x, y), QSize(side, side)).normalized()

    def wheelEvent(self, e: QWheelEvent):
        if e.modifiers() & Qt.ControlModifier:
            delta = e.angleDelta().y()
            factor = 1.15 if delta > 0 else 1 / 1.15
            self._zoom = max(0.1, min(8.0, self._zoom * factor))
            self.setTransform(QTransform().scale(self._zoom, self._zoom))
            self._update_smoothing()
            self._emit_status()
            e.accept()
        else:
            super().wheelEvent(e)
            if self.tool == Tool.ERASER:
                self.viewport().update()

    def mouseDoubleClickEvent(self, e: QMouseEvent):
        if e.button() == Qt.LeftButton:
            scene_pos = self.mapToScene(e.position().toPoint())
            target = self._hit_resizable_item(scene_pos)
            if isinstance(target, EditableTextItem):
                self.edit_selected_text(target)
                e.accept()
                return
        super().mouseDoubleClickEvent(e)

    def mousePressEvent(self, e: QMouseEvent):
        if e.button() == Qt.LeftButton:
            scene_pos = self.mapToScene(e.position().toPoint())

            # Existing objects are editable with any drawing tool. Alt permits
            # drawing over an object without accidentally moving it.
            if self.tool == Tool.PAN or not (e.modifiers() & Qt.AltModifier):
                hit_item, _ = self._hit_handle(scene_pos)
                if hit_item is not None:
                    self._begin_scene_edit_undo(hit_item)
                    super().mousePressEvent(e)
                    return

                hit_item = self._hit_resizable_item(scene_pos)
                if hit_item is not None:
                    self._clear_all_handles()
                    self._scene.clearSelection()
                    hit_item.setSelected(True)
                    hit_item._show_handles = True
                    hit_item.update()
                    self._begin_scene_edit_undo(hit_item)
                    self._dragging_item = hit_item
                    self._drag_scene_start = scene_pos
                    self._drag_item_start = QPointF(hit_item.pos())
                    self.setCursor(Qt.SizeAllCursor)
                    e.accept()
                    return
            self._clear_all_handles()
            self._scene.clearSelection()
        if e.button() == Qt.MiddleButton or (
            self.tool == Tool.PAN and e.button() == Qt.LeftButton
        ):
            self._panning = True
            self._pan_start = e.position().toPoint()
            self.setCursor(Qt.ClosedHandCursor)
            e.accept()
            return

        if e.button() == Qt.LeftButton:
            img_pos = self.viewport_to_image(e.position().toPoint())
            self._cursor_pos = img_pos
            if self.tool == Tool.ERASER:
                self.viewport().update()
            if not QRect(QPoint(0, 0), self.bg_img.size()).contains(img_pos):
                return

            if self.tool in (
                Tool.PEN,
                Tool.HIGHLIGHT,
                Tool.BLUR,
                Tool.PIXELATE,
                Tool.ERASER,
            ):
                self.push_undo()
                self._drawing = True
                self._last_pos = img_pos
                if self.tool in (Tool.PEN, Tool.HIGHLIGHT):
                    p = QPainter(self.ov_img)
                    p.setPen(self._stroke_pen())
                    p.drawPoint(img_pos)
                    p.end()
                    self._refresh(self._stroke_rect(img_pos, img_pos))
                elif self.tool == Tool.BLUR:
                    apply_gaussian_like_blur(self.bg_img, img_pos, self.thickness * 2)
                    self._refresh(self._brush_rect(img_pos, self.thickness * 2))
                elif self.tool == Tool.PIXELATE:
                    apply_pixelate(self.bg_img, img_pos, self.thickness * 2, px_size=6)
                    self._refresh(self._brush_rect(img_pos, self.thickness * 2))
                elif self.tool == Tool.ERASER:
                    self._refresh(self._erase_line(img_pos, img_pos, self.thickness * 2))
            elif self.tool in (
                Tool.RECT,
                Tool.ELLIPSE,
                Tool.ARROW,
                Tool.CROP,
                Tool.REDACT,
                Tool.SPOTLIGHT,
                Tool.CALLOUT,
                Tool.RULER,
            ):
                self._start_pos = img_pos
            elif self.tool == Tool.FILL:
                self.push_undo()
                fill_col = QColor(self.fill_color)
                fill_col.setAlpha(self.fill_alpha)
                sample = self.render_scene_to_image(hide_handles=True)
                target = self.bg_img if e.modifiers() & Qt.AltModifier else self.ov_img
                QApplication.setOverrideCursor(Qt.WaitCursor)
                try:
                    flood_fill_into(sample, target, img_pos, fill_col, self.fill_tolerance)
                finally:
                    QApplication.restoreOverrideCursor()
                self._refresh()
                e.accept()
                return
            elif self.tool == Tool.TEXT:
                dialog = TextEditorDialog(
                    parent=self, default_size=max(8, int(self.thickness * 3)))
                if dialog.exec() == QDialog.Accepted:
                    self.push_undo()
                    params = dialog.values()
                    item = EditableTextItem(
                        params["text"], params["font_size"], self.color,
                        font_family=params["font_family"], bold=params["bold"],
                        italic=params["italic"], alignment=params["alignment"],
                        auto_fit=params["auto_fit"])
                    if item.auto_fit:
                        item.fit_content(max_width=max(80, self.bg_img.width() - img_pos.x() - 8))
                    item.setPos(QPointF(img_pos))
                    item.setZValue(2)
                    self._scene.addItem(item)
                    self.viewport().update()
            elif self.tool == Tool.STEP:
                self.push_undo()
                radius = max(10, self.thickness * 4)
                r = QRect(
                    img_pos - QPoint(radius, radius), QSize(radius * 2, radius * 2)
                )
                p = QPainter(self.ov_img)
                p.setRenderHint(QPainter.Antialiasing, True)
                p.setPen(Qt.NoPen)
                p.setBrush(self.color)
                p.drawEllipse(r)
                font = QFont()
                font.setBold(True)
                font.setPointSize(max(8, int(radius * 0.9)))
                p.setFont(font)
                p.setPen(QPen(QColor(255, 255, 255), 1))
                text = str(self.step_counter)
                br = p.boundingRect(r, Qt.AlignCenter, text)
                p.drawText(br, Qt.AlignCenter, text)
                p.end()
                self.step_counter += 1
                self._refresh()
            e.accept()
            return

        super().mousePressEvent(e)

    def mouseMoveEvent(self, e: QMouseEvent):
        if self._dragging_item is not None:
            scene_pos = self.mapToScene(e.position().toPoint())
            delta = scene_pos - self._drag_scene_start
            self._dragging_item.setPos(self._drag_item_start + delta)
            e.accept()
            return
        if self._scene.mouseGrabberItem():
            super().mouseMoveEvent(e)
            return
        cur_pos = self.viewport_to_image(e.position().toPoint())
        self._cursor_pos = cur_pos
        self._emit_status()
        if self.tool == Tool.ERASER:
            self.viewport().update()

        if self._panning:
            delta = e.position().toPoint() - self._pan_start
            self._pan_start = e.position().toPoint()
            self.horizontalScrollBar().setValue(
                self.horizontalScrollBar().value() - delta.x()
            )
            self.verticalScrollBar().setValue(
                self.verticalScrollBar().value() - delta.y()
            )
            e.accept()
            return

        if self._drawing and self._last_pos:
            if not (e.buttons() & Qt.LeftButton):
                self._drawing = False
                self._last_pos = None
                if self.tool == Tool.ERASER:
                    self.viewport().update()
                e.accept()
                return

            img_pos = cur_pos
            if self.tool in (Tool.PEN, Tool.HIGHLIGHT):
                p = QPainter(self.ov_img)
                p.setPen(self._stroke_pen())
                p.drawLine(self._last_pos, img_pos)
                p.end()
                self._refresh(self._stroke_rect(self._last_pos, img_pos))
                self._last_pos = img_pos
            elif self.tool == Tool.BLUR:
                apply_gaussian_like_blur(self.bg_img, img_pos, self.thickness * 2)
                self._refresh(self._brush_rect(img_pos, self.thickness * 2))
                self._last_pos = img_pos
            elif self.tool == Tool.PIXELATE:
                apply_pixelate(self.bg_img, img_pos, self.thickness * 2, px_size=6)
                self._refresh(self._brush_rect(img_pos, self.thickness * 2))
                self._last_pos = img_pos
            elif self.tool == Tool.ERASER:
                self._refresh(self._erase_line(self._last_pos, img_pos, self.thickness * 2))
                self._last_pos = img_pos
            e.accept()
            return
        if (
            self._start_pos is not None
            and self.tool in (Tool.RECT, Tool.ELLIPSE, Tool.ARROW, Tool.CROP, Tool.REDACT,
                              Tool.SPOTLIGHT, Tool.CALLOUT, Tool.RULER)
        ):
            cur = self.viewport_to_image(e.position().toPoint())
            self._update_shape_preview(self._start_pos, cur, bool(e.modifiers() & Qt.ShiftModifier))
            e.accept()
            return

        super().mouseMoveEvent(e)

    def _update_shape_preview(self, start: QPoint, cur: QPoint, constrain: bool) -> None:
        """Рисует превью фигуры так же, как раньше рисовалось на копии картинки."""
        tool = self.tool
        thickness = max(1, self.thickness)
        if tool == Tool.SPOTLIGHT:
            bounds = QRectF(0, 0, self.bg_img.width(), self.bg_img.height())
            self.preview_item.set_shape(
                bounds, lambda p: draw_spotlight(p, self._rect_from_points(start, cur, False),
                                                 self.bg_img.size()))
            return
        if tool == Tool.RULER:
            a, b = QPoint(start), QPoint(cur)
            color = QColor(self.color)
            pad = max(18, thickness * 4)
            bounds = QRectF(a, b).normalized().adjusted(-pad, -pad, pad, pad)
            self.preview_item.set_shape(bounds,
                lambda p: draw_ruler(p, a, b, color, thickness))
            return
        if tool == Tool.CALLOUT:
            r = self._rect_from_points(start, cur, False)
            color = QColor(self.color)
            bounds = QRectF(r).adjusted(-2, -2, 52, 22)
            self.preview_item.set_shape(bounds,
                lambda p: draw_callout(p, r, "Текст пояснения", color))
            return
        if tool == Tool.ARROW:
            a, b = QPointF(start), QPointF(cur)
            color = QColor(self.color)
            pad = float(max(10, thickness * 3) + thickness + 4)
            bounds = QRectF(a, b).normalized().adjusted(-pad, -pad, pad, pad)
            self.preview_item.set_shape(bounds, lambda p: draw_arrow(p, a, b, color, thickness))
            return

        r = self._rect_from_points(start, cur, constrain if tool != Tool.CROP else False)
        if tool == Tool.REDACT:
            pen = QPen(Qt.NoPen)
            brush = QColor(_REDACT_COLOR)
        else:
            pen = QPen(
                self.color if tool in (Tool.RECT, Tool.ELLIPSE) else QColor(255, 255, 255, 220),
                thickness,
                Qt.SolidLine,
            )
            if tool in (Tool.RECT, Tool.ELLIPSE) and self.fill_enabled:
                brush = QColor(self.color)
                brush.setAlpha(self.fill_alpha)
            else:
                brush = Qt.NoBrush
        is_ellipse = tool == Tool.ELLIPSE

        def draw(p: QPainter) -> None:
            p.setPen(pen)
            p.setBrush(brush)
            if is_ellipse:
                p.drawEllipse(r)
            else:
                p.drawRect(r)

        pad = thickness + 2
        self.preview_item.set_shape(QRectF(r).adjusted(-pad, -pad, pad, pad), draw)

    def mouseReleaseEvent(self, e: QMouseEvent):
        if self._dragging_item is not None and e.button() == Qt.LeftButton:
            self._commit_scene_edit_undo_if_changed()
            self._dragging_item = None
            self.setCursor(Qt.OpenHandCursor if self.tool == Tool.PAN else Qt.CrossCursor)
            e.accept()
            return
        if self._panning and e.button() in (Qt.LeftButton, Qt.MiddleButton):
            self._panning = False
            self.setCursor(Qt.OpenHandCursor if self.tool == Tool.PAN else Qt.CrossCursor)
            e.accept()
            return

        if e.button() == Qt.LeftButton:
            if self._drawing:
                self._drawing = False
                self._last_pos = None
                if self.tool == Tool.ERASER:
                    self.viewport().update()
                e.accept()
                return

            if (
                self._start_pos is not None
                and self.tool in (Tool.RECT, Tool.ELLIPSE, Tool.ARROW, Tool.CROP, Tool.REDACT,
                                  Tool.SPOTLIGHT, Tool.CALLOUT, Tool.RULER)
            ):
                cur = self.viewport_to_image(e.position().toPoint())

                if self.tool == Tool.CROP:
                    r = self._rect_from_points(
                        self._start_pos, cur, bool(e.modifiers() & Qt.ShiftModifier)
                    ).intersected(self.bg_img.rect())
                    if r.width() > 3 and r.height() > 3:
                        self.push_undo()
                        self.bg_img = self.bg_img.copy(r)
                        self.ov_img = self.ov_img.copy(r)
                        # Транслируем все scene-объекты на смещение кропа.
                        # Объекты, полностью вышедшие за новые границы, удаляем.
                        offset = QPointF(-r.left(), -r.top())
                        new_bounds = QRectF(0, 0, r.width(), r.height())
                        for it in self._resizable_items():
                            it.setPos(it.pos() + offset)
                            # boundingRect в scene-координатах после сдвига
                            scene_br = it.mapToScene(it.boundingRect()).boundingRect()
                            if not new_bounds.intersects(scene_br):
                                self._scene.removeItem(it)
                                if isinstance(it, StickerItem) and it in self.stickers:
                                    self.stickers.remove(it)
                        self.update_scene_rect()
                        self._refresh()
                        # через fit_to_view, чтобы обновились зум в статусе и сглаживание
                        self.fit_to_view()
                elif self.tool == Tool.SPOTLIGHT:
                    r = self._rect_from_points(self._start_pos, cur, False)
                    if r.width() > 3 and r.height() > 3:
                        self.push_undo()
                        painter = QPainter(self.ov_img)
                        draw_spotlight(painter, r, self.bg_img.size())
                        painter.end()
                        self._refresh()
                elif self.tool == Tool.RULER:
                    if self._start_pos != cur:
                        self.push_undo()
                        painter = QPainter(self.ov_img)
                        draw_ruler(painter, self._start_pos, cur, self.color,
                                   max(1, self.thickness))
                        painter.end()
                        self._refresh(self._rect_from_points(self._start_pos, cur, False).adjusted(-24, -24, 24, 24))
                elif self.tool == Tool.CALLOUT:
                    r = self._rect_from_points(self._start_pos, cur, False)
                    if r.width() >= 50 and r.height() >= 30:
                        text, ok = QInputDialog.getText(self, "Выноска", "Текст пояснения:")
                        if ok and text.strip():
                            self.push_undo()
                            painter = QPainter(self.ov_img)
                            draw_callout(painter, r, text.strip(), self.color)
                            painter.end()
                            self._refresh(r.adjusted(-4, -4, 54, 24))
                else:
                    r = self._rect_from_points(
                        self._start_pos, cur, bool(e.modifiers() & Qt.ShiftModifier)
                    )

                    pen = QPen(
                        self.color,
                        max(1, self.thickness),
                        Qt.SolidLine,
                        Qt.RoundCap,
                        Qt.RoundJoin,
                    )
                    brush = (
                        QColor(self.color.red(), self.color.green(), self.color.blue(), self.fill_alpha)
                        if (self.fill_enabled and self.tool in (Tool.RECT, Tool.ELLIPSE))
                        else Qt.NoBrush
                    )

                    item: QGraphicsItem | None = None

                    if self.tool == Tool.RECT:
                        item = ResizableRectItem(QRectF(r), pen, brush)
                    elif self.tool == Tool.ELLIPSE:
                        item = ResizableEllipseItem(QRectF(r), pen, brush)
                    elif self.tool == Tool.ARROW:
                        item = ResizableArrowItem(QPointF(self._start_pos), QPointF(cur), self.color, self.thickness)
                    elif self.tool == Tool.REDACT:
                        item = ResizableRectItem(QRectF(r), QPen(Qt.NoPen), QColor(_REDACT_COLOR))

                    if item is not None:
                        self.push_undo()
                        self._clear_all_handles()
                        self._scene.clearSelection()
                        self._scene.addItem(item)
                        item.setFlag(QGraphicsItem.ItemIsMovable, False)
                        item.setZValue(2)
                        item.setSelected(True)
                        item._show_handles = True
                        item.update()

                self._start_pos = None
                self.cancel_preview()
                e.accept()
                return

        super().mouseReleaseEvent(e)

        if e.isAccepted():
            self._commit_scene_edit_undo_if_changed()

    def drawForeground(self, painter: QPainter, rect: QRectF):
        super().drawForeground(painter, rect)
        if self.tool == Tool.ERASER and self._cursor_pos:
            r = max(1, self.thickness * 2)
            cx, cy = float(self._cursor_pos.x()), float(self._cursor_pos.y())
            ellipse = QRectF(cx - r, cy - r, 2 * r, 2 * r)
            painter.setBrush(Qt.NoBrush)
            pen_outer = QPen(QColor(0, 0, 0, 180))
            pen_outer.setCosmetic(True)
            pen_outer.setWidth(2)
            painter.setPen(pen_outer)
            painter.drawEllipse(ellipse)
            pen_inner = QPen(QColor(255, 255, 255, 230))
            pen_inner.setCosmetic(True)
            pen_inner.setWidth(1)
            painter.setPen(pen_inner)
            painter.drawEllipse(ellipse)

    def leaveEvent(self, e):
        self._cursor_pos = None

        if self._drawing:
            self._drawing = False
            self._last_pos = None

        if self._start_pos is not None:
            self._start_pos = None
            self.cancel_preview()

        if self._panning:
            self._panning = False

        if self._dragging_item is not None:
            self._commit_scene_edit_undo_if_changed()
            self._dragging_item = None

        self.viewport().update()
        super().leaveEvent(e)

    def _undo_entry(self) -> tuple:
        # QImage(img) — неглубокая копия: данные общие, пока слой не изменят.
        # Раньше каждый шаг делал .copy() обоих слоёв: 60 шагов на 4K — до 4 ГБ.
        return (QImage(self.bg_img), QImage(self.ov_img), self._snapshot_scene(), self.step_counter)

    def _undo_bytes(self) -> int:
        seen: dict[int, int] = {}
        for bg, ov, _snap, _counter in (*self.undo_stack, *self.redo_stack):
            for img in (bg, ov):
                seen[img.cacheKey()] = img.sizeInBytes()
        return sum(seen.values())

    def _trim_undo(self) -> None:
        while len(self.undo_stack) > _UNDO_MAX_STEPS:
            self.undo_stack.pop(0)
        while len(self.undo_stack) > 1 and self._undo_bytes() > _UNDO_MAX_BYTES:
            self.undo_stack.pop(0)

    def push_undo(self):
        self.undo_stack.append(self._undo_entry())
        self.redo_stack.clear()
        self._set_dirty(True)
        self._trim_undo()

    def _apply_undo_entry(self, entry: tuple) -> None:
        bg, ov, snap, counter = entry
        self.bg_img, self.ov_img = bg, ov
        self.step_counter = counter
        self.cancel_preview()
        self.update_scene_rect()
        self._restore_scene(snap)
        self._refresh()
        # После отмены картинка отличается от сохранённой — иначе закрытие
        # окна не спрашивало бы о сохранении.
        self._set_dirty(True)

    def undo(self):
        if not self.undo_stack:
            return
        self.redo_stack.append(self._undo_entry())
        self._apply_undo_entry(self.undo_stack.pop())

    def redo(self):
        if not self.redo_stack:
            return
        self.undo_stack.append(self._undo_entry())
        self._apply_undo_entry(self.redo_stack.pop())

    def set_dirty_hook(self, hook: Optional[Callable[[bool], None]]) -> None:
        self._dirty_hook = hook

    def is_dirty(self) -> bool:
        return self._dirty

    def mark_clean(self) -> None:
        self._set_dirty(False)

    def _set_dirty(self, flag: bool) -> None:
        if self._dirty == flag:
            return
        self._dirty = flag
        if self._dirty_hook is not None:
            self._dirty_hook(flag)

    def set_status_hook(self, hook: Optional[Callable[[dict], None]]) -> None:
        self._status_hook = hook
        self._emit_status()

    def _emit_status(self) -> None:
        if self._status_hook is None:
            return
        img_w = int(self.bg_img.width()) if not self.bg_img.isNull() else 0
        img_h = int(self.bg_img.height()) if not self.bg_img.isNull() else 0
        x = int(self._cursor_pos.x()) if self._cursor_pos is not None else None
        y = int(self._cursor_pos.y()) if self._cursor_pos is not None else None
        self._status_hook(
            {
                "zoom": float(self._zoom),
                "tool": self.tool,
                "thickness": int(self.thickness),
                "img_w": img_w,
                "img_h": img_h,
                "x": x,
                "y": y,
            }
        )

    def apply_private_redactions(self, regions: list[QRect]) -> bool:
        """Безвозвратно удаляет закрытые пиксели из текущего проекта.

        Все видимые слои сначала сводятся в один, затем заменяются
        непрозрачными прямоугольниками. Старые слои и undo-история очищаются,
        чтобы они не попали в новый .npshot.
        """
        bounds = self.bg_img.rect()
        regions = [QRect(rect).normalized().intersected(bounds)
                   for rect in regions if isinstance(rect, QRect)]
        regions = [rect for rect in regions if not rect.isEmpty()]
        if not regions:
            return False
        rendered = self._flatten_on_white(
            self.render_scene_to_image(hide_handles=True))
        image = _normalized_image(rendered)
        painter = QPainter(image)
        painter.setCompositionMode(QPainter.CompositionMode_Source)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#161616"))
        for rect in regions:
            painter.drawRect(rect)
        painter.end()
        self.cancel_preview()
        for item in self._resizable_items():
            self._scene.removeItem(item)
        self.stickers.clear()
        self._scene.clearSelection()
        self.bg_img = image
        self.ov_img = QImage(image.size(), QImage.Format_ARGB32)
        self.ov_img.fill(Qt.transparent)
        self.undo_stack.clear()
        self.redo_stack.clear()
        self._scene_edit_pre = None
        self._scene_edit_items = []
        self._refresh()
        # Буфер обмена часто ещё содержит исходный снимок, полученный
        # PrintScreen. Заменяем текущий буфер уже закрытой версией.
        QApplication.clipboard().setImage(
            self._flatten_on_white(
                self.render_scene_to_image(hide_handles=True)),
            QClipboard.Clipboard)
        self._set_dirty(True)
        return True

    def save_rendered_image(self, path: Path) -> bool:
        lower = str(path).lower()
        if lower.endswith((".jpg", ".jpeg")):
            fmt, quality = "JPG", 95
        elif lower.endswith(".webp"):
            fmt, quality = "WEBP", 95
        elif lower.endswith(".bmp"):
            fmt, quality = "BMP", -1
        else:
            fmt, quality = "PNG", -1
        img = self.render_scene_to_image(hide_handles=True)
        if fmt in ("JPG", "BMP"):
            img = self._flatten_on_white(img)
        return save_image_atomically(img, path, fmt, quality)

    @staticmethod
    def _flatten_on_white(img: QImage) -> QImage:
        """Картинка без прозрачности: прозрачные места (ластик, стикеры) — белые, а не чёрные."""
        flat = QImage(img.size(), QImage.Format_RGB32)
        flat.fill(Qt.white)
        p = QPainter(flat)
        p.drawImage(0, 0, img)
        p.end()
        return flat

    def save_as(self, parent: QWidget, initial_path: Optional[Path] = None) -> Optional[Path]:
        suggested = str(initial_path) if initial_path is not None else "screenshot.png"
        path_str, _ = QFileDialog.getSaveFileName(
            parent,
            "Сохранить изображение",
            suggested,
            "PNG (*.png);;JPEG (*.jpg *.jpeg);;WEBP (*.webp);;BMP (*.bmp)",
        )
        if not path_str:
            return None
        out_path = Path(path_str)
        if not self.save_rendered_image(out_path):
            QMessageBox.warning(parent, "Ошибка", "Не удалось сохранить файл.")
            return None
        return out_path

    def copy_to_clipboard(self) -> bool:
        # Плоское непрозрачное изображение — чтобы приложения, игнорирующие
        # альфа-канал (Paint, Word, мессенджеры), не вставляли чёрный фон
        # на месте прозрачных областей (ластик, повёрнутые стикеры).
        flat = self._flatten_on_white(self.render_scene_to_image(hide_handles=True))
        QApplication.clipboard().setImage(flat, QClipboard.Clipboard)
        return True

    def add_sticker(self, img: QImage):
        if img.isNull():
            return
        pix = QPixmap.fromImage(_normalized_image(img))
        max_size = QSize(int(self.bg_img.width() * 0.6), int(self.bg_img.height() * 0.6))
        item = StickerItem(pix, max_size)
        cx = (self.bg_img.width() - item._rect.width()) / 2
        cy = (self.bg_img.height() - item._rect.height()) / 2
        item.setPos(QPointF(cx, cy))
        self._scene.addItem(item)
        item.setFlag(QGraphicsItem.ItemIsMovable, self.tool == Tool.PAN)
        self.stickers.append(item)
        self._set_dirty(True)
        self.viewport().update()

    def flatten_selection(self):
        items = self._active_shape_items()
        if not items:
            # fallback to Qt selection (PAN mode)
            items = [it for it in self._scene.selectedItems() if it not in (self.base_item, self.preview_item)]
        if not items:
            return

        rasterizable = [it for it in items if hasattr(it, "rasterize_to")]
        if not rasterizable:
            return

        self.push_undo()
        p = QPainter(self.ov_img)
        p.setRenderHint(QPainter.Antialiasing, True)
        for it in rasterizable:
            it.rasterize_to(p)
        p.end()

        for it in rasterizable:
            self._scene.removeItem(it)
            if isinstance(it, StickerItem) and it in self.stickers:
                self.stickers.remove(it)

        self._refresh()

    def edit_selected_text(self, item: Optional[EditableTextItem] = None) -> bool:
        if item is None:
            items = [it for it in self.selected_objects()
                     if isinstance(it, EditableTextItem)]
            if not items:
                return False
            item = items[0]
        dialog = TextEditorDialog(item=item, parent=self)
        if dialog.exec() != QDialog.Accepted:
            return False
        params = dialog.values()
        changed = any(getattr(item, key) != value for key, value in params.items())
        if not changed:
            return False
        self.push_undo()
        for key, value in params.items():
            setattr(item, key, value)
        item.fit_content(max_width=max(80, self.bg_img.width() -
                                            int(item.scenePos().x()) - 8))
        item.update()
        self.viewport().update()
        return True

    def delete_selection(self) -> None:
        items = self._active_shape_items()
        if not items:
            items = [it for it in self._scene.selectedItems() if it not in (self.base_item, self.preview_item)]
        if not items:
            return

        self.push_undo()
        self._set_dirty(True)

        for it in items:
            self._scene.removeItem(it)
            if isinstance(it, StickerItem) and it in self.stickers:
                self.stickers.remove(it)

        self.viewport().update()

    def render_overlay_only(self) -> QImage:
        """Прозрачный слой аннотаций для наложения на видео: ov_img
        (перо/маркер/blur/заливка) + векторные элементы (rect/овал/стрелка/
        текст/стикеры), БЕЗ фонового кадра. Используется редактором видео."""
        w, h = self.bg_img.width(), self.bg_img.height()
        out = QImage(w, h, QImage.Format_ARGB32)
        out.fill(Qt.transparent)
        p = QPainter(out)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        p.drawImage(0, 0, self.ov_img)  # деструктивный слой рисования
        shown = [it for it in self._resizable_items() if getattr(it, "_show_handles", False)]
        for it in shown:
            it._show_handles = False; it.update()
        base_vis = self.base_item.isVisible()
        prev_vis = self.preview_item.isVisible()
        self.base_item.setVisible(False)
        self.preview_item.setVisible(False)
        self._scene.render(p, QRectF(0, 0, w, h), QRectF(0, 0, w, h))
        self.base_item.setVisible(base_vis)
        self.preview_item.setVisible(prev_vis)
        for it in shown:
            it._show_handles = True; it.update()
        p.end()
        return out

    def render_scene_to_image(self, hide_handles: bool = False) -> QImage:
        w, h = self.bg_img.width(), self.bg_img.height()
        img = QImage(w, h, QImage.Format_ARGB32)
        img.fill(Qt.transparent)

        # Temporarily hide handles so they don't appear in the rendered image
        if hide_handles:
            shown = [it for it in self._resizable_items() if it._show_handles]
            for it in shown:
                it._show_handles = False
                it.update()

        p = QPainter(img)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        self._scene.render(p, QRectF(0, 0, w, h), QRectF(0, 0, w, h))
        p.end()

        if hide_handles:
            for it in shown:
                it._show_handles = True
                it.update()

        return img


class EditorWindow(QMainWindow):
    def __init__(self, image: QImage, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Screenshot Editor")
        self.resize(1100, 700)
        self.view = CanvasView(image, self)
        self.setCentralWidget(self.view)
        self._private_ocr_process: Optional[QProcess] = None
        self._private_ocr_file: Optional[Path] = None
        self._private_ocr_image_size: Optional[QSize] = None
        self._npcore_upload_dialog: Optional[NPCoreUploadDialog] = None
        self._build_toolbar()
        self._apply_shortcuts()
        self._add_apps_menu()
        self.setWindowIcon(_load_app_icon())
        self._last_save_path: Optional[Path] = None
        self._last_project_path: Optional[Path] = None
        self._init_status_bar()
        self.view.set_status_hook(self._on_view_status)
        self.installEventFilter(self)
        self.view.installEventFilter(self)
        self.setAcceptDrops(True)
        self.view.set_dirty_hook(self._on_dirty_changed)
        self._on_dirty_changed(self.view.is_dirty())

    def upload_current_npcore(self) -> None:
        """Явная передача итогового изображения после редактирования."""
        image = self.view._flatten_on_white(
            self.view.render_scene_to_image(hide_handles=True))
        if image.isNull():
            QMessageBox.warning(self, "NPCore", "Изображение пустое.")
            return
        if _npcore_load_link() is None:
            QMessageBox.information(
                self, "NPCore",
                "Сначала подключи NP Screenshot к NPCore в главном окне.")
            return
        dialog = NPCoreUploadDialog(image, self)
        self._npcore_upload_dialog = dialog
        dialog.exec()
        self._npcore_upload_dialog = None

    def scan_private_data(self) -> None:
        """Windows OCR без отправки в NPCore и без копирования в буфер."""
        if self._private_ocr_process is not None:
            return
        if not sys.platform.startswith("win"):
            QMessageBox.information(
                self, "Личные данные", "Локальное OCR доступно в Windows.")
            return
        source = self.view.render_scene_to_image(hide_handles=True)
        if source.isNull():
            return
        prepared = _ocr_prepare_image(source)
        try:
            with tempfile.NamedTemporaryFile(
                    prefix="np_private_ocr_", suffix=".png",
                    dir=str(_rec_tmp_dir()), delete=False) as handle:
                path = Path(handle.name)
            if not prepared.save(str(path), "PNG"):
                path.unlink(missing_ok=True)
                raise OSError("Не удалось подготовить изображение")
        except OSError:
            QMessageBox.warning(
                self, "Личные данные", "Не удалось подготовить изображение.")
            return
        self._private_ocr_file = path
        self._private_ocr_image_size = QSize(prepared.size())
        script = _OCR_PS.replace("__PATH__", str(path).replace("'", "''"))
        command = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        process = QProcess(self)
        try:
            process.setCreateProcessArgumentsModifier(
                lambda arg: setattr(arg, "flags", arg.flags | _CREATE_NO_WINDOW))
        except Exception:
            pass
        self._private_ocr_process = process
        process.setProgram("powershell.exe")
        process.setArguments([
            "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-EncodedCommand", command])
        self.view.setEnabled(False)
        self.statusBar().showMessage(
            "Проверка личных данных локально через Windows OCR…")
        process.finished.connect(
            lambda code, status: self._private_ocr_finished(
                code, status))
        process.errorOccurred.connect(
            lambda error: self._private_ocr_error(error))
        process.start()

    def _private_ocr_cleanup(self) -> None:
        path = self._private_ocr_file
        self._private_ocr_file = None
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                log.warning("Не удалось удалить временный файл OCR")
        self.view.setEnabled(True)
        process = self._private_ocr_process
        self._private_ocr_process = None
        if process is not None:
            process.deleteLater()

    def _private_ocr_error(self, error):
        if error != QProcess.FailedToStart:
            return
        self._private_ocr_cleanup()
        self.statusBar().showMessage(
            "Не удалось запустить локальное распознавание", 6500)

    def _private_ocr_finished(self, code, _status):
        process = self._private_ocr_process
        if process is None:
            return
        output = bytes(process.readAllStandardOutput()).decode(
            "utf-8", "replace").lstrip("\ufeff").strip()
        errors = bytes(process.readAllStandardError()).decode(
            "utf-8", "replace")
        source_size = self.view.bg_img.size()
        prepared_size = self._private_ocr_image_size
        self._private_ocr_cleanup()
        if code != 0:
            message = (_OCR_NO_LANGUAGE_HINT if
                       "NO_OCR_LANGUAGE" in errors else
                       "Распознавание завершилось с ошибкой.")
            QMessageBox.warning(self, "Личные данные", message)
            return
        try:
            payload = json.loads(output)
        except (ValueError, TypeError):
            QMessageBox.warning(
                self, "Личные данные", "Windows OCR вернул некорректный результат.")
            return
        candidates = find_private_data_regions(
            payload, source_size, prepared_size)
        if not candidates:
            QMessageBox.information(
                self, "Личные данные",
                "Подходящие фрагменты автоматически не найдены. "
                "Проверь изображение вручную: OCR может пропускать данные. "
                "Для ручного закрытия используй инструмент «Редация».")
            return
        preview = self.view.render_scene_to_image(hide_handles=True)
        review = PrivateDataReviewDialog(preview, candidates, self)
        if review.exec() != QDialog.Accepted:
            return
        selected = review.selected_rects()
        if not selected:
            return
        answer = _question_ru(
            self, "Применить скрытие",
            f"Закрыть {len(selected)} областей сплошной заливкой? "
            "Текущие слои будут сведены, история отмены очищена. "
            "Исходные файлы на диске останутся без изменений.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        if self.view.apply_private_redactions(selected):
            self.statusBar().showMessage(
                f"Закрыто областей: {len(selected)}. Сохрани новый файл.", 8000)

    def pin_current_image(self) -> None:
        """Закрепить отрисованное изображение редактора поверх остальных окон."""
        img = self.view.render_scene_to_image(hide_handles=True)
        if pin_screenshot(img) is None:
            QMessageBox.warning(self, "Закрепление", "Не удалось закрепить изображение.")

    def compare_with_file(self) -> None:
        """Сравнить текущую отрисованную картинку с выбранным изображением."""
        path, _ = QFileDialog.getOpenFileName(
            self, "Выбери снимок для сравнения", "",
            "Изображения (*.png *.jpg *.jpeg *.bmp *.webp)")
        if not path:
            return
        after = QImage(path)
        if after.isNull():
            QMessageBox.warning(self, "Сравнение", "Не удалось прочитать изображение.")
            return
        try:
            before = self.view.render_scene_to_image(hide_handles=True)
            result, _ = compare_screenshot_images(before, after)
        except (ValueError, RuntimeError, MemoryError) as exc:
            QMessageBox.warning(self, "Сравнение", str(exc))
            return
        editor = EditorWindow(result)
        editor.show()
        editor.activateWindow()
        _register_editor_in_launcher(editor)

    def _add_apps_menu(self):
        mb = self.menuBar()
        apps = mb.addMenu("Приложения")
        act = QAction("Выбрать приложение...  (Ctrl+Alt+L)", self)
        act.triggered.connect(self.show_app_launcher)
        apps.addAction(act)

        sc = QShortcut(QKeySequence("Ctrl+Alt+L"), self)
        sc.setContext(Qt.ShortcutContext.ApplicationShortcut)
        sc.activated.connect(self.show_app_launcher)

    def reveal_last_saved(self) -> None:
        if self._last_save_path is None:
            QMessageBox.information(self, "Папка", "Файл ещё не сохранён.")
            return
        QProcess.startDetached("explorer", ["/select,", str(self._last_save_path)])

    @staticmethod
    def _is_image_path(p: Path) -> bool:
        return p.suffix.lower() in {".png", ".jpg", ".jpeg", ".bmp", ".webp"}

    def dragEnterEvent(self, e):
        md = e.mimeData()
        if md is not None and md.hasUrls():
            for u in md.urls():
                if u.isLocalFile():
                    p = Path(u.toLocalFile())
                    if self._is_image_path(p):
                        e.acceptProposedAction()
                        return
        super().dragEnterEvent(e)

    def dropEvent(self, e):
        md = e.mimeData()
        if md is None or not md.hasUrls():
            super().dropEvent(e)
            return

        paths: list[Path] = []
        for u in md.urls():
            if u.isLocalFile():
                p = Path(u.toLocalFile())
                if p.is_file() and self._is_image_path(p):
                    paths.append(p)

        if not paths:
            super().dropEvent(e)
            return

        images: list[QImage] = []
        for p in paths:
            img = QImage(str(p))
            if not img.isNull():
                images.append(img)

        if not images:
            return

        self._replace_image(images[0])
        for img in images[1:]:
            self.view.add_sticker(img)

        e.acceptProposedAction()

    def _init_status_bar(self) -> None:
        sb = self.statusBar()
        self._sb_left = QLabel("", self)
        self._sb_mid = QLabel("", self)
        self._sb_right = QLabel("", self)
        sb.addWidget(self._sb_left, 1)
        sb.addWidget(self._sb_mid, 1)
        sb.addPermanentWidget(self._sb_right)

    def _on_dirty_changed(self, dirty: bool) -> None:
        name = (self._last_project_path.name if self._last_project_path is not None else
                self._last_save_path.name if self._last_save_path is not None
                else "Без имени")
        mark = " *" if dirty else ""
        self.setWindowTitle(f"{name}{mark} — Screenshot Editor")

    def _on_view_status(self, payload: dict) -> None:
        zoom = payload.get("zoom", 1.0)
        thickness = payload.get("thickness", 0)
        tool = payload.get("tool", None)
        img_w = payload.get("img_w", 0)
        img_h = payload.get("img_h", 0)
        x = payload.get("x", None)
        y = payload.get("y", None)

        tool_name = getattr(tool, "name", str(tool))
        pos_text = f"x={x}, y={y}" if x is not None and y is not None else "x=—, y=—"

        self._sb_left.setText(f"Изображение: {img_w}×{img_h}")
        self._sb_mid.setText(f"Курсор: {pos_text}")
        self._sb_right.setText(f"Tool: {tool_name} | Толщина: {thickness}px | Zoom: {int(round(float(zoom) * 100))}%")

    def _default_save_name(self) -> Path:
        stamp = time.strftime("%Y-%m-%d_%H-%M-%S")
        folder = self.view.last_save_dir or QStandardPaths.writableLocation(QStandardPaths.PicturesLocation)
        directory = Path(folder) if folder else Path.cwd()
        candidate = directory / f"Screenshot_{stamp}.png"
        suffix = 2
        while candidate.exists():
            candidate = directory / f"Screenshot_{stamp}_{suffix}.png"
            suffix += 1
        return candidate

    def _remember_save(self, path: Path) -> None:
        self._last_save_path = path
        self.view.last_save_dir = str(path.parent)
        self.view.flush_editor_state()

    def _replace_image(self, img: QImage) -> None:
        """Новая картинка в этом же окне: Ctrl+S больше не перезапишет файл прошлой картинки."""
        self.view.set_image(img)
        self._last_save_path = None
        self._last_project_path = None
        self._on_dirty_changed(self.view.is_dirty())

    def _save_project_to(self, path: Path) -> bool:
        if not save_editable_project(path, self.view):
            QMessageBox.warning(self, "Ошибка", "Не удалось сохранить проект. Исходные данные не изменены.")
            return False
        self._last_project_path = path
        self.view.mark_clean()
        self._on_dirty_changed(False)
        self.statusBar().showMessage(f"Проект сохранён: {path}", 5000)
        return True

    def save_project(self) -> bool:
        if self._last_project_path is not None:
            return self._save_project_to(self._last_project_path)
        return self.save_project_as()

    def save_project_as(self) -> bool:
        proposed = (self._last_project_path or
                    self._default_save_name().with_suffix(EDITABLE_PROJECT_EXTENSION))
        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить редактируемый проект", str(proposed),
            "Проект NP_Screenshot (*.npshot)")
        if not path:
            return False
        result = Path(path)
        if result.suffix.lower() != EDITABLE_PROJECT_EXTENSION:
            result = result.with_name(result.name + EDITABLE_PROJECT_EXTENSION)
        return self._save_project_to(result)

    @classmethod
    def from_project(cls, path: Path) -> "EditorWindow":
        bg, ov, items, counter = load_editable_project(path)
        editor = cls(bg)
        try:
            editor.view.bg_img = bg
            editor.view.ov_img = ov
            editor.view.step_counter = counter
            editor.view._restore_scene(items)
            editor.view._refresh()
            editor.view.mark_clean()
            editor._last_project_path = Path(path)
            editor._on_dirty_changed(False)
            return editor
        except Exception:
            editor.close()
            raise

    def open_project(self) -> bool:
        path, _ = QFileDialog.getOpenFileName(
            self, "Открыть редактируемый проект",
            str(self._last_project_path.parent) if self._last_project_path else "",
            "Проект NP_Screenshot (*.npshot)")
        if not path:
            return False
        try:
            new_editor = EditorWindow.from_project(Path(path))
        except Exception as exc:
            log.exception("Не удалось открыть проект: %s", path)
            QMessageBox.warning(self, "Ошибка проекта", str(exc))
            return False
        new_editor.show()
        new_editor.activateWindow()
        _register_editor_in_launcher(new_editor)
        return True

    def save_quick(self) -> bool:
        if self._last_project_path is not None:
            return self._save_project_to(self._last_project_path)
        if self._last_save_path is None:
            out = self.view.save_as(self, self._default_save_name())
            if out is None:
                return False
            self._remember_save(out)
            self.view.mark_clean()
            self._on_dirty_changed(False)
            return True

        if not self.view.save_rendered_image(self._last_save_path):
            QMessageBox.warning(self, "Ошибка", "Не удалось сохранить файл.")
            return False

        self.view.mark_clean()
        self._on_dirty_changed(False)
        return True

    def save_as(self) -> bool:
        out = self.view.save_as(self, self._last_save_path or self._default_save_name())
        if out is None:
            return False
        self._remember_save(out)
        if self._last_project_path is None:
            self.view.mark_clean()
        self._on_dirty_changed(self.view.is_dirty())
        return True

    def copy_to_clipboard(self) -> bool:
        if self.view.selected_objects():
            ok = self.view.copy_selected_objects()
            message = "Объект скопирован" if ok else "Не удалось скопировать объект"
        else:
            ok = self.view.copy_to_clipboard()
            message = "Скопировано в буфер обмена" if ok else "Не удалось скопировать"
        self.statusBar().showMessage(message, 2000)
        return ok

    def paste_from_clipboard(self) -> None:
        mime = QApplication.clipboard().mimeData(QClipboard.Clipboard)
        if mime is not None and mime.hasFormat("application/x-np-screenshot-objects+json"):
            if not self.view.paste_selected_objects():
                QMessageBox.warning(self, "Вставка", "Не удалось вставить объекты из буфера.")
            return
        self.open_from_clipboard()

    def edit_object_properties(self) -> bool:
        chosen = self.view.selected_objects()
        if len(chosen) != 1:
            QMessageBox.information(self, "Свойства", "Выдели один объект инструментом «Переместиться».")
            return False
        item = chosen[0]
        dialog = QDialog(self)
        dialog.setWindowTitle("Свойства объекта")
        layout = QFormLayout(dialog)
        if isinstance(item, EditableTextItem):
            color = QColor(item.text_color)
        elif isinstance(item, ResizableArrowItem):
            color = QColor(item._color)
        elif isinstance(item, ResizableRectItem):
            color = (QColor(item._brush) if item._pen.style() == Qt.NoPen and
                     item._brush != Qt.NoBrush else QColor(item._pen.color()))
        else:
            color = QColor()
        color_holder = {"value": color}
        color_button = QPushButton("Выбрать цвет", dialog)
        color_button.setEnabled(color.isValid())
        color_button.setToolTip(color.name() if color.isValid() else "Не применимо к стикеру")
        def pick():
            next_color = QColorDialog.getColor(color_holder["value"], dialog, "Цвет объекта")
            if next_color.isValid():
                color_holder["value"] = next_color
                color_button.setToolTip(next_color.name())
        color_button.clicked.connect(pick)
        layout.addRow("Цвет", color_button)
        width_box = None
        if isinstance(item, ResizableArrowItem) or (
                isinstance(item, ResizableRectItem) and
                not isinstance(item, EditableTextItem) and item._pen.style() != Qt.NoPen):
            width_box = QSpinBox(dialog)
            width_box.setRange(1, 200)
            width_box.setValue(int(item._width) if isinstance(item, ResizableArrowItem)
                               else max(1, int(item._pen.widthF())))
            layout.addRow("Толщина линии, px", width_box)
        font_box = None
        if isinstance(item, EditableTextItem):
            font_box = QSpinBox(dialog)
            font_box.setRange(5, 300)
            font_box.setValue(int(item.font_size))
            layout.addRow("Размер текста, pt", font_box)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel, dialog)
        buttons.button(QDialogButtonBox.Ok).setText("ОК")
        buttons.button(QDialogButtonBox.Cancel).setText("Отмена")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)
        if dialog.exec() != QDialog.Accepted:
            return False
        return self.view.apply_selected_properties(
            color_holder["value"] if color.isValid() else None,
            width_box.value() if width_box is not None else None,
            font_box.value() if font_box is not None else None)

    def _bump_thickness(self, delta: int) -> None:
        new_val = max(1, min(200, int(self.view.thickness) + int(delta)))
        self.view.set_thickness(new_val)
        self.slider.setValue(new_val)

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.KeyPress, QEvent.KeyRelease) and event.key() == Qt.Key_Space \
                and event.isAutoRepeat():
            # Удержание пробела шлёт пары KeyRelease/KeyPress с автоповтором —
            # раньше инструмент переключался PAN ↔ прежний прямо во время панорамы.
            return True
        if event.type() == QEvent.KeyPress and event.key() == Qt.Key_Space:
            if getattr(self, "_space_pan_prev_tool", None) is None:
                self._space_pan_prev_tool = self.view.tool
                self.view.set_tool(Tool.PAN)
            return True
        if event.type() == QEvent.KeyRelease and event.key() == Qt.Key_Space:
            prev = getattr(self, "_space_pan_prev_tool", None)
            if prev is not None:
                self.view.set_tool(prev)
                self._space_pan_prev_tool = None
            return True
        return super().eventFilter(obj, event)

    @staticmethod
    def _iter_launcher_search_dirs() -> list[Path]:
        dirs: list[Path] = []

        dirs.append(ROOT_DIR)
        dirs.append(ROOT_DIR / "dev")

        argv0 = Path(sys.argv[0]).resolve()
        if argv0.parent:
            dirs.append(argv0.parent)

        dirs.append(Path(__file__).resolve().parent)

        seen: set[Path] = set()
        out: list[Path] = []
        for d in dirs:
            d = d.resolve()
            if d not in seen:
                seen.add(d)
                out.append(d)
        return out

    @staticmethod
    def _find_launcher_candidate() -> Optional[Path]:
        candidates = [
            "Choice.exe",
            "Choice.pyw",
            "choice_dev.py",
            "choice_dev.pyw",
        ]
        for d in EditorWindow._iter_launcher_search_dirs():
            for name in candidates:
                p = d / name
                if p.is_file():
                    return p
        return None

    @staticmethod
    def _activate_existing_choice() -> bool:
        if os.name != "nt":
            return False
        try:
            user32 = ctypes.windll.user32
            found = []
            callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

            def inspect(hwnd, _):
                length = user32.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True
                title = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, title, length + 1)
                if title.value.strip() == "Choice" and user32.GetWindow(hwnd, 4) == 0:
                    found.append(hwnd)
                    return False
                return True

            callback = callback_type(inspect)
            user32.EnumWindows(callback, 0)
            if not found:
                return False
            hwnd = found[0]
            user32.ShowWindow(hwnd, 9)
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
            return True
        except (AttributeError, OSError, ValueError):
            log.exception("Не удалось активировать существующее окно Choice")
            return False

    def show_app_launcher(self) -> None:
        if self._activate_existing_choice():
            return
        p = self._find_launcher_candidate()
        if p is None:
            QMessageBox.warning(self, "Приложения", "Файл Choice не найден.")
            return

        suffix = p.suffix.lower()
        if suffix in (".py", ".pyw"):
            runner = p.parent / "Runtime" / "pythonw.exe"
            if not runner.is_file():
                runner = p.parent / "Runtime" / "python.exe"
            QProcess.startDetached(str(runner) if runner.is_file() else sys.executable, [str(p)])
        else:
            QProcess.startDetached(str(p), [])

    def showEvent(self, e):
        super().showEvent(e)
        if not getattr(self, "_centered_once", False):
            QTimer.singleShot(0, lambda: center_on_screen(self))
            self._centered_once = True

    def _build_toolbar(self):
        t1 = QToolBar("Инструменты", self)
        t2 = QToolBar("Параметры", self)
        for t in (t1, t2):
            t.setMovable(False)
        self.addToolBar(Qt.TopToolBarArea, t1)
        self.addToolBarBreak(Qt.TopToolBarArea)
        self.addToolBar(Qt.TopToolBarArea, t2)
        self.tb_rows = (t1, t2)
        t3 = QMenu("Файл", self)
        t4 = QMenu("Правка и вид", self)
        tool_menus = {title: QMenu(title, self)
                      for title in ("Выбор", "Рисование", "Фигуры", "Обработка")}

        def add_action(bar: QToolBar, text, cb, shortcut=None, checkable=False):
            act = QAction(text, self)
            act.triggered.connect(cb)
            act.setCheckable(checkable)
            if shortcut:
                act.setShortcut(shortcut)
            bar.addAction(act)
            self.addAction(act)
            return act

        self.group_actions: List[QAction] = []

        def tool_action(bar: QToolBar, label: str, t: Tool, shortcut: Optional[str] = None):
            def cb():
                for a in self.group_actions:
                    a.setChecked(False)
                act.setChecked(True)
                self.view.set_tool(t)

            group = ("Выбор" if t == Tool.PAN else
                     "Рисование" if t in (Tool.PEN, Tool.HIGHLIGHT, Tool.TEXT, Tool.STEP, Tool.CALLOUT) else
                     "Фигуры" if t in (Tool.RECT, Tool.ELLIPSE, Tool.ARROW, Tool.RULER) else
                     "Обработка")
            act = add_action(tool_menus[group], label, cb, shortcut, checkable=True)
            self.group_actions.append(act)
            return act

        a_pan    = tool_action(t1, "✥ Переместиться", Tool.PAN, "H")
        a_pen    = tool_action(t1, "✎ Перо",         Tool.PEN, "P")
        a_high   = tool_action(t1, "🖍 Маркер",       Tool.HIGHLIGHT, "M")
        a_rect   = tool_action(t1, "▭ Прямоуг.",     Tool.RECT, "R")
        a_ell    = tool_action(t1, "◯ Овал",         Tool.ELLIPSE, "O")
        a_arrow  = tool_action(t1, "➤ Стрелка",      Tool.ARROW, "A")
        a_text   = tool_action(t1, "🅣 Текст",       Tool.TEXT, "T")
        a_blur   = tool_action(t1, "🌫 Блюр",        Tool.BLUR, "B")
        a_pix    = tool_action(t1, "▦ Пиксели",      Tool.PIXELATE, "X")
        a_crop   = tool_action(t1, "✂ Обрезать",     Tool.CROP, "C")
        a_redact = tool_action(t1, "█ Редация",      Tool.REDACT, "D")
        a_step   = tool_action(t1, "① Шаг",          Tool.STEP, "1")
        a_filltool = tool_action(t1, "🪣 Заливка",    Tool.FILL, "F")
        a_filltool.setToolTip("Ведро: ЛКМ — заливка в верхнем слое, Alt+ЛКМ — заливка фона. «Допуск» = чувствительность к цвету.")
        a_eraser = tool_action(t1, "⌫ Ластик",       Tool.ERASER, "E")
        a_spotlight = tool_action(t1, "◉ Затемнение вокруг", Tool.SPOTLIGHT, "K")
        a_callout = tool_action(t1, "💬 Выноска", Tool.CALLOUT, "Q")
        a_ruler = tool_action(t1, "📏 Линейка", Tool.RULER, "U")
        _tool_action_map: dict[Tool, QAction] = {
            Tool.PAN: a_pan, Tool.PEN: a_pen, Tool.HIGHLIGHT: a_high,
            Tool.RECT: a_rect, Tool.ELLIPSE: a_ell, Tool.ARROW: a_arrow,
            Tool.TEXT: a_text, Tool.BLUR: a_blur, Tool.PIXELATE: a_pix,
            Tool.CROP: a_crop, Tool.REDACT: a_redact, Tool.STEP: a_step,
            Tool.FILL: a_filltool, Tool.ERASER: a_eraser,
            Tool.SPOTLIGHT: a_spotlight, Tool.CALLOUT: a_callout,
            Tool.RULER: a_ruler,
        }
        saved_tool = self.view.tool
        restored_action = _tool_action_map.get(saved_tool, a_pen)
        restored_action.trigger()
        for group_name, group_menu in tool_menus.items():
            button = QToolButton(self)
            button.setText(group_name)
            button.setMenu(group_menu)
            button.setPopupMode(QToolButton.InstantPopup)
            t1.addWidget(button)
        for name, menu in (("Файл", t3), ("Правка и вид", t4)):
            button = QToolButton(self)
            button.setText(name)
            button.setMenu(menu)
            button.setPopupMode(QToolButton.InstantPopup)
            button.setToolTip("Все команды и прежние сочетания клавиш доступны в меню")
            t1.addWidget(button)
        privacy_action = add_action(
            t1, "🔒 Найти личные данные", self.scan_private_data)
        tool_menus["Обработка"].addAction(privacy_action)
        upload_action = add_action(
            t1, "☁ В NPCore", self.upload_current_npcore)
        t3.addAction(upload_action)
        t1.addSeparator()
        self.line_caption = QLabel(" Линия")
        self.line_caption.setStyleSheet("color: #c8c8c8;")
        t2.addWidget(self.line_caption)
        self.line_btn = QToolButton(self)
        self.line_btn.setToolTip("Цвет линии (кликни)")
        self.line_btn.setAutoRaise(True)
        self.line_btn.setFixedSize(26, 26)
        self.line_btn.clicked.connect(self.pick_color)
        t2.addWidget(self.line_btn)
        self._refresh_line_btn()
        self.fill_caption = QLabel(" Заливка")
        self.fill_caption.setStyleSheet("color: #c8c8c8;")
        t2.addWidget(self.fill_caption)
        self.fill_btn = QToolButton(self)
        self.fill_btn.setToolTip("Цвет заливки (кликни)")
        self.fill_btn.setAutoRaise(True)
        self.fill_btn.setFixedSize(26, 26)
        self.fill_btn.clicked.connect(self.pick_fill_color)
        t2.addWidget(self.fill_btn)
        self._refresh_fill_btn()
        lbl = QLabel(" Толщина: ")
        t2.addWidget(lbl)
        self.slider = QSlider(Qt.Horizontal, self)
        self.slider.setMinimum(1)
        self.slider.setMaximum(200)
        self.slider.setValue(int(self.view.thickness))
        self.slider.valueChanged.connect(lambda v: self.view.set_thickness(v))
        self.slider.setMinimumWidth(90)
        self.slider.setMaximumWidth(220)
        t2.addWidget(self.slider)
        a_fill = QAction("⧉ Заливка форм", self)
        a_fill.setCheckable(True)
        a_fill.setChecked(bool(self.view.fill_enabled))
        a_fill.toggled.connect(lambda f: self.view.set_fill_enabled(f))
        t2.addAction(a_fill)
        self.lbl_alpha = QLabel(" Непрозрачность: 80% ")
        t2.addWidget(self.lbl_alpha)
        self.fill_slider = QSlider(Qt.Horizontal, self)
        self.fill_slider.setMinimum(0)
        self.fill_slider.setMaximum(255)
        self.fill_slider.setValue(int(self.view.fill_alpha))
        self.fill_slider.setMinimumWidth(90)
        self.fill_slider.setMaximumWidth(200)
        self.fill_slider.setToolTip("Непрозрачность заливки (0 — прозрачная, 255 — непрозрачная). Влияет на заливку фигур и «Ведро».")
        self.fill_slider.valueChanged.connect(lambda v: (self.view.set_fill_alpha(v), self._refresh_fill_btn(), self._update_alpha_label(v)))
        self._update_alpha_label(self.fill_slider.value())
        t2.addWidget(self.fill_slider)
        t2.addSeparator()
        self.lbl_tol = QLabel()
        t2.addWidget(self.lbl_tol)
        self.tol_slider = QSlider(Qt.Horizontal, self)
        self.tol_slider.setMinimum(0)
        self.tol_slider.setMaximum(255)
        self.tol_slider.setValue(int(self.view.fill_tolerance))
        self.tol_slider.setMinimumWidth(90)
        self.tol_slider.setMaximumWidth(200)
        self.tol_slider.setToolTip("Допуск цвета для «Ведра»: насколько похожими должны быть цвета, чтобы заливаться. 0 — только точный цвет.")
        self.tol_slider.valueChanged.connect(lambda v: (self.view.set_fill_tolerance(v), self._update_tol_label(v)))
        t2.addWidget(self.tol_slider)
        self._update_tol_label(self.tol_slider.value())
        add_action(t3, "📂 Открыть…", self.open_from_file, "Ctrl+O")
        add_action(t3, "🖼 Вставить картинку…", self.insert_sticker_from_file, "Ctrl+Shift+I")
        add_action(t3, "📋 Вставить как картинку", self.insert_sticker_from_clipboard, "Ctrl+Shift+V")
        add_action(t3, "⎆ Зафиксировать", self.flatten_selection, "Return")
        add_action(t3, "⌧ Удалить объект", self.delete_selection, "Del")
        add_action(t3, "📋 Вставить из буфера", self.paste_from_clipboard, "Ctrl+V")
        add_action(t3, "💾 Сохранить", self.save_quick, "Ctrl+S")
        add_action(t3, "💾 Сохранить как…", self.save_as, "Ctrl+Shift+S")
        add_action(t3, "📦 Проект", self.save_project, "Ctrl+Alt+S")
        add_action(t3, "📦 Проект как…", self.save_project_as, "Ctrl+Alt+Shift+S")
        add_action(t3, "📂 Открыть проект", self.open_project, "Ctrl+Shift+O")
        add_action(t3, "✏ Изменить текст", self.view.edit_selected_text, "Ctrl+Alt+T")
        add_action(t4, "⚙ Свойства объекта", self.edit_object_properties, "Alt+Return")
        add_action(t4, "📋 Копировать объект", self.copy_to_clipboard)
        add_action(t4, "📋 Вставить объект", self.paste_from_clipboard)
        alignment = t4.addMenu("Выравнивание")
        for title, mode in (
            ("По левому краю", "left"), ("По правому краю", "right"),
            ("По верхнему краю", "top"), ("По нижнему краю", "bottom"),
            ("По горизонтальному центру", "hcenter"),
            ("По вертикальному центру", "vcenter"),
        ):
            add_action(alignment, title,
                       lambda checked=False, m=mode: self.view.align_selected_objects(m))
        add_action(t3, "📁 Показать в папке", self.reveal_last_saved, "Ctrl+Shift+E")
        add_action(t3, "📋 Копировать", self.copy_to_clipboard, "Ctrl+C")
        add_action(t3, "📌 Закрепить поверх окон", self.pin_current_image, "Ctrl+Alt+P")
        add_action(t3, "🔎 Сравнить с изображением…", self.compare_with_file, "Ctrl+Alt+D")
        add_action(t4, "↶ Отменить", self.view.undo, "Ctrl+Z")
        add_action(t4, "↷ Повторить", self.view.redo, "Ctrl+Y")
        t4.addSeparator()
        add_action(t4, "⤢ Вписать", self.view.fit_to_view, "Ctrl+0")
        add_action(t4, "100% (1:1)", self.view.show_original_size, "Ctrl+1")
        t4.addSeparator()
        add_action(t4, "🖼 Новый снимок", self.new_capture, "Print")
        add_action(t4, "⟲ Сброс шагов", lambda: setattr(self.view, "step_counter", 1))
        self.tip_label = QLabel(" Подсказки: Ctrl+Колесо — зум, Средняя кнопка — панорама")
        self.tip_label.setStyleSheet("color: gray;")
        t1.setToolTip(self.tip_label.text())

    def _update_alpha_label(self, v:int):
        pct = int(round(v/255*100))
        if hasattr(self, "lbl_alpha"):
            self.lbl_alpha.setText(f" Непрозрачность: {pct}% ")

    def _update_tol_label(self, v:int):
        if hasattr(self, "lbl_tol"):
            self.lbl_tol.setText(f" Допуск ведра: {v} ")

    def _apply_shortcuts(self):
        quit_act = QAction(self)
        quit_act.setShortcut(QKeySequence(Qt.Key_Escape))
        quit_act.triggered.connect(self.close)
        self.addAction(quit_act)

        sc_dec = QShortcut(QKeySequence("["), self)
        sc_dec.setContext(Qt.ShortcutContext.ApplicationShortcut)
        sc_dec.activated.connect(lambda: self._bump_thickness(-1))

        sc_inc = QShortcut(QKeySequence("]"), self)
        sc_inc.setContext(Qt.ShortcutContext.ApplicationShortcut)
        sc_inc.activated.connect(lambda: self._bump_thickness(1))

        for shortcut, dx, dy in (
            ("Left", -1, 0), ("Right", 1, 0),
            ("Up", 0, -1), ("Down", 0, 1),
            ("Shift+Left", -10, 0), ("Shift+Right", 10, 0),
            ("Shift+Up", 0, -10), ("Shift+Down", 0, 10),
        ):
            key = QShortcut(QKeySequence(shortcut), self)
            key.setContext(Qt.WidgetWithChildrenShortcut)
            key.activated.connect(
                lambda x=dx, y=dy: self.view.nudge_selected_objects(x, y))


    def closeEvent(self, e):
        if self._private_ocr_process is not None:
            self._private_ocr_process.kill()
            self._private_ocr_process.waitForFinished(1500)
            self._private_ocr_cleanup()
        if self.view.is_dirty():
            res = _question_ru(
                self,
                "Несохранённые изменения",
                "Есть несохранённые изменения. Сохранить перед закрытием?",
                QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
                QMessageBox.Save,
            )
            if res == QMessageBox.Save:
                if not self.save_quick():
                    e.ignore()
                    return
            elif res == QMessageBox.Cancel:
                e.ignore()
                return
        self.view.flush_editor_state()
        super().closeEvent(e)

    def pick_color(self):
        c = QColorDialog.getColor(self.view.color, self, "Выбери цвет")
        if c.isValid():
            self.view.set_color(c)
            self._refresh_line_btn()

    def _make_checker(self, size=22, cell=3) -> QPixmap:
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        c1, c2 = QColor(70, 70, 70), QColor(90, 90, 90)
        for y in range(0, size, cell):
            for x in range(0, size, cell):
                p.fillRect(x, y, cell, cell, c1 if ((x // cell + y // cell) % 2) else c2)
        p.end()
        return pm

    def _refresh_fill_btn(self):
        pm = self._make_checker()
        p = QPainter(pm)
        r = pm.rect().adjusted(3, 3, -3, -3)
        fill = QColor(self.view.fill_color)
        fill.setAlpha(self.view.fill_alpha)
        p.setPen(QPen(QColor(20, 20, 20, 180), 1))
        p.setBrush(fill)
        p.drawRect(r)
        p.end()
        self.fill_btn.setIcon(QIcon(pm))

    def _refresh_line_btn(self):
        pm = self._make_checker()
        p = QPainter(pm)
        pen = QPen(self.view.color, 3, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.drawLine(3, pm.height() - 4, pm.width() - 4, 3)
        p.setPen(QPen(QColor(20, 20, 20, 180), 1))
        p.setBrush(Qt.NoBrush)
        p.drawRect(pm.rect().adjusted(0, 0, -1, -1))
        p.end()
        self.line_btn.setIcon(QIcon(pm))

    def pick_fill_color(self):
        c = QColorDialog.getColor(self.view.fill_color, self, "Цвет заливки")
        if c.isValid():
            self.view.set_fill_color(c)
            self._refresh_fill_btn()

    def new_capture(self):
        self._was_max = self.isMaximized()
        # Экран теперь снимается в момент показа слоя выбора, поэтому окно
        # прячем мгновенно (hide), а не сворачиваем: анимация сворачивания
        # успевала попасть в кадр.
        self.hide()
        QTimer.singleShot(200, self._do_capture)

    def open_from_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Открыть изображение",
            "",
            "Изображения (*.png *.jpg *.jpeg *.bmp *.webp)",
        )
        if not path:
            return
        img = QImage(path)
        if img.isNull():
            QMessageBox.warning(self, "Ошибка", "Не удалось открыть файл.")
            return
        self._replace_image(img)

    def open_from_clipboard(self):
        cb = QApplication.clipboard()
        img = cb.image(QClipboard.Clipboard)
        if img.isNull():
            QMessageBox.information(
                self, "Буфер пуст", "В буфере обмена нет изображения."
            )
            return
        self._replace_image(img)

    def insert_sticker_from_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Вставить изображение", "",
            "Изображения (*.png *.jpg *.jpeg *.bmp *.webp)")
        if not path:
            return
        img = QImage(path)
        if img.isNull():
            QMessageBox.warning(self, "Ошибка", "Не удалось открыть файл.")
            return
        self.view.add_sticker(img)

    def insert_sticker_from_clipboard(self):
        img = QApplication.clipboard().image(QClipboard.Clipboard)
        if img.isNull():
            QMessageBox.information(self, "Буфер пуст", "В буфере обмена нет изображения.")
            return
        self.view.add_sticker(img)

    def flatten_selection(self):
        self.view.flatten_selection()

    def delete_selection(self):
        self.view.delete_selection()

    def _do_capture(self):
        launcher = _find_launcher()
        img = run_capture_flow(SelectionOverlay.MODE_SHOT, launcher)
        (self.showMaximized() if getattr(self, "_was_max", False) else self.showNormal())
        if img is None:
            return
        if launcher is not None:
            launcher._handle_captured_image(img)
            return
        QApplication.clipboard().setImage(img, QClipboard.Clipboard)
        ed = EditorWindow(img)
        ed.show()
        ed.activateWindow()
        _register_editor_in_launcher(ed)

def compose_region_from_shots(rect_g: QRect, shots: List[Tuple[QRect, QPixmap]]) -> QImage:
    """Собирает картинку области rect_g (глобальные логические координаты).

    shots — снимки целых экранов с их логической геометрией. Область внутри
    одного экрана вырезается пиксель в пиксель, как раньше. Область на
    нескольких мониторах (раньше бралась только часть с экрана под центром)
    склеивается в масштабе самого чёткого из них.
    """
    if rect_g.isEmpty() or rect_g.width() < 1 or rect_g.height() < 1:
        return QImage()

    parts: List[Tuple[QRect, QImage, QRect, float]] = []
    for geo, pm in shots:
        inter = geo.intersected(rect_g)
        if inter.isEmpty() or pm.isNull():
            continue
        img = _normalized_image(pm.toImage())
        sx = img.width() / max(1, geo.width())
        sy = img.height() / max(1, geo.height())
        # Начало экрана в Qt совпадает с нативными координатами, а размер —
        # в логических: поэтому сдвиг считаем от левого верхнего угла экрана.
        src = QRect(
            int(round((inter.left() - geo.left()) * sx)),
            int(round((inter.top() - geo.top()) * sy)),
            max(1, int(round(inter.width() * sx))),
            max(1, int(round(inter.height() * sy))),
        ).intersected(img.rect())
        if not src.isEmpty():
            parts.append((inter, img, src, sx))

    if not parts:
        return QImage()
    if len(parts) == 1:
        _inter, img, src, _scale = parts[0]
        return img.copy(src)

    scale = max(part[3] for part in parts)
    out = QImage(
        max(1, int(round(rect_g.width() * scale))),
        max(1, int(round(rect_g.height() * scale))),
        QImage.Format_ARGB32,
    )
    out.fill(Qt.black)
    p = QPainter(out)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    for inter, img, src, _scale in parts:
        dst = QRect(
            int(round((inter.left() - rect_g.left()) * scale)),
            int(round((inter.top() - rect_g.top()) * scale)),
            max(1, int(round(inter.width() * scale))),
            max(1, int(round(inter.height() * scale))),
        )
        p.drawImage(dst, img, src)
    p.end()
    return out


def grab_region_highdpi(rect_g: QRect) -> QImage:
    """Снимок области с живого экрана (без замороженного кадра)."""
    shots = []
    for screen in QGuiApplication.screens():
        if QRect(screen.geometry()).intersects(rect_g):
            pm = screen.grabWindow(0)
            if not pm.isNull():
                shots.append((QRect(screen.geometry()), pm))
    return compose_region_from_shots(rect_g, shots)


def _run_selection(overlay: SelectionOverlay) -> Optional[QRect]:
    """Показывает слой выбора и ждёт выделения (или отмены) во вложенном цикле событий."""
    ev = QEventLoop()
    result: dict[str, Optional[QRect]] = {"rect": None}

    def on_sel(rect: Optional[QRect]):
        result["rect"] = rect
        if ev.isRunning():
            ev.quit()

    overlay.selection_made = on_sel
    overlay.begin()
    if not overlay.isVisible():
        return None

    def watchdog():
        if not overlay.isVisible() and ev.isRunning():
            ev.quit()

    timer = QTimer()
    timer.setInterval(30)
    timer.timeout.connect(watchdog)
    timer.start()
    ev.exec()
    timer.stop()
    return result["rect"]


_capture_in_progress = False


def run_capture_flow(initial_mode: str = SelectionOverlay.MODE_SHOT, launcher=None) -> Optional[QImage]:
    """Выделение области сразу в режиме скриншота с переключением на запись экрана.

    Возвращает картинку, если выбран скриншот. Если выбрана запись — сам
    запускает панель записи для выделенной области и возвращает None.
    None также при отмене или если выделение уже идёт (повторный PrintScreen).
    """
    global _capture_in_progress
    if _capture_in_progress:
        log.info("capture: skipped, already in progress")
        return None
    _capture_in_progress = True
    try:
        if not ffmpeg_path():
            record_ok, reason = False, "Запись: не найден ffmpeg.exe (положи в папку Data)"
        elif _active_huds:
            record_ok, reason = False, "Запись уже открыта"
        else:
            record_ok, reason = True, ""
        requested_mode = initial_mode
        initial_mode = preferred_capture_mode(initial_mode)
        overlay = SelectionOverlay(
            frozen=True, switchable=True, mode=initial_mode,
            record_available=record_ok, record_unavailable_reason=reason,
        )
        if requested_mode != SelectionOverlay.MODE_SHOT and overlay.mode == initial_mode:
            remember_capture_selection(overlay.capture_kind(), overlay.capture_target())
        try:
            log.info("capture: overlay panes=%d shots=%s",
                     len(overlay._panes),
                     [(s[0].getRect(), s[1].width(), s[1].height(), s[1].isNull()) for s in overlay.shots()])
            rect = _run_selection(overlay)
            mode = overlay.mode
            shots = overlay.shots()
            target_hwnd = overlay.selected_window_hwnd
            target_title = overlay.selected_window_title
            log.info("capture: selection rect=%s mode=%s",
                     None if rect is None else rect.getRect(), mode)
        finally:
            overlay.dispose()
    finally:
        _capture_in_progress = False

    if rect is None:
        return None
    if mode in (SelectionOverlay.MODE_RECORD, SelectionOverlay.MODE_RECORD_SCREEN):
        if rect.width() >= 4 and rect.height() >= 4:
            _begin_recording(rect, launcher)
        return None
    if mode == SelectionOverlay.MODE_RECORD_WINDOW:
        if rect.width() >= 4 and rect.height() >= 4 and target_hwnd:
            _begin_recording(rect, launcher, window_hwnd=target_hwnd,
                             window_title=target_title)
        return None
    if mode in (SelectionOverlay.MODE_OCR, SelectionOverlay.MODE_OCR_WINDOW, SelectionOverlay.MODE_OCR_SCREEN):
        img = compose_region_from_shots(rect, shots)
        if not img.isNull():
            start_ocr(img, launcher)
        return None
    img = compose_region_from_shots(rect, shots)
    if img.isNull() or img.width() <= 0 or img.height() <= 0:
        return None
    if mode == SelectionOverlay.MODE_SHOT and launcher is not None:
        remember = getattr(launcher, "remember_last_region", None)
        if callable(remember):
            remember(rect)
    return img


# ── Распознавание текста (встроенный в Windows OCR, без интернета) ───────────
# Через Windows PowerShell 5.1: он умеет вызывать WinRT без сторонних пакетов.
_OCR_PS = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -like 'IAsyncOperation*' })[0]
function Await($op, [Type]$type) {
    $t = $asTask.MakeGenericMethod($type).Invoke($null, @($op))
    $t.Wait(-1) | Out-Null
    $t.Result
}
[Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime] | Out-Null
[Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime] | Out-Null
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync('__PATH__')) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
function Engine($tag) {
    $lang = New-Object Windows.Globalization.Language $tag
    if ([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($lang)) {
        return [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
    }
    return $null
}
function Recognize($engine) {
    $r = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    $lines = @()
    foreach ($line in $r.Lines) {
        $words = @()
        foreach ($word in $line.Words) {
            $wr = $word.BoundingRect
            $words += [ordered]@{
                text = [string]$word.Text
                x = [int][math]::Round($wr.X)
                y = [int][math]::Round($wr.Y)
                width = [int][math]::Round($wr.Width)
                height = [int][math]::Round($wr.Height)
            }
        }
        $lr = $line.BoundingRect
        $lines += [ordered]@{
            text = [string]$line.Text
            x = [int][math]::Round($lr.X)
            y = [int][math]::Round($lr.Y)
            width = [int][math]::Round($lr.Width)
            height = [int][math]::Round($lr.Height)
            words = $words
        }
    }
    return ([ordered]@{ lines = $lines } | ConvertTo-Json -Depth 8 -Compress)
}
$ru = Engine 'ru-RU'
$en = Engine 'en-US'
if ($null -eq $ru -and $null -eq $en) {
    $any = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
    if ($null -eq $any) { [Console]::Error.WriteLine('NO_OCR_LANGUAGE'); exit 2 }
    Recognize $any
    exit 0
}
if ($null -eq $ru) { Recognize $en; exit 0 }
$json = Recognize $ru
$data = $json | ConvertFrom-Json
$text = (@($data.lines) | ForEach-Object { $_.text }) -join [Environment]::NewLine
if ($null -ne $en) {
    $lat = ([regex]::Matches($text, '[A-Za-z]')).Count
    $cyr = ([regex]::Matches($text, '[А-Яа-яЁё]')).Count
    if ($lat -gt $cyr) { $json = Recognize $en }
}
$json
"""

_OCR_NO_LANGUAGE_HINT = (
    "В Windows нет модуля распознавания текста. Параметры → Время и язык → "
    "Язык и регион → Русский → … → Параметры языка → «Оптическое распознавание "
    "символов» → Скачать."
)

_ocr_jobs: List[QProcess] = []


def _ocr_prepare_image(img: QImage) -> QImage:
    """Мелкий текст Windows OCR читает плохо — небольшие фрагменты увеличиваем."""
    img = _normalized_image(img)
    w, h = img.width(), img.height()
    if max(w, h) <= 1600:
        img = img.scaled(w * 2, h * 2, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    return CanvasView._flatten_on_white(img)


def format_ocr_paragraphs(payload: dict) -> str:
    """Собирает строки OCR в абзацы, учитывая вертикальные интервалы между ними."""
    lines = payload.get("lines", []) if isinstance(payload, dict) else []
    result = []
    previous_bottom = None
    previous_height = 0
    for line in lines if isinstance(lines, list) else []:
        if not isinstance(line, dict):
            continue
        text = str(line.get("text", "")).strip()
        if not text:
            continue
        try:
            y = float(line.get("y", 0))
            height = max(1.0, float(line.get("height", 16)))
        except (TypeError, ValueError):
            y, height = 0.0, 16.0
        if previous_bottom is not None:
            gap = y - previous_bottom
            result.append("\n\n" if gap > max(10.0, previous_height * 0.85) else "\n")
        result.append(text)
        previous_bottom = y + height
        previous_height = height
    return "".join(result).strip()


def ocr_layout_to_table_cells(payload: dict) -> list[list[str]]:
    """Восстановить таблицу по геометрии Windows OCR, включая раздельные линии.

    WinRT OCR группирует текст самостоятельно: соседние ячейки одной строки
    часто оказываются разными OCR Lines, а многострочная ячейка — несколькими
    Lines. Поэтому ищем устойчивые начала колонок и совпадающие уровни строк,
    независимо от исходного порядка распознавания.
    """
    lines = payload.get("lines", []) if isinstance(payload, dict) else []
    if not isinstance(lines, list):
        return []

    def coordinate(rec, name: str, default=0.0) -> float:
        try:
            value = float(rec.get(name, default))
            return value if math.isfinite(value) and abs(value) < 1_000_000 else default
        except (TypeError, ValueError, OverflowError, AttributeError):
            return default

    spans = []
    heights = []
    for line in lines[:4000]:
        if not isinstance(line, dict):
            continue
        words = line.get("words", [])
        valid = []
        if isinstance(words, list):
            for word in words[:250]:
                if not isinstance(word, dict):
                    continue
                value = str(word.get("text") or "").strip()
                if not value:
                    continue
                x = coordinate(word, "x")
                y = coordinate(word, "y", coordinate(line, "y"))
                width = max(1.0, coordinate(word, "width", 1))
                height = max(1.0, coordinate(word, "height", 14))
                valid.append((x, y, width, height, value))
        if not valid:
            value = str(line.get("text") or "").strip()
            if value:
                spans.append({
                    "x": coordinate(line, "x"), "y": coordinate(line, "y"),
                    "h": max(1.0, coordinate(line, "height", 14)), "text": value})
                heights.append(max(1.0, coordinate(line, "height", 14)))
            continue

        valid.sort(key=lambda word: word[0])
        line_height = sorted(word[3] for word in valid)[len(valid) // 2]
        heights.append(line_height)
        # Даже если движок смешал две ячейки в одну OCR Line,
        # промежуток между колонками существенно больше обычного пробела.
        gap_limit = max(22.0, line_height * 1.75)
        batches = []
        current = []
        previous_right = None
        for word in valid:
            if current and word[0] - previous_right > gap_limit:
                batches.append(current)
                current = []
            current.append(word)
            previous_right = word[0] + word[2]
        if current:
            batches.append(current)
        for batch in batches:
            value = " ".join(item[4] for item in batch)
            spans.append({
                "x": batch[0][0],
                "y": min(item[1] for item in batch),
                "h": max(item[1] + item[3] for item in batch) -
                     min(item[1] for item in batch),
                "text": value,
            })

    if len(spans) < 6:
        return []
    median_height = sorted(heights)[len(heights) // 2] if heights else 14
    x_tolerance = max(15.0, min(38.0, median_height * 1.55))
    y_tolerance = max(6.0, min(19.0, median_height * .80))

    # Кластеры устойчивых x-координат без предположения о порядке OCR Lines.
    clusters = []
    for span in sorted(spans, key=lambda item: item["x"]):
        matched = next((group for group in clusters
                        if abs(group["x"] - span["x"]) <= x_tolerance), None)
        if matched is None:
            matched = {"x": span["x"], "members": []}
            clusters.append(matched)
        matched["members"].append(span)
        matched["x"] = sum(value["x"] for value in matched["members"]) / len(
            matched["members"])
    frequent = sorted(
        (group for group in clusters if len(group["members"]) >= 3),
        key=lambda group: len(group["members"]), reverse=True)[:22]
    frequent.sort(key=lambda group: group["x"])
    if len(frequent) < 2:
        return []

    def aligned_pairs(left, right):
        a = sorted(left["members"], key=lambda item: item["y"])
        b = sorted(right["members"], key=lambda item: item["y"])
        used = set()
        result = []
        for first in a:
            candidates = [
                (abs(second["y"] - first["y"]), j, second)
                for j, second in enumerate(b)
                if j not in used and
                abs(second["y"] - first["y"]) <= y_tolerance]
            if not candidates:
                continue
            _distance, index, second = min(candidates, key=lambda value: value[0])
            used.add(index)
            result.append((min(first["y"], second["y"]), first, second))
        return sorted(result, key=lambda item: item[0])

    # Берём наиболее протяжённую группу строк с повторяющимися колонками,
    # а не все надписи страницы (например, меню браузера и боковую панель).
    max_row_gap = max(68.0, min(135.0, median_height * 6.2))
    best = None
    for i, left in enumerate(frequent):
        for right in frequent[i + 1:]:
            if right["x"] - left["x"] < max(45.0, median_height * 3.2):
                continue
            matches = aligned_pairs(left, right)
            if len(matches) < 3:
                continue
            runs = []
            segment = []
            for item in matches:
                if segment and item[0] - segment[-1][0] > max_row_gap:
                    runs.append(segment)
                    segment = []
                segment.append(item)
            if segment:
                runs.append(segment)
            for run in runs:
                if len(run) < 3:
                    continue
                # Одинаковая высота нескольких строк — признак таблицы.
                # Учитываем размер группы и количество подтверждений,
                # чтобы две совпавшие строки из разных областей не победили.
                score = (len(run), min(30, len(run)) *
                         (run[-1][0] - run[0][0] + median_height))
                if best is None or score > best[0]:
                    best = (score, left, right, run)
    if best is None:
        return []

    _score, left, right, pairs = best
    anchors = [item[0] for item in pairs]
    selected = [left, right]
    # Поддержка таблиц с тремя и более колонками при наличии повторяющихся
    # вертикально выровненных ячеек. Нерегулярный текст сбоку исключаем.
    for group in frequent:
        if group in selected:
            continue
        if min(abs(group["x"] - current["x"]) for current in selected) < (
                max(45.0, median_height * 3.2)):
            continue
        support = sum(any(abs(value["y"] - anchor) <= y_tolerance
                          for value in group["members"]) for anchor in anchors)
        if support >= max(3, math.ceil(len(anchors) * .70)):
            selected.append(group)
    selected.sort(key=lambda group: group["x"])
    if len(selected) > 8:
        selected = [left, right]
        selected.sort(key=lambda group: group["x"])

    rows = []
    for index, start_y in enumerate(anchors):
        end_y = anchors[index + 1] - y_tolerance if index + 1 < len(anchors) else (
            anchors[-1] + max_row_gap)
        cells = []
        for column in selected:
            fragments = sorted(
                (member for member in column["members"]
                 if start_y - y_tolerance <= member["y"] < end_y),
                key=lambda member: (member["y"], member["x"]))
            parts = []
            for fragment in fragments:
                piece = fragment["text"]
                if piece and (not parts or piece != parts[-1]):
                    parts.append(piece)
            cells.append(" ".join(parts).strip())
        if sum(bool(cell) for cell in cells) >= 2:
            rows.append(cells)
    if len(rows) < 3:
        return []
    return rows


def ocr_table_cells_to_markdown(rows: list[list[str]]) -> str:
    if not rows or len(rows) < 2:
        return ""
    width = max(len(row) for row in rows)
    if width < 2:
        return ""

    def cell(value: str) -> str:
        return str(value).replace("\\", "\\\\").replace("|", "\\|").replace("\n", "<br>")

    normalized = [list(row) + [""] * (width - len(row)) for row in rows]
    output = [
        "| " + " | ".join(cell(value) for value in normalized[0]) + " |",
        "| " + " | ".join("---" for _ in range(width)) + " |",
    ]
    output.extend(
        "| " + " | ".join(cell(value) for value in row) + " |"
        for row in normalized[1:])
    return "\n".join(output)


def ocr_layout_to_markdown_table(payload: dict) -> str:
    """Совместимый интерфейс для экспорта OCR-таблицы в Markdown."""
    return ocr_table_cells_to_markdown(ocr_layout_to_table_cells(payload))


class OCRTableDialog(QDialog):
    """Просмотр восстановленной таблицы и копирование в Excel/Markdown."""

    def __init__(self, rows: list[list[str]], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Таблица из распознанного текста")
        self.resize(840, 530)
        layout = QVBoxLayout(self)
        description = QLabel(
            "Проверь ячейки перед копированием. Двойной щелчок позволяет "
            "исправить текст прямо в таблице.", self)
        description.setWordWrap(True)
        layout.addWidget(description)
        self.table = QTableWidget(max(0, len(rows) - 1), len(rows[0]), self)
        self.table.setObjectName("ocr_table_preview")
        self.table.setHorizontalHeaderLabels(rows[0])
        self.table.verticalHeader().hide()
        self.table.setWordWrap(True)
        self.table.setEditTriggers(
            QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        for i, row in enumerate(rows[1:]):
            for j, value in enumerate(row):
                self.table.setItem(i, j, QTableWidgetItem(value))
        self.table.resizeRowsToContents()
        layout.addWidget(self.table, 1)
        actions = QHBoxLayout()
        self.excel_button = QPushButton("Копировать для Excel", self)
        self.excel_button.clicked.connect(self.copy_tsv)
        actions.addWidget(self.excel_button)
        self.markdown_button = QPushButton("Копировать Markdown", self)
        self.markdown_button.clicked.connect(self.copy_markdown)
        actions.addWidget(self.markdown_button)
        close = QPushButton("Закрыть", self)
        close.clicked.connect(self.accept)
        actions.addStretch(1)
        actions.addWidget(close)
        layout.addLayout(actions)

    def values(self) -> list[list[str]]:
        headers = [
            self.table.horizontalHeaderItem(j).text()
            if self.table.horizontalHeaderItem(j) is not None else ""
            for j in range(self.table.columnCount())]
        values = [headers]
        for i in range(self.table.rowCount()):
            values.append([
                self.table.item(i, j).text()
                if self.table.item(i, j) is not None else ""
                for j in range(self.table.columnCount())])
        return values

    def copy_tsv(self) -> None:
        # TSV сохраняет два столбца для Excel и Google Sheets.
        import csv
        import io
        stream = io.StringIO(newline="")
        writer = csv.writer(stream, delimiter="\t", lineterminator="\r\n")
        writer.writerows(self.values())
        QApplication.clipboard().setText(stream.getvalue(), QClipboard.Clipboard)

    def copy_markdown(self) -> None:
        QApplication.clipboard().setText(
            ocr_table_cells_to_markdown(self.values()), QClipboard.Clipboard)


_ocr_dialogs: list[QDialog] = []


def _npcore_normalize_server(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Не указан адрес NPCore")
    parsed = urllib.parse.urlsplit(value.strip())
    local = parsed.hostname in ("localhost", "127.0.0.1")
    if (not parsed.hostname or parsed.username or parsed.password or parsed.query or
            parsed.fragment or parsed.path not in ("", "/") or
            (parsed.scheme != "https" and not (parsed.scheme == "http" and local))):
        raise ValueError("Укажи HTTPS-адрес NPCore без пути и параметров")
    return f"{parsed.scheme}://{parsed.netloc}"


def _npcore_pair_config(value: str) -> tuple[str, str]:
    try:
        data = json.loads(value)
        server, code = data.get("server"), data.get("code")
    except (ValueError, AttributeError):
        parts = (value or "").strip().split()
        server, code = (parts + ["", ""])[:2] if len(parts) == 2 else ("", "")
    server = _npcore_normalize_server(server)
    if not isinstance(code, str) or len(code) != 24 or not all(
            ch.isalnum() or ch in "-_" for ch in code):
        raise ValueError("Код подключения должен быть из 24 символов")
    return server, code


class _NPCoreBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32),
                ("pbData", ctypes.POINTER(ctypes.c_char))]


def _npcore_dpapi(data: bytes, protect: bool) -> bytes:
    if not sys.platform.startswith("win"):
        raise RuntimeError("Защищённое хранение ключа доступно только в Windows")
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    buffer = ctypes.create_string_buffer(data, len(data))
    source = _NPCoreBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    output = _NPCoreBlob()
    if protect:
        fn = crypt.CryptProtectData
        fn.argtypes = [ctypes.POINTER(_NPCoreBlob), ctypes.c_wchar_p, ctypes.c_void_p,
                       ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
                       ctypes.POINTER(_NPCoreBlob)]
        ok = fn(ctypes.byref(source), "NP Screenshot NPCore", None, None, None, 0x1,
                ctypes.byref(output))
    else:
        fn = crypt.CryptUnprotectData
        fn.argtypes = [ctypes.POINTER(_NPCoreBlob), ctypes.c_void_p, ctypes.c_void_p,
                       ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
                       ctypes.POINTER(_NPCoreBlob)]
        ok = fn(ctypes.byref(source), None, None, None, None, 0x1, ctypes.byref(output))
    if not ok:
        raise OSError(ctypes.get_last_error(), "Windows DPAPI")
    try:
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        kernel.LocalFree.argtypes = [ctypes.c_void_p]
        kernel.LocalFree(ctypes.cast(output.pbData, ctypes.c_void_p))


def _npcore_link_path() -> Path:
    return DATA_DIR / "npcore_screenshot_link.json"


def _npcore_load_link() -> Optional[tuple[str, str]]:
    try:
        data = json.loads(_npcore_link_path().read_text(encoding="utf-8"))
        server = _npcore_normalize_server(data.get("server"))
        if isinstance(data.get("token_dpapi"), str):
            token = _npcore_dpapi(base64.b64decode(data["token_dpapi"]), False).decode("utf-8")
        else:
            token = str(data.get("token") or "")
        if len(token) != 43 or not all(ch.isalnum() or ch in "-_" for ch in token):
            return None
        return server, token
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return None


def _npcore_save_link(server: str, token: str) -> None:
    protected = base64.b64encode(_npcore_dpapi(token.encode("utf-8"), True)).decode("ascii")
    path = _npcore_link_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"server": server, "token_dpapi": protected,
                                     "saved": int(time.time())},
                                    ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temporary, path)


def _npcore_http_json(method: str, url: str, token: str = "",
                      body: Optional[dict] = None, timeout: float = 20) -> dict:
    raw = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=raw, method=method)
    request.add_header("Accept", "application/json")
    request.add_header("User-Agent", "NP-Screenshot/1.0")
    if raw is not None:
        request.add_header("Content-Type", "application/json; charset=utf-8")
    if token:
        request.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        try:
            data = json.loads(exc.read().decode("utf-8"))
            detail = str(data.get("detail") or data.get("error") or "")
        except Exception:
            detail = ""
        if exc.code == 401:
            raise RuntimeError("Подключение NPCore истекло или отозвано. Подключи заново.") from None
        raise RuntimeError(detail or f"NPCore вернул HTTP {exc.code}") from None
    except urllib.error.URLError:
        raise RuntimeError("Не удалось связаться с NPCore. Проверь подключение и адрес сервера.") from None


def _npcore_pair(value: str) -> tuple[str, str]:
    server, code = _npcore_pair_config(value)
    name = (os.environ.get("COMPUTERNAME") or socket.gethostname() or "Компьютер")[:40]
    result = _npcore_http_json("POST", server + "/api/desk/pair",
                               body={"code": code, "name": "NP Screenshot · " + name})
    token = result.get("token")
    if not result.get("ok") or not isinstance(token, str) or len(token) != 43:
        raise RuntimeError("NPCore не подтвердил подключение")
    _npcore_save_link(server, token)
    return server, token


def _npcore_translate(text: str, target: str) -> dict:
    link = _npcore_load_link()
    if link is None:
        raise RuntimeError("Сначала подключи NP Screenshot к NPCore")
    server, token = link
    result = _npcore_http_json("POST", server + "/api/desk/translate", token,
                               {"text": text, "source": "auto", "target": target},
                               timeout=75)
    if not result.get("ok") or not isinstance(result.get("text"), str):
        raise RuntimeError(str(result.get("error") or "NPCore не вернул перевод"))
    return result



_NPCORE_UPLOAD_LIMIT = 15 * 1024 * 1024


def _npcore_upload_png_bytes(data: bytes) -> dict:
    """Пользователь инициировал отправку PNG в личный Диск NPCore.

    Запрос отправляется только на проверенный HTTPS URL ранее привязанного
    устройства, Bearer токен хранится в Windows DPAPI. Содержимое не логируется.
    """
    link = _npcore_load_link()
    if link is None:
        raise RuntimeError("Сначала подключи NP Screenshot к NPCore")
    if not isinstance(data, bytes) or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Для загрузки требуется корректный PNG")
    if len(data) > _NPCORE_UPLOAD_LIMIT:
        raise ValueError("Изображение превышает лимит NPCore 15 МБ")
    server, token = link
    boundary = "NPCore" + uuid.uuid4().hex
    header = (
        "--" + boundary + "\r\n"
        'Content-Disposition: form-data; name="file"; filename="screenshot.png"\r\n'
        "Content-Type: image/png\r\n\r\n"
    ).encode("ascii")
    payload = header + data + ("\r\n--" + boundary + "--\r\n").encode("ascii")
    request = urllib.request.Request(
        server + "/api/desk/screenshots/upload",
        data=payload, method="POST")
    request.add_header("Authorization", "Bearer " + token)
    request.add_header("Accept", "application/json")
    request.add_header("Content-Type", "multipart/form-data; boundary=" + boundary)
    request.add_header("User-Agent", "NP-Screenshot/1.0")
    # Не передаём Bearer заголовок на другой домен через HTTP redirect.
    class _RejectRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    try:
        opener = urllib.request.build_opener(_RejectRedirect())
        with opener.open(request, timeout=90) as response:
            result = json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        try:
            details = json.loads(exc.read().decode("utf-8"))
            message = str(details.get("detail") or details.get("error") or "")
        except (ValueError, TypeError, UnicodeError):
            message = ""
        if exc.code in (401, 403):
            raise RuntimeError(
                "Нет доступа к личному Диску NPCore. Проверь подключение "
                "и права устройства.") from None
        raise RuntimeError(message or f"Ошибка загрузки NPCore: HTTP {exc.code}") from None
    except urllib.error.URLError:
        raise RuntimeError("Нет связи с NPCore. Проверь интернет и сервер.") from None
    if (not isinstance(result, dict) or result.get("ok") is not True or
            not isinstance(result.get("entry"), dict) or
            not isinstance(result["entry"].get("rel"), str)):
        raise RuntimeError("NPCore не подтвердил сохранение скриншота")
    return result


def _npcore_current_clipboard_image() -> QImage:
    """Читает только текущее содержимое буфера, включая изображения-файлы.

    Win+V хранит *историю*, которую Qt QClipboard не предоставляет. Нельзя
    автоматически подменять текущий текст старым изображением без выбора.
    """
    clipboard = QApplication.clipboard()
    image = clipboard.image(QClipboard.Clipboard)
    if not image.isNull():
        return image
    pixmap = clipboard.pixmap(QClipboard.Clipboard)
    if not pixmap.isNull():
        return pixmap.toImage()
    mime = clipboard.mimeData(QClipboard.Clipboard)
    if mime is None:
        return QImage()
    if mime.hasImage():
        value = mime.imageData()
        if isinstance(value, QImage) and not value.isNull():
            return value
        if isinstance(value, QPixmap) and not value.isNull():
            return value.toImage()
    # Некоторые приложения публикуют PNG/JPEG как бинарные MIME-данные,
    # не предоставляя Qt изображение через clipboard.image().
    for fmt in ("image/png", "image/jpeg", "image/bmp", "image/webp"):
        if mime.hasFormat(fmt):
            payload = bytes(mime.data(fmt))
            if payload and len(payload) <= _NPCORE_UPLOAD_LIMIT:
                decoded = QImage.fromData(payload)
                if not decoded.isNull():
                    return decoded
    # Копирование PNG из Проводника создаёт список файлов, а не пиксели.
    if mime.hasUrls() and len(mime.urls()) == 1:
        url = mime.urls()[0]
        if url.isLocalFile():
            path = Path(url.toLocalFile())
            if path.suffix.lower() in (".png", ".jpg", ".jpeg",
                                       ".bmp", ".webp") and path.is_file():
                return QImage(str(path))
    return QImage()


def _npcore_upload_image(image: QImage) -> dict:
    if image.isNull():
        raise ValueError("Нет изображения для отправки")
    buffer = QBuffer()
    if not buffer.open(QIODevice.WriteOnly) or not image.save(buffer, "PNG"):
        raise RuntimeError("Не удалось сформировать PNG")
    content = bytes(buffer.data())
    buffer.close()
    return _npcore_upload_png_bytes(content)


def _npcore_recent_screenshots() -> dict:
    link = _npcore_load_link()
    if link is None:
        raise RuntimeError("Сначала подключи NP Screenshot к NPCore")
    server, token = link
    result = _npcore_http_json(
        "GET", server + "/api/desk/screenshots/list", token, timeout=30)
    if not result.get("ok") or not isinstance(result.get("files"), list):
        raise RuntimeError("NPCore не вернул список снимков")
    return result


class NPCoreUploadDialog(QDialog):
    """Явное согласие перед передачей изображения, без блокировки интерфейса."""

    def __init__(self, image: QImage, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Отправить снимок в NPCore")
        self.setMinimumWidth(460)
        self._image = image.copy()
        self._worker: Optional[_NPCoreWorker] = None
        self.uploaded_path = ""
        self._busy = False
        layout = QVBoxLayout(self)
        self.status = QLabel(
            "Изображение будет отправлено по HTTPS в личное хранилище "
            "NPCore: Диск → Скриншоты → NP Screenshot.\n"
            "Перед отправкой проверь, что на снимке скрыты личные данные.", self)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        # Показываем, какое именно изображение уйдёт на сервер.
        # Это особенно важно после OCR и работы с историей буфера Win+V.
        self.preview_label = QLabel(self)
        self.preview_label.setObjectName("np_npcore_upload_preview")
        self.preview_label.setAlignment(Qt.AlignCenter)
        self.preview_label.setPixmap(QPixmap.fromImage(
            self._image.scaled(QSize(420, 220), Qt.KeepAspectRatio,
                               Qt.SmoothTransformation)))
        layout.addWidget(self.preview_label)
        self.path_label = QLabel("", self)
        self.path_label.setWordWrap(True)
        layout.addWidget(self.path_label)
        buttons = QHBoxLayout()
        self.send_button = QPushButton("Отправить", self)
        self.send_button.clicked.connect(self._send)
        self.copy_button = QPushButton("Копировать путь", self)
        self.copy_button.setEnabled(False)
        self.copy_button.clicked.connect(
            lambda: QApplication.clipboard().setText(self.uploaded_path))
        close_button = QPushButton("Закрыть", self)
        close_button.clicked.connect(self.reject)
        buttons.addWidget(self.send_button)
        buttons.addWidget(self.copy_button)
        buttons.addStretch(1)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)

    def _send(self):
        if self._busy:
            return
        if _npcore_load_link() is None:
            self.status.setText(
                "NP Screenshot не подключён. Подключи NPCore в главном окне.")
            return
        self._busy = True
        self.send_button.setEnabled(False)
        self.status.setText("Передача изображения в личный Диск NPCore…")
        self._worker = _NPCoreWorker(
            lambda: _npcore_upload_image(self._image), self)
        self._worker.completed.connect(self._complete)
        self._worker.finished.connect(self._worker.deleteLater)
        self._worker.start()

    def _complete(self, answer: dict):
        self._busy = False
        if not answer.get("ok"):
            self.status.setText(
                "Не удалось отправить: " +
                str(answer.get("error") or "Неизвестная ошибка"))
            self.send_button.setEnabled(True)
            return
        entry = answer.get("result", {}).get("entry") or {}
        path = str(entry.get("rel") or "")
        self.uploaded_path = path
        self.path_label.setText("Путь: " + path)
        self.status.setText(
            "Снимок загружен. Открой NPCore MiniApp → Диск → "
            "Скриншоты → NP Screenshot.")
        self.copy_button.setEnabled(bool(path))

    def reject(self):
        if self._busy:
            self.status.setText("Передача выполняется. Завершение запроса…")
            return
        super().reject()


class NPCoreScreenshotsDialog(QDialog):
    """Список личных снимков NPCore; публичные ссылки не создаются."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Снимки в NPCore")
        self.resize(620, 440)
        layout = QVBoxLayout(self)
        self.status = QLabel("Загрузка личных снимков…", self)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.items = QListWidget(self)
        layout.addWidget(self.items, 1)
        actions = QHBoxLayout()
        self.copy_btn = QPushButton("Копировать путь", self)
        self.copy_btn.clicked.connect(self.copy_path)
        actions.addWidget(self.copy_btn)
        close = QPushButton("Закрыть", self)
        close.clicked.connect(self.accept)
        actions.addStretch(1)
        actions.addWidget(close)
        layout.addLayout(actions)
        self._worker = _NPCoreWorker(_npcore_recent_screenshots, self)
        self._worker.completed.connect(self._received)
        self._worker.finished.connect(self._worker.deleteLater)
        self._worker.start()

    def _received(self, response):
        if not response.get("ok"):
            self.status.setText(str(response.get("error") or "Ошибка загрузки"))
            return
        result = response.get("result") or {}
        files = result.get("files") or []
        self.status.setText(
            "Последние снимки в личном NPCore. Для просмотра открой MiniApp → "
            "Диск → Скриншоты → NP Screenshot.")
        for entry in files:
            if not isinstance(entry, dict):
                continue
            path = str(entry.get("rel") or "")
            if not path:
                continue
            item = QListWidgetItem(str(entry.get("name") or path))
            item.setData(Qt.UserRole, path)
            self.items.addItem(item)

    def reject(self):
        if self._worker.isRunning():
            self.status.setText("Запрашиваем список снимков…")
            return
        super().reject()

    def copy_path(self):
        item = self.items.currentItem()
        if item is not None:
            QApplication.clipboard().setText(
                str(item.data(Qt.UserRole) or ""))

class _NPCoreWorker(QThread):
    completed = Signal(object)

    def __init__(self, callback, parent=None):
        super().__init__(parent)
        self.callback = callback

    def run(self):
        try:
            result = self.callback()
            self.completed.emit({"ok": True, "result": result})
        except Exception as exc:
            self.completed.emit({"ok": False, "error": str(exc)})


class NPCoreConnectionDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Подключение NP Screenshot к NPCore")
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        self._pair_worker: Optional[_NPCoreWorker] = None
        self.status = QLabel(self)
        link = _npcore_load_link()
        self.status.setText(
            f"Подключено к NPCore: {link[0]}" if link else "NP Screenshot пока не подключён к NPCore.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        hint = QLabel(
            "В Mini App открой: Напоминания → «Николас на компьютере» → "
            "«Получить код» → «Копировать подключение». Вставь скопированную строку сюда.", self)
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.config = QPlainTextEdit(self)
        self.config.setPlaceholderText(
            '{"server":"https://адрес-npcore","code":"одноразовый-код"}')
        self.config.setMaximumHeight(105)
        layout.addWidget(self.config)
        buttons = QHBoxLayout()
        self.connect_button = QPushButton("Подключить", self)
        self.connect_button.clicked.connect(self.connect_npcore)
        buttons.addWidget(self.connect_button)
        self.disconnect_button = QPushButton("Отключить", self)
        self.disconnect_button.setEnabled(link is not None)
        self.disconnect_button.clicked.connect(self.disconnect_npcore)
        buttons.addWidget(self.disconnect_button)
        buttons.addStretch(1)
        close = QPushButton("Закрыть", self)
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)

    def connect_npcore(self):
        value = self.config.toPlainText().strip()
        if not value:
            QMessageBox.information(self, "NPCore", "Вставь строку подключения из Mini App.")
            return
        try:
            _npcore_pair_config(value)
        except ValueError as exc:
            QMessageBox.warning(self, "NPCore", str(exc))
            return
        if self._pair_worker is not None and self._pair_worker.isRunning():
            return
        self.connect_button.setEnabled(False)
        self.status.setText("Подключаюсь к NPCore…")
        self._pair_worker = _NPCoreWorker(lambda: _npcore_pair(value), QApplication.instance())
        self._pair_worker.completed.connect(self._pair_completed)
        self._pair_worker.finished.connect(self._pair_worker.deleteLater)
        self._pair_worker.start()

    def _pair_completed(self, response: dict) -> None:
        self.connect_button.setEnabled(True)
        self._pair_worker = None
        if not response.get("ok"):
            self.status.setText("Подключение не выполнено.")
            QMessageBox.warning(self, "NPCore", str(response.get("error") or "Ошибка подключения"))
            return
        server, _token = response["result"]
        self.status.setText(f"Подключено к NPCore: {server}")
        self.disconnect_button.setEnabled(True)
        self.config.clear()
        QMessageBox.information(self, "NPCore", "NP Screenshot успешно подключён.")

    def disconnect_npcore(self):
        link = _npcore_load_link()
        if link:
            try:
                _npcore_http_json("POST", link[0] + "/api/desk/disconnect", link[1], {})
            except Exception:
                pass
        try:
            _npcore_link_path().unlink(missing_ok=True)
        except OSError:
            pass
        self.status.setText("NP Screenshot отключён от NPCore.")
        self.disconnect_button.setEnabled(False)


class OCRResultDialog(QDialog):
    """Результат OCR: редактирование, копирование, таблица и встроенный ИИ-перевод."""

    def __init__(self, text: str, payload: Optional[dict] = None, parent=None, launcher=None):
        super().__init__(parent)
        self.payload = payload or {}
        self.launcher = launcher
        self._translation_worker: Optional[_NPCoreWorker] = None
        self.setWindowTitle("Распознанный текст")
        self.resize(900, 720)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        header = QLabel("<b>Распознанный текст</b><br>"
                        "<span style='color:#8b929c'>Редактируй оригинал или переведи его через ИИ NPCore.</span>",
                        self)
        header.setWordWrap(True)
        layout.addWidget(header)

        self.text_edit = QPlainTextEdit(self)
        self.text_edit.setObjectName("ocr_source_text")
        self.text_edit.setPlainText(text)
        self.text_edit.setPlaceholderText("Распознанный текст…")
        self.text_edit.setStyleSheet(
            "QPlainTextEdit { border: 1px solid palette(mid); border-radius: 8px; padding: 9px; }")
        layout.addWidget(self.text_edit, 3)

        translate_row = QHBoxLayout()
        translate_label = QLabel("Перевести на:", self)
        translate_row.addWidget(translate_label)
        self.target_language = QComboBox(self)
        self.target_language.setObjectName("ocr_translation_target")
        for label, code in (
            ("Русский", "ru"), ("Английский", "en"), ("Немецкий", "de"),
            ("Французский", "fr"), ("Испанский", "es"), ("Итальянский", "it"),
            ("Португальский", "pt"), ("Китайский", "zh"), ("Японский", "ja"),
            ("Корейский", "ko"), ("Арабский", "ar"), ("Турецкий", "tr"),
            ("Украинский", "uk"), ("Белорусский", "be"), ("Польский", "pl"),
            ("Чешский", "cs"), ("Словацкий", "sk"), ("Болгарский", "bg"),
            ("Сербский", "sr"), ("Хорватский", "hr"), ("Румынский", "ro"),
            ("Венгерский", "hu"), ("Греческий", "el"), ("Нидерландский", "nl"),
            ("Шведский", "sv"), ("Норвежский", "no"), ("Датский", "da"),
            ("Финский", "fi"), ("Эстонский", "et"), ("Латышский", "lv"),
            ("Литовский", "lt"), ("Иврит", "he"), ("Персидский", "fa"),
            ("Хинди", "hi"), ("Бенгальский", "bn"), ("Урду", "ur"),
            ("Тайский", "th"), ("Вьетнамский", "vi"), ("Индонезийский", "id"),
            ("Малайский", "ms"), ("Филиппинский", "tl"), ("Казахский", "kk"),
            ("Узбекский", "uz"), ("Киргизский", "ky"), ("Таджикский", "tg"),
            ("Азербайджанский", "az"), ("Армянский", "hy"), ("Грузинский", "ka"),
            ("Монгольский", "mn"), ("Суахили", "sw"), ("Африкаанс", "af"),
            ("Латынь", "la"),
        ):
            self.target_language.addItem(label, code)
        translate_row.addWidget(self.target_language, 1)
        self.translate_button = QPushButton("✨ Перевести через ИИ", self)
        self.translate_button.setObjectName("ocr_ai_translate")
        self.translate_button.clicked.connect(self.translate_text)
        translate_row.addWidget(self.translate_button)
        layout.addLayout(translate_row)

        self.translation_status = QLabel("Перевод появится здесь. Оригинал останется без изменений.", self)
        self.translation_status.setWordWrap(True)
        self.translation_status.setStyleSheet("color: palette(placeholder-text);")
        layout.addWidget(self.translation_status)

        self.translation_edit = QPlainTextEdit(self)
        self.translation_edit.setObjectName("ocr_translation_result")
        self.translation_edit.setReadOnly(True)
        self.translation_edit.setPlaceholderText("Здесь появится перевод…")
        self.translation_edit.setStyleSheet(
            "QPlainTextEdit { border: 1px solid palette(mid); border-radius: 8px; padding: 9px; }")
        self.translation_edit.hide()
        layout.addWidget(self.translation_edit, 2)

        actions = QHBoxLayout()
        for title, handler in (
            ("Копировать оригинал", self.copy_text),
            ("Копировать перевод", self.copy_translation),
            ("Таблица", self.convert_table),
            ("Сохранить TXT", self.save_text),
            ("Закрыть", self.close),
        ):
            button = QPushButton(title, self)
            button.clicked.connect(handler)
            actions.addWidget(button)
        layout.addLayout(actions)

    def copy_text(self) -> None:
        QApplication.clipboard().setText(self.text_edit.toPlainText(), QClipboard.Clipboard)

    def copy_translation(self) -> None:
        translated = self.translation_edit.toPlainText()
        if translated.strip():
            QApplication.clipboard().setText(translated, QClipboard.Clipboard)
            self.translation_status.setText("Перевод скопирован в буфер обмена.")

    def convert_table(self) -> None:
        rows = ocr_layout_to_table_cells(self.payload)
        if not rows:
            QMessageBox.information(
                self, "Таблица",
                "В выделенной области не найдены несколько выровненных строк "
                "и столбцов. Выдели область таблицы плотнее и повтори OCR.")
            return
        dialog = OCRTableDialog(rows, self)
        dialog.exec()

    def translate_text(self) -> None:
        if self._translation_worker is not None and self._translation_worker.isRunning():
            return
        selected = self.text_edit.textCursor().selectedText().replace("\u2029", "\n").strip()
        text = selected or self.text_edit.toPlainText().strip()
        if not text:
            QMessageBox.information(self, "Перевод", "Нет текста для перевода.")
            return
        if len(text) > 8000:
            QMessageBox.information(
                self, "Перевод", "За один запрос можно перевести до 8 000 символов. "
                                 "Выдели нужный фрагмент или раздели текст на части.")
            return
        if _npcore_load_link() is None:
            dialog = NPCoreConnectionDialog(self)
            if dialog.exec() != QDialog.Accepted and _npcore_load_link() is None:
                return
            if _npcore_load_link() is None:
                return
        target = str(self.target_language.currentData() or "ru")
        self.translate_button.setEnabled(False)
        self.translate_button.setText("Перевожу…")
        self.translation_status.setText("Отправляю текст в NPCore. Оригинал не изменяется.")
        self._translation_worker = _NPCoreWorker(
            lambda: _npcore_translate(text, target), QApplication.instance())
        self._translation_worker.completed.connect(self._translation_completed)
        self._translation_worker.finished.connect(self._translation_worker.deleteLater)
        self._translation_worker.start()

    def _translation_completed(self, response: dict) -> None:
        self.translate_button.setEnabled(True)
        self.translate_button.setText("✨ Перевести через ИИ")
        self._translation_worker = None
        if not response.get("ok"):
            error = str(response.get("error") or "Не удалось выполнить перевод")
            self.translation_status.setText("Ошибка перевода: " + error)
            if "Подключение NPCore истекло" in error:
                QMessageBox.warning(self, "NPCore", error)
            return
        result = response.get("result") or {}
        translated = result.get("text")
        if not isinstance(translated, str) or not translated.strip():
            self.translation_status.setText("ИИ не вернул текст перевода.")
            return
        self.translation_edit.setPlainText(translated)
        self.translation_edit.show()
        detected = str(result.get("detected_language") or "язык не определён")
        target = self.target_language.currentText()
        self.translation_status.setText(f"Готово · исходный язык: {detected} · перевод: {target}")
        self.translation_edit.setFocus()

    def save_text(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить распознанный текст", "Распознанный_текст.txt",
            "Текст (*.txt)")
        if not path:
            return
        try:
            Path(path).write_text(self.text_edit.toPlainText(), encoding="utf-8")
        except OSError as exc:
            QMessageBox.warning(self, "Сохранение", str(exc))


_PRIVATE_EMAIL_RE = re.compile(
    r"(?<![\w.+-])[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}(?![\w.-])", re.I)
_PRIVATE_PHONE_RE = re.compile(
    r"(?<![\w@])(?:\+\d{1,3}[\s.()-]*)?(?:\d[\s.()-]*){10,15}(?!\w)")
_PRIVATE_SECRET_RE = re.compile(
    r"(?i)(?<!\w)(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{18,}|"
    r"xox[baprs]-[A-Za-z0-9_-]{16,}|AIza[A-Za-z0-9_-]{25,}|"
    r"(?:api[\s_-]*key|access[\s_-]*token|secret|password|passwd|"
    r"пароль|токен|ключ)[\s]*[:=][\s]*[A-Za-z0-9_./+=-]{8,})(?!\w)")
_PRIVATE_LABELS = {
    "email": "Электронный адрес",
    "phone": "Телефон",
    "secret": "Возможный ключ или пароль",
}


def find_private_data_regions(payload: dict, image_size: QSize,
                              ocr_size: QSize) -> list[dict]:
    """Находит предложенные для маскировки прямоугольники.

    OCR-координаты масштабируются обратно к исходному снимку. Распознанный
    текст не возвращается из функции и не попадает в журнал или настройки.
    """
    if (not isinstance(payload, dict) or image_size.isEmpty() or
            ocr_size.isEmpty() or image_size.width() <= 0 or
            image_size.height() <= 0):
        return []
    lines = payload.get("lines")
    if not isinstance(lines, list):
        return []
    sx = image_size.width() / ocr_size.width()
    sy = image_size.height() / ocr_size.height()
    bounds = QRect(0, 0, image_size.width(), image_size.height())
    candidates = []

    def valid_rect(value) -> Optional[QRect]:
        if not isinstance(value, dict):
            return None
        try:
            values = [float(value.get(k, 0)) for k in
                      ("x", "y", "width", "height")]
        except (ValueError, TypeError, OverflowError):
            return None
        if (not all(math.isfinite(x) for x in values) or
                values[2] <= 0 or values[3] <= 0):
            return None
        x, y, w, h = values
        # Дополнительные поля OCR могут ошибаться; за пределами исходного
        # изображения маска не создаётся.
        padding = 3
        rect = QRect(
            math.floor(x * sx) - padding,
            math.floor(y * sy) - padding,
            math.ceil((x + w) * sx) - math.floor(x * sx) + 2 * padding,
            math.ceil((y + h) * sy) - math.floor(y * sy) + 2 * padding)
        return rect.intersected(bounds) if rect.intersects(bounds) else None

    for line in lines[:4000]:
        if not isinstance(line, dict):
            continue
        word_items = []
        words = line.get("words")
        if isinstance(words, list):
            for word in words[:250]:
                if (isinstance(word, dict) and
                        isinstance(word.get("text"), str) and
                        word["text"].strip()):
                    word_items.append(word)
        # WinRT OCR может выдать частичный текст строки: сопоставляем с
        # координатами отдельных слов из того же OCR Lines.
        if word_items:
            text_parts = []
            intervals = []
            for word in word_items:
                if text_parts:
                    text_parts.append(" ")
                start = sum(len(t) for t in text_parts)
                value = word["text"].strip()
                text_parts.append(value)
                intervals.append((start, start + len(value), word))
            content = "".join(text_parts)
        else:
            content = str(line.get("text") or "")
            intervals = []

        for kind, pattern in (
                ("secret", _PRIVATE_SECRET_RE),
                ("email", _PRIVATE_EMAIL_RE),
                ("phone", _PRIVATE_PHONE_RE)):
            for match in pattern.finditer(content):
                value = match.group(0)
                if kind == "phone":
                    digits = re.sub(r"\D", "", value)
                    if not 10 <= len(digits) <= 15:
                        continue
                    # Исключаем слишком однородные последовательности.
                    if len(set(digits)) < 3:
                        continue
                rects = [valid_rect(word) for start, end, word in intervals
                         if start < match.end() and end > match.start()]
                rects = [rect for rect in rects if rect and not rect.isEmpty()]
                if not rects:
                    rect = valid_rect(line)
                    rects = [rect] if rect else []
                if not rects:
                    continue
                region = QRect(rects[0])
                for rect in rects[1:]:
                    region = region.united(rect)
                if any(old["kind"] == kind and
                       old["rect"].intersects(region) and
                       old["rect"].intersected(region).width() *
                       old["rect"].intersected(region).height() >=
                       min(old["rect"].width() * old["rect"].height(),
                           region.width() * region.height()) * .65
                       for old in candidates):
                    continue
                candidates.append({"kind": kind, "rect": region})
                if len(candidates) >= 200:
                    return candidates
    # Дополнительный геометрический проход. Windows OCR иногда возвращает
    # телефон/ключ как НЕСКОЛЬКО разных Lines, даже если они на одной строке.
    # Поиск только по text каждой Line при этом пропускает значения.
    pieces = []
    for line in lines[:4000]:
        if not isinstance(line, dict):
            continue
        words = line.get("words")
        usable = []
        if isinstance(words, list):
            usable = [item for item in words[:250]
                      if isinstance(item, dict) and
                      str(item.get("text") or "").strip()]
        if not usable:
            usable = [line]
        for item in usable:
            rect = valid_rect(item)
            value = str(item.get("text") or "").strip()
            if rect is not None and not rect.isEmpty() and value:
                pieces.append({"rect": rect, "text": value})
    if not pieces:
        return candidates

    # Собираем визуальные строки независимо от порядка OCR Lines.
    visual_rows = []
    for piece in sorted(pieces, key=lambda item: (
            item["rect"].center().y(), item["rect"].left())):
        rect = piece["rect"]
        center = rect.center().y()
        matched = next((
            row for row in visual_rows
            if abs(center - row["center"]) <= max(
                4, min(rect.height(), row["height"]) * .63)
        ), None)
        if matched is None:
            visual_rows.append({"center": center, "height": rect.height(),
                                "pieces": [piece]})
        else:
            matched["pieces"].append(piece)
            count = len(matched["pieces"])
            matched["center"] = (
                matched["center"] * (count - 1) + center) / count
            matched["height"] = (
                matched["height"] * (count - 1) + rect.height()) / count

    # Разделяем независимые колонки по большому горизонтальному пробелу.
    # Для каждого фрагмента сохраняем точное положение в составленной строке.
    blocks = []
    for row in sorted(visual_rows, key=lambda item: item["center"]):
        current = []
        previous = None
        for piece in sorted(row["pieces"], key=lambda item: item["rect"].left()):
            gap = (piece["rect"].left() - previous["rect"].right()
                   if previous is not None else 0)
            max_gap = max(40, row["height"] * 3.4)
            if current and gap > max_gap:
                blocks.append(current)
                current = []
            current.append(piece)
            previous = piece
        if current:
            blocks.append(current)

    merged_rows = []
    for group in blocks:
        combined = ""
        spans = []
        region = QRect(group[0]["rect"])
        prev = None
        for piece in group:
            rect = piece["rect"]
            gap = rect.left() - prev["rect"].right() if prev else 0
            # Части слова, отделённые движком OCR, сохраняют слитное
            # написание при малом межсимвольном зазоре.
            separator = (" " if combined and gap > max(
                2, min(rect.height(), prev["rect"].height()) * .14) else "")
            combined += separator
            start = len(combined)
            combined += piece["text"]
            spans.append((start, len(combined), rect))
            region = region.united(rect)
            prev = piece
        merged_rows.append({
            "text": combined, "spans": spans, "rect": region,
        })

    def append_candidate(kind: str, rect: QRect) -> None:
        if rect.isEmpty():
            return
        for previous in candidates:
            old = previous["rect"]
            overlap = old.intersected(rect)
            if (previous["kind"] == kind and not overlap.isEmpty() and
                    overlap.width() * overlap.height() >= .55 *
                    min(old.width() * old.height(), rect.width() * rect.height())):
                return
        if len(candidates) < 200:
            candidates.append({"kind": kind, "rect": QRect(rect)})

    def matched_region(row: dict, start: int, end: int) -> Optional[QRect]:
        selected = [rect for a, b, rect in row["spans"]
                    if a < end and b > start]
        if not selected:
            return None
        area = QRect(selected[0])
        for rect in selected[1:]:
            area = area.united(rect)
        return area

    labeled_secret = re.compile(
        r"(?i)(?<!\w)(?:api[\s_-]*key|access[\s_-]*token|"
        r"password|passwd|secret|пароль|токен|ключ)"
        r"\s*[:=]?\s+(?P<value>[A-Za-z0-9_./+=-]+"
        r"(?:\s+[A-Za-z0-9_./+=-]+){0,3})")
    for row in merged_rows:
        content = row["text"]
        for kind, pattern in (
                ("secret", _PRIVATE_SECRET_RE),
                ("email", _PRIVATE_EMAIL_RE),
                ("phone", _PRIVATE_PHONE_RE)):
            for hit in pattern.finditer(content):
                value = hit.group(0)
                if kind == "phone":
                    digits = re.sub(r"\D", "", value)
                    if not (10 <= len(digits) <= 15 and
                            len(set(digits)) >= 3):
                        continue
                rect = matched_region(row, hit.start(), hit.end())
                if rect is not None:
                    append_candidate(kind, rect)

        # Распознавание ключа с разделённым пробелом значением.
        for hit in labeled_secret.finditer(content):
            secret = re.sub(r"[\s.+=/_-]", "", hit.group("value"))
            if len(secret) >= 8 and any(char.isdigit() for char in secret):
                rect = matched_region(row, hit.start(), hit.end())
                if rect is not None:
                    append_candidate("secret", rect)

    # Подписи поля часто распознаются как одна OCR-строка, а его значение
    # чуть ниже — как другая. При наличии явных PHONE/API KEY/PASSWORD
    # предлагается закрыть ближайшее значение, даже если его пунктуация
    # распознана неточно. Это только предложение для ручной проверки.
    field_types = {
        "phone": "phone", "телефон": "phone",
        "apikey": "secret", "accesstoken": "secret",
        "password": "secret", "passwd": "secret",
        "пароль": "secret", "токен": "secret",
    }
    for label in merged_rows:
        normalized = re.sub(r"[^a-zа-яё]", "", label["text"].casefold())
        kind = field_types.get(normalized)
        if kind is None:
            continue
        anchor = label["rect"]
        possible = []
        for row in merged_rows:
            target = row["rect"]
            distance = target.top() - anchor.bottom()
            if (distance < -1 or
                    distance > max(55, anchor.height() * 5) or
                    abs(target.left() - anchor.left()) > max(
                        38, anchor.width() * .65)):
                continue
            value = row["text"].strip()
            if not value:
                continue
            compact = re.sub(r"[^A-Za-z0-9А-Яа-яЁё]", "", value)
            if kind == "phone":
                digits = re.sub(r"\D", "", value)
                if (not 9 <= len(digits) <= 15 or
                        len(set(digits)) < 3):
                    continue
            elif (len(compact) < 8 or
                  not any(char.isdigit() for char in compact)):
                continue
            possible.append((distance, row))
        if possible:
            _distance, nearest = min(possible, key=lambda item: item[0])
            append_candidate(kind, nearest["rect"])

    return candidates


class PrivateDataReviewDialog(QDialog):
    """Модальное подтверждение всех масок без вывода содержимого секретов."""

    def __init__(self, image: QImage, proposals: list[dict], parent=None):
        super().__init__(parent)
        self.image = image.copy()
        self.proposals = proposals
        self.setWindowTitle("Проверка личных данных")
        self.resize(970, 730)
        layout = QVBoxLayout(self)
        hint = QLabel(
            "Локальное распознавание Windows предложило области. Проверь их: "
            "OCR может пропустить данные или ошибочно пометить обычный текст. "
            "Подтверди нужные области. Применение заменит пиксели сплошным "
            "цветом и очистит историю отмены редактора; уже сохранённые "
            "оригинальные файлы останутся без изменений.", self)
        hint.setWordWrap(True)
        layout.addWidget(hint)
        zoom_row = QHBoxLayout()
        zoom_row.addWidget(QLabel("Масштаб:", self))
        self.zoom_choice = QComboBox(self)
        self.zoom_choice.setObjectName("private_review_zoom")
        self.zoom_choice.addItem("Весь снимок", "fit")
        self.zoom_choice.addItem("100% — исходные пиксели", "native")
        self.zoom_choice.currentIndexChanged.connect(
            lambda _index: self._refresh_preview())
        zoom_row.addWidget(self.zoom_choice)
        zoom_row.addStretch(1)
        layout.addLayout(zoom_row)
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(False)
        self.scroll.setAlignment(Qt.AlignCenter)
        self.preview = QLabel(self.scroll)
        self.preview.setAlignment(Qt.AlignCenter)
        self.scroll.setWidget(self.preview)
        layout.addWidget(self.scroll, 3)
        self.results = QListWidget(self)
        self.results.setObjectName("private_data_candidates")
        self.results.setMinimumHeight(140)
        for index, proposal in enumerate(proposals, 1):
            rect = proposal["rect"]
            item = QListWidgetItem(
                f"{index}. {_PRIVATE_LABELS.get(proposal['kind'], 'Фрагмент')} "
                f"— область {rect.x()}, {rect.y()}", self.results)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked)
        self.results.itemChanged.connect(lambda _item: self._refresh_preview())
        self.results.currentRowChanged.connect(self._scroll_to_choice)
        layout.addWidget(self.results, 1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel, self)
        buttons.button(QDialogButtonBox.Ok).setText(
            "Закрыть выбранные области")
        buttons.button(QDialogButtonBox.Cancel).setText("Отмена")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._refresh_preview()
        QTimer.singleShot(0, self._refresh_preview)

    def selected_rects(self) -> list[QRect]:
        return [QRect(self.proposals[i]["rect"])
                for i in range(self.results.count())
                if self.results.item(i).checkState() == Qt.Checked]

    def _refresh_preview(self):
        source = self.image
        if self.zoom_choice.currentData() == "native":
            factor = 1.0
        else:
            viewport = self.scroll.viewport().size()
            factor = min(
                1.0,
                max(1, viewport.width() - 12) / max(1, source.width()),
                max(1, viewport.height() - 12) / max(1, source.height()))
        self.preview_scale = factor
        size = QSize(max(1, round(source.width() * factor)),
                     max(1, round(source.height() * factor)))
        scaled = source.scaled(size, Qt.IgnoreAspectRatio,
                               Qt.SmoothTransformation)
        pixmap = QPixmap.fromImage(scaled)
        painter = QPainter(pixmap)
        painter.setPen(QPen(QColor("#ffbb33"), 2))
        painter.setBrush(Qt.NoBrush)
        for rectangle in self.selected_rects():
            painter.drawRect(QRect(
                round(rectangle.x() * factor),
                round(rectangle.y() * factor),
                max(1, round(rectangle.width() * factor)),
                max(1, round(rectangle.height() * factor))))
        painter.end()
        self.preview.setPixmap(pixmap)
        self.preview.resize(pixmap.size())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        QTimer.singleShot(0, self._refresh_preview)

    def _scroll_to_choice(self, index: int):
        if 0 <= index < len(self.proposals):
            rect = self.proposals[index]["rect"]
            self.scroll.verticalScrollBar().setValue(
                max(0, round(rect.y() * self.preview_scale) - 70))
            self.scroll.horizontalScrollBar().setValue(
                max(0, round(rect.x() * self.preview_scale) - 100))


def start_ocr(img: QImage, launcher=None, history_path: Optional[Path] = None) -> None:
    """Асинхронно распознаёт текст, сохраняет OCR-индекс истории и показывает результат."""
    tray = getattr(launcher, "tray", None) if launcher is not None else None

    def notify(title: str, text: str, warn: bool = False) -> None:
        log.info("ocr: %s — %s", title, text.replace("\n", " ")[:200])
        if tray is not None:
            icon = QSystemTrayIcon.Warning if warn else QSystemTrayIcon.Information
            tray.showMessage(title, text, icon, 5000 if warn else 3000)

    if not sys.platform.startswith("win"):
        notify("Распознавание текста", "Работает только в Windows.", warn=True)
        return
    path = _rec_tmp_dir() / f"ocr_{time.strftime('%H-%M-%S')}_{len(_ocr_jobs)}.png"
    if not _ocr_prepare_image(img).save(str(path), "PNG"):
        notify("Распознавание текста", "Не удалось сохранить картинку для распознавания.", warn=True)
        return

    script = _OCR_PS.replace("__PATH__", str(path).replace("'", "''"))
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    proc = QProcess()
    try:
        proc.setCreateProcessArgumentsModifier(
            lambda a: setattr(a, "flags", a.flags | _CREATE_NO_WINDOW))
    except Exception:
        pass
    proc.setProgram("powershell.exe")
    proc.setArguments(["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                       "-EncodedCommand", encoded])
    _ocr_jobs.append(proc)
    done = {"flag": False}

    def cleanup() -> None:
        if done["flag"]:
            return
        done["flag"] = True
        if proc in _ocr_jobs:
            _ocr_jobs.remove(proc)
        proc.deleteLater()
        try:
            path.unlink()
        except OSError:
            pass

    def finished(code, _status) -> None:
        try:
            out = bytes(proc.readAllStandardOutput()).decode("utf-8", "replace")
            out = out.lstrip("﻿").replace("\r\n", "\n").strip()
            err = bytes(proc.readAllStandardError()).decode("utf-8", "replace").strip()
            if "NO_OCR_LANGUAGE" in err:
                notify("Распознавание текста", _OCR_NO_LANGUAGE_HINT, warn=True)
            elif code != 0:
                log.error("ocr failed (code=%s):\n%s", code, err[-2000:])
                notify("Распознавание текста", "Ошибка распознавания — подробности в логе.", warn=True)
            elif not out:
                notify("Распознавание текста", "Текст не найден.")
            else:
                payload = None
                try:
                    candidate = json.loads(out)
                    if isinstance(candidate, dict) and isinstance(candidate.get("lines"), list):
                        payload = candidate
                except (ValueError, TypeError):
                    pass
                text = format_ocr_paragraphs(payload) if payload is not None else out
                if not text.strip():
                    notify("Распознавание текста", "Текст не найден.")
                    return
                if history_path is not None:
                    update_history_metadata(history_path, ocr_text=text)
                QApplication.clipboard().setText(text, QClipboard.Clipboard)
                preview = text.replace("\n", " ")
                notify("Текст скопирован", preview[:120] + ("…" if len(preview) > 120 else ""))
                dialog = OCRResultDialog(text, payload, launcher=launcher)
                _ocr_dialogs.append(dialog)
                dialog.destroyed.connect(lambda *_: _ocr_dialogs.remove(dialog)
                                          if dialog in _ocr_dialogs else None)
                dialog.show()
                dialog.raise_()
                dialog.activateWindow()
        finally:
            cleanup()

    def failed(err) -> None:
        if err == QProcess.FailedToStart:
            log.error("ocr: powershell failed to start: %s", proc.errorString())
            notify("Распознавание текста", "Не удалось запустить PowerShell.", warn=True)
            cleanup()

    proc.finished.connect(finished)
    proc.errorOccurred.connect(failed)
    proc.start()

def _find_launcher() -> Optional["Launcher"]:
    app = QApplication.instance()
    for w in app.topLevelWidgets():
        if isinstance(w, Launcher):
            return w
    return None


def capture_region_interactive(on_selected: Optional[Callable[[QRect], None]] = None) -> Optional[QImage]:
    overlay = SelectionOverlay(frozen=True)
    try:
        rect = _run_selection(overlay)
        shots = overlay.shots()
    finally:
        overlay.dispose()
    if rect is None:
        return None
    img = compose_region_from_shots(rect, shots)
    if img.isNull() or img.width() <= 0 or img.height() <= 0:
        return None
    if on_selected is not None:
        on_selected(rect)
    return img




# ============================================================
# ДОПОЛНИТЕЛЬНЫЕ ИНСТРУМЕНТЫ СКРИНШОТОВ
# ============================================================

_PINNED_SCREENSHOTS: list[QWidget] = []


def pin_screenshot(image: QImage) -> Optional[QWidget]:
    """Закрепить изображение поверх окон; управление — ПКМ, размер — колесо мыши."""
    if image.isNull():
        return None
    pinned = PinnedScreenshotWindow(image)
    _PINNED_SCREENSHOTS.append(pinned)
    pinned.destroyed.connect(
        lambda _obj=None, w=pinned: _PINNED_SCREENSHOTS.remove(w)
        if w in _PINNED_SCREENSHOTS else None)
    pinned.show()
    pinned.raise_()
    return pinned


class PinnedScreenshotWindow(QWidget):
    """Независимое перетаскиваемое окно с изменяемым масштабом и прозрачностью."""

    def __init__(self, image: QImage):
        super().__init__(
            None, Qt.Window | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._image = image.copy()
        self._drag_origin: Optional[QPoint] = None
        w, h = image.width(), image.height()
        factor = min(1.0, 620.0 / max(1, w), 500.0 / max(1, h))
        self.resize(max(100, round(w * factor)), max(70, round(h * factor)))
        center_on_screen(self)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.fillRect(self.rect(), QColor(28, 29, 35, 225))
        painter.drawImage(self.rect().adjusted(2, 2, -2, -2), self._image)
        painter.setPen(QPen(QColor(180, 140, 255), 2))
        painter.drawRect(self.rect().adjusted(1, 1, -2, -2))
        painter.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_origin = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self.setCursor(Qt.ClosedHandCursor)
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_origin is not None:
            self.move(event.globalPosition().toPoint() - self._drag_origin)
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_origin = None
            self.unsetCursor()
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event):
        factor = 1.1 if event.angleDelta().y() > 0 else 1 / 1.1
        width = max(100, min(1300, int(self.width() * factor)))
        width = min(width, int(1100 * self._image.width() /
                               max(1, self._image.height())))
        height = round(width * self._image.height() / max(1, self._image.width()))
        self.resize(width, max(70, height))
        event.accept()

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        action_copy = menu.addAction("Копировать изображение")
        opacity_menu = menu.addMenu("Прозрачность")
        opacities = ((100, 1.0), (85, .85), (65, .65), (45, .45))
        opacity_actions = {opacity_menu.addAction(f"{pct}%"): value
                           for pct, value in opacities}
        menu.addSeparator()
        action_close = menu.addAction("Закрыть закреплённый снимок")
        chosen = menu.exec(event.globalPos())
        if chosen == action_copy:
            QApplication.clipboard().setImage(self._image, QClipboard.Clipboard)
        elif chosen == action_close:
            self.close()
        elif chosen in opacity_actions:
            self.setWindowOpacity(opacity_actions[chosen])


def compare_screenshot_images(before: QImage, after: QImage,
                              threshold: int = 25) -> tuple[QImage, float]:
    """Три панели: до, после и после с красной подсветкой изменённых пикселей.

    Расчёт ограничен размером превью: исходные изображения не изменяются.
    Изменение размеров снимка также считается отличием.
    """
    if before.isNull() or after.isNull():
        raise ValueError("Для сравнения нужны два изображения.")
    max_w = max(before.width(), after.width())
    max_h = max(before.height(), after.height())
    scale = min(1.0, 960.0 / max(1, max_w), 1400.0 / max(1, max_h))
    width = max(1, round(max_w * scale))
    height = max(1, round(max_h * scale))

    def panel(img: QImage) -> QImage:
        panel_img = QImage(width, height, QImage.Format_RGBA8888)
        panel_img.fill(QColor("white"))
        src = img.scaled(
            max(1, round(img.width() * scale)),
            max(1, round(img.height() * scale)),
            Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        painter = QPainter(panel_img)
        painter.drawImage(0, 0, src)
        painter.end()
        return panel_img

    a, b = panel(before), panel(after)
    # Отсутствующую часть меньшего изображения считаем изменением, а не общим белым фоном.
    aw = max(1, round(before.width() * scale))
    ah = max(1, round(before.height() * scale))
    bw = max(1, round(after.width() * scale))
    bh = max(1, round(after.height() * scale))
    left = bytes(a.constBits())
    right = bytes(b.constBits())
    result = bytearray(right)
    changed = 0
    threshold = max(0, min(255, int(threshold)))
    for y in range(height):
        row = y * width * 4
        for x in range(width):
            i = row + x * 4
            mismatch = (x >= aw or y >= ah or x >= bw or y >= bh or
                        max(abs(left[i + k] - right[i + k]) for k in range(3)) > threshold)
            if mismatch:
                changed += 1
                result[i] = min(255, right[i] // 2 + 125)
                result[i + 1] = right[i + 1] // 3
                result[i + 2] = right[i + 2] // 3
                result[i + 3] = 255
    highlighted = QImage(bytes(result), width, height, width * 4,
                         QImage.Format_RGBA8888).copy()

    margin, gutter, caption_h = 14, 12, 38
    canvas = QImage(3 * width + 2 * margin + 2 * gutter,
                    height + caption_h + 2 * margin, QImage.Format_RGB32)
    canvas.fill(QColor("#252830"))
    painter = QPainter(canvas)
    painter.setPen(QColor("white"))
    font = painter.font()
    font.setPointSize(11)
    font.setBold(True)
    painter.setFont(font)
    pct = round(100.0 * changed / max(1, width * height), 2)
    for index, (title, image) in enumerate((
            ("ДО", a), ("ПОСЛЕ", b), (f"ОТЛИЧИЯ — {pct}%", highlighted))):
        left_edge = margin + index * (width + gutter)
        painter.drawText(QRect(left_edge, margin, width, caption_h),
                         Qt.AlignVCenter | Qt.AlignLeft, title)
        painter.drawImage(left_edge, margin + caption_h, image)
    painter.end()
    return canvas, pct



def _scroll_overlap_tolerant(previous: QImage, current: QImage) -> int:
    """Резервное совмещение по содержимому, устойчивое к сглаживанию и
    небольшим визуальным изменениям между снимками.

    Для сравнения используются уменьшенные КОПИИ. В конечное изображение
    попадают исключительно исходные пиксели, поэтому текст не размывается.
    Повторяющиеся участки с неоднозначным сдвигом отклоняются.
    """
    if (previous.isNull() or current.isNull() or
            previous.size() != current.size()):
        return 0
    width, height = previous.width(), previous.height()
    if width < 40 or height < 100:
        return 0

    margin = max(2, round(width * .07))
    sample_width = min(224, width - 2 * margin)
    x_stride = max(1, sample_width // 48)
    x_positions = tuple(range(0, sample_width, x_stride))
    top_fixed, bottom_fixed = _scroll_fixed_bands(previous, current)
    top = max(top_fixed + 5, 8, round(height * .07))
    bottom = min(height - bottom_fixed - 5, height - max(8, round(height * .06)))
    if bottom - top < 90:
        return 0

    def signatures(image: QImage) -> list[bytes]:
        cropped = image.copy(margin, 0, width - 2 * margin, height)
        if cropped.width() != sample_width:
            cropped = cropped.scaled(
                sample_width, height, Qt.IgnoreAspectRatio, Qt.FastTransformation)
        gray = cropped.convertToFormat(QImage.Format_Grayscale8)
        raw = bytes(gray.constBits())
        stride = gray.bytesPerLine()
        return [bytes(raw[y * stride + x] for x in x_positions)
                for y in range(height)]

    a, b = signatures(previous), signatures(current)

    def structure_masks(rows: list[bytes]) -> list[bytes]:
        """Положение штрихов текста относительно фона каждой строки.

        Изменение общей яркости и контраста не влияет на бинарный профиль,
        поэтому мягкая цветовая коррекция не рвёт склейку.
        """
        result = []
        for row in rows:
            upper, lower = max(row), min(row)
            threshold = upper - max(14, (upper - lower) // 3)
            result.append(bytes(value < threshold for value in row))
        return result

    masks_a, masks_b = structure_masks(a), structure_masks(b)
    # Только текстурные строки. Однотонные области не дают информации
    # о смещении и часто вызывают ложное совпадение.
    anchor_step = max(3, height // 145)
    anchors = [
        y for y in range(top, bottom, anchor_step)
        if (max(a[y]) - min(a[y]) >= 28 and
            sum(abs(a[y][i] - a[y][i-1])
                for i in range(1, len(a[y]))) >= 65)
    ]
    if len(anchors) < 10:
        return 0

    min_shift = max(3, round(height * .018))
    max_shift = min(round(height * .80), bottom - top - 45)
    if max_shift < min_shift:
        return 0

    matches = []
    for shift in range(min_shift, max_shift + 1):
        eligible = [y for y in anchors if top <= y - shift < bottom]
        if len(eligible) < 10:
            continue
        matched = 0
        for y in eligible:
            other = b[y - shift]
            # Средняя яркостная ошибка: антиалиасинг, мягкая анимация,
            # небольшие изменения цвета не должны ломать сопоставление.
            raw_error = sum(abs(left - right)
                            for left, right in zip(a[y], other))
            mask_error = sum(left != right for left, right in
                             zip(masks_a[y], masks_b[y - shift]))
            # При глобальном осветлении или смене цветовой темы
            # совпадающие штрихи важнее абсолютной яркости.
            if (raw_error <= 14 * len(x_positions) or
                    mask_error <= max(1, len(x_positions) // 32)):
                matched += 1
        if matched >= 8:
            ratio = matched / len(eligible)
            if ratio >= .72:
                matches.append((ratio, matched, shift))

    if not matches:
        return 0
    matches.sort(reverse=True)
    ratio, matched, shift = matches[0]
    # При одинаковых повторяющихся строках нельзя угадывать смещение:
    # это привело бы к потерянным или продублированным строкам.
    for other_ratio, other_matched, other_shift in matches[1:]:
        if other_ratio < ratio - .03:
            break
        # Короткое случайное совпадение на десяти строках недостаточно
        # для отмены более длинного достоверного совпадения.
        if (abs(other_shift - shift) > 2 and
                other_matched >= max(10, round(matched * .80))):
            log.info("scroll: неоднозначный приблизительный сдвиг %d/%d",
                     shift, other_shift)
            return 0
    log.info("scroll: приблизительное совмещение %d px, уверенность %.2f",
             shift, ratio)
    return shift


def _scroll_overlap(previous: QImage, current: QImage) -> int:
    """Точный сдвиг для длинного снимка, в исходных вертикальных пикселях.

    Сравниваются целые строки, а не отдельные пиксели. Уменьшается только
    ширина анализируемой копии, поэтому текст в результате не масштабируется
    и шов не отклоняется на несколько пикселей из-за округления DPI.
    Повторяющийся контент с несколькими равными смещениями не склеивается.
    """
    if previous.isNull() or current.isNull() or previous.size() != current.size():
        return 0
    width, height = previous.width(), previous.height()
    if width < 40 or height < 70:
        return 0
    margin_x = max(1, round(width * 0.08))
    cropped_width = width - 2 * margin_x
    sample_width = min(cropped_width, 560)

    def grayscale_rows(image: QImage) -> list[bytes]:
        crop = image.copy(margin_x, 0, cropped_width, height)
        if cropped_width > sample_width:
            crop = crop.scaled(sample_width, height, Qt.IgnoreAspectRatio,
                               Qt.FastTransformation)
        gray = crop.convertToFormat(QImage.Format_Grayscale8)
        buffer = bytes(gray.constBits())
        stride = gray.bytesPerLine()
        return [buffer[y * stride:y * stride + sample_width]
                for y in range(height)]

    a, b = grayscale_rows(previous), grayscale_rows(current)
    top = max(8, round(height * .13))
    bottom = height - max(8, round(height * .10))
    min_shift = max(3, round(height * .018))
    max_shift = min(round(height * .80), bottom - top - 24)
    if max_shift < min_shift:
        return 0

    # Из оценки исключаются однотонные строки, в которых нельзя найти текст,
    # а также неподвижные верхние и нижние панели приложения.
    informative = [
        y for y in range(top, bottom)
        if (max(a[y]) - min(a[y]) >= 35 or
            (y > 0 and abs(a[y][sample_width // 2] -
                           a[y - 1][sample_width // 2]) >= 2))
    ]
    if len(informative) < 6:
        return 0

    # Сначала дешёвое сопоставление хешей, затем проверка целых строк
    # у лучших кандидатов. Хеш здесь служит только для отбора.
    ah = [hash(row) for row in a]
    bh = [hash(row) for row in b]
    scores: list[tuple[float, int, int]] = []
    for shift in range(min_shift, max_shift + 1):
        eligible = [y for y in informative if top <= y - shift < bottom]
        if len(eligible) < 8:
            continue
        equal = sum(ah[y] == bh[y - shift] for y in eligible)
        if equal >= 5:
            scores.append((equal / len(eligible), equal, shift))
    if not scores:
        return _scroll_overlap_tolerant(previous, current)

    scores.sort(reverse=True)
    best_ratio, _count, best_shift = scores[0]
    if best_ratio < .70:
        log.info("scroll: надёжное совпадение строк не найдено (%.2f)",
                 best_ratio)
        return _scroll_overlap_tolerant(previous, current)

    # Реально проверяем пиксельные строки, чтобы исключить коллизии хешей.
    eligible = [y for y in informative if top <= y - best_shift < bottom]
    equal_real = sum(a[y] == b[y - best_shift] for y in eligible)
    if equal_real < 8 or equal_real / len(eligible) < .70:
        return _scroll_overlap_tolerant(previous, current)

    # Слишком похожие периодические строки (например одинаковые элементы
    # таблицы) не позволяют достоверно определить, где заканчивается слово.
    for ratio, count, candidate in scores[1:]:
        if ratio < best_ratio - .06:
            break
        if abs(candidate - best_shift) > 2 and count >= 7:
            log.info("scroll: неоднозначный сдвиг %s или %s, склейка остановлена",
                     best_shift, candidate)
            return 0
    return best_shift


def _scroll_fixed_bands(before: QImage, after: QImage) -> tuple[int, int]:
    """Оценивает неподвижные полосы сверху и снизу (например, sticky header/footer)."""
    if before.isNull() or after.isNull() or before.size() != after.size():
        return 0, 0
    width, height = before.width(), before.height()
    if width < 40 or height < 100:
        return 0, 0
    a = before.convertToFormat(QImage.Format_Grayscale8)
    b = after.convertToFormat(QImage.Format_Grayscale8)
    ba, bb = bytes(a.constBits()), bytes(b.constBits())
    sa, sb = a.bytesPerLine(), b.bytesPerLine()

    def stable(y: int) -> bool:
        ra = ba[y * sa:y * sa + width]
        rb = bb[y * sb:y * sb + width]
        # Небольшие изменения курсора/анимации не мешают распознать закреплённую строку.
        changed = sum(x != y for x, y in zip(ra, rb))
        return changed <= max(2, int(width * 0.012))

    limit = max(8, int(height * 0.24))
    top = 0
    while top < limit and stable(top):
        top += 1
    bottom = 0
    while bottom < limit and stable(height - 1 - bottom):
        bottom += 1
    minimum = max(10, int(height * 0.025))
    return (top if top >= minimum else 0,
            bottom if bottom >= minimum else 0)


def _stitch_scroll_frames(frames: list[QImage], scroll_steps: list[int],
                          fixed_bottoms: Optional[list[int]] = None) -> QImage:
    """Склеивает только новые строки, исключая повторный sticky footer."""
    if not frames:
        return QImage()
    if len(frames) - 1 != len(scroll_steps):
        raise ValueError("Количество кадров и смещений не совпадает")
    if fixed_bottoms is None:
        fixed_bottoms = [0] * len(scroll_steps)
    if len(fixed_bottoms) < len(scroll_steps):
        fixed_bottoms = list(fixed_bottoms) + [0] * (len(scroll_steps) - len(fixed_bottoms))
    elif len(fixed_bottoms) > len(scroll_steps):
        raise ValueError("Количество фиксированных полос не совпадает")
    width, height = frames[0].width(), frames[0].height()
    safe_steps = [max(0, min(height, int(offset))) for offset in scroll_steps]
    initial_fixed_bottom = max([0] + [max(0, int(value)) for value in fixed_bottoms])
    initial_fixed_bottom = min(max(0, height - 1), initial_fixed_bottom)
    initial_height = height - initial_fixed_bottom
    extra = sum(safe_steps)
    canvas = QImage(width, initial_height + extra, QImage.Format_RGB32)
    canvas.fill(QColor("white"))
    painter = QPainter(canvas)
    painter.drawImage(QRect(0, 0, width, initial_height), frames[0],
                      QRect(0, 0, width, initial_height))
    pos = initial_height
    for frame, step, fixed_bottom in zip(frames[1:], safe_steps, fixed_bottoms):
        fixed_bottom = max(0, min(height - step, int(fixed_bottom)))
        source_y = height - fixed_bottom - step
        if step:
            painter.drawImage(QRect(0, pos, width, step), frame,
                              QRect(0, source_y, width, step))
            pos += step
    painter.end()
    return canvas


def _scroll_body_unchanged(before: QImage, after: QImage) -> bool:
    """Определить, сдвинулось ли видимое содержимое после колеса мыши.

    Сравнение исключает закреплённые шапку, подвал и боковые панели.
    Небольшие изменения анимации и курсора не считаются прокруткой.
    """
    if (before.isNull() or after.isNull() or
            before.size() != after.size()):
        return False
    width, height = before.width(), before.height()
    margin_x, margin_y = round(width * .08), round(height * .15)
    rect = QRect(margin_x, margin_y, width - 2 * margin_x,
                 height - 2 * margin_y)
    if rect.width() < 30 or rect.height() < 30:
        return False

    def pixels(img: QImage) -> QImage:
        return img.copy(rect).scaled(
            140, 110, Qt.IgnoreAspectRatio, Qt.FastTransformation).convertToFormat(
                QImage.Format_Grayscale8)

    first, second = pixels(before), pixels(after)
    one, two = bytes(first.constBits()), bytes(second.constBits())
    stride_a, stride_b = first.bytesPerLine(), second.bytesPerLine()
    changed = sum(
        abs(one[y * stride_a + x] - two[y * stride_b + x]) > 18
        for y in range(110) for x in range(140))
    return changed / (140 * 110) < .008


def _scroll_stationary_content(before: QImage, after: QImage) -> bool:
    """Подтверждает неподвижность ОСНОВНОГО содержимого при локальных анимациях.

    Обычная проверка пикселей считает GIF, видео, мигающий курсор и
    динамические карточки движением страницы. Здесь сравниваются штрихи
    текста в нескольких независимых участках изображения. Фон и
    однотонные области не служат доказательством остановки.
    """
    if (before.isNull() or after.isNull() or
            before.size() != after.size() or
            before.width() < 100 or before.height() < 150):
        return False

    width, height = before.width(), before.height()
    area = QRect(round(width * .06), round(height * .11),
                 round(width * .88), round(height * .76))
    if area.width() < 90 or area.height() < 100:
        return False
    sample_w = min(300, area.width())
    sample_h = min(190, area.height())

    def sample(image: QImage) -> tuple[bytes, int]:
        scaled = image.copy(area).scaled(
            sample_w, sample_h, Qt.IgnoreAspectRatio,
            Qt.FastTransformation).convertToFormat(QImage.Format_Grayscale8)
        return bytes(scaled.constBits()), scaled.bytesPerLine()

    old, old_stride = sample(before)
    new, new_stride = sample(after)
    tile_cols, tile_rows = 5, 5
    informative_tiles = stable_tiles = 0
    central_tiles = central_stable = 0
    stable_bands: set[int] = set()

    for ty in range(tile_rows):
        y0 = ty * sample_h // tile_rows
        y1 = (ty + 1) * sample_h // tile_rows
        for tx in range(tile_cols):
            x0 = tx * sample_w // tile_cols
            x1 = (tx + 1) * sample_w // tile_cols
            edges = matches = 0
            for y in range(max(1, y0 + 1), min(sample_h - 1, y1 - 1), 2):
                arow, brow = y * old_stride, y * new_stride
                for x in range(max(1, x0 + 1), min(sample_w - 1, x1 - 1), 2):
                    a = old[arow + x]
                    horizontal = abs(old[arow + x + 1] - old[arow + x - 1])
                    vertical = abs(old[(y + 1) * old_stride + x] -
                                   old[(y - 1) * old_stride + x])
                    if max(horizontal, vertical) < 28:
                        continue
                    edges += 1
                    b = new[brow + x]
                    new_horizontal = abs(new[brow + x + 1] - new[brow + x - 1])
                    new_vertical = abs(new[(y + 1) * new_stride + x] -
                                       new[(y - 1) * new_stride + x])
                    if (abs(a - b) <= 20 and
                            abs(horizontal - new_horizontal) <= 26 and
                            abs(vertical - new_vertical) <= 26):
                        matches += 1
            if edges < 8:
                continue
            informative_tiles += 1
            if 1 <= tx <= 3:
                central_tiles += 1
            if matches / edges >= .72:
                stable_tiles += 1
                if 1 <= tx <= 3:
                    central_stable += 1
                    stable_bands.add(ty)

    if informative_tiles < 6 or central_tiles < 4:
        return False
    # On some fonts an animated card crosses one extra tile boundary.
    # Require stronger independent central-text evidence for the narrow
    # 65–66% borderline rather than accepting ambiguous movement.
    stable_ratio = stable_tiles / informative_tiles
    central_ratio = central_stable / central_tiles
    return (central_ratio >= .65 and len(stable_bands) >= 2 and
            (stable_ratio >= .66 or
             stable_ratio >= .65 and central_ratio >= .75 and len(stable_bands) >= 3))


def _scrollbar_progressed(before: Optional[tuple[int, int]],
                          after: Optional[tuple[int, int]]) -> bool:
    """Нативный ползунок полезен как индикатор движения, но не конца страницы."""
    return (before is not None and after is not None and
            before[1] == after[1] and
            0 <= before[0] < after[0] <= after[1])


def _windows_scroll_state(point: QPoint) -> Optional[tuple[int, int]]:
    """Позиция нативной вертикальной полосы Win32 (pos, maximum).

    Chromium, Qt и виртуальные списки часто рисуют собственный scrollbar:
    в таком случае Win32 не предоставляет достоверной позиции и возвращаем
    None — далее используется проверка изображения, а не придуманная позиция.
    """
    if sys.platform != "win32":
        return None
    try:
        class SCROLLINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("fMask", wintypes.UINT),
                ("nMin", ctypes.c_int),
                ("nMax", ctypes.c_int),
                ("nPage", wintypes.UINT),
                ("nPos", ctypes.c_int),
                ("nTrackPos", ctypes.c_int),
            ]

        user = ctypes.windll.user32
        user.WindowFromPoint.argtypes = (wintypes.POINT,)
        user.WindowFromPoint.restype = wintypes.HWND
        user.GetParent.argtypes = (wintypes.HWND,)
        user.GetParent.restype = wintypes.HWND
        user.GetScrollInfo.argtypes = (
            wintypes.HWND, ctypes.c_int, ctypes.POINTER(SCROLLINFO))
        user.GetScrollInfo.restype = wintypes.BOOL
        handle = user.WindowFromPoint(wintypes.POINT(point.x(), point.y()))
        visited = set()
        for _ in range(10):
            if not handle or int(handle) in visited:
                break
            visited.add(int(handle))
            info = SCROLLINFO()
            info.cbSize = ctypes.sizeof(SCROLLINFO)
            info.fMask = 0x1 | 0x2 | 0x4   # SIF_RANGE | SIF_PAGE | SIF_POS
            if user.GetScrollInfo(handle, 1, ctypes.byref(info)):
                maximum = info.nMax - max(0, info.nPage - 1)
                if info.nPage > 0 and maximum > info.nMin:
                    return info.nPos, maximum
            handle = user.GetParent(handle)
    except (OSError, ValueError, AttributeError, TypeError):
        log.debug("scroll: Win32 vertical scrollbar unavailable", exc_info=True)
    return None


def _windows_target_for_scroll(point: QPoint) -> Optional[int]:
    """Найти окно приложения под выделенной областью, а не окно скриншотера."""
    if sys.platform != "win32":
        return None
    try:
        user = ctypes.windll.user32
        user.WindowFromPoint.argtypes = (wintypes.POINT,)
        user.WindowFromPoint.restype = wintypes.HWND
        user.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        user.GetAncestor.restype = wintypes.HWND
        child = user.WindowFromPoint(wintypes.POINT(point.x(), point.y()))
        if not child:
            return None
        root = user.GetAncestor(child, 2)  # GA_ROOT
        return int(root or child)
    except (AttributeError, OSError, TypeError, ValueError):
        log.debug("scroll: target HWND is unavailable", exc_info=True)
        return None


def _windows_focus_scroll_target(hwnd: Optional[int]) -> bool:
    """Вернуть фокус выбранному окну до отправки колеса мыши.

    Если Win32 отклонит активацию, захват не считается успешным только по
    результату этого вызова: движение будет отдельно подтверждено кадрами.
    """
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user = ctypes.windll.user32
        user.SetForegroundWindow.argtypes = (wintypes.HWND,)
        user.SetForegroundWindow.restype = wintypes.BOOL
        user.GetForegroundWindow.argtypes = ()
        user.GetForegroundWindow.restype = wintypes.HWND
        user.SetForegroundWindow(wintypes.HWND(hwnd))
        active = user.GetForegroundWindow()
        return bool(active and int(active) == int(hwnd))
    except (AttributeError, OSError, TypeError, ValueError):
        log.debug("scroll: cannot focus target window", exc_info=True)
        return False


class ScrollingCapturePanel(QWidget):
    """Компактная немодальная панель; скрывается во время самого захвата."""

    finish_requested = Signal()
    continue_requested = Signal()
    speed_changed = Signal(int)

    def __init__(self, max_steps: int):
        super().__init__(None, Qt.Tool | Qt.WindowStaysOnTopHint |
                         Qt.WindowDoesNotAcceptFocus)
        self.setWindowTitle("Длинный снимок — выполнение")
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self._silent_close = False
        self.resize(365, 166)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(7)
        self.counter = QLabel(f"Прокруток: 0 из {max_steps}", self)
        self.counter.setObjectName("scroll_capture_progress")
        layout.addWidget(self.counter)
        self.status = QLabel("Подготовка первого снимка…", self)
        self.status.setWordWrap(True)
        self.status.setObjectName("scroll_capture_status")
        layout.addWidget(self.status)
        speed_row = QHBoxLayout()
        self.speed_label = QLabel("Интервал прокрутки: 900 мс", self)
        speed_row.addWidget(self.speed_label)
        self.speed_slider = QSlider(Qt.Horizontal, self)
        self.speed_slider.setRange(400, 2500)
        self.speed_slider.setSingleStep(100)
        self.speed_slider.setPageStep(200)
        self.speed_slider.setValue(900)
        self.speed_slider.setToolTip("Меньше значение — быстрее прокрутка; больше — больше времени на загрузку страницы.")
        self.speed_slider.valueChanged.connect(self._on_speed_changed)
        speed_row.addWidget(self.speed_slider, 1)
        layout.addLayout(speed_row)
        button = QPushButton("Завершить и сохранить", self)
        button.setObjectName("scroll_capture_finish")
        button.clicked.connect(self.finish_requested.emit)
        layout.addWidget(button)
        self.continue_button = QPushButton("Продолжить захват", self)
        self.continue_button.setObjectName("scroll_capture_continue")
        self.continue_button.clicked.connect(self.continue_requested.emit)
        self.continue_button.hide()
        layout.addWidget(self.continue_button)
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        if screen is not None:
            rect = screen.availableGeometry()
            self.move(rect.right() - self.width() - 24, rect.top() + 24)

    def reposition_outside(self, capture_area: QRect):
        """Установить панель в угол с минимальным пересечением области снимка."""
        screen = QGuiApplication.screenAt(capture_area.center()) or QGuiApplication.primaryScreen()
        if screen is None:
            return
        bounds = screen.availableGeometry()
        pad = 16
        positions = [
            QPoint(bounds.left() + pad, bounds.top() + pad),
            QPoint(bounds.right() - self.width() - pad, bounds.top() + pad),
            QPoint(bounds.left() + pad, bounds.bottom() - self.height() - pad),
            QPoint(bounds.right() - self.width() - pad,
                   bounds.bottom() - self.height() - pad),
        ]
        candidate = min(
            positions,
            key=lambda pos: (QRect(pos, self.size()).intersected(capture_area).width()
                             * QRect(pos, self.size()).intersected(capture_area).height()))
        self.move(candidate)

    def _on_speed_changed(self, value: int) -> None:
        self.speed_label.setText(f"Интервал прокрутки: {value} мс")
        self.speed_changed.emit(int(value))

    def set_progress(self, step: int, maximum: int):
        self.counter.setText(f"Прокруток: {step} из {maximum}")

    def set_status(self, status: str):
        self.status.setText(status)

    def show_resume(self, status: str) -> None:
        self.set_status(status)
        self.continue_button.show()
        self.show()

    def hide_resume(self) -> None:
        self.continue_button.hide()

    def close_silently(self):
        self._silent_close = True
        self.close()

    def closeEvent(self, event):
        if not self._silent_close:
            self.finish_requested.emit()
        super().closeEvent(event)


class ScrollingScreenshotJob(QObject):
    """Длинный захват с проверяемой склейкой и возможностью восстановления.

    В сомнительных случаях захват приостанавливается, а подтверждённые
    кадры сохраняются. Новые кадры не добавляются без достоверного сдвига.
    """

    completed = Signal(QImage, str)
    progress = Signal(int, int)
    status_changed = Signal(str)

    def __init__(self, area: QRect, parent=None, max_steps: int = 48):
        super().__init__(parent)
        self.area = QRect(area)
        self.max_steps = max(1, min(80, max_steps))
        self.max_output_pixels = 36_000_000
        # Исходные кадры нужны для ручной проверки швов; ограничиваем
        # суммарную память под них отдельно от итогового изображения.
        self.max_frame_pixels = 60_000_000
        self.frames: list[QImage] = []
        self.steps: list[int] = []
        self.fixed_bottoms: list[int] = []
        self._cursor = QCursor.pos()
        self._scroll_point = self.area.center()
        self._target_hwnd: Optional[int] = None
        self._finished = False
        self._paused = False
        self._pause_reason = ""
        self.finish_reason: Optional[str] = None
        self._scroll_panel: Optional[ScrollingCapturePanel] = None
        self.scroll_delay_ms = 900
        self._last_scroll_state: Optional[tuple[int, int]] = None
        self._idle_retries = 0
        self._alignment_retries = 0
        self._ever_scrolled = False
        self.max_idle_retries = 5
        self._wheel_units = 1

    def attach_panel(self, panel: ScrollingCapturePanel):
        self._scroll_panel = panel

    def set_scroll_delay(self, milliseconds: int) -> None:
        self.scroll_delay_ms = max(400, min(2500, int(milliseconds)))

    def start(self):
        if sys.platform != "win32":
            self._finish("unsupported", "Длинный снимок доступен в Windows.")
            return
        if self._scroll_panel is not None:
            self._scroll_panel.hide()
        QCursor.setPos(self._scroll_point)
        QTimer.singleShot(250, self._capture_first)

    def stop(self):
        """Завершить и сохранить только проверенную часть."""
        self._finish("manual", "Снимок завершён вручную. Сохранены подтверждённые кадры.")

    def _pause(self, reason: str, message: str) -> None:
        if self._finished:
            return
        self._paused = True
        self._pause_reason = reason
        log.warning("scroll paused: %s; confirmed=%d", reason, len(self.steps))
        self.status_changed.emit(message)
        if self._scroll_panel is not None:
            self._scroll_panel.show_resume(message)

    def resume(self) -> None:
        """Дать время после нажатия кнопки навести курсор на страницу."""
        if self._finished or not self._paused:
            return
        if self._pause_reason == "no_movement":
            if self._scroll_panel is not None:
                self._scroll_panel.hide()
            self.status_changed.emit(
                "Перемести курсор на прокручиваемую часть страницы…")
            QTimer.singleShot(1700, self._resume_at_pointer)
            return
        self._resume_at_pointer()

    def _resume_at_pointer(self) -> None:
        if self._finished or not self._paused:
            return
        point = QCursor.pos()
        if self.area.contains(point):
            self._scroll_point = point
        self._target_hwnd = _windows_target_for_scroll(self._scroll_point)
        reason = self._pause_reason
        self._pause_reason = ""
        self._paused = False
        self._idle_retries = 0
        self._alignment_retries = 0
        if self._scroll_panel is not None:
            self._scroll_panel.hide_resume()
        if reason == "alignment":
            # Возможна поздняя загрузка контента: сперва повторим кадр
            # без нового колеса, чтобы не пропустить участок страницы.
            QTimer.singleShot(550, self._capture_next)
        else:
            self._advance()

    def _capture_first(self):
        if self._finished or self._paused:
            return
        try:
            first = grab_region_highdpi(self.area)
            if first.isNull() or first.height() < 70:
                self._finish("error", "Не удалось снять область для прокрутки.")
                return
            if first.width() * first.height() > self.max_output_pixels:
                self._finish("limit", "Выбранная область слишком велика для снимка.")
                return
            self.frames.append(first)
            self._target_hwnd = _windows_target_for_scroll(self._scroll_point)
            log.info("scroll: target=%s; area=%s", self._target_hwnd,
                     self.area.getRect())
            self.progress.emit(0, self.max_steps)
            self._advance()
        except Exception:
            log.exception("scroll: first frame failed")
            self._finish("error", "Ошибка захвата первого кадра.")

    def _advance(self):
        if self._finished or self._paused:
            return
        if len(self.steps) >= self.max_steps:
            self._finish("limit", f"Достигнут предел {self.max_steps} прокруток.")
            return
        QCursor.setPos(self._scroll_point)
        self._last_scroll_state = _windows_scroll_state(self._scroll_point)
        self.status_changed.emit("Прокрутка и проверка совмещения кадров…")
        if self._scroll_panel is not None:
            self._scroll_panel.hide()
        QTimer.singleShot(110, self._send_scroll)

    def _send_scroll(self):
        if self._finished or self._paused:
            return
        QCursor.setPos(self._scroll_point)
        if self._target_hwnd is None:
            self._target_hwnd = _windows_target_for_scroll(self._scroll_point)
        focused = _windows_focus_scroll_target(self._target_hwnd)
        log.info("scroll: wheel target=%s focused=%s notches=%d",
                 self._target_hwnd, focused, self._wheel_units)
        try:
            amount = -120 * self._wheel_units
            ctypes.windll.user32.mouse_event(
                0x0800, 0, 0, amount & 0xFFFFFFFF, 0)
        except (OSError, AttributeError):
            self._finish("error", "Windows не разрешила прокрутку окна.")
            return
        QTimer.singleShot(230, self._show_scroll_panel)
        QTimer.singleShot(self.scroll_delay_ms, self._capture_next)

    def _show_scroll_panel(self):
        if not self._finished and not self._paused and self._scroll_panel is not None:
            self._scroll_panel.show()

    def _capture_next(self):
        if self._finished or self._paused:
            return
        if self._scroll_panel is not None:
            self._scroll_panel.hide()
        QTimer.singleShot(90, self._take_next_frame)

    def _handle_still_frame(self) -> None:
        """Несколько подтверждённых неподвижных кадров означают конец страницы."""
        self._alignment_retries = 0
        self._idle_retries += 1
        if self._idle_retries < self.max_idle_retries:
            self.status_changed.emit(
                f"Проверяем конец страницы: "
                f"{self._idle_retries + 1} из {self.max_idle_retries}…")
            self._advance()
            return
        if self._ever_scrolled:
            self._finish("end", "Достигнут конец прокручиваемой области: "
                         "содержимое остаётся на месте, хотя отдельные "
                         "элементы могут обновляться.")
        else:
            self._pause("no_movement",
                        "Прокрутка не обнаружена. Нажми «Продолжить захват», "
                        "затем наведи курсор на прокручиваемую часть "
                        "страницы. Можно сохранить первый экран.")

    def _take_next_frame(self):
        if self._finished or self._paused:
            return
        try:
            frame = grab_region_highdpi(self.area)
            if frame.isNull() or not self.frames or frame.size() != self.frames[0].size():
                self._finish("error", "Размер области изменился во время прокрутки.")
                return

            native_progress = _scrollbar_progressed(
                self._last_scroll_state, _windows_scroll_state(self._scroll_point))
            if (not native_progress and
                    _scroll_body_unchanged(self.frames[-1], frame)):
                self._handle_still_frame()
                return

            offset = _scroll_overlap(self.frames[-1], frame)
            if offset <= 0:
                # На страницах с анимацией старый пиксельный критерий
                # видел «движение», хотя все текстовые блоки оставались
                # на месте. При достоверном статичном тексте продолжаем
                # проверять конец, а не требуем ручной коррекции шва.
                if (not native_progress and
                        _scroll_stationary_content(self.frames[-1], frame)):
                    self._handle_still_frame()
                    return
                self._idle_retries = 0
                self._alignment_retries += 1
                if self._alignment_retries < 3:
                    self.status_changed.emit(
                        "Страница изменилась. Ожидаем стабилизацию текста "
                        "для точного совмещения кадров…")
                    QTimer.singleShot(550, self._capture_next)
                    return
                self._pause("alignment",
                            "Кадры не удаётся совместить без искажения текста. "
                            "Дождись завершения загрузки и нажми «Продолжить захват» "
                            "или «Завершить и сохранить».")
                return
            self._alignment_retries = 0
            self._idle_retries = 0

            next_height = self.frames[0].height() + sum(self.steps) + offset
            safe_height = min(40000, self.max_output_pixels //
                              max(1, self.frames[0].width()))
            if next_height > safe_height:
                self._finish("limit", "Достигнут безопасный предел высоты "
                             "изображения. Сохранены подтверждённые кадры.")
                return
            if ((len(self.frames) + 1) * frame.width() * frame.height()
                    > self.max_frame_pixels):
                self._finish("limit", "Достигнут безопасный предел памяти "
                             "для кадров. Сохранены подтверждённые кадры.")
                return

            _fixed_top, fixed_bottom = _scroll_fixed_bands(self.frames[-1], frame)
            self.frames.append(frame)
            self.steps.append(offset)
            self.fixed_bottoms.append(fixed_bottom)
            self._ever_scrolled = True
            self.progress.emit(len(self.steps), self.max_steps)
            log.info("scroll: shift=%d, frames=%d, height=%d",
                     offset, len(self.frames), next_height)

            # Подбираем размер шага. Маленькие прокрутки ускоряются,
            # большие — замедляются, чтобы сохранить перекрытие кадров.
            if len(self.steps) >= 2 and offset < frame.height() * .20:
                self._wheel_units = min(3, self._wheel_units + 1)
            elif offset > frame.height() * .55:
                self._wheel_units = max(1, self._wheel_units - 1)
            self._advance()
        except Exception:
            log.exception("scroll: capture or stitching failed")
            self._finish("error", "Ошибка при обработке длинного снимка.")

    def _finish(self, reason: str, message: str):
        if self._finished:
            return
        self._finished = True
        self._paused = False
        self.finish_reason = reason
        if self._scroll_panel is not None:
            self._scroll_panel.hide()
        QCursor.setPos(self._cursor)
        try:
            combined = _stitch_scroll_frames(self.frames, self.steps,
                                             self.fixed_bottoms)
        except Exception:
            log.exception("scroll: frame assembly failed")
            combined = QImage()
            message = "Не удалось объединить кадры."
            self.finish_reason = "error"
        log.info("scroll finished: reason=%s frames=%s size=%sx%s",
                 self.finish_reason, len(self.frames),
                 combined.width(), combined.height())
        self.completed.emit(combined, message)


class ScrollingReviewDialog(QDialog):
    """Предпросмотр длинного снимка с ручной коррекцией каждого шва."""

    def __init__(self, frames: list[QImage], steps: list[int],
                 fixed_bottoms: Optional[list[int]] = None,
                 message: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle("Проверка длинного скриншота")
        self.resize(900, 700)
        self.frames = [frame.copy() for frame in frames]
        self.steps = [int(value) for value in steps]
        self.fixed_bottoms = list(fixed_bottoms or [0] * len(self.steps))
        if len(self.fixed_bottoms) != len(self.steps):
            self.fixed_bottoms = [0] * len(self.steps)
        self._applied_delta = 0
        layout = QVBoxLayout(self)
        self.message_label = QLabel(message or "Проверьте результат. При необходимости скорректируйте смещение между кадрами.", self)
        self.message_label.setWordWrap(True)
        layout.addWidget(self.message_label)
        self.frame_strip = QListWidget(self)
        self.frame_strip.setViewMode(QListWidget.IconMode)
        self.frame_strip.setFlow(QListWidget.LeftToRight)
        self.frame_strip.setMovement(QListWidget.Static)
        self.frame_strip.setMaximumHeight(112)
        self.frame_strip.setIconSize(QSize(112, 72))
        self.frame_strip.setGridSize(QSize(132, 96))
        self.frame_strip.setSelectionMode(QAbstractItemView.SingleSelection)
        for index, frame in enumerate(self.frames):
            thumbnail = frame.scaled(QSize(112, 72), Qt.KeepAspectRatio,
                                     Qt.SmoothTransformation)
            item = QListWidgetItem(QIcon(QPixmap.fromImage(thumbnail)),
                                   f"Кадр {index + 1}")
            item.setData(Qt.UserRole, index)
            self.frame_strip.addItem(item)
        self.frame_strip.itemClicked.connect(self._select_frame)
        if self.frame_strip.count():
            self.frame_strip.setCurrentRow(0)
        layout.addWidget(self.frame_strip)
        self.preview_scroll = QScrollArea(self)
        self.preview_scroll.setMinimumSize(600, 400)
        self.preview_scroll.setWidgetResizable(False)
        self.preview_scroll.setStyleSheet("background:#202124;border:1px solid #555;border-radius:6px;")
        self.preview = QLabel(self.preview_scroll)
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview_scroll.setWidget(self.preview)
        layout.addWidget(self.preview_scroll, 1)
        controls = QHBoxLayout()
        controls.addWidget(QLabel("Шов:", self))
        self.seam_combo = QComboBox(self)
        for index, step in enumerate(self.steps):
            self.seam_combo.addItem(f"Кадр {index + 1} → {index + 2}: {step} px", index)
        self.seam_combo.currentIndexChanged.connect(self._select_seam)
        controls.addWidget(self.seam_combo, 1)
        self.delta_spin_enabled = bool(self.steps)
        controls.addWidget(QLabel("Коррекция, px:", self))
        self.delta_spin = QSpinBox(self)
        self.delta_spin.setRange(-240, 240)
        self.delta_spin.setSuffix(" px")
        self.delta_spin.setEnabled(self.delta_spin_enabled)
        self.delta_spin.valueChanged.connect(self._change_delta)
        controls.addWidget(self.delta_spin)
        layout.addLayout(controls)
        zoom_row = QHBoxLayout()
        zoom_row.addWidget(QLabel("Просмотр:", self))
        self.zoom_combo = QComboBox(self)
        self.zoom_combo.addItem("Весь снимок", "fit")
        self.zoom_combo.addItem("Текущий шов — 100%", "seam")
        self.zoom_combo.setToolTip(
            "Показывает исходные пиксели вокруг выбранного шва без уменьшения.")
        self.zoom_combo.currentIndexChanged.connect(
            lambda _value: self._render_preview())
        zoom_row.addWidget(self.zoom_combo)
        zoom_row.addStretch(1)
        layout.addLayout(zoom_row)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_btn = QPushButton("Отмена", self)
        self.cancel_btn.clicked.connect(self.reject)
        self.accept_btn = QPushButton("Использовать снимок", self)
        self.accept_btn.setDefault(True)
        self.accept_btn.clicked.connect(self.accept)
        buttons.addWidget(self.cancel_btn)
        buttons.addWidget(self.accept_btn)
        layout.addLayout(buttons)
        self._render_preview()

    def _select_frame(self, item: QListWidgetItem) -> None:
        if not self.steps:
            return
        frame_index = int(item.data(Qt.UserRole) or 0)
        seam_index = min(max(0, frame_index - 1), len(self.steps) - 1)
        self.seam_combo.setCurrentIndex(seam_index)

    def _select_seam(self, _index: int) -> None:
        self._applied_delta = 0
        blocked = self.delta_spin.blockSignals(True)
        self.delta_spin.setValue(0)
        self.delta_spin.blockSignals(blocked)
        self._render_preview()

    def _change_delta(self, value: int) -> None:
        index = self.seam_combo.currentData()
        if index is None or not 0 <= int(index) < len(self.steps):
            return
        difference = int(value) - self._applied_delta
        self.steps[int(index)] = max(1, min(self.frames[0].height(),
                                            self.steps[int(index)] + difference))
        self._applied_delta = int(value)
        self.seam_combo.setItemText(int(index),
                                    f"Кадр {int(index) + 1} → {int(index) + 2}: {self.steps[int(index)]} px")
        self._render_preview()

    def _render_preview(self) -> None:
        image = _stitch_scroll_frames(self.frames, self.steps, self.fixed_bottoms)
        if image.isNull():
            self.preview.setText("Предпросмотр недоступен")
            return
        if self.zoom_combo.currentData() == "seam" and self.steps:
            index = self.seam_combo.currentData()
            index = int(index) if index is not None else 0
            first_height = self.frames[0].height() - max(
                [0] + [max(0, int(value)) for value in self.fixed_bottoms])
            seam_y = first_height + sum(self.steps[:index + 1])
            start = max(0, seam_y - 240)
            strip_height = min(480, image.height() - start)
            preview = image.copy(0, start, image.width(), strip_height)
        else:
            size = self.preview_scroll.viewport().size()
            if size.width() < 100 or size.height() < 100:
                size = QSize(800, 500)
            preview = image.scaled(size - QSize(16, 16), Qt.KeepAspectRatio,
                                   Qt.SmoothTransformation)
        pixmap = QPixmap.fromImage(preview)
        self.preview.setPixmap(pixmap)
        self.preview.resize(pixmap.size())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._render_preview()

    def result_image(self) -> QImage:
        return _stitch_scroll_frames(self.frames, self.steps, self.fixed_bottoms)


class ScreenshotQuickActionsDialog(QDialog):
    """Необязательная небольшая панель после захвата без открытия редактора."""

    def __init__(self, image: QImage, launcher: "Launcher",
                 history_path: Optional[Path] = None):
        super().__init__(None)
        self.image = image.copy()
        self.launcher = launcher
        self.history_path = history_path
        self.setWindowTitle("Снимок готов — быстрые действия")
        self.setWindowIcon(_load_app_icon())
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.resize(440, 310)
        layout = QVBoxLayout(self)
        title = QLabel("Снимок скопирован в буфер обмена", self)
        title.setWordWrap(True)
        layout.addWidget(title)
        preview = QLabel(self)
        preview.setAlignment(Qt.AlignCenter)
        preview.setMinimumHeight(150)
        thumb = QPixmap.fromImage(self.image).scaled(
            QSize(410, 175), Qt.KeepAspectRatio, Qt.SmoothTransformation)
        preview.setPixmap(thumb)
        layout.addWidget(preview)
        buttons = QHBoxLayout()
        for label, handler in (
            ("Копировать", self.copy_image),
            ("Сохранить", self.save_image),
            ("Редактор", self.edit_image),
            ("В историю", self.to_history),
        ):
            button = QPushButton(label, self)
            button.clicked.connect(handler)
            buttons.addWidget(button)
        layout.addLayout(buttons)

    def copy_image(self) -> None:
        if isinstance(self.launcher, Launcher):
            self.launcher._set_clipboard_image(
                self.image, suppress_history=self.history_path is not None)
        else:
            QApplication.clipboard().setImage(self.image, QClipboard.Clipboard)
        self.close()

    def save_image(self) -> None:
        directory = QStandardPaths.writableLocation(QStandardPaths.PicturesLocation)
        suggested = str(Path(directory or str(Path.home())) /
                        ("Screenshot_" + time.strftime("%Y%m%d_%H%M%S") + ".png"))
        filename, _ = QFileDialog.getSaveFileName(
            self, "Сохранить снимок", suggested, "PNG (*.png)")
        if not filename:
            return
        if not save_image_atomically(self.image, Path(filename), "PNG"):
            QMessageBox.warning(self, "Ошибка", "Не удалось сохранить снимок.")
            return
        self.close()

    def edit_image(self) -> None:
        self.launcher._open_editor_image(self.image)
        self.close()

    def to_history(self) -> None:
        if self.history_path is None or not self.history_path.is_file():
            self.history_path = archive_screenshot(self.image)
        if self.history_path is None:
            QMessageBox.warning(self, "Ошибка", "Не удалось добавить снимок в историю.")
            return
        self.launcher.open_history()
        self.close()


class ScreenshotHistoryListWidget(QListWidget):
    """Сетка снимков с заголовками групп на всю ширину области просмотра."""

    HEADER_ROLE = Qt.UserRole + 1
    KIND_ROLE = Qt.UserRole + 2
    KIND_LABEL_ROLE = Qt.UserRole + 3

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.update_header_sizes()

    def update_header_sizes(self) -> None:
        width = max(200, self.viewport().width() - 16)
        for index in range(self.count()):
            item = self.item(index)
            if item.data(self.HEADER_ROLE) is True:
                item.setSizeHint(QSize(width, 34))


class ScreenshotHistoryCardWidget(QWidget):
    """Карточка истории с миниатюрой, временем и компактной меткой типа."""

    KIND_LABELS = {
        "shot": "Снимок",
        "quick": "Быстрый захват",
        "scroll": "Длинный скриншот",
        "window": "Окно",
    }
    KIND_STYLES = {
        "shot": (
            "QLabel { background: #3b3b3b; color: #e5e7eb; "
            "border: 1px solid #555555; border-radius: 8px; "
            "padding: 2px 8px; font-size: 10px; font-weight: 600; }"),
        "quick": (
            "QLabel { background: #45246b; color: #e9d5ff; "
            "border: 1px solid #8b5cf6; border-radius: 8px; "
            "padding: 2px 8px; font-size: 10px; font-weight: 600; }"),
        "scroll": (
            "QLabel { background: #173b59; color: #bfdbfe; "
            "border: 1px solid #3b82f6; border-radius: 8px; "
            "padding: 2px 8px; font-size: 10px; font-weight: 600; }"),
        "window": (
            "QLabel { background: #174a3a; color: #bbf7d0; "
            "border: 1px solid #22c55e; border-radius: 8px; "
            "padding: 2px 8px; font-size: 10px; font-weight: 600; }"),
    }

    def __init__(self, preview: QImage, capture_time: str,
                 kind_label: str, kind_style: str, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setFixedSize(190, 154)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(3, 3, 3, 3)
        layout.setSpacing(3)

        preview_label = QLabel(self)
        preview_label.setFixedSize(152, 100)
        preview_label.setAlignment(Qt.AlignCenter)
        preview_label.setPixmap(QPixmap.fromImage(preview))
        preview_label.setStyleSheet("background: transparent;")
        layout.addWidget(preview_label, 0, Qt.AlignHCenter)

        time_label = QLabel(capture_time, self)
        time_label.setAlignment(Qt.AlignCenter)
        time_label.setStyleSheet("background: transparent; font-size: 11px;")
        layout.addWidget(time_label)

        self.badge_label = QLabel(kind_label, self)
        self.badge_label.setAlignment(Qt.AlignCenter)
        self.badge_label.setStyleSheet(kind_style)
        layout.addWidget(self.badge_label, 0, Qt.AlignHCenter)


class ScreenshotHistoryDialog(QDialog):
    """Поиск и управление историей снимков, тегами, избранным и OCR-индексом."""

    def __init__(self, launcher: "Launcher"):
        super().__init__(None)
        self.launcher = launcher
        self.setWindowTitle("История скриншотов")
        self.setWindowIcon(_load_app_icon())
        self.resize(1040, 680)
        layout = QVBoxLayout(self)
        description = QLabel(
            "Поиск выполняется по имени, тегам, категории и распознанному тексту. "
            "Для поиска по содержимому сначала запустите OCR для снимка.", self)
        description.setWordWrap(True)
        layout.addWidget(description)
        filters = QHBoxLayout()
        self.search_input = QLineEdit(self)
        self.search_input.setPlaceholderText("Поиск по имени, OCR-тексту и тегам…")
        self.search_input.textChanged.connect(self.refresh)
        filters.addWidget(self.search_input, 1)
        self.type_filter = QComboBox(self)
        self.type_filter.addItem("Все типы", "all")
        self.type_filter.addItem("Обычные снимки", "shot")
        self.type_filter.addItem("Быстрые захваты", "quick")
        self.type_filter.addItem("Длинные снимки", "scroll")
        self.type_filter.addItem("Снимки окон", "window")
        self.type_filter.currentIndexChanged.connect(self.refresh)
        filters.addWidget(self.type_filter)
        self.category_filter = QComboBox(self)
        self.category_filter.addItem("Все категории", "")
        self.category_filter.currentIndexChanged.connect(self.refresh)
        filters.addWidget(self.category_filter)
        self.group_filter = QComboBox(self)
        self.group_filter.addItem("Группировать по дате", "date")
        self.group_filter.addItem("Группировать по проекту", "project")
        self.group_filter.currentIndexChanged.connect(self.refresh)
        filters.addWidget(self.group_filter)
        self.favorites_only = QCheckBox("Избранное", self)
        self.favorites_only.toggled.connect(self.refresh)
        filters.addWidget(self.favorites_only)
        self.refresh_btn = QPushButton("Обновить", self)
        self.refresh_btn.clicked.connect(self.refresh)
        filters.addWidget(self.refresh_btn)
        layout.addLayout(filters)
        self.items = ScreenshotHistoryListWidget(self)
        self.items.setViewMode(QListWidget.IconMode)
        self.items.setResizeMode(QListWidget.Adjust)
        self.items.setMovement(QListWidget.Static)
        self.items.setSelectionMode(QAbstractItemView.SingleSelection)
        self.items.setIconSize(QSize(152, 100))
        # Размер каждой карточки задаётся отдельно: заголовки занимают
        # всю ширину, а миниатюры располагаются компактной сеткой.
        self.items.setGridSize(QSize())
        self.items.setSpacing(14)
        self.items.itemDoubleClicked.connect(lambda _item: self.open_selected())
        layout.addWidget(self.items, 1)
        actions = QHBoxLayout()
        for title, handler in (
            ("Добавить из буфера", self.import_clipboard),
            ("Открыть в редакторе", self.open_selected),
            ("Копировать", self.copy_selected),
            ("Избранное", self.toggle_favorite),
            ("Теги", self.edit_tags),
            ("Категория", self.edit_category),
            ("Проект", self.edit_project),
            ("Распознать текст", self.recognize_selected),
            ("Удалить", self.delete_selected),
            ("Открыть папку", self.open_folder),
        ):
            button = QPushButton(title, self)
            button.clicked.connect(handler)
            actions.addWidget(button)
        layout.addLayout(actions)
        self.refresh()

    def refresh(self, *_args) -> None:
        selected = self._selected_path()
        self.items.clear()
        records = []
        query = self.search_input.text().strip().casefold()
        kind_filter = self.type_filter.currentData()
        category_filter = self.category_filter.currentData()
        for path in screenshot_history_files(limit=5000):
            metadata = load_history_metadata(path)
            if kind_filter != "all" and metadata["kind"] != kind_filter:
                continue
            if category_filter and metadata["category"] != category_filter:
                continue
            if self.favorites_only.isChecked() and not metadata["favorite"]:
                continue
            searchable = " ".join((path.stem, metadata["ocr_text"],
                                   metadata["category"], metadata["project"],
                                   " ".join(metadata["tags"]))).casefold()
            if query and query not in searchable:
                continue
            try:
                modified = path.stat().st_mtime
            except OSError:
                continue
            group = (metadata["project"] or "Без проекта"
                     if self.group_filter.currentData() == "project"
                     else time.strftime("%d.%m.%Y", time.localtime(modified)))
            records.append((path, metadata, modified, group))
        categories = sorted({meta["category"] for _path, meta, _mtime, _group in records
                             if meta["category"]})
        current_category = self.category_filter.currentData()
        blocked = self.category_filter.blockSignals(True)
        self.category_filter.clear()
        self.category_filter.addItem("Все категории", "")
        for category in categories:
            self.category_filter.addItem(category, category)
        index = self.category_filter.findData(current_category)
        self.category_filter.setCurrentIndex(max(0, index))
        self.category_filter.blockSignals(blocked)
        grouped = {}
        for record in records:
            grouped.setdefault(record[3], []).append(record)
        groups = sorted(grouped, key=lambda key: max(x[2] for x in grouped[key]),
                        reverse=True)
        first_item = None
        for group in groups:
            header = QListWidgetItem(group)
            header.setData(ScreenshotHistoryListWidget.HEADER_ROLE, True)
            header.setFlags(Qt.NoItemFlags)
            header.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            header_font = header.font()
            header_font.setBold(True)
            header.setFont(header_font)
            header.setForeground(self.palette().highlight().color())
            header.setBackground(self.palette().alternateBase())
            header.setSizeHint(QSize(
                max(200, self.items.viewport().width() - 16), 34))
            self.items.addItem(header)
            for path, metadata, _modified, _group in sorted(
                    grouped[group], key=lambda x: (x[2], x[0].name), reverse=True):
                reader = QImageReader(str(path))
                source_size = reader.size()
                if source_size.isValid():
                    source_size.scale(QSize(152, 100), Qt.KeepAspectRatio)
                    reader.setScaledSize(source_size)
                preview = reader.read()
                if preview.isNull():
                    continue
                prefix = "★ " if metadata["favorite"] else ""
                timestamp = re.search(
                    r"_(\d{8})_(\d{6})(?:_|$)", path.stem)
                if timestamp:
                    stamp = timestamp.group(2)
                    capture_time = f"{stamp[:2]}:{stamp[2:4]}:{stamp[4:6]}"
                else:
                    capture_time = time.strftime(
                        "%H:%M:%S", time.localtime(_modified))
                kind = metadata["kind"]
                kind_label = ScreenshotHistoryCardWidget.KIND_LABELS.get(
                    kind, ScreenshotHistoryCardWidget.KIND_LABELS["shot"])
                entry = QListWidgetItem(prefix + capture_time)
                entry.setSizeHint(QSize(190, 154))
                entry.setToolTip(
                    f"{path.name}\nТип: {kind_label}\n"
                    f"Категория: {metadata['category'] or '—'}\n"
                    f"Проект: {metadata['project'] or '—'}\n"
                    f"Теги: {', '.join(metadata['tags']) or '—'}\n"
                    f"OCR: {'есть' if metadata['ocr_text'] else 'не индексирован'}")
                entry.setData(Qt.UserRole, str(path))
                entry.setData(ScreenshotHistoryListWidget.KIND_ROLE, kind)
                entry.setData(ScreenshotHistoryListWidget.KIND_LABEL_ROLE, kind_label)
                self.items.addItem(entry)
                card = ScreenshotHistoryCardWidget(
                    preview, capture_time, kind_label,
                    ScreenshotHistoryCardWidget.KIND_STYLES.get(
                        kind, ScreenshotHistoryCardWidget.KIND_STYLES["shot"]))
                self.items.setItemWidget(entry, card)
                if first_item is None or (selected is not None and path == selected):
                    first_item = entry
        self.items.update_header_sizes()
        if first_item is not None:
            self.items.setCurrentItem(first_item)

    def import_clipboard(self) -> None:
        """Добавить текущее изображение буфера; Win+V сначала выбирает его."""
        image = _npcore_current_clipboard_image()
        if image.isNull():
            QMessageBox.information(
                self, "История скриншотов",
                "В текущем буфере обмена нет изображения. "
                "Открой Win+V, выбери нужную миниатюру и повтори действие.")
            return
        saved = self.launcher._archive_capture(image, "shot")
        if saved is None:
            QMessageBox.warning(
                self, "История скриншотов",
                "Не удалось добавить изображение из буфера обмена.")
            return
        self.refresh()
        QMessageBox.information(
            self, "История скриншотов",
            "Изображение добавлено в историю.")

    def _selected_path(self) -> Optional[Path]:
        item = self.items.currentItem()
        if item is None:
            return None
        value = item.data(Qt.UserRole)
        if not isinstance(value, str) or not value:
            return None
        path = Path(value)
        try:
            if (path.is_symlink() or
                    path.parent.resolve() != SCREENSHOT_HISTORY_DIR.resolve() or
                    not path.is_file() or path.suffix.lower() != ".png"):
                return None
        except OSError:
            return None
        return path

    def open_selected(self) -> None:
        path = self._selected_path()
        if path is None:
            return
        image = QImage(str(path))
        if image.isNull():
            QMessageBox.warning(self, "История", "Не удалось открыть снимок.")
            return
        self.launcher._open_editor_image(image)

    def copy_selected(self) -> None:
        path = self._selected_path()
        if path is None:
            return
        image = QImage(str(path))
        if image.isNull():
            QMessageBox.warning(self, "История", "Не удалось прочитать снимок.")
            return
        if isinstance(self.launcher, Launcher):
            self.launcher._set_clipboard_image(image, suppress_history=True)
        else:
            QApplication.clipboard().setImage(image, QClipboard.Clipboard)

    def toggle_favorite(self) -> None:
        path = self._selected_path()
        if path is None:
            return
        metadata = load_history_metadata(path)
        update_history_metadata(path, favorite=not metadata["favorite"])
        self.refresh()

    def edit_tags(self) -> None:
        path = self._selected_path()
        if path is None:
            return
        metadata = load_history_metadata(path)
        value, ok = QInputDialog.getText(
            self, "Теги", "Введите теги через запятую:",
            text=", ".join(metadata["tags"]))
        if ok:
            tags = list(dict.fromkeys(x.strip() for x in value.split(",") if x.strip()))
            update_history_metadata(path, tags=tags)
            self.refresh()

    def edit_category(self) -> None:
        path = self._selected_path()
        if path is None:
            return
        metadata = load_history_metadata(path)
        value, ok = QInputDialog.getText(
            self, "Категория", "Категория снимка:", text=metadata["category"])
        if ok:
            update_history_metadata(path, category=value.strip())
            self.refresh()

    def edit_project(self) -> None:
        path = self._selected_path()
        if path is None:
            return
        metadata = load_history_metadata(path)
        value, ok = QInputDialog.getText(
            self, "Проект", "Название проекта:", text=metadata["project"])
        if ok:
            update_history_metadata(path, project=value.strip())
            self.refresh()

    def recognize_selected(self) -> None:
        path = self._selected_path()
        if path is None:
            return
        image = QImage(str(path))
        if image.isNull():
            QMessageBox.warning(self, "История", "Не удалось прочитать снимок.")
            return
        start_ocr(image, self.launcher, history_path=path)

    def delete_selected(self) -> None:
        path = self._selected_path()
        if path is None:
            return
        if _question_ru(
                self, "Удалить снимок",
                "Удалить этот файл из истории без возможности восстановления?\n"
                + path.name,
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No) != QMessageBox.Yes:
            return
        try:
            path.unlink()
            metadata_path = path.with_suffix(".json")
            if metadata_path.is_file() and not metadata_path.is_symlink():
                metadata_path.unlink()
        except OSError:
            log.exception("Не удалось удалить снимок из истории: %s", path)
            QMessageBox.warning(self, "Ошибка", "Не удалось удалить снимок.")
            return
        self.refresh()

    def open_folder(self) -> None:
        SCREENSHOT_HISTORY_DIR.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(SCREENSHOT_HISTORY_DIR.resolve())))


class Launcher(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("NPCore Скриншоты")
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            window_width = min(720, max(420, round(available.width() * 0.85)))
            window_height = min(820, max(560, round(available.height() * 0.82)))
        else:
            window_width, window_height = 680, 760
        self.resize(window_width, window_height)
        self._capture_preferences = load_capture_preferences()
        scroll_area = QScrollArea(self)
        scroll_area.setObjectName("launcher_scroll_area")
        scroll_area.setWidgetResizable(True)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        w = QWidget()
        w.setObjectName("launcher_scroll_content")
        v = QVBoxLayout(w)
        # Компактная компоновка: кнопки остаются удобными для мыши,
        # сокращается только пустое пространство между секциями.
        v.setContentsMargins(14, 8, 14, 8)
        v.setSpacing(6)
        scroll_area.setWidget(w)
        self.setCentralWidget(scroll_area)

        header = QLabel(
            "<div style='font-size:20px;font-weight:700'>NP Screenshot</div>"
            "<div style='color:#89919c;margin-top:1px'>Захват экрана, запись, OCR и инструменты изображений</div>",
            self)
        header.setWordWrap(True)
        v.addWidget(header)

        def action_button(title, callback, primary=False):
            button = QPushButton(title, self)
            button.setMinimumHeight(38)
            button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            button.setCursor(Qt.PointingHandCursor)
            button.clicked.connect(callback)
            if primary:
                button.setObjectName("screenshot_primary_action")
            return button

        def group_box(title, actions):
            group = QGroupBox(title, w)
            grid = QGridLayout(group)
            grid.setContentsMargins(8, 8, 8, 6)
            grid.setHorizontalSpacing(6)
            grid.setVerticalSpacing(3)
            for index, (label, callback, primary) in enumerate(actions):
                grid.addWidget(action_button(label, callback, primary),
                               index // 2, index % 2)
            return group

        v.addWidget(group_box("Захват", [
            ("Скриншот области", self.make_shot, True),
            ("Снимок отдельного окна", self.make_window_shot, False),
            ("Длинный снимок", self.start_scrolling_capture, False),
            ("Распознать текст", self.make_ocr, False),
        ]))
        # Быстрые действия сгруппированы ПО РЕЗУЛЬТАТУ: буфер слева,
        # файл справа. Действия с редактором — отдельная строка ниже.
        quick_group = QGroupBox("Быстрый захват", w)
        quick_group.setObjectName("np_quick_capture_group")
        quick_grid = QGridLayout(quick_group)
        quick_grid.setContentsMargins(8, 8, 8, 6)
        quick_grid.setHorizontalSpacing(6)
        quick_grid.setVerticalSpacing(2)
        quick_grid.setColumnStretch(0, 1)
        quick_grid.setColumnStretch(1, 1)

        def quick_heading(label: QLabel, *, separate_section=False) -> None:
            """Заголовок группы действий: явно отличается от кнопки."""
            font = label.font()
            font.setWeight(QFont.DemiBold)
            font.setPointSize(max(11, font.pointSize() + 1))
            label.setFont(font)
            label.setMinimumHeight(24)
            label.setAlignment(Qt.AlignCenter)
            if separate_section:
                label.setContentsMargins(0, 3, 0, 0)

        no_editor_title = QLabel("Без редактора", quick_group)
        no_editor_title.setObjectName("np_quick_no_editor_header")
        quick_heading(no_editor_title)
        quick_grid.addWidget(no_editor_title, 0, 0, 1, 2)

        clipboard_title = QLabel("В буфер обмена", quick_group)
        clipboard_title.setObjectName("np_quick_clipboard_header")
        quick_heading(clipboard_title)
        quick_grid.addWidget(clipboard_title, 1, 0)

        file_title = QLabel("В файл PNG", quick_group)
        file_title.setObjectName("np_quick_file_header")
        quick_heading(file_title)
        quick_grid.addWidget(file_title, 1, 1)

        for row, (label, actions) in enumerate((
            ("Выбрать область", (
                ("copy", lambda: self.quick_new_area("copy")),
                ("save", lambda: self.quick_new_area("save")),
            )),
            ("Повторить область", (
                ("copy", lambda: self.quick_repeat("copy")),
                ("save", lambda: self.quick_repeat("save")),
            )),
        ), start=2):
            for column, (destination, callback) in enumerate(actions):
                button = action_button(label, callback)
                button.setObjectName(
                    f"np_quick_{'new' if row == 2 else 'repeat'}_{destination}")
                button.setToolTip(
                    f"{label} и " +
                    ("скопировать снимок" if destination == "copy"
                     else "сохранить PNG без диалога"))
                quick_grid.addWidget(button, row, column)

        editor_title = QLabel("В редактор", quick_group)
        editor_title.setObjectName("np_quick_editor_header")
        quick_heading(editor_title, separate_section=True)
        quick_grid.addWidget(editor_title, 4, 0, 1, 2)
        for column, (label, callback, name) in enumerate((
            ("Выбрать область", lambda: self.quick_new_area("edit"),
             "np_quick_new_edit"),
            ("Повторить область", lambda: self.quick_repeat("edit"),
             "np_quick_repeat_edit"),
        )):
            button = action_button(label, callback)
            button.setObjectName(name)
            button.setToolTip("Открыть снимок в редакторе")
            quick_grid.addWidget(button, 5, column)
        v.addWidget(quick_group)
        self.quick_region_label = QLabel(self)
        self.quick_region_label.setObjectName("np_quick_region_status")
        self.quick_region_label.setStyleSheet(
            "color: palette(placeholder-text); padding: 0 4px;")
        self._update_quick_region_label()
        v.addWidget(self.quick_region_label)

        v.addWidget(group_box("Запись экрана", [
            ("Запись экрана", self.start_recording, True),
            ("Запись отдельного окна", self.start_window_recording, False),
        ]))
        v.addWidget(group_box("Изображения и проекты", [
            ("Открыть изображение…", self._open_image, False),
            ("Открыть проект…", self._open_project, False),
            ("Закрепить изображение из буфера", self.pin_clipboard_image, False),
            ("Сравнить изображения", self.compare_two_files, False),
        ]))
        v.addWidget(group_box("Библиотека и подключение", [
            ("История скриншотов", self.open_history, False),
            ("Подключение к NPCore", self.open_npcore_connection, False),
        ]))

        self.npcore_status_label = QLabel(self)
        self.npcore_status_label.setWordWrap(True)
        self.npcore_status_label.setStyleSheet("color: palette(placeholder-text); padding: 2px 4px;")
        self._refresh_npcore_status()
        npc_status_row = QHBoxLayout()
        npc_status_row.setSpacing(5)
        npc_status_row.addWidget(self.npcore_status_label, 1)
        self.npcore_upload_clipboard_btn = QToolButton(self)
        self.npcore_upload_clipboard_btn.setText("Из буфера → NPCore")
        self.npcore_upload_clipboard_btn.setObjectName(
            "np_upload_clipboard_npcore")
        self.npcore_upload_clipboard_btn.setMinimumHeight(28)
        self.npcore_upload_clipboard_btn.setCursor(Qt.PointingHandCursor)
        self.npcore_upload_clipboard_btn.clicked.connect(
            self.upload_clipboard_npcore)
        npc_status_row.addWidget(self.npcore_upload_clipboard_btn)
        self.npcore_screenshots_btn = QToolButton(self)
        self.npcore_screenshots_btn.setText("Мои снимки")
        self.npcore_screenshots_btn.setObjectName("np_npcore_screenshots")
        self.npcore_screenshots_btn.setMinimumHeight(28)
        self.npcore_screenshots_btn.setCursor(Qt.PointingHandCursor)
        self.npcore_screenshots_btn.clicked.connect(self.open_npcore_screenshots)
        npc_status_row.addWidget(self.npcore_screenshots_btn)
        v.addLayout(npc_status_row)

        self.edit_after_capture_check = QCheckBox("Открывать редактор после снимка")
        self.edit_after_capture_check.setChecked(
            self._capture_preferences["edit_after_capture"])
        self.edit_after_capture_check.setToolTip(
            "При отключении снимок копируется в буфер обмена без открытия редактора.")
        self.edit_after_capture_check.toggled.connect(
            lambda enabled: self._set_capture_preference("edit_after_capture", enabled))
        v.addWidget(self.edit_after_capture_check)

        # Управление историей доступно и в главном окне, а не только в трее.
        self.history_enabled_check = QCheckBox("Автоматически сохранять изображения в историю")
        self.history_enabled_check.setObjectName("np_history_enabled_toggle")
        self.history_enabled_check.setChecked(
            self._capture_preferences["history_enabled"])
        self.history_enabled_check.setToolTip(
            "Сохраняет снимки NP Screenshot и изображения, скопированные "
            "из других приложений (например, через Win+Shift+S). "
            "Для уже сохранённого элемента Win+V выбери его и нажми "
            "«Добавить из буфера» в истории.")
        self.history_enabled_check.toggled.connect(
            lambda enabled: self._set_capture_preference("history_enabled", enabled))
        v.addWidget(self.history_enabled_check)

        info = QLabel(
            "Горячие клавиши: PrintScreen — выбор действия и объекта; "
            "Shift+PrintScreen — OCR в буфер обмена. "
            "Ctrl+Shift+F11 — повторить область в буфер, "
            "Ctrl+Shift+F12 — сохранить, "
            "Ctrl+Shift+F10 — открыть в редакторе (при доступности сочетаний). "
            "Инструменты: перо, маркер, стрелка, текст, блюр, пиксели, выноска и линейка. "
            "В редакторе: Ctrl+S — сохранить, Ctrl+C — копировать, PrintScreen — новый снимок.",
            self)
        info.setWordWrap(True)
        info.setObjectName("launcher_shortcut_details")
        info.setStyleSheet("color: palette(placeholder-text); padding: 2px 4px;")
        info.setHidden(True)
        self.shortcut_details = info
        self.help_toggle = QToolButton(self)
        self.help_toggle.setObjectName("launcher_help_toggle")
        self.help_toggle.setText("Горячие клавиши и инструменты ▸")
        self.help_toggle.setCheckable(True)
        self.help_toggle.setChecked(False)
        self.help_toggle.setCursor(Qt.PointingHandCursor)
        self.help_toggle.setToolTip("Показать или скрыть подробную памятку по горячим клавишам")
        self.help_toggle.toggled.connect(
            lambda checked: (
                info.setVisible(checked),
                self.help_toggle.setText(
                    "Горячие клавиши и инструменты ▾" if checked else
                    "Горячие клавиши и инструменты ▸")))
        v.addWidget(self.help_toggle)
        v.addWidget(info)
        v.addStretch(1)
        self.setStyleSheet(self.styleSheet() + """
            QGroupBox {
                border: 1px solid palette(mid);
                border-radius: 10px;
                margin-top: 8px;
                padding-top: 3px;
                font-weight: 600;
            }
            /* Названия основных разделов: тонкий акцент, заметно слабее
               плашек операций. Не увеличиваем занимаемую высоту. */
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 12px;
                color: #a9b9ce;
                background-color: rgba(57, 123, 210, 20);
                border-left: 2px solid #6384b2;
                border-radius: 3px;
                padding: 0 6px;
                font-weight: 600;
            }
            /* Заголовки назначения в быстром захвате — не кнопки.
               Цвет, плотность и вертикальный акцент отделяют их от действий. */
            QLabel#np_quick_no_editor_header,
            QLabel#np_quick_clipboard_header,
            QLabel#np_quick_file_header,
            QLabel#np_quick_editor_header {
                color: palette(highlight);
                background-color: rgba(57, 123, 210, 34);
                border: 1px solid rgba(57, 123, 210, 90);
                border-left: 3px solid #397bd2;
                border-radius: 6px;
                padding: 3px 8px;
                font-weight: 700;
            }
            QToolButton#launcher_help_toggle {
                color: palette(mid);
                background-color: transparent;
                border: none;
                padding: 2px 4px;
                text-align: left;
            }
            QToolButton#launcher_help_toggle:hover {
                color: palette(window-text);
            }
            QToolButton#np_upload_clipboard_npcore,
            QToolButton#np_npcore_screenshots {
                color: palette(window-text);
                border: 1px solid palette(mid);
                border-radius: 5px;
                padding: 3px 6px;
                background-color: transparent;
            }
            QToolButton#np_upload_clipboard_npcore:hover,
            QToolButton#np_npcore_screenshots:hover {
                background-color: rgba(57, 123, 210, 48);
                border-color: #397bd2;
            }
            /* Команды в лаунчере нейтральны до наведения указателя. */
            QGroupBox QPushButton {
                color: palette(window-text);
                background-color: transparent;
                border: 1px solid transparent;
                border-radius: 7px;
                padding: 4px 8px;
            }
            QGroupBox QPushButton:hover {
                background-color: rgba(57, 123, 210, 48);
                border-color: #397bd2;
            }
            QGroupBox QPushButton:pressed {
                background-color: rgba(57, 123, 210, 92);
                border-color: #397bd2;
            }
            QGroupBox QPushButton:disabled {
                color: palette(mid);
                background-color: transparent;
                border-color: transparent;
            }
            QPushButton#screenshot_primary_action {
                font-weight: 600;
            }
        """)
        _setup_logging()
        self._quick_capture_pending = False
        # Последний реально созданный снимок остаётся доступным в рамках
        # текущего сеанса, даже если OCR заменил буфер обмена текстом.
        self._last_captured_image = QImage()
        self._scroll_job: Optional[ScrollingScreenshotJob] = None
        self._scroll_panel: Optional[ScrollingCapturePanel] = None
        self._editors: List[EditorWindow] = []
        self._quick_panel: Optional[ScreenshotQuickActionsDialog] = None
        self._history_dialog: Optional[ScreenshotHistoryDialog] = None
        self._real_quit = False
        self._skip_clipboard_history_digest = None
        self._clipboard_history_last_digest = ""
        self._clipboard_history_last_at = 0.0
        self._clipboard_history_timer = QTimer(self)
        self._clipboard_history_timer.setSingleShot(True)
        self._clipboard_history_timer.setInterval(180)
        self._clipboard_history_timer.timeout.connect(
            self._archive_clipboard_image)
        QApplication.clipboard().dataChanged.connect(
            self._on_clipboard_data_changed)
        self._delayed_capture_timer = QTimer(self)
        self._delayed_capture_timer.setSingleShot(True)
        self._delayed_capture_timer.timeout.connect(self._finish_delayed_capture)
        self._init_tray()
        self._install_global_hotkey()
        act_f8 = QAction(self)
        act_f8.setShortcut("Print")
        act_f8.triggered.connect(self.make_shot)
        self.addAction(act_f8)
        center_on_screen(self)

    def _refresh_npcore_status(self) -> None:
        if hasattr(self, "npcore_status_label"):
            link = _npcore_load_link()
            self.npcore_status_label.setText(
                "NPCore подключён · " + link[0] if link else
                "NPCore не подключён · ИИ-перевод доступен после подключения")

    def _choose_npcore_source(self) -> QImage:
        """Предлагаем явный источник вместо догадки по истории Win+V."""
        prompt = QMessageBox(self)
        prompt.setWindowTitle("Изображение для NPCore")
        prompt.setIcon(QMessageBox.Information)
        prompt.setText("В текущем буфере обмена нет изображения.")
        prompt.setInformativeText(
            "Win+V показывает историю, а не обязательно текущий буфер. "
            "Выбери нужную миниатюру в Win+V и повтори отправку "
            "либо воспользуйся одним из вариантов ниже. "
            "Последний снимок хранится до редактирования и может "
            "содержать личные данные. Для отправки изменённого снимка "
            "используй кнопку «В NPCore» в редакторе.")
        last_button = None
        if not self._last_captured_image.isNull():
            last_button = prompt.addButton(
                "Последний исходный снимок", QMessageBox.ActionRole)
        file_button = prompt.addButton(
            "Выбрать изображение…", QMessageBox.ActionRole)
        prompt.addButton("Отмена", QMessageBox.RejectRole)
        prompt.exec()
        chosen = prompt.clickedButton()
        if last_button is not None and chosen is last_button:
            return self._last_captured_image.copy()
        if chosen is file_button:
            filename, _filter = QFileDialog.getOpenFileName(
                self, "Изображение для NPCore", "",
                "Изображения (*.png *.jpg *.jpeg *.bmp *.webp)")
            if not filename:
                return QImage()
            image = QImage(filename)
            if image.isNull():
                QMessageBox.warning(
                    self, "NPCore", "Не удалось открыть изображение.")
            return image
        return QImage()

    def _show_npcore_upload(self, image: QImage) -> None:
        if image.isNull():
            return
        # Запрос загрузки отправляется только после второго явного
        # подтверждения «Отправить» в NPCoreUploadDialog.
        dialog = NPCoreUploadDialog(image, self)
        dialog.exec()

    def upload_clipboard_npcore(self) -> None:
        """Явная отправка, автоматической фоновой синхронизации нет."""
        if _npcore_load_link() is None:
            self.open_npcore_connection()
            if _npcore_load_link() is None:
                return
        image = _npcore_current_clipboard_image()
        if image.isNull():
            image = self._choose_npcore_source()
        self._show_npcore_upload(image)

    def open_npcore_screenshots(self) -> None:
        if _npcore_load_link() is None:
            self.open_npcore_connection()
            if _npcore_load_link() is None:
                return
        dialog = NPCoreScreenshotsDialog(self)
        dialog.exec()

    def open_npcore_connection(self) -> None:
        dialog = NPCoreConnectionDialog(self)
        dialog.exec()
        self._refresh_npcore_status()

    def showEvent(self, e):
        super().showEvent(e)
        if not getattr(self, "_centered_once", False):
            QTimer.singleShot(0, lambda: center_on_screen(self))
            self._centered_once = True

    def _add_editor(self, ed: EditorWindow) -> None:
        ed.setAttribute(Qt.WA_DeleteOnClose, True)
        self._editors.append(ed)
        ed.destroyed.connect(lambda _obj=None, ed=ed: self._on_editor_destroyed(ed))
        self._update_tray_menu()

    def _on_editor_destroyed(self, ed: EditorWindow) -> None:
        self._editors = [w for w in self._editors if w is not ed]
        self._update_tray_menu()

    def pin_clipboard_image(self) -> None:
        """Закрепить ранее скопированный снимок; обычный PrintScreen не меняется."""
        img = QApplication.clipboard().image(QClipboard.Clipboard)
        if pin_screenshot(img) is None:
            QMessageBox.information(self, "Закрепление",
                                    "В буфере обмена нет изображения.")

    def compare_two_files(self) -> None:
        """Последовательно выбрать два изображения и открыть триптих с отличиями."""
        extensions = "Изображения (*.png *.jpg *.jpeg *.bmp *.webp)"
        first, _ = QFileDialog.getOpenFileName(
            self, "Сравнение: выбери снимок «До»", "", extensions)
        if not first:
            return
        second, _ = QFileDialog.getOpenFileName(
            self, "Сравнение: выбери снимок «После»", "", extensions)
        if not second:
            return
        before, after = QImage(first), QImage(second)
        if before.isNull() or after.isNull():
            QMessageBox.warning(self, "Сравнение",
                                "Не удалось прочитать выбранные изображения.")
            return
        try:
            result, pct = compare_screenshot_images(before, after)
        except (ValueError, RuntimeError, MemoryError) as exc:
            QMessageBox.warning(self, "Сравнение", str(exc))
            return
        self._open_editor_image(result)
        log.info("screenshot comparison: changed pixels=%s%%", pct)

    def start_scrolling_capture(self) -> None:
        """Выделить прокручиваемый контент и запустить автоматическую склейку."""
        if _capture_in_progress or self._scroll_job is not None:
            return
        if sys.platform != "win32":
            QMessageBox.information(self, "Длинный снимок",
                                    "Автоматическая прокрутка доступна в Windows.")
            return
        self.hide()
        QTimer.singleShot(200, self._begin_scrolling_selection)

    def _begin_scrolling_selection(self) -> None:
        global _capture_in_progress
        if _capture_in_progress or self._scroll_job is not None:
            return
        _capture_in_progress = True
        overlay = None
        try:
            overlay = SelectionOverlay(
                frozen=False, switchable=False, mode=SelectionOverlay.MODE_SHOT)
            rect = _run_selection(overlay)
            if rect is None or rect.width() < 80 or rect.height() < 90:
                _capture_in_progress = False
                return
            job = ScrollingScreenshotJob(rect, self)
            self._scroll_job = job
            panel = ScrollingCapturePanel(job.max_steps)
            panel.reposition_outside(rect)
            self._scroll_panel = panel
            job.attach_panel(panel)
            panel.finish_requested.connect(job.stop)
            panel.continue_requested.connect(job.resume)
            job.progress.connect(panel.set_progress)
            job.status_changed.connect(panel.set_status)
            panel.speed_changed.connect(job.set_scroll_delay)
            job.completed.connect(self._on_scrolling_finished)
            job.start()
        except Exception:
            _capture_in_progress = False
            self._scroll_job = None
            if self._scroll_panel is not None:
                self._scroll_panel.close_silently()
                self._scroll_panel = None
            log.exception("Не удалось начать длинный снимок")
            QMessageBox.warning(self, "Длинный снимок",
                                "Не удалось начать захват с прокруткой.")
        finally:
            if overlay is not None:
                overlay.dispose()

    def _on_scrolling_finished(self, image: QImage, message: str) -> None:
        global _capture_in_progress
        _capture_in_progress = False
        job = self._scroll_job
        self._scroll_job = None
        panel = self._scroll_panel
        self._scroll_panel = None
        if panel is not None:
            panel.close_silently()
        if job is not None:
            job.deleteLater()
        # Даже если прокрутка не успела начаться, сохраняем уже снятый первый экран.
        # При подтверждённых смещениях результат получает тип «длинный снимок».
        confirmed_steps = len(job.steps) if job is not None else 0
        has_captured_frames = job is not None and bool(job.frames)
        if not image.isNull() and has_captured_frames:
            review_message = message
            if confirmed_steps == 0:
                review_message = (message + "\nПервый экран сохранён как обычный снимок.").strip()
                message = review_message
            if confirmed_steps > 0 and len(job.frames) == len(job.steps) + 1:
                review = ScrollingReviewDialog(
                    job.frames, job.steps, job.fixed_bottoms, review_message, self)
                if review.exec() == QDialog.Accepted:
                    image = review.result_image()
                else:
                    image = QImage()
            if not image.isNull():
                self._handle_captured_image(
                    image, capture_kind="scroll" if confirmed_steps > 0 else "shot")
        elif confirmed_steps == 0:
            message = (
                (message + " ") if message else ""
            ) + "Длинный снимок не создан: страница не была прокручена."
        if message:
            log.info("Длинный снимок: %s", message)
            if hasattr(self, "tray"):
                self.tray.showMessage("Длинный снимок", message,
                                      QSystemTrayIcon.Information, 4000)

    def _open_editor_image(self, image: QImage) -> None:
        editor = EditorWindow(image.copy())
        editor.show()
        editor.activateWindow()
        self._add_editor(editor)

    def open_history(self) -> None:
        dialog = self._history_dialog
        if dialog is None:
            dialog = ScreenshotHistoryDialog(self)
            self._history_dialog = dialog
        else:
            dialog.refresh()
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _set_capture_preference(self, name: str, enabled: bool) -> None:
        if name not in ("quick_actions", "history_enabled", "edit_after_capture"):
            return
        self._capture_preferences.update(load_capture_preferences())
        previous = self._capture_preferences.copy()
        self._capture_preferences[name] = bool(enabled)
        saved = save_capture_preferences(self._capture_preferences)
        if not saved:
            self._capture_preferences = previous
        action = getattr(self, "act_tray_" + name, None)
        if action is not None:
            blocked = action.blockSignals(True)
            try:
                action.setChecked(self._capture_preferences[name])
            finally:
                action.blockSignals(blocked)
        if name in ("edit_after_capture", "history_enabled"):
            checkbox = (self.edit_after_capture_check
                        if name == "edit_after_capture"
                        else self.history_enabled_check)
            blocked = checkbox.blockSignals(True)
            try:
                checkbox.setChecked(self._capture_preferences[name])
            finally:
                checkbox.blockSignals(blocked)
        if name == "history_enabled" and not self._capture_preferences[name]:
            self._clipboard_history_timer.stop()
            self._skip_clipboard_history_digest = None
        if not saved:
            QMessageBox.warning(self, "Настройки", "Не удалось сохранить настройки скриншотера.")

    def _init_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(_load_app_icon(), self)
        self.tray.setToolTip("NPCore Скриншоты")
        m = QMenu(self)
        self.act_tray_shot = m.addAction("Сделать скриншот", self.make_shot)
        self.act_tray_window = m.addAction("Снимок отдельного окна", self.make_window_shot)
        quick_menu = m.addMenu("Быстрый захват")
        for label, callback in (
                ("Выделить область → в буфер", lambda: self.quick_new_area("copy")),
                ("Выделить область → в файл", lambda: self.quick_new_area("save")),
                ("Выделить область → в редактор", lambda: self.quick_new_area("edit")),
                ("Повторить область → в буфер", lambda: self.quick_repeat("copy")),
                ("Повторить область → в файл", lambda: self.quick_repeat("save")),
                ("Повторить область → в редактор", lambda: self.quick_repeat("edit"))):
            quick_menu.addAction(label, callback)
        self.act_tray_project = m.addAction("Открыть редактируемый проект", self._open_project)
        self.act_tray_history = m.addAction("История скриншотов", self.open_history)
        m.addAction("Длинный снимок с прокруткой", self.start_scrolling_capture)
        m.addAction("Закрепить изображение из буфера", self.pin_clipboard_image)
        m.addAction("Сравнить два изображения", self.compare_two_files)
        self.act_tray_edit_after_capture = m.addAction("Открывать редактор после снимка")
        self.act_tray_edit_after_capture.setCheckable(True)
        self.act_tray_edit_after_capture.setChecked(
            self._capture_preferences["edit_after_capture"])
        self.act_tray_edit_after_capture.toggled.connect(
            lambda enabled: self._set_capture_preference("edit_after_capture", enabled))
        self.act_tray_quick_actions = m.addAction("Быстрые действия после снимка")
        self.act_tray_quick_actions.setCheckable(True)
        self.act_tray_quick_actions.setChecked(self._capture_preferences["quick_actions"])
        self.act_tray_quick_actions.toggled.connect(
            lambda enabled: self._set_capture_preference("quick_actions", enabled))
        self.act_tray_history_enabled = m.addAction("Автоматически сохранять снимки в историю")
        self.act_tray_history_enabled.setCheckable(True)
        self.act_tray_history_enabled.setChecked(self._capture_preferences["history_enabled"])
        self.act_tray_history_enabled.toggled.connect(
            lambda enabled: self._set_capture_preference("history_enabled", enabled))
        delayed_menu = m.addMenu("Снимок с задержкой")
        for seconds in (3, 5, 10):
            delayed_menu.addAction(
                f"Через {seconds} секунд",
                lambda checked=False, s=seconds: self.capture_delayed(s),
            )
        self.act_tray_cancel_delayed = m.addAction(
            "Отменить отложенный снимок", self.cancel_delayed_capture)
        self.act_tray_cancel_delayed.setVisible(False)
        self.act_tray_rec = m.addAction("Запись экрана", self.start_recording)
        self.act_tray_window_rec = m.addAction(
            "Запись отдельного окна", self.start_window_recording)
        self.act_tray_ocr = m.addAction("Распознать текст", self.make_ocr)
        self.act_tray_stop = m.addAction("⏹ Остановить запись", self._stop_recording)
        self.act_tray_stop.setVisible(False)
        self.act_tray_editors = m.addAction("Показать все редакторы", self._show_all_editors)
        self.act_tray_launcher = m.addAction("Окно «Скриншоты»", self._show_launcher)
        m.addAction("Открыть лог", self._open_log)
        m.addSeparator()
        self.act_tray_exit = m.addAction("Выход", self._quit_from_tray)
        self.tray.setContextMenu(m)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()
        self._update_tray_menu()

    def _update_tray_menu(self):
        has_any = bool(self._editors)
        if hasattr(self, "act_tray_editors"):
            self.act_tray_editors.setEnabled(has_any)

    def _on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            if self._editors:
                self._show_all_editors()
            else:
                self._show_launcher()

    def _show_all_editors(self):
        if not self._editors:
            return
        for ed in self._editors:
            ed.show()
        self._editors[-1].activateWindow()

    def _open_log(self):
        for h in logging.getLogger().handlers:
            h.flush()
        if LOG_PATH.exists():
            QProcess.startDetached("explorer", ["/select,", str(LOG_PATH)])
        else:
            QMessageBox.information(self, "Лог", f"Файла ещё нет:\n{LOG_PATH}")

    def _show_launcher(self):
        self.showNormal()
        self.activateWindow()

    def capture_delayed(self, seconds: int) -> None:
        """Отложенный захват полезен для открытых меню, хинтов и всплывающих окон."""
        if seconds not in (3, 5, 10):
            raise ValueError("Поддерживается задержка 3, 5 или 10 секунд")
        if _capture_in_progress:
            return
        self.hide()
        self._delayed_capture_timer.start(seconds * 1000)
        if hasattr(self, "act_tray_cancel_delayed"):
            self.act_tray_cancel_delayed.setVisible(True)
        if hasattr(self, "tray"):
            self.tray.showMessage(
                "Скриншот с задержкой",
                f"Выделение области начнётся через {seconds} с. "
                "Отмена — через меню значка в трее.",
                QSystemTrayIcon.Information, 2200,
            )

    def cancel_delayed_capture(self) -> None:
        self._delayed_capture_timer.stop()
        if hasattr(self, "act_tray_cancel_delayed"):
            self.act_tray_cancel_delayed.setVisible(False)

    def _finish_delayed_capture(self) -> None:
        if hasattr(self, "act_tray_cancel_delayed"):
            self.act_tray_cancel_delayed.setVisible(False)
        self._capture(SelectionOverlay.MODE_SHOT)

    def hotkey_capture(self, mode: str = SelectionOverlay.MODE_SHOT):
        """PrintScreen: сразу выделение области (режим можно сменить на запись/текст)."""
        if self._quick_capture_pending or _capture_in_progress:
            return
        # Из обработчика нативного события запускать вложенный цикл нельзя —
        # уходим через таймер. Если лаунчер на экране, сначала прячем его.
        delay = 200 if self.isVisible() else 0
        log.info("capture: hotkey -> hotkey_capture (delay=%s)", delay)
        self.hide()
        QTimer.singleShot(delay, lambda: self._capture(mode))

    def make_ocr(self):
        self.hide()
        QTimer.singleShot(200, lambda: self._capture(SelectionOverlay.MODE_OCR))

    def _quit_from_tray(self):
        app = QApplication.instance()
        hotkey = getattr(self, "_hotkey", None)
        if hotkey is not None:
            hotkey.unregister()
            app.removeNativeEventFilter(hotkey)
        if hasattr(app, "_global_hotkey_filter"):
            setattr(app, "_global_hotkey_filter", None)
        self.cancel_delayed_capture()
        self._real_quit = True
        QApplication.instance().quit()

    def start_recording(self):
        if not ffmpeg_path():
            QMessageBox.warning(None, "ffmpeg не найден",
                                "Для записи экрана нужен ffmpeg.exe в папке Data "
                                "рядом с программой (или в PATH).")
            return
        self.hide()
        QTimer.singleShot(200, lambda: self._capture(SelectionOverlay.MODE_RECORD))

    def start_window_recording(self):
        if not sys.platform.startswith("win"):
            QMessageBox.information(
                self, "Запись окна", "Запись отдельного окна доступна в Windows.")
            return
        if not ffmpeg_path():
            QMessageBox.warning(
                self, "ffmpeg не найден",
                "Для записи окна нужен ffmpeg.exe в папке Data или в PATH.")
            return
        self.hide()
        QTimer.singleShot(200, lambda: self._capture(SelectionOverlay.MODE_RECORD_WINDOW))

    def set_recording_active(self, active: bool, hud=None):
        self._rec_hud = hud if active else None
        if hasattr(self, "act_tray_stop"):
            self.act_tray_stop.setVisible(bool(active))
        if active and hasattr(self, "tray"):
            self.tray.showMessage(
                "Идёт запись видео",
                "Останови кнопкой ■ Стоп на панели или пунктом «⏹ Остановить запись» в меню трея.",
                QSystemTrayIcon.Information, 4000,
            )

    def _stop_recording(self):
        hud = getattr(self, "_rec_hud", None)
        if hud is not None:
            hud._on_stop()

    def _update_quick_region_label(self) -> None:
        if not hasattr(self, "quick_region_label"):
            return
        stored = load_quick_region().get("last_region")
        if stored is None:
            text = "Последняя область: ещё не выбрана"
        elif self._last_valid_quick_region() is None:
            text = "Последняя область: изменились мониторы — выбери область заново"
        else:
            width, height = stored[2], stored[3]
            text = f"Последняя область: {width} × {height} (можно повторять без выделения)"
        self.quick_region_label.setText(text)

    def _last_valid_quick_region(self) -> Optional[QRect]:
        preferences = load_quick_region()
        values = _quick_region_data(preferences.get("last_region"))
        if values is None:
            return None
        if preferences.get("last_screens") != _quick_screen_layout():
            return None
        if not _quick_region_is_visible(values):
            return None
        return QRect(*values)

    def remember_last_region(self, rect: QRect) -> bool:
        """Помнит только удачный снимок выбранной пользователем области."""
        values = _quick_region_data(rect)
        screens = _quick_screen_layout()
        if values is None or not _quick_region_is_visible(values, screens):
            return False
        if not save_quick_region(QRect(*values), screens):
            log.warning("quick capture: не удалось запомнить область")
            return False
        self._update_quick_region_label()
        return True

    def _quick_notify(self, text: str, *, error: bool = False) -> None:
        log.warning("quick capture: %s", text) if error else log.info(
            "quick capture: %s", text)
        tray = getattr(self, "tray", None)
        if tray is not None and tray.isVisible():
            tray.showMessage("NP Screenshot", text,
                             QSystemTrayIcon.Warning if error else
                             QSystemTrayIcon.Information, 3500)

    def _on_clipboard_data_changed(self) -> None:
        """Отложенно проверяем буфер после внешнего копирования изображения."""
        if (self._real_quit or
                not self._capture_preferences.get("history_enabled", False)):
            return
        self._clipboard_history_timer.start()

    def _archive_clipboard_image(self) -> None:
        """Сохраняет изображения из текущего буфера, включая внешние захваты Windows."""
        skip_digest = self._skip_clipboard_history_digest
        self._skip_clipboard_history_digest = None
        if (self._real_quit or
                not self._capture_preferences.get("history_enabled", False)):
            return
        image = _npcore_current_clipboard_image()
        if image.isNull():
            return
        digest = _screenshot_image_digest(image)
        if digest and digest == skip_digest:
            return
        now = time.monotonic()
        if (digest and digest == self._clipboard_history_last_digest and
                now - self._clipboard_history_last_at < 1.5):
            return
        saved = self._archive_capture(image, "shot")
        if saved is not None:
            self._clipboard_history_last_digest = digest
            self._clipboard_history_last_at = now

    def _set_clipboard_image(self, image: QImage, *,
                             suppress_history: bool = False) -> None:
        """Копирует изображение, не создавая повторную запись для снимка из истории."""
        if suppress_history:
            self._skip_clipboard_history_digest = _screenshot_image_digest(image)
        QApplication.clipboard().setImage(image, QClipboard.Clipboard)

    def _archive_capture(self, image: QImage, kind: str) -> Optional[Path]:
        """Запись в историю с сообщением об ошибке и обновлением открытого списка."""
        saved = archive_screenshot(image, kind=kind)
        if saved is None:
            log.error("Снимок создан, но не удалось сохранить его в историю")
            self._quick_notify("Снимок не удалось сохранить в историю.", error=True)
        elif self._history_dialog is not None and self._history_dialog.isVisible():
            self._history_dialog.refresh()
        return saved

    def _quick_finish_image(self, image: QImage, action: str) -> None:
        if image.isNull():
            self._quick_notify("Не удалось получить снимок выбранной области.",
                               error=True)
            return
        self._last_captured_image = image.copy()
        history_enabled = self._capture_preferences.get("history_enabled", False)
        if history_enabled:
            self._archive_capture(image, "quick")
        if action == "copy":
            self._set_clipboard_image(image, suppress_history=history_enabled)
            self._quick_notify("Снимок скопирован в буфер обмена.")
        elif action == "edit":
            self._set_clipboard_image(image, suppress_history=history_enabled)
            self._open_editor_image(image)
        elif action == "save":
            directory = Path(
                QStandardPaths.writableLocation(QStandardPaths.PicturesLocation)
                or str(Path.home())) / "NP Screenshot"
            try:
                directory.mkdir(parents=True, exist_ok=True)
            except OSError:
                self._quick_notify("Не удалось создать папку для снимков.",
                                   error=True)
                return
            filename = ("Screenshot_" + time.strftime("%Y%m%d_%H%M%S") +
                        "_" + uuid.uuid4().hex[:8] + ".png")
            path = directory / filename
            if save_image_atomically(image, path, "PNG"):
                self._quick_notify(f"Снимок сохранён: {path}")
            else:
                self._quick_notify("Не удалось записать снимок на диск.",
                                   error=True)

    def quick_new_area(self, action: str = "copy") -> None:
        """Выбрать новую область, сразу указав результат захвата."""
        global _capture_in_progress
        if action not in ("copy", "save", "edit"):
            raise ValueError("Некорректное действие быстрого захвата")
        if _capture_in_progress or self._quick_capture_pending:
            return
        self._quick_capture_pending = True
        self.hide()
        QTimer.singleShot(220, lambda: self._quick_select_area(action))

    def _quick_select_area(self, action: str) -> None:
        global _capture_in_progress
        if _capture_in_progress:
            self._quick_capture_pending = False
            return
        _capture_in_progress = True
        try:
            image = capture_region_interactive(
                on_selected=self.remember_last_region)
        except Exception:
            log.exception("quick capture: выбор области завершился ошибкой")
            self._quick_notify("Ошибка выбора области", error=True)
            return
        finally:
            _capture_in_progress = False
            self._quick_capture_pending = False
            self.hide()
        if image is not None:
            self._quick_finish_image(image, action)

    def quick_repeat(self, action: str = "copy") -> None:
        """Повторно снять прежний прямоугольник без выделения мышью."""
        if action not in ("copy", "save", "edit"):
            raise ValueError("Некорректное действие быстрого захвата")
        if _capture_in_progress or self._quick_capture_pending:
            return
        region = self._last_valid_quick_region()
        if region is None:
            QMessageBox.information(
                self, "Быстрый захват",
                "Сначала выбери область кнопкой «Область → в буфер». "
                "При смене мониторов область необходимо выбрать заново.")
            self._update_quick_region_label()
            return
        self._quick_capture_pending = True
        self.hide()
        QTimer.singleShot(
            220, lambda: self._quick_repeat_now(region, action))

    def _quick_repeat_now(self, region: QRect, action: str) -> None:
        try:
            # Повторная проверка важна, если монитор отключили за время таймера.
            if self._last_valid_quick_region() != region:
                self._quick_notify("Конфигурация мониторов изменилась. "
                                   "Выбери область заново.", error=True)
                return
            image = grab_region_highdpi(region)
            self._quick_finish_image(image, action)
        except Exception:
            log.exception("quick capture: повторное получение области")
            self._quick_notify("Не удалось повторить захват.", error=True)
        finally:
            self._quick_capture_pending = False

    def make_shot(self):
        self.hide()
        QTimer.singleShot(200, lambda: self._capture(SelectionOverlay.MODE_SHOT))

    def make_window_shot(self):
        if not sys.platform.startswith("win"):
            QMessageBox.information(self, "Захват окна", "Захват отдельного окна доступен в Windows.")
            return
        self.hide()
        QTimer.singleShot(200, lambda: self._capture(SelectionOverlay.MODE_WINDOW))

    def _handle_captured_image(self, img: QImage, capture_kind: str = "shot") -> None:
        """Буфер, история и действия для всех способов создания снимка."""
        if img.isNull():
            return
        self._last_captured_image = img.copy()
        history_enabled = self._capture_preferences.get("history_enabled", False)
        saved = None
        if history_enabled:
            saved = self._archive_capture(img, capture_kind)
        self._set_clipboard_image(img, suppress_history=history_enabled)
        if self._capture_preferences.get("quick_actions", False):
            panel = ScreenshotQuickActionsDialog(img, self, history_path=saved)
            self._quick_panel = panel
            panel.destroyed.connect(lambda _object=None: setattr(self, "_quick_panel", None))
            panel.show()
            panel.activateWindow()
        elif self._capture_preferences.get("edit_after_capture", True):
            self._open_editor_image(img)

    def _capture(self, initial_mode: str) -> None:
        if self._quick_capture_pending:
            return
        log.info("capture: _capture start mode=%s", initial_mode)
        img = run_capture_flow(initial_mode, self)
        log.info("capture: result %s", None if img is None else f"{img.width()}x{img.height()}")
        if img is not None:
            capture_kind = ("window" if initial_mode == SelectionOverlay.MODE_WINDOW
                            else "shot")
            self._handle_captured_image(img, capture_kind=capture_kind)
        self.hide()

    def _open_project(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Открыть редактируемый проект", "",
            "Проект NP_Screenshot (*.npshot)")
        if not path:
            return
        try:
            editor = EditorWindow.from_project(Path(path))
        except Exception as exc:
            log.exception("Не удалось открыть проект: %s", path)
            QMessageBox.warning(self, "Ошибка проекта", str(exc))
            return
        editor.show()
        editor.activateWindow()
        self._add_editor(editor)

    def _open_image(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Открыть изображение",
            "",
            "Изображения (*.png *.jpg *.jpeg *.bmp *.webp)",
        )
        if not path:
            return
        img = QImage(path)
        if img.isNull():
            QMessageBox.warning(self, "Ошибка", "Не удалось открыть файл.")
            return
        ed = EditorWindow(img)
        ed.show()
        ed.activateWindow()
        self._add_editor(ed)

    def closeEvent(self, e):
        if (
            getattr(self, "_real_quit", False)
            or not QSystemTrayIcon.isSystemTrayAvailable()
        ):
            return super().closeEvent(e)

        e.ignore()
        self.hide()

    def _install_global_hotkey(self):
        if not sys.platform.startswith("win"):
            return
        self._hotkey = _WinHotkey(
            QApplication.instance(), self.hotkey_capture,
            lambda: self.hotkey_capture(SelectionOverlay.MODE_OCR),
            quick_copy_callback=lambda: self.quick_repeat("copy"),
            quick_save_callback=lambda: self.quick_repeat("save"),
            quick_edit_callback=lambda: self.quick_repeat("edit"),
        )
        log = logging.getLogger(__name__)
        for line in self._hotkey.report:
            log.info("hotkey: %s", line)
        if hasattr(self, "tray"):
            if self._hotkey.registered:
                main = self._hotkey.main_key
                ocr = self._hotkey.ocr_key
                tip = f"NPCore Скриншоты\n{main} — снимок области"
                if ocr:
                    tip += f"\n{ocr} — распознать текст"
                self.tray.setToolTip(tip)
                # Справа в пунктах меню — клавиши (после \t Qt рисует их колонкой).
                self.act_tray_shot.setText(f"Сделать скриншот\t{main}")
                if ocr:
                    self.act_tray_ocr.setText(f"Распознать текст\t{ocr}")
            else:
                self.tray.showMessage(
                    "NPCore Скриншоты",
                    "PrintScreen занят другой программой или запрещён политикой. "
                    f"Снимок — через меню трея. Подробности: {LOG_PATH}",
                    QSystemTrayIcon.Warning,
                    8000,
                )


def _asset_path(rel: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / rel


def _load_app_icon() -> QIcon:
    p = _asset_path("Data/Screenshot.ico")
    if p.exists():
        return QIcon(str(p))
    pm = QPixmap(64, 64)
    pm.fill(QColor("#6f42c1"))
    painter = QPainter(pm)
    painter.setPen(QColor("white"))
    f = QFont()
    f.setBold(True)
    f.setPointSize(28)
    painter.setFont(f)
    painter.drawText(pm.rect(), Qt.AlignCenter, "S")
    painter.end()
    return QIcon(pm)


WM_HOTKEY = 0x0312
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WH_KEYBOARD_LL = 13
HC_ACTION = 0
LLKHF_INJECTED = 0x10
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
VK_SNAPSHOT = 0x2C
VK_ESCAPE = 0x1B
VK_TAB = 0x09
# Некоторые клавиатуры/ноутбуки шлют на PrtSc «пустой» код vk=0xFF, scan=0
# (клавиша обрабатывается драйвером производителя) — Windows его PrintScreen
# не считает. Ловим и его тоже. Клавишу не глотаем: на 0xFF могут висеть
# и другие функции производителя.
VK_OEM_PRTSC_ALT = 0xFF
VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN = 0x10, 0x11, 0x12, 0x5B, 0x5C
ERROR_HOTKEY_ALREADY_REGISTERED = 1409


def _snipping_owns_printscreen() -> Optional[bool]:
    """Windows 11: «Использовать PrintScreen для открытия Ножниц».

    True — система забирает клавишу себе, обычный RegisterHotKey её не получит.
    None — прочитать не удалось.
    """
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Keyboard") as key:
            value, _ = winreg.QueryValueEx(key, "PrintScreenKeyForSnippingEnabled")
            return bool(value)
    except FileNotFoundError:
        # Нет значения: в свежих сборках Windows 11 это означает «включено».
        return sys.getwindowsversion().build >= 22000
    except Exception:
        return None


def _ll_printscreen_action(vk: int, msg: int, flags: int, modifiers_down: bool, pressed: bool):
    """Решение для низкоуровневого хука: (поглотить клавишу, сделать снимок, новое pressed).

    Обычный PrintScreen перехватываем целиком (и нажатие, и отпускание), чтобы его не
    получили Ножницы и другие программы. Alt+PrtSc, Win+PrtSc и т.п. не трогаем.
    Повтор при удержании не запускает снимок второй раз. Некоторые клавиатуры шлют
    только отпускание — тогда снимок по отпусканию.
    """
    if vk != VK_SNAPSHOT or flags & LLKHF_INJECTED:
        return False, False, pressed
    down = msg in (WM_KEYDOWN, WM_SYSKEYDOWN)
    up = msg in (WM_KEYUP, WM_SYSKEYUP)
    if not (down or up):
        return False, False, pressed
    if down:
        if modifiers_down:
            return False, False, False
        return True, not pressed, True
    if modifiers_down and not pressed:
        return False, False, False
    return True, not pressed, False


WM_QUIT = 0x0012


class _HookBridge(QObject):
    """Переносит срабатывание из потока хука в главный поток Qt (queued-сигнал)."""
    fired = Signal()
    fired_ocr = Signal()
    overlay_key = Signal(int)

    def __init__(self, cb, cb_ocr=None):
        super().__init__()
        self._cb = cb
        self._cb_ocr = cb_ocr
        self.fired.connect(self._on_fired, Qt.QueuedConnection)
        self.fired_ocr.connect(self._on_fired_ocr, Qt.QueuedConnection)
        self.overlay_key.connect(self._on_overlay_key, Qt.QueuedConnection)

    @Slot()
    def _on_fired(self):
        self._cb()

    @Slot()
    def _on_fired_ocr(self):
        if self._cb_ocr is not None:
            self._cb_ocr()

    @Slot(int)
    def _on_overlay_key(self, vk: int):
        ov = SelectionOverlay.active
        if ov is None:
            return
        if vk == VK_ESCAPE:
            ov._cancel()
        elif vk == VK_TAB:
            ov.toggle_mode()
        elif vk == -VK_TAB:
            ov.toggle_target()


class _WinHotkey(QAbstractNativeEventFilter):
    """PrintScreen → снимок.

    1) Низкоуровневый хук клавиатуры: срабатывает раньше системных горячих клавиш,
       поэтому перехватывает PrintScreen, даже если его забрали Ножницы Windows 11,
       Lightshot, OneDrive и т.п.
    2) RegisterHotKey для Ctrl+Alt+PrintScreen всегда и для PrintScreen, если хук
       поставить не удалось (например, запретил антивирус или политика).
    """

    def __init__(self, app: QApplication, callback, ocr_callback=None,
                 quick_copy_callback=None, quick_save_callback=None,
                 quick_edit_callback=None):
        super().__init__()
        self._app = app
        self._cb = callback
        self._ocr_cb = ocr_callback
        self._ids: List[int] = []
        self._keys: List[str] = []
        self._ocr_keys: List[str] = []
        self._quick_keys: dict[int, Callable] = {}
        self.report: List[str] = []
        self._hook = None
        self._hook_proc = None
        self._hook_thread: Optional[threading.Thread] = None
        self._hook_tid = 0
        self._pressed = False
        self._hook_stop = threading.Event()
        self._last_fire = 0.0
        self._bridge = _HookBridge(self._fire, self._fire_ocr)

        self._u32 = ctypes.WinDLL("user32", use_last_error=True)
        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        LRESULT = ctypes.c_ssize_t
        self._HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        u = self._u32
        u.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        u.RegisterHotKey.restype = wintypes.BOOL
        u.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        u.UnregisterHotKey.restype = wintypes.BOOL
        u.SetWindowsHookExW.argtypes = [ctypes.c_int, self._HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        u.SetWindowsHookExW.restype = wintypes.HHOOK
        u.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        u.CallNextHookEx.restype = LRESULT
        u.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
        u.UnhookWindowsHookEx.restype = wintypes.BOOL
        u.GetAsyncKeyState.argtypes = [ctypes.c_int]
        u.GetAsyncKeyState.restype = ctypes.c_short
        self._k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        self._k32.GetModuleHandleW.restype = wintypes.HMODULE
        self._k32.GetCurrentThreadId.restype = wintypes.DWORD
        u.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        u.GetMessageW.restype = wintypes.BOOL
        u.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.PostThreadMessageW.restype = wintypes.BOOL
        u.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
        u.SetTimer.restype = ctypes.c_size_t
        u.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
        u.KillTimer.restype = wintypes.BOOL

        snipping = _snipping_owns_printscreen()
        if snipping:
            self.report.append("Windows отдаёт PrintScreen Ножницам — перехватываю хуком раньше них")

        hook_ok = self._install_hook()
        reg_ok = self._register(1, MOD_NOREPEAT, VK_SNAPSHOT, "PrintScreen")
        if hook_ok or reg_ok:
            self._keys.append("PrintScreen")
            if not hook_ok and snipping:
                self.report.append("Хук недоступен, а PrintScreen у Ножниц: отключи "
                                   "«Параметры → Специальные возможности → Клавиатура → "
                                   "Использовать PrintScreen для открытия Ножниц»")
        if self._register(2, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_SNAPSHOT, "Ctrl+Alt+PrintScreen"):
            self._keys.append("Ctrl+Alt+PrintScreen")
        if ocr_callback is not None:
            # Shift+PrintScreen хук пропускает (есть модификатор) — его ловит RegisterHotKey.
            # Клавиатуры с PrtSc = vk 0xFF RegisterHotKey не видит — их Shift+PrtSc ловит хук.
            if self._register(3, MOD_SHIFT | MOD_NOREPEAT, VK_SNAPSHOT, "Shift+PrintScreen (текст)") or hook_ok:
                self._ocr_keys.append("Shift+PrintScreen")

        quick_hotkeys = (
            (4, 0x7A, "Ctrl+Shift+F11 (повторить в буфер)", quick_copy_callback),
            (5, 0x7B, "Ctrl+Shift+F12 (повторить в файл)", quick_save_callback),
            (6, 0x79, "Ctrl+Shift+F10 (повторить в редактор)", quick_edit_callback),
        )
        for ident, virtual_key, title, cb in quick_hotkeys:
            if cb is not None and self._register(
                    ident, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT,
                    virtual_key, title):
                self._quick_keys[ident] = cb
        if self._ids:
            app.installNativeEventFilter(self)
            setattr(app, "_global_hotkey_filter", self)
        self.report.append("активны: " + (", ".join(self._keys) or "ничего"))
        self._hook_watchdog = QTimer(app)
        self._hook_watchdog.setInterval(5000)
        self._hook_watchdog.timeout.connect(self._check_hook_thread)
        self._hook_watchdog.start()
        app.aboutToQuit.connect(self.unregister)

    # ── регистрация ──
    def _register(self, ident: int, mods: int, vk: int, desc: str) -> bool:
        if self._u32.RegisterHotKey(None, ident, mods, vk):
            self._ids.append(ident)
            self.report.append(f"RegisterHotKey {desc}: ок")
            return True
        err = ctypes.get_last_error()
        why = "занята другой программой" if err == ERROR_HOTKEY_ALREADY_REGISTERED else f"ошибка {err}"
        self.report.append(f"RegisterHotKey {desc}: {why}")
        return False

    def _install_hook(self) -> bool:
        """Хук ставится в ОТДЕЛЬНОМ потоке со своим циклом сообщений.

        Раньше хук жил в главном потоке Qt. Пока он занят (ffmpeg-зонд, заливка,
        сборка снимка, открытие редактора), Windows не дожидается ответа хука
        (LowLevelHooksTimeout) и молча его снимает — после этого PrintScreen
        уходил Ножницам, а снимок не делался.
        """
        ready = threading.Event()
        result = {"ok": False, "err": 0}

        def run():
            self._hook_tid = int(self._k32.GetCurrentThreadId())
            proc = self._HOOKPROC(self._on_key)
            self._hook_proc = proc
            timer = 0
            try:
                # A thread timer creates the message queue before shutdown can post WM_QUIT.
                timer = self._u32.SetTimer(None, 0, 30000, None)
                if not timer:
                    result["err"] = ctypes.get_last_error()
                    return
                result["ok"] = self._refresh_hook()
                if not result["ok"]:
                    result["err"] = ctypes.get_last_error()
                ready.set()
                msg = wintypes.MSG()
                while not self._hook_stop.is_set():
                    if self._u32.GetMessageW(ctypes.byref(msg), None, 0, 0) <= 0:
                        break
                    if msg.message == 0x0113 and msg.wParam == timer:
                        # Windows may silently remove a timed-out LL hook.
                        # Renew on its own message thread, never while PrtSc is held.
                        if not self._u32.GetAsyncKeyState(VK_SNAPSHOT) & 0x8000:
                            self._refresh_hook()
            finally:
                ready.set()
                if timer:
                    self._u32.KillTimer(None, timer)
                if self._hook:
                    self._u32.UnhookWindowsHookEx(self._hook)
                self._hook = None
                self._hook_proc = None
                self._hook_tid = 0

        self._hook_thread = threading.Thread(target=run, name="kbd-ll-hook", daemon=True)
        self._hook_thread.start()
        ready.wait(3.0)
        if not result["ok"]:
            self.report.append(f"хук клавиатуры: ошибка {result['err']}")
            return False
        self.report.append("хук клавиатуры: ок (отдельный поток)")
        return True

    def _refresh_hook(self) -> bool:
        old = self._hook
        new = self._u32.SetWindowsHookExW(
            WH_KEYBOARD_LL, self._hook_proc, self._k32.GetModuleHandleW(None), 0)
        if not new:
            return False
        self._hook = new
        self._pressed = False
        if old:
            self._u32.UnhookWindowsHookEx(old)
        return True

    def _check_hook_thread(self):
        if self._hook_stop.is_set():
            return
        if self._hook_thread is None or not self._hook_thread.is_alive():
            self._install_hook()

    def _shift_only_down(self) -> bool:
        ks = self._u32.GetAsyncKeyState
        return bool(ks(VK_SHIFT) & 0x8000) and not any(
            ks(vk) & 0x8000 for vk in (VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN))

    def _modifiers_down(self) -> bool:
        return any(self._u32.GetAsyncKeyState(vk) & 0x8000
                   for vk in (VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN))

    def _on_key(self, n_code, w_param, l_param):
        try:
            if n_code == HC_ACTION:
                info = ctypes.cast(l_param, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents
                if (SelectionOverlay.active is not None
                        and info.vkCode in (VK_ESCAPE, VK_TAB)
                        and not info.flags & LLKHF_INJECTED):
                    #НП: Tab — действие, Shift+Tab — объект. В низкоуровневом
                    #НП: хуке Shift+Tab не приходит как отдельный Qt.Key_Backtab.
                    #НП: Глотаем нажатие и отпускание, чтобы не менять чужое окно.
                    if int(w_param) in (WM_KEYDOWN, WM_SYSKEYDOWN):
                        code = (-VK_TAB if info.vkCode == VK_TAB
                                and self._shift_only_down() else int(info.vkCode))
                        self._bridge.overlay_key.emit(code)
                    return 1
                if (info.vkCode == VK_OEM_PRTSC_ALT and info.scanCode == 0
                        and not info.flags & LLKHF_INJECTED
                        and int(w_param) in (WM_KEYDOWN, WM_SYSKEYDOWN)
                        and not self._modifiers_down()):
                    self._bridge.fired.emit()
                elif (info.vkCode == VK_OEM_PRTSC_ALT and info.scanCode == 0
                        and not info.flags & LLKHF_INJECTED
                        and int(w_param) in (WM_KEYDOWN, WM_SYSKEYDOWN)
                        and self._shift_only_down()):
                    # Shift+PrtSc на клавиатуре, которая шлёт vk=0xFF: RegisterHotKey
                    # его не увидит, поэтому распознавание текста запускаем отсюда.
                    self._bridge.fired_ocr.emit()
                elif info.vkCode == VK_SNAPSHOT:
                    mods = self._modifiers_down()
                    swallow, fire, self._pressed = _ll_printscreen_action(
                        info.vkCode, int(w_param), info.flags, mods, self._pressed)
                    if fire:
                        # Мы в потоке хука: в главный поток Qt — через queued-сигнал.
                        self._bridge.fired.emit()
                    if swallow:
                        return 1
        except Exception:
            # Never block the low-level hook on file or console logging.
            pass
        return self._u32.CallNextHookEx(None, n_code, w_param, l_param)

    def _fire(self):
        now = time.monotonic()
        if now - self._last_fire < 0.3:   # хук и RegisterHotKey не должны дать двойной снимок
            return
        self._last_fire = now
        log.info("capture: hotkey fired")
        try:
            self._cb()
        except Exception:
            logging.getLogger(__name__).error(
                "Global hotkey callback failed:\n%s", traceback.format_exc()
            )

    def _fire_quick(self, ident: int) -> None:
        callback = self._quick_keys.get(ident)
        if callback is None:
            return
        now = time.monotonic()
        if now - self._last_fire < 0.3:
            return
        self._last_fire = now
        try:
            callback()
        except Exception:
            logging.getLogger(__name__).error(
                "Quick capture hotkey failed:\n%s", traceback.format_exc())

    def _fire_ocr(self):
        now = time.monotonic()
        if now - self._last_fire < 0.3:
            return
        self._last_fire = now
        log.info("capture: ocr hotkey fired")
        if self._ocr_cb is None:
            return
        try:
            self._ocr_cb()
        except Exception:
            logging.getLogger(__name__).error(
                "OCR hotkey callback failed:\n%s", traceback.format_exc()
            )

    @property
    def registered(self) -> bool:
        return bool(self._keys)

    @property
    def description(self) -> str:
        return " или ".join(self._keys)

    @property
    def main_key(self) -> str:
        return self._keys[0] if self._keys else ""

    @property
    def ocr_key(self) -> str:
        return self._ocr_keys[0] if self._ocr_keys else ""

    def unregister(self):
        self._hook_stop.set()
        self._hook_watchdog.stop()
        if self._hook_thread is not None and self._hook_thread.is_alive() and self._hook_tid:
            self._u32.PostThreadMessageW(self._hook_tid, WM_QUIT, 0, 0)
            self._hook_thread.join(1.0)
        if self._hook_thread is not None and not self._hook_thread.is_alive():
            self._hook_thread = None
        for ident in self._ids:
            self._u32.UnregisterHotKey(None, ident)
        self._ids = []
        self._keys = []
        self._ocr_keys = []
        self._quick_keys = {}

    def nativeEventFilter(self, eventType, message):
        try:
            addr = message.__int__() if hasattr(message, "__int__") else int(message)
            msg = wintypes.MSG.from_address(addr)
        except Exception:
            return (False, 0)
        if msg.message == WM_HOTKEY and msg.wParam in self._ids:
            log.info("hotkey: WM_HOTKEY id=%s", msg.wParam)
            if msg.wParam == 3:
                self._fire_ocr()
            elif msg.wParam in self._quick_keys:
                self._fire_quick(int(msg.wParam))
            else:
                self._fire()
            return (True, 0)
        return (False, 0)


class _KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


def _register_editor_in_launcher(ed: "EditorWindow"):
    app = QApplication.instance()
    for w in app.topLevelWidgets():
        if isinstance(w, Launcher):
            w._add_editor(ed)
            break

LOG_PATH = DATA_DIR / "screenshot_editor.log"


def _setup_logging() -> None:
    root = logging.getLogger()
    had_handlers = bool(root.handlers)
    if root.level == logging.NOTSET or root.level > logging.INFO:
        root.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    target = str(LOG_PATH.resolve())
    already = any(isinstance(h, logging.FileHandler) and getattr(h, "baseFilename", "") == target
                  for h in root.handlers)
    if not already:
        try:
            LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            fh = RotatingFileHandler(target, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
            fh.setFormatter(fmt)
            root.addHandler(fh)
        except Exception:
            pass
    logging.getLogger(__name__).info("log file: %s", target)
    if had_handlers:
        return
    if sys.stderr is not None:  # под pythonw stderr отсутствует
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)

    def _excepthook(exc_type, exc, tb):
        # Исключения в слотах Qt иначе печатаются только в stderr — под pythonw теряются.
        logging.getLogger("unhandled").error("Unhandled exception", exc_info=(exc_type, exc, tb))

    sys.excepthook = _excepthook

# ============================================================================
# ЗАПИСЬ ЭКРАНА (встроено) — ffmpeg gdigrab: захват региона, обрезка,
# аннотации (через штатный редактор), буфер обмена файлом (CF_HDROP).
# Нужен ffmpeg.exe и желательно ffprobe.exe в папке Data/ (или в PATH).
# ============================================================================
_CREATE_NO_WINDOW = 0x08000000 if sys.platform.startswith("win") else 0
DEFAULT_FPS = 30
_RECORD_QUALITY = {
    "standard": (20, "veryfast"),
    "high": (17, "fast"),
    "compact": (25, "veryfast"),
}
_RECORD_FPS = (24, 30, 60)


def _recording_settings_file() -> Path:
    return DATA_DIR / "screenshot_recording_settings.json"


def load_recording_settings() -> dict:
    """Локальные настройки записи, не содержащие приватных данных."""
    defaults = {"fps": DEFAULT_FPS, "quality": "standard",
                "show_actions": False, "show_mouse": True}
    try:
        data = json.loads(_recording_settings_file().read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        return dict(defaults)
    if not isinstance(data, dict):
        return dict(defaults)
    result = dict(defaults)
    if type(data.get("fps")) is int and data["fps"] in _RECORD_FPS:
        result["fps"] = data["fps"]
    if data.get("quality") in _RECORD_QUALITY:
        result["quality"] = data["quality"]
    for key in ("show_actions", "show_mouse"):
        if type(data.get(key)) is bool:
            result[key] = data[key]
    return result


def save_recording_settings(value: dict) -> bool:
    """Запись через os.replace защищает от усечённого JSON."""
    if not isinstance(value, dict):
        return False
    fps, quality = value.get("fps"), value.get("quality")
    if type(fps) is not int or fps not in _RECORD_FPS:
        return False
    if quality not in _RECORD_QUALITY:
        return False
    if (type(value.get("show_actions")) is not bool or
            type(value.get("show_mouse")) is not bool):
        return False
    path = _recording_settings_file()
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".record_settings_",
                                        suffix=".tmp", dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({key: value[key] for key in
                       ("fps", "quality", "show_actions", "show_mouse")},
                      handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        temporary = None
        return True
    except OSError:
        log.exception("Не удалось сохранить параметры записи экрана")
        return False
    finally:
        if temporary is not None:
            try:
                Path(temporary).unlink(missing_ok=True)
            except OSError:
                pass


def _recording_encoding(quality: str) -> tuple[str, str]:
    if quality not in _RECORD_QUALITY:
        raise ValueError("Некорректный профиль качества записи")
    crf, preset = _RECORD_QUALITY[quality]
    return str(crf), preset


def _rec_tmp_dir() -> Path:
    d = DATA_DIR / "_rec_tmp"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _recordings_dir() -> Path:
    """Постоянные видеозаписи не должны попадать под очистку временных файлов."""
    directory = DATA_DIR / "Recordings"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


_REC_TMP_MAX_AGE_DAYS = 7


def _cleanup_rec_tmp(max_age_days: float = _REC_TMP_MAX_AGE_DAYS) -> None:
    """Удаляет только промежуточные файлы; старые rec_*.mp4 сохраняет для миграции."""
    d = DATA_DIR / "_rec_tmp"
    if not d.is_dir():
        return
    cutoff = time.time() - max_age_days * 86400
    removed = 0
    for p in d.iterdir():
        try:
            if (p.is_file() and not (p.name.lower().startswith("rec_")
                                    and p.suffix.lower() == ".mp4")
                    and p.stat().st_mtime < cutoff):
                p.unlink()
                removed += 1
        except OSError:
            pass
    if removed:
        log.info("rec_tmp cleanup: removed %d old file(s)", removed)


# ── поиск ffmpeg / ffprobe ───────────────────────────────────────────────────
_binary_cache: dict[str, str] = {}


def _find_binary(name: str) -> Optional[str]:
    """Ищет ffmpeg/ffprobe: Data, корень, распакованный архив в Data, PATH, winget.

    Найденный путь кэшируется (пока файл на месте); «не найдено» не кэшируется,
    чтобы положенный позже ffmpeg подхватился без перезапуска.
    """
    cached = _binary_cache.get(name)
    if cached and Path(cached).is_file():
        return cached
    exe = f"{name}.exe" if sys.platform.startswith("win") else name
    found = _search_binary(name, exe)
    if found:
        _binary_cache[name] = found
    return found


def _search_binary(name: str, exe: str) -> Optional[str]:
    for base in (DATA_DIR, ROOT_DIR, DATA_DIR / "ffmpeg" / "bin"):
        p = Path(base) / exe
        if p.is_file():
            return str(p)
    # Архив ffmpeg, распакованный в Data как есть:
    # Data\ffmpeg-7.1-essentials_build\bin\ffmpeg.exe и т.п.
    for pattern in (f"*/{exe}", f"*/bin/{exe}", f"*/*/bin/{exe}"):
        try:
            for p in sorted(DATA_DIR.glob(pattern)):
                if p.is_file():
                    return str(p)
        except OSError:
            pass
    found = shutil.which(exe) or shutil.which(name)
    if found:
        return found
    # winget install Gyan.FFmpeg кладёт ffmpeg сюда и не всегда прописывает PATH.
    local = os.environ.get("LOCALAPPDATA")
    if local:
        packages = Path(local) / "Microsoft" / "WinGet" / "Packages"
        try:
            for p in sorted(packages.glob(f"*FFmpeg*/*/bin/{exe}")):
                if p.is_file():
                    return str(p)
        except OSError:
            pass
    return None


def ffmpeg_path() -> Optional[str]:
    return _find_binary("ffmpeg")


def ffprobe_path() -> Optional[str]:
    return _find_binary("ffprobe")


def _run(args: list[str], timeout: float = 20.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        args, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
        timeout=timeout, creationflags=_CREATE_NO_WINDOW,
    )


# ── зондирование видео ───────────────────────────────────────────────────────
def probe_media(path: str) -> Tuple[Optional[int], Optional[int], Optional[float]]:
    """Возвращает (width, height, duration_sec) через ffprobe; при неудаче None."""
    ff = ffprobe_path()
    if not ff:
        return (None, None, None)
    try:
        r = _run([
            ff, "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height", "-show_entries", "format=duration",
            "-of", "json", path,
        ])
        data = json.loads(r.stdout or "{}")
        st = (data.get("streams") or [{}])[0]
        w = int(st.get("width")) if st.get("width") else None
        h = int(st.get("height")) if st.get("height") else None
        dur = data.get("format", {}).get("duration")
        dur = float(dur) if dur else None
        return (w, h, dur)
    except Exception:
        log.exception("probe_media failed")
        return (None, None, None)


def extract_poster(src: str, t_sec: float, dst: str) -> bool:
    """Вытаскивает один кадр в PNG (нативное разрешение) для авторинга оверлея."""
    ff = ffmpeg_path()
    if not ff:
        return False
    try:
        # -ss перед -i — быстрый переход по ключевым кадрам (при извлечении кадра
        # ffmpeg всё равно точно доходит до нужного момента); раньше видео
        # декодировалось с начала, и на длинных записях превью тормозило.
        _run([ff, "-y", "-ss", f"{max(0.0, t_sec):.3f}", "-i", src,
              "-frames:v", "1", dst], timeout=30.0)
        return Path(dst).exists()
    except Exception:
        log.exception("extract_poster failed")
        return False


# ── перечисление dshow-аудиоустройств ────────────────────────────────────────
def list_dshow_audio() -> List[str]:
    ff = ffmpeg_path()
    if not ff or not sys.platform.startswith("win"):
        return []
    try:
        r = _run([ff, "-hide_banner", "-list_devices", "true",
                  "-f", "dshow", "-i", "dummy"], timeout=10.0)
    except Exception:
        return []
    names: List[str] = []
    audio_section = False
    for line in (r.stderr or "").splitlines():
        low = line.lower()
        if "directshow audio devices" in low:
            audio_section = True
            continue
        if "directshow video devices" in low:
            audio_section = False
            continue
        if '"' in line:
            try:
                name = line.split('"')[1]
            except IndexError:
                continue
            if "(audio)" in low or audio_section:
                if name and name not in names:
                    names.append(name)
    return names


def guess_system_audio(devices: List[str]) -> Optional[str]:
    keys = ("stereo mix", "стерео микшер", "what u hear", "virtual-audio-capturer",
            "loopback", "cable output")
    for d in devices:
        dl = d.lower()
        if any(k in dl for k in keys):
            return d
    return None


# ── буфер обмена: положить файл (CF_HDROP) ───────────────────────────────────
def put_file_on_clipboard(path: str | Path) -> bool:
    try:
        md = QMimeData()
        md.setUrls([QUrl.fromLocalFile(str(path))])
        QApplication.clipboard().setMimeData(md)
        return True
    except Exception:
        log.exception("put_file_on_clipboard failed")
        return False


# ── физический прямоугольник для gdigrab ─────────────────────────────────────
def _physical_rect(region: QRect) -> Tuple[int, int, int, int]:
    """
    region — глобальный логический QRect (как отдаёт SelectionOverlay).
    Пересчёт в физические пиксели для gdigrab по DPR экрана под центром
    выделения. Начало экрана в Qt совпадает с нативными координатами, а внутри
    экрана всё масштабировано, поэтому сдвиг считаем от его левого верхнего
    угла (раньше умножались абсолютные координаты — на втором мониторе с
    масштабом запись уезжала). При выделении через мониторы с разным DPI
    берётся масштаб экрана под центром.
    """
    center = region.center()
    scr = QGuiApplication.screenAt(center) or QGuiApplication.primaryScreen()
    dpr = float(scr.devicePixelRatio()) if scr else 1.0
    origin = scr.geometry().topLeft() if scr else QPoint(0, 0)
    x = origin.x() + int(round((region.left() - origin.x()) * dpr))
    y = origin.y() + int(round((region.top() - origin.y()) * dpr))
    w = int(round(region.width() * dpr))
    h = int(round(region.height() * dpr))
    # libx264 требует чётные размеры
    w -= w % 2
    h -= h % 2
    return (x, y, max(2, w), max(2, h))


# ── выбор области (переиспользуем SelectionOverlay), возвращает QRect ─────────
def select_region_rect() -> Optional[QRect]:
    overlay = SelectionOverlay()
    try:
        r = _run_selection(overlay)
    finally:
        overlay.dispose()
    if r is None or r.width() < 4 or r.height() < 4:
        return None
    return r


# ── построение команд ffmpeg ─────────────────────────────────────────────────
def _append_record_audio(args: list[str], audio_inputs: list[tuple[str, float]]) -> None:
    """Добавляет один или несколько входов звука с независимой громкостью."""
    valid = [(str(device), max(0.0, min(2.0, float(gain))))
             for device, gain in audio_inputs if str(device).strip()]
    for device, _gain in valid:
        args += ["-f", "dshow", "-i", f"audio={device}"]
    if not valid:
        return
    if len(valid) == 1:
        gain = valid[0][1]
        if abs(gain - 1.0) > 0.001:
            args += ["-filter:a", f"volume={gain:.3f}"]
        args += ["-c:a", "aac", "-b:a", "160k", "-map", "0:v", "-map", "1:a"]
        return
    filters = []
    labels = []
    for index, (_device, gain) in enumerate(valid, start=1):
        label = f"audio{index}"
        filters.append(f"[{index}:a]volume={gain:.3f}[{label}]")
        labels.append(f"[{label}]")
    filters.append("".join(labels) +
                   f"amix=inputs={len(valid)}:duration=longest:dropout_transition=2[aout]")
    args += ["-filter_complex", ";".join(filters), "-map", "0:v", "-map", "[aout]",
             "-c:a", "aac", "-b:a", "160k"]


def build_record_cmd(out: str, rect: QRect, fps: int,
                     audio_mode: str, audio_device: Optional[str],
                     draw_mouse: bool = True,
                     audio_inputs: Optional[list[tuple[str, float]]] = None,
                     quality: str = "standard") -> list[str]:
    ff = ffmpeg_path()
    x, y, w, h = _physical_rect(rect)
    a = [ff, "-y",
         "-f", "gdigrab", "-framerate", str(fps),
         "-offset_x", str(x), "-offset_y", str(y),
         "-video_size", f"{w}x{h}",
         "-draw_mouse", "1" if draw_mouse else "0",
         "-i", "desktop"]
    if audio_inputs is not None:
        _append_record_audio(a, audio_inputs)
    elif audio_mode in ("mic", "system") and audio_device:
        a += ["-f", "dshow", "-i", f"audio={audio_device}",
              "-c:a", "aac", "-b:a", "160k", "-map", "0:v", "-map", "1:a"]
    crf, preset = _recording_encoding(quality)
    a += ["-c:v", "libx264", "-pix_fmt", "yuv420p",
          "-preset", preset, "-crf", crf,
          "-g", str(fps), "-keyint_min", str(fps),
          "-movflags", "+faststart", out]
    return a


def build_window_record_cmd(out: str, hwnd: int, fps: int,
                            audio_mode: str, audio_device: Optional[str],
                            draw_mouse: bool = True,
                            audio_inputs: Optional[list[tuple[str, float]]] = None,
                            quality: str = "standard") -> list[str]:
    """Запись конкретного HWND: при перемещении окна захват следует за ним."""
    if sys.platform != "win32" or not isinstance(hwnd, int) or hwnd <= 0:
        raise ValueError("Для записи необходимо выбрать окно Windows")
    ff = ffmpeg_path()
    a = [ff, "-y", "-f", "gdigrab", "-framerate", str(fps),
         "-draw_mouse", "1" if draw_mouse else "0", "-i", f"hwnd={hwnd}"]
    if audio_inputs is not None:
        _append_record_audio(a, audio_inputs)
    elif audio_mode in ("mic", "system") and audio_device:
        a += ["-f", "dshow", "-i", f"audio={audio_device}",
              "-c:a", "aac", "-b:a", "160k", "-map", "0:v", "-map", "1:a"]
    #НП: У окон могут быть нечётные стороны; libx264 требует чётные размеры.
    crf, preset = _recording_encoding(quality)
    a += ["-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
          "-c:v", "libx264", "-pix_fmt", "yuv420p",
          "-preset", preset, "-crf", crf,
          "-g", str(fps), "-keyint_min", str(fps),
          "-movflags", "+faststart", out]
    return a


def recordable_window_is_ready(hwnd: int) -> bool:
    """Проверяет, что выбранное окно не закрыли и не свернули до начала записи."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        for name in ("IsWindow", "IsWindowVisible", "IsIconic"):
            fn = getattr(user32, name)
            fn.argtypes = [wintypes.HWND]
            fn.restype = wintypes.BOOL
        return (bool(user32.IsWindow(hwnd)) and
                bool(user32.IsWindowVisible(hwnd)) and
                not bool(user32.IsIconic(hwnd)))
    except (OSError, AttributeError, ValueError):
        return False


def build_gif_export_cmd(src: str, dst: str, t_in: float, t_out: float) -> list[str]:
    """Создаёт компактный GIF с палитрой, ограничением 12 FPS и шириной 960 px."""
    ff = ffmpeg_path()
    start = max(0.0, float(t_in))
    duration = max(0.05, float(t_out) - start)
    graph = ("[0:v]fps=12,scale=960:-1:flags=lanczos,split[gifsrc][palette];"
             "[palette]palettegen=max_colors=192[pal];"
             "[gifsrc][pal]paletteuse=dither=sierra2_4a[v]")
    return [ff, "-y", "-ss", f"{start:.3f}", "-i", src, "-t", f"{duration:.3f}",
            "-filter_complex", graph, "-map", "[v]", "-an", "-loop", "0", dst]


def build_export_cmd(src: str, dst: str, t_in: float, t_out: float,
                    censors: List[dict], overlay_png: Optional[str],
                    native_wh: Tuple[int, int]) -> list[str]:
    """
    censors: список {'x','y','w','h','mode'} в НАТИВНЫХ пикселях видео,
             mode in {'blur','pixelate'}.
    overlay_png: путь к прозрачному PNG размера native_wh (или None).
    Без правок → потоковая обрезка -c copy (быстро, без потерь).
    """
    ff = ffmpeg_path()
    has_edits = bool(censors) or bool(overlay_png)
    t_in = max(0.0, float(t_in))
    t_out = max(t_in + 0.05, float(t_out))

    dur = t_out - t_in

    if not has_edits:
        # Точная обрезка: -ss (вход) + -t (длительность) с перекодированием.
        # -c copy на коротких записях с одним ключевым кадром не режет.
        return [ff, "-y", "-ss", f"{t_in:.3f}", "-i", src, "-t", f"{dur:.3f}",
                "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-preset", "veryfast", "-crf", "20", "-c:a", "aac",
                "-movflags", "+faststart", dst]

    args = [ff, "-y", "-ss", f"{t_in:.3f}", "-i", src]
    overlay_idx = None
    if overlay_png:
        args += ["-loop", "1", "-i", overlay_png]
        overlay_idx = 1

    # filter_complex: цепочка «замазок», затем статичный оверлей
    parts: list[str] = []
    cur = "0:v"
    for i, c in enumerate(censors):
        # yuv420p crop/overlay aligns to the chroma grid. Round outward so
        # odd coordinates never leave a selected edge outside the mask.
        nx, ny = int(c["x"]), int(c["y"])
        nw, nh = max(2, int(c["w"])), max(2, int(c["h"]))
        frame_w, frame_h = native_wh
        cx, cy = max(0, nx // 2 * 2), max(0, ny // 2 * 2)
        right = min(frame_w, (nx + nw + 1) // 2 * 2)
        bottom = min(frame_h, (ny + nh + 1) // 2 * 2)
        cw, ch = right - cx, bottom - cy
        if cw < 2 or ch < 2:
            raise ValueError("Замазка выходит за пределы видео")
        side = min(cw, ch)
        if c.get("mode") == "pixelate" or side < 4:
            block = max(4, side // 8)
            reg = (f"crop={cw}:{ch}:{cx}:{cy},"
                   f"scale={max(1, cw // block)}:{max(1, ch // block)}:flags=area,"
                   f"scale={cw}:{ch}:flags=neighbor")
        else:
            # boxblur требует радиус ≤ половины стороны, а цветность в yuv420p —
            # в половинном разрешении. Раньше радиус был не меньше 6, и замазка
            # небольшой области (строка текста) роняла экспорт.
            luma_r = max(1, min(max(6, side // 6), side // 2 - 1))
            chroma_r = max(0, min(luma_r, side // 4 - 1))
            reg = (f"crop={cw}:{ch}:{cx}:{cy},"
                   f"boxblur=luma_radius={luma_r}:luma_power=1:"
                   f"chroma_radius={chroma_r}:chroma_power=1")
        # Метку потока в filter_complex можно использовать только один раз:
        # раньше [cv0] шла и в crop, и в overlay — со второй замазкой ffmpeg
        # падал. split раздваивает поток явно.
        parts.append(f"[{cur}]split[base{i}][src{i}]")
        parts.append(f"[src{i}]{reg}[cb{i}]")
        parts.append(f"[base{i}][cb{i}]overlay={cx}:{cy}[cv{i}]")
        cur = f"cv{i}"

    if overlay_idx is not None:
        parts.append(f"[{cur}][{overlay_idx}:v]overlay=0:0:format=auto[vout]")
        vlabel = "vout"
    else:
        vlabel = cur

    args += ["-filter_complex", ";".join(parts),
             "-map", f"[{vlabel}]", "-map", "0:a?",
             "-t", f"{dur:.3f}",
             "-c:v", "libx264", "-pix_fmt", "yuv420p",
             "-preset", "veryfast", "-crf", "18",
             "-c:a", "aac", "-shortest",
             "-movflags", "+faststart", dst]
    return args


# ── HUD записи: плавающая панелька рядом с областью ──────────────────────────
class AudioSettingsDialog(QDialog):
    """Независимые источники и уровни системного звука и микрофона."""

    def __init__(self, devices: list[str], parent=None, initial=None):
        super().__init__(parent)
        self.setWindowTitle("Настройка звука записи")
        self.resize(520, 270)
        self.devices = list(devices)
        initial = list(initial or [])
        system_device = guess_system_audio(self.devices)
        mic_devices = [device for device in self.devices if device != system_device]
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.system_check = QCheckBox("Записывать системный звук", self)
        self.system_combo = QComboBox(self)
        for device in self.devices:
            self.system_combo.addItem(device, device)
        if system_device:
            self.system_combo.setCurrentIndex(max(0, self.system_combo.findData(system_device)))
        self.system_gain = QSlider(Qt.Horizontal, self)
        self.system_gain.setRange(0, 200)
        self.system_gain.setValue(100)
        self.system_gain_label = QLabel("100%", self)
        system_row = QHBoxLayout()
        system_row.addWidget(self.system_check)
        system_row.addWidget(self.system_combo, 1)
        form.addRow("Системный звук", system_row)
        system_gain_row = QHBoxLayout()
        system_gain_row.addWidget(self.system_gain, 1)
        system_gain_row.addWidget(self.system_gain_label)
        form.addRow("Громкость системы", system_gain_row)

        self.mic_check = QCheckBox("Записывать микрофон", self)
        self.mic_combo = QComboBox(self)
        for device in mic_devices or self.devices:
            self.mic_combo.addItem(device, device)
        self.mic_gain = QSlider(Qt.Horizontal, self)
        self.mic_gain.setRange(0, 200)
        self.mic_gain.setValue(100)
        self.mic_gain_label = QLabel("100%", self)
        mic_row = QHBoxLayout()
        mic_row.addWidget(self.mic_check)
        mic_row.addWidget(self.mic_combo, 1)
        form.addRow("Микрофон", mic_row)
        mic_gain_row = QHBoxLayout()
        mic_gain_row.addWidget(self.mic_gain, 1)
        mic_gain_row.addWidget(self.mic_gain_label)
        form.addRow("Громкость микрофона", mic_gain_row)
        layout.addLayout(form)
        self.system_gain.valueChanged.connect(
            lambda value: self.system_gain_label.setText(f"{value}%"))
        self.mic_gain.valueChanged.connect(
            lambda value: self.mic_gain_label.setText(f"{value}%"))

        initial_by_device = {device: gain for device, gain in initial}
        if system_device in initial_by_device:
            self.system_check.setChecked(True)
            self.system_gain.setValue(round(initial_by_device[system_device] * 100))
        if mic_devices:
            selected_mic = next((device for device in mic_devices
                                 if device in initial_by_device), None)
            if selected_mic:
                self.mic_check.setChecked(True)
                self.mic_combo.setCurrentIndex(self.mic_combo.findData(selected_mic))
                self.mic_gain.setValue(round(initial_by_device[selected_mic] * 100))
        if not self.devices:
            self.system_check.setEnabled(False)
            self.system_combo.setEnabled(False)
            self.mic_check.setEnabled(False)
            self.mic_combo.setEnabled(False)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel, self)
        buttons.button(QDialogButtonBox.Ok).setText("Применить")
        buttons.button(QDialogButtonBox.Cancel).setText("Отмена")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def selected_inputs(self) -> list[tuple[str, float]]:
        result = []
        if self.system_check.isChecked() and self.system_combo.currentData():
            result.append((str(self.system_combo.currentData()),
                           self.system_gain.value() / 100.0))
        if self.mic_check.isChecked() and self.mic_combo.currentData():
            result.append((str(self.mic_combo.currentData()),
                           self.mic_gain.value() / 100.0))
        return result


class RecordingInputOverlay(QWidget):
    """Ненавязчивая подсветка кликов и названий клавиш во время записи области."""

    _KEY_NAMES = {
        0x08: "Backspace", 0x09: "Tab", 0x0D: "Enter", 0x1B: "Esc",
        0x20: "Space", 0x21: "Page Up", 0x22: "Page Down", 0x23: "End",
        0x24: "Home", 0x25: "←", 0x26: "↑", 0x27: "→", 0x28: "↓",
        0x2D: "Insert", 0x2E: "Delete", 0x70: "F1", 0x71: "F2",
        0x72: "F3", 0x73: "F4", 0x74: "F5", 0x75: "F6",
        0x76: "F7", 0x77: "F8", 0x78: "F9", 0x79: "F10",
        0x7A: "F11", 0x7B: "F12",
    }
    _MODIFIERS = {
        0x11: ("Ctrl", 0xA2, 0xA3),
        0x12: ("Alt", 0xA4, 0xA5),
        0x10: ("Shift", 0xA0, 0xA1),
        0x5B: ("Win", 0x5B, 0x5C),
    }

    def __init__(self, region: QRect):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint |
                         Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus)
        self.region = QRect(region)
        self.setGeometry(self.region)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self._timer = QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._poll)
        self._keys_down: set[int] = set()
        self._left_down = False
        self._right_down = False
        self._click_pos: Optional[QPoint] = None
        self._click_at = 0.0
        self._key_label = ""
        self._key_until = 0.0

    @staticmethod
    def _down(vk: int) -> bool:
        if sys.platform != "win32":
            return False
        try:
            return bool(ctypes.windll.user32.GetAsyncKeyState(int(vk)) & 0x8000)
        except (AttributeError, OSError):
            return False

    def _poll(self) -> None:
        now = time.monotonic()
        cursor = QCursor.pos()
        left = self._down(0x01)
        right = self._down(0x02)
        if left and not self._left_down and self.region.contains(cursor):
            self._click_pos, self._click_at = cursor, now
        elif right and not self._right_down and self.region.contains(cursor):
            self._click_pos, self._click_at = cursor, now
        self._left_down, self._right_down = left, right

        current = {vk for vk in range(0x08, 0x7C) if self._down(vk)}
        current.update(vk for vk in (0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C)
                       if self._down(vk))
        pressed = current - self._keys_down
        modifier_codes = {code for _name, *codes in self._MODIFIERS.values()
                          for code in codes}
        for vk in sorted(pressed):
            if vk in modifier_codes or vk in (0x10, 0x11, 0x12):
                continue
            name = self._KEY_NAMES.get(vk)
            if name is None and (0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A):
                name = chr(vk)
            if name is None:
                continue
            modifiers = []
            for _base, (label, *codes) in self._MODIFIERS.items():
                if any(self._down(code) for code in codes):
                    modifiers.append(label)
            # Не показываем обычный ввод букв и цифр: это может раскрыть
            # набираемый пароль или токен в итоговом видеоролике.
            if 0x30 <= vk <= 0x5A and not (
                    "Ctrl" in modifiers or "Alt" in modifiers or
                    "Win" in modifiers):
                continue
            self._key_label = "+".join(modifiers + [name])
            self._key_until = now + 1.25
        self._keys_down = current
        self.update()

    def start(self) -> None:
        self.show()
        self.raise_()
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()
        self.hide()
        self.deleteLater()

    def paintEvent(self, _event) -> None:
        now = time.monotonic()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        # Мягкий ореол вокруг указателя помогает проследить действия.
        # Отображается только в выбранной области и при включённой подсветке.
        cursor = QCursor.pos()
        if self.region.contains(cursor):
            painter.setPen(QPen(QColor(50, 160, 255, 135), 2))
            painter.setBrush(QColor(50, 160, 255, 20))
            painter.drawEllipse(QPointF(cursor - self.region.topLeft()), 13, 13)
        if self._click_pos is not None and now - self._click_at < 0.75:
            progress = max(0.0, min(1.0, (now - self._click_at) / 0.75))
            center = self._click_pos - self.region.topLeft()
            radius = 10 + progress * 28
            painter.setPen(QPen(QColor(50, 160, 255, int(230 * (1 - progress))), 3))
            painter.setBrush(QColor(50, 160, 255, int(55 * (1 - progress))))
            painter.drawEllipse(QPointF(center), radius, radius)
        if self._key_label and now < self._key_until:
            rect = QRect(12, max(12, self.height() - 58),
                         min(self.width() - 24, 360), 42)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(20, 24, 32, 220))
            painter.drawRoundedRect(rect, 9, 9)
            painter.setPen(QColor(255, 255, 255))
            font = QFont()
            font.setBold(True)
            font.setPointSize(13)
            painter.setFont(font)
            painter.drawText(rect, Qt.AlignCenter, self._key_label)
        painter.end()


class RecordHUD(QWidget):
    finished = Signal(str)   # путь к готовому mp4
    cancelled = Signal()

    def __init__(self, region: QRect, launcher=None, *,
                 window_hwnd: Optional[int] = None, window_title: str = ""):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self._launcher = launcher
        self.window_hwnd = window_hwnd
        self.window_title = window_title
        self.setAttribute(Qt.WA_TranslucentBackground, False)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.region = region
        self._proc: Optional[QProcess] = None
        self._concat_proc: Optional[QProcess] = None
        self._out_path: Optional[str] = None
        self._segment_path: Optional[str] = None
        self._segment_paths: list[str] = []
        self._concat_list_path: Optional[str] = None
        self._recording = False
        self._paused = False
        self._pause_requested = False
        self._stop_requested = False
        self._finalizing = False
        self._done = False
        self._elapsed_total = 0.0
        self._segment_t0 = 0.0
        self._audio_inputs_override: Optional[list[tuple[str, float]]] = None
        self._input_overlay: Optional[RecordingInputOverlay] = None
        self._record_settings = load_recording_settings()
        self._devices = list_dshow_audio()

        root = QHBoxLayout(self)
        root.setContentsMargins(10, 6, 10, 6)
        root.setSpacing(8)
        if self.window_hwnd:
            self.setToolTip("Запись окна: " + self.window_title)
            root.addWidget(QLabel("▣ " + (self.window_title[:35] or "Окно"), self))

        self.audio_combo = QComboBox(self)
        self.audio_combo.addItem("Без звука", ("none", None))
        sysdev = guess_system_audio(self._devices)
        if sysdev:
            self.audio_combo.addItem("Системный звук", ("system", sysdev))
        for device in self._devices:
            if device != sysdev:
                self.audio_combo.addItem(f"Микрофон: {device}", ("mic", device))
        root.addWidget(self.audio_combo)

        self.audio_settings_btn = QPushButton("Звук…", self)
        self.audio_settings_btn.clicked.connect(self._open_audio_settings)
        root.addWidget(self.audio_settings_btn)

        self.fps_combo = QComboBox(self)
        self.fps_combo.setObjectName("np_rec_fps")
        self.fps_combo.setToolTip("Частота кадров записи. 60 FPS требует больше ресурсов.")
        for fps in _RECORD_FPS:
            self.fps_combo.addItem(f"{fps} FPS", fps)
        self.fps_combo.setCurrentIndex(
            self.fps_combo.findData(self._record_settings["fps"]))
        root.addWidget(self.fps_combo)

        self.quality_combo = QComboBox(self)
        self.quality_combo.setObjectName("np_rec_quality")
        self.quality_combo.setToolTip(
            "Высокое качество — больший файл и нагрузка; компактное — меньший файл.")
        for name, key in (
                ("Стандартное", "standard"), ("Высокое", "high"),
                ("Компактное", "compact")):
            self.quality_combo.addItem(name, key)
        self.quality_combo.setCurrentIndex(
            self.quality_combo.findData(self._record_settings["quality"]))
        root.addWidget(self.quality_combo)

        self.input_overlay_check = QCheckBox("Клики и сочетания", self)
        self.input_overlay_check.setToolTip(
            "Показывает круги кликов и названия сочетаний клавиш в записи области. "
            "Текст вводимых символов не записывается.")
        self.input_overlay_check.setChecked(self._record_settings["show_actions"])
        if self.window_hwnd:
            self.input_overlay_check.setEnabled(False)
            self.input_overlay_check.setToolTip(
                "Подсветка кликов и сочетаний доступна при записи области экрана.")
        root.addWidget(self.input_overlay_check)
        self.mouse_check = QCheckBox("Курсор", self)
        self.mouse_check.setObjectName("np_rec_mouse")
        self.mouse_check.setChecked(self._record_settings["show_mouse"])
        self.mouse_check.setToolTip("Включить или скрыть курсор в видеозаписи")
        root.addWidget(self.mouse_check)
        for control in (
                self.fps_combo, self.quality_combo, self.input_overlay_check,
                self.mouse_check):
            if isinstance(control, QComboBox):
                control.currentIndexChanged.connect(self._save_video_settings)
            else:
                control.toggled.connect(self._save_video_settings)

        self.time_lbl = QLabel("00:00", self)
        self.time_lbl.setStyleSheet("font-weight:bold; min-width:44px;")
        root.addWidget(self.time_lbl)
        self.start_btn = QPushButton("● Старт", self)
        self.start_btn.clicked.connect(self._on_start)
        root.addWidget(self.start_btn)
        self.pause_btn = QPushButton("Ⅱ Пауза", self)
        self.pause_btn.setEnabled(False)
        self.pause_btn.clicked.connect(self._toggle_pause)
        root.addWidget(self.pause_btn)
        self.cancel_btn = QPushButton("✕", self)
        self.cancel_btn.setFixedWidth(28)
        self.cancel_btn.clicked.connect(self._on_cancel)
        root.addWidget(self.cancel_btn)

        self.setStyleSheet(
            "QWidget{background:#202124;color:#eee;border-radius:8px;}"
            "QPushButton{background:#3c4043;border:none;padding:4px 10px;border-radius:6px;}"
            "QPushButton:hover{background:#5f6368;}"
            "QComboBox{background:#3c4043;border:none;padding:3px 6px;border-radius:6px;}"
            "QCheckBox{spacing:4px;}")
        self._tick = QTimer(self)
        self._tick.setInterval(250)
        self._tick.timeout.connect(self._update_time)
        self.adjustSize()
        self._place()

    def _place(self) -> None:
        """Панель ставится ВНЕ области, чтобы не попасть в кадр."""
        self.adjustSize()
        w, h = self.width(), self.height()
        screen = QGuiApplication.screenAt(self.region.center()) or QGuiApplication.primaryScreen()
        geo = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)
        x = self.region.center().x() - w // 2
        y = self.region.top() - h - 8
        if y < geo.top():
            y = self.region.bottom() + 8
        self.move(max(geo.left(), min(x, geo.right() - w)),
                  max(geo.top(), min(y, geo.bottom() - h)))

    def _open_audio_settings(self) -> None:
        dialog = AudioSettingsDialog(self._devices, self, self._audio_inputs_override)
        if dialog.exec() == QDialog.Accepted:
            self._audio_inputs_override = dialog.selected_inputs()

    def _video_settings(self) -> dict:
        return {
            "fps": self.fps_combo.currentData(),
            "quality": self.quality_combo.currentData(),
            "show_actions": self.input_overlay_check.isChecked(),
            "show_mouse": self.mouse_check.isChecked(),
        }

    def _save_video_settings(self, *_unused) -> None:
        settings = self._video_settings()
        if save_recording_settings(settings):
            self._record_settings = settings

    def _build_segment_command(self, output: str) -> list[str]:
        mode, device = self.audio_combo.currentData()
        audio_inputs = self._audio_inputs_override
        settings = self._video_settings()
        fps = settings["fps"]
        quality = settings["quality"]
        if self.window_hwnd:
            return build_window_record_cmd(
                output, self.window_hwnd, fps, mode, device,
                draw_mouse=settings["show_mouse"],
                audio_inputs=audio_inputs, quality=quality)
        return build_record_cmd(
            output, self.region, fps, mode, device,
            draw_mouse=settings["show_mouse"],
            audio_inputs=audio_inputs, quality=quality)

    def _start_segment(self) -> bool:
        if self.window_hwnd and not recordable_window_is_ready(self.window_hwnd):
            QMessageBox.warning(self, "Окно недоступно",
                                "Выбранное окно закрыто или свёрнуто. Разверни его и выбери заново.")
            return False
        segment = _rec_tmp_dir() / (
            f"record_segment_{uuid.uuid4().hex}.mp4")
        self._segment_path = str(segment)
        cmd = self._build_segment_command(self._segment_path)
        proc = QProcess(self)
        if sys.platform.startswith("win"):
            try:
                proc.setCreateProcessArgumentsModifier(
                    lambda args: setattr(args, "flags", args.flags | _CREATE_NO_WINDOW))
            except Exception:
                pass
        proc.setProgram(cmd[0])
        proc.setArguments(cmd[1:])
        proc.finished.connect(self._on_proc_finished)
        proc.errorOccurred.connect(self._on_proc_error)
        self._proc = proc
        log.info("REC segment start: %s", " ".join(cmd))
        proc.start()
        if not proc.waitForStarted(4000):
            error = proc.errorString()
            log.error("REC ffmpeg failed to start: %s", error)
            proc.deleteLater()
            self._proc = None
            self._segment_path = None
            QMessageBox.warning(self, "Ошибка", f"Не удалось запустить ffmpeg:\n{error}")
            return False
        self._recording = True
        self._paused = False
        self._segment_t0 = time.monotonic()
        self._tick.start()
        if self.input_overlay_check.isChecked() and not self.window_hwnd:
            self._input_overlay = RecordingInputOverlay(self.region)
            self._input_overlay.start()
        self.pause_btn.setText("Ⅱ Пауза")
        self.pause_btn.setEnabled(True)
        self.audio_combo.setEnabled(False)
        self.audio_settings_btn.setEnabled(False)
        self.input_overlay_check.setEnabled(False)
        self.fps_combo.setEnabled(False)
        self.quality_combo.setEnabled(False)
        self.mouse_check.setEnabled(False)
        if self._launcher is not None:
            try:
                self._launcher.set_recording_active(True, self)
            except Exception:
                pass
        return True

    def _on_start(self) -> None:
        if not ffmpeg_path():
            QMessageBox.warning(self, "ffmpeg не найден",
                                "Положи ffmpeg.exe в папку Data рядом с программой.")
            return
        if self.window_hwnd and not recordable_window_is_ready(self.window_hwnd):
            QMessageBox.warning(
                self, "Окно недоступно",
                "Выбранное окно закрыто или свёрнуто. Разверни его и выбери заново.")
            return
        stamp = time.strftime("%Y-%m-%d_%H-%M-%S")
        self._out_path = str(_recordings_dir() /
                             f"rec_{stamp}_{time.time_ns() % 1_000_000_000:09d}.mp4")
        self._segment_paths = []
        self._elapsed_total = 0.0
        self._stop_requested = False
        self._pause_requested = False
        self._finalizing = False
        if not self._start_segment():
            self._out_path = None
            return
        self.start_btn.setText("■ Стоп")
        self.start_btn.clicked.disconnect()
        self.start_btn.clicked.connect(self._on_stop)
        self.start_btn.setStyleSheet("background:#a50e0e;")

    def _stop_overlay(self) -> None:
        if self._input_overlay is not None:
            overlay = self._input_overlay
            self._input_overlay = None
            overlay.stop()

    def _request_segment_stop(self) -> None:
        if self._proc is None or self._proc.state() == QProcess.NotRunning:
            self._on_proc_finished(0, QProcess.NormalExit)
            return
        try:
            self._proc.write(b"q")
            self._proc.closeWriteChannel()
        except Exception:
            pass
        self._kill_timer = QTimer(self)
        self._kill_timer.setSingleShot(True)
        self._kill_timer.timeout.connect(self._force_finish)
        self._kill_timer.start(7000)

    def _toggle_pause(self) -> None:
        if self._recording:
            self._pause_requested = True
            self._recording = False
            self._elapsed_total += max(0.0, time.monotonic() - self._segment_t0)
            self._tick.stop()
            self.pause_btn.setEnabled(False)
            self._stop_overlay()
            self._request_segment_stop()
            return
        if self._paused and not self._done:
            self._paused = False
            if self._start_segment():
                self.pause_btn.setText("Ⅱ Пауза")
            else:
                self._stop_requested = True
                self._finalize_recording()

    def _on_stop(self) -> None:
        if self._done or self._finalizing:
            return
        self._stop_requested = True
        if self._recording:
            self._recording = False
            self._elapsed_total += max(0.0, time.monotonic() - self._segment_t0)
            self._tick.stop()
            self.start_btn.setEnabled(False)
            self.pause_btn.setEnabled(False)
            self._stop_overlay()
            self._request_segment_stop()
        elif self._paused:
            self._paused = False
            self.start_btn.setEnabled(False)
            self.pause_btn.setEnabled(False)
            self._finalize_recording()

    def _force_finish(self) -> None:
        if self._proc and self._proc.state() != QProcess.NotRunning:
            self._proc.kill()

    def _on_cancel(self) -> None:
        self._done = True
        self._recording = False
        self._tick.stop()
        self._stop_overlay()
        for proc in (self._proc, self._concat_proc):
            if proc is not None and proc.state() != QProcess.NotRunning:
                proc.kill()
                proc.waitForFinished(2500)
        paths = list(self._segment_paths)
        if self._segment_path:
            paths.append(self._segment_path)
        if self._out_path:
            paths.append(self._out_path)
        if self._concat_list_path:
            paths.append(self._concat_list_path)
        for value in set(paths):
            try:
                Path(value).unlink(missing_ok=True)
            except OSError:
                pass
        self.cancelled.emit()
        self.close()

    def _on_proc_finished(self, code, status) -> None:
        kill_timer = getattr(self, "_kill_timer", None)
        if kill_timer is not None:
            kill_timer.stop()
        proc = self._proc
        if proc is not None:
            try:
                err_tail = bytes(proc.readAllStandardError()).decode("utf-8", "replace")
            except Exception:
                err_tail = ""
            proc.deleteLater()
        self._proc = None
        segment = self._segment_path
        self._segment_path = None
        if segment and Path(segment).exists() and Path(segment).stat().st_size > 0:
            self._segment_paths.append(segment)
        elif segment:
            log.warning("REC segment missing or empty: %s (code=%s)", segment, code)
        if err_tail:
            log.info("REC segment stderr tail:\n%s", err_tail[-1800:])
        if self._done:
            return
        if self._pause_requested:
            self._pause_requested = False
            if self._stop_requested:
                self._paused = False
                self._finalize_recording()
                return
            self._paused = True
            self.pause_btn.setText("▶ Продолжить")
            self.pause_btn.setEnabled(True)
            self.start_btn.setEnabled(True)
            self._update_time()
            return
        if self._stop_requested:
            self._finalize_recording()
            return
        # FFmpeg завершился самостоятельно — сохранить уже готовые сегменты.
        if self._recording:
            self._elapsed_total += max(0.0, time.monotonic() - self._segment_t0)
        self._recording = False
        self._tick.stop()
        self._stop_requested = True
        self._stop_overlay()
        self._finalize_recording()

    def _finalize_recording(self) -> None:
        if self._finalizing or self._done:
            return
        self._finalizing = True
        self._stop_overlay()
        if not self._segment_paths or not self._out_path:
            self._complete_recording(False, "FFmpeg не создал ни одного пригодного фрагмента.")
            return
        if len(self._segment_paths) == 1:
            try:
                shutil.move(self._segment_paths[0], self._out_path)
                self._segment_paths.clear()
                self._complete_recording(True)
            except OSError as exc:
                self._complete_recording(False, str(exc))
            return
        list_path = _rec_tmp_dir() / f"record_concat_{uuid.uuid4().hex}.txt"
        self._concat_list_path = str(list_path)
        try:
            with open(list_path, "w", encoding="utf-8", newline="\n") as handle:
                for segment in self._segment_paths:
                    escaped = Path(segment).resolve().as_posix().replace("'", "'\\''")
                    handle.write(f"file '{escaped}'\n")
        except OSError as exc:
            self._complete_recording(False, str(exc))
            return
        proc = QProcess(self)
        if sys.platform.startswith("win"):
            try:
                proc.setCreateProcessArgumentsModifier(
                    lambda args: setattr(args, "flags", args.flags | _CREATE_NO_WINDOW))
            except Exception:
                pass
        cmd = [ffmpeg_path(), "-y", "-f", "concat", "-safe", "0",
               "-i", self._concat_list_path, "-c", "copy",
               "-movflags", "+faststart", self._out_path]
        proc.setProgram(cmd[0])
        proc.setArguments(cmd[1:])
        proc.finished.connect(self._on_concat_finished)
        proc.errorOccurred.connect(self._on_concat_error)
        self._concat_proc = proc
        log.info("REC concat: %s", " ".join(cmd))
        proc.start()
        if not proc.waitForStarted(4000):
            self._complete_recording(False, proc.errorString())

    def _on_concat_finished(self, code, status) -> None:
        proc = self._concat_proc
        err = ""
        if proc is not None:
            err = bytes(proc.readAllStandardError()).decode("utf-8", "replace")
            proc.deleteLater()
        self._concat_proc = None
        if err:
            log.info("REC concat stderr tail:\n%s", err[-1800:])
        ok = (status == QProcess.NormalExit and code == 0 and self._out_path
              and Path(self._out_path).exists() and Path(self._out_path).stat().st_size > 0)
        self._complete_recording(bool(ok), "" if ok else "Не удалось объединить фрагменты FFmpeg.")

    def _on_concat_error(self, error) -> None:
        proc = self._concat_proc
        if error == QProcess.FailedToStart and proc is not None:
            self._complete_recording(False, proc.errorString())

    def _complete_recording(self, success: bool, message: str = "") -> None:
        if self._done:
            return
        self._done = True
        self._finalizing = False
        self._tick.stop()
        self._stop_overlay()
        if success and self._out_path and Path(self._out_path).exists():
            for segment in self._segment_paths:
                try:
                    Path(segment).unlink(missing_ok=True)
                except OSError:
                    pass
            self._segment_paths.clear()
            if self._concat_list_path:
                try:
                    Path(self._concat_list_path).unlink(missing_ok=True)
                except OSError:
                    log.debug("Не удалось удалить список склейки записи", exc_info=True)
            log.info("REC finished: path=%s size=%s", self._out_path,
                     Path(self._out_path).stat().st_size)
            self.finished.emit(self._out_path)
        else:
            log.error("REC finalization failed: %s", message)
            if self._out_path:
                try:
                    Path(self._out_path).unlink(missing_ok=True)
                except OSError:
                    pass
            QMessageBox.warning(None, "Запись не удалась",
                                message or "Не удалось сохранить запись.")
            self.cancelled.emit()
        self.close()

    def _on_proc_error(self, err) -> None:
        try:
            log.error("ffmpeg QProcess error: %s (%s)", err,
                      self._proc.errorString() if self._proc else "")
        except Exception:
            log.error("ffmpeg QProcess error: %s", err)

    def _update_time(self) -> None:
        elapsed = self._elapsed_total
        if self._recording:
            elapsed += max(0.0, time.monotonic() - self._segment_t0)
        seconds = int(elapsed)
        self.time_lbl.setText(f"{seconds // 60:02d}:{seconds % 60:02d}")

    def closeEvent(self, event):
        self._stop_overlay()
        try:
            if self._launcher is not None:
                self._launcher.set_recording_active(False, None)
        except Exception:
            pass
        if self in _active_huds:
            _active_huds.remove(self)
        super().closeEvent(event)

# ── виджет рисования «замазок» поверх видео ──────────────────────────────────
class _CensorOverlay(QWidget):
    def __init__(self, parent, get_video_rect: Callable[[], QRectF]):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, False)
        self._get_video_rect = get_video_rect     # видимый прямоугольник видео (letterbox) в px виджета
        self.rects: List[QRectF] = []             # в координатах виджета
        self._drag_from: Optional[QPointF] = None
        self._drag_cur: Optional[QPointF] = None
        self.enabled = False

    def set_enabled(self, flag: bool):
        self.enabled = flag
        self.setCursor(Qt.CrossCursor if flag else Qt.ArrowCursor)
        self.update()

    def mousePressEvent(self, e: QMouseEvent):
        if not self.enabled or e.button() != Qt.LeftButton:
            return
        self._drag_from = e.position()
        self._drag_cur = e.position()
        self.update()

    def mouseMoveEvent(self, e: QMouseEvent):
        if self._drag_from is not None:
            self._drag_cur = e.position()
            self.update()

    def mouseReleaseEvent(self, e: QMouseEvent):
        if self._drag_from is not None and self._drag_cur is not None:
            r = QRectF(self._drag_from, self._drag_cur).normalized()
            if r.width() > 6 and r.height() > 6:
                self.rects.append(r)
            self._drag_from = self._drag_cur = None
            self.update()

    def clear(self):
        self.rects.clear()
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)
        pen = QPen(QColor(255, 60, 60), 2, Qt.DashLine)
        for r in self.rects:
            p.setPen(pen)
            p.setBrush(QColor(255, 60, 60, 40))
            p.drawRect(r)
        if self._drag_from is not None and self._drag_cur is not None:
            p.setPen(QPen(QColor(255, 200, 0), 2, Qt.SolidLine))
            p.setBrush(QColor(255, 200, 0, 30))
            p.drawRect(QRectF(self._drag_from, self._drag_cur).normalized())
        p.end()

    def to_native(self, native_w: int, native_h: int) -> List[dict]:
        """Перевод прямоугольников из координат виджета в нативные пиксели видео."""
        vr = self._get_video_rect()
        if vr.width() < 1 or vr.height() < 1:
            return []
        sx = native_w / vr.width()
        sy = native_h / vr.height()
        out: List[dict] = []
        for r in self.rects:
            nx = int(round((r.left() - vr.left()) * sx))
            ny = int(round((r.top() - vr.top()) * sy))
            nw = int(round(r.width() * sx))
            nh = int(round(r.height() * sy))
            nx = max(0, min(nx, native_w - 2))
            ny = max(0, min(ny, native_h - 2))
            nw = max(2, min(nw, native_w - nx))
            nh = max(2, min(nh, native_h - ny))
            out.append({"x": nx, "y": ny, "w": nw, "h": nh, "mode": "blur"})
        return out


# ── окно редактора видео: превью + обрезка + замазки + аннотации + экспорт ────
def _take_mjpeg_frame(buffer: bytes) -> tuple[bytes | None, bytes]:
    """Extract one complete JPEG from an FFmpeg MJPEG byte stream, bounded to 12 MiB."""
    start = buffer.find(b"\xff\xd8")
    if start == -1:
        return None, buffer[-1:] if buffer.endswith(b"\xff") else b""
    if start:
        buffer = buffer[start:]
    end = buffer.find(b"\xff\xd9", 2)
    if end == -1:
        return None, buffer if len(buffer) <= 12 * 1024 * 1024 else b""
    return buffer[:end + 2], buffer[end + 2:]


def _media_staging_path(destination: str | Path) -> Path:
    """Reserve a same-directory temporary file with the real media extension."""
    target = Path(destination)
    fd, temporary = tempfile.mkstemp(prefix=f".{target.stem}.",
                                     suffix=target.suffix, dir=str(target.parent))
    os.close(fd)
    return Path(temporary)


def _remove_media_temporary(path: Optional[str | Path]) -> None:
    if path:
        try:
            Path(path).unlink(missing_ok=True)
        except OSError:
            log.warning("Cannot remove temporary media: %s", path)


def _commit_media_export(temporary: Path, destination: str | Path) -> None:
    if not temporary.is_file() or temporary.stat().st_size <= 0:
        raise OSError("Не создан выходной файл")
    os.replace(temporary, destination)


class VideoEditorWindow(QMainWindow):
    def __init__(self, video_path: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Редактор видео")
        self.resize(1000, 720)
        self.setWindowIcon(_load_app_icon())
        self.src = video_path
        self._overlay_png: Optional[str] = None
        self._native = probe_media(video_path)
        nw, nh, dur = self._native
        self._native_w = nw or 1920
        self._native_h = nh or 1080
        self._duration_ms = int((dur or 0) * 1000)
        self._in_ms = 0
        self._out_ms = self._duration_ms
        self._export_proc: Optional[QProcess] = None
        self._export_cancelled = False
        self._play_proc: Optional[QProcess] = None
        self._play_buffer = b""
        self._play_origin_ms = 0
        self._play_wall = 0.0
        self._play_timer = QTimer(self)
        self._play_timer.setInterval(100)
        self._play_timer.timeout.connect(self._play_tick)

        self._build_ui()
        self._init_preview()

        # видео сразу в буфер (файлом), как и просили
        put_file_on_clipboard(self.src)
        self.statusBar().showMessage("Записанное видео скопировано в буфер (как файл).", 4000)

    # ── UI ─────────────────────────────────────────────────────────────────────
    def _build_ui(self):
        from PySide6.QtWidgets import QDoubleSpinBox
        central = QWidget(self)
        self.setCentralWidget(central)
        v = QVBoxLayout(central)
        v.setContentsMargins(8, 8, 8, 8)
        v.setSpacing(6)

        self.video_host = QWidget(self)
        self.video_host.setMinimumHeight(360)
        self.video_host.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        v.addWidget(self.video_host, 1)

        # ползунок позиции (перемотка по кадрам через ffmpeg)
        self.pos_slider = QSlider(Qt.Horizontal, self)
        self.pos_slider.setRange(0, max(1, self._duration_ms))
        self.pos_slider.valueChanged.connect(self._on_slider_value)
        self.pos_slider.sliderPressed.connect(self._stop_play)
        self.pos_slider.sliderReleased.connect(self._on_slider_released)
        v.addWidget(self.pos_slider)

        # строка перемотки + обрезка
        row = QHBoxLayout()
        self.play_btn = QPushButton("▶ Воспроизвести", self)
        self.play_btn.setToolTip("Воспроизвести видео прямо в редакторе (без звука, через FFmpeg)")
        self.play_btn.clicked.connect(self._toggle_play)
        row.addWidget(self.play_btn)
        self.frame_btn = QPushButton("⟳ Показать кадр", self)
        self.frame_btn.clicked.connect(self._on_slider_released)
        row.addWidget(self.frame_btn)

        self.time_lbl = QLabel("00:00 / 00:00", self)
        row.addWidget(self.time_lbl)
        row.addStretch(1)

        row.addWidget(QLabel("Начало, с:", self))
        self.in_spin = QDoubleSpinBox(self)
        self.in_spin.setDecimals(1); self.in_spin.setSingleStep(0.5); self.in_spin.setMinimum(0.0)
        self.in_spin.valueChanged.connect(self._on_in_spin)
        row.addWidget(self.in_spin)
        self.set_in_btn = QPushButton("тек.", self)
        self.set_in_btn.setToolTip("Взять начало из позиции ползунка")
        self.set_in_btn.clicked.connect(self._set_in)
        row.addWidget(self.set_in_btn)

        row.addWidget(QLabel("Конец, с:", self))
        self.out_spin = QDoubleSpinBox(self)
        self.out_spin.setDecimals(1); self.out_spin.setSingleStep(0.5); self.out_spin.setMinimum(0.0)
        self.out_spin.valueChanged.connect(self._on_out_spin)
        row.addWidget(self.out_spin)
        self.set_out_btn = QPushButton("тек.", self)
        self.set_out_btn.setToolTip("Взять конец из позиции ползунка")
        self.set_out_btn.clicked.connect(self._set_out)
        row.addWidget(self.set_out_btn)

        self.trim_lbl = QLabel("", self)
        row.addWidget(self.trim_lbl)
        v.addLayout(row)

        # инструменты правок
        row2 = QHBoxLayout()
        self.censor_btn = QPushButton("Замазать область", self)
        self.censor_btn.setCheckable(True)
        self.censor_btn.toggled.connect(self._toggle_censor)
        row2.addWidget(self.censor_btn)
        self.clear_censor_btn = QPushButton("Очистить замазки", self)
        self.clear_censor_btn.clicked.connect(lambda: self.censor.clear())
        row2.addWidget(self.clear_censor_btn)

        self.annot_btn = QPushButton("Аннотации (стрелки/текст…)", self)
        self.annot_btn.clicked.connect(self._open_annotations)
        row2.addWidget(self.annot_btn)
        self.annot_lbl = QLabel("", self)
        row2.addWidget(self.annot_lbl)
        row2.addStretch(1)
        v.addLayout(row2)

        # действия
        row3 = QHBoxLayout()
        row3.addStretch(1)
        self.copy_btn = QPushButton("Копировать в буфер", self)
        self.copy_btn.setToolTip("Применить обрезку/замазки/аннотации и положить готовый файл в буфер")
        self.copy_btn.clicked.connect(self._copy_current)
        row3.addWidget(self.copy_btn)
        self.saveas_btn = QPushButton("Сохранить…", self)
        self.saveas_btn.setStyleSheet("font-weight:bold;")
        self.saveas_btn.setToolTip("Применить правки и сохранить видео в файл")
        self.saveas_btn.clicked.connect(self._save_as)
        row3.addWidget(self.saveas_btn)
        self.gif_btn = QPushButton("Экспорт GIF…", self)
        self.gif_btn.setToolTip("Создать GIF из выбранного фрагмента (до 30 секунд).")
        self.gif_btn.clicked.connect(self._save_gif_as)
        row3.addWidget(self.gif_btn)
        v.addLayout(row3)

        self._refresh_trim_label()

    def _init_preview(self):
        # Без QtMultimedia (его WMF-бэкенд на Windows роняет процесс).
        # Превью — кадр, извлечённый ffmpeg; перемотка — ползунком.
        self._last_pm = None
        lay = QVBoxLayout(self.video_host)
        lay.setContentsMargins(0, 0, 0, 0)
        self.frame_lbl = QLabel(self.video_host)
        self.frame_lbl.setAlignment(Qt.AlignCenter)
        self.frame_lbl.setStyleSheet("background:#111;")
        lay.addWidget(self.frame_lbl)

        self.censor = _CensorOverlay(self.video_host, self._video_display_rect)
        self.censor.setGeometry(self.video_host.rect())
        self.censor.hide()

        self._ensure_duration()
        self.pos_slider.setRange(0, max(1, self._duration_ms))
        self.time_lbl.setText(f"{_fmt(0)} / {_fmt(self._duration_ms)}")
        self._refresh_trim_label()
        QTimer.singleShot(0, lambda: self._show_frame_at(0))

    def _ensure_duration(self):
        if self._duration_ms > 0:
            return
        ff = ffmpeg_path()
        if not ff:
            return
        try:
            r = _run([ff, "-i", self.src], timeout=15.0)
            for line in (r.stderr or "").splitlines():
                s = line.strip()
                if s.startswith("Duration:"):
                    hms = s.split("Duration:", 1)[1].split(",", 1)[0].strip()
                    h, m, sec = hms.split(":")
                    self._duration_ms = int((int(h) * 3600 + int(m) * 60 + float(sec)) * 1000)
                    break
        except Exception:
            pass
        if self._out_ms <= 0 or self._out_ms > self._duration_ms:
            self._out_ms = self._duration_ms

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "censor"):
            self.censor.setGeometry(self.video_host.rect())
        if getattr(self, "_last_pm", None) is not None:
            self._set_preview_pixmap(self._last_pm)

    def _video_display_rect(self) -> QRectF:
        host = self.video_host.rect()
        W, H = host.width(), host.height()
        if self._native_w < 1 or self._native_h < 1 or W < 1 or H < 1:
            return QRectF(host)
        scale = min(W / self._native_w, H / self._native_h)
        dw = self._native_w * scale
        dh = self._native_h * scale
        return QRectF((W - dw) / 2.0, (H - dh) / 2.0, dw, dh)

    def _show_frame_at(self, ms: int):
        self._stop_play()
        ff = ffmpeg_path()
        if not ff:
            return
        poster = str(_rec_tmp_dir() / "preview.png")
        if extract_poster(self.src, max(0, ms) / 1000.0, poster):
            pm = QPixmap(poster)
            if not pm.isNull():
                # если ffprobe не дал размер — берём реальный из кадра
                if not (self._native[0] and self._native[1]) and pm.width() > 0:
                    self._native_w, self._native_h = pm.width(), pm.height()
                self._set_preview_pixmap(pm)

    def _set_preview_pixmap(self, pm):
        self._last_pm = pm
        if pm is None or pm.isNull():
            return
        scaled = pm.scaled(self.video_host.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.frame_lbl.setPixmap(scaled)

    def _toggle_play(self):
        if self._play_proc is not None:
            self._stop_play()
            return
        ff = ffmpeg_path()
        if not ff:
            QMessageBox.warning(self, "Просмотр видео", "Для воспроизведения нужен FFmpeg.")
            return
        start = self.pos_slider.value()
        if self._duration_ms > 0 and start >= self._duration_ms:
            start = 0
        proc = QProcess(self)
        if sys.platform == "win32":
            try:
                proc.setCreateProcessArgumentsModifier(
                    lambda a: setattr(a, "flags", a.flags | _CREATE_NO_WINDOW))
            except Exception:
                pass
        proc.setProcessChannelMode(QProcess.SeparateChannels)
        proc.setProgram(ff)
        proc.setArguments(["-hide_banner", "-loglevel", "error", "-ss", f"{start / 1000:.3f}",
                           "-re", "-i", self.src, "-an", "-vf",
                           "fps=12,scale=1280:-2:force_original_aspect_ratio=decrease",
                           "-c:v", "mjpeg", "-q:v", "5", "-f", "image2pipe", "pipe:1"])
        self._play_buffer = b""
        self._play_origin_ms = start
        self._play_wall = time.monotonic()
        proc.readyReadStandardOutput.connect(self._read_play_frames)
        proc.finished.connect(lambda code, status, source=proc: self._play_finished(source))
        proc.errorOccurred.connect(lambda error, source=proc: self._play_error(source, error))
        self._play_proc = proc
        self.play_btn.setText("⏸ Пауза")
        self._play_timer.start()
        proc.start()

    def _read_play_frames(self):
        proc = self._play_proc
        if proc is None:
            return
        self._play_buffer += bytes(proc.readAllStandardOutput())
        frame_count = 0
        while frame_count < 10:
            frame, self._play_buffer = _take_mjpeg_frame(self._play_buffer)
            if frame is None:
                break
            pm = QPixmap()
            if pm.loadFromData(frame, "JPG"):
                self._set_preview_pixmap(pm)
            frame_count += 1
        if len(self._play_buffer) > 12 * 1024 * 1024:
            self._play_buffer = b""

    def _play_tick(self):
        if self._play_proc is None:
            self._play_timer.stop()
            return
        current = self._play_origin_ms + int((time.monotonic() - self._play_wall) * 1000)
        if self._duration_ms > 0 and current >= self._duration_ms:
            current = self._duration_ms
            self._stop_play()
        self.pos_slider.blockSignals(True)
        self.pos_slider.setValue(current)
        self.pos_slider.blockSignals(False)
        self._on_slider_value(current)

    def _stop_play(self):
        proc, self._play_proc = self._play_proc, None
        self._play_timer.stop()
        if hasattr(self, "play_btn"):
            self.play_btn.setText("▶ Воспроизвести")
        self._play_buffer = b""
        if proc is not None and proc.state() != QProcess.NotRunning:
            proc.kill()
            proc.waitForFinished(1500)

    def _play_finished(self, source):
        if source is not self._play_proc:
            return
        self._play_tick()
        self._stop_play()

    def _play_error(self, source, error):
        if source is not self._play_proc or error != QProcess.FailedToStart:
            return
        self._stop_play()
        self.statusBar().showMessage("FFmpeg не запустился. Проверь наличие ffmpeg.exe.", 5000)

    def _on_slider_value(self, ms: int):
        self.time_lbl.setText(f"{_fmt(ms)} / {_fmt(self._duration_ms)}")

    def _on_slider_released(self):
        self._show_frame_at(self.pos_slider.value())

    def _current_ms(self) -> int:
        return int(self.pos_slider.value())

    # ── обрезка ───────────────────────────────────────────────────────────────
    def _set_in(self):
        self._in_ms = min(self._current_ms(), max(0, self._out_ms - 100))
        self._refresh_trim_label()

    def _set_out(self):
        self._out_ms = max(self._current_ms(), self._in_ms + 100)
        self._refresh_trim_label()

    def _sync_spins(self):
        dur = max(0.1, self._duration_ms / 1000.0)
        for sp in (self.in_spin, self.out_spin):
            sp.blockSignals(True); sp.setMaximum(dur)
        self.in_spin.setValue(self._in_ms / 1000.0)
        self.out_spin.setValue(self._out_ms / 1000.0)
        for sp in (self.in_spin, self.out_spin):
            sp.blockSignals(False)

    def _on_in_spin(self, sec: float):
        self._in_ms = int(sec * 1000)
        if self._in_ms > self._out_ms - 100:
            self._out_ms = min(self._duration_ms, self._in_ms + 100)
        self._refresh_trim_label()
        self._show_frame_at(self._in_ms)

    def _on_out_spin(self, sec: float):
        self._out_ms = int(sec * 1000)
        if self._out_ms < self._in_ms + 100:
            self._in_ms = max(0, self._out_ms - 100)
        self._refresh_trim_label()
        self._show_frame_at(self._out_ms)

    def _refresh_trim_label(self):
        self.trim_lbl.setText(f"Обрезка: {_fmt(self._in_ms)} → {_fmt(self._out_ms)}")
        if hasattr(self, "in_spin"):
            self._sync_spins()

    # ── замазки ───────────────────────────────────────────────────────────────
    def _toggle_censor(self, on: bool):
        self.censor.setVisible(on)
        self.censor.raise_()
        self.censor.set_enabled(on)

    # ── аннотации через штатный редактор изображений на постер-кадре ─────────────
    def _open_annotations(self):
        poster = str(_rec_tmp_dir() / "poster.png")
        if not extract_poster(self.src, self._current_ms() / 1000.0, poster):
            QMessageBox.warning(self, "Аннотации", "Не удалось получить кадр.")
            return
        img = QImage(poster)
        if img.isNull():
            return

        ed = EditorWindow(img, self)
        ed.setAttribute(Qt.WA_DeleteOnClose, True)  # не копить закрытые редакторы в памяти
        # добавляем действие «применить к видео», забирающее прозрачный оверлей
        act = QAction("✔ Применить к видео", ed)
        act.setShortcut(QKeySequence("Ctrl+Return"))

        def apply_overlay():
            view = ed.view
            if not hasattr(view, "render_overlay_only"):
                QMessageBox.warning(ed, "Оверлей",
                                    "В CanvasView не хватает метода render_overlay_only "
                                    "(добавь патч из инструкции).")
                return
            ov = view.render_overlay_only()
            out = str(_rec_tmp_dir() / f"overlay_{uuid.uuid4().hex}.png")
            if ov.save(out, "PNG"):
                self._overlay_png = out
                self.annot_lbl.setText("аннотации: применены ✓")
            # Аннотации ушли в видео — не спрашиваем «сохранить картинку?» при закрытии.
            view.mark_clean()
            ed.close()

        act.triggered.connect(apply_overlay)
        mb = ed.menuBar()
        m = mb.addMenu("Видео")
        m.addAction(act)
        ed.show()
        ed.activateWindow()

    # ── выгрузка ────────────────────────────────────────────────────────────────
    def _has_edits(self) -> bool:
        return bool(self.censor.rects) or bool(self._overlay_png) \
            or self._in_ms > 0 or (0 < self._out_ms < self._duration_ms)

    def _copy_current(self):
        # без правок — копируем исходник; с правками — предлагаем экспорт
        if self._has_edits() and (self.censor.rects or self._overlay_png):
            self._export(after=lambda p: put_file_on_clipboard(p))
            return
        # только обрезка → быстрый безпотерьный рез во временный файл
        if self._in_ms > 0 or (0 < self._out_ms < self._duration_ms):
            self._export(after=lambda p: put_file_on_clipboard(p))
            return
        put_file_on_clipboard(self.src)
        self.statusBar().showMessage("Скопировано в буфер (файл).", 3000)

    def _save_as(self):
        folder = QStandardPaths.writableLocation(QStandardPaths.MoviesLocation) or str(Path.home())
        default = str(Path(folder) / f"Recording_{time.strftime('%Y-%m-%d_%H-%M-%S')}.mp4")
        path, selected_filter = QFileDialog.getSaveFileName(
            self, "Сохранить запись", default, "MP4 (*.mp4);;GIF (*.gif)")
        if not path:
            return
        if path.casefold().endswith(".gif") or "GIF" in selected_filter:
            if not path.casefold().endswith(".gif"):
                path += ".gif"
            self._export_gif(path)
            return
        if not path.casefold().endswith(".mp4"):
            path += ".mp4"
        if self._has_edits():
            self._export(dst=path, after=lambda p: self.statusBar().showMessage(
                f"Сохранено: {p}", 5000))
        else:
            temporary = None
            try:
                temporary = _media_staging_path(path)
                shutil.copyfile(self.src, temporary)
                _commit_media_export(temporary, path)
                self.statusBar().showMessage(f"Сохранено: {path}", 5000)
            except OSError as ex:
                QMessageBox.warning(self, "Ошибка", str(ex))
            finally:
                _remove_media_temporary(temporary)

    def _save_gif_as(self) -> None:
        folder = QStandardPaths.writableLocation(QStandardPaths.MoviesLocation) or str(Path.home())
        default = str(Path(folder) / f"Recording_{time.strftime('%Y-%m-%d_%H-%M-%S')}.gif")
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт GIF", default, "GIF (*.gif)")
        if path:
            if not path.casefold().endswith(".gif"):
                path += ".gif"
            self._export_gif(path)

    def _export_gif(self, destination: str) -> None:
        t_in = self._in_ms / 1000.0
        t_out = (self._out_ms if self._out_ms > 0 else self._duration_ms) / 1000.0
        if t_out - t_in > 30.0:
            QMessageBox.information(
                self, "Экспорт GIF",
                "Для сохранения небольшого GIF выберите фрагмент продолжительностью до 30 секунд.")
            return
        if self._has_edits():
            temporary = str(_rec_tmp_dir() / f"gif_source_{uuid.uuid4().hex}.mp4")
            self._export(dst=temporary,
                         after=lambda prepared: self._convert_to_gif(
                             prepared, destination, 0.0, t_out - t_in,
                             cleanup_source=temporary))
        else:
            self._convert_to_gif(self.src, destination, t_in, t_out)

    def _convert_to_gif(self, source: str, destination: str,
                        t_in: float, t_out: float,
                        cleanup_source: Optional[str] = None) -> None:
        self._run_media_export(
            destination, lambda temp: build_gif_export_cmd(source, temp, t_in, t_out),
            "Экспорт GIF", "Создание GIF…", "GIF сохранён", cleanup_source=cleanup_source)

    def _export(self, dst: Optional[str] = None, after: Optional[Callable[[str], None]] = None):
        if isinstance(dst, bool):   # clicked may supply the checked(bool) argument
            dst = None
        if dst is None:
            dst = str(_rec_tmp_dir() / f"export_{uuid.uuid4().hex}.mp4")
        censors = self.censor.to_native(self._native_w, self._native_h)
        t_in = self._in_ms / 1000.0
        t_out = (self._out_ms if self._out_ms > 0 else self._duration_ms) / 1000.0
        self._run_media_export(
            dst, lambda temp: build_export_cmd(self.src, temp, t_in, t_out,
                                               censors, self._overlay_png,
                                               (self._native_w, self._native_h)),
            "Экспорт", "Обработка видео (ffmpeg)…", "Готово",
            after=after or put_file_on_clipboard)

    def _run_media_export(self, destination: str, build: Callable[[str], list[str]],
                          title: str, progress: str, success_label: str,
                          after: Optional[Callable[[str], None]] = None,
                          cleanup_source: Optional[str] = None) -> None:
        # Keep a single active process for both MP4 and GIF. A successful
        # intermediate MP4 may immediately start GIF conversion.
        if self._export_proc is not None:
            _remove_media_temporary(cleanup_source)
            return
        temporary = None
        try:
            if not ffmpeg_path():
                raise OSError("ffmpeg.exe не найден.")
            temporary = _media_staging_path(destination)
            cmd = build(str(temporary))
            if not cmd or not cmd[0]:
                raise OSError("Не удалось подготовить команду ffmpeg")
        except (OSError, ValueError, RuntimeError) as error:
            _remove_media_temporary(temporary)
            _remove_media_temporary(cleanup_source)
            QMessageBox.warning(self, title, str(error))
            return

        buttons = (getattr(self, "copy_btn", None), getattr(self, "saveas_btn", None),
                   getattr(self, "gif_btn", None))
        for button in buttons:
            if button is not None:
                button.setEnabled(False)
        self.statusBar().showMessage(progress)
        proc = QProcess(self)
        if sys.platform.startswith("win"):
            try:
                proc.setCreateProcessArgumentsModifier(
                    lambda args: setattr(args, "flags", args.flags | _CREATE_NO_WINDOW))
            except Exception:
                pass
        proc.setProgram(cmd[0])
        proc.setArguments(cmd[1:])
        self._export_proc = proc
        self._export_cancelled = False

        def settle(ok: bool, error: str = ""):
            if self._export_proc is not proc:
                return
            cancelled = self._export_cancelled
            if ok and not cancelled:
                try:
                    _commit_media_export(temporary, destination)
                except OSError as exc:
                    ok = False
                    error = str(exc)
            _remove_media_temporary(temporary)
            _remove_media_temporary(cleanup_source)
            self._export_proc = None
            proc.deleteLater()
            for button in buttons:
                if button is not None:
                    button.setEnabled(True)
            if cancelled:
                self.statusBar().clearMessage()
                return
            if ok:
                self.statusBar().showMessage(f"{success_label}: {destination}", 6000)
                if after:
                    after(destination)
            else:
                log.error("Media export failed: %s", error[-2000:])
                self.statusBar().clearMessage()
                QMessageBox.warning(self, title, error or "Не удалось выполнить экспорт. См. лог.")

        def finished(code, status):
            ok = status == QProcess.NormalExit and code == 0
            err = "" if ok else bytes(proc.readAllStandardError()).decode("utf-8", "replace")
            settle(ok, "" if ok else "Не удалось выполнить экспорт. См. лог.\n" + err[-500:])

        def failed(error):
            if error == QProcess.FailedToStart:
                settle(False, f"Не удалось запустить ffmpeg:\n{proc.errorString()}")

        proc.finished.connect(finished)
        proc.errorOccurred.connect(failed)
        proc.start()

    def closeEvent(self, e):
        self._stop_play()
        proc = self._export_proc
        if proc is not None and proc.state() != QProcess.NotRunning:
            res = _question_ru(
                self, "Экспорт",
                "Видео ещё обрабатывается. Прервать обработку и закрыть редактор?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if res != QMessageBox.Yes:
                e.ignore()
                return
            # Keep the finished handler connected so both the stage and any
            # intermediate GIF input are removed without publishing a partial file.
            # A nested confirmation dialog may let the first stage finish
            # and start GIF conversion. Re-read the current process.
            proc = self._export_proc
            if proc is not None and proc.state() != QProcess.NotRunning:
                self._export_cancelled = True
                proc.kill()
                if not proc.waitForFinished(2000) and self._export_proc is proc:
                    e.ignore()
                    return
        super().closeEvent(e)

def _fmt(ms: int) -> str:
    s = max(0, int(ms)) // 1000
    return f"{s // 60:02d}:{s % 60:02d}"


# ── точка входа: вызывается из Launcher ──────────────────────────────────────
_active_huds: List["RecordHUD"] = []
_open_video_editors: List[VideoEditorWindow] = []


def _begin_recording(rect: QRect, parent_launcher=None, *,
                     window_hwnd: Optional[int] = None,
                     window_title: str = "") -> None:
    """Панель записи (звук, Старт/Стоп) для области или выбранного окна."""
    hud = RecordHUD(rect, launcher=parent_launcher,
                    window_hwnd=window_hwnd, window_title=window_title)
    _active_huds.append(hud)   # держим ссылку, иначе GC уберёт панель

    def on_done(path: str):
        try:
            ed = VideoEditorWindow(path)
            ed.setAttribute(Qt.WA_DeleteOnClose, True)
            ed.destroyed.connect(lambda *_: _open_video_editors.remove(ed)
                                 if ed in _open_video_editors else None)
            _open_video_editors.append(ed)
            ed.show()
            ed.raise_()
            ed.activateWindow()
            log.info("REC video editor opened for %s", path)
        except Exception:
            tb = traceback.format_exc()
            log.error("REC failed to open video editor:\n%s", tb)
            QMessageBox.critical(None, "Редактор видео",
                                 "Не удалось открыть редактор:\n\n" + tb[-1500:])

    hud.finished.connect(on_done)
    hud.show()
    hud.raise_()
    hud.activateWindow()


def start_screen_recording(parent_launcher=None) -> None:
    """Запись экрана: выделение области сразу в режиме записи."""
    if not ffmpeg_path():
        QMessageBox.warning(None, "ffmpeg не найден",
                            "Для записи экрана нужен ffmpeg.exe в папке Data "
                            "рядом с программой (или в PATH).")
        return
    if parent_launcher is not None:
        parent_launcher.hide()
    QTimer.singleShot(200, lambda: run_capture_flow(SelectionOverlay.MODE_RECORD, parent_launcher))




# ============================================================
# ОТДЕЛЬНЫЙ ЗНАЧОК В ТРЕЕ
# ============================================================
# Windows различает значки трея по exe. Если скрипт запущен общим
# python.exe/pythonw.exe (например, из Choice), перезапускаем его под своей
# копией NP_Screenshot.exe (их делает make_portable.py в папке Runtime). Нет копии — работаем как есть.

def _relaunch_under_own_exe(exe_name: str = "NP_Screenshot") -> None:
    if sys.platform != "win32" or getattr(sys, "frozen", False):
        return
    current = Path(sys.executable)
    if current.stem.lower() == exe_name.lower():
        return
    target = current.parent / f"{exe_name}.exe"
    if not target.exists():
        return
    cmd = [str(target), str(Path(__file__).resolve()), *sys.argv[1:]]
    try:
        # Выходим из Job Object лаунчера, чтобы он не закрыл нас вместе с собой.
        subprocess.Popen(cmd, cwd=str(Path.cwd()), close_fds=True, creationflags=0x01000000)
    except OSError:
        try:
            subprocess.Popen(cmd, cwd=str(Path.cwd()), close_fds=True)
        except OSError:
            return  # не вышло — работаем под текущим интерпретатором
    raise SystemExit(0)


def main():
    _relaunch_under_own_exe()
    _setup_logging()
    try:
        _cleanup_rec_tmp()
    except Exception:
        log.debug("rec_tmp cleanup failed", exc_info=True)
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("Screenshot Editor")
    app.setWindowIcon(_load_app_icon())
    win = Launcher()
    win.setWindowIcon(_load_app_icon())
    win.hide()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
