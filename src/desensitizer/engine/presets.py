"""IPO prospectus presets, public-entity whitelist, and definition/alias extractor."""

from __future__ import annotations

import re
from typing import Dict, Set

from desensitizer.models import (
    EntityCategory,
    IPO_PROSPECTUS_CATEGORIES,
    PresetMode,
    RedactionOptions,
)

# Public regulators, exchanges, central banks, and statutory bodies (exempt from redaction)
PUBLIC_ENTITY_WHITELIST: Set[str] = {
    # Mainland China regulators & exchanges
    "中国证券监督管理委员会",
    "中国证监会",
    "上海证券交易所",
    "深圳证券交易所",
    "北京证券交易所",
    "全国中小企业股份转让系统有限责任公司",
    "全国中小企业股份转让系统",
    "中国证券登记结算有限责任公司",
    "中国人民银行",
    "国家外汇管理局",
    "国家发展和改革委员会",
    "工业和信息化部",
    "国家市场监督管理总局",
    "国家知识产权局",
    "国家税务总局",
    "财政部",
    "商务部",
    "中华人民共和国财政部",
    "中华人民共和国商务部",
    "中华人民共和国工业和信息化部",
    "香港联合交易所有限公司",
    "香港交易所",
    "香港交易及结算所有限公司",
    "香港证券及期货事务监察委员会",
    "香港证监会",
    "香港中央结算有限公司",
    "香港公司注册处",
    "香港金融管理局",
    # Traditional Chinese (HKEX) counterparts
    "香港聯合交易所有限公司",
    "香港交易及結算所有限公司",
    "香港證券及期貨事務監察委員會",
    "香港證監會",
    "中國證監會",
    "中國證券監督管理委員會",
    "香港中央結算有限公司",
    "香港金融管理局",
    "香港公司註冊處",
    # Judicial & arbitration bodies
    "最高人民法院",
    "最高人民检察院",
    "北京仲裁委员会",
    "中国国际经济贸易仲裁委员会",
    "上海国际经济贸易仲裁委员会",
    "深圳国际仲裁院",
    "香港国际仲裁中心",
    "CIETAC",
    "HKIAC",
    "BAC",
    "SHIAC",
    "SCIA",
    # English counterparts
    "The Stock Exchange of Hong Kong Limited",
    "Stock Exchange of Hong Kong Limited",
    "Hong Kong Exchanges and Clearing Limited",
    "Securities and Futures Commission",
    "Hong Kong Securities Clearing Company Limited",
    "China Securities Regulatory Commission",
    "Shanghai Stock Exchange",
    "Shenzhen Stock Exchange",
    "Beijing Stock Exchange",
    "People's Bank of China",
    "State Administration of Foreign Exchange",
    "State Administration for Market Regulation",
    "Companies Registry",
    "Hong Kong Monetary Authority",
    "HKEX",
    "SFC",
    "CSRC",
    "HKSCC",
}

_WHITELIST_LOWER: Set[str] = {s.lower() for s in PUBLIC_ENTITY_WHITELIST}

