"""Excel (.xlsx) processor that preserves formulas, numbers, and cell styles."""

from __future__ import annotations

import io
import zipfile
from typing import Dict, List, Optional

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from desensitizer.engine.detector import detect_entities
from desensitizer.engine.presets import effective_options, extract_defined_aliases
from desensitizer.engine.redactor import RedactionSession, restore_text
from desensitizer.engine.report import sha256_bytes
from desensitizer.models import MappingTable, RedactionOptions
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
    sess = session or RedactionSession(strategy=opts.strategy)
    hits_before = sess.total_hits
    snippets: List[str] = []

    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if not _is_redactable_cell(cell.value):
                    continue
                text = cell.value  # type: ignore[assignment]
                entities = detect_entities(text, opts, extra_aliases=aliases)
                redacted = sess.redact_text(text, entities)
                if entities and len("\n".join(snippets)) < 1200:
                    snippets.append(f"[{ws.title}!{cell.coordinate}] {redacted}")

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
    sess = session or RedactionSession(strategy=opts.strategy)
    hits_before = sess.total_hits

    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if not _is_redactable_cell(cell.value):
                    continue
                text = cell.value  # type: ignore[assignment]
                entities = detect_entities(text, opts, extra_aliases=aliases)
                if entities:
                    cell.value = sess.redact_text(text, entities)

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
