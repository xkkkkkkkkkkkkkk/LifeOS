"""LifeOS 桌面宠物：常驻桌面的透明置顶小猫。

用法::

    python -m lifeos.desktop_pet                 # 自动连接（必要时唤醒）本地服务
    python -m lifeos.desktop_pet --port 9000
    python -m lifeos.desktop_pet --size large

交互约定：

* 左键单击 —— 摸摸它，调用 ``/api/pet/interact``，回应显示在头顶气泡里。
* 左键拖动 —— 挪位置；位置按屏幕比例记住，换分辨率也不会跑丢。
* 右键 —— 打开「宠物中心」：状态、互动、成长、外观、设置都在这里，
  没创建宠物时也能直接在这里起名字。这里是宠物唯一的完整入口。
* Ctrl+左键 —— 打开「快速记录」面板：默认「记一下」直接落库/出提案，
  切到「问 Agent」就是和它聊天。面板里的语音按钮唤起 Windows 系统听写。

实现约束：

* 只用 tkinter + Pillow，不引入 Electron / WebView，零额外运行时。
* 异形窗口靠 ``-transparentcolor`` 抠色：被抠掉的像素连点击一起穿透到桌面，
  所以窗口可以开得比猫大，气泡和名字牌都能自由摆放。
* 网络请求只跑在后台线程，UI 更新一律回到 Tk 主线程。
"""
from __future__ import annotations

import argparse
import base64
import ctypes
import io
import itertools
import json
import os
import random
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

import tkinter as tk
from tkinter import font as tkfont

from PIL import Image, ImageDraw, ImageFont

from lifeos.pet_art import FRAME_SIZE, SpriteSet, hex_to_rgb, rgb_to_hex

ROOT = Path(__file__).resolve().parent.parent
PETS_DIR = ROOT / "web" / "assets" / "pets"
# 透明色：接近纯黑但不常用，避免和素材里的颜色撞车。
KEY_COLOR = "#010203"
KEY_RGB = (1, 2, 3)
APP_TITLE = "LifeOS 桌面宠物"
PING_FILE = ROOT / ".deepworks" / "tmp" / "desktop_pet.ping"

SIZE_PRESETS: dict[str, int] = {"small": 96, "medium": 128, "large": 161}
SIZE_LABELS = {"small": "小", "medium": "中", "large": "大"}

_PHOTO_SEQ = itertools.count(1)


def to_photo(image: Image.Image, master: tk.Misc) -> tk.PhotoImage:
    """Pillow 图像 → Tk 原生 PhotoImage。

    两个坑都要绕开：

    * 不用 ``ImageTk.PhotoImage``：Pillow 12 + Tk 9.0 下它会画出空白，
      窗口只剩透明色，改用 Tk 自带的 PNG 解码最稳。
    * 显式给 image 唯一名字：Tk 默认按 ``pyimageN`` 递增命名，对象被回收时
      按名字删除；编号一旦复用就会把新图一起删掉（canvas 报
      ``image "pyimageN" does not exist``，画面变空白）。
    """
    buf = io.BytesIO()
    image.convert("RGB").save(buf, format="PNG", compress_level=1)
    return tk.PhotoImage(
        data=base64.b64encode(buf.getvalue()).decode("ascii"),
        master=master,
        name=f"lifepet{next(_PHOTO_SEQ)}",
    )

MOOD_LABELS = {
    "calm": "安静",
    "happy": "开心",
    "sleepy": "困倦",
    "worried": "担心",
    "proud": "骄傲",
    "missing": "想念",
}

FALLBACK_ANIMATIONS: dict[str, dict[str, Any]] = {
    "idle": {"frames": 4, "durations": [750, 550, 750, 550], "loop": True},
    "blink": {"frames": 2, "durations": [1500, 500], "loop": False},
    "walk": {"frames": 6, "durations": [190] * 6, "loop": True},
    "run": {"frames": 6, "durations": [120] * 6, "loop": True},
    "sleep": {"frames": 4, "durations": [1000] * 4, "loop": True},
    "happy": {"frames": 4, "durations": [240] * 4, "loop": False},
    "think": {"frames": 4, "durations": [650] * 4, "loop": True},
}

DEFAULT_COLOR = "#DDD5F5"


# ---------------------------------------------------------------- 配置


@dataclass
class PetConfig:
    """本机配置，落在 %LOCALAPPDATA%\\LifeOS，不进仓库。"""

    port: int = 8848
    size: str = "medium"
    x_ratio: float = -1.0  # <0 表示还没摆过位置
    y_ratio: float = -1.0
    anim: bool = True
    theme: str = "auto"  # auto / light / dark
    session_id: str = ""
    spawn_server: bool = True

    @classmethod
    def load(cls, path: Path | None = None) -> "PetConfig":
        target = path or config_path()
        cfg = cls()
        try:
            raw = json.loads(target.read_text("utf-8"))
        except (OSError, ValueError):
            return cfg
        if not isinstance(raw, dict):
            return cfg
        for key in ("port", "size", "x_ratio", "y_ratio", "anim", "theme",
                    "session_id", "spawn_server"):
            if key in raw:
                setattr(cfg, key, raw[key])
        cfg.port = int(cfg.port or 8848)
        cfg.size = cfg.size if cfg.size in SIZE_PRESETS else "medium"
        cfg.theme = cfg.theme if cfg.theme in ("auto", "light", "dark") else "auto"
        cfg.anim = bool(cfg.anim)
        cfg.spawn_server = bool(cfg.spawn_server)
        return cfg

    def save(self, path: Path | None = None) -> None:
        target = path or config_path()
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".tmp")
            tmp.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), "utf-8")
            tmp.replace(target)
        except OSError:
            pass


def config_path() -> Path:
    override = os.environ.get("LIFEOS_DESKTOP_PET_CONFIG")
    if override:
        return Path(override)
    local = os.environ.get("LOCALAPPDATA")
    base = Path(local) / "LifeOS" if local else ROOT / "data"
    return base / "desktop_pet.json"


# ---------------------------------------------------------------- 平台工具


