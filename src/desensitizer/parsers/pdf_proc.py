"""PDF (.pdf) processor with single-pass rawdict char-to-bbox mapping (replaces slow
and imprecise `page.search_for`), fast text-only `apply_redactions`, 2-pass canonical
reconciliation, scanned-page OCR, red-stamp masking, caching, and progress callbacks.
"""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
import threading
from typing import Callable, Dict, List, Optional, Tuple

import pymupdf as fitz

from desensitizer.engine.detector import (
    apply_reconciliation_to_entities,
    detect_entities,
    reconcile_known_entities,
)
from desensitizer.engine.presets import effective_options, extract_defined_aliases
from desensitizer.engine.redactor import RedactionSession
from desensitizer.engine.report import sha256_bytes
from desensitizer.models import DetectedEntity, RedactionOptions
from desensitizer.parsers.base import AnalyzeResult, ProcessedResult, make_redacted_filename
from desensitizer.parsers.ocr_proc import _estimate_sub_bbox, detect_red_stamp_bboxes, ocr_image_bytes

_TEXT_PAGE_MIN_CHARS = 20
_OCR_RENDER_DPI = 180
_STAMP_RENDER_DPI = 120
_MIN_STAMP_PX = 80
_MIN_STAMP_PT = 36.0
_MAX_OCR_CACHE_PAGES = 200

ProgressCallback = Optional[Callable[[int, int, str], None]]

_CACHE_LOCK = threading.Lock()
_OCR_CACHE: "OrderedDict[Tuple[str, int, int], tuple[list, float, float]]" = OrderedDict()
_STAMP_CACHE: "OrderedDict[Tuple[str, int, int], tuple[list, float, float]]" = OrderedDict()

# Check PyMuPDF graphics redaction constant compatibility
_NO_IMAGE_REDACT = getattr(fitz, "PDF_REDACT_IMAGE_NONE", 0)
_NO_GRAPHICS_REDACT = getattr(fitz, "PDF_REDACT_LINE_ART_NONE", 0)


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
    zoom = 24.0 / 72.0
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
    mv = memoryview(pix.samples)
    total = len(mv)
    hits = 0
    for i in range(0, total - 2, 3):
        r = mv[i]
        if r >= 140 and (r - mv[i + 1]) >= 55 and (r - mv[i + 2]) >= 55:
            hits += 1
            if hits >= 6:
                return True
    return False


def _extract_page_chars(page: fitz.Page) -> tuple[str, List[Optional[Tuple[float, float, float, float]]]]:
    """Extract exact page text + parallel per-character bbox list in a single C call.

    Joins CJK-to-CJK single line breaks (e.g. wrapped company names or addresses) so
    entities broken across two PDF lines are detected and redacted across BOTH lines!
    """
    raw = page.get_text("rawdict")
    chars: List[str] = []
    bboxes: List[Optional[Tuple[float, float, float, float]]] = []
    for block in raw.get("blocks", ()):
        if block.get("type", 0) != 0:
            continue
        lines = block.get("lines", ())
        for l_idx, line in enumerate(lines):
            line_chars: List[str] = []
            line_bbs: List[Optional[Tuple[float, float, float, float]]] = []
            for span in line.get("spans", ()):
                for ch in span.get("chars", ()):
                    c = ch.get("c", "")
                    if not c:
                        continue
                    bb = ch.get("bbox")
                    line_chars.append(c)
                    line_bbs.append((float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3])) if bb else None)
            if not line_chars:
                continue
            if l_idx > 0 and chars:
                prev_c = chars[-1]
                next_c = line_chars[0]
                is_cjk_wrap = (
                    "\u4e00" <= prev_c <= "\u9fff"
                    and ("\u4e00" <= next_c <= "\u9fff" or next_c.isdigit() or ("A" <= next_c <= "Z"))
                ) or (
                    prev_c.isdigit()
                    and "\u4e00" <= next_c <= "\u9fff"
                )
                if not is_cjk_wrap:
                    chars.append("\n")
                    bboxes.append(None)
            chars.extend(line_chars)
            bboxes.extend(line_bbs)
        chars.append("\n")
        bboxes.append(None)
    return "".join(chars), bboxes


