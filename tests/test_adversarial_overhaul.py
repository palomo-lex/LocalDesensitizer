"""Adversarial regression suite verifying the structural reliability & speed overhaul.

100% synthetic fictional data only.
"""

from __future__ import annotations

import io
import zipfile

from docx import Document
from lxml import etree
import pymupdf as fitz

from desensitizer.engine.detector import detect_entities
from desensitizer.engine.report import scan_output_for_leaks
from desensitizer.models import EntityCategory, MappingEntry, MappingTable, PresetMode, RedactionOptions
from desensitizer.parsers.docx_proc import redact_docx
from desensitizer.parsers.pdf_proc import redact_pdf


def test_real_company_names_with_conjunctions_preserved():
    opts = RedactionOptions(preset=PresetMode.LEGAL_INSTRUMENT)
    text = (
        "甲方：协和医疗科技有限公司，乙方：仁和药业股份有限公司，"
        "律师：泰和泰律师事务所，丙方：为民健康有限公司。"
        "星辰创新科技有限公司与蓝海贸易有限公司确认，法定代表人赵伟，联系人钱敏杰。"
    )
    ents = detect_entities(text, opts)
    companies = [e.value for e in ents if e.category == EntityCategory.COMPANY]
    persons = [e.value for e in ents if e.category == EntityCategory.PERSON]
    assert companies == [
        "协和医疗科技有限公司",
        "仁和药业股份有限公司",
        "泰和泰律师事务所",
        "为民健康有限公司",
        "星辰创新科技有限公司",
        "蓝海贸易有限公司",
    ]
    assert "赵伟" in persons and "钱敏杰" in persons


def test_english_company_names_with_and_ampersand_preserved():
    opts = RedactionOptions(preset=PresetMode.IPO_PROSPECTUS)
    text = "Between Smith & Wesson Holdings Limited and Johnson and Johnson Limited."
    ents = detect_entities(text, opts)
    companies = [e.value for e in ents if e.category == EntityCategory.COMPANY]
    assert companies == [
        "Smith & Wesson Holdings Limited",
        "Johnson and Johnson Limited",
    ]


def test_adversarial_company_introducers_trimmed_cleanly():
    opts = RedactionOptions(preset=PresetMode.LEGAL_INSTRUMENT)
    cases = [
        ("被告原名叫星海贸易有限公司。", "星海贸易有限公司"),
        ("原告更名前为云帆网络科技有限公司。", "云帆网络科技有限公司"),
        ("发行人拟变更为明远控股有限公司。", "明远控股有限公司"),
        ("据查被告实际经营主体乃瑞丰电子有限公司。", "瑞丰电子有限公司"),
        ("双方确认其法定全称叫作宏达机械有限公司。", "宏达机械有限公司"),
        ("在上海市浦东新区陆家嘴环路100号设立的蓝海科技有限公司。", "蓝海科技有限公司"),
        ("甲方将款项转账并向其指定的星海贸易有限公司付款。", "星海贸易有限公司"),
        ("该公司现登记为华信软件有限公司。", "华信软件有限公司"),
        ("收款方实为鼎盛物流有限公司。", "鼎盛物流有限公司"),
        ("第三人即嘉禾食品有限公司。", "嘉禾食品有限公司"),
        ("签订合同时公司的名称是星海智造有限公司。", "星海智造有限公司"),
        ("该公司曾用名为星海智造有限公司。", "星海智造有限公司"),
    ]
    for text, expected in cases:
        ents = detect_entities(text, opts)
        companies = [e.value for e in ents if e.category == EntityCategory.COMPANY]
        assert companies == [expected], f"Input: {text!r} -> got {companies!r}"


def test_company_branch_and_partnership_qualifiers_kept():
    opts = RedactionOptions(preset=PresetMode.IPO_PROSPECTUS)
    text = "由德勤华永会计师事务所（特殊普通合伙）上海分所审计，大成（上海）律师事务所提供法律意见。"
    ents = detect_entities(text, opts)
    companies = [e.value for e in ents if e.category == EntityCategory.COMPANY]
    assert companies == [
        "德勤华永会计师事务所（特殊普通合伙）上海分所",
        "大成（上海）律师事务所",
    ]


def test_jieba_high_freq_nr_noise_rejected():
    opts = RedactionOptions(preset=PresetMode.LEGAL_INSTRUMENT)
    noise_text = (
        "本案事实十分明白，体现商业文明与基本道德。各方应当维护司法权威与荣誉，"
        "不得因光荣传统或所谓智慧而发布宣言、实施封锁。"
        "阳光下卫星与雷达设施完好，无关武功武林、胡同宫殿、丘陵古老、言语冷笑、"
        "明星玉米、师傅师兄、侍卫帝王、王爷王公、太后顾问。"
        "被告在金融城、科学城、大学城、文昌东路、陆家嘴环路、武昌、昆山、常州、"
        "泉州、温州、义乌、顺德等地从事经营，常年连带商定，单方方能解除，"
        "干系重大，明知故犯，满额白条，高额迟延，经审查予以驳回。"
    )
    ents = detect_entities(noise_text, opts)
    persons = [e.value for e in ents if e.category == EntityCategory.PERSON]
    assert persons == [], f"Unexpected PERSON false positives: {persons}"


