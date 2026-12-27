"""PDF (.pdf) processor supporting true text-stream redaction, scanned-page OCR, caching, and page progress."""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
import threading
from typing import Callable, Dict, List, Optional, Tuple

import pymupdf as fitz

from desensitizer.engine.detector import detect_entities
from desensitizer.engine.presets import effective_options, extract_defined_aliases
from desensitizer.engine.redactor import RedactionSession
from desensitizer.engine.report import sha256_bytes
from desensitizer.models import RedactionOptions
from desensitizer.parsers.base import AnalyzeResult, ProcessedResult, make_redacted_filename
from desensitizer.parsers.ocr_proc import _estimate_sub_bbox, detect_red_stamp_bboxes, ocr_image_bytes

_TEXT_PAGE_MIN_CHARS = 20
_OCR_RENDER_DPI = 180
_STAMP_RENDER_DPI = 120
_MIN_STAMP_PX = 80
_MIN_STAMP_PT = 36.0
_MAX_OCR_CACHE_PAGES = 200

ProgressCallback = Optional[Callable[[int, int, str], None]]

# Bounded in-memory cache so "Scan Preview -> One-click Redact" reuses OCR & stamp results
_CACHE_LOCK = threading.Lock()
_OCR_CACHE: "OrderedDict[Tuple[str, int, int], tuple[list, float, float]]" = OrderedDict()
_STAMP_CACHE: "OrderedDict[Tuple[str, int, int], tuple[list, float, float]]" = OrderedDict()


def _cache_get(cache: OrderedDict, key: Tuple[str, int, int]):
    with _CACHE_LOCK:
        val = cache.get(key)
        if val is not None:
            cache.move_to_end(key)
        return val


def _cache_set(cache: OrderedDict, key: Tuple[str, int, int], val) -> None:
    with _CACHE_LOCK:
        cache[key] = val
        cache.move_to_end(key)
        while len(cache) > _MAX_OCR_CACHE_PAGES:
            cache.popitem(last=False)


def _render_page_png(page: fitz.Page, dpi: int = _OCR_RENDER_DPI) -> tuple[bytes, float, float]:
    zoom = dpi / 72.0
    mat = fitz.Matrix(zoom, zoom)
    pix = page.get_pixmap(matrix=mat, alpha=False)
    scale_x = page.rect.width / float(pix.width)
    scale_y = page.rect.height / float(pix.height)
    return pix.tobytes("png"), scale_x, scale_y


def _page_has_substantive_image(page: fitz.Page) -> bool:
    """Skip tiny header logos/icons so text-only PDFs avoid unnecessary full-page rendering."""
    imgs = page.get_images(full=True)
    if not imgs:
        return False
    for img in imgs:
        xref = img[0]
        width = img[2] if len(img) > 2 else 0
        height = img[3] if len(img) > 3 else 0
        if width and height and (width < _MIN_STAMP_PX or height < _MIN_STAMP_PX):
            continue
        try:
            rects = page.get_image_rects(xref)
        except Exception:
            rects = []
        if not rects:
            return True
        if any(r.width >= _MIN_STAMP_PT and r.height >= _MIN_STAMP_PT for r in rects):
            return True
    return False


def _page_has_red_pixels_fast(page: fitz.Page) -> bool:
    """Cheap 24-DPI RGB thumbnail probe to skip full-page OpenCV stamp detection on pages with no red ink."""
    zoom = 24.0 / 72.0
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
    samples = pix.samples
    # Check strided RGB pixels for red-dominant ink (R>=140, R-G>=55, R-B>=55)
    mv = memoryview(samples)
    total = len(mv)
    hits = 0
    for i in range(0, total - 2, 3):
        r = mv[i]
        if r >= 140 and (r - mv[i + 1]) >= 55 and (r - mv[i + 2]) >= 55:
            hits += 1
            if hits >= 6:
                return True
    return False


def _get_cached_ocr(
    doc_hash: str,
    page_idx: int,
    page: fitz.Page,
    dpi: int = _OCR_RENDER_DPI,
) -> tuple[list, float, float, Optional[bytes]]:
    key = (doc_hash, page_idx, dpi)
    cached = _cache_get(_OCR_CACHE, key)
    if cached is not None:
        boxes, sx, sy = cached
        return boxes, sx, sy, None
    png_bytes, sx, sy = _render_page_png(page, dpi=dpi)
    boxes = ocr_image_bytes(png_bytes)
    _cache_set(_OCR_CACHE, key, (boxes, sx, sy))
    return boxes, sx, sy, png_bytes