# Terms that look like defined terms in prospectuses but are generic structural words
GENERIC_ALIAS_STOPWORDS: Set[str] = {
    "发行人", "本公司", "本集团", "公司", "集团", "本协议", "本合同", "本章程",
    "买方", "卖方", "甲方", "乙方", "丙方", "丁方", "出让方", "受让方", "转让方",
    "出租方", "承租方", "借款人", "贷款人", "保证人", "担保人", "抵押人", "质押人",
    "原告", "被告", "申请人", "被申请人", "第三人", "委托人", "受托人", "目标公司",
    "招股书", "招股说明书", "招股章程", "上市规则", "证券法", "公司法", "公司条例",
    "创业板上市规则", "科创板上市规则", "主板上市规则", "联交所", "香港联交所",
    "港交所", "上交所", "深交所", "北交所", "新三板", "证监会", "中国证监会",
    "香港证监会", "中登公司", "中国结算", "国家发改委", "发改委", "工信部",
    "市场监管总局", "外汇局", "人民银行", "央行", "财政部", "商务部", "税务局",
    "知识产权局", "报告期", "报告期内", "报告期各期", "报告期末", "各期末",
    "定价日", "上市日期", "上市日", "发行日", "登记日", "股权登记日", "基准日",
    "审计基准日", "评估基准日", "股改基准日", "最后实际可行日期", "营业日",
    "交易日", "工作日", "自然日", "人民币", "港元", "港币", "美元", "欧元",
    "中国", "中国内地", "中国境内", "香港", "中国香港", "澳门", "台湾", "开曼",
    "开曼群岛", "英属维尔京群岛", "美国", "新加坡", "保荐人", "保荐机构",
    "独家保荐人", "联席保荐人", "主承销商", "联席全球协调人", "联席账簿管理人",
    "审计师", "申报会计师", "律师", "发行人律师", "股东", "控股股东", "实际控制人",
    "实控人", "董事", "董事会", "监事", "监事会", "股东大会", "高级管理人员",
    "高管", "核心技术人员", "独立非执行董事", "执行董事", "非执行董事",
    "一致行动人", "关联方", "关连人士", "客户", "供应商", "员工", "境内", "境外",
    "主板", "科创板", "创业板", "新股", "股份", "普通股", "优先股",
    # Traditional Chinese generic terms
    "發行人", "本集團", "聯交所", "香港聯交所", "港交所", "上市規則", "招股章程",
    "報告期", "報告期內", "最後實際可行日期", "獨家保薦人", "聯席保薦人",
    "申報會計師", "控股股東", "實際控制人", "獨立非執行董事", "執行董事",
    "非執行董事", "一致行動人", "關連人士", "關聯方", "證監會", "中國證監會",
    "香港證監會", "上市委員會", "全球發售", "香港公開發售", "國際發售",
    # English generic terms
    "Company", "The Company", "our Company", "Group", "The Group", "our Group",
    "Issuer", "Board", "Directors", "Shareholders", "Listing Rules",
    "Stock Exchange", "Exchange", "HKEX", "SFC", "CSRC", "HKSCC", "PRC",
    "China", "Hong Kong", "HK", "HK$", "HKD", "RMB", "US$", "USD", "BVI",
    "Cayman", "Cayman Islands", "Latest Practicable Date", "Track Record Period",
    "Global Offering", "International Offering", "Hong Kong Public Offering",
    "Listing", "Listing Date", "Shares", "Offer Shares", "Prospectus",
    "Sole Sponsor", "Joint Sponsors", "Sponsor", "Underwriters",
    "Controlling Shareholder", "Controlling Shareholders", "Substantial Shareholder",
    "Articles", "Memorandum", "Companies Ordinance", "SFO", "GAAP", "IFRS",
    "PRC GAAP", "HKFRS", "CASBE", "Reporting Accountants", "Legal Advisers",
    "Group Companies", "WFOE", "VIE", "IP", "IPO", "R&D", "GMV", "EBITDA",
    "CEO", "CFO", "CTO", "COO", "ESG", "AI", "SaaS", "ERP", "CRM",
}
_ALIAS_STOPWORDS_LOWER: Set[str] = {s.lower() for s in GENERIC_ALIAS_STOPWORDS}

# Pattern 1: Chinese (Simplified & Traditional) inline definition
_CN_INLINE_ALIAS_RE = re.compile(
    r"([\u4e00-\u9fa5A-Za-z0-9（）()·]{4,40}?"
    r"(?:股份有限公司|有限责任公司|有限責任公司|有限公司|合伙企业（有限合伙）|合伙企业\(有限合伙\)|"
    r"合夥企業（有限合夥）|合夥企業\(有限合夥\)|有限合伙企业|有限合夥企業|合伙企业|合夥企業|"
    r"律师事务所|律師事務所|会计师事务所|會計師事務所|集团有限公司|集團有限公司|控股有限公司|集团|集團))"
    r"[（(]\s*(?:以下简称|以下簡稱|以下统称|以下統稱|下称|下稱|简称|簡稱)\s*([“\"「『][\u4e00-\u9fa5A-Za-z0-9·&\s\-]{2,20}[”\"」』]"
    r"(?:\s*(?:、|或|及|,|\/)\s*[“\"「『][\u4e00-\u9fa5A-Za-z0-9·&\s\-]{2,20}[”\"」』]){0,3})\s*[）)]"
)

# Pattern 2: Quoted alias inside parentheses for English entities:
# Starlight Holdings Limited ("Starlight" or the "Company")
_EN_INLINE_ALIAS_RE = re.compile(
    r"\b([A-Z][A-Za-z0-9&.,'\-\s]{2,55}?"
    r"(?:Holdings\s+Limited|Group\s+Limited|Limited|Ltd\.?|Inc\.?|LLC|Corp\.?|Corporation|L\.P\.|LLP|Pte\.\s*Ltd\.?))"
    r"\s*\(([^)]{2,80})\)"
)

# Pattern 3: Definitions table row in Chinese (Simplified & Traditional)
_CN_DEF_ROW_RE = re.compile(
    r"^[“\"「『]?([\u4e00-\u9fa5A-Za-z0-9·&\s\-]{2,20})[”\"」』]?\s+(?:指|是指)\s+"
    r"([\u4e00-\u9fa5A-Za-z0-9（）()·\s]{4,45}?"
    r"(?:股份有限公司|有限责任公司|有限責任公司|有限公司|有限合伙企业|有限合夥企業|"
    r"合伙企业|合夥企業|律师事务所|律師事務所|会计师事务所|會計師事務所|"
    r"控股有限公司|集团有限公司|集團有限公司))",
    re.MULTILINE,
)

