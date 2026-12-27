"""Core Pydantic models and enums for local desensitizer."""

from __future__ import annotations

from enum import Enum
from typing import Dict, List

from pydantic import BaseModel, Field


class PresetMode(str, Enum):
    GENERAL = "general"
    IPO_PROSPECTUS = "ipo_prospectus"
    LEGAL_INSTRUMENT = "legal_instrument"


class RedactionStrategy(str, Enum):
    PLACEHOLDER = "placeholder"
    DELIVERY_MASK = "delivery_mask"


class EntityCategory(str, Enum):
    CUSTOM = "CUSTOM"
    DEFINED_ALIAS = "DEFINED_ALIAS"
    COMPANY = "COMPANY"
    PERSON = "PERSON"
    ID_CARD = "ID_CARD"
    HK_PASSPORT_ID = "HK_PASSPORT_ID"
    USCC = "USCC"
    BANK_ACCOUNT = "BANK_ACCOUNT"
    CASE_NUMBER = "CASE_NUMBER"
    IP_CERT_NO = "IP_CERT_NO"
    LAWYER_LICENSE = "LAWYER_LICENSE"
    LICENSE_PLATE = "LICENSE_PLATE"
    PHONE = "PHONE"
    EMAIL = "EMAIL"
    ADDRESS = "ADDRESS"
    AMOUNT = "AMOUNT"


CATEGORY_LABELS: Dict[EntityCategory, str] = {
    EntityCategory.CUSTOM: "自定义词",
    EntityCategory.DEFINED_ALIAS: "释义简称",
    EntityCategory.COMPANY: "企业/机构名称",
    EntityCategory.PERSON: "自然人姓名",
    EntityCategory.ID_CARD: "身份证号",
    EntityCategory.HK_PASSPORT_ID: "港澳/护照证件",
    EntityCategory.USCC: "统一社会信用代码",
    EntityCategory.BANK_ACCOUNT: "银行账号",
    EntityCategory.CASE_NUMBER: "诉讼/仲裁案号",
    EntityCategory.IP_CERT_NO: "证照/知产编号",
    EntityCategory.LAWYER_LICENSE: "律师执业证号",
    EntityCategory.LICENSE_PLATE: "车牌号",
    EntityCategory.PHONE: "电话/手机号",
    EntityCategory.EMAIL: "电子邮箱",
    EntityCategory.ADDRESS: "地址",
    EntityCategory.AMOUNT: "金额/股本",
}

CATEGORY_PLACEHOLDER_PREFIX: Dict[EntityCategory, str] = {
    EntityCategory.CUSTOM: "敏感词",
    EntityCategory.DEFINED_ALIAS: "简称",
    EntityCategory.COMPANY: "公司",
    EntityCategory.PERSON: "自然人",
    EntityCategory.ID_CARD: "身份证",
    EntityCategory.HK_PASSPORT_ID: "证件",
    EntityCategory.USCC: "信用代码",
    EntityCategory.BANK_ACCOUNT: "银行账号",
    EntityCategory.CASE_NUMBER: "案号",
    EntityCategory.IP_CERT_NO: "证照号",
    EntityCategory.LAWYER_LICENSE: "执业证",
    EntityCategory.LICENSE_PLATE: "车牌",
    EntityCategory.PHONE: "电话",
    EntityCategory.EMAIL: "邮箱",
    EntityCategory.ADDRESS: "地址",
    EntityCategory.AMOUNT: "金额",
}

CATEGORY_ASCII_PREFIX: Dict[EntityCategory, str] = {
    EntityCategory.CUSTOM: "TERM",
    EntityCategory.DEFINED_ALIAS: "ALIAS",
    EntityCategory.COMPANY: "ORG",
    EntityCategory.PERSON: "PER",
    EntityCategory.ID_CARD: "ID",
    EntityCategory.HK_PASSPORT_ID: "DOCID",
    EntityCategory.USCC: "USCC",
    EntityCategory.BANK_ACCOUNT: "BANK",
    EntityCategory.CASE_NUMBER: "CASE",
    EntityCategory.IP_CERT_NO: "CERT",
    EntityCategory.LAWYER_LICENSE: "BAR",
    EntityCategory.LICENSE_PLATE: "PLATE",
    EntityCategory.PHONE: "TEL",
    EntityCategory.EMAIL: "MAIL",
    EntityCategory.ADDRESS: "ADDR",
    EntityCategory.AMOUNT: "AMT",
}

