#!/usr/bin/env python3
"""Драйвер-центр — проверка и установка драйверов и прошивок.

Оформление в духе Material You: тональные поверхности, скруглённые карточки
и динамическая палитра, которую можно перекрасить одним цветом-семенем.
"""

from __future__ import annotations

import json
import math
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

from PySide6.QtCore import QSettings, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QIcon,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
)
from PySide6.QtWidgets import (
    QApplication,
    QColorDialog,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

APP_NAME = "Драйвер-центр"
APP_ID = "drivercenter"
APP_VERSION = "1.1"
ORG_NAME = "DriverCenter"

SEEDS = (
    ("#6750A4", "Фиолетовый"),
    ("#0B57D0", "Синий"),
    ("#006A6A", "Бирюзовый"),
    ("#386A20", "Зелёный"),
    ("#7D5260", "Розовый"),
    ("#8B5000", "Янтарный"),
    ("#B3261E", "Красный"),
)

GPU_CLASSES = {0x0300, 0x0302, 0x0380}
RELEVANT_CLASSES = {
    0x0300: ("GPU", "Графический адаптер"),
    0x0302: ("GPU", "3D-контроллер"),
    0x0380: ("GPU", "Дисплейный контроллер"),
    0x0280: ("Wi-Fi", "Wi-Fi"),
    0x0200: ("LAN", "Сетевой адаптер"),
    0x0403: ("AUD", "Аудио"),
    0x0401: ("AUD", "Аудио"),
    0x0C03: ("USB", "USB-контроллер"),
    0x0104: ("DSK", "RAID-контроллер"),
    0x0106: ("DSK", "SATA-контроллер"),
    0x0107: ("DSK", "SAS-контроллер"),
    0x0C00: ("FW", "FireWire"),
}

CUPS_PACKAGES = (
    "cups",
    "cups-filters",
    "ghostscript",
    "gsfonts",
    "system-config-printer",
)

FIRMWARE_PATTERNS = (
    re.compile(r"Direct firmware load for (\S+) failed", re.I),
    re.compile(r"firmware: failed to load (\S+)", re.I),
    re.compile(r'Failed to load firmware "?([^"\s]+)', re.I),
    re.compile(r"firmware (\S+) not found", re.I),
    re.compile(r"error -2 while loading (\S+)", re.I),
    re.compile(r"Direct firmware load for (\S+) failed with error", re.I),
)

OPTIONAL_FIRMWARE = ("iwl-debug-yoyo.bin",)
OPTIONAL_FIRMWARE_PREFIXES = ("iwl-debug-",)


# ---------------------------------------------------------------------------
# Цвет: sRGB ⇄ OKLab/OKLCH и палитра Material You
# ---------------------------------------------------------------------------


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _srgb_to_linear(value: float) -> float:
    if value <= 0.04045:
        return value / 12.92
    return ((value + 0.055) / 1.055) ** 2.4


def _linear_to_srgb(value: float) -> float:
    if value <= 0.0031308:
        return 12.92 * value
    return 1.055 * (value ** (1.0 / 2.4)) - 0.055


def _hex_to_rgb(value: str) -> tuple[float, float, float]:
    value = value.lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    try:
        return tuple(int(value[i : i + 2], 16) / 255.0 for i in (0, 2, 4))  # type: ignore[return-value]
    except (ValueError, IndexError):
        return (0.4, 0.3, 0.6)


def _rgb_to_hex(rgb: tuple[float, float, float]) -> str:
    return "#" + "".join(f"{int(round(_clamp(c) * 255)):02x}" for c in rgb)


def _rgb_to_oklch(rgb: tuple[float, float, float]) -> tuple[float, float, float]:
    r, g, b = (_srgb_to_linear(c) for c in rgb)
    l_ = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b
    m_ = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
    s_ = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b
    l_ = math.copysign(abs(l_) ** (1.0 / 3.0), l_)
    m_ = math.copysign(abs(m_) ** (1.0 / 3.0), m_)
    s_ = math.copysign(abs(s_) ** (1.0 / 3.0), s_)
    lightness = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    a = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    b2 = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_
    chroma = math.hypot(a, b2)
    hue = math.degrees(math.atan2(b2, a)) % 360.0
    return lightness, chroma, hue


def _oklch_to_hex(lightness: float, chroma: float, hue: float) -> str:
    lightness = _clamp(lightness)
    chroma = max(0.0, chroma)
    angle = math.radians(hue % 360.0)
    while True:
        a = chroma * math.cos(angle)
        b = chroma * math.sin(angle)
        l_ = lightness + 0.3963377774 * a + 0.2158037573 * b
        m_ = lightness - 0.1055613458 * a - 0.0638541728 * b
        s_ = lightness - 0.0894841775 * a - 1.2914855480 * b
        l3, m3, s3 = l_**3, m_**3, s_**3
        r = 4.0767416621 * l3 - 3.3077115913 * m3 + 0.2309699292 * s3
        g = -1.2684380046 * l3 + 2.6097574011 * m3 - 0.3413193965 * s3
        bb = -0.0041960863 * l3 - 0.7034186147 * m3 + 1.7076147010 * s3
        if chroma <= 0 or all(-1e-4 <= v <= 1.0001 for v in (r, g, bb)):
            break
        chroma = max(0.0, chroma - 0.004)
    rgb = tuple(_linear_to_srgb(_clamp(v)) for v in (r, g, bb))
    return _rgb_to_hex(rgb)


def build_scheme(seed: str, dark: bool) -> dict[str, str | bool]:
    lightness, chroma, hue = _rgb_to_oklch(_hex_to_rgb(seed))
    base = max(0.08, chroma)

    def tone(light: float, ratio: float = 1.0, shift: float = 0.0) -> str:
        return _oklch_to_hex(light, base * ratio, hue + shift)

    if dark:
        scheme: dict[str, str | bool] = {
            "primary": tone(0.80, 0.95),
            "on_primary": tone(0.22, 0.55),
            "primary_container": tone(0.32, 0.75),
            "on_primary_container": tone(0.90, 0.50),
            "primary_hover": tone(0.86, 0.95),
            "secondary": tone(0.80, 0.35),
            "on_secondary": tone(0.22, 0.25),
            "secondary_container": tone(0.30, 0.38),
            "secondary_container_hover": tone(0.35, 0.38),
            "on_secondary_container": tone(0.90, 0.28),
            "tertiary": tone(0.80, 0.50, 60.0),
            "on_tertiary": tone(0.22, 0.30, 60.0),
            "tertiary_container": tone(0.32, 0.42, 60.0),
            "on_tertiary_container": tone(0.90, 0.32, 60.0),
            "surface": tone(0.09, 0.12),
            "surface_container_lowest": tone(0.05, 0.10),
            "surface_container_low": tone(0.13, 0.14),
            "surface_container": tone(0.16, 0.16),
            "surface_container_high": tone(0.20, 0.18),
            "surface_container_highest": tone(0.24, 0.20),
            "on_surface": tone(0.93, 0.08),
            "on_surface_variant": tone(0.80, 0.14),
            "outline": tone(0.66, 0.18),
            "outline_variant": tone(0.32, 0.14),
            "inverse_surface": tone(0.93, 0.08),
            "inverse_on_surface": tone(0.18, 0.10),
            "error": _oklch_to_hex(0.80, 0.13, 27.0),
            "on_error": _oklch_to_hex(0.20, 0.08, 27.0),
            "error_container": _oklch_to_hex(0.32, 0.12, 27.0),
            "on_error_container": _oklch_to_hex(0.91, 0.06, 27.0),
        }
    else:
        scheme = {
            "primary": tone(0.42, 1.0),
            "on_primary": tone(0.99, 0.08),
            "primary_container": tone(0.90, 0.45),
            "on_primary_container": tone(0.20, 0.50),
            "primary_hover": tone(0.36, 1.0),
            "secondary": tone(0.42, 0.35),
            "on_secondary": tone(0.99, 0.08),
            "secondary_container": tone(0.90, 0.32),
            "secondary_container_hover": tone(0.86, 0.34),
            "on_secondary_container": tone(0.20, 0.30),
            "tertiary": tone(0.42, 0.50, 60.0),
            "on_tertiary": tone(0.99, 0.08, 60.0),
            "tertiary_container": tone(0.90, 0.28, 60.0),
            "on_tertiary_container": tone(0.20, 0.30, 60.0),
            "surface": tone(0.985, 0.10),
            "surface_container_lowest": tone(1.0, 0.02),
            "surface_container_low": tone(0.965, 0.10),
            "surface_container": tone(0.945, 0.13),
            "surface_container_high": tone(0.925, 0.15),
            "surface_container_highest": tone(0.90, 0.17),
            "on_surface": tone(0.18, 0.15),
            "on_surface_variant": tone(0.40, 0.18),
            "outline": tone(0.58, 0.18),
            "outline_variant": tone(0.85, 0.14),
            "inverse_surface": tone(0.28, 0.12),
            "inverse_on_surface": tone(0.96, 0.08),
            "error": _oklch_to_hex(0.46, 0.19, 27.0),
            "on_error": _oklch_to_hex(0.99, 0.02, 27.0),
            "error_container": _oklch_to_hex(0.90, 0.07, 27.0),
            "on_error_container": _oklch_to_hex(0.22, 0.10, 27.0),
        }
    scheme["is_dark"] = dark
    scheme["seed"] = seed
    return scheme


def build_qss(s: dict[str, str | bool]) -> str:
    return f"""
QWidget {{
    color: {s['on_surface']};
    font-family: "Noto Sans", "Inter", "Roboto", "DejaVu Sans", sans-serif;
    font-size: 14px;
}}
QMainWindow {{ background: {s['surface']}; }}
QWidget#Root {{ background: {s['surface']}; }}
QWidget#ScrollBody {{ background: transparent; }}
QScrollArea {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QDialog {{ background: {s['surface_container_high']}; }}

QFrame#Card {{
    background: {s['surface_container_low']};
    border-radius: 22px;
}}
QFrame#Hero {{
    background: {s['surface_container']};
    border-radius: 22px;
}}
QFrame#Banner {{
    background: {s['secondary_container']};
    border-radius: 18px;
}}
QFrame#ErrorBanner {{
    background: {s['error_container']};
    border-radius: 18px;
}}
QFrame#ErrorBanner QLabel {{ color: {s['on_error_container']}; }}
QFrame#Banner QLabel {{ color: {s['on_secondary_container']}; }}

QLabel {{ background: transparent; }}
QLabel#AppTitle {{ font-size: 26px; font-weight: 800; color: {s['on_surface']}; }}
QLabel#AppSubtitle {{ font-size: 12px; color: {s['on_surface_variant']}; }}
QLabel#DialogTitle {{ font-size: 22px; font-weight: 800; color: {s['on_surface']}; }}
QLabel#SectionTitle {{ font-size: 18px; font-weight: 700; color: {s['on_surface']}; }}
QLabel#CardTitle {{ font-size: 15px; font-weight: 700; color: {s['on_surface']}; }}
QLabel#Muted {{ font-size: 12px; color: {s['on_surface_variant']}; }}
QLabel#Detail {{ font-size: 13px; color: {s['on_surface_variant']}; }}
QLabel#SystemValue {{ font-size: 13px; color: {s['on_surface']}; }}
QLabel#HeroValue {{ font-size: 30px; font-weight: 800; color: {s['on_surface']}; }}
QLabel#HeroLabel {{ font-size: 12px; font-weight: 600; color: {s['on_surface_variant']}; }}
QLabel#HeroValue[tone="err"] {{ color: {s['error']}; }}
QLabel#HeroValue[tone="warn"] {{ color: {s['tertiary']}; }}
QLabel#HeroValue[tone="ok"] {{ color: {s['primary']}; }}
QLabel#Avatar {{
    background: {s['primary_container']};
    color: {s['on_primary_container']};
    border-radius: 16px;
    font-size: 13px;
    font-weight: 800;
}}
QLabel#Avatar[severity="err"] {{
    background: {s['error_container']};
    color: {s['on_error_container']};
}}
QLabel#Avatar[severity="warn"] {{
    background: {s['tertiary_container']};
    color: {s['on_tertiary_container']};
}}
QLabel#Avatar[severity="info"] {{
    background: {s['secondary_container']};
    color: {s['on_secondary_container']};
}}
QLabel#Chip {{
    background: {s['surface_container_highest']};
    color: {s['on_surface_variant']};
    border-radius: 9px;
    padding: 4px 10px;
    font-size: 11px;
    font-weight: 700;
}}
QLabel#Chip[severity="err"] {{
    background: {s['error_container']};
    color: {s['on_error_container']};
}}
QLabel#Chip[severity="warn"] {{
    background: {s['tertiary_container']};
    color: {s['on_tertiary_container']};
}}
QLabel#Chip[severity="info"] {{
    background: {s['secondary_container']};
    color: {s['on_secondary_container']};
}}
QLabel#PackageLabel {{
    background: {s['surface_container_highest']};
    color: {s['on_surface_variant']};
    border-radius: 9px;
    padding: 4px 10px;
    font-size: 11px;
}}
QLabel#ActionItems {{
    background: {s['surface_container_lowest']};
    border: 1px solid {s['outline_variant']};
    border-radius: 14px;
    padding: 12px;
    color: {s['on_surface']};
    font-family: "DejaVu Sans Mono", monospace;
    font-size: 12px;
}}
QLabel#Footer {{ font-size: 12px; color: {s['on_surface_variant']}; }}

QPushButton {{
    background: {s['surface_container_highest']};
    color: {s['on_surface']};
    border: none;
    border-radius: 19px;
    padding: 9px 18px;
    font-size: 13px;
    font-weight: 700;
}}
QPushButton:hover {{ background: {s['surface_container_high']}; }}
QPushButton[kind="filled"] {{
    background: {s['primary']};
    color: {s['on_primary']};
}}
QPushButton[kind="filled"]:hover {{ background: {s['primary_hover']}; }}
QPushButton[kind="tonal"] {{
    background: {s['secondary_container']};
    color: {s['on_secondary_container']};
}}
QPushButton[kind="tonal"]:hover {{ background: {s['secondary_container_hover']}; }}
QPushButton[kind="outlined"] {{
    background: transparent;
    color: {s['primary']};
    border: 1px solid {s['outline']};
}}
QPushButton[kind="outlined"]:hover {{
    background: {s['surface_container_high']};
}}
QPushButton[kind="text"] {{
    background: transparent;
    color: {s['primary']};
    padding: 8px 12px;
}}
QPushButton[kind="text"]:hover {{ background: {s['surface_container_high']}; }}
QPushButton:disabled {{
    background: {s['surface_container_high']};
    color: {s['on_surface_variant']};
}}

QPlainTextEdit#Log {{
    background: {s['surface_container_lowest']};
    border: 1px solid {s['outline_variant']};
    border-radius: 14px;
    padding: 10px;
    color: {s['on_surface']};
    font-family: "DejaVu Sans Mono", monospace;
    font-size: 12px;
    selection-background-color: {s['primary']};
    selection-color: {s['on_primary']};
}}
QProgressBar {{
    background: {s['surface_container_highest']};
    border: none;
    border-radius: 4px;
    height: 8px;
    text-align: center;
    color: transparent;
}}
QProgressBar::chunk {{
    background: {s['primary']};
    border-radius: 4px;
}}

QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: {s['outline_variant']};
    min-height: 32px;
    border-radius: 5px;
}}
QScrollBar::handle:vertical:hover {{ background: {s['outline']}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QScrollBar:horizontal {{
    background: transparent;
    height: 10px;
    margin: 2px;
}}
QScrollBar::handle:horizontal {{
    background: {s['outline_variant']};
    min-width: 32px;
    border-radius: 5px;
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: transparent; }}

QToolTip {{
    background: {s['inverse_surface']};
    color: {s['inverse_on_surface']};
    border: none;
    border-radius: 8px;
    padding: 6px 8px;
}}
QMessageBox {{ background: {s['surface_container_high']}; }}
QMessageBox QLabel {{ color: {s['on_surface']}; }}
"""


# ---------------------------------------------------------------------------
# Системная проверка
# ---------------------------------------------------------------------------


@dataclass
class PciDevice:
    slot: str
    class_id: int
    class_name: str
    name: str
    vendor_id: str
    device_id: str
    subsystem: str = ""
    driver: str = ""
    modules: list[str] = field(default_factory=list)


@dataclass
class Issue:
    kind: str
    title: str
    subtitle: str
    detail: str
    icon: str
    severity: str
    packages: list[str] = field(default_factory=list)
    module: str = ""
    reinstall: bool = False
    status: str = ""
    aur: bool = False
    setup: bool = False


@dataclass
class Report:
    issues: list[Issue] = field(default_factory=list)
    recommendations: list[Issue] = field(default_factory=list)
    system: list[tuple[str, str]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    device_count: int = 0
    relevant_count: int = 0
    module_count: int = 0
    scanned_at: datetime = field(default_factory=datetime.now)
    install_supported: bool = False
    can_install: bool = False
    package_tool: str = ""
    aur_helper: str = ""


@dataclass
class PackageManager:
    kind: str = "unknown"
    label: str = "не найден"
    installed: set[str] = field(default_factory=set)
    available: set[str] | None = None


@dataclass
class PrinterDevice:
    vendor: str
    model: str
    uri: str = ""
    source: str = "usb"

    @property
    def title(self) -> str:
        text = f"{self.vendor} {self.model}".strip()
        return text or "USB-принтер"


@dataclass
class PrinterState:
    devices: list[PrinterDevice] = field(default_factory=list)
    queues: dict[str, str] = field(default_factory=dict)
    models: list[str] = field(default_factory=list)
    cups_installed: bool = False
    cups_running: bool = False


def _env() -> dict[str, str]:
    env = os.environ.copy()
    env["LC_ALL"] = "C"
    env["LANG"] = "C"
    return env


def _run(args: list[str], timeout: float = 10.0) -> tuple[int, str, str]:
    try:
        result = subprocess.run(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            timeout=timeout,
            env=_env(),
        )
        return result.returncode, result.stdout or "", result.stderr or ""
    except subprocess.TimeoutExpired:
        return 124, "", "превышено время ожидания"
    except OSError as exc:
        return 127, "", str(exc)


def _read_text(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _os_release() -> dict[str, str]:
    info: dict[str, str] = {}
    for line in _read_text("/etc/os-release").splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        key, value = line.split("=", 1)
        info[key.strip()] = value.strip().strip('"')
    return info


def _cpu_vendor() -> str:
    text = _read_text("/proc/cpuinfo")
    if "GenuineIntel" in text:
        return "intel"
    if "AuthenticAMD" in text:
        return "amd"
    return ""


def _cpu_model() -> str:
    for line in _read_text("/proc/cpuinfo").splitlines():
        if line.lower().startswith("model name"):
            return line.split(":", 1)[1].strip()
    return platform.processor() or "неизвестно"


def _module_count() -> int:
    return sum(1 for line in _read_text("/proc/modules").splitlines() if line.strip())


def load_packages() -> PackageManager:
    pkg = PackageManager()
    if shutil.which("pacman"):
        pkg.kind = "pacman"
        pkg.label = "pacman (Arch Linux)"
        rc, out, _ = _run(["pacman", "-Qq"], timeout=10)
        if rc == 0:
            pkg.installed = set(out.split())
        rc, out, _ = _run(["pacman", "-Slq"], timeout=12)
        if rc == 0 and out.strip():
            pkg.available = set(out.split())
        return pkg
    if shutil.which("dpkg-query"):
        pkg.kind = "apt"
        pkg.label = "dpkg / apt"
    elif shutil.which("rpm"):
        pkg.kind = "rpm"
        pkg.label = "rpm / dnf"
    elif shutil.which("apk"):
        pkg.kind = "apk"
        pkg.label = "apk (Alpine)"
    return pkg


def _pick_package(candidates: list[str], pkg: PackageManager) -> list[str]:
    if not candidates:
        return []
    if pkg.available is None:
        return [candidates[0]]
    for candidate in candidates:
        if candidate in pkg.available:
            return [candidate]
    return []


def _available_packages(names: tuple[str, ...], pkg: PackageManager) -> list[str]:
    if pkg.available is None:
        return list(names)
    return [name for name in names if name in pkg.available]


def aur_helper() -> str:
    for name in ("yay", "paru", "pikaur", "trizen"):
        if shutil.which(name):
            return name
    return ""


def terminal_launcher(command: list[str]) -> list[str] | None:
    if shutil.which("kitty"):
        return ["kitty", "-e"] + command
    if shutil.which("konsole"):
        return ["konsole", "-e"] + command
    if shutil.which("alacritty"):
        return ["alacritty", "-e"] + command
    if shutil.which("foot"):
        return ["foot"] + command
    if shutil.which("wezterm"):
        return ["wezterm", "start", "--"] + command
    if shutil.which("gnome-terminal"):
        return ["gnome-terminal", "--"] + command
    if shutil.which("xfce4-terminal"):
        joined = " ".join(shlex.quote(part) for part in command)
        return ["xfce4-terminal", "-e", joined]
    if shutil.which("xterm"):
        return ["xterm", "-e"] + command
    return None


def _compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def _same_printer(vendor_a: str, model_a: str, vendor_b: str, model_b: str) -> bool:
    model_a_c = _compact(model_a)
    model_b_c = _compact(model_b)
    if model_a_c and model_b_c:
        if model_a_c not in model_b_c and model_b_c not in model_a_c:
            return False
    elif model_a_c or model_b_c:
        return False
    vendor_a_c = _compact(vendor_a)
    vendor_b_c = _compact(vendor_b)
    if vendor_a_c and vendor_b_c:
        return vendor_a_c in vendor_b_c or vendor_b_c in vendor_a_c
    return True


def _parse_usb_printer_uri(uri: str) -> tuple[str, str]:
    if not uri.lower().startswith("usb://"):
        return "", ""
    rest = uri[len("usb://") :]
    path, _, _query = rest.partition("?")
    vendor, _, model = path.partition("/")
    vendor = unquote(vendor).strip()
    model = unquote(model).strip()
    if not model and vendor:
        return "", vendor
    return vendor, model


def _sysfs_usb_printers() -> list[PrinterDevice]:
    devices: list[PrinterDevice] = []
    base = Path("/sys/bus/usb/devices")
    if not base.exists():
        return devices
    for iface in base.glob("*:*"):
        try:
            iface = iface.resolve()
        except OSError:
            continue
        if _read_text(str(iface / "bInterfaceClass")).strip() != "07":
            continue
        device_dir = iface
        for _ in range(4):
            if (device_dir / "idVendor").exists():
                break
            device_dir = device_dir.parent
        if not (device_dir / "idVendor").exists():
            continue
        vendor_id = _read_text(str(device_dir / "idVendor")).strip()
        product_id = _read_text(str(device_dir / "idProduct")).strip()
        vendor = _read_text(str(device_dir / "manufacturer")).strip() or vendor_id
        model = _read_text(str(device_dir / "product")).strip() or product_id
        devices.append(
            PrinterDevice(vendor=vendor, model=model, source="sysfs")
        )
    return devices


def scan_printer_state(errors: list[str]) -> PrinterState:
    state = PrinterState()
    state.cups_installed = bool(
        shutil.which("lpstat") or shutil.which("lpinfo")
    )
    devices: list[PrinterDevice] = []

    def add_device(candidate: PrinterDevice) -> None:
        for existing in devices:
            if _same_printer(
                existing.vendor,
                existing.model,
                candidate.vendor,
                candidate.model,
            ):
                if not existing.uri and candidate.uri:
                    existing.uri = candidate.uri
                return
        devices.append(candidate)

    lpinfo_ok = False
    if shutil.which("lpinfo"):
        rc, out, _ = _run(["lpinfo", "-v"], timeout=8)
        if rc == 0:
            lpinfo_ok = True
            for line in out.splitlines():
                text = line.strip()
                if not text.startswith("direct usb://"):
                    continue
                uri = text[len("direct ") :]
                vendor, model = _parse_usb_printer_uri(uri)
                if vendor or model:
                    add_device(
                        PrinterDevice(vendor=vendor, model=model, uri=uri)
                    )
        rc, out, _ = _run(["lpinfo", "-m"], timeout=12)
        if rc == 0:
            state.models = [line.strip() for line in out.splitlines() if line.strip()]

    for device in _sysfs_usb_printers():
        add_device(device)
    state.devices = devices

    if shutil.which("lpstat"):
        rc, out, _ = _run(["lpstat", "-r"], timeout=5)
        state.cups_running = rc == 0 and "running" in out.lower()
        rc, out, _ = _run(["lpstat", "-v"], timeout=8)
        if rc == 0:
            for line in out.splitlines():
                text = line.strip()
                if not text.startswith("device for "):
                    continue
                rest = text[len("device for ") :]
                name, separator, uri = rest.partition(": ")
                if separator and name.strip():
                    state.queues[name.strip()] = uri.strip()
    else:
        state.cups_running = lpinfo_ok
    return state


def _queue_ppd(queue: str) -> Path | None:
    for root in ("/etc/cups/ppd", "/run/cups/ppd"):
        path = Path(root) / f"{queue}.ppd"
        if path.is_file():
            return path
    return None


def _uri_matches_device(uri: str, device: PrinterDevice) -> bool:
    vendor, model = _parse_usb_printer_uri(uri)
    if not vendor and not model:
        return False
    return _same_printer(device.vendor, device.model, vendor, model)


def _driver_line_for(
    vendor: str, model: str, models: list[str]
) -> str:
    if not model or not models:
        return ""
    numbers = re.findall(r"\d{2,}", model)
    stop_words = {
        "series",
        "printer",
        "laser",
        "color",
        "mfp",
        "multifunction",
        "multifuncional",
    }
    model_tokens = [
        token
        for token in re.split(r"[^a-z0-9]+", model.lower())
        if len(token) >= 2 and token not in stop_words
    ]
    for line in models:
        lowered = line.lower()
        if numbers:
            if all(number in lowered for number in numbers):
                return line
        elif model_tokens and all(token in lowered for token in model_tokens):
            return line
    return ""


def _printer_driver_candidates(
    vendor: str, model: str
) -> list[tuple[str, str, bool]]:
    text = f"{vendor} {model}".lower()
    if "samsung" in text:
        candidates = [("splix", "aur", True)]
        if "2160" in text:
            candidates.append(("samsung-ml2160", "aur", True))
        candidates += [
            ("samsung-unified-driver", "aur", True),
            ("gutenprint", "official", False),
            ("foomatic-db-ppds", "official", False),
        ]
    elif "brother" in text:
        candidates = [
            ("brlaser", "aur", True),
            ("gutenprint", "official", False),
            ("foomatic-db-ppds", "official", False),
        ]
    elif "epson" in text or "seiko" in text:
        candidates = [
            ("epson-inkjet-printer-escpr", "aur", True),
            ("epson-inkjet-printer-escpr2", "aur", True),
            ("gutenprint", "official", False),
            ("foomatic-db-ppds", "official", False),
        ]
    elif "canon" in text:
        candidates = [
            ("cnijfilter2", "aur", True),
            ("gutenprint", "official", False),
            ("foomatic-db-ppds", "official", False),
        ]
    elif "hewlett" in text or re.search(r"\bhp\b", text):
        candidates = [
            ("hplip", "official", True),
            ("gutenprint", "official", False),
            ("foomatic-db-ppds", "official", False),
        ]
    elif any(
        brand in text
        for brand in ("lexmark", "xerox", "ricoh", "kyocera", "oki")
    ):
        candidates = [
            ("foomatic-db-ppds", "official", False),
            ("gutenprint", "official", False),
        ]
    else:
        candidates = [
            ("gutenprint", "official", False),
            ("foomatic-db", "official", False),
            ("foomatic-db-ppds", "official", False),
            ("foomatic-db-engine", "official", False),
            ("gsfonts", "official", False),
        ]
    seen: set[str] = set()
    result: list[tuple[str, str, bool]] = []
    for package, source, specific in candidates:
        if package in seen:
            continue
        seen.add(package)
        result.append((package, source, specific))
    return result


def _select_printer_driver(
    vendor: str,
    model: str,
    pkg: PackageManager,
    models: list[str],
    can_suggest: bool,
) -> tuple[str, str, list[str], bool]:
    line = _driver_line_for(vendor, model, models)
    if line:
        return line, "", [], False
    if not can_suggest:
        return "", "", [], False
    candidates = _printer_driver_candidates(vendor, model)
    specific = [entry for entry in candidates if entry[2]]
    generic = [entry for entry in candidates if not entry[2]]
    for name, _source, _specific in specific:
        if name in pkg.installed:
            return "", name, [], False
    if not specific:
        for name, _source, _specific in generic:
            if name in pkg.installed:
                return "", name, [], False
    for name, source, _specific in specific:
        if source == "aur":
            return "", "", [name], True
    for name, source, _specific in specific + generic:
        if source != "aur" and (pkg.available is None or name in pkg.available):
            return "", "", [name], False
    for name, source, _specific in candidates:
        if source == "aur":
            return "", "", [name], True
    return "", "", [], False


def _driver_install_hint(packages: list[str], aur: bool) -> str:
    if not packages:
        return ""
    package = packages[0]
    if aur:
        helper = aur_helper()
        if helper:
            return (
                f"Драйвер не установлен. Нужен пакет {package} из AUR — "
                f"откроется терминал с {helper}."
            )
        return (
            f"Драйвер не установлен. Нужен пакет {package} из AUR "
            "(установите yay или paru)."
        )
    return f"Драйвер не установлен. Нужен пакет {package}."


def build_printer_issues(
    state: PrinterState, pkg: PackageManager, can_suggest: bool
) -> list[Issue]:
    issues: list[Issue] = []
    if not state.devices and not state.queues:
        return issues

    if not state.cups_installed:
        packages = (
            _available_packages(CUPS_PACKAGES, pkg) if can_suggest else []
        )
        for device in state.devices:
            issues.append(
                Issue(
                    kind="printer",
                    title=device.title,
                    subtitle="Принтер · USB",
                    detail=(
                        "Принтер подключён, но система печати CUPS не "
                        "установлена. Без CUPS драйвер принтера не может "
                        "работать. После установки включите службу cups: "
                        "sudo systemctl enable --now cups."
                    ),
                    icon="PRN",
                    severity="err",
                    packages=packages,
                    status="нет CUPS",
                )
            )
        return issues

    if not state.cups_running:
        issues.append(
            Issue(
                kind="printer",
                title="Служба CUPS не запущена",
                subtitle="Система печати",
                detail=(
                    "Служба печати CUPS не отвечает, поэтому принтеры и "
                    "драйверы недоступны. Запустите её командой: "
                    "sudo systemctl enable --now cups."
                ),
                icon="PRN",
                severity="warn",
                status="CUPS не запущен",
                setup=True,
            )
        )
        return issues

    for queue, uri in state.queues.items():
        if _queue_ppd(queue) is not None:
            continue
        if uri.lower().startswith("usb://"):
            vendor, model = _parse_usb_printer_uri(uri)
        else:
            vendor, model = "", ""
        title = f"{vendor} {model}".strip() or queue
        line, installed, packages, aur = _select_printer_driver(
            vendor, model, pkg, state.models, can_suggest
        )
        detail = (
            f"В CUPS есть очередь «{queue}», но для неё нет PPD-файла, "
            "то есть драйвер не назначен. "
        )
        if line:
            detail += (
                "Подходящий PPD уже установлен — пересоздайте очередь "
                "в настройках принтера."
            )
            status = "нет PPD"
        elif installed:
            detail += (
                f"Драйвер {installed} установлен, но очередь осталась "
                "без PPD. Пересоздайте её в настройках."
            )
            status = "нет PPD"
        elif packages:
            detail += _driver_install_hint(packages, aur)
            status = "нет драйвера"
        else:
            detail += "Установите драйвер и пересоздайте очередь."
            status = "нет драйвера"
        issues.append(
            Issue(
                kind="printer",
                title=title,
                subtitle=f"Принтер · очередь {queue}",
                detail=detail,
                icon="PRN",
                severity="err",
                packages=packages,
                aur=aur,
                status=status,
                setup=True,
            )
        )

    for device in state.devices:
        if any(
            _uri_matches_device(uri, device)
            for uri in state.queues.values()
        ):
            continue
        line, installed, packages, aur = _select_printer_driver(
            device.vendor, device.model, pkg, state.models, can_suggest
        )
        driver_missing = not line and not installed and bool(packages)
        detail = "Принтер подключён по USB, но в CUPS нет очереди печати. "
        if line:
            detail += (
                "Подходящий PPD уже установлен — добавьте принтер "
                "в настройках."
            )
        elif installed:
            detail += (
                f"Драйвер {installed} установлен, но принтер не настроен — "
                "добавьте его в CUPS."
            )
        elif packages:
            detail += _driver_install_hint(packages, aur)
        else:
            detail += "Установите драйвер и добавьте принтер в CUPS."
        issues.append(
            Issue(
                kind="printer",
                title=device.title,
                subtitle="Принтер · USB",
                detail=detail,
                icon="PRN",
                severity="err" if driver_missing else "warn",
                packages=packages,
                aur=aur,
                status="нет драйвера" if driver_missing else "нужна настройка",
                setup=True,
            )
        )
    return issues


def _parse_pci_line(line: str) -> PciDevice | None:
    match = re.match(
        r"^(\S+)\s+(.+?)\s+\[([0-9a-fA-F]{4})\]:\s*(.*)$", line
    )
    if not match:
        return None
    slot, class_name, class_id, rest = match.groups()
    ids = re.findall(r"\[([0-9a-fA-F]{4}):([0-9a-fA-F]{4})\]", rest)
    vendor_id = ids[0][0].lower() if ids else ""
    device_id = ids[0][1].lower() if ids else ""
    name = re.sub(r"\s*\[[0-9a-fA-F]{4}:[0-9a-fA-F]{4}\]", "", rest)
    name = re.sub(r"\s*\(rev [0-9a-fA-F]+\)", "", name)
    name = re.sub(r"\s+", " ", name).strip()
    return PciDevice(
        slot=slot,
        class_id=int(class_id, 16),
        class_name=class_name.strip(),
        name=name,
        vendor_id=vendor_id,
        device_id=device_id,
    )


def scan_pci(errors: list[str]) -> list[PciDevice]:
    if not shutil.which("lspci"):
        errors.append("Не найден lspci — установите пакет pciutils.")
        return []
    rc, out, err = _run(["lspci", "-k", "-nn"], timeout=10)
    if rc != 0:
        errors.append(f"Не удалось выполнить lspci: {err.strip() or rc}")
        return []
    devices: list[PciDevice] = []
    current: PciDevice | None = None
    for raw in out.splitlines():
        if not raw.strip():
            continue
        if raw[0] not in (" ", "\t"):
            current = _parse_pci_line(raw)
            if current is not None:
                devices.append(current)
            continue
        if current is None:
            continue
        text = raw.strip()
        lowered = text.lower()
        if lowered.startswith("kernel driver in use:"):
            current.driver = text.split(":", 1)[1].strip()
        elif lowered.startswith("kernel modules:"):
            modules = text.split(":", 1)[1].strip()
            current.modules = [m.strip() for m in modules.split(",") if m.strip()]
        elif lowered.startswith("subsystem:"):
            current.subsystem = text.split(":", 1)[1].strip()
    return devices


def _normalize_firmware(name: str) -> str:
    name = name.strip().strip("\"'").rstrip(".,;:")
    for prefix in ("/usr/lib/firmware/", "/lib/firmware/"):
        if name.startswith(prefix):
            name = name[len(prefix) :]
    return name


def _firmware_present(name: str) -> bool:
    if name.startswith("/"):
        bases = [name]
    else:
        bases = [f"/usr/lib/firmware/{name}", f"/lib/firmware/{name}"]
    for base in bases:
        for suffix in ("", ".xz", ".zst", ".gz"):
            if Path(base + suffix).exists():
                return True
    return False


def _match_firmware(line: str) -> str:
    for pattern in FIRMWARE_PATTERNS:
        match = pattern.search(line)
        if match:
            return match.group(1)
    return ""


def scan_firmware(errors: list[str]) -> dict[str, str]:
    sources: list[str] = []
    if shutil.which("dmesg"):
        rc, out, _ = _run(["dmesg"], timeout=6)
        if rc == 0 and out:
            sources.append(out)
    if not sources and shutil.which("journalctl"):
        rc, out, _ = _run(["journalctl", "-k", "-b", "--no-pager"], timeout=10)
        if rc == 0 and out:
            sources.append(out)
    if not sources:
        errors.append(
            "Не удалось прочитать журнал ядра — проверка прошивок пропущена "
            "(нужны права на dmesg или journalctl)."
        )
        return {}
    found: dict[str, str] = {}
    for text in sources:
        for line in text.splitlines():
            lowered = line.lower()
            if "firmware" not in lowered and "while loading" not in lowered:
                continue
            name = _match_firmware(line)
            if not name:
                continue
            name = _normalize_firmware(name)
            if not name or _firmware_present(name):
                continue
            if name in OPTIONAL_FIRMWARE or name.startswith(
                OPTIONAL_FIRMWARE_PREFIXES
            ):
                continue
            found.setdefault(name, re.sub(r"\s+", " ", line).strip())
    return found


def _pick_module(device: PciDevice) -> str:
    if not device.modules:
        return ""
    if device.vendor_id == "10de" and "nvidia" in device.modules:
        return "nvidia"
    return device.modules[0]


def suggest_device_packages(device: PciDevice, pkg: PackageManager) -> list[str]:
    vendor = device.vendor_id
    name = device.name.lower()
    cls = device.class_id
    candidates: list[str] = []
    if cls in GPU_CLASSES:
        if vendor == "10de" or "nvidia" in name:
            candidates = [
                "nvidia-open-dkms",
                "nvidia-dkms",
                "nvidia",
                "linux-firmware-nvidia",
                "linux-firmware",
            ]
        elif vendor in ("1002", "1022") or "amd" in name or "ati" in name:
            candidates = [
                "mesa",
                "xf86-video-amdgpu",
                "linux-firmware-amdgpu",
                "linux-firmware-amd",
                "linux-firmware",
            ]
        elif vendor == "8086" or "intel" in name:
            candidates = [
                "mesa",
                "intel-media-driver",
                "linux-firmware-intel",
                "linux-firmware",
            ]
        else:
            candidates = ["mesa", "linux-firmware"]
    elif cls == 0x0280:
        if vendor == "14e4":
            candidates = [
                "broadcom-wl-dkms",
                "linux-firmware-broadcom",
                "linux-firmware",
            ]
        elif vendor == "10ec":
            candidates = ["linux-firmware-realtek", "linux-firmware"]
        elif vendor == "14c3":
            candidates = ["linux-firmware-mediatek", "linux-firmware"]
        elif vendor == "168c":
            candidates = ["linux-firmware-atheros", "linux-firmware"]
        elif vendor == "8086":
            candidates = ["linux-firmware-intel", "linux-firmware"]
        else:
            candidates = ["linux-firmware"]
    elif cls == 0x0200:
        if vendor == "10ec":
            candidates = ["linux-firmware-realtek", "linux-firmware"]
        elif vendor == "8086":
            candidates = ["linux-firmware-intel", "linux-firmware"]
        else:
            candidates = ["linux-firmware"]
    elif cls in (0x0401, 0x0403):
        candidates = ["sof-firmware", "alsa-ucm-conf", "linux-firmware"]
    elif cls in (0x0104, 0x0106, 0x0107, 0x0C00):
        candidates = ["linux-firmware"]
    return _pick_package(candidates, pkg)


def suggest_firmware_packages(firmware: str, pkg: PackageManager) -> list[str]:
    name = firmware.lower()
    if "regulatory.db" in name:
        return _pick_package(["wireless-regdb"], pkg)
    if "sof" in name:
        return _pick_package(["sof-firmware", "linux-firmware"], pkg)
    if name.startswith("nvidia/") or "nvidia" in name:
        return _pick_package(["linux-firmware-nvidia", "linux-firmware"], pkg)
    if "amdgpu" in name or name.startswith("amdgpu"):
        return _pick_package(
            ["linux-firmware-amdgpu", "linux-firmware-amd", "linux-firmware"], pkg
        )
    if "radeon" in name:
        return _pick_package(["linux-firmware-radeon", "linux-firmware"], pkg)
    if any(
        token in name
        for token in ("iwlwifi", "i915", "intel/", "guc", "huc", "dmc")
    ):
        return _pick_package(["linux-firmware-intel", "linux-firmware"], pkg)
    if "ath" in name:
        return _pick_package(["linux-firmware-atheros", "linux-firmware"], pkg)
    if "brcm" in name or "broadcom" in name:
        return _pick_package(["linux-firmware-broadcom", "linux-firmware"], pkg)
    if "rtl" in name or "rtw" in name or "realtek" in name:
        return _pick_package(["linux-firmware-realtek", "linux-firmware"], pkg)
    if name.startswith("mt") or "mediatek" in name:
        return _pick_package(["linux-firmware-mediatek", "linux-firmware"], pkg)
    if name.startswith("ti/"):
        return _pick_package(["linux-firmware-ti", "linux-firmware"], pkg)
    if "cirrus" in name:
        return _pick_package(["linux-firmware-cirrus", "linux-firmware"], pkg)
    if "marvell" in name:
        return _pick_package(["linux-firmware-marvell", "linux-firmware"], pkg)
    if "mellanox" in name:
        return _pick_package(["linux-firmware-mellanox", "linux-firmware"], pkg)
    if "liquidio" in name:
        return _pick_package(["linux-firmware-liquidio", "linux-firmware"], pkg)
    return _pick_package(["linux-firmware"], pkg)


def _system_info(
    pkg: PackageManager,
    devices: list[PciDevice],
    printer_state: PrinterState | None = None,
) -> list[tuple[str, str]]:
    release = _os_release()
    distro = release.get("PRETTY_NAME") or release.get("NAME") or "неизвестно"
    gpu = next((d for d in devices if d.class_id in GPU_CLASSES), None)
    if gpu:
        gpu_text = f"{gpu.name} — {gpu.driver or 'без драйвера'}"
    else:
        gpu_text = "не найден"
    info = [
        ("Дистрибутив", distro),
        ("Ядро", platform.release()),
        ("Архитектура", platform.machine()),
        ("Процессор", _cpu_model()),
        ("Графический драйвер", gpu_text),
        ("Пакетный менеджер", pkg.label),
        ("PCI-устройств", str(len(devices))),
        ("Модулей загружено", str(_module_count())),
    ]
    if printer_state is not None:
        parts = []
        if printer_state.devices:
            parts.append(f"USB: {len(printer_state.devices)}")
        if printer_state.queues:
            parts.append(f"очередей CUPS: {len(printer_state.queues)}")
        info.append(("Принтеры", " · ".join(parts) if parts else "не найдены"))
    return info


def build_report() -> Report:
    errors: list[str] = []
    pkg = load_packages()
    devices = scan_pci(errors)
    firmware = scan_firmware(errors)
    printer_state = scan_printer_state(errors)
    relevant = [d for d in devices if d.class_id in RELEVANT_CLASSES]
    install_supported = pkg.kind == "pacman"
    can_install = install_supported and (
        os.geteuid() == 0 or shutil.which("pkexec") is not None
    )
    can_suggest = install_supported

    issues: list[Issue] = []
    for device in relevant:
        if device.driver:
            continue
        icon, label = RELEVANT_CLASSES[device.class_id]
        module = _pick_module(device)
        packages = suggest_device_packages(device, pkg) if can_suggest else []
        parts = ["Драйвер не назначен."]
        if device.modules:
            parts.append("В ядре есть модули: " + ", ".join(device.modules) + ".")
            if module:
                parts.append(f"Можно попробовать загрузить модуль {module}.")
        else:
            parts.append("Подходящий модуль ядра не найден.")
        if packages:
            parts.append(f"Возможное решение — установить пакет {packages[0]}.")
        subtitle = f"{label} · {device.slot}"
        if device.vendor_id:
            subtitle += f" · {device.vendor_id}:{device.device_id}"
        issues.append(
            Issue(
                kind="device",
                title=device.name or device.class_name,
                subtitle=subtitle,
                detail=" ".join(parts),
                icon=icon,
                severity="err",
                packages=packages,
                module=module,
                reinstall=bool(packages and packages[0] in pkg.installed),
            )
        )

    for name, line in firmware.items():
        packages = suggest_firmware_packages(name, pkg) if can_suggest else []
        reinstall = bool(packages and packages[0] in pkg.installed)
        detail = "Ядро не смогло загрузить файл прошивки."
        if packages and reinstall:
            detail += (
                f" Пакет {packages[0]} уже установлен — попробуйте "
                "переустановить его."
            )
        elif packages:
            detail += f" Нужен пакет {packages[0]}."
        else:
            detail += " Файл нужно добавить вручную."
        detail += f" Сообщение ядра: {line}"
        issues.append(
            Issue(
                kind="firmware",
                title="Не найдена прошивка",
                subtitle=name,
                detail=detail,
                icon="FW",
                severity="warn",
                packages=packages,
                reinstall=reinstall,
            )
        )

    issues.extend(build_printer_issues(printer_state, pkg, can_suggest))

    recommendations: list[Issue] = []
    if can_suggest:
        ucode_package = {"intel": "intel-ucode", "amd": "amd-ucode"}.get(
            _cpu_vendor(), ""
        )
        if (
            ucode_package
            and ucode_package not in pkg.installed
            and (pkg.available is None or ucode_package in pkg.available)
        ):
            recommendations.append(
                Issue(
                    kind="recommendation",
                    title="Не установлен микрокод процессора",
                    subtitle=ucode_package,
                    detail=(
                        "Пакет с обновлениями микрокода повышает стабильность "
                        "и исправляет ошибки процессора."
                    ),
                    icon="CPU",
                    severity="info",
                    packages=[ucode_package],
                )
            )
        if "linux-firmware" not in pkg.installed:
            recommendations.append(
                Issue(
                    kind="recommendation",
                    title="Не установлен базовый набор прошивок",
                    subtitle="linux-firmware",
                    detail=(
                        "Без него часть устройств может работать неполноценно "
                        "или не определяться."
                    ),
                    icon="FW",
                    severity="info",
                    packages=["linux-firmware"],
                )
            )
        has_wifi = any(d.class_id == 0x0280 for d in devices)
        regulatory_issue = any(
            "regulatory.db" in issue.subtitle for issue in issues
        )
        if (
            has_wifi
            and "wireless-regdb" not in pkg.installed
            and not regulatory_issue
            and (pkg.available is None or "wireless-regdb" in pkg.available)
        ):
            recommendations.append(
                Issue(
                    kind="recommendation",
                    title="Нет базы региональных правил Wi-Fi",
                    subtitle="wireless-regdb",
                    detail=(
                        "Пакет добавляет regulatory.db — без него Wi-Fi может "
                        "работать с ограничениями по странам и каналам."
                    ),
                    icon="Wi-Fi",
                    severity="info",
                    packages=["wireless-regdb"],
                )
            )
        nvidia_installed = any(
            p in pkg.installed
            for p in ("nvidia-open-dkms", "nvidia-dkms", "nvidia")
        )
        if not nvidia_installed:
            for device in devices:
                if (
                    device.class_id in GPU_CLASSES
                    and device.vendor_id == "10de"
                    and device.driver == "nouveau"
                ):
                    packages = suggest_device_packages(device, pkg)
                    recommendations.append(
                        Issue(
                            kind="recommendation",
                            title="NVIDIA: используется nouveau",
                            subtitle=device.name,
                            detail=(
                                "Открытый драйвер nouveau уже работает. Для "
                                "производительности можно поставить "
                                "проприетарный драйвер NVIDIA."
                            ),
                            icon="GPU",
                            severity="info",
                            packages=packages,
                        )
                    )
                    break

    return Report(
        issues=issues,
        recommendations=recommendations,
        system=_system_info(pkg, devices, printer_state),
        errors=errors,
        device_count=len(devices),
        relevant_count=len(relevant),
        module_count=_module_count(),
        scanned_at=datetime.now(),
        install_supported=install_supported,
        can_install=can_install,
        package_tool=pkg.kind,
        aur_helper=aur_helper(),
    )


def report_to_dict(report: Report) -> dict:
    return {
        "scanned_at": report.scanned_at.isoformat(timespec="seconds"),
        "install_supported": report.install_supported,
        "can_install": report.can_install,
        "package_tool": report.package_tool,
        "aur_helper": report.aur_helper,
        "device_count": report.device_count,
        "relevant_count": report.relevant_count,
        "module_count": report.module_count,
        "system": [{"key": k, "value": v} for k, v in report.system],
        "issues": [asdict(issue) for issue in report.issues],
        "recommendations": [asdict(issue) for issue in report.recommendations],
        "errors": report.errors,
    }


# ---------------------------------------------------------------------------
# Установка
# ---------------------------------------------------------------------------


def _admin_prefix() -> list[str] | None:
    if os.geteuid() == 0:
        return []
    if shutil.which("pkexec"):
        return ["pkexec"]
    return None


def build_install_command(packages: list[str], reinstall: bool) -> list[str] | None:
    if not packages or not shutil.which("pacman"):
        return None
    prefix = _admin_prefix()
    if prefix is None:
        return None
    command = prefix + ["pacman", "-S", "--noconfirm"]
    if not reinstall:
        command.append("--needed")
    return command + packages


def build_module_command(module: str) -> list[str] | None:
    if not re.fullmatch(r"[A-Za-z0-9_\-]+", module or ""):
        return None
    if not shutil.which("modprobe"):
        return None
    prefix = _admin_prefix()
    if prefix is None:
        return None
    return prefix + ["modprobe", module]


class ScanWorker(QThread):
    report_ready = Signal(object)

    def run(self) -> None:
        try:
            report = build_report()
        except Exception as exc:  # noqa: BLE001 - показываем ошибку в интерфейсе
            report = Report(errors=[f"Внутренняя ошибка проверки: {exc}"])
        self.report_ready.emit(report)


class CommandWorker(QThread):
    log_line = Signal(str)
    done = Signal(int)

    def __init__(self, command: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.command = command
        self.proc: subprocess.Popen[str] | None = None

    def run(self) -> None:
        try:
            self.proc = subprocess.Popen(
                self.command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                bufsize=1,
                env=_env(),
            )
        except Exception as exc:  # noqa: BLE001
            self.log_line.emit(str(exc))
            self.done.emit(127)
            return
        try:
            if self.proc.stdout is not None:
                for line in self.proc.stdout:
                    self.log_line.emit(line.rstrip("\n"))
            code = self.proc.wait()
        except Exception as exc:  # noqa: BLE001
            self.log_line.emit(str(exc))
            code = self.proc.wait() if self.proc else 127
        self.done.emit(code)

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.terminate()
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Виджеты интерфейса
# ---------------------------------------------------------------------------


def set_prop(widget: QWidget, name: str, value: object) -> None:
    widget.setProperty(name, value)
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)


class Avatar(QLabel):
    def __init__(self, text: str, severity: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("Avatar")
        self.setProperty("severity", severity)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFixedSize(52, 52)


class Chip(QLabel):
    def __init__(self, text: str, severity: str = "neutral", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("Chip")
        self.setProperty("severity", severity)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)


class StatCard(QFrame):
    def __init__(self, label: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Hero")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumHeight(96)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 14, 20, 14)
        layout.setSpacing(2)
        self.value_label = QLabel("—")
        self.value_label.setObjectName("HeroValue")
        self.caption = QLabel(label)
        self.caption.setObjectName("HeroLabel")
        layout.addWidget(self.value_label)
        layout.addWidget(self.caption)
        layout.addStretch(1)

    def set_value(self, value: int, tone: str) -> None:
        self.value_label.setText(str(value))
        set_prop(self.value_label, "tone", tone)


class NoticeCard(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Banner")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(3)
        self.title_label = QLabel("")
        self.title_label.setObjectName("CardTitle")
        self.body_label = QLabel("")
        self.body_label.setObjectName("Muted")
        self.body_label.setWordWrap(True)
        layout.addWidget(self.title_label)
        layout.addWidget(self.body_label)

    def set_text(self, title: str, body: str, error: bool = False) -> None:
        self.title_label.setText(title)
        self.body_label.setText(body)
        self.setObjectName("ErrorBanner" if error else "Banner")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.style().unpolish(self)
        self.style().polish(self)


class CheckBadge(QWidget):
    def __init__(self, scheme: dict[str, str | bool], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.scheme = scheme
        self.setFixedSize(76, 76)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(2, 2, -2, -2)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(str(self.scheme["primary_container"])))
        painter.drawEllipse(rect)
        pen = QPen(QColor(str(self.scheme["on_primary_container"])), 6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
        path = QPainterPath()
        path.moveTo(x + w * 0.30, y + h * 0.52)
        path.lineTo(x + w * 0.44, y + h * 0.67)
        path.lineTo(x + w * 0.72, y + h * 0.34)
        painter.drawPath(path)


class EmptyState(QFrame):
    def __init__(self, scheme: dict[str, str | bool], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 32, 28, 32)
        layout.setSpacing(8)
        layout.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        badge = CheckBadge(scheme)
        layout.addWidget(badge, 0, Qt.AlignmentFlag.AlignHCenter)
        title = QLabel("Проблем не найдено")
        title.setObjectName("SectionTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body = QLabel(
            "Все найденные устройства имеют драйверы, а ядро не сообщает "
            "о нехватке прошивок."
        )
        body.setObjectName("Muted")
        body.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(body)


class IssueCard(QFrame):
    def __init__(
        self,
        issue: Issue,
        scheme: dict[str, str | bool],
        can_install: bool,
        aur_helper_name: str,
        on_install,
        on_module,
        on_setup,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.issue = issue
        self.setObjectName("Card")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 16)
        outer.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(14)
        top.addWidget(Avatar(issue.icon, issue.severity), 0, Qt.AlignmentFlag.AlignTop)
        text = QVBoxLayout()
        text.setSpacing(3)
        title = QLabel(issue.title)
        title.setObjectName("CardTitle")
        title.setWordWrap(True)
        subtitle = QLabel(issue.subtitle)
        subtitle.setObjectName("Muted")
        subtitle.setWordWrap(True)
        text.addWidget(title)
        text.addWidget(subtitle)
        top.addLayout(text, 1)
        severity_text = issue.status or {
            "err": "нет драйвера",
            "warn": "нет прошивки",
            "info": "рекомендация",
        }.get(issue.severity, "заметка")
        chip = Chip(severity_text, issue.severity)
        top.addWidget(chip, 0, Qt.AlignmentFlag.AlignTop)
        outer.addLayout(top)

        detail = QLabel(issue.detail)
        detail.setObjectName("Detail")
        detail.setWordWrap(True)
        outer.addWidget(detail)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        if issue.packages:
            names = ", ".join(issue.packages[:2])
            if len(issue.packages) > 2:
                names += f" +{len(issue.packages) - 2}"
            if issue.aur:
                names += " (AUR)"
            package_label = QLabel("пакет: " + names)
            package_label.setObjectName("PackageLabel")
            actions.addWidget(package_label, 0, Qt.AlignmentFlag.AlignVCenter)
        actions.addStretch(1)
        if issue.setup:
            setup_btn = QPushButton("Настроить")
            setup_btn.setProperty("kind", "tonal")
            setup_btn.clicked.connect(lambda: on_setup(issue))
            actions.addWidget(setup_btn)
        if issue.module and can_install:
            module_btn = QPushButton("Загрузить модуль")
            module_btn.setProperty("kind", "tonal")
            module_btn.setToolTip(f"modprobe {issue.module}")
            module_btn.clicked.connect(lambda: on_module(issue))
            actions.addWidget(module_btn)
        install_allowed = bool(issue.packages) and (
            can_install or issue.aur
        )
        if install_allowed:
            if issue.aur:
                label = "Установить (AUR)"
            else:
                label = "Переустановить" if issue.reinstall else "Установить"
            install_btn = QPushButton(label)
            install_btn.setProperty("kind", "filled")
            if issue.aur:
                tooltip = (
                    f"Откроется терминал с {aur_helper_name}"
                    if aur_helper_name
                    else "Будет показана команда для AUR"
                )
                install_btn.setToolTip(tooltip)
            install_btn.clicked.connect(lambda: on_install(issue))
            actions.addWidget(install_btn)
        if actions.count() > 1:
            outer.addLayout(actions)


class RunDialog(QDialog):
    def __init__(
        self,
        title: str,
        description: str,
        items: list[str],
        command: list[str],
        action_label: str,
        success_text: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.command = command
        self.success_text = success_text
        self.action_label = action_label
        self.succeeded = False
        self.worker: CommandWorker | None = None
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(580)
        self.setMinimumHeight(460)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 22, 24, 20)
        outer.setSpacing(12)

        heading = QLabel(title)
        heading.setObjectName("DialogTitle")
        outer.addWidget(heading)

        desc = QLabel(description)
        desc.setObjectName("Muted")
        desc.setWordWrap(True)
        outer.addWidget(desc)

        items_label = QLabel("• " + "\n• ".join(items))
        items_label.setObjectName("ActionItems")
        items_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        outer.addWidget(items_label)

        self.status = QLabel("")
        self.status.setObjectName("Muted")
        self.status.setWordWrap(True)
        outer.addWidget(self.status)

        self.log = QPlainTextEdit()
        self.log.setObjectName("Log")
        self.log.setReadOnly(True)
        self.log.setPlaceholderText("Журнал выполнения появится здесь.")
        outer.addWidget(self.log, 1)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        self.progress.hide()
        outer.addWidget(self.progress)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.close_btn = QPushButton("Отмена")
        self.close_btn.setProperty("kind", "text")
        self.close_btn.clicked.connect(self.reject)
        self.run_btn = QPushButton(action_label)
        self.run_btn.setProperty("kind", "filled")
        self.run_btn.clicked.connect(self._start)
        buttons.addWidget(self.close_btn)
        buttons.addWidget(self.run_btn)
        outer.addLayout(buttons)

        command_text = " ".join(shlex.quote(part) for part in command)
        self.status.setText("Команда: " + command_text)

    def _start(self) -> None:
        self.run_btn.setEnabled(False)
        self.close_btn.setText("Отмена")
        self.progress.show()
        self.log.clear()
        self.status.setText("Выполняется… Это может занять несколько минут.")
        self.worker = CommandWorker(self.command, self)
        self.worker.log_line.connect(self.log.appendPlainText)
        self.worker.done.connect(self._done)
        self.worker.start()

    def _done(self, code: int) -> None:
        self.progress.hide()
        if code == 0:
            self.succeeded = True
            self.status.setText(self.success_text)
            self.run_btn.hide()
            self.close_btn.setText("Закрыть")
            self.close_btn.setProperty("kind", "filled")
            set_prop(self.close_btn, "kind", "filled")
        else:
            self.status.setText(
                f"Не удалось выполнить команду (код {code}). "
                "Подробности в журнале."
            )
            self.run_btn.setEnabled(True)
            self.run_btn.setText("Повторить")

    def reject(self) -> None:
        if self.worker is not None and self.worker.isRunning():
            self.worker.stop()
            if not self.worker.wait(2500):
                self.worker.terminate()
                self.worker.wait(1000)
        super().reject()


# ---------------------------------------------------------------------------
# Главное окно
# ---------------------------------------------------------------------------


class MainWindow(QMainWindow):
    def __init__(
        self,
        autostart: bool = True,
        persist: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = QSettings(ORG_NAME, APP_ID)
        self.persist = persist
        self.report: Report | None = None
        self.scan_worker: ScanWorker | None = None
        self.seed = str(self.settings.value("seed", SEEDS[0][0]))
        self.mode = str(self.settings.value("mode", "auto"))
        self.scheme = build_scheme(self.seed, self._resolved_dark())
        self.seed_buttons: list[tuple[QPushButton, str]] = []
        self.custom_seed_btn: QPushButton | None = None
        self.aur_packages: list[str] = []
        self.aur_deadline = 0.0
        self.post_scan_note = ""
        self.aur_timer = QTimer(self)
        self.aur_timer.setInterval(3000)
        self.aur_timer.timeout.connect(self._check_aur)

        self.setWindowTitle(APP_NAME)
        self.resize(1080, 820)
        self.setMinimumSize(860, 620)
        self._build_ui()
        self._apply_theme(rebuild=False)
        app = QApplication.instance()
        if app is not None:
            try:
                app.styleHints().colorSchemeChanged.connect(
                    self._on_system_scheme_changed
                )
            except Exception:  # noqa: BLE001 - старые версии Qt
                pass
        if autostart:
            self._start_scan()
        else:
            self.status.setText("Готово к проверке.")

    # -- тема ---------------------------------------------------------------

    def _system_dark(self) -> bool:
        app = QApplication.instance()
        if app is not None:
            try:
                color_scheme = app.styleHints().colorScheme()
                if color_scheme == Qt.ColorScheme.Dark:
                    return True
                if color_scheme == Qt.ColorScheme.Light:
                    return False
            except Exception:  # noqa: BLE001 - старые версии Qt
                pass
            palette = app.palette()
            return palette.color(QPalette.ColorRole.Window).lightness() < 128
        return False

    def _resolved_dark(self) -> bool:
        if self.mode == "dark":
            return True
        if self.mode == "light":
            return False
        return self._system_dark()

    def _apply_theme(self, rebuild: bool = True) -> None:
        self.scheme = build_scheme(self.seed, self._resolved_dark())
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(build_qss(self.scheme))
        labels = {
            "auto": "Тема: авто",
            "light": "Тема: светлая",
            "dark": "Тема: тёмная",
        }
        self.theme_btn.setText(labels.get(self.mode, "Тема: авто"))
        self._refresh_seed_buttons()
        if rebuild and self.report is not None:
            self._render_report(self.report)

    def _refresh_seed_buttons(self) -> None:
        outline = str(self.scheme["outline"])
        on_surface = str(self.scheme["on_surface"])
        for button, color in self.seed_buttons:
            selected = self.seed.lower() == color.lower()
            border = on_surface if selected else "transparent"
            button.setStyleSheet(
                f"QPushButton {{ background: {color}; border: 2px solid {border};"
                " border-radius: 14px; padding: 0; }}"
                f"QPushButton:hover {{ border: 2px solid {outline}; }}"
            )
        if self.custom_seed_btn is not None:
            self.custom_seed_btn.setStyleSheet(
                "QPushButton { background: transparent;"
                f" color: {str(self.scheme['primary'])};"
                f" border: 1px solid {outline}; border-radius: 14px;"
                " padding: 0; font-size: 16px; font-weight: 700; }"
                f"QPushButton:hover {{ background: {str(self.scheme['surface_container_high'])}; }}"
            )

    def _on_system_scheme_changed(self, _scheme: object) -> None:
        if self.mode == "auto":
            self._apply_theme()

    def _cycle_mode(self) -> None:
        order = ["auto", "light", "dark"]
        index = order.index(self.mode) if self.mode in order else 0
        self.mode = order[(index + 1) % len(order)]
        if self.persist:
            self.settings.setValue("mode", self.mode)
        self._apply_theme()

    def _choose_custom_seed(self) -> None:
        color = QColorDialog.getColor(
            QColor(self.seed), self, "Цвет интерфейса"
        )
        if color.isValid():
            self.seed = color.name()
            if self.persist:
                self.settings.setValue("seed", self.seed)
            self._apply_theme()

    def _select_seed(self, color: str) -> None:
        self.seed = color
        if self.persist:
            self.settings.setValue("seed", self.seed)
        self._apply_theme()

    # -- построение интерфейса ---------------------------------------------

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("Root")
        root.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(28, 22, 28, 18)
        outer.setSpacing(16)

        header = QHBoxLayout()
        header.setSpacing(14)
        icon_path = Path(__file__).resolve().with_name("drivercenter.svg")
        icon_label = QLabel()
        if icon_path.exists():
            icon_label.setPixmap(QIcon(str(icon_path)).pixmap(QSize(46, 46)))
        header.addWidget(icon_label, 0, Qt.AlignmentFlag.AlignVCenter)

        titles = QVBoxLayout()
        titles.setSpacing(0)
        title = QLabel(APP_NAME)
        title.setObjectName("AppTitle")
        subtitle = QLabel("Драйверы, прошивки и оборудование · Material You")
        subtitle.setObjectName("AppSubtitle")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        header.addLayout(titles)
        header.addStretch(1)

        self.theme_btn = QPushButton("Тема: авто")
        self.theme_btn.setProperty("kind", "outlined")
        self.theme_btn.clicked.connect(self._cycle_mode)
        header.addWidget(self.theme_btn)

        self.scan_btn = QPushButton("Проверить")
        self.scan_btn.setProperty("kind", "filled")
        self.scan_btn.clicked.connect(self._start_scan)
        header.addWidget(self.scan_btn)
        outer.addLayout(header)

        appearance = QHBoxLayout()
        appearance.setSpacing(8)
        color_label = QLabel("Цвет интерфейса")
        color_label.setObjectName("Muted")
        appearance.addWidget(color_label)
        for color, name in SEEDS:
            button = QPushButton()
            button.setFixedSize(28, 28)
            button.setToolTip(name)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _=False, c=color: self._select_seed(c))
            self.seed_buttons.append((button, color))
            appearance.addWidget(button)
        self.custom_seed_btn = QPushButton("+")
        self.custom_seed_btn.setFixedSize(28, 28)
        self.custom_seed_btn.setToolTip("Свой цвет")
        self.custom_seed_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.custom_seed_btn.clicked.connect(self._choose_custom_seed)
        appearance.addWidget(self.custom_seed_btn)
        appearance.addStretch(1)
        outer.addLayout(appearance)

        self.notice = NoticeCard()
        self.notice.hide()
        outer.addWidget(self.notice)

        hero = QHBoxLayout()
        hero.setSpacing(12)
        self.stat_driver = StatCard("Без драйвера")
        self.stat_firmware = StatCard("Без прошивки")
        self.stat_recommend = StatCard("Рекомендации")
        self.stat_devices = StatCard("PCI-устройств")
        for card in (
            self.stat_driver,
            self.stat_firmware,
            self.stat_recommend,
            self.stat_devices,
        ):
            hero.addWidget(card)
        outer.addLayout(hero)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("Scroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.viewport().setAutoFillBackground(False)
        self.content = QWidget()
        self.content.setObjectName("ScrollBody")
        self.content_layout = QVBoxLayout(self.content)
        self.content_layout.setContentsMargins(0, 0, 8, 0)
        self.content_layout.setSpacing(14)
        self.scroll.setWidget(self.content)
        outer.addWidget(self.scroll, 1)

        footer = QHBoxLayout()
        self.status = QLabel("Готово к проверке.")
        self.status.setObjectName("Footer")
        footer.addWidget(self.status, 1)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        self.progress.setFixedWidth(180)
        self.progress.hide()
        footer.addWidget(self.progress)
        outer.addLayout(footer)

    def _clear_content(self) -> None:
        while self.content_layout.count():
            item = self.content_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()

    def _add_section(
        self,
        title: str,
        count: int | None = None,
        tone: str = "neutral",
        action: tuple[str, object] | None = None,
    ) -> None:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(4, 8, 4, 0)
        layout.setSpacing(8)
        label = QLabel(title)
        label.setObjectName("SectionTitle")
        layout.addWidget(label)
        if count is not None:
            layout.addWidget(Chip(str(count), tone))
        layout.addStretch(1)
        if action is not None:
            action_label, callback = action
            button = QPushButton(action_label)
            button.setProperty("kind", "filled")
            button.clicked.connect(callback)
            layout.addWidget(button)
        self.content_layout.addWidget(row)

    def _add_notice(self, title: str, body: str, error: bool = False) -> None:
        card = NoticeCard()
        card.set_text(title, body, error=error)
        self.content_layout.addWidget(card)

    def _render_report(self, report: Report) -> None:
        driver_issues = [i for i in report.issues if i.kind == "device"]
        printer_driver_issues = [
            i
            for i in report.issues
            if i.kind == "printer"
            and i.status in ("нет драйвера", "нет PPD", "нет CUPS")
        ]
        all_driver_issues = driver_issues + printer_driver_issues
        firmware_issues = [i for i in report.issues if i.kind == "firmware"]
        self.stat_driver.set_value(
            len(all_driver_issues), "err" if all_driver_issues else "ok"
        )
        self.stat_firmware.set_value(
            len(firmware_issues), "warn" if firmware_issues else "ok"
        )
        self.stat_recommend.set_value(
            len(report.recommendations), "warn" if report.recommendations else "ok"
        )
        self.stat_devices.set_value(report.device_count, "ok")

        if not report.install_supported:
            self.notice.set_text(
                "Установка недоступна в этом дистрибутиве",
                "Автоматическая установка пакетов работает в Arch/FurrOS через "
                "pacman. Проверка оборудования и прошивок работает везде.",
            )
            self.notice.show()
        elif not report.can_install:
            self.notice.set_text(
                "Нужны права администратора",
                "Не найден pkexec (polkit). Установите polkit или запустите "
                "программу от root.",
            )
            self.notice.show()
        else:
            self.notice.hide()

        self._clear_content()

        for error in report.errors:
            self._add_notice("Не удалось выполнить часть проверок", error, error=True)

        installable = [
            issue
            for issue in report.issues
            if issue.packages and not issue.aur
        ]
        action = None
        if len(installable) > 1 and report.can_install:
            action = (f"Установить всё ({len(installable)})", self._install_all)
        self._add_section("Требует внимания", len(report.issues), "err", action)
        if report.issues:
            for issue in report.issues:
                self.content_layout.addWidget(
                    IssueCard(
                        issue,
                        self.scheme,
                        report.can_install,
                        report.aur_helper,
                        self._install_issue,
                        self._load_module,
                        self._setup_printer,
                    )
                )
        elif not report.errors:
            self.content_layout.addWidget(EmptyState(self.scheme))

        if report.recommendations:
            self._add_section("Рекомендации", len(report.recommendations), "info")
            for issue in report.recommendations:
                self.content_layout.addWidget(
                    IssueCard(
                        issue,
                        self.scheme,
                        report.can_install,
                        report.aur_helper,
                        self._install_issue,
                        self._load_module,
                        self._setup_printer,
                    )
                )

        self._add_section("Система")
        self.content_layout.addWidget(self._system_card(report))
        self.content_layout.addStretch(1)

    def _system_card(self, report: Report) -> QFrame:
        card = QFrame()
        card.setObjectName("Card")
        card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        grid = QGridLayout(card)
        grid.setContentsMargins(20, 18, 20, 18)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(8)
        for row, (key, value) in enumerate(report.system):
            key_label = QLabel(key)
            key_label.setObjectName("Muted")
            key_label.setAlignment(
                Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft
            )
            value_label = QLabel(value)
            value_label.setObjectName("SystemValue")
            value_label.setWordWrap(True)
            value_label.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
            grid.addWidget(key_label, row, 0)
            grid.addWidget(value_label, row, 1)
        grid.setColumnStretch(1, 1)
        return card

    # -- проверка и действия ------------------------------------------------

    def _scan_running(self) -> bool:
        try:
            return self.scan_worker is not None and self.scan_worker.isRunning()
        except RuntimeError:
            self.scan_worker = None
            return False

    def _start_scan(self) -> None:
        if self._scan_running():
            return
        self.scan_btn.setEnabled(False)
        self.status.setText("Проверяю оборудование и прошивки…")
        self.progress.show()
        self.progress.setRange(0, 0)
        worker = ScanWorker(self)
        worker.report_ready.connect(self._on_report)
        worker.finished.connect(self._on_scan_finished)
        worker.finished.connect(worker.deleteLater)
        self.scan_worker = worker
        worker.start()

    def _on_scan_finished(self) -> None:
        self.progress.hide()
        self.scan_btn.setEnabled(True)
        self.scan_worker = None

    def _on_report(self, report: Report) -> None:
        self.report = report
        self.progress.hide()
        self.scan_btn.setEnabled(True)
        self._render_report(report)
        stamp = report.scanned_at.strftime("%H:%M")
        parts = [
            f"Проверено в {stamp}",
            f"PCI-устройств: {report.device_count}",
            f"модулей: {report.module_count}",
        ]
        if report.errors:
            parts.append(f"ошибок: {len(report.errors)}")
        if self.post_scan_note:
            self.status.setText(self.post_scan_note)
            self.post_scan_note = ""
        else:
            self.status.setText(" · ".join(parts))

    def _install_issue(self, issue: Issue) -> None:
        if issue.aur:
            self._install_aur(issue)
            return
        command = build_install_command(issue.packages, issue.reinstall)
        if command is None:
            self._show_manual_install(issue)
            return
        action = "Переустановка" if issue.reinstall else "Установка"
        dialog = RunDialog(
            f"{action} пакетов",
            "Потребуются права администратора. Пакеты будут установлены "
            "через pacman.",
            issue.packages,
            command,
            "Переустановить" if issue.reinstall else "Установить",
            "Готово. Пакеты установлены.",
            self,
        )
        dialog.exec()
        if dialog.succeeded:
            self._start_scan()

    def _install_all(self) -> None:
        if self.report is None:
            return
        packages: list[str] = []
        reinstall = False
        for issue in self.report.issues:
            if issue.aur:
                continue
            for package in issue.packages:
                if package not in packages:
                    packages.append(package)
            reinstall = reinstall or issue.reinstall
        if not packages:
            return
        command = build_install_command(packages, reinstall)
        if command is None:
            QMessageBox.information(
                self,
                "Ручная установка",
                "Не удалось подготовить команду с правами администратора.\n\n"
                "Выполните в терминале:\n\nsudo pacman -S " + " ".join(packages),
            )
            return
        dialog = RunDialog(
            "Установка всех пакетов",
            "Потребуются права администратора. Пакеты будут установлены "
            "через pacman одним запуском.",
            packages,
            command,
            "Установить всё",
            "Готово. Все пакеты установлены.",
            self,
        )
        dialog.exec()
        if dialog.succeeded:
            self._start_scan()

    def _install_aur(self, issue: Issue) -> None:
        if not issue.packages:
            return
        helper = (self.report.aur_helper if self.report else "") or aur_helper()
        package_text = " ".join(shlex.quote(pkg) for pkg in issue.packages)
        if not helper:
            QMessageBox.information(
                self,
                "Установка из AUR",
                "Пакет находится в AUR, но не найден помощник (yay или paru).\n\n"
                "Установите помощник, затем выполните в терминале:\n\n"
                f"yay -S --needed {package_text}",
            )
            return
        command = [helper, "-S", "--needed"] + issue.packages
        launcher = terminal_launcher(command)
        if launcher is None:
            QMessageBox.information(
                self,
                "Установка из AUR",
                "Не найден терминал. Выполните вручную:\n\n"
                + " ".join(shlex.quote(part) for part in command),
            )
            return
        answer = QMessageBox.question(
            self,
            "Установка из AUR",
            "Пакет находится в AUR — это пользовательский репозиторий, "
            "пакеты в нём собираются на компьютере.\n\n"
            "Откроется терминал с командой:\n"
            + " ".join(shlex.quote(part) for part in command)
            + "\n\nПродолжить?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            subprocess.Popen(
                launcher,
                env=os.environ.copy(),
                start_new_session=True,
            )
        except OSError as exc:
            QMessageBox.warning(
                self,
                "Установка из AUR",
                f"Не удалось запустить терминал: {exc}\n\n"
                + " ".join(shlex.quote(part) for part in command),
            )
            return
        self.status.setText(
            "Установка запущена в терминале. После завершения окно обновится."
        )
        self.aur_packages = list(issue.packages)
        self.aur_deadline = time.monotonic() + 900
        self.aur_timer.start()

    def _check_aur(self) -> None:
        if not self.aur_packages:
            self.aur_timer.stop()
            return
        if not shutil.which("pacman"):
            self.aur_timer.stop()
            self.aur_packages = []
            return
        code, _out, _err = _run(
            ["pacman", "-Qq"] + self.aur_packages, timeout=8
        )
        if code == 0:
            self.aur_timer.stop()
            self.aur_packages = []
            self.post_scan_note = (
                "Драйвер установлен. Нажмите «Настроить», чтобы добавить принтер."
            )
            self._start_scan()
        elif time.monotonic() > self.aur_deadline:
            self.aur_timer.stop()
            self.aur_packages = []
            self.status.setText(
                "Установка из AUR не завершена. Нажмите «Проверить» "
                "после её окончания."
            )

    def _setup_printer(self, _issue: Issue) -> None:
        tool = shutil.which("system-config-printer") or shutil.which(
            "system-config-printer.py"
        )
        if tool:
            try:
                subprocess.Popen(
                    [tool],
                    env=os.environ.copy(),
                    start_new_session=True,
                )
            except OSError as exc:
                QMessageBox.warning(
                    self,
                    "Настройка принтера",
                    f"Не удалось открыть system-config-printer: {exc}",
                )
                return
            self.status.setText(
                "Открыты настройки принтера. После добавления нажмите «Проверить»."
            )
            return
        if shutil.which("xdg-open"):
            subprocess.Popen(
                ["xdg-open", "http://localhost:631"],
                env=os.environ.copy(),
                start_new_session=True,
            )
            self.status.setText(
                "Открыт веб-интерфейс CUPS. После настройки нажмите «Проверить»."
            )
            return
        QMessageBox.information(
            self,
            "Настройка принтера",
            "Установите system-config-printer или откройте в браузере "
            "http://localhost:631.",
        )

    def _show_manual_install(self, issue: Issue) -> None:
        if not issue.packages:
            return
        command = "sudo pacman -S " + " ".join(issue.packages)
        QMessageBox.information(
            self,
            "Ручная установка",
            "Не удалось подготовить команду с правами администратора.\n\n"
            "Выполните в терминале:\n\n" + command,
        )

    def _load_module(self, issue: Issue) -> None:
        if not issue.module:
            return
        command = build_module_command(issue.module)
        if command is None:
            QMessageBox.information(
                self,
                "Загрузка модуля",
                "Выполните в терминале:\n\nsudo modprobe " + issue.module,
            )
            return
        dialog = RunDialog(
            "Загрузка модуля",
            "Модуль ядра будет загружен через modprobe. После перезагрузки "
            "его, возможно, придётся загружать снова.",
            [f"модуль {issue.module}"],
            command,
            "Загрузить",
            "Готово. Модуль загружен.",
            self,
        )
        dialog.exec()
        if dialog.succeeded:
            self._start_scan()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        if self.persist:
            self.settings.setValue("seed", self.seed)
            self.settings.setValue("mode", self.mode)
        self.aur_timer.stop()
        if self._scan_running():
            worker = self.scan_worker
            if worker is not None:
                worker.requestInterruption()
                if not worker.wait(3000):
                    worker.terminate()
                    worker.wait(1000)
            self.scan_worker = None
        super().closeEvent(event)


def main() -> int:
    if "--scan" in sys.argv:
        report = build_report()
        print(json.dumps(report_to_dict(report), ensure_ascii=False, indent=2))
        return 0

    app = QApplication(sys.argv)
    app.setApplicationName(APP_ID)
    app.setApplicationDisplayName(APP_NAME)
    app.setOrganizationName(ORG_NAME)
    app.setDesktopFileName(APP_ID)
    app.setFont(QFont("Noto Sans", 10))
    icon_path = Path(__file__).resolve().with_name("drivercenter.svg")
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))

    if "--check" in sys.argv:
        window = MainWindow(autostart=False, persist=False)
        window.close()
        window.deleteLater()
        app.processEvents()
        print("OK")
        return 0

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
