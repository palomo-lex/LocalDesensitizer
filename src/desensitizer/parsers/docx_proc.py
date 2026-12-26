"""Word (.docx) processor covering body, tables, headers, footers, textboxes,
comments, footnotes, endnotes, track changes (w:ins/w:del), and metadata stripping.
"""

from __future__ import annotations

import io
import zipfile
from typing import Dict, Iterator, List, Optional, Tuple

from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from docx.table import Table
from docx.text.paragraph import Paragraph
from lxml import etree

from desensitizer.engine.detector import detect_entities
from desensitizer.engine.presets import effective_options, extract_defined_aliases
from desensitizer.engine.redactor import RedactionSession, build_restore_pairs, find_restore_spans
from desensitizer.engine.report import sha256_bytes
from desensitizer.models import MappingTable, RedactionOptions
from desensitizer.parsers.base import (
    AnalyzeResult,
    ProcessedResult,
    clear_core_properties,
    make_redacted_filename,
    replace_spans_in_runs,
)

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W = f"{{{_W_NS}}}"
_EXTRA_XML_PARTS = ("/word/comments.xml", "/word/footnotes.xml", "/word/endnotes.xml")


def _open_docx_safe(data: bytes) -> Document:
    try:
        return Document(io.BytesIO(data))
    except (zipfile.BadZipFile, PackageNotFoundError, KeyError, ValueError) as exc:
        raise ValueError("Word 文件损坏或不是有效的 .docx 格式。") from exc


def _iter_table_paragraphs(table: Table) -> Iterator[Tuple[Paragraph, str]]:
    seen_cells = set()
    for row in table.rows:
        prev_cell_text = ""
        for cell in row.cells:
            if cell._tc in seen_cells:
                continue
            seen_cells.add(cell._tc)
            for p in cell.paragraphs:
                yield p, prev_cell_text
            for nested in cell.tables:
                yield from _iter_table_paragraphs(nested)
            prev_cell_text = cell.text.strip()


def _iter_all_paragraphs(doc: Document) -> Iterator[Tuple[Paragraph, str]]:
    for p in doc.paragraphs:
        yield p, ""
    for table in doc.tables:
        yield from _iter_table_paragraphs(table)
    for section in doc.sections:
        for container in (
            section.header,
            section.footer,
            section.first_page_header,
            section.first_page_footer,
            section.even_page_header,
            section.even_page_footer,
        ):
            if container is None:
                continue
            for p in container.paragraphs:
                yield p, ""
            for table in container.tables:
                yield from _iter_table_paragraphs(table)


def _iter_roots(doc: Document) -> Iterator[etree._Element]:
    seen = set()
    roots: List[etree._Element] = [doc.element.body]
    for section in doc.sections:
        for container in (section.header, section.footer):
            if container is not None:
                roots.append(container._element)
    for root in roots:
        if id(root) not in seen:
            seen.add(id(root))
            yield root


def _iter_textbox_paragraphs(doc: Document) -> Iterator[etree._Element]:
    for root in _iter_roots(doc):
        yield from root.xpath(".//w:txbxContent//w:p")


def _iter_revision_nodes(doc: Document) -> Iterator[Tuple[etree._Element, bool]]:
    for root in _iter_roots(doc):
        for elem in root.xpath(".//w:ins"):
            yield elem, False
        for elem in root.xpath(".//w:del"):
            yield elem, True


def _iter_extra_xml_parts(doc: Document) -> Iterator[object]:
    for part in doc.part.package.parts:
        if str(part.partname).lower().endswith(_EXTRA_XML_PARTS):
            yield part


def _xml_text_nodes(elem: etree._Element, is_del: bool = False) -> List[etree._Element]:
    return elem.findall(f".//{_W}{'delText' if is_del else 't'}")


def _xml_text(elem: etree._Element, is_del: bool = False) -> str:
    return "".join(t.text or "" for t in _xml_text_nodes(elem, is_del=is_del))


