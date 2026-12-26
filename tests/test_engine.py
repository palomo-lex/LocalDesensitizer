"""Unit tests for detection, redaction consistency, restoration, and audit report."""

from __future__ import annotations

from conftest import (
    SAMPLE_ADDRESS,
    SAMPLE_BANK,
    SAMPLE_COMPANY_A,
    SAMPLE_COMPANY_B,
    SAMPLE_CONTRACT_TEXT,
    SAMPLE_EMAIL,
    SAMPLE_ID_CARD,
    SAMPLE_PERSON_A,
    SAMPLE_PERSON_B,
    SAMPLE_PHONE,
    SAMPLE_USCC,
)

from desensitizer.engine.detector import detect_entities, is_valid_cn_id_card
from desensitizer.engine.redactor import RedactionSession, restore_text
from desensitizer.engine.report import build_audit_report, render_audit_html
from desensitizer.models import EntityCategory, RedactionOptions


def test_id_card_checksum_validation():
    assert is_valid_cn_id_card(SAMPLE_ID_CARD) is True
    assert is_valid_cn_id_card("110105194912310021") is False
    assert is_valid_cn_id_card("1234567890") is False


def test_detect_and_redact_roundtrip():
    opts = RedactionOptions(custom_terms=["星海秘密项目"])
    entities = detect_entities(SAMPLE_CONTRACT_TEXT, opts)
    found_values = {e.value for e in entities}

    assert SAMPLE_COMPANY_A in found_values
    assert SAMPLE_COMPANY_B in found_values
    assert SAMPLE_USCC in found_values
    assert SAMPLE_ID_CARD in found_values
    assert SAMPLE_PHONE in found_values
    assert SAMPLE_EMAIL in found_values
    assert SAMPLE_BANK in found_values
    assert SAMPLE_PERSON_A in found_values
    assert SAMPLE_PERSON_B in found_values
    assert SAMPLE_ADDRESS in found_values
    assert "星海秘密项目" in found_values
    # Amount disabled by default
    assert "人民币100万元整" not in found_values

    session = RedactionSession()
    redacted = session.redact_text(SAMPLE_CONTRACT_TEXT, entities)

    # Sensitive plaintext must be gone
    for secret in (
        SAMPLE_COMPANY_A,
        SAMPLE_COMPANY_B,
        SAMPLE_USCC,
        SAMPLE_ID_CARD,
        SAMPLE_PHONE,
        SAMPLE_EMAIL,
        SAMPLE_BANK,
        "星海秘密项目",
    ):
        assert secret not in redacted

    # Consistent placeholder across repeated occurrences
    assert redacted.count("[公司A]") == 2

    # Full reversible round-trip
    mapping = session.build_mapping_table("contract.txt", "abc123")
    restored, count = restore_text(redacted, mapping)
    assert count > 0
    assert restored == SAMPLE_CONTRACT_TEXT


def test_amount_toggle_and_exclusions():
    opts = RedactionOptions(
        categories=[EntityCategory.COMPANY, EntityCategory.AMOUNT],
        excluded_values=[SAMPLE_COMPANY_B],
    )
    entities = detect_entities(SAMPLE_CONTRACT_TEXT, opts)
    values = {e.value for e in entities}
    assert SAMPLE_COMPANY_A in values
    assert SAMPLE_COMPANY_B not in values
    assert any("100万元" in v for v in values)


def test_audit_report_excludes_plaintext_secrets():
    opts = RedactionOptions()
    entities = detect_entities(SAMPLE_CONTRACT_TEXT, opts)
    session = RedactionSession()
    redacted = session.redact_text(SAMPLE_CONTRACT_TEXT, entities)
    mapping = session.build_mapping_table("contract.txt", "deadbeef")
    report = build_audit_report(
        source_filename="contract.txt",
        source_bytes=SAMPLE_CONTRACT_TEXT.encode("utf-8"),
        output_filename="contract_脱敏版.txt",
        output_bytes=redacted.encode("utf-8"),
        total_hits=session.total_hits,
        unique_entities=len(mapping.entries),
        ocr_pages=0,
        options=opts,
        category_counts=session.get_category_counts(),
        mapping=mapping,
    )
    html_text = render_audit_html(report)
    assert SAMPLE_COMPANY_A not in html_text
    assert SAMPLE_ID_CARD not in html_text
    assert SAMPLE_BANK not in html_text
    assert "[公司A]" in html_text
    assert "本地离线" in html_text
