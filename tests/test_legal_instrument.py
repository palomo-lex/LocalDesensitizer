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


def test_arbitration_award_false_positives_and_cross_paragraph_propagation():
    """Regression test using purely fictional names/addresses/firms for arbitration awards."""
    import io
    from docx import Document
    from desensitizer.parsers.docx_proc import redact_docx

    doc = Document()
    paras = [
        "江南仲裁委员会",
        "裁决书",
        "(2026)江仲域字第9901号",
        "申请人：林涛，住所在清河市青山区明德路18号4幢201室，公民身份号码11010519491231002X。",
        "委托代理人：周明，蓝海星辰律师事务所律师。",
        "被申请人：沈毅，住所在清河市云川区文昌东路99号10幢1208室。",
        "本会向被申请人送达了仲裁通知书、仲裁申请书副本、仲裁员手册等材料。",
        "根据《中华人民共和国仲裁法》和本会仲裁规则的规定，本会指定仲裁员吴静组成仲裁庭。",
        "经审理查明：林涛在庭审中陈述，本会认为上述事实成立。",
        "另查，2026年6月10日，林涛与蓝海星辰律师事务所签订委托代理合同，并支付了20000元律师费给蓝海星辰律师事务所。",
        "沈毅以位于清河市云川区翠湖路西侧示例国际城7幢403室不动产提供抵押担保。",
        "林涛表示认可，且如沈毅未按期履行，委托代理人周明可代为申请执行。",
        "本会认为，双方位于行业领先地位，不应误识别为住址。",
    ]
    for line in paras:
        doc.add_paragraph(line)
    buf = io.BytesIO()
    doc.save(buf)

    opts = RedactionOptions(preset=PresetMode.LEGAL_INSTRUMENT)
    res = redact_docx(buf.getvalue(), "示例仲裁裁决书.docx", opts)
    out_doc = Document(io.BytesIO(res.output_bytes))
    out_text = "\n".join(p.text for p in out_doc.paragraphs)

    # Procedural / statutory / toponym / verb words must NOT be redacted
    for keep in (
        "江南仲裁委员会",
        "申请人：",
        "被申请人：",
        "仲裁申请书副本",
        "《中华人民共和国仲裁法》",
        "仲裁庭",
        "经审理查明",
        "在庭审中陈述",
        "并支付了20000元律师费给",
        "位于行业领先地位",
    ):
        assert keep in out_text, f"falsely redacted: {keep!r}\n{out_text}"

    # All fictional secrets (including repeated names & addresses) must be redacted consistently
    for secret in (
        "林涛",
        "周明",
        "沈毅",
        "吴静",
        "蓝海星辰律师事务所",
        "清河市青山区明德路18号4幢201室",
        "清河市云川区文昌东路99号10幢1208室",
        "清河市云川区翠湖路西侧示例国际城7幢403室",
        "11010519491231002X",
    ):
        assert secret not in out_text, f"leaked: {secret!r}\n{out_text}"

    # Law firm should only receive ONE placeholder across all 3 mentions
    assert res.mapping is not None
    firm_entries = [e for e in res.mapping.entries if e.original == "蓝海星辰律师事务所"]
    assert len(firm_entries) == 1 and firm_entries[0].count == 3
    assert not any("支付" in e.original for e in res.mapping.entries)
    assert not any(e.original == "文昌" for e in res.mapping.entries)


def test_company_label_copula_prefix_stripping_and_nr_guards():
    """Fictional regression for '曾用名为X' / '名称是X' / '华为技术' safety / '金融城' / '从事'."""
    text = (
        "该企业曾用名为清河星辰商业管理有限公司，统一社会信用代码91320102MA1234567X。"
        "签订合同时公司的名称是清河星辰商业管理有限公司。"
        "另与华为技术有限公司合作，在金融城从事软件研发工作。"
    )
    opts = RedactionOptions(preset=PresetMode.LEGAL_INSTRUMENT)
    ents = detect_entities(text, opts)
    companies = [e.value for e in ents if e.category == EntityCategory.COMPANY]
    persons = [e.value for e in ents if e.category == EntityCategory.PERSON]
    assert companies == ["清河星辰商业管理有限公司", "清河星辰商业管理有限公司", "华为技术有限公司"]
    assert "金融城" not in persons
    assert "从事" not in persons