def _load_part_xml(part: object) -> tuple[etree._Element, bool]:
    elem = getattr(part, "_element", None)
    if elem is not None:
        return elem, True
    return etree.fromstring(getattr(part, "blob", b"")), False


def _save_part_xml(part: object, root: etree._Element, is_xml_part: bool) -> None:
    if not is_xml_part:
        part._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)  # type: ignore[attr-defined]


def _strip_docx_metadata(doc: Document) -> None:
    clear_core_properties(doc.core_properties)
    for part in doc.part.package.parts:
        if str(part.partname).lower().endswith("/docprops/app.xml"):
            try:
                root, is_xml = _load_part_xml(part)
                changed = False
                for elem in root.iter():
                    tag = elem.tag.split("}")[-1] if "}" in elem.tag else elem.tag
                    if tag in ("Company", "Manager", "HyperlinkBase") and elem.text:
                        elem.text = ""
                        changed = True
                if changed:
                    _save_part_xml(part, root, is_xml)
            except Exception:
                pass


def _extract_docx_aliases(doc: Document) -> Dict[str, str]:
    chunks = [p.text for p, _ in _iter_all_paragraphs(doc) if p.text and p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells]
            if len(cells) >= 2 and cells[0] and cells[-1]:
                chunks.append(f"{cells[0]} 指 {cells[-1]}")
    chunks.extend(_xml_text(p_elem) for p_elem in _iter_textbox_paragraphs(doc))
    chunks.extend(_xml_text(rev) for rev, is_del in _iter_revision_nodes(doc) if not is_del)
    return extract_defined_aliases("\n".join(chunks))


def _collect_replacements(
    text: str,
    opts: RedactionOptions,
    aliases: Dict[str, str],
    sess: RedactionSession,
    context_hint: str = "",
) -> List[Tuple[int, int, str]]:
    entities = detect_entities(text, opts, context_hint=context_hint, extra_aliases=aliases)
    return [
        (ent.start, ent.end, sess.get_or_assign(ent.category, ent.value, count_hit=True).placeholder)
        for ent in sorted(entities, key=lambda e: e.start)
    ]


def analyze_docx(
    data: bytes,
    options: RedactionOptions,
    session: Optional[RedactionSession] = None,
    shared_aliases: Optional[Dict[str, str]] = None,
) -> AnalyzeResult:
    opts = effective_options(options)
    doc = _open_docx_safe(data)
    aliases: Dict[str, str] = dict(shared_aliases or {})
    if opts.auto_extract_aliases:
        aliases.update(_extract_docx_aliases(doc))
    sess = session or RedactionSession(strategy=opts.strategy)
    hits_before = sess.total_hits
    snippets: List[str] = []

    def _scan(text: str, hint: str = "", label: str = "") -> None:
        if not text or not text.strip():
            return
        entities = detect_entities(text, opts, context_hint=hint, extra_aliases=aliases)
        redacted = sess.redact_text(text, entities)
        if (entities or not label) and len("\n".join(snippets)) < 1200:
            snippets.append(f"{label}{redacted}")

    for p, hint in _iter_all_paragraphs(doc):
        _scan(p.text, hint=hint)
    for p_elem in _iter_textbox_paragraphs(doc):
        _scan(_xml_text(p_elem), label="[文本框] ")
    for part in _iter_extra_xml_parts(doc):
        root, _ = _load_part_xml(part)
        for p_elem in root.findall(f".//{_W}p"):
            _scan(_xml_text(p_elem), label="[批注/脚注] ")
    for rev_elem, is_del in _iter_revision_nodes(doc):
        _scan(_xml_text(rev_elem, is_del=is_del), label="[修订] ")

    groups = sess.get_entity_groups()
    return AnalyzeResult(
        file_type="docx",
        total_hits=sess.total_hits - hits_before,
        unique_count=len(groups),
        ocr_pages=0,
        category_counts=sess.get_category_counts(),
        entities=groups,
        preview_snippet="\n".join(snippets)[:1200],
    )