def _get_cached_stamps(
    doc_hash: str,
    page_idx: int,
    page: fitz.Page,
    dpi: int = _STAMP_RENDER_DPI,
    png_bytes: Optional[bytes] = None,
    sx: Optional[float] = None,
    sy: Optional[float] = None,
) -> tuple[list, float, float]:
    key = (doc_hash, page_idx, dpi)
    cached = _cache_get(_STAMP_CACHE, key)
    if cached is not None:
        return cached
    if png_bytes is None or sx is None or sy is None:
        png_bytes, sx, sy = _render_page_png(page, dpi=dpi)
    stamps = detect_red_stamp_bboxes(png_bytes)
    val = (stamps, sx, sy)
    _cache_set(_STAMP_CACHE, key, val)
    return val


def _open_pdf_safe(data: bytes) -> fitz.Document:
    try:
        doc = fitz.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise ValueError("PDF 文件损坏或格式无效。") from exc
    if doc.is_encrypted and not doc.authenticate(""):
        doc.close()
        raise ValueError("PDF 文件已加密，请先解除密码保护后再脱敏。")
    return doc


def analyze_pdf(
    data: bytes,
    options: RedactionOptions,
    session: Optional[RedactionSession] = None,
    shared_aliases: Optional[Dict[str, str]] = None,
    progress_cb: ProgressCallback = None,
) -> AnalyzeResult:
    opts = effective_options(options)
    doc_hash = sha256_bytes(data)
    doc = _open_pdf_safe(data)
    sess = session or RedactionSession(strategy=opts.strategy)
    hits_before = sess.total_hits
    ocr_pages = 0
    snippets: List[str] = []

    try:
        total_pages = len(doc)
        # Extract text once per page and reuse for alias scanning, scanned-page detection, and entity detection
        page_texts = [p.get_text("text") for p in doc]
        aliases: Dict[str, str] = dict(shared_aliases or {})
        if opts.auto_extract_aliases:
            aliases.update(extract_defined_aliases("\n".join(page_texts)))

        for page_idx, page in enumerate(doc, start=1):
            text = page_texts[page_idx - 1]
            is_scanned = len(text.strip()) < _TEXT_PAGE_MIN_CHARS and _page_has_substantive_image(page)
            if progress_cb:
                tag = " (OCR)" if (is_scanned and opts.enable_ocr) else ""
                progress_cb(page_idx, total_pages, f"第 {page_idx}/{total_pages} 页{tag}")

            if is_scanned:
                if opts.enable_ocr:
                    ocr_pages += 1
                    boxes, _, _, _ = _get_cached_ocr(doc_hash, page_idx, page)
                    for box in boxes:
                        entities = detect_entities(box.text, opts, extra_aliases=aliases)
                        redacted = sess.redact_text(box.text, entities)
                        if len("\n".join(snippets)) < 1200:
                            snippets.append(redacted)
            else:
                entities = detect_entities(text, opts, extra_aliases=aliases)
                redacted = sess.redact_text(text, entities)
                if len("\n".join(snippets)) < 1200:
                    snippets.append(redacted)
    finally:
        doc.close()

    groups = sess.get_entity_groups()
    return AnalyzeResult(
        file_type="pdf",
        total_hits=sess.total_hits - hits_before,
        unique_count=len(groups),
        ocr_pages=ocr_pages,
        category_counts=sess.get_category_counts(),
        entities=groups,
        preview_snippet="\n".join(snippets)[:1200],
    )


