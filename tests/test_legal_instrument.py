"""Tests for Legal Instrument Mode (litigation, arbitration, notarial certificates)."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from desensitizer.api import app
from desensitizer.engine.detector import detect_entities
from desensitizer.engine.presets import effective_options
from desensitizer.models import EntityCategory, PresetMode, RedactionOptions
from desensitizer.parsers.text_proc import redact_text_file

client = TestClient(app)


def test_legal_instrument_judgment_and_arbitration():
    opts = RedactionOptions(preset=PresetMode.LEGAL_INSTRUMENT)
    text = (
        "北京市朝阳区人民法院\n"
        "民事判决书\n"
        "(2025)京0105民初1234号\n"
        "原告：张三，男，身份证号：11010519491231002X。\n"
        "被告：北京星辰科技有限公司。\n"
        "委托诉讼代理人：李四，上海远景律师事务所律师，执业证号：13101202010123456。\n"
        "仲裁案号：〔2024〕中国贸仲京裁字第0567号，另一案号：沪仲案字(2025)第0123号。\n"
        "公证号：(2025)京长安内经证字第1234号。\n"
        "涉案车牌：京A·12345，新能源车牌：沪AD12345。\n"
        "审判长：王五  书记员：孙七\n"
    )
    res = redact_text_file(text.encode("utf-8"), "判决书.txt", opts)
    out = res.output_bytes.decode("utf-8")

    for secret in (
        "(2025)京0105民初1234号",
        "〔2024〕中国贸仲京裁字第0567号",
        "沪仲案字(2025)第0123号",
        "(2025)京长安内经证字第1234号",
        "张三",
        "李四",
        "王五",
        "孙七",
        "11010519491231002X",
        "13101202010123456",
        "京A·12345",
        "沪AD12345",
        "北京星辰科技有限公司",
        "上海远景律师事务所",
    ):
        assert secret not in out, f"leaked {secret}"

    assert "北京市朝阳区人民法院" in out


def test_api_legal_instrument_preset():
    sample = (
        "北京仲裁委员会 裁决书 〔2024〕中国贸仲京裁字第0567号 "
        "申请人：张三 被申请人：李四 执业证号：13101202010123456 车牌：京A·12345"
    ).encode("utf-8")
    resp = client.post(
        "/api/analyze",
        files={"file": ("裁决书.txt", sample, "text/plain")},
        data={"options": json.dumps({"preset": "legal_instrument"})},
    )
    assert resp.status_code == 200
    found = {e["value"] for e in resp.json()["entities"]}
    assert "〔2024〕中国贸仲京裁字第0567号" in found
    assert "13101202010123456" in found
    assert "京A·12345" in found
    assert "北京仲裁委员会" not in found
