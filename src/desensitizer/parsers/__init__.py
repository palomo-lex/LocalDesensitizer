"""Lazy format dispatcher supporting shared batch sessions and PPTX."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, Optional

from desensitizer.models import MappingTable, RedactionOptions
from desensitizer.parsers.base import AnalyzeResult, ProcessedResult, make_restored_filename

TEXT_EXTS = {".txt", ".md"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff"}
SUPPORTED_EXTS = TEXT_EXTS | IMAGE_EXTS | {".doc", ".docx", ".xlsx", ".pptx", ".pdf"}
RESTORABLE_EXTS = TEXT_EXTS | {".doc", ".docx", ".xlsx", ".pptx"}


def analyze_file(
    data: bytes,
    filename: str,
    options: RedactionOptions,
    session=None,
    shared_aliases: Optional[Dict[str, str]] = None,
    progress_cb=None,
) -> AnalyzeResult:
    ext = Path(filename).suffix.lower()
    if ext in TEXT_EXTS:
        from desensitizer.parsers.text_proc import analyze_text_file

        return analyze_text_file(data, options, session=session, shared_aliases=shared_aliases)
    if ext in (".docx", ".doc"):
        from desensitizer.parsers.docx_proc import analyze_docx

        if ext == ".doc":
            from desensitizer.parsers.doc_conv import convert_doc_to_docx

            if progress_cb is not None:
                progress_cb(0, 1, "正在本地转换 .doc 格式…")
            data = convert_doc_to_docx(data)
            res = analyze_docx(data, options, session=session, shared_aliases=shared_aliases)
            res.file_type = "doc"
            return res
        return analyze_docx(data, options, session=session, shared_aliases=shared_aliases)
    if ext == ".xlsx":
        from desensitizer.parsers.xlsx_proc import analyze_xlsx

        return analyze_xlsx(data, options, session=session, shared_aliases=shared_aliases)
    if ext == ".pptx":
        from desensitizer.parsers.pptx_proc import analyze_pptx

        return analyze_pptx(data, options, session=session, shared_aliases=shared_aliases)
    if ext == ".pdf":
        from desensitizer.parsers.pdf_proc import analyze_pdf

        return analyze_pdf(data, options, session=session, shared_aliases=shared_aliases, progress_cb=progress_cb)
    if ext in IMAGE_EXTS:
        from desensitizer.parsers.ocr_proc import analyze_image

        return analyze_image(data, options, session=session, shared_aliases=shared_aliases)
    raise ValueError(f"暂不支持的文件格式：{ext or '(无扩展名)'}。支持：{', '.join(sorted(SUPPORTED_EXTS))}")


def redact_file(
    data: bytes,
    filename: str,
    options: RedactionOptions,
    session=None,
    shared_aliases: Optional[Dict[str, str]] = None,
    progress_cb=None,
) -> ProcessedResult:
    ext = Path(filename).suffix.lower()
    if ext in TEXT_EXTS:
        from desensitizer.parsers.text_proc import redact_text_file

        return redact_text_file(data, filename, options, session=session, shared_aliases=shared_aliases)
    if ext in (".docx", ".doc"):
        from desensitizer.parsers.docx_proc import redact_docx

        if ext == ".doc":
            from desensitizer.parsers.doc_conv import convert_doc_to_docx

            if progress_cb is not None:
                progress_cb(0, 1, "正在本地转换 .doc 格式…")
            data = convert_doc_to_docx(data)
            out_filename = Path(filename).with_suffix(".docx").name
            res = redact_docx(data, out_filename, options, session=session, shared_aliases=shared_aliases)
            if res.mapping is not None:
                res.mapping.source_filename = filename
            return res
        return redact_docx(data, filename, options, session=session, shared_aliases=shared_aliases)
    if ext == ".xlsx":
        from desensitizer.parsers.xlsx_proc import redact_xlsx

        return redact_xlsx(data, filename, options, session=session, shared_aliases=shared_aliases)
    if ext == ".pptx":
        from desensitizer.parsers.pptx_proc import redact_pptx

        return redact_pptx(data, filename, options, session=session, shared_aliases=shared_aliases)
    if ext == ".pdf":
        from desensitizer.parsers.pdf_proc import redact_pdf

        return redact_pdf(data, filename, options, session=session, shared_aliases=shared_aliases, progress_cb=progress_cb)
    if ext in IMAGE_EXTS:
        from desensitizer.parsers.ocr_proc import redact_image

        return redact_image(data, filename, options, session=session, shared_aliases=shared_aliases)
    raise ValueError(f"暂不支持的文件格式：{ext or '(无扩展名)'}。支持：{', '.join(sorted(SUPPORTED_EXTS))}")


def restore_file(data: bytes, filename: str, mapping: MappingTable) -> tuple[bytes, str, str, int]:
    ext = Path(filename).suffix.lower()
    out_name = make_restored_filename(filename)
    if ext in TEXT_EXTS:
        from desensitizer.parsers.text_proc import restore_text_file

        out_bytes, count = restore_text_file(data, mapping)
        return out_bytes, out_name, "text/plain; charset=utf-8", count
    if ext in (".docx", ".doc"):
        from desensitizer.parsers.docx_proc import restore_docx

        if ext == ".doc":
            from desensitizer.parsers.doc_conv import convert_doc_to_docx

            data = convert_doc_to_docx(data)
            out_name = make_restored_filename(Path(filename).with_suffix(".docx").name)
        out_bytes, count = restore_docx(data, mapping)
        return (
            out_bytes,
            out_name,
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            count,
        )
    if ext == ".xlsx":
        from desensitizer.parsers.xlsx_proc import restore_xlsx

        out_bytes, count = restore_xlsx(data, mapping)
        return (
            out_bytes,
            out_name,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            count,
        )
    if ext == ".pptx":
        from desensitizer.parsers.pptx_proc import restore_pptx

        out_bytes, count = restore_pptx(data, mapping)
        return (
            out_bytes,
            out_name,
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            count,
        )
    raise ValueError(f"文件还原支持：{', '.join(sorted(RESTORABLE_EXTS))}；PDF/图片请使用文本还原。")