def redact_pdf(
    data: bytes,
    filename: str,
    options: RedactionOptions,
    session: Optional[RedactionSession] = None,
    shared_aliases: Optional[Dict[str, str]] = None,
    progress_cb: ProgressCallback = None,
) -> ProcessedResult:
    opts = effective_options(options)
    doc_hash = sha256_bytes(data)
    doc = _open_pdf_safe(data)
    sess = session or RedactionSession(strategy=opts.strategy)
    hits_before = sess.total_hits
    ocr_pages = 0
    stamp_count = 0
    all_redacted_text: List[str] = []

    try:
        total_pages = len(doc)
        page_texts = [p.get_text("text") for p in doc]
        aliases: Dict[str, str] = dict(shared_aliases or {})
        if opts.auto_extract_aliases:
            aliases.update(extract_defined_aliases("\n".join(page_texts)))

        for page_idx, page in enumerate(doc, start=1):
            text = page_texts[page_idx - 1]
            is_scanned = len(text.strip()) < _TEXT_PAGE_MIN_CHARS and _page_has_substantive_image(page)
            if progress_cb:
                tag = " (OCR)" if (is_scanned and opts.enable_ocr) else ""
                progress_cb(page_idx, total_pages, f"第 {page_idx}/{total_pages} 页{tag}")

            if is_scanned:
                if not opts.enable_ocr:
                    all_redacted_text.append(f"--- 第 {page_idx} 页（扫描页，未启用 OCR） ---")
                    continue
                ocr_pages += 1
                boxes, sx, sy, png_bytes = _get_cached_ocr(doc_hash, page_idx, page)
                page_lines: List[str] = []
                for box in boxes:
                    entities = detect_entities(box.text, opts, extra_aliases=aliases)
                    if not entities:
                        page_lines.append(box.text)
                        continue
                    for ent in entities:
                        entry = sess.get_or_assign(ent.category, ent.value, count_hit=True)
                        bx0, by0, bx1, by1 = _estimate_sub_bbox(box.bbox, len(box.text), ent.start, ent.end)
                        rect = fitz.Rect(bx0 * sx, by0 * sy, bx1 * sx, by1 * sy)
                        page.add_redact_annot(
                            rect,
                            text=entry.ascii_placeholder,
                            fill=(0.08, 0.08, 0.08),
                            text_color=(1, 1, 1),
                            fontsize=7,
                        )
                    line_out = box.text
                    for ent in sorted(entities, key=lambda e: e.start, reverse=True):
                        entry = sess.get_or_assign(ent.category, ent.value, count_hit=False)
                        line_out = line_out[: ent.start] + entry.placeholder + line_out[ent.end :]
                    page_lines.append(line_out)
                if opts.mask_red_stamps:
                    stamps, ssx, ssy = _get_cached_stamps(
                        doc_hash, page_idx, page, dpi=_OCR_RENDER_DPI, png_bytes=png_bytes, sx=sx, sy=sy
                    )
                    for bx0, by0, bx1, by1 in stamps:
                        rect = fitz.Rect(bx0 * ssx, by0 * ssy, bx1 * ssx, by1 * ssy)
                        page.add_redact_annot(
                            rect,
                            text="[STAMP]",
                            fill=(0.08, 0.08, 0.08),
                            text_color=(1, 1, 1),
                            fontsize=7,
                        )
                        stamp_count += 1
                page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_PIXELS)
                all_redacted_text.append(f"--- 第 {page_idx} 页 (OCR) ---\n" + "\n".join(page_lines))
            else:
                entities = detect_entities(text, opts, extra_aliases=aliases)
                redacted_page_text = sess.redact_text(text, entities)
                all_redacted_text.append(f"--- 第 {page_idx} 页 ---\n" + redacted_page_text)

                seen_values = set()
                for ent in entities:
                    if ent.value in seen_values:
                        continue
                    seen_values.add(ent.value)
                    entry = sess.get_or_assign(ent.category, ent.value, count_hit=False)
                    rects = page.search_for(ent.value)
                    for rect in rects:
                        page.add_redact_annot(
                            rect,
                            text=entry.ascii_placeholder,
                            fill=(0.08, 0.08, 0.08),
                            text_color=(1, 1, 1),
                            fontsize=7,
                        )
                page_has_stamp = False
                if opts.mask_red_stamps and _page_has_substantive_image(page) and _page_has_red_pixels_fast(page):
                    stamps, ssx, ssy = _get_cached_stamps(doc_hash, page_idx, page, dpi=_STAMP_RENDER_DPI)
                    for bx0, by0, bx1, by1 in stamps:
                        rect = fitz.Rect(bx0 * ssx, by0 * ssy, bx1 * ssx, by1 * ssy)
                        page.add_redact_annot(
                            rect,
                            text="[STAMP]",
                            fill=(0.08, 0.08, 0.08),
                            text_color=(1, 1, 1),
                            fontsize=7,
                        )
                        stamp_count += 1
                        page_has_stamp = True
                if page_has_stamp:
                    page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_PIXELS)
                elif seen_values:
                    page.apply_redactions()

        if opts.strip_metadata:
            try:
                doc.set_metadata({})
                doc.del_xml_metadata()
            except Exception:
                pass

        out_bytes = doc.tobytes(garbage=2, deflate=True)
    finally:
        doc.close()

    mapping = sess.build_mapping_table(filename, doc_hash) if opts.reversible else None
    groups = sess.get_entity_groups()
    cat_counts = sess.get_category_counts()
    if stamp_count:
        cat_counts["红章遮盖"] = cat_counts.get("红章遮盖", 0) + stamp_count
    return ProcessedResult(
        output_bytes=out_bytes,
        output_filename=make_redacted_filename(filename),
        media_type="application/pdf",
        total_hits=(sess.total_hits - hits_before) + stamp_count,
        unique_entities=len(groups),
        ocr_pages=ocr_pages,
        category_counts=cat_counts,
        mapping=mapping,
        extra_text="\n\n".join(all_redacted_text),
        extra_text_filename=f"{Path(filename).stem}_提取文本_脱敏版.txt",
        placeholders=[g.placeholder for g in groups],
    )
