"""PowerPoint (.pptx) processor covering slides, grouped shapes, tables, speaker notes,
cross-run formatting preservation, cached 1-pass detection + cross-slide canonical
reconciliation, and core metadata stripping.
"""

from __future__ import annotations

import io
import zipfile
from typing import Dict, Iterator, List, Optional

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.exc import PackageNotFoundError

from desensitizer.engine.detector import (
    apply_reconciliation_to_entities,
    detect_entities,
    reconcile_known_entities,
)
from desensitizer.engine.presets import effective_options, extract_defined_aliases
from desensitizer.engine.redactor import RedactionSession, build_restore_pairs, find_restore_spans
from desensitizer.engine.report import sha256_bytes
from desensitizer.models import DetectedEntity, MappingTable, RedactionOptions
from desensitizer.parsers.base import (
    AnalyzeResult,
    ProcessedResult,
    clear_core_properties,
    make_redacted_filename,
    replace_spans_in_runs,
)


def _open_pptx_safe(data: bytes):
    try:
        return Presentation(io.BytesIO(data))
    except (zipfile.BadZipFile, PackageNotFoundError, KeyError, ValueError) as exc:
        raise ValueError("PowerPoint 文件损坏或不是有效的 .pptx 格式。") from exc


def _iter_shape_text_frames(shapes) -> Iterator[tuple[object, str]]:
    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from _iter_shape_text_frames(shape.shapes)
            continue
        if shape.has_text_frame:
            yield shape.text_frame, ""
        if shape.has_table:
            tbl = shape.table
            col_headers: Dict[int, str] = {}
            for r_idx, row in enumerate(tbl.rows):
                prev = ""
                for c_idx, cell in enumerate(row.cells):
                    txt = cell.text_frame.text.strip()
                    if r_idx == 0 and txt and len(txt) <= 20:
                        col_headers[c_idx] = txt
                    hint = f"{col_headers.get(c_idx, '')} {prev}".strip()
                    yield cell.text_frame, hint
                    if txt:
                        prev = txt


def _iter_all_paragraphs(prs) -> Iterator[tuple[object, str]]:
    for slide in prs.slides:
        for tf, hint in _iter_shape_text_frames(slide.shapes):
            for p in tf.paragraphs:
                yield p, hint
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            for p in slide.notes_slide.notes_text_frame.paragraphs:
                yield p, ""


def _scan_pptx_once(prs, opts: RedactionOptions, aliases: Dict[str, str]):
    cache: Dict[tuple[str, str], List[DetectedEntity]] = {}
    items: List[tuple[object, str, List[DetectedEntity]]] = []
    for p, hint in _iter_all_paragraphs(prs):
        txt = p.text
        if not txt or not txt.strip():
            continue
        key = (txt, hint)
        ents = cache.get(key)
        if ents is None:
            ents = detect_entities(txt, opts, context_hint=hint, extra_aliases=aliases)
            cache[key] = ents
        items.append((p, txt, ents))
    known, trim_map = reconcile_known_entities([ents for _, _, ents in items])
    return items, known, trim_map


def analyze_pptx(
    data: bytes,
    options: RedactionOptions,
    session: Optional[RedactionSession] = None,
    shared_aliases: Optional[Dict[str, str]] = None,
) -> AnalyzeResult:
    opts = effective_options(options)
    prs = _open_pptx_safe(data)
    sess = session or RedactionSession(strategy=opts.strategy)
    hits_before = sess.total_hits
    snippets: List[str] = []

    aliases: Dict[str, str] = dict(shared_aliases or {})
    if opts.auto_extract_aliases:
        all_text = "\n".join(p.text for p, _ in _iter_all_paragraphs(prs) if p.text and p.text.strip())
        aliases.update(extract_defined_aliases(all_text))

    items, known, trim_map = _scan_pptx_once(prs, opts, aliases)
    for _, txt, raw_ents in items:
        entities = apply_reconciliation_to_entities(txt, raw_ents, opts, known, trim_map)
        redacted = sess.redact_text(txt, entities)
        if entities and len("\n".join(snippets)) < 1200:
            snippets.append(redacted)

    groups = sess.get_entity_groups()
    return AnalyzeResult(
        file_type="pptx",
        total_hits=sess.total_hits - hits_before,
        unique_count=len(groups),
        ocr_pages=0,
        category_counts=sess.get_category_counts(),
        entities=groups,
        preview_snippet="\n".join(snippets)[:1200],
    )


def redact_pptx(
    data: bytes,
    filename: str,
    options: RedactionOptions,
    session: Optional[RedactionSession] = None,
    shared_aliases: Optional[Dict[str, str]] = None,
) -> ProcessedResult:
    opts = effective_options(options)
    prs = _open_pptx_safe(data)
    sess = session or RedactionSession(strategy=opts.strategy)
    hits_before = sess.total_hits

    aliases: Dict[str, str] = dict(shared_aliases or {})
    if opts.auto_extract_aliases:
        all_text = "\n".join(p.text for p, _ in _iter_all_paragraphs(prs) if p.text and p.text.strip())
        aliases.update(extract_defined_aliases(all_text))

    items, known, trim_map = _scan_pptx_once(prs, opts, aliases)
    for p, txt, raw_ents in items:
        entities = apply_reconciliation_to_entities(txt, raw_ents, opts, known, trim_map)
        if entities:
            reps = [
                (e.start, e.end, sess.get_or_assign(e.category, e.value, count_hit=True).placeholder)
                for e in sorted(entities, key=lambda e: e.start)
            ]
            replace_spans_in_runs(list(p.runs), reps)

    if opts.strip_metadata:
        clear_core_properties(prs.core_properties)

    buf = io.BytesIO()
    prs.save(buf)
    out_bytes = buf.getvalue()
    mapping = sess.build_mapping_table(filename, sha256_bytes(data)) if opts.reversible else None
    groups = sess.get_entity_groups()
    return ProcessedResult(
        output_bytes=out_bytes,
        output_filename=make_redacted_filename(filename),
        media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        total_hits=sess.total_hits - hits_before,
        unique_entities=len(groups),
        ocr_pages=0,
        category_counts=sess.get_category_counts(),
        mapping=mapping,
        placeholders=[g.placeholder for g in groups],
    )


def restore_pptx(data: bytes, mapping: MappingTable) -> tuple[bytes, int]:
    prs = _open_pptx_safe(data)
    pairs = build_restore_pairs(mapping)
    total = 0
    for p, _ in _iter_all_paragraphs(prs):
        text = p.text
        if not text or not any(ph in text for ph, _ in pairs):
            continue
        reps = find_restore_spans(text, pairs)
        if reps:
            total += len(reps)
            replace_spans_in_runs(list(p.runs), reps)
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue(), total