def test_company_prefix_does_not_leak_person_subspan():
    opts = RedactionOptions(preset=PresetMode.IPO_PROSPECTUS)
    text = "涉及明德实业有限公司（以下简称明德实业），在陆家嘴环路100号设立。"
    ents = detect_entities(text, opts)
    persons = [e.value for e in ents if e.category == EntityCategory.PERSON]
    assert "明德" not in persons
    assert "陆家嘴" not in persons


def test_structured_pii_and_tc_and_minority_names_recalled():
    opts = RedactionOptions(preset=PresetMode.IPO_PROSPECTUS)
    text = (
        "原告：买买提·依明，被告：阿卜杜拉·热合曼。\n"
        "執行董事：林志豪；簽署人：黃麗華，並通知陳大文先生確認。\n"
        "联系电话：138-1234-5678 / 010-88886666 / +852-9123-4567。\n"
        "Email: test.user+ipo@demo-firm.com.hk.\n"
        "另一收款银行账户为6222021001123456789。\n"
        "送达至深圳市南山区高新南一道18号3楼。\n"
        "Registered office: Suite 1201, Two Exchange Square, 8 Connaught Place, Central, Hong Kong."
    )
    ents = detect_entities(text, opts)
    by_val = {(e.category, e.value) for e in ents}
    for expected in [
        (EntityCategory.PERSON, "买买提·依明"),
        (EntityCategory.PERSON, "阿卜杜拉·热合曼"),
        (EntityCategory.PERSON, "林志豪"),
        (EntityCategory.PERSON, "黃麗華"),
        (EntityCategory.PERSON, "陳大文"),
        (EntityCategory.PHONE, "138-1234-5678"),
        (EntityCategory.PHONE, "010-88886666"),
        (EntityCategory.PHONE, "+852-9123-4567"),
        (EntityCategory.EMAIL, "test.user+ipo@demo-firm.com.hk"),
        (EntityCategory.BANK_ACCOUNT, "6222021001123456789"),
        (EntityCategory.ADDRESS, "深圳市南山区高新南一道18号3楼"),
        (EntityCategory.ADDRESS, "Suite 1201, Two Exchange Square, 8 Connaught Place, Central, Hong Kong"),
    ]:
        assert expected in by_val, f"Missing {expected}; got {sorted((c.value, v) for c, v in by_val)}"


def test_docx_canonical_company_dedup_across_paragraphs():
    doc = Document()
    doc.add_paragraph("被告为云海星辰科技有限公司，统一社会信用代码91310115MA1K4ABCDE。")
    doc.add_paragraph("曾用名为云海星辰科技有限公司，后来更名为明远星海科技有限公司。")
    doc.add_paragraph("原告确认与云海星辰科技有限公司签署合同。")
    buf = io.BytesIO()
    doc.save(buf)

    opts = RedactionOptions(preset=PresetMode.LEGAL_INSTRUMENT)
    res = redact_docx(buf.getvalue(), "canon.docx", opts)
    out_doc = Document(io.BytesIO(res.output_bytes))
    out_text = "\n".join(p.text for p in out_doc.paragraphs)
    assert "云海星辰科技有限公司" not in out_text
    assert "明远星海科技有限公司" not in out_text
    assert "曾用名为[" in out_text
    assert res.mapping is not None
    c_entries = [e for e in res.mapping.entries if e.original == "云海星辰科技有限公司"]
    assert len(c_entries) == 1 and c_entries[0].count == 3


def test_pdf_rawdict_exact_redaction_preserves_protected_text():
    pdf = fitz.open()
    page = pdf.new_page()
    txt = (
        "江南仲裁委员会裁决书\n"
        "申请人：林涛，电话：138-1234-5678，Email: lintao@demo-law.example.\n"
        "依据《中华人民共和国仲裁法》及北京仲裁委员会规则审理。\n"
        "被告：星海贸易有限公司，身份证号：11010519491231002X。\n"
    )
    page.insert_text((40, 60), txt, fontname="china-ss", fontsize=10)
    raw = pdf.tobytes()
    pdf.close()

    opts = RedactionOptions(preset=PresetMode.LEGAL_INSTRUMENT)
    res = redact_pdf(raw, "rawdict_check.pdf", opts)
    out = fitz.open(stream=res.output_bytes, filetype="pdf")
    out_text = out[0].get_text("text")
    out.close()

    for secret in ("林涛", "138-1234-5678", "lintao@demo-law.example", "星海贸易有限公司", "11010519491231002X"):
        assert secret not in out_text, f"PDF leaked {secret!r}"
    for keep in ("江南仲裁委员会", "《中华人民共和国仲裁法》", "北京仲裁委员会"):
        assert keep in out_text, f"PDF over-redacted {keep!r}"


def test_leak_scanner_catches_split_run_and_unmapped_pii():
    doc = Document()
    p = doc.add_paragraph()
    p.add_run("星辰科技")
    p.add_run("有限公司")
    doc.add_paragraph("遗漏身份证：11010519491231002X")
    buf = io.BytesIO()
    doc.save(buf)

    mapping = MappingTable(
        version="0.1.4",
        created_at="2026-12-27T00:00:00+00:00",
        source_filename="split.docx",
        source_sha256="abc",
        entries=[
            MappingEntry(
                placeholder="[公司A]",
                ascii_placeholder="[ORG-A]",
                category=EntityCategory.COMPANY,
                original="星辰科技有限公司",
                count=1,
            )
        ],
    )
    leaks = scan_output_for_leaks(buf.getvalue(), "split.docx", mapping)
    assert "星辰科技有限公司" in leaks
    assert "11010519491231002X" in leaks
