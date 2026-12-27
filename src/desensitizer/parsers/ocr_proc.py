"""Offline OCR processor using RapidOCR (ONNX CPU runtime) and Pillow masking."""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

from desensitizer.engine.detector import detect_entities
from desensitizer.engine.presets import effective_options
from desensitizer.engine.redactor import RedactionSession
from desensitizer.engine.report import sha256_bytes
from desensitizer.models import RedactionOptions
from desensitizer.parsers.base import (
    AnalyzeResult,
    ProcessedResult,
    find_windows_cjk_font,
    make_redacted_filename,
)

_OCR_ENGINE = None


@dataclass
class OCRBox:
    text: str
    bbox: Tuple[int, int, int, int]  # (x0, y0, x1, y1)


def get_ocr_engine():
    """Lazy singleton loader for RapidOCR so non-OCR runs stay fast."""
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR

        _OCR_ENGINE = RapidOCR()
    return _OCR_ENGINE


def detect_red_stamp_bboxes(img_bytes: bytes) -> List[Tuple[int, int, int, int]]:
    """Detect circular/oval red official stamps via OpenCV HSV thresholding."""
    try:
        import cv2
        import numpy as np
    except Exception:
        return []

    arr = np.frombuffer(img_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        return []
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    mask1 = cv2.inRange(hsv, np.array([0, 70, 60]), np.array([10, 255, 255]))
    mask2 = cv2.inRange(hsv, np.array([165, 70, 60]), np.array([180, 255, 255]))
    mask = cv2.bitwise_or(mask1, mask2)
    if int(cv2.countNonZero(mask)) < 400:
        return []

    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)

    contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    h_img, w_img = img.shape[:2]
    boxes: List[Tuple[int, int, int, int]] = []
    for cnt in contours:
        x, y, w, h = cv2.boundingRect(cnt)
        area = w * h
        if w < 35 or h < 35 or area < 1200:
            continue
        aspect = w / float(h)
        if not (0.45 <= aspect <= 2.2):
            continue
        roi = mask[y : y + h, x : x + w]
        red_ratio = float(np.count_nonzero(roi)) / float(area)
        if red_ratio < 0.08:
            continue
        pad = 6
        boxes.append((max(0, x - pad), max(0, y - pad), min(w_img, x + w + pad), min(h_img, y + h + pad)))
    return boxes


def ocr_image_bytes(data: bytes) -> List[OCRBox]:
    engine = get_ocr_engine()
    result, _ = engine(data)
    if not result:
        return []
    boxes: List[OCRBox] = []
    for item in result:
        if len(item) < 2:
            continue
        quad, text = item[0], str(item[1])
        xs = [float(pt[0]) for pt in quad]
        ys = [float(pt[1]) for pt in quad]
        bbox = (int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys)))
        boxes.append(OCRBox(text=text, bbox=bbox))
    return boxes


def _estimate_sub_bbox(
    bbox: Tuple[int, int, int, int], text_len: int, start: int, end: int
) -> Tuple[int, int, int, int]:
    """Proportionally slice an OCR line bbox to cover just the sensitive span."""
    x0, y0, x1, y1 = bbox
    if text_len <= 0:
        return bbox
    width = max(1, x1 - x0)
    sx0 = x0 + int(width * (start / text_len))
    sx1 = x0 + int(width * (end / text_len))
    pad = 2
    return (max(0, sx0 - pad), max(0, y0 - pad), sx1 + pad, y1 + pad)


