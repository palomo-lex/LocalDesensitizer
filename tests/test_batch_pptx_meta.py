"""Tests for batch upload (shared session), PPTX processor, metadata stripping, and leak scan."""

from __future__ import annotations

import io
import json
import zipfile

import pymupdf as fitz
from docx import Document
from fastapi.testclient import TestClient
from openpyxl import Workbook
from pptx import Presentation
from pptx.util import Inches

from desensitizer.api import app
from desensitizer.engine.report import scan_output_for_leaks
from desensitizer.models import PresetMode, RedactionOptions
from desensitizer.parsers.docx_proc import redact_docx
from desensitizer.parsers.pdf_proc import redact_pdf
from desensitizer.parsers.pptx_proc import redact_pptx, restore_pptx
from desensitizer.parsers.xlsx_proc import redact_xlsx

client = TestClient(app)


def _make_sample_pptx() -> bytes:
    prs = Presentation()
    prs.core_properties.author = "保密律师张三"
    prs.core_properties.title = "北京星辰科技有限公司路演"
    slide = prs.slides.add_slide(prs.slide_layouts[6])

    tb = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1.5))
    tf = tb.text_frame
    p = tf.paragraphs[0]
    r1 = p.add_run()
    r1.text = "北京星辰"
    r1.font.bold = True
    r2 = p.add_run()
    r2.text = "科技有限公司"

    tbl = slide.shapes.add_table(2, 2, Inches(1), Inches(3), Inches(6), Inches(1.5)).table
    tbl.cell(0, 0).text = "统一社会信用代码"
    tbl.cell(0, 1).text = "91110108MA01ABCD23"
    tbl.cell(1, 0).text = "联系电话"
    tbl.cell(1, 1).text = "13800138000"

    slide.notes_slide.notes_text_frame.text = "演讲备注：Starlight Holdings Limited"

    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def test_pptx_redact_metadata_strip_and_restore():
    raw = _make_sample_pptx()
    opts = RedactionOptions(preset=PresetMode.IPO_PROSPECTUS, strip_metadata=True)
    res = redact_pptx(raw, "路演.pptx", opts)
    assert res.total_hits >= 4
    assert res.mapping is not None

    out_prs = Presentation(io.BytesIO(res.output_bytes))
    assert out_prs.core_properties.author == ""
    assert out_prs.core_properties.title == ""

    # Confirm zero residual leaks via scanner
    leaks = scan_output_for_leaks(res.output_bytes, res.output_filename, res.mapping)
    assert leaks == []

    # Restore round-trip
    restored_bytes, count = restore_pptx(res.output_bytes, res.mapping)
    assert count >= 4
    r_prs = Presentation(io.BytesIO(restored_bytes))
    assert "北京星辰科技有限公司" in r_prs.slides[0].shapes[0].text_frame.paragraphs[0].text
    assert "Starlight Holdings Limited" in r_prs.slides[0].notes_slide.notes_text_frame.text


def test_metadata_stripping_docx_xlsx_pdf():
    # DOCX
    doc = Document()
    doc.core_properties.author = "SecretLawyer"
    doc.core_properties.title = "SecretDeal"
    doc.add_paragraph("甲方：北京星辰科技有限公司")
    dbuf = io.BytesIO()
    doc.save(dbuf)
    dres = redact_docx(dbuf.getvalue(), "m.docx", RedactionOptions(strip_metadata=True))
    out_doc = Document(io.BytesIO(dres.output_bytes))
    assert out_doc.core_properties.author == ""
    assert out_doc.core_properties.title == ""

    # XLSX
    wb = Workbook()
    wb.properties.creator = "SecretAnalyst"
    wb.properties.title = "SecretSheet"
    wb.active["A1"] = "北京星辰科技有限公司"
    xbuf = io.BytesIO()
    wb.save(xbuf)
    xres = redact_xlsx(xbuf.getvalue(), "m.xlsx", RedactionOptions(strip_metadata=True))
    from openpyxl import load_workbook

    out_wb = load_workbook(io.BytesIO(xres.output_bytes))
    assert not out_wb.properties.creator
    assert not out_wb.properties.title

    # PDF
    pdf = fitz.open()
    page = pdf.new_page()
    page.insert_text((72, 72), "Party: Starlight Holdings Limited")
    pdf.set_metadata({"author": "SecretLawyer", "title": "SecretPDF"})
    pbytes = pdf.tobytes()
    pdf.close()
    pres = redact_pdf(pbytes, "m.pdf", RedactionOptions(strip_metadata=True))
    out_pdf = fitz.open(stream=pres.output_bytes, filetype="pdf")
    meta = out_pdf.metadata or {}
    out_pdf.close()
    assert not meta.get("author")
    assert not meta.get("title")