def enable_dpi_awareness() -> None:
    """让窗口坐标和截图坐标统一成物理像素。"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:  # noqa: BLE001 - 旧系统退回老接口
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:  # noqa: BLE001
            pass


def dpi_scale() -> float:
    try:
        dc = ctypes.windll.user32.GetDC(0)
        dpi = ctypes.windll.gdi32.GetDeviceCaps(dc, 88)  # LOGPIXELSX
        ctypes.windll.user32.ReleaseDC(0, dc)
        return max(1.0, min(4.0, dpi / 96.0))
    except Exception:  # noqa: BLE001
        return 1.0


def work_area() -> tuple[int, int, int, int]:
    """任务栏之外的可视区域（物理像素）。"""

    class RECT(ctypes.Structure):
        _fields_ = [
            ("left", ctypes.c_long), ("top", ctypes.c_long),
            ("right", ctypes.c_long), ("bottom", ctypes.c_long),
        ]

    rect = RECT()
    try:
        ok = ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)
        if ok:
            return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
    except Exception:  # noqa: BLE001
        pass
    return 0, 0, 1280, 720


def system_dark_mode() -> bool:
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
        return int(value) == 0
    except Exception:  # noqa: BLE001
        return False


def send_win_h() -> bool:
    """模拟 Win+H 唤起 Windows 语音听写。返回是否成功发出按键。"""
    try:
        keybd = ctypes.windll.user32.keybd_event
        vk_lwin, vk_h = 0x5B, 0x48
        keyup = 0x0002
        keybd(vk_lwin, 0, 0, 0)
        keybd(vk_h, 0, 0, 0)
        keybd(vk_h, 0, keyup, 0)
        keybd(vk_lwin, 0, keyup, 0)
        return True
    except Exception:  # noqa: BLE001
        return False


_font_family: str | None = None


def ui_font_family(root: tk.Misc) -> str:
    global _font_family
    if _font_family:
        return _font_family
    try:
        families = set(tkfont.families(root))
    except tk.TclError:
        families = set()
    for name in ("Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Segoe UI", "SimHei"):
        if name in families:
            _font_family = name
            return name
    _font_family = "TkDefaultFont"
    return _font_family


_pil_font_cache: dict[tuple[int, bool], ImageFont.FreeTypeFont] = {}


def pil_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    key = (int(size), bool(bold))
    hit = _pil_font_cache.get(key)
    if hit is not None:
        return hit
    win = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    candidates = ["msyhbd.ttc", "msyh.ttc"] if bold else ["msyh.ttc", "msyhl.ttc"]
    candidates += ["simhei.ttf", "segoeui.ttf"]
    font: ImageFont.FreeTypeFont | None = None
    for name in candidates:
        path = win / name
        if path.exists():
            try:
                font = ImageFont.truetype(str(path), int(size))
                break
            except OSError:
                continue
    if font is None:
        font = ImageFont.load_default(int(size))
    _pil_font_cache[key] = font
    return font


# ---------------------------------------------------------------- 主题


def palette(theme: str) -> dict[str, str]:
    if theme == "dark":
        return {
            "card": "#1B1E25",
            "card2": "#232732",
            "text": "#F2F4F8",
            "muted": "#9AA3B2",
            "line": "#2E3440",
            "accent": "#6E93FF",
            "accent_fg": "#0B1020",
            "chip": "#2A3040",
            "ok": "#3ED598",
            "warn": "#F2C14E",
            "bad": "#F87171",
            "bubble": "#242833",
            "bubble_text": "#F2F4F8",
        }
    return {
        "card": "#FFFFFF",
        "card2": "#F4F5F7",
        "text": "#171A1F",
        "muted": "#6B7280",
        "line": "#E4E6EB",
        "accent": "#2F6BFF",
        "accent_fg": "#FFFFFF",
        "chip": "#EEF2FF",
        "ok": "#0E9F6E",
        "warn": "#B45309",
        "bad": "#DC2626",
        "bubble": "#FFFFFF",
        "bubble_text": "#171A1F",
    }


# ---------------------------------------------------------------- HTTP


class ApiError(RuntimeError):
    pass


class ApiClient:
    """极简 JSON 客户端，避免给桌宠进程增加依赖。"""

    def __init__(self, port: int, timeout: float = 20.0) -> None:
        self.port = int(port)
        self.timeout = timeout

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def get(self, path: str, timeout: float | None = None) -> dict:
        return self._call("GET", path, None, timeout)

    def post(self, path: str, payload: dict | None = None, timeout: float | None = None) -> dict:
        return self._call("POST", path, payload, timeout)

    def put(self, path: str, payload: dict | None = None, timeout: float | None = None) -> dict:
        return self._call("PUT", path, payload, timeout)

    def patch(self, path: str, payload: dict | None = None,
              timeout: float | None = None) -> dict:
        return self._call("PATCH", path, payload, timeout)

    def _call(self, method: str, path: str, payload: dict | None,
              timeout: float | None = None) -> dict:
        url = self.base + path
        data = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout or self.timeout) as resp:
                body = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = json.loads(exc.read().decode("utf-8", "replace")).get("detail") or ""
            except Exception:  # noqa: BLE001
                detail = ""
            raise ApiError(str(detail or f"HTTP {exc.code}")) from exc
        except urllib.error.URLError as exc:
            raise ApiError("连不上 LifeOS，它可能还没启动") from exc
        except TimeoutError as exc:
            raise ApiError("LifeOS 响应超时") from exc
        try:
            result = json.loads(body) if body else {}
        except ValueError as exc:
            raise ApiError("LifeOS 返回了无法解析的内容") from exc
        if isinstance(result, dict) and result.get("ok") is False and result.get("detail"):
            raise ApiError(str(result["detail"]))
        return result if isinstance(result, dict) else {"ok": True, "data": result}


class ServerManager:
    """确认本地服务在线；不在线就顺手拉起来。"""

    def __init__(self, port: int, allow_spawn: bool = True) -> None:
        self.port = int(port)
        self.allow_spawn = allow_spawn
        self.process: subprocess.Popen | None = None

    def is_up(self) -> bool:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/health", timeout=2.0) as resp:
                return resp.status == 200
        except Exception:  # noqa: BLE001
            return False

    def ensure(self, timeout: float = 35.0) -> tuple[bool, str]:
        if self.is_up():
            return True, ""
        if not self.allow_spawn:
            return False, "LifeOS 服务没在运行"
        try:
            flags = 0
            if hasattr(subprocess, "CREATE_NO_WINDOW"):
                flags = subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
            self.process = subprocess.Popen(
                [sys.executable, str(ROOT / "launch.py"), "--port", str(self.port)],
                cwd=str(ROOT),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
        except OSError as exc:
            return False, f"启动服务失败：{exc}"
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.is_up():
                return True, ""
            time.sleep(0.4)
        return False, "LifeOS 启动超时"


# ---------------------------------------------------------------- 单实例


_mutex_handle: Any = None


def acquire_single_instance() -> bool:
    global _mutex_handle
    try:
        kernel32 = ctypes.windll.kernel32
        _mutex_handle = kernel32.CreateMutexW(None, False, "Local\\LifeOSDesktopPetSingleton")
        return kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS
    except Exception:  # noqa: BLE001
        return True


def signal_existing_instance() -> None:
    try:
        PING_FILE.parent.mkdir(parents=True, exist_ok=True)
        PING_FILE.write_text(str(time.time()), "utf-8")
    except OSError:
        pass


def _consume_ping() -> bool:
    try:
        if PING_FILE.exists():
            PING_FILE.unlink()
            return True
    except OSError:
        pass
    return False


# ---------------------------------------------------------------- PIL 绘图


def rounded_card(
    width: int,
    height: int,
    radius: int,
    fill: str,
    *,
    bg_rgb: tuple[int, int, int] = KEY_RGB,
    outline: str | None = None,
    outline_width: int = 0,
) -> Image.Image:
    """硬边圆角卡片；四角填抠色，交给 transparentcolor 处理。"""
    image = Image.new("RGB", (max(1, width), max(1, height)), bg_rgb)
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle(
        (0, 0, width - 1, height - 1),
        radius=max(0, radius),
        fill=fill,
        outline=outline,
        width=max(0, outline_width),
    )
    return image


def wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
    max_lines: int = 4,
) -> list[str]:
    lines: list[str] = []
    current = ""
    for char in str(text or ""):
        if char == "\n":
            lines.append(current)
            current = ""
            if len(lines) >= max_lines:
                break
            continue
        trial = current + char
        if draw.textlength(trial, font=font) <= max_width:
            current = trial
        else:
            lines.append(current)
            current = char
            if len(lines) >= max_lines:
                break
    if len(lines) < max_lines and current:
        lines.append(current)
    if len(lines) == max_lines and current and lines[-1] != current:
        tail = lines[-1]
        while tail and draw.textlength(tail + "…", font=font) > max_width:
            tail = tail[:-1]
        lines[-1] = (tail or "") + "…"
    return [line for line in lines]


def make_bubble(
    text: str,
    width: int,
    *,
    fill: str,
    fg: str,
    font: ImageFont.FreeTypeFont,
    scale: float,
) -> Image.Image:
    pad_x, pad_y = int(12 * scale), int(9 * scale)
    probe = Image.new("RGB", (8, 8), fill)
    measure = ImageDraw.Draw(probe)
    lines = wrap_text(measure, text, font, width - pad_x * 2, max_lines=4)
    line_h = int(font.size * 1.42)
    tail = int(7 * scale)
    height = pad_y * 2 + line_h * max(1, len(lines)) + tail
    image = rounded_card(width, height, int(12 * scale), fill, outline=None)
    draw = ImageDraw.Draw(image)
    y = pad_y
    for line in lines:
        draw.text((pad_x, y), line, font=font, fill=fg)
        y += line_h
    # 朝下的小尾巴，指向宠物
    cx = width // 2
    draw.polygon(
        [(cx - tail, height - tail - 1), (cx + tail, height - tail - 1), (cx, height - 1)],
        fill=fill,
    )
    return image


def make_nameplate(
    name: str,
    level: int | None,
    *,
    fill: str,
    fg: str,
    muted: str,
    scale: float,
) -> Image.Image:
    name_font = pil_font(int(11 * scale), bold=True)
    lv_font = pil_font(int(9 * scale))
    probe = Image.new("RGB", (8, 8), fill)
    measure = ImageDraw.Draw(probe)
    name_text = str(name or "小井灵")
    lv_text = f"Lv.{level}" if level else ""
    gap = int(5 * scale) if lv_text else 0
    width = int(measure.textlength(name_text, font=name_font)
                + measure.textlength(lv_text, font=lv_font) + gap + 22 * scale)
    height = int(21 * scale)
    image = rounded_card(width, height, height // 2, fill, outline=None)
    draw = ImageDraw.Draw(image)
    x = int(11 * scale)
    draw.text((x, height // 2), name_text, font=name_font, fill=fg, anchor="lm")
    x += measure.textlength(name_text, font=name_font) + gap
    if lv_text:
        draw.text((x, height // 2 + int(0.5 * scale)), lv_text, font=lv_font, fill=muted, anchor="lm")
    return image


# ---------------------------------------------------------------- Tk 组件


def round_polygon(canvas: tk.Canvas, x1: float, y1: float, x2: float, y2: float,
                  radius: float, **kwargs: Any) -> int:
    r = max(0.0, min(radius, (x2 - x1) / 2, (y2 - y1) / 2))
    points = [
        x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
        x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
        x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, **kwargs)


class PillButton(tk.Canvas):
    """canvas 自绘的圆角按钮，避免 Tk 原生按钮的方角与系统外观。"""

    def __init__(
        self,
        master: tk.Misc,
        text: str,
        command: Callable[[], None],
        *,
        width: int,
        height: int,
        fill: str,
        fg: str,
        bg: str,
        font: tuple,
        hover: str | None = None,
        radius: int | None = None,
        ghost: bool = False,
    ) -> None:
        super().__init__(
            master, width=width, height=height, bg=bg,
            highlightthickness=0, bd=0, takefocus=0,
        )
        self._command = command
        self._fill = fill
        self._hover = hover or fill
        self._fg = fg
        self._bg = bg
        self._font = font
        self._enabled = True
        self._ghost = ghost
        self._text = text
        r = radius if radius is not None else height // 2
        if ghost:
            self._shape = round_polygon(self, 1, 1, width - 1, height - 1, r, fill=bg, outline="")
        else:
            self._shape = round_polygon(self, 0, 0, width - 1, height - 1, r, fill=fill, outline="")
        self._label = self.create_text(
            width / 2, height / 2 + 0.5, text=text, fill=fg, font=font,
        )
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)

    def _paint(self, color: str) -> None:
        self.itemconfig(self._shape, fill=color)

    def _on_enter(self, _event: tk.Event) -> None:
        if self._enabled:
            self.configure(cursor="hand2")
            self._paint(self._hover)

    def _on_leave(self, _event: tk.Event) -> None:
        if self._enabled:
            self.configure(cursor="")
            self._paint(self._bg if self._ghost else self._fill)

    def _on_press(self, _event: tk.Event) -> None:
        if self._enabled and not self._ghost:
            self._paint(self._hover)

    def _on_release(self, event: tk.Event) -> None:
        if not self._enabled:
            return
        self._paint(self._hover if self._inside(event) else (self._bg if self._ghost else self._fill))
        if self._inside(event):
            self._command()

    def _inside(self, event: tk.Event) -> bool:
        return 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height()

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        self.configure(cursor="hand2" if enabled else "")
        self.itemconfig(self._label, fill=self._fg if enabled else self._muted_fg())
        self._paint(self._fill if enabled else self._bg if self._ghost else self._fill)

    def _muted_fg(self) -> str:
        return self._bg if self._ghost else "#9AA3B2"

    def set_text(self, text: str) -> None:
        self._text = text
        self.itemconfig(self._label, text=text)

    def set_colors(self, fill: str, fg: str, hover: str | None = None) -> None:
        self._fill = fill
        self._fg = fg
        self._hover = hover or fill
        self.itemconfig(self._label, fill=fg)
        self._paint(fill)


class TabBar(tk.Canvas):
    """两个页签：记一下 / 问 Agent。"""

    def __init__(self, master: tk.Misc, labels: list[str], bg: str, colors: dict[str, str],
                 font: tuple, height: int, on_change: Callable[[int], None]) -> None:
        super().__init__(master, height=height, bg=bg, highlightthickness=0, bd=0, takefocus=0)
        self._colors = colors
        self._font = font
        self._labels = labels
        self._active = 0
        self._on_change = on_change
        self._items: list[tuple[int, int]] = []
        width = self.winfo_reqwidth()
        self._width = width
        self.bind("<Configure>", lambda e: self._redraw(e.width))
        self.bind("<Button-1>", self._click)
        self._redraw(width)

    def _redraw(self, width: int) -> None:
        self.delete("all")
        self._width = width or self._width
        count = max(1, len(self._labels))
        cell = self._width / count
        self._items = []
        for index, label in enumerate(self._labels):
            active = index == self._active
            color = self._colors["text"] if active else self._colors["muted"]
            text = self.create_text(
                cell * index + cell / 2, 16, text=label, fill=color, font=self._font,
            )
            if active:
                cx = cell * index + cell / 2
                self.create_line(cx - 13, 31, cx + 13, 31, fill=self._colors["accent"], width=2)
            self._items.append((int(cell * index), int(cell * (index + 1))))
        self.configure(cursor="hand2")

    def _click(self, event: tk.Event) -> None:
        for index, (x1, x2) in enumerate(self._items):
            if x1 <= event.x < x2:
                self.select(index)
                return

    def select(self, index: int) -> None:
        if index == self._active:
            return
        self._active = index
        self._redraw(self._width)
        self._on_change(index)

    @property
    def active(self) -> int:
        return self._active


# ---------------------------------------------------------------- 动画


class Animator:
    """按 pets.json 的 durations 走帧，顺便处理自动眨眼与临时动作。"""

    def __init__(self, animations: dict[str, dict[str, Any]], enabled: bool = True,
                 base: str = "idle") -> None:
        self.animations = animations or FALLBACK_ANIMATIONS
        self.enabled = bool(enabled)
        self.base = base
        self.action = base
        self.start = time.monotonic()
        self.override: str | None = None
        self.override_until = 0.0
        self.blink_at = time.monotonic() + random.uniform(4.2, 8.0)

    def config(self, action: str) -> dict[str, Any]:
        return self.animations.get(action) or FALLBACK_ANIMATIONS.get(action) or FALLBACK_ANIMATIONS["idle"]

    def set_base(self, action: str) -> None:
        if action == self.base:
            return
        self.base = action
        if self.override is None:
            self.action = action
            self.start = time.monotonic()

    def play(self, action: str, seconds: float) -> None:
        now = time.monotonic()
        self.action = action
        self.override = action
        self.override_until = now + max(0.1, seconds)
        self.start = now

    def tick(self, now: float | None = None) -> tuple[str, int]:
        now = now if now is not None else time.monotonic()
        if not self.enabled:
            return self.base, 0
        if self.override is not None:
            if now >= self.override_until:
                self.override = None
                self.action = self.base
                self.start = now
            else:
                return self.action, self._frame(now)
        if self.action == "idle" and now >= self.blink_at:
            self.play("blink", 0.55)
            self.blink_at = now + random.uniform(5.2, 9.4)
            return "blink", 0
        return self.action, self._frame(now)

    def _frame(self, now: float) -> int:
        conf = self.config(self.action)
        durations = list(conf.get("durations") or [200])
        total = float(sum(durations)) or 1.0
        elapsed = max(0.0, (now - self.start) * 1000.0)
        if conf.get("loop", True):
            elapsed %= total
        if elapsed >= total:
            return max(0, len(durations) - 1)
        cursor = 0.0
        for index, duration in enumerate(durations):
            cursor += float(duration or 200)
            if elapsed < cursor:
                return index
        return len(durations) - 1


# ---------------------------------------------------------------- 主程序


class DesktopPetApp:
    def __init__(self, cfg: PetConfig, scale: float | None = None) -> None:
        self.cfg = cfg
        self.scale = scale or dpi_scale()
        self.palette = palette("dark" if (cfg.theme == "dark" or (cfg.theme == "auto" and system_dark_mode())) else "light")
        self.api = ApiClient(cfg.port)
        self.server = ServerManager(cfg.port, allow_spawn=cfg.spawn_server)
        self.animations = self._load_animations()

        self.root = tk.Tk()
        self.root.title(APP_TITLE)
        self.root.withdraw()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-transparentcolor", KEY_COLOR)
        self.root.configure(bg=KEY_COLOR)

        self.family = ui_font_family(self.root)
        self.pet_size = SIZE_PRESETS.get(cfg.size, 128)
        self.sprites = SpriteSet(PETS_DIR, "black", DEFAULT_COLOR)
        self.animator = Animator(self.animations, enabled=cfg.anim)

        self.pet: dict[str, Any] = {}
        self.appearance: dict[str, Any] = {}
        self.offline = False
        self._photos: dict[tuple[str, int], tk.PhotoImage] = {}
        self._bubble_photo: tk.PhotoImage | None = None
        self._name_photo: tk.PhotoImage | None = None
        self._bubble_until = 0.0
        self._drag_origin: tuple[int, int, int, int] | None = None
        self._dragging = False
        self._alive = True
        self._last_state_poll = 0.0
        self._panel: QuickPanel | None = None

        self._build_window()
        self.root.after(40, self._tick)
        self.root.after(120, self._boot)
        self.root.after(700, self._watch_ping)

    # ------------------------------------------------------------ 素材
    def _load_animations(self) -> dict[str, dict[str, Any]]:
        path = PETS_DIR / "pets.json"
        try:
            raw = json.loads(path.read_text("utf-8"))
            data = raw.get("animations")
            if isinstance(data, dict) and data:
                return data
        except (OSError, ValueError):
            pass
        return dict(FALLBACK_ANIMATIONS)

    def px(self, value: float) -> int:
        return max(1, int(round(value * self.scale)))

    def tk_font(self, size: float, bold: bool = False) -> tuple:
        weight = "bold" if bold else "normal"
        return (self.family, -self.px(size), weight)

    # ------------------------------------------------------------ 窗口
    def _build_window(self) -> None:
        p = self.px(self.pet_size)
        self.pet_px = p
        # 窗口要紧贴猫：分层窗口的透明像素会把鼠标消息放行给下层，
        # 空白留得越多，右键/左键越容易“点空”，所以只留一圈极窄的边。
        self.win_w = p + self.px(28)
        self.name_h = self.px(24)
        self.win_h = p + self.name_h + self.px(8)
        self._bubble_offset = 0
        self._bubble_up = 0

        self.canvas = tk.Canvas(
            self.root, width=self.win_w, height=self.win_h,
            bg=KEY_COLOR, highlightthickness=0, bd=0, takefocus=0,
        )
        self.canvas.pack(fill="both", expand=True)
        self.pet_item = self.canvas.create_image(
            self.win_w // 2, 0, anchor="n", image=None,
        )
        self.name_item = self.canvas.create_image(
            self.win_w // 2, p + self.px(2), anchor="n", image=None, state="hidden",
        )
        self.bubble_item = self.canvas.create_image(
            self.win_w // 2, 0, anchor="n", image=None, state="hidden",
        )

        self.canvas.bind("<Button-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_motion)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<Button-3>", lambda e: self.open_panel())
        self.canvas.bind("<Control-Button-1>", lambda e: self.open_web("/"))

        self._place_window()

    def _place_window(self) -> None:
        left, top, width, height = work_area()
        if self.cfg.x_ratio >= 0 and self.cfg.y_ratio >= 0:
            x = left + int((width - self.win_w) * min(1.0, max(0.0, self.cfg.x_ratio)))
            y = top + int((height - self.win_h) * min(1.0, max(0.0, self.cfg.y_ratio)))
        else:
            # 第一次出现：放右侧偏下（任务栏上方），离边缘留出余量，别被任务栏压住
            x = left + width - self.win_w - self.px(56)
            y = top + int((height - self.win_h) * 0.68)
        # 无论配置里存了什么，都夹回可见区域，避免负坐标把窗口推出屏幕
        x = max(left + self.px(8), min(x, left + width - self.win_w - self.px(8)))
        y = max(top + self.px(8), min(y, top + height - self.win_h - self.px(8)))
        # overrideredirect 窗口要先 map 再摆位置，否则 Tk 9 会把 geometry 丢掉，
        # 窗口停在 (0,0) 且贴到屏幕左上角。
        self.root.deiconify()
        self.root.update_idletasks()
        self.root.geometry(f"{self.win_w}x{self.win_h}+{x}+{y}")
        self.root.update_idletasks()
        self.root.lift()
        self.root.attributes("-topmost", True)

    def _remember_position(self) -> None:
        left, top, width, height = work_area()
        try:
            x = self.root.winfo_x()
            y = self.root.winfo_y() + getattr(self, "_bubble_up", 0)
        except tk.TclError:
            return
        if width > self.win_w:
            self.cfg.x_ratio = round(min(1.0, max(0.0, (x - left) / (width - self.win_w))), 4)
        if height > self.win_h:
            self.cfg.y_ratio = round(min(1.0, max(0.0, (y - top) / (height - self.win_h))), 4)

    # ------------------------------------------------------------ 事件
    def _on_press(self, event: tk.Event) -> None:
        self._drag_origin = (
            event.x_root, event.y_root, self.root.winfo_x(), self.root.winfo_y(),
        )
        self._dragging = False

    def _on_motion(self, event: tk.Event) -> None:
        if not self._drag_origin:
            return
        sx, sy, wx, wy = self._drag_origin
        dx, dy = event.x_root - sx, event.y_root - sy
        if not self._dragging and abs(dx) + abs(dy) < self.px(4):
            return
        self._dragging = True
        self.root.geometry(f"+{wx + dx}+{wy + dy}")

    def _on_release(self, event: tk.Event) -> None:
        origin, self._drag_origin = self._drag_origin, None
        if self._dragging:
            self._dragging = False
            self._remember_position()
            self.cfg.save()
            return
        if origin and abs(event.x_root - origin[0]) + abs(event.y_root - origin[1]) < self.px(6):
            self.interact("pet")

    # ------------------------------------------------------------ 启动
    def _boot(self) -> None:
        if self.offline:
            return
        self.show_bubble("正在唤醒 LifeOS…", seconds=6)
        threading.Thread(target=self._boot_worker, daemon=True).start()

    def _boot_worker(self) -> None:
        ok, reason = self.server.ensure()
        if not ok:
            self._ui(lambda: self._go_offline(reason))
            return
        try:
            profile = self.api.get("/api/pet", timeout=10)
            appearance = self.api.get("/api/pet/appearance", timeout=10)
        except ApiError as exc:
            self._ui(lambda: self._go_offline(str(exc)))
            return
        self._ui(lambda: self._apply_profile(profile, appearance))

    def _apply_profile(self, profile: dict, appearance: dict) -> None:
        self.offline = False
        if not profile.get("created") or not profile.get("pet"):
            self.pet = {}
            self.show_bubble("还没有小伙伴，去 LifeOS 领一只吧", seconds=8)
            self.refresh_nameplate()
            return
        self.pet = profile.get("pet") or {}
        self.appearance = appearance.get("appearance") or {}
        self.apply_appearance()
        self.refresh_nameplate()
        self.hide_bubble()
        self._apply_mood()
        self._last_state_poll = time.monotonic()

    def _go_offline(self, reason: str) -> None:
        self.offline = True
        self.show_bubble(f"{reason}。右键可以重试。", seconds=10)

    def _detach_images(self) -> None:
        """先把 canvas 上的图摘下来，再回收 PhotoImage。"""
        for item in (self.pet_item, self.name_item, self.bubble_item):
            try:
                self.canvas.itemconfig(item, image="")
            except tk.TclError:
                pass

    def apply_appearance(self) -> None:
        cat = str(self.appearance.get("cat_type") or "black")
        color = str(self.appearance.get("body_color") or DEFAULT_COLOR)
        motion = self.appearance.get("motion_enabled", True)
        self._detach_images()
        self.sprites = SpriteSet(PETS_DIR, cat, color)
        self._photos.clear()
        self._bubble_photo = None
        self._name_photo = None
        self.animator.enabled = bool(self.cfg.anim and motion)
        if self._panel is not None:
            self._panel.refresh_avatar()

    def _apply_mood(self) -> None:
        state = (self.pet or {}).get("state") or {}
        energy = float(state.get("energy") or 100)
        mood = str(state.get("current_mood") or "calm")
        if energy < 22 or mood == "sleepy":
            self.animator.set_base("sleep")
            self.animator.enabled = self.cfg.anim
        elif mood in ("happy", "proud"):
            self.animator.set_base("idle")
        else:
            self.animator.set_base("idle")

    # ------------------------------------------------------------ 渲染
    def photo(self, action: str, index: int) -> tk.PhotoImage | None:
        key = (action, index)
        hit = self._photos.get(key)
        if hit is not None:
            return hit
        try:
            count = self.sprites.frame_count(action)
        except Exception:  # noqa: BLE001 - 素材缺失时退回 idle
            if action != "idle":
                return self.photo("idle", 0)
            return None
        image = self.sprites.frame(action, index % max(1, count), self.px(self.pet_size), KEY_RGB)
        photo = to_photo(image, self.root)
        self._photos[key] = photo
        return photo

    def _tick(self) -> None:
        if not self._alive:
            return
        action, index = self.animator.tick()
        photo = self.photo(action, index)
        if photo is not None:
            self.canvas.itemconfig(self.pet_item, image=photo)
        if self._bubble_until and time.monotonic() >= self._bubble_until:
            self.hide_bubble()
        now = time.monotonic()
        if not self.offline and now - self._last_state_poll > 90:
            self._last_state_poll = now
            threading.Thread(target=self._poll_state, daemon=True).start()
        self.root.after(55, self._tick)

    def _poll_state(self) -> None:
        try:
            profile = self.api.get("/api/pet", timeout=12)
        except ApiError:
            return
        self._ui(lambda: self._merge_profile(profile))

    def _merge_profile(self, profile: dict) -> None:
        if not profile.get("created"):
            return
        self.pet = profile.get("pet") or {}
        self._apply_mood()
        self.refresh_nameplate()
        if self._panel is not None and self._panel.winfo_exists():
            self._panel.refresh_header()

    def refresh_nameplate(self) -> None:
        if not self.pet:
            self.canvas.itemconfig(self.name_item, state="hidden")
            return
        name = str(self.pet.get("name") or "小井灵")
        level = ((self.pet.get("state") or {}).get("growth_level")
                 or (self.pet.get("growth") or {}).get("level"))
        image = make_nameplate(
            name, int(level) if level else None,
            fill=self.palette["chip"], fg=self.palette["text"],
            muted=self.palette["muted"], scale=self.scale,
        )
        self._name_photo = to_photo(image, self.root)
        self._layout_items(self._bubble_offset)
        self.canvas.itemconfig(self.name_item, image=self._name_photo, state="normal")

    # ------------------------------------------------------------ 布局
    def _layout_items(self, extra: int) -> None:
        """extra 是窗口比基准高度多出来的顶部空间（气泡用）。"""
        self.canvas.coords(self.pet_item, self.win_w // 2, extra)
        self.canvas.coords(
            self.name_item, self.win_w // 2, extra + self.pet_px + self.px(2),
        )
        self.canvas.coords(self.bubble_item, self.win_w // 2, 0)

    def _resize_for_bubble(self, extra: int) -> None:
        if extra < 0:
            extra = 0
        if extra == self._bubble_offset:
            return
        try:
            x = self.root.winfo_x()
            y = self.root.winfo_y() + self._bubble_up
        except tk.TclError:
            return
        left, top, width, height = work_area()
        new_h = self.win_h + extra
        # 优先向上长，避免猫本身位移；顶部空间不够时再向下补
        up = min(extra, max(0, y - (top + self.px(8))))
        pad = extra - up
        new_y = y - up
        if new_y + new_h > top + height - self.px(8):
            new_y = max(top + self.px(8), top + height - self.px(8) - new_h)
            pad = extra - (y - new_y)
        self.root.geometry(f"{self.win_w}x{new_h}+{x}+{new_y}")
        self.canvas.configure(width=self.win_w, height=new_h)
        self._bubble_offset = extra
        self._bubble_up = max(0, y - new_y)
        self._layout_items(pad)

    def show_bubble(self, text: str, seconds: float = 3.0) -> None:
        clean = " ".join(str(text or "").split())
        if not clean:
            return
        width = self.win_w - self.px(8)
        image = make_bubble(
            clean, width,
            fill=self.palette["bubble"], fg=self.palette["bubble_text"],
            font=pil_font(self.px(10.5)), scale=self.scale,
        )
        self._bubble_photo = to_photo(image, self.root)
        self._resize_for_bubble(image.height + self.px(6))
        self.canvas.itemconfig(self.bubble_item, image=self._bubble_photo, state="normal")
        self._bubble_until = time.monotonic() + max(1.5, min(seconds, 12))
        self.root.attributes("-topmost", True)

    def hide_bubble(self) -> None:
        self._bubble_until = 0.0
        try:
            self.canvas.itemconfig(self.bubble_item, image="", state="hidden")
        except tk.TclError:
            pass
        self._bubble_photo = None
        self._resize_for_bubble(0)

    # ------------------------------------------------------------ 行为
    def interact(self, kind: str = "pet") -> None:
        if self.offline:
            self._boot()
            return
        if not self.pet:
            self.show_bubble("先给我起个名字吧，右键打开面板", seconds=5)
            self.open_panel()
            return
        self.animator.play("happy" if kind in ("pet", "play", "feed") else "think", 1.6)

        def work() -> None:
            try:
                result = self.api.post(
                    "/api/pet/interact",
                    {"interaction_type": kind, "channel": "desktop_pet"},
                    timeout=15,
                )
            except ApiError as exc:
                self._ui(lambda: self.show_bubble(str(exc), seconds=6))
                return
            reply = ((result.get("interaction") or {}).get("reply")
                     or (result.get("reply") if isinstance(result.get("reply"), str) else "")
                     or "嗯。")
            state = result.get("state") or {}
            self._ui(lambda: self._after_interact(reply, state, bool(result.get("level_up"))))

        threading.Thread(target=work, daemon=True).start()

    def _after_interact(self, reply: str, state: dict, level_up: bool) -> None:
        self.show_bubble(reply, seconds=min(7.0, 2.6 + len(reply) * 0.06))
        if state and self.pet:
            self.pet["state"] = {**((self.pet.get("state") or {})), **state}
            self._apply_mood()
            self.refresh_nameplate()
        if level_up:
            self.show_bubble(f"{reply}\n（升级了！）", seconds=7)

    def open_panel(self) -> None:
        if self._panel is None or not self._panel.winfo_exists():
            self._panel = QuickPanel(self)
        self._panel.open()

    def open_web(self, path: str = "/") -> None:
        url = f"http://127.0.0.1:{self.cfg.port}{path}"
        try:
            os.startfile(url)  # noqa: S606 - 本地固定地址
        except OSError:
            pass

    def toggle_anim(self) -> None:
        self.cfg.anim = not self.cfg.anim
        self.animator.enabled = self.cfg.anim and bool(self.appearance.get("motion_enabled", True))
        self.cfg.save()
        if self._panel is not None and self._panel.winfo_exists():
            self._panel.refresh_menu()

    def set_size(self, size: str) -> None:
        if size not in SIZE_PRESETS or size == self.cfg.size:
            return
        self.cfg.size = size
        self.pet_size = SIZE_PRESETS[size]
        self._photos.clear()
        self._bubble_photo = None
        self._name_photo = None
        self.canvas.destroy()
        self._build_window()
        self.refresh_nameplate()
        self.cfg.save()

    def quit(self) -> None:
        self._alive = False
        self._remember_position()
        self.cfg.save()
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    # ------------------------------------------------------------ 工具
    def _ui(self, func: Callable[[], None]) -> None:
        if not self._alive:
            return
        try:
            self.root.after(0, func)
        except tk.TclError:
            pass

    def _watch_ping(self) -> None:
        if not self._alive:
            return
        if _consume_ping():
            self.open_panel()
        self.root.after(600, self._watch_ping)

    def run(self) -> None:
        self.root.mainloop()


# ---------------------------------------------------------------- 快速面板


class QuickPanel:
    """右键弹出的「快速记录」面板。

    两个模式共用同一个输入框：记一下（/api/intake）和问 Agent（/api/chat）。
    """

    WIDTH = 352
    HEIGHT = 456

    def __init__(self, app: DesktopPetApp) -> None:
        self.app = app
        self.win = tk.Toplevel(app.root)
        self.win.title("LifeOS 快速记录")
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.attributes("-transparentcolor", KEY_COLOR)
        self.win.configure(bg=KEY_COLOR)
        self.mode = "note"
        self._busy = False
        self._dictating = False
        self._drag: tuple[int, int, int, int] | None = None
        self._avatar: tk.PhotoImage | None = None
        self._history: list[tuple[str, str]] = []
        self._build()

    # ------------------------------------------------------------ 构建
    def px(self, value: float) -> int:
        return self.app.px(value)

    def _build(self) -> None:
        colors = self.app.palette
        width, height = self.px(self.WIDTH), self.px(self.HEIGHT)
        card = rounded_card(
            width, height, self.px(20), colors["card"],
            outline=colors["line"], outline_width=max(1, self.px(1)),
        )
        self.card_photo = to_photo(card, self.win)
        self.cv = tk.Canvas(
            self.win, width=width, height=height, bg=KEY_COLOR,
            highlightthickness=0, bd=0, takefocus=0,
        )
        self.cv.pack(fill="both", expand=True)
        self.cv.create_image(0, 0, anchor="nw", image=self.card_photo)

        pad = self.px(16)
        # ---- 头像 + 标题
        self.avatar_label = tk.Label(self.cv, bg=colors["card"], bd=0)
        self.avatar_label.place(x=pad, y=self.px(14))
        self.name_label = tk.Label(
            self.cv, text="", bg=colors["card"], fg=colors["text"],
            font=self.app.tk_font(14, bold=True), anchor="w",
        )
        self.name_label.place(x=pad + self.px(58), y=self.px(16), width=self.px(126))
        self.sub_label = tk.Label(
            self.cv, text="", bg=colors["card"], fg=colors["muted"],
            font=self.app.tk_font(9.5), anchor="w",
        )
        self.sub_label.place(x=pad + self.px(58), y=self.px(38), width=self.px(130))

        self.home_btn = PillButton(
            self.cv, "首页 ↗", self._open_home,
            width=self.px(58), height=self.px(30),
            fill=colors["accent"], fg=colors["accent_fg"], bg=colors["card"],
            font=self.app.tk_font(10.5, bold=True),
        )
        self.home_btn.place(x=width - pad - self.px(122), y=self.px(14))

        self.menu_btn = PillButton(
            self.cv, "⋯", self._popup_menu,
            width=self.px(30), height=self.px(30),
            fill=colors["card"], fg=colors["muted"], bg=colors["card"],
            font=self.app.tk_font(15, bold=True), hover=colors["card2"], ghost=True,
        )
        self.menu_btn.place(x=width - pad - self.px(30), y=self.px(14))
        self.close_btn = PillButton(
            self.cv, "×", self.close,
            width=self.px(30), height=self.px(30),
            fill=colors["card"], fg=colors["muted"], bg=colors["card"],
            font=self.app.tk_font(14, bold=True), hover=colors["card2"], ghost=True,
        )
        self.close_btn.place(x=width - pad - self.px(64), y=self.px(14))

        # ---- 页签
        tab_width = width - pad * 2
        self.tabs = TabBar(
            self.cv, ["记一下", "问 Agent"], colors["card"], colors,
            self.app.tk_font(11.5, bold=True), height=self.px(34),
            on_change=self._switch_mode,
        )
        self.tabs.configure(width=tab_width)
        self.tabs.place(x=pad, y=self.px(64))

        # ---- 输入卡片
        input_top = self.px(104)
        input_h = self.px(112)
        input_card = rounded_card(tab_width, input_h, self.px(13), colors["card2"])
        self.input_card_photo = to_photo(input_card, self.win)
        self.cv.create_image(pad, input_top, anchor="nw", image=self.input_card_photo)

        self.input = tk.Text(
            self.cv, bd=0, highlightthickness=0, wrap="word",
            bg=colors["card2"], fg=colors["text"], insertbackground=colors["text"],
            font=self.app.tk_font(12), padx=self.px(12), pady=self.px(10),
            undo=True, spacing3=self.px(2),
        )
        self.input.place(
            x=pad + self.px(2), y=input_top + self.px(2),
            width=tab_width - self.px(4), height=input_h - self.px(4),
        )
        self.placeholder = tk.Label(
            self.cv, text="", bg=colors["card2"], fg=colors["muted"],
            font=self.app.tk_font(11.5), anchor="nw", justify="left",
        )
        self.placeholder.place(x=pad + self.px(14), y=input_top + self.px(12),
                               width=tab_width - self.px(24))
        self.placeholder.bind("<Button-1>", lambda e: self.input.focus_set())
        self.input.bind("<KeyRelease>", lambda e: self._sync_placeholder())
        self.input.bind("<Control-Return>", self._on_submit_key)
        self.input.bind("<Control-KP_Enter>", self._on_submit_key)

        # ---- 操作行
        actions_y = input_top + input_h + self.px(10)
        self.voice_btn = PillButton(
            self.cv, "🎙 语音", self._toggle_dictation,
            width=self.px(96), height=self.px(34),
            fill=colors["chip"], fg=colors["text"], bg=colors["card"],
            font=self.app.tk_font(11), hover=colors["line"],
        )
        self.voice_btn.place(x=pad, y=actions_y)

        self.send_btn = PillButton(
            self.cv, "记下", self.submit,
            width=self.px(104), height=self.px(34),
            fill=colors["accent"], fg=colors["accent_fg"], bg=colors["card"],
            font=self.app.tk_font(11.5, bold=True),
        )
        self.send_btn.place(x=width - pad - self.px(104), y=actions_y)

        self.hint = tk.Label(
            self.cv, text="", bg=colors["card"], fg=colors["muted"],
            font=self.app.tk_font(9), anchor="w",
        )
        self.hint.place(x=pad + self.px(104), y=actions_y + self.px(9),
                        width=width - pad * 2 - self.px(216))

        # ---- 结果
        badge_y = actions_y + self.px(42)
        self.badge_y = badge_y
        self.result = tk.Text(
            self.cv, bd=0, highlightthickness=0, wrap="word",
            bg=colors["card2"], fg=colors["text"],
            font=self.app.tk_font(10.5), padx=self.px(12), pady=self.px(10),
            spacing1=self.px(1), spacing3=self.px(3),
        )
        result_top = badge_y + self.px(26)
        self.result.place(
            x=pad, y=result_top, width=tab_width,
            height=height - pad - result_top,
        )
        self.result.configure(state="disabled")
        self.empty_hint = tk.Label(
            self.cv, text="说一句或打一句，它替你记下来。\n\n左键摸摸它 · 右键随时叫我",
            bg=colors["card2"], fg=colors["muted"], font=self.app.tk_font(10),
            justify="left", anchor="nw",
        )
        self.empty_hint.place(x=pad + self.px(14), y=result_top + self.px(12),
                              width=tab_width - self.px(28))

        # ---- 拖动与快捷键
        for widget in (self.cv, self.avatar_label, self.name_label, self.sub_label):
            widget.bind("<Button-1>", self._start_drag)
            widget.bind("<B1-Motion>", self._on_drag)
            widget.bind("<ButtonRelease-1>", self._end_drag)
        self.win.bind("<Escape>", lambda e: self.close())
        self._switch_mode(0)
        self.refresh_header()

    # ------------------------------------------------------------ 状态
    def open(self) -> None:
        self.refresh_header()
        self.refresh_avatar()
        self._position()
        self.win.deiconify()
        self.win.lift()
        self.win.attributes("-topmost", True)
        self.win.focus_force()
        self.input.focus_set()
        self._sync_placeholder()

    def _open_home(self) -> None:
        self.app.open_web("/")
        self.close()

    def close(self) -> None:
        self._reset_dictation()
        if self.app._panel is self:
            self.app._panel = None
        try:
            self.win.destroy()
        except tk.TclError:
            pass

    def _position(self) -> None:
        width, height = self.px(self.WIDTH), self.px(self.HEIGHT)
        left, top, screen_w, screen_h = work_area()
        try:
            pet_x, pet_y = self.app.root.winfo_x(), self.app.root.winfo_y()
            pet_w = self.app.root.winfo_width()
        except tk.TclError:
            pet_x, pet_y, pet_w = left + screen_w - 300, top + screen_h - 300, 220
        if pet_x + pet_w // 2 > left + screen_w // 2:
            x = pet_x - width - self.px(8)
        else:
            x = pet_x + pet_w + self.px(8)
        x = max(left + self.px(8), min(x, left + screen_w - width - self.px(8)))
        y = pet_y - self.px(28)
        y = max(top + self.px(8), min(y, top + screen_h - height - self.px(8)))
        self.win.geometry(f"{width}x{height}+{x}+{y}")

    def refresh_header(self) -> None:
        pet = self.app.pet or {}
        name = str(pet.get("name") or "小伙伴")
        state = pet.get("state") or {}
        level = state.get("growth_level") or (pet.get("growth") or {}).get("level")
        mood = MOOD_LABELS.get(str(state.get("current_mood") or ""), "")
        energy = state.get("energy")
        bits = [f"Lv.{level}"] if level else []
        if mood:
            bits.append(mood)
        if energy is not None:
            bits.append(f"精力 {float(energy):.0f}")
        self.name_label.configure(text=name)
        self.sub_label.configure(text=" · ".join(bits) or "还没连上 LifeOS")

    def refresh_avatar(self) -> None:
        colors = self.app.palette
        size = self.px(48)
        try:
            base = self.app.sprites.frame("idle", 0, size, hex_to_rgb(colors["card"]))
            mask = Image.new("L", (size, size), 0)
            ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
            canvas = Image.new("RGB", (size, size), hex_to_rgb(colors["card"]))
            canvas.paste(base, (0, 0), mask)
            self._avatar = to_photo(canvas, self.win)
            self.avatar_label.configure(image=self._avatar)
        except Exception:  # noqa: BLE001 - 素材缺失不影响面板
            pass

    def refresh_menu(self) -> None:
        pass

    # ------------------------------------------------------------ 输入
    def _switch_mode(self, index: int) -> None:
        self.mode = "note" if index == 0 else "ask"
        if self.mode == "note":
            self.placeholder.configure(text="比如：明天下午三点开组会，提醒我提前准备材料")
            self.send_btn.set_text("记下")
            self.hint.configure(text="Ctrl+Enter 记下 · Esc 关闭")
        else:
            self.placeholder.configure(text="问我任何事，比如：这周还剩哪些任务没做完？")
            self.send_btn.set_text("发送")
            self.hint.configure(text="Ctrl+Enter 发送 · Esc 关闭")
        self._sync_placeholder()

    def _sync_placeholder(self) -> None:
        has_text = bool(self.input.get("1.0", "end-1c").strip())
        if has_text:
            self.placeholder.place_forget()
        else:
            self.placeholder.place(
                x=self.px(16) + self.px(14), y=self.px(104) + self.px(12),
                width=self.px(self.WIDTH) - self.px(48),
            )

    def _on_submit_key(self, _event: tk.Event) -> str:
        self.submit()
        return "break"

    # ------------------------------------------------------------ 语音
    def _toggle_dictation(self) -> None:
        self.win.focus_force()
        self.input.focus_set()
        if not send_win_h():
            self.hint.configure(text="这台机器没响应 Win+H，直接打字也一样")
            return
        self._dictating = not self._dictating
        if self._dictating:
            self.voice_btn.set_text("■ 停止")
            self.hint.configure(text="系统听写已开启，说完再点一次")
            self.win.after(90_000, self._reset_dictation)
        else:
            self._reset_dictation()

    def _reset_dictation(self) -> None:
        if not self._dictating:
            return
        self._dictating = False
        try:
            self.voice_btn.set_text("🎙 语音")
        except tk.TclError:
            pass
        self.hint.configure(text="Ctrl+Enter 提交 · Esc 关闭")

    # ------------------------------------------------------------ 提交
    def submit(self) -> None:
        if self._busy:
            return
        text = self.input.get("1.0", "end").strip()
        if not text:
            self.input.focus_set()
            return
        self._set_busy(True)
        if self.mode == "note":
            self._set_badge("正在记…", "muted")
            threading.Thread(target=self._submit_note, args=(text,), daemon=True).start()
        else:
            self._set_badge("正在想…", "muted")
            threading.Thread(target=self._submit_ask, args=(text,), daemon=True).start()

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.send_btn.set_enabled(not busy)
        self.voice_btn.set_enabled(not busy)
        if busy:
            self.send_btn.set_text("记下中…" if self.mode == "note" else "思考中…")
        else:
            self.send_btn.set_text("记下" if self.mode == "note" else "发送")

    def _submit_note(self, text: str) -> None:
        try:
            result = self.app.api.post(
                "/api/intake", {"text": text, "channel": "desktop_pet"}, timeout=45,
            )
        except ApiError as exc:
            self.app._ui(lambda: self._fail(str(exc)))
            return
        status = str(result.get("status") or "")
        reply = str(result.get("reply") or "").strip() or "记好了"
        if status == "completed":
            badge, tone = "已记下", "ok"
        elif status == "pending_approval":
            badge, tone = "等你确认", "warn"
            reply += "\n\n（这条需要你在 LifeOS 页面点一下确认）"
        elif status == "needs_clarification":
            badge, tone = "还差点信息", "warn"
        else:
            badge, tone = "没记上", "bad"
        self.app._ui(lambda: self._finish_note(badge, tone, reply))

    def _finish_note(self, badge: str, tone: str, reply: str) -> None:
        self._set_busy(False)
        self._set_badge(badge, tone)
        self._write_result(reply)
        self.input.delete("1.0", "end")
        self._sync_placeholder()
        if tone == "ok":
            self.app.animator.play("happy", 1.4)

    def _submit_ask(self, text: str) -> None:
        payload = {
            "text": text,
            "engine": "deepworks",
            "session_id": self.app.cfg.session_id or None,
            "pet_context": {
                "name": (self.app.pet or {}).get("name"),
                "mood": ((self.app.pet or {}).get("state") or {}).get("current_mood"),
                "energy": ((self.app.pet or {}).get("state") or {}).get("energy"),
                "personality": (self.app.pet or {}).get("personality_label"),
            },
        }
        try:
            result = self.app.api.post("/api/chat", payload, timeout=150)
        except ApiError as exc:
            self.app._ui(lambda: self._fail(str(exc)))
            return
        reply = str(result.get("reply") or "").strip() or "（它没说出话）"
        sid = result.get("session_id")
        self.app._ui(lambda: self._finish_ask(text, reply, sid))

    def _finish_ask(self, question: str, reply: str, session_id: str | None) -> None:
        self._set_busy(False)
        self._set_badge("已回答", "ok")
        if session_id and session_id != self.app.cfg.session_id:
            self.app.cfg.session_id = str(session_id)
            self.app.cfg.save()
        self._history.append((question, reply))
        self._history = self._history[-12:]
        chunks = []
        for ask, answer in self._history:
            chunks.append(f"你：{ask}")
            chunks.append(f"它：{answer}")
        self._write_result("\n\n".join(chunks))
        self.input.delete("1.0", "end")
        self._sync_placeholder()
        self.app.animator.play("happy", 1.0)

    def _fail(self, message: str) -> None:
        self._set_busy(False)
        self._set_badge("出错了", "bad")
        self._write_result(message)
        self.app.show_bubble(message[:60], seconds=5)

    def _write_result(self, text: str) -> None:
        self.result.configure(state="normal")
        self.result.delete("1.0", "end")
        self.result.insert("1.0", text)
        self.result.see("end")
        self.result.configure(state="disabled")
        self.empty_hint.place_forget()

    # ------------------------------------------------------------ 徽章
    def _set_badge(self, text: str, tone: str) -> None:
        colors = self.app.palette
        self.cv.delete("badge")
        if not text:
            return
        color = {
            "ok": colors["ok"], "warn": colors["warn"],
            "bad": colors["bad"], "muted": colors["muted"],
        }.get(tone, colors["muted"])
        font = tkfont.Font(family=self.app.family, size=-self.px(9), weight="bold")
        text_w = font.measure(text)
        pad = self.px(16)
        x1, y1 = pad, self.badge_y
        x2, y2 = x1 + text_w + pad, y1 + self.px(20)
        round_polygon(self.cv, x1, y1, x2, y2, self.px(10), fill=colors["card2"], outline="", tags="badge")
        self.cv.create_oval(x1 + self.px(7), y1 + self.px(8), x1 + self.px(11), y1 + self.px(12),
                            fill=color, outline="", tags="badge")
        self.cv.create_text(x1 + self.px(16), (y1 + y2) / 2, text=text, anchor="w",
                            fill=colors["text"], font=font, tags="badge")

    # ------------------------------------------------------------ 菜单 / 拖动
    def _popup_menu(self) -> None:
        colors = self.app.palette
        menu = tk.Menu(
            self.win, tearoff=0, bg=colors["card"], fg=colors["text"],
            activebackground=colors["accent"], activeforeground=colors["accent_fg"],
            bd=0, relief="flat", font=self.app.tk_font(10),
        )
        menu.add_command(label="打开 LifeOS 首页", command=lambda: self.app.open_web("/"))
        menu.add_command(label="打开 LifeOS 首页", command=lambda: self.app.open_web("/"))
        menu.add_separator()
        size_menu = tk.Menu(menu, tearoff=0, bg=colors["card"], fg=colors["text"],
                            activebackground=colors["accent"], activeforeground=colors["accent_fg"])
        for key, label in SIZE_LABELS.items():
            mark = "✓ " if key == self.app.cfg.size else "    "
            size_menu.add_command(label=f"{mark}{label}", command=lambda k=key: self._change_size(k))
        menu.add_cascade(label="大小", menu=size_menu)
        menu.add_command(
            label=("关闭动画" if self.app.cfg.anim else "开启动画"),
            command=self.app.toggle_anim,
        )
        menu.add_separator()
        menu.add_command(label="退出桌面宠物", command=self.app.quit)
        try:
            menu.tk_popup(self.win.winfo_pointerx(), self.win.winfo_pointery())
        finally:
            menu.grab_release()

    def _change_size(self, size: str) -> None:
        self.app.set_size(size)
        self.win.withdraw()
        self._build_after_resize()

    def _build_after_resize(self) -> None:
        for child in list(self.cv.children.values()):
            child.destroy()
        self.cv.destroy()
        self._build()

    def _start_drag(self, event: tk.Event) -> None:
        self._drag = (event.x_root, event.y_root, self.win.winfo_x(), self.win.winfo_y())

    def _on_drag(self, event: tk.Event) -> None:
        if not self._drag:
            return
        sx, sy, wx, wy = self._drag
        self.win.geometry(f"+{wx + event.x_root - sx}+{wy + event.y_root - sy}")

    def _end_drag(self, _event: tk.Event) -> None:
        self._drag = None


# ---------------------------------------------------------------- 进程管理（给 Web 设置卡用）


PID_FILE = ROOT / ".deepworks" / "tmp" / "desktop_pet.json"


def _read_pid_file() -> dict[str, Any]:
    try:
        raw = json.loads(PID_FILE.read_text("utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_pid_file(port: int) -> None:
    try:
        PID_FILE.parent.mkdir(parents=True, exist_ok=True)
        PID_FILE.write_text(json.dumps({
            "pid": os.getpid(), "port": int(port), "started_at": time.time(),
        }, ensure_ascii=False), "utf-8")
    except OSError:
        pass


def _clear_pid_file() -> None:
    try:
        PID_FILE.unlink()
    except OSError:
        pass


def _pid_alive(pid: int) -> bool:
    if not pid:
        return False
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel32.CloseHandle(handle)
        return code.value == 259  # STILL_ACTIVE
    except Exception:  # noqa: BLE001
        return False


def status() -> dict[str, Any]:
    info = _read_pid_file()
    pid = int(info.get("pid") or 0)
    running = _pid_alive(pid)
    if not running and info:
        _clear_pid_file()
    cfg = PetConfig.load()
    return {
        "running": running,
        "pid": pid if running else None,
        "started_at": info.get("started_at") if running else None,
        "size": cfg.size,
        "sizes": [{"key": k, "label": v} for k, v in SIZE_LABELS.items()],
        "anim": cfg.anim,
        "port": cfg.port,
        "platform": sys.platform,
        "supported": sys.platform == "win32",
    }


def start_background(port: int | None = None) -> dict[str, Any]:
    current = status()
    if current["running"]:
        return {"ok": True, "already": True, **current}
    if sys.platform != "win32":
        return {"ok": False, "error": "桌面宠物目前只支持 Windows"}
    cfg = PetConfig.load()
    if port:
        cfg.port = int(port)
    cfg.save()
    flags = 0
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        flags = subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
    try:
        process = subprocess.Popen(
            [sys.executable, "-m", "lifeos.desktop_pet", "--port", str(cfg.port)],
            cwd=str(ROOT),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
    except OSError as exc:
        return {"ok": False, "error": f"启动失败：{exc}"}
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if not _pid_alive(process.pid):
            break
        info = _read_pid_file()
        if int(info.get("pid") or 0) == process.pid:
            break
        time.sleep(0.2)
    return {"ok": True, "already": False, **status()}


def stop_background() -> dict[str, Any]:
    info = _read_pid_file()
    pid = int(info.get("pid") or 0)
    if pid and _pid_alive(pid):
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError:
            pass
    _clear_pid_file()
    return {"ok": True, **status()}


def update_config(payload: dict[str, Any]) -> dict[str, Any]:
    cfg = PetConfig.load()
    if payload.get("size") in SIZE_PRESETS:
        cfg.size = str(payload["size"])
    if "anim" in payload:
        cfg.anim = bool(payload["anim"])
    if payload.get("theme") in ("auto", "light", "dark"):
        cfg.theme = str(payload["theme"])
    cfg.save()
    return {"ok": True, **status()}


# ---------------------------------------------------------------- 入口


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LifeOS 桌面宠物")
    parser.add_argument("--port", type=int, default=None, help="LifeOS 服务端口")
    parser.add_argument("--size", choices=sorted(SIZE_PRESETS), default=None, help="宠物大小")
    parser.add_argument("--no-spawn-server", action="store_true", help="不自动启动 LifeOS 服务")
    parser.add_argument("--reset-position", action="store_true", help="回到默认位置")
    args = parser.parse_args(argv)

    if sys.platform != "win32":
        print("桌面宠物目前只支持 Windows。", file=sys.stderr)
        return 2

    if not acquire_single_instance():
        signal_existing_instance()
        print("桌面宠物已经在运行了，已经帮它把面板叫出来。")
        return 0

    enable_dpi_awareness()
    try:
        PING_FILE.unlink()
    except OSError:
        pass

    cfg = PetConfig.load()
    if args.port:
        cfg.port = int(args.port)
    if args.size:
        cfg.size = args.size
    if args.no_spawn_server:
        cfg.spawn_server = False
    if args.reset_position:
        cfg.x_ratio = cfg.y_ratio = -1.0
    cfg.save()
    _write_pid_file(cfg.port)

    app = DesktopPetApp(cfg)
    try:
        app.run()
    except KeyboardInterrupt:
        app.quit()
    finally:
        _clear_pid_file()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
