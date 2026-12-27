"""Plain text (.txt) and Markdown (.md) processor with encoding auto-detection
and canonical entity reconciliation.
"""

from __future__ import annotations

from typing import Dict, Optional

from desensitizer.engine.detector import (
    apply_reconciliation_to_entities,
    detect_entities,
    reconcile_known_entities,
)
from desensitizer.engine.presets import effective_options, extract_defined_aliases
from desensitizer.engine.redactor import RedactionSession, restore_text
from desensitizer.engine.report import sha256_bytes
from desensitizer.models import MappingTable, RedactionOptions
from desensitizer.parsers.base import AnalyzeResult, ProcessedResult, make_redacted_filename


def decode_text_bytes(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _detect_reconciled(text: str, opts: RedactionOptions, aliases: Dict[str, str]):
    raw_ents = detect_entities(text, opts, extra_aliases=aliases)
    known, trim_map = reconcile_known_entities([raw_ents])
    return apply_reconciliation_to_entities(text, raw_ents, opts, known, trim_map)


def analyze_text_file(
    data: bytes,
    options: RedactionOptions,
    session: Optional[RedactionSession] = None,
    shared_aliases: Optional[Dict[str, str]] = None,
) -> AnalyzeResult:
    opts = effective_options(options)
    text = decode_text_bytes(data)
    aliases: Dict[str, str] = dict(shared_aliases or {})
    if opts.auto_extract_aliases:
        aliases.update(extract_defined_aliases(text))
    sess = session or RedactionSession(strategy=opts.strategy)
    hits_before = sess.total_hits
    entities = _detect_reconciled(text, opts, aliases)
    redacted = sess.redact_text(text, entities)
    groups = sess.get_entity_groups()
    return AnalyzeResult(
        file_type="text",
        total_hits=sess.total_hits - hits_before,
        unique_count=len(groups),
        ocr_pages=0,
        category_counts=sess.get_category_counts(),
        entities=groups,
        preview_snippet=redacted[:1200],
    )


def redact_text_file(
    data: bytes,
    filename: str,
    options: RedactionOptions,
    session: Optional[RedactionSession] = None,
    shared_aliases: Optional[Dict[str, str]] = None,
) -> ProcessedResult:
    opts = effective_options(options)
    text = decode_text_bytes(data)
    aliases: Dict[str, str] = dict(shared_aliases or {})
    if opts.auto_extract_aliases:
        aliases.update(extract_defined_aliases(text))
    sess = session or RedactionSession(strategy=opts.strategy)
    hits_before = sess.total_hits
    entities = _detect_reconciled(text, opts, aliases)
    redacted = sess.redact_text(text, entities)
    out_bytes = redacted.encode("utf-8")
    mapping = sess.build_mapping_table(filename, sha256_bytes(data))
    groups = sess.get_entity_groups()
    return ProcessedResult(
        output_bytes=out_bytes,
        output_filename=make_redacted_filename(filename),
        media_type="text/plain; charset=utf-8",
        total_hits=sess.total_hits - hits_before,
        unique_entities=len(groups),
        ocr_pages=0,
        category_counts=sess.get_category_counts(),
        mapping=mapping,
        placeholders=[g.placeholder for g in groups],
    )


def restore_text_file(data: bytes, mapping: MappingTable) -> tuple[bytes, int]:
    text = decode_text_bytes(data)
    restored, count = restore_text(text, mapping)
    return restored.encode("utf-8"), count
