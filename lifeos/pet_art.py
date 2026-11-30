"""宠物序列帧渲染：给眼睛着色、缩放、贴到指定底色。

与 ``web/pet-cat.js`` 的 ``tintedSheet`` 保持一致：

* 素材是 160×160 一帧的横向精灵表，``<action>.png`` 为 RGBA，
  ``<action>-eye.png`` 是灰度遮罩（灰度值即 alpha）。
* 遮罩区域用 "color" 混合：保留原图明度，替换成用户选的色相/饱和度，
  瞳孔高光因为明度不同会自然保留。
* 像素风素材，缩放走最近邻，避免糊成一团。

另外提供 ``compose_on``：把带透明通道的帧贴到某个纯色背景上，
方便 tkinter 的 ``-transparentcolor`` 精确抠图（半透明边缘会留下暗边，
所以这里对 alpha 做阈值化，得到硬边像素）。
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Iterable

import numpy as np
from PIL import Image

FRAME_SIZE = 160

# 素材自带的动作，顺序与 pets.json 里的 animations 一致。
ACTIONS: tuple[str, ...] = ("idle", "blink", "walk", "run", "sleep", "happy", "think")


class SpriteError(RuntimeError):
    """素材缺失或损坏。"""


def hex_to_rgb(value: str) -> tuple[int, int, int]:
    text = str(value or "").strip().lstrip("#")
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    if len(text) != 6:
        raise ValueError(f"颜色格式不对：{value!r}")
    try:
        return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)
    except ValueError as exc:  # pragma: no cover - 防御性
        raise ValueError(f"颜色格式不对：{value!r}") from exc


def rgb_to_hex(rgb: Iterable[int]) -> str:
    r, g, b = (max(0, min(255, int(v))) for v in rgb)
    return f"#{r:02X}{g:02X}{b:02X}"


def _rgb_to_hsl(rgb: np.ndarray) -> tuple[float, float, float]:
    """单色 RGB(0-1) → HSL，只用来取目标色的 H/S。"""
    r, g, b = float(rgb[0]), float(rgb[1]), float(rgb[2])
    mx, mn = max(r, g, b), min(r, g, b)
    lightness = (mx + mn) / 2.0
    delta = mx - mn
    if delta == 0:
        return 0.0, 0.0, lightness
    saturation = delta / (1 - abs(2 * lightness - 1)) if lightness not in (0.0, 1.0) else 0.0
    if mx == r:
        hue = ((g - b) / delta) % 6
    elif mx == g:
        hue = (b - r) / delta + 2
    else:
        hue = (r - g) / delta + 4
    return hue / 6.0, min(1.0, saturation), lightness


def _hsl_to_rgb_array(hue: float, saturation: float, lightness: np.ndarray) -> np.ndarray:
    """固定 H/S，按像素明度还原 RGB（JS "color" 混合的核心）。"""
    chroma = (1 - np.abs(2 * lightness - 1)) * saturation
    hp = (hue * 6.0) % 6.0
    x = chroma * (1 - np.abs(hp % 2 - 1))
    zero = np.zeros_like(lightness)
    red = np.select(
        [hp < 1, hp < 2, hp < 3, hp < 4, hp < 5],
        [chroma, x, zero, zero, x],
        chroma,
    )
    green = np.select(
        [hp < 1, hp < 2, hp < 3, hp < 4, hp < 5],
        [x, chroma, chroma, x, zero],
        zero,
    )
    blue = np.select(
        [hp < 1, hp < 2, hp < 3, hp < 4, hp < 5],
        [zero, zero, x, chroma, chroma],
        x,
    )
    m = lightness - chroma / 2
    return np.stack([red + m, green + m, blue + m], axis=-1)


def tint_eyes(
    rgba: np.ndarray,
    mask: np.ndarray,
    color: str,
    *,
    threshold: float = 0.5,
) -> np.ndarray:
    """把遮罩覆盖的眼睛区域改成 ``color`` 的色相/饱和度。

    ``rgba``: (H, W, 4) uint8；``mask``: (H, W) uint8（灰度即 alpha）。
    返回新的 uint8 RGBA 数组，不修改入参。
    """
    if rgba.shape[:2] != mask.shape[:2]:
        raise SpriteError("眼睛遮罩尺寸与素材不一致")

    out = rgba.astype(np.float32) / 255.0
    alpha = mask.astype(np.float32) / 255.0
    if threshold > 0:
        alpha = (alpha >= threshold).astype(np.float32)

    rgb = out[..., :3]
    lightness = (rgb.max(axis=-1) + rgb.min(axis=-1)) / 2.0
    hue, saturation, _ = _rgb_to_hsl(np.asarray(hex_to_rgb(color), dtype=np.float32) / 255.0)
    if saturation <= 0.001:
        # 目标色是灰阶：color 混合等于把饱和度清零，这里直接跳过更省事。
        return rgba.copy()

    tinted = _hsl_to_rgb_array(hue, saturation, lightness)
    weight = alpha[..., None] * out[..., 3:4]
    out[..., :3] = rgb * (1 - weight) + tinted * weight
    return np.clip(out * 255.0 + 0.5, 0, 255).astype(np.uint8)


def compose_on(rgba: np.ndarray, bg_rgb: tuple[int, int, int]) -> Image.Image:
    """把 RGBA 贴到纯色底上，返回不透明 RGB 图（硬边，便于 tk 抠色）。"""
    alpha = (rgba[..., 3:4].astype(np.float32) / 255.0)
    rgb = rgba[..., :3].astype(np.float32)
    bg = np.asarray(bg_rgb, dtype=np.float32)
    flat = rgb * alpha + bg * (1.0 - alpha)
    return Image.fromarray(np.clip(flat + 0.5, 0, 255).astype(np.uint8), mode="RGB")


class SpriteSet:
    """某个品种 + 某个颜色的整套动作帧，带尺寸/底色缓存。"""

    def __init__(self, asset_dir: str | Path, cat: str, color: str) -> None:
        self.asset_dir = Path(asset_dir)
        self.cat = str(cat or "black")
        self.color = color or "#DDD5F5"
        self._sheet: dict[str, tuple[np.ndarray, np.ndarray | None]] = {}
        self._frames: dict[tuple[str, int, int, tuple[int, int, int]], Image.Image] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------ 素材
    @property
    def cat_dir(self) -> Path:
        return self.asset_dir / self.cat

    def available_actions(self) -> list[str]:
        return [a for a in ACTIONS if (self.cat_dir / f"{a}.png").exists()]

    def frame_count(self, action: str) -> int:
        sheet, _ = self._load(action)
        return max(1, sheet.shape[1] // FRAME_SIZE)

    def _load(self, action: str) -> tuple[np.ndarray, np.ndarray | None]:
        if action in self._sheet:
            return self._sheet[action]
        path = self.cat_dir / f"{action}.png"
        if not path.exists():
            raise SpriteError(f"找不到宠物素材：{path}")
        with Image.open(path) as img:
            sheet = np.array(img.convert("RGBA"))
        if sheet.shape[1] % FRAME_SIZE:
            raise SpriteError(f"精灵表宽度不是 {FRAME_SIZE} 的整数倍：{path.name}")
        eye_path = self.cat_dir / f"{action}-eye.png"
        mask: np.ndarray | None = None
        if eye_path.exists():
            with Image.open(eye_path) as img:
                grey = np.array(img.convert("L"))
            if grey.shape == sheet.shape[:2]:
                mask = grey
        self._sheet[action] = (sheet, mask)
        return sheet, mask

    # ------------------------------------------------------------ 渲染
    def frame(self, action: str, index: int, size: int, bg_rgb: tuple[int, int, int]) -> Image.Image:
        key = (action, int(index), int(size), bg_rgb)
        hit = self._frames.get(key)
        if hit is not None:
            return hit
        with self._lock:
            hit = self._frames.get(key)
            if hit is not None:
                return hit
            sheet, mask = self._load(action)
            total = max(1, sheet.shape[1] // FRAME_SIZE)
            idx = max(0, min(total - 1, int(index)))
            tile = np.ascontiguousarray(sheet[:, idx * FRAME_SIZE:(idx + 1) * FRAME_SIZE])
            if mask is not None:
                eye = np.ascontiguousarray(mask[:, idx * FRAME_SIZE:(idx + 1) * FRAME_SIZE])
                tile = tint_eyes(tile, eye, self.color)
            image = compose_on(tile, bg_rgb)
            if int(size) != FRAME_SIZE:
                image = image.resize((int(size), int(size)), Image.NEAREST)
            self._frames[key] = image
            return image

    def clear(self) -> None:
        with self._lock:
            self._frames.clear()
