"""Integration tests for all 5 document processors including real RapidOCR."""

from __future__ import annotations

import io

import pymupdf as fitz
from conftest import (
    SAMPLE_BANK,
    SAMPLE_COMPANY_A,
    SAMPLE_EMAIL,
    SAMPLE_ID_CARD,
    SAMPLE_PERSON_A,
    SAMPLE_PHONE,
    SAMPLE_USCC,
)
from docx import Document
from openpyxl import load_workbook

from desensitizer.models import RedactionOptions
from desensitizer.parsers.docx_proc import redact_docx, restore_docx
from desensitizer.parsers.ocr_proc import redact_image
from desensitizer.parsers.pdf_proc import redact_pdf
from desensitizer.parsers.text_proc import redact_text_file, restore_text_file
from desensitizer.parsers.xlsx_proc import redact_xlsx, restore_xlsx


def test_text_processor_and_gbk_fallback():
    opts = RedactionOptions()
    raw_gbk = f"甲方：{SAMPLE_COMPANY_A}，电话：{SAMPLE_PHONE}".encode("gb18030")
    res = redact_text_file(raw_gbk, "合同.txt", opts)
    out_text = res.output_bytes.decode("utf-8")
    assert SAMPLE_COMPANY_A not in out_text
    assert SAMPLE_PHONE not in out_text
    assert res.mapping is not None
    restored_bytes, count = restore_text_file(res.output_bytes, res.mapping)
    assert count == 2
    assert SAMPLE_COMPANY_A in restored_bytes.decode("utf-8")


def test_docx_cross_run_table_header_footer_and_restore(sample_docx_bytes: bytes):
    opts = RedactionOptions()
    res = redact_docx(sample_docx_bytes, "协议.docx", opts)
    assert res.mapping is not None

    out_doc = Document(io.BytesIO(res.output_bytes))
    full_text = "\n".join(
        [p.text for p in out_doc.paragraphs]
        + [c.text for t in out_doc.tables for r in t.rows for c in r.cells]
        + [out_doc.sections[0].header.paragraphs[0].text]
        + [out_doc.sections[0].footer.paragraphs[0].text]
    )
    assert SAMPLE_COMPANY_A not in full_text
    assert SAMPLE_USCC not in full_text
    assert SAMPLE_BANK not in full_text
    assert SAMPLE_PHONE not in full_text
    assert SAMPLE_PERSON_A not in full_text

    # Confirm bold styling on run where cross-run company name began was preserved
    body_para = out_doc.paragraphs[0]
    assert any(r.bold and "[公司" in r.text for r in body_para.runs)

    # Restore round-trip
    restored_bytes, count = restore_docx(res.output_bytes, res.mapping)
    assert count >= 4
    restored_doc = Document(io.BytesIO(restored_bytes))
    assert SAMPLE_COMPANY_A in restored_doc.paragraphs[0].text
    assert SAMPLE_COMPANY_A in restored_doc.sections[0].header.paragraphs[0].text


def test_xlsx_preserves_formulas_and_restores(sample_xlsx_bytes: bytes):
    opts = RedactionOptions()
    res = redact_xlsx(sample_xlsx_bytes, "股东名册.xlsx", opts)
    assert res.mapping is not None

    wb = load_workbook(io.BytesIO(res.output_bytes), data_only=False)
    ws = wb["股东名册"]
    assert SAMPLE_COMPANY_A not in str(ws["A2"].value)
    assert SAMPLE_PERSON_A not in str(ws["B2"].value)
    assert ws["C2"].value == 100
    assert ws["C4"].value == "=SUM(C2:C3)"

    restored_bytes, count = restore_xlsx(res.output_bytes, res.mapping)
    assert count >= 3
    wb_r = load_workbook(io.BytesIO(restored_bytes), data_only=False)
    ws_r = wb_r["股东名册"]
    assert ws_r["A2"].value == SAMPLE_COMPANY_A
    assert ws_r["C4"].value == "=SUM(C2:C3)"


def test_pdf_true_stream_redaction(sample_pdf_bytes: bytes):
    opts = RedactionOptions()
    res = redact_pdf(sample_pdf_bytes, "合同.pdf", opts)
    assert res.extra_text is not None
    assert SAMPLE_USCC not in res.extra_text
    assert SAMPLE_ID_CARD not in res.extra_text
    assert SAMPLE_PHONE not in res.extra_text
    assert SAMPLE_EMAIL not in res.extra_text

    out_doc = fitz.open(stream=res.output_bytes, filetype="pdf")
    extracted = "\n".join(page.get_text("text") for page in out_doc)
    out_doc.close()

    # True redaction: sensitive text must be completely absent from PDF text stream
    assert SAMPLE_USCC not in extracted
    assert SAMPLE_ID_CARD not in extracted
    assert SAMPLE_PHONE not in extracted
    assert SAMPLE_EMAIL not in extracted


def test_image_real_rapidocr_redaction(sample_png_bytes: bytes):
    opts = RedactionOptions(enable_ocr=True)
    res = redact_image(sample_png_bytes, "扫描件.png", opts)
    assert res.ocr_pages == 1
    assert res.total_hits >= 2
    assert res.extra_text is not None
    assert SAMPLE_PHONE not in res.extra_text
    assert SAMPLE_EMAIL not in res.extra_text
    assert SAMPLE_USCC not in res.extra_text
    assert SAMPLE_ID_CARD not in res.extra_text
    assert len(res.output_bytes) > 0
