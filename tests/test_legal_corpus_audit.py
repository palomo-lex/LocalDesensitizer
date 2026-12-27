"""Permanent regression gate for the 12-genre natural-language Precision/Recall/Boundary audit."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_SCRIPTS_DIR = str(Path(__file__).resolve().parent.parent / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from audit_legal_precision_recall import build_audit_cases, run_case


@pytest.mark.parametrize("case", build_audit_cases(), ids=lambda c: c.name)
def test_legal_corpus_precision_recall_and_boundaries(case):
    report = run_case(case)
    assert not report["leaks"], f"{case.name} leaked secrets: {report['leaks']}"
    assert not report["false_positives"], f"{case.name} broke must-keep terms: {report['false_positives']}"
    assert not report["bad_boundaries"], f"{case.name} bad entity boundaries: {report['bad_boundaries']}"
    assert not report["unexpected_persons"], f"{case.name} unexpected PERSON entities: {report['unexpected_persons']}"
    assert not report["unexpected_companies"], f"{case.name} unexpected COMPANY entities: {report['unexpected_companies']}"
    assert not report["unexpected_addresses"], f"{case.name} unexpected ADDRESS entities: {report['unexpected_addresses']}"