# Pattern 4: Definitions table row in English: "Starlight"  means  Starlight Holdings Limited
_EN_DEF_ROW_RE = re.compile(
    r'^[“"]?([A-Za-z][A-Za-z0-9&\-\s]{1,24})[”"]?\s+means\s+'
    r'([A-Z][A-Za-z0-9&.,\'\-\s]{2,60}?'
    r'(?:Holdings\s+Limited|Group\s+Limited|Limited|Ltd\.?|Inc\.?|LLC|Corp\.?|Corporation|L\.P\.|LLP))',
    re.MULTILINE,
)

_QUOTED_TOKEN_RE = re.compile(r"[“\"「『]([^”\"」』]{2,24})[”\"」』]")


def is_whitelisted_entity(value: str) -> bool:
    v = value.strip()
    if not v:
        return False
    return v.lower() in _WHITELIST_LOWER


def _is_valid_alias(alias: str) -> bool:
    a = alias.strip()
    if len(a) < 2 or len(a) > 24:
        return False
    if a.lower() in _ALIAS_STOPWORDS_LOWER:
        return False
    if is_whitelisted_entity(a):
        return False
    if a.isdigit():
        return False
    # Reject purely single-word generic English terms beginning with "the "
    if a.lower().startswith("the ") and a[4:].strip().lower() in _ALIAS_STOPWORDS_LOWER:
        return False
    return True


def _clean_parent_entity(name: str) -> str:
    s = name.strip()
    s = re.sub(
        r"^(?:本协议由|本合同由|由|向|与|和|及|关于|发行人系|发行人为|根据|经|于|between|and|with|by|of|the)\s*",
        "",
        s,
        flags=re.IGNORECASE,
    )
    return s.strip()


def extract_defined_aliases(text: str) -> Dict[str, str]:
    """Extract {alias: parent_full_name} pairs from inline definitions and Definitions tables."""
    if not text:
        return {}
    aliases: Dict[str, str] = {}

    for m in _CN_INLINE_ALIAS_RE.finditer(text):
        parent = _clean_parent_entity(m.group(1))
        if is_whitelisted_entity(parent):
            continue
        for q in _QUOTED_TOKEN_RE.finditer(m.group(2)):
            alias = q.group(1).strip()
            if _is_valid_alias(alias) and alias != parent:
                aliases.setdefault(alias, parent)

    for m in _EN_INLINE_ALIAS_RE.finditer(text):
        parent = _clean_parent_entity(m.group(1))
        if is_whitelisted_entity(parent):
            continue
        for q in _QUOTED_TOKEN_RE.finditer(m.group(2)):
            alias = q.group(1).strip()
            if _is_valid_alias(alias) and alias != parent:
                aliases.setdefault(alias, parent)

    for m in _CN_DEF_ROW_RE.finditer(text):
        alias = m.group(1).strip()
        parent = _clean_parent_entity(m.group(2))
        if is_whitelisted_entity(parent):
            continue
        if _is_valid_alias(alias) and alias != parent:
            aliases.setdefault(alias, parent)

    for m in _EN_DEF_ROW_RE.finditer(text):
        alias = m.group(1).strip()
        parent = _clean_parent_entity(m.group(2))
        if is_whitelisted_entity(parent):
            continue
        if _is_valid_alias(alias) and alias != parent:
            aliases.setdefault(alias, parent)

    return aliases


def effective_options(options: RedactionOptions) -> RedactionOptions:
    """Apply preset defaults cleanly for IPO prospectus and legal instrument modes."""
    if options.preset == PresetMode.IPO_PROSPECTUS:
        cats = list(options.categories)
        for cat in (
            EntityCategory.DEFINED_ALIAS,
            EntityCategory.HK_PASSPORT_ID,
            EntityCategory.CASE_NUMBER,
            EntityCategory.IP_CERT_NO,
        ):
            if cat not in cats:
                cats.append(cat)
        return options.model_copy(
            update={
                "categories": cats,
                "auto_extract_aliases": True,
                "enable_whitelist": options.enable_whitelist,
            }
        )
    if options.preset == PresetMode.LEGAL_INSTRUMENT:
        cats = list(options.categories)
        for cat in (
            EntityCategory.DEFINED_ALIAS,
            EntityCategory.HK_PASSPORT_ID,
            EntityCategory.CASE_NUMBER,
            EntityCategory.IP_CERT_NO,
            EntityCategory.LAWYER_LICENSE,
            EntityCategory.LICENSE_PLATE,
        ):
            if cat not in cats:
                cats.append(cat)
        return options.model_copy(
            update={
                "categories": cats,
                "auto_extract_aliases": True,
                "enable_whitelist": options.enable_whitelist,
            }
        )
    return options