def _load_label_font(height: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    font_size = max(10, min(28, int(height * 0.72)))
    font_path = find_windows_cjk_font()
    if font_path:
        try:
            return ImageFont.truetype(font_path, font_size)
        except OSError:
            pass
    return ImageFont.load_default()


def analyze_image(
    data: bytes,
    options: RedactionOptions,
    session: Optional[RedactionSession] = None,
    shared_aliases: Optional[Dict[str, str]] = None,
) -> AnalyzeResult:
    opts = effective_options(options)
    if not opts.enable_ocr:
        return AnalyzeResult(
            file_type="image",
            total_hits=0,
            unique_count=0,
            ocr_pages=0,
            category_counts={},
            entities=[],
            preview_snippet="[未启用 OCR，跳过图片文字识别]",
        )
    boxes = ocr_image_bytes(data)
    sess = session or RedactionSession(strategy=opts.strategy)
    hits_before = sess.total_hits
    lines: List[str] = []
    for box in boxes:
        entities = detect_entities(box.text, opts, extra_aliases=shared_aliases)
        lines.append(sess.redact_text(box.text, entities))
    groups = sess.get_entity_groups()
    return AnalyzeResult(
        file_type="image",
        total_hits=sess.total_hits - hits_before,
        unique_count=len(groups),
        ocr_pages=1,
        category_counts=sess.get_category_counts(),
        entities=groups,
        preview_snippet="\n".join(lines)[:1200],
    )


def redact_image(
    data: bytes,
    filename: str,
    options: RedactionOptions,
    session: Optional[RedactionSession] = None,
    shared_aliases: Optional[Dict[str, str]] = None,
) -> ProcessedResult:
    opts = effective_options(options)
    img = Image.open(io.BytesIO(data)).convert("RGB")
    draw = ImageDraw.Draw(img)
    sess = session or RedactionSession(strategy=opts.strategy)
    hits_before = sess.total_hits
    redacted_lines: List[str] = []
    ocr_pages = 0
    stamp_count = 0

    if opts.enable_ocr:
        ocr_pages = 1
        boxes = ocr_image_bytes(data)
        for box in boxes:
            entities = detect_entities(box.text, opts, extra_aliases=shared_aliases)
            if not entities:
                redacted_lines.append(box.text)
                continue
            for ent in entities:
                entry = sess.get_or_assign(ent.category, ent.value, count_hit=True)
                sb = _estimate_sub_bbox(box.bbox, len(box.text), ent.start, ent.end)
                draw.rectangle(sb, fill=(20, 20, 20))
                font = _load_label_font(sb[3] - sb[1])
                draw.text((sb[0] + 2, sb[1] + 1), entry.placeholder, fill=(255, 255, 255), font=font)
            line_out = box.text
            for ent in sorted(entities, key=lambda e: e.start, reverse=True):
                entry = sess.get_or_assign(ent.category, ent.value, count_hit=False)
                line_out = line_out[: ent.start] + entry.placeholder + line_out[ent.end :]
            redacted_lines.append(line_out)

    if opts.mask_red_stamps:
        for sb in detect_red_stamp_bboxes(data):
            draw.rectangle(sb, fill=(20, 20, 20))
            font = _load_label_font(min(28, sb[3] - sb[1]))
            draw.text((sb[0] + 4, sb[1] + 4), "[印章已遮盖]", fill=(255, 255, 255), font=font)
            stamp_count += 1

    ext = Path(filename).suffix.lower()
    if ext in (".jpg", ".jpeg"):
        fmt, media_type = "JPEG", "image/jpeg"
    elif ext == ".webp":
        fmt, media_type = "WEBP", "image/webp"
    elif ext == ".bmp":
        fmt, media_type = "BMP", "image/bmp"
    elif ext in (".tif", ".tiff"):
        fmt, media_type = "TIFF", "image/tiff"
    else:
        fmt, media_type = "PNG", "image/png"

    buf = io.BytesIO()
    img.save(buf, format=fmt)
    out_bytes = buf.getvalue()

    mapping = sess.build_mapping_table(filename, sha256_bytes(data)) if opts.reversible else None
    groups = sess.get_entity_groups()
    cat_counts = sess.get_category_counts()
    if stamp_count:
        cat_counts["红章遮盖"] = cat_counts.get("红章遮盖", 0) + stamp_count
    return ProcessedResult(
        output_bytes=out_bytes,
        output_filename=make_redacted_filename(filename),
        media_type=media_type,
        total_hits=(sess.total_hits - hits_before) + stamp_count,
        unique_entities=len(groups),
        ocr_pages=ocr_pages,
        category_counts=cat_counts,
        mapping=mapping,
        extra_text="\n".join(redacted_lines),
        extra_text_filename=f"{Path(filename).stem}_提取文本_脱敏版.txt",
        placeholders=[g.placeholder for g in groups],
    )