DEFAULT_ENABLED_CATEGORIES: List[EntityCategory] = [
    EntityCategory.CUSTOM,
    EntityCategory.COMPANY,
    EntityCategory.PERSON,
    EntityCategory.ID_CARD,
    EntityCategory.USCC,
    EntityCategory.BANK_ACCOUNT,
    EntityCategory.PHONE,
    EntityCategory.EMAIL,
    EntityCategory.ADDRESS,
]

IPO_PROSPECTUS_CATEGORIES: List[EntityCategory] = [
    EntityCategory.CUSTOM,
    EntityCategory.DEFINED_ALIAS,
    EntityCategory.COMPANY,
    EntityCategory.PERSON,
    EntityCategory.ID_CARD,
    EntityCategory.HK_PASSPORT_ID,
    EntityCategory.USCC,
    EntityCategory.BANK_ACCOUNT,
    EntityCategory.CASE_NUMBER,
    EntityCategory.IP_CERT_NO,
    EntityCategory.PHONE,
    EntityCategory.EMAIL,
    EntityCategory.ADDRESS,
]


class DetectedEntity(BaseModel):
    category: EntityCategory
    value: str
    start: int
    end: int
    source: str = "rule"
    confidence: str = "high"


class EntityGroup(BaseModel):
    category: EntityCategory
    category_label: str
    value: str
    count: int
    placeholder: str


class RedactionOptions(BaseModel):
    preset: PresetMode = PresetMode.GENERAL
    strategy: RedactionStrategy = RedactionStrategy.PLACEHOLDER
    categories: List[EntityCategory] = Field(
        default_factory=lambda: list(DEFAULT_ENABLED_CATEGORIES)
    )
    custom_terms: List[str] = Field(default_factory=list)
    excluded_values: List[str] = Field(default_factory=list)
    reversible: bool = True
    generate_report: bool = True
    enable_ocr: bool = True
    mask_red_stamps: bool = True
    auto_extract_aliases: bool = False
    enable_whitelist: bool = True
    strip_metadata: bool = True


class AnalyzeResponse(BaseModel):
    filename: str
    file_type: str
    file_size: int
    total_hits: int
    unique_count: int
    ocr_pages: int = 0
    category_counts: Dict[str, int]
    entities: List[EntityGroup]
    preview_snippet: str = ""


class BatchFileSummary(BaseModel):
    filename: str
    file_type: str
    file_size: int
    total_hits: int
    ocr_pages: int = 0


class BatchAnalyzeResponse(BaseModel):
    file_count: int
    total_hits: int
    unique_count: int
    ocr_pages: int = 0
    files: List[BatchFileSummary] = Field(default_factory=list)
    category_counts: Dict[str, int]
    entities: List[EntityGroup]
    preview_snippet: str = ""


class MappingEntry(BaseModel):
    placeholder: str
    ascii_placeholder: str
    category: EntityCategory
    original: str
    count: int


class MappingTable(BaseModel):
    version: str = "0.1.0"
    created_at: str
    source_filename: str
    source_sha256: str
    entries: List[MappingEntry] = Field(default_factory=list)


class AuditReport(BaseModel):
    version: str = "0.1.0"
    created_at: str
    offline_only: bool = True
    attestation: str = (
        "本脱敏操作全程在本地离线环境执行，未调用任何外部云端 API，"
        "原始文件未上传至任何第三方服务器。"
    )
    source_filename: str
    source_sha256: str
    source_size_bytes: int
    output_filename: str
    output_sha256: str
    output_size_bytes: int
    total_hits: int
    unique_entities: int
    ocr_pages: int = 0
    leak_scan_passed: bool = True
    residual_leaks_count: int = 0
    batch_files: List[Dict[str, object]] = Field(default_factory=list)
    enabled_categories: List[str] = Field(default_factory=list)
    category_counts: Dict[str, int] = Field(default_factory=dict)
    placeholders: List[str] = Field(default_factory=list)


class RestoreTextRequest(BaseModel):
    text: str
    mapping: MappingTable


class RestoreTextResponse(BaseModel):
    restored_text: str
    replacements_count: int