def test_batch_analyze_and_redact_shared_session():
    txt_bytes = "合同：北京星辰科技有限公司，电话 13800138000".encode("utf-8")
    doc = Document()
    doc.add_paragraph("章程：北京星辰科技有限公司")
    dbuf = io.BytesIO()
    doc.save(dbuf)
    pptx_bytes = _make_sample_pptx()

    files = [
        ("files", ("合同.txt", txt_bytes, "text/plain")),
        ("files", ("章程.docx", dbuf.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")),
        ("files", ("路演.pptx", pptx_bytes, "application/vnd.openxmlformats-officedocument.presentationml.presentation")),
    ]

    r_ana = client.post(
        "/api/analyze/batch",
        files=files,
        data={"options": json.dumps({"preset": "ipo_prospectus"})},
    )
    assert r_ana.status_code == 200
    ana = r_ana.json()
    assert ana["file_count"] == 3
    assert ana["total_hits"] >= 6

    r_red = client.post(
        "/api/redact/batch",
        files=files,
        data={"options": json.dumps({"preset": "ipo_prospectus", "strip_metadata": True})},
    )
    assert r_red.status_code == 200
    assert r_red.headers["x-leak-scan-passed"] == "true"

    with zipfile.ZipFile(io.BytesIO(r_red.content)) as zf:
        names = set(zf.namelist())
        assert "合同_脱敏版.txt" in names
        assert "章程_脱敏版.docx" in names
        assert "路演_脱敏版.pptx" in names
        assert "mapping.json" in names
        assert "audit_report.json" in names
        assert "脱敏合规报告.html" in names

        # Same company must get the EXACT SAME placeholder across all 3 files
        mapping = json.loads(zf.read("mapping.json").decode("utf-8"))
        co_entry = next(e for e in mapping["entries"] if e["original"] == "北京星辰科技有限公司")
        ph = co_entry["placeholder"]
        assert ph in zf.read("合同_脱敏版.txt").decode("utf-8")
        out_doc = Document(io.BytesIO(zf.read("章程_脱敏版.docx")))
        assert ph in out_doc.paragraphs[0].text
        out_prs = Presentation(io.BytesIO(zf.read("路演_脱敏版.pptx")))
        assert ph in out_prs.slides[0].shapes[0].text_frame.paragraphs[0].text

        report = json.loads(zf.read("audit_report.json").decode("utf-8"))
        assert report["leak_scan_passed"] is True
        assert report["residual_leaks_count"] == 0
        assert len(report["batch_files"]) == 3
        zero_sha = "5feceb66ffc86f38d952786c6d696c79c2dbc239dd4e91b46729d73a27fb57e9"
        assert report["source_sha256"] != zero_sha
        assert report["output_sha256"] != zero_sha
        for bf in report["batch_files"]:
            assert len(bf["source_sha256"]) == 64
            assert len(bf["output_sha256"]) == 64


def test_corrupted_pptx_returns_400():
    r = client.post(
        "/api/redact",
        files={"file": ("bad.pptx", b"not-a-pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation")},
    )
    assert r.status_code == 400
