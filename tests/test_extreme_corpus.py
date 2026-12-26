"""Extreme full-scale corpus, property, and implicit-invariant tests."""

from __future__ import annotations

import io
import json
import random
import sys
import zipfile
from pathlib import Path

import pymupdf as fitz
import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from PIL import Image, ImageDraw, ImageFont

# Allow importing benchmark generators cleanly
_SCRIPTS_DIR = str(Path(__file__).resolve().parent.parent / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from benchmark_stress import (
    generate_100_contracts,
    generate_large_pdf,
    generate_large_prospectus_docx,
    generate_large_xlsx,
)

from desensitizer.api import app
from desensitizer.engine.detector import detect_entities
from desensitizer.engine.redactor import RedactionSession, restore_text
from desensitizer.engine.report import build_audit_report, render_audit_html
from desensitizer.models import EntityCategory, PresetMode, RedactionOptions
from desensitizer.parsers.base import find_windows_cjk_font
from desensitizer.parsers.docx_proc import redact_docx
from desensitizer.parsers.ocr_proc import redact_image
from desensitizer.parsers.pdf_proc import redact_pdf
from desensitizer.parsers.text_proc import redact_text_file
from desensitizer.parsers.xlsx_proc import redact_xlsx

client = TestClient(app)


def test_100_contracts_full_corpus_zero_leaks_and_lossless_roundtrip():
    contracts = generate_100_contracts(seed=2026)
    assert len(contracts) == 100
    opts = RedactionOptions(preset=PresetMode.IPO_PROSPECTUS)

    for filename, raw, secrets in contracts:
        orig_text = raw.decode("utf-8")
        res = redact_text_file(raw, filename, opts)
        out_text = res.output_bytes.decode("utf-8")

        for secret in secrets:
            assert secret not in out_text, f"{filename}: leaked {secret}"

        assert "中国证监会" in out_text, f"{filename}: whitelisted CSRC redacted"
        assert "香港联合交易所有限公司" in out_text, f"{filename}: whitelisted HKEX redacted"
        assert res.mapping is not None

        restored, count = restore_text(out_text, res.mapping)
        assert count > 0
        assert restored == orig_text, f"{filename}: round-trip mismatch"

        report = build_audit_report(
            source_filename=filename,
            source_bytes=raw,
            output_filename=res.output_filename,
            output_bytes=res.output_bytes,
            total_hits=res.total_hits,
            unique_entities=res.unique_entities,
            ocr_pages=0,
            options=opts,
            category_counts=res.category_counts,
            mapping=res.mapping,
        )
        html_report = render_audit_html(report)
        for secret in secrets:
            assert secret not in html_report, f"{filename}: report leaked {secret}"


def test_invalid_id_card_not_falsely_redacted():
    invalid_id = "110105194912310021"  # bad GB 11643 checksum
    text = f"测试编号：{invalid_id}，正常文本。"
    entities = detect_entities(text, RedactionOptions(categories=[EntityCategory.ID_CARD]))
    assert entities == []


def test_large_docx_prospectus_deep_zero_leaks():
    raw = generate_large_prospectus_docx(
        paragraphs=200, tables=10, comments=10, footnotes=10, textboxes=5
    )
    opts = RedactionOptions(preset=PresetMode.IPO_PROSPECTUS)
    res = redact_docx(raw, "大招股书.docx", opts)
    assert res.total_hits >= 150

    with zipfile.ZipFile(io.BytesIO(res.output_bytes), "r") as zf:
        doc_xml = zf.read("word/document.xml").decode("utf-8")
        comments_xml = zf.read("word/comments.xml").decode("utf-8")
        footnotes_xml = zf.read("word/footnotes.xml").decode("utf-8")

    for secret in ("北京星辰科技有限公司", "星辰科技", "Starlight Holdings Limited", "CHAN Tai Man", "ZL202410123456.7", "HCA 1234/2025"):
        assert secret not in doc_xml
    assert "香港联合交易所有限公司" in doc_xml
    assert "中国证监会" in doc_xml
    assert "星辰科技" not in comments_xml
    assert "CHAN Tai Man" not in comments_xml
    assert "HCA 1234/2025" not in footnotes_xml
    assert "北京星辰科技有限公司" not in footnotes_xml


def test_large_pdf_25_pages_true_stream_redaction():
    raw = generate_large_pdf(pages=25)
    opts = RedactionOptions(preset=PresetMode.IPO_PROSPECTUS)
    res = redact_pdf(raw, "25页港股招股书.pdf", opts)
    assert res.total_hits >= 150

    out_doc = fitz.open(stream=res.output_bytes, filetype="pdf")
    full_text = "\n".join(page.get_text("text") for page in out_doc)
    out_doc.close()

    assert "Starlight Holdings Limited" not in full_text
    assert "CHAN Tai Man" not in full_text
    assert "A123456(7)" not in full_text
    assert "HCA 1000/2025" not in full_text
    assert "The Stock Exchange of Hong Kong Limited" in full_text
    assert "Securities and Futures Commission" in full_text


def test_large_xlsx_500_rows_preserves_formulas():
    raw = generate_large_xlsx(rows=500)
    res = redact_xlsx(raw, "500行股东名册.xlsx", RedactionOptions())
    assert res.total_hits >= 1500

    wb = load_workbook(io.BytesIO(res.output_bytes), data_only=False)
    ws = wb["股东名册"]
    assert ws["C502"].value == "=SUM(C2:C501)"
    assert "@example.com" not in str(ws["E2"].value)
    assert "有限公司" not in str(ws["A2"].value)


def test_batch_ocr_images_multiple_layouts():
    font_path = find_windows_cjk_font()
    samples = [
        ("img1.png", ["Tel: 13800138001", "Mail: a@test-ipo.com"], 24),
        ("img2.png", ["HKID: A123456(7)", "Case: HCA 2025/2025"], 28),
        ("img3.png", ["USCC: 91110108MA01ABCD23", "Patent: ZL202410123456.7"], 26),
        ("img4.png", ["ID: 11010519491231002X", "Phone: +852 9123 4567"], 30),
    ]
    opts = RedactionOptions(preset=PresetMode.IPO_PROSPECTUS, enable_ocr=True)
    for fname, lines, fsize in samples:
        img = Image.new("RGB", (920, 180), color=(255, 255, 255))
        draw = ImageDraw.Draw(img)
        font = ImageFont.truetype(font_path, fsize) if font_path else ImageFont.load_default()
        for idx, line in enumerate(lines):
            draw.text((28, 28 + idx * 65), line, fill=(0, 0, 0), font=font)
        buf = io.BytesIO()
        img.save(buf, format="PNG")

        res = redact_image(buf.getvalue(), fname, opts)
        assert res.ocr_pages == 1
        assert res.total_hits >= 1, f"{fname}: expected OCR hits"
        assert res.extra_text is not None
        for line in lines:
            secret = line.split(": ", 1)[1]
            assert secret not in res.extra_text, f"{fname}: OCR leaked {secret}"


def test_property_placeholder_prefix_collision_free():
    """30 companies ([公司A]..[公司AD]) + 15 persons ([自然人1]..[自然人15]) round-trip."""
    companies = [f"北京测试第{i:02d}科技有限公司" for i in range(1, 31)]
    persons = [f"法定代表人：张{ch}" for ch in "甲乙丙丁戊己庚辛壬癸子丑寅卯辰"]
    text = "\n".join(companies + persons)

    opts = RedactionOptions(categories=[EntityCategory.COMPANY, EntityCategory.PERSON])
    entities = detect_entities(text, opts)
    session = RedactionSession()
    redacted = session.redact_text(text, entities)

    assert "[公司A]" in redacted and "[公司AA]" in redacted
    assert "[自然人1]" in redacted and "[自然人10]" in redacted

    mapping = session.build_mapping_table("collision.txt", "hash")
    restored, _ = restore_text(redacted, mapping)
    assert restored == text


def test_property_conjunction_chained_companies():
    text = "本协议由甲华科技有限公司与乙远景律师事务所及丙星辰有限合伙企业共同签署。"
    entities = detect_entities(text, RedactionOptions(categories=[EntityCategory.COMPANY]))
    vals = [e.value for e in entities]
    assert len(vals) == 3
    assert any("甲华科技有限公司" in v for v in vals)
    assert any("乙远景律师事务所" in v for v in vals)
    assert any("丙星辰有限合伙企业" in v for v in vals)


def test_invariants_empty_bom_gbk_crlf():
    opts = RedactionOptions()
    # Empty
    empty_res = redact_text_file(b"", "empty.txt", opts)
    assert empty_res.total_hits == 0
    assert empty_res.output_bytes == b""

    # UTF-8 BOM + CRLF
    bom_bytes = "\ufeff甲方：北京星辰科技有限公司\r\n电话：13800138000\r\n".encode("utf-8")
    bom_res = redact_text_file(bom_bytes, "bom.txt", opts)
    out = bom_res.output_bytes.decode("utf-8")
    assert "北京星辰科技有限公司" not in out
    assert "13800138000" not in out


def test_invariants_encrypted_pdf_and_corrupted_files_return_400():
    # Encrypted PDF
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Secret Company Limited 13800138000")
    enc_bytes = doc.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="secret123", owner_pw="owner123")
    doc.close()

    with pytest.raises(ValueError, match="已加密"):
        redact_pdf(enc_bytes, "locked.pdf", RedactionOptions())

    r_enc = client.post(
        "/api/redact",
        files={"file": ("locked.pdf", enc_bytes, "application/pdf")},
    )
    assert r_enc.status_code == 400
    assert "加密" in r_enc.json()["detail"]

    # Corrupted .docx, .xlsx, .pdf
    for name, mime in (
        ("bad.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        ("bad.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
        ("bad.pdf", "application/pdf"),
    ):
        r_bad = client.post(
            "/api/redact",
            files={"file": (name, b"not-a-valid-office-or-pdf-file", mime)},
        )
        assert r_bad.status_code == 400, f"{name}: expected HTTP 400, got {r_bad.status_code}"

    # Malformed mapping.json
    r_map = client.post(
        "/api/restore/file",
        files={
            "file": ("a.txt", b"hello", "text/plain"),
            "mapping_file": ("mapping.json", b"{bad json", "application/json"),
        },
    )
    assert r_map.status_code == 400
