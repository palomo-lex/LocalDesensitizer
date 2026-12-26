"""Common types, shared run-span replacer, and metadata scrubber for document parsers."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from desensitizer.models import EntityGroup, MappingTable

_CORE_METADATA_ATTRS = (
    "author",
    "last_modified_by",
    "title",
    "subject",
    "keywords",
    "comments",
    "category",
    "content_status",
    "identifier",
    "version",
)


@dataclass
class AnalyzeResult:
    file_type: str
    total_hits: int
    unique_count: int
    ocr_pages: int
    category_counts: Dict[str, int]
    entities: List[EntityGroup]
    preview_snippet: str = ""


@dataclass
class ProcessedResult:
    output_bytes: bytes
    output_filename: str
    media_type: str
    total_hits: int
    unique_entities: int
    ocr_pages: int
    category_counts: Dict[str, int]
    mapping: Optional[MappingTable] = None
    extra_text: Optional[str] = None
    extra_text_filename: Optional[str] = None
    placeholders: List[str] = field(default_factory=list)


def make_redacted_filename(source_filename: str) -> str:
    p = Path(source_filename)
    return f"{p.stem}_脱敏版{p.suffix}"


def make_restored_filename(source_filename: str) -> str:
    p = Path(source_filename)
    stem = p.stem
    if stem.endswith("_脱敏版"):
        stem = stem[: -len("_脱敏版")]
    return f"{stem}_已还原{p.suffix}"


def find_windows_cjk_font() -> Optional[str]:
    for path in (
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\msyh.ttf",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\simsun.ttc",
        r"C:\Windows\Fonts\Deng.ttf",
    ):
        if Path(path).exists():
            return path
    return None


def clear_core_properties(cp: object) -> None:
    """Clear standard OOXML core metadata properties on python-docx / python-pptx objects."""
    for attr in _CORE_METADATA_ATTRS:
        if hasattr(cp, attr):
            try:
                setattr(cp, attr, "")
            except Exception:
                pass


def replace_spans_in_runs(
    runs: Sequence[object],
    replacements: List[Tuple[int, int, str]],
) -> None:
    """Replace character spans across any sequence of objects with a `.text` attribute
    (docx runs, pptx runs, or raw lxml <w:t>/<w:delText> elements), preserving first-run style.
    """
    if not replacements or not runs:
        return

    def _offsets() -> List[Tuple[int, int, int]]:
        spans: List[Tuple[int, int, int]] = []
        pos = 0
        for idx, r in enumerate(runs):
            txt = getattr(r, "text", None) or ""
            spans.append((idx, pos, pos + len(txt)))
            pos += len(txt)
        return spans

    spans = _offsets()
    for start, end, new_text in sorted(replacements, key=lambda x: x[0], reverse=True):
        overlapping = [(idx, rs, re_) for idx, rs, re_ in spans if re_ > start and rs < end]
        if not overlapping:
            continue
        first_idx, first_start, _ = overlapping[0]
        last_idx, last_start, _ = overlapping[-1]
        first_txt = getattr(runs[first_idx], "text", None) or ""
        last_txt = getattr(runs[last_idx], "text", None) or ""
        prefix = first_txt[: start - first_start]
        suffix = last_txt[end - last_start :]
        if first_idx == last_idx:
            runs[first_idx].text = prefix + new_text + suffix  # type: ignore[attr-defined]
        else:
            runs[first_idx].text = prefix + new_text  # type: ignore[attr-defined]
            for mid_idx, _, _ in overlapping[1:-1]:
                runs[mid_idx].text = ""  # type: ignore[attr-defined]
            runs[last_idx].text = suffix  # type: ignore[attr-defined]
        spans = _offsets()