def _span_to_line_rects(
    bboxes: List[Optional[Tuple[float, float, float, float]]],
    start: int,
    end: int,
) -> List[fitz.Rect]:
    """Merge per-character bboxes for [start, end) into minimal per-line fitz.Rects."""
    rects: List[fitz.Rect] = []
    cur: Optional[List[float]] = None
    for idx in range(max(0, start), min(end, len(bboxes))):
        bb = bboxes[idx]
        if bb is None:
            if cur is not None:
                rects.append(fitz.Rect(cur[0], cur[1], cur[2], cur[3]))
                cur = None
            continue
        x0, y0, x1, y1 = bb
        if x1 <= x0 or y1 <= y0:
            continue
        if cur is None:
            cur = [x0, y0, x1, y1]
        else:
            # New line if vertical center jumped significantly
            cur_cy = (cur[1] + cur[3]) * 0.5
            new_cy = (y0 + y1) * 0.5
            line_h = max(cur[3] - cur[1], y1 - y0, 1.0)
            if abs(new_cy - cur_cy) > line_h * 0.6:
                rects.append(fitz.Rect(cur[0], cur[1], cur[2], cur[3]))
                cur = [x0, y0, x1, y1]
            else:
                if x0 < cur[0]:
                    cur[0] = x0
                if y0 < cur[1]:
                    cur[1] = y0
                if x1 > cur[2]:
                    cur[2] = x1
                if y1 > cur[3]:
                    cur[3] = y1
    if cur is not None:
        rects.append(fitz.Rect(cur[0], cur[1], cur[2], cur[3]))
    return rects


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
        page_texts = [p.get_text("text") for p in doc]
        aliases: Dict[str, str] = dict(shared_aliases or {})
        if opts.auto_extract_aliases:
            aliases.update(extract_defined_aliases("\n".join(page_texts)))

        # Pass 1: detect once per page + collect for canonical reconciliation
        page_records: List[tuple[int, bool, str, List[DetectedEntity], list]] = []
        all_raw_lists: List[List[DetectedEntity]] = []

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
                    box_ents = []
                    for box in boxes:
                        ents = detect_entities(box.text, opts, extra_aliases=aliases)
                        box_ents.append((box.text, ents))
                        all_raw_lists.append(ents)
                    page_records.append((page_idx, True, "", [], box_ents))
            else:
                ents = detect_entities(text, opts, extra_aliases=aliases)
                all_raw_lists.append(ents)
                page_records.append((page_idx, False, text, ents, []))

        known, trim_map = reconcile_known_entities(all_raw_lists)

        # Pass 2: fast reconciliation merge (zero re-running jieba/regexes)
        for _, is_scanned, text, raw_ents, box_ents in page_records:
            if is_scanned:
                for btxt, bents in box_ents:
                    ents = apply_reconciliation_to_entities(btxt, bents, opts, known, trim_map)
                    redacted = sess.redact_text(btxt, ents)
                    if len("\n".join(snippets)) < 1200:
                        snippets.append(redacted)
            else:
                ents = apply_reconciliation_to_entities(text, raw_ents, opts, known, trim_map)
                redacted = sess.redact_text(text, ents)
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
        # Single-pass rawdict extraction for text pages (replaces slow search_for!)
        page_entries: List[tuple[int, fitz.Page, bool, str, List[Optional[Tuple[float, float, float, float]]]]] = []
        all_texts: List[str] = []

        for page_idx, page in enumerate(doc, start=1):
            text, char_bboxes = _extract_page_chars(page)
            is_scanned = len(text.strip()) < _TEXT_PAGE_MIN_CHARS and _page_has_substantive_image(page)
            page_entries.append((page_idx, page, is_scanned, text, char_bboxes))
            if not is_scanned:
                all_texts.append(text)

        aliases: Dict[str, str] = dict(shared_aliases or {})
        if opts.auto_extract_aliases and all_texts:
            # Use PyMuPDF's native line-broken text for ^-anchored Definitions-table regexes
            alias_texts = [p.get_text("text") for p in doc]
            aliases.update(extract_defined_aliases("\n".join(alias_texts)))

        # Pass 1: detect entities once per page
        raw_per_page: List[tuple[list, list]] = []
        all_raw_lists: List[List[DetectedEntity]] = []

        for page_idx, page, is_scanned, text, char_bboxes in page_entries:
            if progress_cb:
                tag = " (OCR)" if (is_scanned and opts.enable_ocr) else ""
                progress_cb(page_idx, total_pages, f"第 {page_idx}/{total_pages} 页{tag}")

            if is_scanned:
                if not opts.enable_ocr:
                    raw_per_page.append(([], []))
                    continue
                ocr_pages += 1
                boxes, sx, sy, png_bytes = _get_cached_ocr(doc_hash, page_idx, page)
                box_ents = []
                for box in boxes:
                    ents = detect_entities(box.text, opts, extra_aliases=aliases)
                    box_ents.append((box, ents))
                    all_raw_lists.append(ents)
                raw_per_page.append((box_ents, [sx, sy, png_bytes]))
            else:
                ents = detect_entities(text, opts, extra_aliases=aliases)
                all_raw_lists.append(ents)
                raw_per_page.append((ents, []))

        known, trim_map = reconcile_known_entities(all_raw_lists)

        # Pass 2: apply exact span bboxes + fast apply_redactions flags
        for (page_idx, page, is_scanned, text, char_bboxes), (raw_ents, ocr_meta) in zip(page_entries, raw_per_page):
            if is_scanned:
                if not opts.enable_ocr:
                    all_redacted_text.append(f"--- 第 {page_idx} 页（扫描页，未启用 OCR） ---")
                    continue
                sx, sy, png_bytes = ocr_meta
                page_lines: List[str] = []
                for box, bents in raw_ents:
                    entities = apply_reconciliation_to_entities(box.text, bents, opts, known, trim_map)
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
                entities = apply_reconciliation_to_entities(text, raw_ents, opts, known, trim_map)
                redacted_page_text = sess.redact_text(text, entities)
                all_redacted_text.append(f"--- 第 {page_idx} 页 ---\n" + redacted_page_text)

                has_text_redact = False
                for ent in entities:
                    entry = sess.get_or_assign(ent.category, ent.value, count_hit=False)
                    rects = _span_to_line_rects(char_bboxes, ent.start, ent.end)
                    for rect in rects:
                        page.add_redact_annot(
                            rect,
                            text=entry.ascii_placeholder,
                            fill=(0.08, 0.08, 0.08),
                            text_color=(1, 1, 1),
                            fontsize=7,
                        )
                        has_text_redact = True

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
                elif has_text_redact:
                    # Fast path: skip full-page image & vector-graphics scanning on text-only redactions
                    try:
                        page.apply_redactions(images=_NO_IMAGE_REDACT, graphics=_NO_GRAPHICS_REDACT)
                    except TypeError:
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
