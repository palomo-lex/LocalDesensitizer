"""Tests for Word Track Changes (w:ins/w:del), Delivery Mask strategy, and Red Stamp masking."""

from __future__ import annotations

import io
import json
import zipfile

import numpy as np
from docx import Document
from fastapi.testclient import TestClient
from lxml import etree
from PIL import Image, ImageDraw

from desensitizer.api import app
from desensitizer.engine.redactor import format_delivery_mask
from desensitizer.models import EntityCategory, RedactionOptions, RedactionStrategy
from desensitizer.parsers.docx_proc import redact_docx, restore_docx
from desensitizer.parsers.ocr_proc import detect_red_stamp_bboxes, redact_image

client = TestClient(app)
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def test_docx_track_changes_ins_and_del_redacted_and_restored():
    doc = Document()
    p = doc.add_paragraph("合同条款：")
    p._element.append(
        etree.fromstring(
            f'<w:ins xmlns:w="{_W_NS}" w:id="1" w:author="Partner">'
            '<w:r><w:t>北京星辰科技有限公司</w:t></w:r>'
            '</w:ins>'
        )
    )
    p._element.append(
        etree.fromstring(
            f'<w:del xmlns:w="{_W_NS}" w:id="2" w:author="Partner">'
            '<w:r><w:delText>13800138000</w:delText></w:r>'
            '</w:del>'
        )
    )
    buf = io.BytesIO()
    doc.save(buf)

    res = redact_docx(buf.getvalue(), "修订稿.docx", RedactionOptions())
    assert res.mapping is not None
    assert res.total_hits >= 2

    with zipfile.ZipFile(io.BytesIO(res.output_bytes), "r") as zf:
        xml_text = zf.read("word/document.xml").decode("utf-8")
    assert "北京星辰科技有限公司" not in xml_text
    assert "13800138000" not in xml_text

    # Restore brings both w:ins and w:del text back cleanly
    restored_bytes, count = restore_docx(res.output_bytes, res.mapping)
    assert count >= 2
    with zipfile.ZipFile(io.BytesIO(restored_bytes), "r") as zf:
        r_xml = zf.read("word/document.xml").decode("utf-8")
    assert "北京星辰科技有限公司" in r_xml
    assert "13800138000" in r_xml


def test_delivery_mask_strategy_formatting_and_no_mapping_in_zip():
    assert format_delivery_mask(EntityCategory.PERSON, "张三") == "张某"
    assert format_delivery_mask(EntityCategory.PHONE, "13800138000") == "138****8000"
    assert format_delivery_mask(EntityCategory.ID_CARD, "11010519491231002X") == "110105********002X"
    assert format_delivery_mask(EntityCategory.COMPANY, "北京星辰科技有限公司") == "某有限公司"

    raw = "甲方：北京星辰科技有限公司，法定代表人：张三，电话：13800138000，身份证：11010519491231002X".encode("utf-8")
    resp = client.post(
        "/api/redact",
        files={"file": ("交付版.txt", raw, "text/plain")},
        data={"options": json.dumps({"strategy": "delivery_mask", "reversible": True})},
    )
    assert resp.status_code == 200
    assert resp.headers["x-leak-scan-passed"] == "true"

    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        names = set(zf.namelist())
        assert "mapping.json" not in names
        assert "交付版_脱敏版.txt" in names
        out = zf.read("交付版_脱敏版.txt").decode("utf-8")
        assert "某有限公司" in out
        assert "张某" in out
        assert "138****8000" in out
        assert "110105********002X" in out
        assert "北京星辰科技有限公司" not in out
        assert "张三" not in out


def test_red_stamp_detection_and_masking():
    img = Image.new("RGB", (500, 320), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    # Draw normal black text line placeholder on top-left (must stay white/unmasked around it)
    draw.rectangle((20, 20, 180, 45), fill=(30, 30, 30))
    # Draw circular red official stamp on bottom-right
    draw.ellipse((280, 130, 430, 280), outline=(220, 25, 25), width=10)
    draw.rectangle((335, 185, 375, 225), fill=(220, 25, 25))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    raw = buf.getvalue()

    boxes = detect_red_stamp_bboxes(raw)
    assert len(boxes) == 1
    x0, y0, x1, y1 = boxes[0]
    assert x0 < 300 and y0 < 150 and x1 > 410 and y1 > 260

    # Run full image redaction with OCR off to isolate red stamp masking
    opts = RedactionOptions(enable_ocr=False, mask_red_stamps=True)
    res = redact_image(raw, "盖章件.png", opts)
    assert res.category_counts.get("红章遮盖") == 1

    # Verify red pixels inside stamp region were completely masked out
    out_arr = np.array(Image.open(io.BytesIO(res.output_bytes)).convert("RGB"))
    stamp_roi = out_arr[130:280, 280:430]
    red_pixels_remaining = int(
        np.sum((stamp_roi[:, :, 0] > 180) & (stamp_roi[:, :, 1] < 80) & (stamp_roi[:, :, 2] < 80))
    )
    assert red_pixels_remaining == 0
    # Top-right white margin stays untouched
    assert out_arr[20, 470].tolist() == [255, 255, 255]
