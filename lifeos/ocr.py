"""离线 OCR：图片 / PDF → 带坐标的文本块。

使用 RapidOCR（onnxruntime）本地推理，不联网、不上传图片。
首次调用会加载模型（约 3-5 秒），之后常驻内存。
"""
from __future__ import annotations

import io
import os
import tempfile
import threading
import time
from pathlib import Path

MAX_SIDE = 2400
_engine = None
_lock = threading.Lock()


def _get_engine():
    global _engine
    if _engine is None:
        with _lock:
            if _engine is None:
                from rapidocr_onnxruntime import RapidOCR

                _engine = RapidOCR()
    return _engine


def _load_image(source: str | bytes | Path):
    from PIL import Image

    if isinstance(source, (bytes, bytearray)):
        image = Image.open(io.BytesIO(source))
    else:
        image = Image.open(str(source))
    if image.mode not in ("RGB", "L"):
        image = image.convert("RGB")
    if image.mode == "L":
        image = image.convert("RGB")
    width, height = image.size
    scale = min(1.0, MAX_SIDE / max(width, height))
    if scale < 1.0:
        image = image.resize((int(width * scale), int(height * scale)))
    return image


def _pdf_images(source: bytes | str) -> list:
    import fitz  # PyMuPDF
    from PIL import Image

    if isinstance(source, (bytes, bytearray)):
        doc = fitz.open(stream=bytes(source), filetype="pdf")
    else:
        doc = fitz.open(str(source))
    pages = []
    for index in range(min(len(doc), 3)):
        pix = doc[index].get_pixmap(dpi=170)
        pages.append(Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB"))
    doc.close()
    return pages


def _run(image) -> list[dict]:
    engine = _get_engine()
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as handle:
        temp_path = handle.name
    try:
        image.save(temp_path)
        result, _elapsed = engine(temp_path)
    finally:
        try:
            os.unlink(temp_path)
        except OSError:
            pass

    blocks: list[dict] = []
    for item in result or []:
        try:
            box, text, score = item[0], item[1], float(item[2])
        except (IndexError, TypeError, ValueError):
            continue
        text = (text or "").strip()
        if not text:
            continue
        xs = [float(point[0]) for point in box]
        ys = [float(point[1]) for point in box]
        blocks.append({
            "text": text,
            "score": round(score, 4),
            "x0": min(xs), "y0": min(ys), "x1": max(xs), "y1": max(ys),
        })
    blocks.sort(key=lambda b: (round(b["y0"] / 12), b["x0"]))
    return blocks


def extract(source: str | bytes | Path, filename: str = "") -> dict:
    """返回 {blocks, text, width, height, kind, elapsed}。"""
    started = time.time()
    name = (filename or (source if isinstance(source, str) else "")).lower()
    is_pdf = name.endswith(".pdf") or (
        isinstance(source, (bytes, bytearray)) and bytes(source[:5]) == b"%PDF-"
    )

    if is_pdf:
        pages = _pdf_images(source)
        all_blocks: list[dict] = []
        offset = 0
        for page in pages:
            for block in _run(page):
                block["y0"] += offset
                block["y1"] += offset
                all_blocks.append(block)
            offset += page.height + 40
        width = max((p.width for p in pages), default=0)
        height = offset
        kind = "pdf"
    else:
        image = _load_image(source)
        all_blocks = _run(image)
        width, height = image.size
        kind = "image"

    text = "\n".join(block["text"] for block in all_blocks)
    return {
        "blocks": all_blocks,
        "text": text,
        "width": width,
        "height": height,
        "kind": kind,
        "elapsed": round(time.time() - started, 2),
        "engine": "rapidocr-onnxruntime",
    }
