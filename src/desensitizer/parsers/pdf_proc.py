"""PDF (.pdf) processor supporting true text-stream redaction and scanned-page OCR."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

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


def _is_scanned_page(page: fitz.Page) -> bool:
    return len(page.get_text("text").strip()) < _TEXT_PAGE_MIN_CHARS


def _render_page_png(page: fitz.Page, dpi: int = _OCR_RENDER_DPI) -> tuple[bytes, float, float]:
    zoom = dpi / 72.0
    mat = fitz.Matrix(zoom, zoom)
    pix = page.get_pixmap(matrix=mat, alpha=False)
    scale_x = page.rect.width / float(pix.width)
    scale_y = page.rect.height / float(pix.height)
    return pix.tobytes("png"), scale_x, scale_y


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
) -> AnalyzeResult:
    opts = effective_options(options)
    doc = _open_pdf_safe(data)
    sess = session or RedactionSession(strategy=opts.strategy)
    hits_before = sess.total_hits
    ocr_pages = 0
    snippets: List[str] = []

    try:
        aliases: Dict[str, str] = dict(shared_aliases or {})
        if opts.auto_extract_aliases:
            aliases.update(extract_defined_aliases("\n".join(p.get_text("text") for p in doc)))
        for page in doc:
            if _is_scanned_page(page):
                if opts.enable_ocr:
                    ocr_pages += 1
                    png_bytes, _, _ = _render_page_png(page)
                    boxes = ocr_image_bytes(png_bytes)
                    for box in boxes:
                        entities = detect_entities(box.text, opts, extra_aliases=aliases)
                        redacted = sess.redact_text(box.text, entities)
                        if len("\n".join(snippets)) < 1200:
                            snippets.append(redacted)
            else:
                text = page.get_text("text")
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
) -> ProcessedResult:
    opts = effective_options(options)
    doc = _open_pdf_safe(data)
    sess = session or RedactionSession(strategy=opts.strategy)
    hits_before = sess.total_hits
    ocr_pages = 0
    stamp_count = 0
    all_redacted_text: List[str] = []

    try:
        aliases: Dict[str, str] = dict(shared_aliases or {})
        if opts.auto_extract_aliases:
            aliases.update(extract_defined_aliases("\n".join(p.get_text("text") for p in doc)))
        for page_idx, page in enumerate(doc, start=1):
            if _is_scanned_page(page):
                if not opts.enable_ocr:
                    all_redacted_text.append(f"--- 第 {page_idx} 页（扫描页，未启用 OCR） ---")
                    continue
                ocr_pages += 1
                png_bytes, sx, sy = _render_page_png(page)
                boxes = ocr_image_bytes(png_bytes)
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
                    for bx0, by0, bx1, by1 in detect_red_stamp_bboxes(png_bytes):
                        rect = fitz.Rect(bx0 * sx, by0 * sy, bx1 * sx, by1 * sy)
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
                text = page.get_text("text")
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
                if seen_values:
                    pass
                page_has_stamp = False
                if opts.mask_red_stamps and page.get_images():
                    png_bytes, sx, sy = _render_page_png(page, dpi=120)
                    for bx0, by0, bx1, by1 in detect_red_stamp_bboxes(png_bytes):
                        rect = fitz.Rect(bx0 * sx, by0 * sy, bx1 * sx, by1 * sy)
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

        out_bytes = doc.tobytes(garbage=4, deflate=True)
    finally:
        doc.close()

    mapping = sess.build_mapping_table(filename, sha256_bytes(data)) if opts.reversible else None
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
