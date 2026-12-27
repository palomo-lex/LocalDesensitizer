"""Excel (.xlsx) processor preserving formulas, numbers, and cell styles,
with cached 1-pass detection + cross-sheet canonical reconciliation.
"""

from __future__ import annotations

import io
import zipfile
from typing import Dict, List, Optional

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from desensitizer.engine.detector import (
    apply_reconciliation_to_entities,
    detect_entities,
    reconcile_known_entities,
)
from desensitizer.engine.presets import effective_options, extract_defined_aliases
from desensitizer.engine.redactor import RedactionSession, restore_text
from desensitizer.engine.report import sha256_bytes
from desensitizer.models import DetectedEntity, MappingTable, RedactionOptions
from desensitizer.parsers.base import AnalyzeResult, ProcessedResult, make_redacted_filename


def _is_redactable_cell(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and not value.startswith("=")


def _extract_xlsx_aliases(wb) -> dict[str, str]:
    lines: List[str] = []
    for ws in wb.worksheets:
        for row in ws.iter_rows(values_only=True):
            vals = [str(v).strip() for v in row if _is_redactable_cell(v)]
            if vals:
                lines.append(" ".join(vals))
    return extract_defined_aliases("\n".join(lines))


def _open_xlsx_safe(data: bytes):
    try:
        return load_workbook(io.BytesIO(data), data_only=False)
    except (zipfile.BadZipFile, InvalidFileException, KeyError, ValueError) as exc:
        raise ValueError("Excel 文件损坏或不是有效的 .xlsx 格式。") from exc


def _strip_xlsx_metadata(wb) -> None:
    props = wb.properties
    for attr in ("creator", "lastModifiedBy", "title", "subject", "description", "keywords", "category", "company"):
        if hasattr(props, attr):
            try:
                setattr(props, attr, "")
            except Exception:
                pass


def _scan_workbook_once(wb, opts: RedactionOptions, aliases: Dict[str, str]):
    cache: Dict[tuple[str, str], List[DetectedEntity]] = {}
    items: List[tuple[object, object, str, str, List[DetectedEntity]]] = []
    comment_items: List[tuple[object, str, List[DetectedEntity]]] = []
    for ws in wb.worksheets:
        col_headers: Dict[int, str] = {}
        for row_idx, row in enumerate(ws.iter_rows(), start=1):
            prev_text = ""
            for cell in row:
                # Track first non-empty string header per column (rows 1..3)
                if row_idx <= 3 and _is_redactable_cell(cell.value) and cell.column not in col_headers:
                    hdr = str(cell.value).strip()
                    if len(hdr) <= 20:
                        col_headers[cell.column] = hdr
                if _is_redactable_cell(cell.value):
                    text: str = cell.value  # type: ignore[assignment]
                    hint = f"{col_headers.get(cell.column, '')} {prev_text}".strip()
                    key = (text, hint)
                    ents = cache.get(key)
                    if ents is None:
                        ents = detect_entities(text, opts, context_hint=hint, extra_aliases=aliases)
                        cache[key] = ents
                    items.append((ws, cell, text, hint, ents))
                    prev_text = text.strip()
                # Also scan Excel cell comments (previously 100% blind!)
                if cell.comment is not None and isinstance(cell.comment.text, str) and cell.comment.text.strip():
                    ctext = cell.comment.text
                    ckey = (ctext, "")
                    cents = cache.get(ckey)
                    if cents is None:
                        cents = detect_entities(ctext, opts, extra_aliases=aliases)
                        cache[ckey] = cents
                    comment_items.append((cell, ctext, cents))
    all_raw = [ents for _, _, _, _, ents in items] + [cents for _, _, cents in comment_items]
    known, trim_map = reconcile_known_entities(all_raw)
    return items, comment_items, known, trim_map


def analyze_xlsx(
    data: bytes,
    options: RedactionOptions,
    session: Optional[RedactionSession] = None,
    shared_aliases: Optional[Dict[str, str]] = None,
) -> AnalyzeResult:
    opts = effective_options(options)
    wb = _open_xlsx_safe(data)
    aliases: Dict[str, str] = dict(shared_aliases or {})
    if opts.auto_extract_aliases:
        aliases.update(_extract_xlsx_aliases(wb))
    items, comment_items, known, trim_map = _scan_workbook_once(wb, opts, aliases)
    sess = session or RedactionSession(strategy=opts.strategy)
    hits_before = sess.total_hits
    snippets: List[str] = []

    for ws, cell, text, _, raw_ents in items:
        entities = apply_reconciliation_to_entities(text, raw_ents, opts, known, trim_map)
        redacted = sess.redact_text(text, entities)
        if entities and len("\n".join(snippets)) < 1200:
            snippets.append(f"[{ws.title}!{cell.coordinate}] {redacted}")
    for cell, ctext, cents in comment_items:
        entities = apply_reconciliation_to_entities(ctext, cents, opts, known, trim_map)
        redacted = sess.redact_text(ctext, entities)
        if entities and len("\n".join(snippets)) < 1200:
            snippets.append(f"[批注!{cell.coordinate}] {redacted}")

    groups = sess.get_entity_groups()
    return AnalyzeResult(
        file_type="xlsx",
        total_hits=sess.total_hits - hits_before,
        unique_count=len(groups),
        ocr_pages=0,
        category_counts=sess.get_category_counts(),
        entities=groups,
        preview_snippet="\n".join(snippets)[:1200],
    )


def redact_xlsx(
    data: bytes,
    filename: str,
    options: RedactionOptions,
    session: Optional[RedactionSession] = None,
    shared_aliases: Optional[Dict[str, str]] = None,
) -> ProcessedResult:
    opts = effective_options(options)
    wb = _open_xlsx_safe(data)
    aliases: Dict[str, str] = dict(shared_aliases or {})
    if opts.auto_extract_aliases:
        aliases.update(_extract_xlsx_aliases(wb))
    items, comment_items, known, trim_map = _scan_workbook_once(wb, opts, aliases)
    sess = session or RedactionSession(strategy=opts.strategy)
    hits_before = sess.total_hits

    for _, cell, text, _, raw_ents in items:
        entities = apply_reconciliation_to_entities(text, raw_ents, opts, known, trim_map)
        if entities:
            cell.value = sess.redact_text(text, entities)
    for cell, ctext, cents in comment_items:
        entities = apply_reconciliation_to_entities(ctext, cents, opts, known, trim_map)
        if entities:
            cell.comment.text = sess.redact_text(ctext, entities)
        if opts.strip_metadata and cell.comment.author:
            cell.comment.author = ""

    if opts.strip_metadata:
        _strip_xlsx_metadata(wb)

    buf = io.BytesIO()
    wb.save(buf)
    out_bytes = buf.getvalue()

    mapping = sess.build_mapping_table(filename, sha256_bytes(data)) if opts.reversible else None
    groups = sess.get_entity_groups()
    return ProcessedResult(
        output_bytes=out_bytes,
        output_filename=make_redacted_filename(filename),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        total_hits=sess.total_hits - hits_before,
        unique_entities=len(groups),
        ocr_pages=0,
        category_counts=sess.get_category_counts(),
        mapping=mapping,
        placeholders=[g.placeholder for g in groups],
    )


def restore_xlsx(data: bytes, mapping: MappingTable) -> tuple[bytes, int]:
    wb = _open_xlsx_safe(data)
    total = 0

    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if not _is_redactable_cell(cell.value):
                    continue
                restored, count = restore_text(cell.value, mapping)  # type: ignore[arg-type]
                if count:
                    cell.value = restored
                    total += count

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), total