def redact_docx(
    data: bytes,
    filename: str,
    options: RedactionOptions,
    session: Optional[RedactionSession] = None,
    shared_aliases: Optional[Dict[str, str]] = None,
) -> ProcessedResult:
    opts = effective_options(options)
    doc = _open_docx_safe(data)
    aliases: Dict[str, str] = dict(shared_aliases or {})
    if opts.auto_extract_aliases:
        aliases.update(_extract_docx_aliases(doc))
    sess = session or RedactionSession(strategy=opts.strategy)
    hits_before = sess.total_hits

    for p, hint in _iter_all_paragraphs(doc):
        if p.text and p.text.strip():
            reps = _collect_replacements(p.text, opts, aliases, sess, context_hint=hint)
            if reps:
                replace_spans_in_runs(p.runs, reps)

    for p_elem in _iter_textbox_paragraphs(doc):
        text = _xml_text(p_elem)
        if text.strip():
            reps = _collect_replacements(text, opts, aliases, sess)
            if reps:
                replace_spans_in_runs(_xml_text_nodes(p_elem), reps)

    for part in _iter_extra_xml_parts(doc):
        root, is_xml_part = _load_part_xml(part)
        changed = False
        for p_elem in root.findall(f".//{_W}p"):
            text = _xml_text(p_elem)
            if text.strip():
                reps = _collect_replacements(text, opts, aliases, sess)
                if reps:
                    replace_spans_in_runs(_xml_text_nodes(p_elem), reps)
                    changed = True
        if changed:
            _save_part_xml(part, root, is_xml_part)

    for rev_elem, is_del in _iter_revision_nodes(doc):
        text = _xml_text(rev_elem, is_del=is_del)
        if text.strip():
            reps = _collect_replacements(text, opts, aliases, sess)
            if reps:
                replace_spans_in_runs(_xml_text_nodes(rev_elem, is_del=is_del), reps)

    if opts.strip_metadata:
        _strip_docx_metadata(doc)

    buf = io.BytesIO()
    doc.save(buf)
    out_bytes = buf.getvalue()
    mapping = sess.build_mapping_table(filename, sha256_bytes(data)) if opts.reversible else None
    groups = sess.get_entity_groups()
    return ProcessedResult(
        output_bytes=out_bytes,
        output_filename=make_redacted_filename(filename),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        total_hits=sess.total_hits - hits_before,
        unique_entities=len(groups),
        ocr_pages=0,
        category_counts=sess.get_category_counts(),
        mapping=mapping,
        placeholders=[g.placeholder for g in groups],
    )


def restore_docx(data: bytes, mapping: MappingTable) -> tuple[bytes, int]:
    doc = _open_docx_safe(data)
    pairs = build_restore_pairs(mapping)
    total = 0

    def _restore_nodes(text: str, runs) -> int:
        if not text or not any(ph in text for ph, _ in pairs):
            return 0
        reps = find_restore_spans(text, pairs)
        if reps:
            replace_spans_in_runs(runs, reps)
        return len(reps)

    for p, _ in _iter_all_paragraphs(doc):
        total += _restore_nodes(p.text, p.runs)
    for p_elem in _iter_textbox_paragraphs(doc):
        total += _restore_nodes(_xml_text(p_elem), _xml_text_nodes(p_elem))
    for part in _iter_extra_xml_parts(doc):
        root, is_xml_part = _load_part_xml(part)
        changed = False
        for p_elem in root.findall(f".//{_W}p"):
            cnt = _restore_nodes(_xml_text(p_elem), _xml_text_nodes(p_elem))
            if cnt:
                total += cnt
                changed = True
        if changed:
            _save_part_xml(part, root, is_xml_part)
    for rev_elem, is_del in _iter_revision_nodes(doc):
        total += _restore_nodes(
            _xml_text(rev_elem, is_del=is_del),
            _xml_text_nodes(rev_elem, is_del=is_del),
        )

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue(), total
