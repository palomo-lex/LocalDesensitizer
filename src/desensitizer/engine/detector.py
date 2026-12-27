"""Offline entity detection engine combining custom terms, validated regex,
bilingual legal/IPO structural patterns, built-in geographic/surname gazetteer,
confidence-gated jieba POS tagging, zero-HMM Traditional Chinese person anchors,
and document-level canonical entity reconciliation.
"""

from __future__ import annotations

from collections import Counter
from functools import lru_cache
import logging
import re
from typing import Dict, List, Optional, Pattern, Sequence, Set, Tuple

from desensitizer.engine.gazetteer import (
    COMPOUND_SURNAMES,
    NON_PERSON_PLACES,
    NON_PERSON_TERMS,
    TC_SURNAMES,
)
from desensitizer.engine.presets import PUBLIC_ENTITY_WHITELIST, is_whitelisted_entity
from desensitizer.models import DetectedEntity, EntityCategory, RedactionOptions

_JIEBA = None
_PSEG = None


def _get_jieba():
    """Lazy-load jieba & jieba.posseg once on first CJK NER call."""
    global _JIEBA, _PSEG
    if _PSEG is None:
        import jieba
        import jieba.posseg as pseg

        jieba.setLogLevel(logging.ERROR)
        _JIEBA = jieba
        _PSEG = pseg
    return _JIEBA, _PSEG


_HAS_CJK_RE = re.compile(r"[\u4e00-\u9fa5]")
_CJK_CHUNK_RE = re.compile(r"[\u4e00-\u9fa5]{2,}(?:·[\u4e00-\u9fa5]+)*")
# High-frequency Traditional-only chars: jieba's Simplified dict treats them as OOV,
# causing pure-Python Viterbi HMM to run 15x-400x slower on TC prospectuses.
_TRAD_HINT_RE = re.compile(
    r"[這個為們與於會發經國進對關時種點長問開實動書證業產資體處學場議價聯權還總萬億應標際條項規組單計結數線該說認調請導變異務構設質電報表號據轉獲環營層確歷顯銀廣賣買車馬鳥魚龍東網頁錄]"
)

# Dict POS tags that prove a word in jieba's own dictionary is NOT a person name
_NON_PERSON_DICT_TAGS: Set[str] = {
    "v", "vd", "vn", "d", "a", "ad", "an", "c", "p", "u", "r",
    "m", "q", "ns", "nt", "t", "f", "b", "z", "s", "eng", "l", "i",
}
_NOUN_LIKE_TAGS: Set[str] = {"n", "nz", "nr", "nrt", "nrfg"}

# Person-context clues (strictly avoids single-char 及/为/对/由 matching inside 涉及/因为/针对/由于!)
_PERSON_LEFT_CLUE_RE = re.compile(
    r"(?:(?:^|[\s，,。；;：:、（）()「」『』“”\"])(?:与|與|和|及|向|由|给|給|被|对|對|致|系|係|为|為|指|诉|訴|告)|"
    r"通知|委托|委託|授权|授權|代表|签署|簽署|签字|簽字|联系|聯繫|确认|確認|被告人|被告|原告|申请人|申請人|被申请人|被申請人|"
    r"申请执行人|被执行人|第三人|证人|證人|鉴定人|仲裁员|仲裁員|审判长|审判员|书记员|公证员|律师|律師|"
    r"执行董事|董事|监事|監事|总经理|董事长|经理|經理|代表人|合伙人|合夥人|法定代表人|实际控制人|"
    r"变更为|变更成|改为|换为|替为|、|：|:)$"
)
_PERSON_RIGHT_CLUE_RE = re.compile(
    r"^(?:先生|女士|小姐|诉称|訴稱|辩称|辯稱|陈述|陳述|认为|認為|签字|簽字|签署|簽署|确认|確認|"
    r"委托|委託|授权|授權|支付|归还|歸還|返还|返還|借款|贷款|貸款|签订|簽訂|提起|到庭|未到庭|出席|"
    r"表示|承诺|承諾|出具|收到|发出|發出|通知|名下|账户|帳戶|账号|帳號|地址|住址|住所|电话|電話|手机|手機|"
    r"身份证|身份證|护照|護照|执业|男|女|汉族|变更为|改为|、|（|\()"
)

# 3-char jieba `nr` dict entries ending with abstract/unit/tech/place nouns (e.g. 单元格/安全性/成交量/平方米)
_NON_PERSON_3CHAR_NOUN_SUFFIX_RE = re.compile(
    r"[格表栏项类型值号码率度量性体化器机端站页件卡口槽键层位段组集系式法则规制权责费金税款额价本利息期"
    r"城园湾街巷楼厦馆宫堡岛峰湖海江河山川港站场区镇村路"
    r"欄項類型值號碼率度量性體化器機端站頁件卡口槽鍵層位段組集系式法則規制權責費金稅款額價本"
    r"城園灣街巷樓廈館宮堡島峰湖海江河山川港站場區鎮村路]$"
)


@lru_cache(maxsize=8192)
def _nr_in_chunk(chunk: str) -> Tuple[Tuple[str, int, int, str, int], ...]:
    """Run jieba POS tagging on a CJK-only chunk and return (word, start, end, dict_tag, dict_freq).

    Captures BOTH `nr` and `nrfg` (modern Chinese names like 晏晓彤/区建民/林志成),
    and merges a 2-char `nr/nrfg` surname+char with an immediately following 1-char `nr` (李俊+杰).
    """
    jieba, pseg = _get_jieba()
    use_hmm = not bool(_TRAD_HINT_RE.search(chunk))
    freq_map = jieba.dt.FREQ
    tag_map = pseg.dt.word_tag_tab if hasattr(pseg, "dt") else {}
    tokens = list(pseg.cut(chunk, HMM=use_hmm))
    out: List[Tuple[str, int, int, str, int]] = []
    pos = 0
    idx = 0
    n = len(tokens)
    while idx < n:
        word = tokens[idx].word
        flag = tokens[idx].flag
        wlen = len(word)
        if flag in ("nr", "nrfg"):
            if (
                wlen == 2
                and idx + 1 < n
                and tokens[idx + 1].flag in ("nr", "nrfg")
                and len(tokens[idx + 1].word) == 1
                and word not in NON_PERSON_TERMS
                and word[0] in _COMMON_SURNAMES
            ):
                merged = word + tokens[idx + 1].word
                out.append((merged, pos, pos + 3, tag_map.get(merged, "") or "", int(freq_map.get(merged, 0) or 0)))
                pos += 3
                idx += 2
                continue
            out.append((word, pos, pos + wlen, tag_map.get(word, "") or "", int(freq_map.get(word, 0) or 0)))
        pos += wlen
        idx += 1
    return tuple(out)


# Dynamic judicial / arbitration / notarial / public-body whitelist regex.
# Stops prefix at clause/verb/preposition markers so nearby party/company names are NOT swallowed.
_JUDICIAL_WHITELIST_RE = re.compile(
    r"(?:[^\s，,。；;：:、（）()《》“”\"「」『』的之向由至报被在对因与和及就为系告将可应须诉给委代权管辖]{2,12})?"
    r"(?:高级人民法院|中级人民法院|初级人民法院|知识产权法院|海事法院|互联网法院|金融法院|"
    r"人民法院|人民检察院|国际仲裁中心|仲裁委员会|仲裁院|公证处|公安局|司法局)"
)

# Protect statutory / regulatory / rule titles inside Chinese book-title brackets
_STATUTE_BOOK_RE = re.compile(
    r"《[^》\n]{1,45}(?:法|条例|條例|规则|規則|规定|規定|解释|解釋|办法|辦法|意见|意見|准则|準則|章程|制度|细则|細則|指引|守则|守則|公约|公約|协定|協定|通则|通則|典)》"
)

# Reject jieba_nr false positives directly before road/district/place suffixes
_TOPONYM_AFTER_RE = re.compile(
    r"^(?:东路|西路|南路|北路|中路|東路|西路|大道|大街|新村|小区|小區|大厦|大廈|广场|廣場|花园|花園|环路|環路|科技园|金融城|工业园|[路街巷镇乡村区县鎮鄉村區縣]\s*(?:\d|东|西|南|北|中|号|號|幢|栋|棟|室|层|層|组|組))"
)

# Reject 3-char jieba_nr words ending with financial/legal/geographic noun suffixes
_NON_PERSON_3CHAR_SUFFIX_RE = re.compile(
    r"[费金税率期法条规案书证表单函状权责城园湾街巷楼厦馆宫堡岛峰湖海江河山川港站场区镇村路費稅條規證單權責園灣樓廈館島場區鎮]$"
)

# Pre-compile combined whitelist regexes once at import time
_WL_CJK = sorted((w for w in PUBLIC_ENTITY_WHITELIST if len(w) >= 3 and not w.isascii()), key=len, reverse=True)
_WL_ASCII = sorted((w for w in PUBLIC_ENTITY_WHITELIST if len(w) >= 3 and w.isascii()), key=len, reverse=True)
_WHITELIST_CJK_RE: Optional[Pattern[str]] = (
    re.compile("|".join(re.escape(w) for w in _WL_CJK)) if _WL_CJK else None
)
_WHITELIST_ASCII_RE: Optional[Pattern[str]] = (
    re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(re.escape(w) for w in _WL_ASCII) + r")(?![A-Za-z0-9])", re.IGNORECASE)
    if _WL_ASCII
    else None
)


@lru_cache(maxsize=128)
def _compile_terms_regex(terms_key: Tuple[str, ...], ascii_boundary: bool = False) -> Optional[Pattern[str]]:
    if not terms_key:
        return None
    ordered = sorted(terms_key, key=len, reverse=True)
    if not ascii_boundary:
        return re.compile("|".join(re.escape(t) for t in ordered))
    parts = [
        rf"(?<![A-Za-z0-9]){re.escape(t)}(?![A-Za-z0-9])" if t.isascii() else re.escape(t)
        for t in ordered
    ]
    return re.compile("|".join(parts))


# Priority order: higher number wins on overlap
CATEGORY_PRIORITY: Dict[EntityCategory, int] = {
    EntityCategory.CUSTOM: 100,
    EntityCategory.ID_CARD: 96,
    EntityCategory.HK_PASSPORT_ID: 95,
    EntityCategory.USCC: 94,
    EntityCategory.CASE_NUMBER: 93,
    EntityCategory.IP_CERT_NO: 92,
    EntityCategory.LAWYER_LICENSE: 91,
    EntityCategory.LICENSE_PLATE: 89,
    EntityCategory.EMAIL: 90,
    EntityCategory.BANK_ACCOUNT: 88,
    EntityCategory.PHONE: 85,
    EntityCategory.COMPANY: 80,
    EntityCategory.DEFINED_ALIAS: 76,
    EntityCategory.ADDRESS: 70,
    EntityCategory.PERSON: 65,
    EntityCategory.AMOUNT: 60,
}

# GB 11643-1999 18-digit Chinese Resident ID checksum
_ID_WEIGHTS = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
_ID_CHECK_CODES = "10X98765432"

_ID_CARD_RE = re.compile(
    r"(?<![0-9A-Za-z])([1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx])(?![0-9A-Za-z])"
)
# Labeled 18-char ID card (catches typos in check digit so they don't leak or masquerade as USCC)
_ID_CARD_LABELED_RE = re.compile(
    r"(?:身份证号|身份证号码|公民身份号码|身份證號|身份證號碼)[：:\s]{0,6}([1-9]\d{16}[\dXx])(?![0-9A-Za-z])"
)
_HKID_RE = re.compile(
    r"(?<![0-9A-Za-z])([A-Z]{1,2}\d{6}\s*[（(][0-9A][）)])(?![0-9A-Za-z])"
)
_HKID_NO_PAREN_RE = re.compile(
    r"(?:HKID|Hong\s*Kong\s*ID|香港身份证|香港身份證|身份证号|身份證號)[：:\s]{0,6}([A-Z]{1,2}\d{6}[0-9A])(?![0-9A-Za-z])",
    re.IGNORECASE,
)
_MACAU_PERMIT_RE = re.compile(
    r"(?:通行证|通行證|回乡证|回鄉證|澳门居民来往内地通行证|澳門居民來往內地通行證)[：:\s]{0,6}([HM]\d{8})(?![0-9A-Za-z])"
)
_TAIWAN_PERMIT_RE = re.compile(
    r"(?:台胞证|台胞證|台湾居民来往大陆通行证|台灣居民來往大陸通行證)[：:\s]{0,6}(\d{8,10})(?![0-9A-Za-z])"
)
_IBAN_RE = re.compile(r"\b([A-Z]{2}\d{2}[A-Z0-9]{11,30})\b")
_PASSPORT_CONTEXT_RE = re.compile(
    r"(?:护照号|護照號|护照编号|護照編號|护照|護照|港澳居民来往内地通行证|港澳居民來往內地通行證|回乡证|回鄉證|台湾居民来往大陆通行证|台胞证|台胞證|Passport\s*(?:No\.?|Number)?)"
    r"[：:\s]{0,6}([A-Z0-9]{6,12})"
)
_USCC_RE = re.compile(
    r"(?<![0-9A-Za-z])([159Y][1239][0-9]{6}[0-9A-HJ-NPQRTUWXY]{10})(?![0-9A-Za-z])"
)
_PRC_CASE_RE = re.compile(
    r"(?:[（(\[〔]\s*(?:19|20)\d{2}\s*[）)\]〕]\s*[\u4e00-\u9fa5]{1,12}\d{0,4}[\u4e00-\u9fa5]{1,8}第?\d{1,8}号|"
    r"[\u4e00-\u9fa5]{2,12}(?:行政处罚决定书|处罚决定书|处罚|稽罚|案字|裁字|调字|撤字|证字)[（(\[〔]\s*(?:19|20)\d{2}\s*[）)\]〕]\s*第?\d{1,8}号)"
)
_HK_CASE_RE = re.compile(
    r"\b(?:HCA|HCMP|CACV|CACC|DCCC|DCCJ|FCMC|LBTC|KCCC|STCC|ESS|WKCC)\s*\d{1,5}/(?:19|20)\d{2}\b"
)
_LAWYER_LICENSE_RE = re.compile(
    r"(?:执业证号|執業證號|律师执业证号|律師執業證號|执业证编号)[：:\s]{0,4}(\d{17})"
)
_LICENSE_PLATE_RE = re.compile(
    r"(?<![A-Za-z0-9])([京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼][A-Z][·•\-]?[A-HJ-NP-Z0-9]{5,6})(?![A-Za-z0-9])"
)
_PATENT_RE = re.compile(r"\b(?:ZL|CN)\s*(?:(?:19|20)\d{2}[123]\d{7}\.[0-9Xx]|\d{8,10}[A-Z])\b")
_TRADEMARK_RE = re.compile(r"(?:商标|商標)[^。\n，,]{0,12}(第\d{6,10}号)")
_SOFT_COPYRIGHT_RE = re.compile(r"\b(?:19|20)\d{2}SR\d{5,8}\b")
_REAL_ESTATE_CERT_RE = re.compile(
    r"[\u4e00-\u9fa5]{1,3}[（(](?:19|20)\d{2}[）)][\u4e00-\u9fa5]{2,12}(?:不动产权|房地权证?|国用)第\d{4,10}号"
)

# Mainland mobile (continuous OR 3-4-4 dashed/spaced), landline (incl. +86 (0)21),
# international (+49 / +852 / (852)), and optional extensions (ext./分機/转)
_PHONE_RE = re.compile(
    r"(?<![0-9])("
    r"(?:\+?86[- ]?)?(?:\(0\))?1[3-9]\d(?:[- ]\d{4}[- ]\d{4}|\d{8})"
    r"|(?:\+?86[- ]?\(0\)|\(?0\d{2,3}\)?[- ]?)\d{2,4}[- ]?\d{4,8}"
    r"|\+852[- ]?[2356789]\d{3}[- ]?\d{4}"
    r"|\(852\)\s*[2356789]\d{3}[- ]?\d{4}"
    r"|\(\+\d{1,3}\)\s*\d{1,4}[- ]?\d{3,5}[- ]?\d{3,5}"
    r")(?:\s*(?:[Ee]xt\.?|转|分机|分機)\s*\d{1,6})?(?![0-9])"
)
# Email (allows trailing sentence period)
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})(?![A-Za-z0-9_%+-]|\.[A-Za-z0-9])"
)
# Bank account (context label incl. 银行卡 + optional copula 为/系/是 + 12-22 digits)
_BANK_CONTEXT_RE = re.compile(
    r"(?:银行账号|銀行帳號|开户账号|開戶帳號|收款账号|收款帳號|付款账号|付款帳號|银行账户|銀行帳戶|银行卡|銀行卡|储蓄卡|借记卡|信用卡|账户号码|帳戶號碼|账号|帳號|账户|帳戶|卡号|卡號|Account\s*(?:No\.?|Number)?)"
    r"(?:[：:\s]{0,6}|(?:为|為|系|係|是)[：:\s]{0,2})(\d[\d\s-]{10,24}\d)"
)
_STANDALONE_BANK_RE = re.compile(r"(?<![0-9A-Za-z])(\d[\d\s-]{10,24}\d)(?![0-9A-Za-z])")
_BANK_LABEL_HINT_RE = re.compile(
    r"(?:银行账号|銀行帳號|开户账号|開戶帳號|收款账号|付款账号|银行账户|账户号码|账号|帳號|账户|帳戶|卡号|卡號|Account)",
    re.IGNORECASE,
)
_AMOUNT_RE = re.compile(
    r"(?:(?:人民币|美元|欧元|港币|港元|RMB|CNY|USD|EUR|HKD|HK\$|US\$|¥|￥|\$|€)\s*"
    r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,4})?\s*(?:亿元|万元|百万元|千元|元|亿港元|百万港元|千港元|万港元|港元|港币|百万美元|万美元|美元|欧元|million|billion)?|"
    r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,4})?\s*(?:亿元|万元|百万元|千元|元|亿港元|百万港元|千港元|万港元|港元|港币|百万美元|万美元|美元|欧元|亿股|万股))"
    r"(?:整)?"
)

# Chinese (Simplified & Traditional) company / institution suffix patterns (longest-first, incl. branch/LLP qualifiers)
_COMPANY_SUFFIX_CORE = (
    r"会计师事务所[（(]特殊普通合伙[）)](?:[\u4e00-\u9fa5]{1,6}(?:分所|办事处))?|"
    r"會計師事務所[（(]特殊普通合夥[）)](?:[\u4e00-\u9fa5]{1,6}(?:分所|辦事處))?|"
    r"律师事务所[（(][\u4e00-\u9fa5]{2,6}[）)](?:分所)?|"
    r"律師事務所[（(][\u4e00-\u9fa5]{2,6}[）)](?:分所)?|"
    r"律师事务所[（(]?[\u4e00-\u9fa5]{0,6}[）)]?分所|"
    r"律師事務所[（(]?[\u4e00-\u9fa5]{0,6}[）)]?分所|"
    r"股份有限公司(?:[\u4e00-\u9fa5A-Za-z0-9]{1,8}(?:分公司|分行|支行))?|"
    r"有限责任公司(?:[\u4e00-\u9fa5A-Za-z0-9]{1,8}分公司)?|"
    r"有限公司(?:[\u4e00-\u9fa5A-Za-z0-9]{1,8}分公司)?|"
    r"银行股份有限公司|銀行股份有限公司|农村商业银行|農村商業銀行|商业银行|商業銀行|"
    r"证券股份有限公司|證券股份有限公司|信托有限公司|信託有限公司|"
    r"合伙企业[（(]有限合伙[）)]|合夥企業[（(]有限合夥[）)]|"
    r"有限合伙企业|有限合夥企業|合伙企业|合夥企業|"
    r"律师事务所|律師事務所|会计师事务所|會計師事務所|"
    r"资产管理公司|資產管理公司|基金管理公司|"
    r"集团有限公司|集團有限公司|控股有限公司|"
    r"网络科技有限公司|網絡科技有限公司|科技有限公司|"
    r"贸易有限公司|貿易有限公司|实业有限公司|實業有限公司|"
    r"投资有限公司|投資有限公司|咨询有限公司|諮詢有限公司|"
    r"研究院"
)
_GROUP_NAMED_RE = re.compile(
    r"(?<![入任或及与與為为在於于本該该各我其由向至被對对就將将並并])"
    r"([\u4e00-\u9fa5]{3,12}(?:集团|集團))"
)
_COMPANY_SUFFIX_RE = re.compile(
    rf"([\u4e00-\u9fa5A-Za-z0-9（）()·]{{2,34}}?(?:{_COMPANY_SUFFIX_CORE}))"
)
_GENERIC_COMPANY_PHRASE_RE = re.compile(
    r"^(?:系一家|一家|根據|根据|於開曼|于开曼|於英屬|于英属|外部律師|外部律师|知識產權外部|知识产权外部|負責|负责|本集團|本集团)"
    r"|(?:根據.*設立的|根据.*设立的|註冊成立的|注册成立的|外部律師事務所|外部律师事务所)$"
)
_BARE_COMPANY_SUFFIX_SET: Set[str] = {
    "有限公司", "股份有限公司", "有限责任公司", "有限責任公司", "合伙企业",
    "合夥企業", "有限合伙企业", "有限合夥企業", "律师事务所", "律師事務所",
    "会计师事务所", "會計師事務所", "集团", "集團", "商业银行", "商業銀行",
    "农村商业银行", "農村商業銀行", "研究院",
}

# English / offshore company suffix patterns (keeps '&' and 'and' inside company names!)
_EN_SUFFIX_CORE = (
    r"Holdings\s+Limited|Group\s+Limited|Investment\s+Limited|Capital\s+Limited|"
    r"International\s+Limited|Technology\s+Limited|Technologies\s+Limited|"
    r"Certified\s+Public\s+Accountants|Public\s+Accountants|"
    r"Limited|Ltd\.|Inc\.|LLC|Corp\.|Corporation|L\.P\.|LLP|Pte\.\s*Ltd\.|GmbH|AG|S\.A\.|B\.V\.|N\.V\."
)
_EN_COMPANY_RE = re.compile(
    rf"\b([A-Z][A-Za-z0-9&\-.,'()]+(?:\s+(?:[A-Z0-9(][A-Za-z0-9&\-.,'()]*|&|and|of|the)){{0,10}}?[,\s]+(?:{_EN_SUFFIX_CORE}))"
)
_EN_SPLIT_MULTI_RE = re.compile(rf"\b(?:{_EN_SUFFIX_CORE})\s+(?:and|&)\s+", re.IGNORECASE)
_EN_PREFIX_STRIP = re.compile(
    r"^(?:Between|With|And|By|From|To|For|Of|In|On|At|As|The|Our|Such|Both|Pursuant\s+to|Entered\s+into\s+by)\s+",
    re.IGNORECASE,
)

# Structural conjunction split ONLY after a full entity suffix or role label
# (keeps real names like 协和医疗科技有限公司 / 仁和药业股份有限公司 / 泰和泰律师事务所 intact!)
_COMPANY_CONJ_SPLIT_RE = re.compile(
    r"(?:有限公司|股份有限公司|有限责任公司|合伙企业|有限合伙企业|律师事务所|会计师事务所|集团|銀行|银行|研究院|甲方|乙方|丙方|丁方|原告|被告|申请人|被申请人|出让方|受让方|委托人|受托人)[与和及、]"
)

# Structural clause/label+copula boundary splitter for Chinese company names.
# Single-char copulas (为/是/系/乃/即) ONLY split when preceded by a real introducer char
# (never after punctuation or at string start, protecting brands like 为民健康有限公司).
_COMPANY_CLAUSE_SPLIT_RE = re.compile(
    r"(?:"
    r"(?:同意|拟|擬)?(?:将其?|將其?|转让其?|轉讓其?|出售其?|收购其?|收購其?)?"
    r"(?:所?持有|所?拥有|所?擁有|所?控制|收购|收購|设立|設立|成立|投资|投資|委托|委託|聘请|聘請|聘用|指定|下属|下屬|管理|运营|營運|经营|經營|出具|涉及|关于|關於|注册|註冊|位于|位於)的|"
    r"(?:同意将|同意將|拟将|擬將|拟收购|擬收購|并向其指定的|向其指定的|转让予|轉讓予|转让给|轉讓給|支付给|支付給|支付予|汇给|匯給|转给|轉給|付给|付給|退还给|退還給|返还给|返還給|归还给|歸還給|缴纳给|繳納給|预缴给|預繳給|以及|或者)|"
    r"(?:支付|付款|转账|轉帳|汇款|匯款|返还|返還|归还|歸還|退还|退還|赔偿|賠償|补偿|補償|给付|給付|交付|移交|缴纳|繳納|交纳|交納|委托|委託|聘请|聘請|聘用)[^\n，,。；;]{0,24}[给給予向至]|"
    r"(?:更名前|变更前|變更前|拟变更|擬變更|现变更|現變更|现登记|現登記|曾用名|现用名|現用名|原名|更名|改名|变更|變更|登记|登記|注册|註冊|全称|全稱|简称|簡稱|名称|名稱|名字|抬头|抬頭|户名|戶名|企业名|公司名|单位名|法定名称|法定名稱|签章|保荐人|保薦人|会计师|會計師|审计师|審計師|核数师|核數師|顾问|顧問|律师|律師)[：:\s]*(?:是|为|為|系|係|叫作|叫做|叫|指|称|稱|即)|"
    r"(?:叫作|叫做|实为|實為|名为|名為|称为|稱為|是指|指的是|即为|即為|乃是)|"
    r"(?<=[另并並均已正曾仍将將])(?:与|和|及|與)|"
    r"(?<=[告方人司体體称稱名现現原拟擬实實亦仍均仅僅全简簡更改定作叫本其该該此请請转轉付归歸返汇匯交委聘受被将將并並且或故而主权權师師员員行者户戶头頭位处處所构構象的之在于於由向至对對就及和与與])(?:乃|即|系|係|是|为|為)"
    r")"
)

# Leading legal role/label strip (NO bare ^为 / ^和 / ^与 / ^及 so brand names stay intact!)
_COMPANY_PREFIX_STRIP = re.compile(
    r"^(?:本协议由|本合同由|本协议|本合同|协议由|合同由|本函由|本函|本所由|本所|"
    r"发行人系|发行人为|独家保荐人为|獨家保薦人為|独家保荐人|獨家保薦人|"
    r"联席保荐人为|聯席保薦人為|联席保荐人|聯席保薦人|"
    r"申报会计师为|申報會計師為|申报会计师|申報會計師|"
    r"审计师为|審計師為|审计师|審計師|核数师为|核數師為|核数师|核數師|"
    r"法律顾问为|法律顧問為|法律顾问|法律顧問|财务顾问为|財務顧問為|财务顾问|財務顧問|"
    r"主承销商为|主承销商|保荐机构为|保薦機構為|"
    r"由|向|至|经|經|被|归|歸|就|在|于|於|从|從|自|对|對|将|將|并|並|另|且|致|"
    r"委托|委託|聘请|聘請|聘用|授权|授權|签署|簽署|证明|證明|拥有|擁有|全资拥有|全資擁有|"
    r"目标公司|目標公司|关联方|關聯方|交易对手为|交易對手為|"
    r"甲方|乙方|丙方|丁方|出让方|受让方|转让方|委托人|受托人|股东|股東|控股股东|控股股東|关联方|"
    r"卖方|买方|出租方|承租方|借款人|贷款人|保证人|担保人|抵押人|用人单位|劳动者|"
    r"原告|被告|申请人|被申请人|第三人|发行人|發行人|本公司|公司|单位|名称|开户行|开户银行|账户名|户名|收款人|付款人|"
    r"住所地位于|住所位于|注册于|地址为|注册地址|住所|"
    r"[（(][一二三四五六七八九十甲乙丙丁出让受让委托受托]{1,4}[）)])[:：\s、，,。；;]*"
)

# Clause/label cue chars used by canonical company trimming (Pass 1 -> Pass 2 reconciliation)
_CANON_PREFIX_CUE_RE = re.compile(
    r"[曾原更名称稱为為是系係乃即给給向由被对對就将將的之、，：签簽订訂立合同协協議付转轉汇匯委聘认認确確實实现現拟擬并並含在于於至从從且或故而此该該其本上前下买卖租借担抵质诉辩申告方人与和及與另]"
)

# Legal, IPO & litigation/arbitration role anchors for Chinese person names (supports minority `·` names!)
_PERSON_CONTEXT_RE = re.compile(
    r"(?:法定代表人|实际控制人|實際控制人|执行事务合伙人|執行事務合夥人|项目负责人|項目負責人|联系人|聯繫人|经办人|經辦人|负责人|負責人|"
    r"签署人|簽署人|授权代表|授權代表|代表人|签字|簽字|独立非执行董事|獨立非執行董事|非执行董事|非執行董事|执行董事|執行董事|董事|监事|監事|"
    r"联席公司秘书|聯席公司秘書|公司秘书|公司秘書|保荐代表人|保薦代表人|签字律师|簽字律師|签字会计师|簽字會計師|"
    r"核心技术人员|核心技術人員|一致行动人|一致行動人|控股股东|控股股東|总经理|總經理|董事长|董事長|总裁|總裁|"
    r"财务负责人|財務負責人|财务总监|財務總監|董事会秘书|董事會秘書|董秘|"
    r"再审申请人|申请执行人|被执行人|委托诉讼代理人|诉讼代理人|委托代理人|法定代理人|"
    r"被上诉人|上诉人|被申请人|申请人|反诉原告|反诉被告|原审原告|原审被告|"
    r"原告|被告人|被告|第三人|辩护人|被害人|犯罪嫌疑人|证人|鉴定人|"
    r"首席仲裁员|仲裁员|审判长|代理审判员|审判员|书记员|法官助理|公证员|"
    r"自然人|股东|股東|甲方|乙方|丙方|丁方|出让方|受让方|委托人|受托人|借款人|保证人)"
    r"[（(]?[\u4e00-\u9fa5]{0,4}[）)]?[：:\s]{1,4}([\u4e00-\u9fa5]{2,5}(?:·[\u4e00-\u9fa5]{2,6})?)"
    r"(?=[，,。；;\s\n\r（(]|$|身份证|身份證|护照|護照|证件|證件|执业证|電話|电话|手机|手機|联系|聯繫|地址|住址|系|男|女)"
)

# Role anchors WITHOUT colon (litigation/arbitration + corporate/IPO roles; supports compound surnames & '(')
_PERSON_NO_COLON_CONTEXT_RE = re.compile(
    r"(?:法定代表人|实际控制人|實際控制人|执行事务合伙人|執行事務合夥人|项目负责人|項目負責人|联系人|聯繫人|经办人|經辦人|负责人|負責人|"
    r"签署人|簽署人|授权代表|授權代表|代表人|独立非执行董事|獨立非執行董事|非执行董事|非執行董事|执行董事|執行董事|董事|监事|監事|"
    r"总经理|總經理|董事长|董事長|总裁|總裁|财务总监|財務總監|财务负责人|財務負責人|董事会秘书|董事會秘書|董秘|"
    r"关键证人|重要证人|委托人|受托人|申请人|被申请人|申请执行人|被执行人|原告|被告人|被告|第三人|被害人|"
    r"委托诉讼代理人|诉讼代理人|委托代理人|法定代理人|辩护人|证人|鉴定人|"
    r"首席仲裁员|仲裁员|审判长|代理审判员|审判员|书记员|法官助理|公证员|签字律师|签字会计师|律师|劳动者|保证人|"
    r"变更为|变更成|改为|换为|替为)"
    r"([\u4e00-\u9fa5]{2,3}?)"
    r"(?=委托|向|与|和出席|和签署|和确认|和到庭|和|及|在|到|于|对|未|已|不|系|为|因|的|之|就|称|说|表|提|诉|辩|签|订|支|付|转|汇|返|归|赔|补|履|申|放|自|名|住|到庭|发|出|具|经|被|并|且|或|代|退|出席|负担|承担|、|，|。|；|：|（|\(|\s|$)"
)

# Honorific-anchored full names (Simplified & Traditional), excluding bare surname+"先生"
_HONORIFIC_FULLNAME_RE = re.compile(
    r"(?<![A-Za-z0-9])"
    rf"(?:通知|致|由|向|给|給|與|和|及|、|，|。|：|\s|^)?([{''.join(sorted(set(TC_SURNAMES) | set('赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜')))}][\u4e00-\u9fa5]{{1,2}})(?:先生|女士|小姐)"
)

# Foreign / English person names (supports middle initials, hyphens, apostrophes, accented Latin letters)
_LATIN_UP = r"A-ZÀ-ÖØ-Þ"
_LATIN_LO = r"a-zà-öø-ÿ"
_EN_NAME_PART = rf"[{_LATIN_UP}][{_LATIN_UP}{_LATIN_LO}'\-]+(?:\.)?"
_EN_PERSON_TITLE_RE = re.compile(
    rf"\b(?:Mr\.|Ms\.|Mrs\.|Dr\.|Prof\.)\s+({_EN_NAME_PART}(?:\s+{_EN_NAME_PART}){{1,2}})"
)
_EN_PERSON_ROLE_RE = re.compile(
    r"\b(?:Executive\s+Director|Non-executive\s+Director|Independent\s+Non-executive\s+Director|"
    r"Chairman|Chief\s+Executive\s+Officer|Chief\s+Financial\s+Officer|Company\s+Secretary|"
    r"Joint\s+Company\s+Secretary|Sponsor\s+Representative|Controlling\s+Shareholder|"
    r"Contact|Author|Inventor|Employee|Signer|Signatory|Counsel|Partner|Manager|Adviser|Advisor|Auditor|Director)"
    rf"\s*[:：\-]?\s+(?:(?:Mr\.|Ms\.|Mrs\.|Dr\.|Prof\.)\s+)?({_EN_NAME_PART}(?:\s+{_EN_NAME_PART}){{1,2}})"
)
_EN_PERSON_STOPWORDS: Set[str] = {
    "the company", "the board", "the group", "hong kong", "stock exchange",
    "cayman islands", "united states", "new york", "listing rules", "company secretary",
    "executive director", "non executive", "joint sponsors", "sole sponsor",
}

# Address patterns: context-anchored + standalone PRC address + HK/EN office address
_ADDRESS_CONTEXT_RE = re.compile(
    r"(?:(?:住所地|注册地址|註冊地址|办公地址|辦公地址|通讯地址|通訊地址|联系地址|聯繫地址|收件地址|居住地址|送达地址|送達地址|主要营业地点|主要營業地點|地址|住所|住址)(?:[：:\s]{1,4}|在|位于|位於|为|為)|(?:坐落于|坐落於|坐落在|位于|位於|送达至|送達至|居住于|居住於|寄至|寄往|迁至|遷至))"
    r"([\u4e00-\u9fa5A-Za-z0-9号號楼樓室层層幢栋棟座单元單元路街巷镇鎮乡村鄉村区區县縣市省组組侧側道\-]{6,60}?)"
    r"(?=的|之|不动产|不動產|房屋|房产|房產|土地|物业|物業|车位|車位|仓库|倉庫|厂房|廠房|[，,。；;\n\r]|$|邮编|郵編|邮政编码|電話|电话|联系|聯繫|法定代表人|传真|傳真)"
)
_STANDALONE_ADDRESS_RE = re.compile(
    r"(?:[\u4e00-\u9fa5]{2,4}(?:省|自治区|特別行政區|特别行政区))?[\u4e00-\u9fa5]{2,5}(?:市|州)[\u4e00-\u9fa5]{2,5}(?:区|區|县|縣|市)"
    r"[\u4e00-\u9fa5A-Za-z0-9号號楼樓室层層幢栋棟座单元單元路街巷镇鎮乡村鄉村组組侧側道园区園區\-]{3,55}"
    r"(?:号|號|室|幢|栋|棟|楼|樓|层|層)"
    r"(?:[\u4e00-\u9fa5A-Za-z0-9号號楼樓室层層幢栋棟座单元單元\-]{0,20}(?:室|号|號|层|層|楼|樓|\d{2,5}))?"
)
_STANDALONE_ADDR_PREFIX_STRIP_RE = re.compile(
    r"^.*?(?:住所地|住址|住所|地址|位于|位於|坐落于|坐落於|坐落在|送达至|送達至|居住于|居住於|租住在|搬到了|迁至|遷至|寄至|寄往|改为|改為|所地|日在|方在)(?:在|于|於|至|为|為|系|係|[：:\s])*|"
    r"^(?:在|于|於|至|为|為|系|係|以|其|下|该|該|此|本|并|並|就|由|向|对|對|日|所|地|住|改|方)+"
)
_EN_ADDRESS_RE = re.compile(
    r"\b((?:Suite|Room|Unit|Flat|Floor|[A-Z][a-z]+\s+Chambers)\s*[A-Za-z0-9\-/]*,\s*[^.\n;]{6,110}?(?:Hong\s+Kong|Kowloon|New\s+Territories|British\s+Virgin\s+Islands|Cayman\s+Islands))"
    r"(?=[,.\n;]|$)",
    re.IGNORECASE,
)
_ADDRESS_UNIT_HINT_RE = re.compile(
    r"(?:号|號|室|幢|栋|棟|楼|樓|层|層|路|街|巷|村|组|組|镇|鎮|区|區|县|縣|座|单元|單元)"
)

_COMMON_SURNAMES: Set[str] = set(
    "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜"
    "戚谢邹喻柏水窦章云苏潘葛奚范彭郎鲁韦昌马苗凤花方俞任袁柳酆鲍史唐"
    "费廉岑薛雷贺倪汤滕殷罗毕郝邬安常乐于时傅皮卞齐康伍余元卜顾孟平黄"
    "和穆萧尹姚邵湛汪祁毛禹狄米贝明臧计伏成戴谈宋茅庞熊纪舒屈项祝董梁"
    "杜阮蓝闵席季麻强贾路娄危江童颜郭梅盛林刁钟徐邱骆高夏蔡田樊胡凌霍"
    "虞万支柯昝管卢莫经房裘缪干解应宗丁宣邓郁单杭洪包诸左石崔吉钮龚程"
    "嵇邢滑裴陆荣翁荀羊於惠甄曲家封芮羿储靳汲邴糜松井段富巫乌焦巴弓牧"
    "隗山谷车侯宓蓬全郗班仰秋仲伊宫宁仇栾暴甘钭厉戎祖武符刘景詹束龙叶"
    "幸司韶郜黎蓟薄印宿白怀蒲邰从鄂索咸籍赖卓蔺屠蒙池乔阴郁胥能苍双闻"
    "莘党翟谭贡劳逄姬申扶堵冉宰郦雍却璩桑桂濮牛寿通边扈燕冀郏浦尚农温"
    "别庄晏柴瞿阎充慕连茹习宦艾鱼容向古易慎戈廖庾终暨居衡步都耿满弘匡"
    "国文寇广禄阙东欧殳沃利蔚越夔隆师巩厍聂晁勾敖融冷訾辛阚那简饶空曾"
    "毋沙乜养鞠须丰巢关蒯相查后荆红游竺权逯盖益桓公万俟司马上官欧阳夏"
    "侯诸葛闻人东方赫连皇甫尉迟公羊澹台公冶宗政濮阳淳于单于太叔申屠公"
    "孙仲孙轩辕令狐钟离宇文长孙慕容鲜于闾丘司徒司空亓官司寇"
    + TC_SURNAMES
)


def is_valid_cn_id_card(code: str) -> bool:
    """Validate 18-digit Mainland China ID card using GB 11643-1999 checksum."""
    code = code.upper()
    if len(code) != 18 or not code[:17].isdigit():
        return False
    total = sum(int(code[i]) * _ID_WEIGHTS[i] for i in range(17))
    return code[17] == _ID_CHECK_CODES[total % 11]


def _clean_company_match(raw: str, start: int) -> tuple[str, int, int] | None:
    cleaned = raw.strip()
    if not cleaned:
        return None
    # Split multi-company conjunction ONLY right after an explicit entity suffix or role label
    conj_matches = list(_COMPANY_CONJ_SPLIT_RE.finditer(cleaned))
    if conj_matches:
        tail = cleaned[conj_matches[-1].end() :].strip()
        if len(tail) >= 4 and tail not in _BARE_COMPANY_SUFFIX_SET:
            cleaned = tail
    # Split at structural clause / label+copula boundaries
    clause_matches = list(_COMPANY_CLAUSE_SPLIT_RE.finditer(cleaned))
    if clause_matches:
        tail = cleaned[clause_matches[-1].end() :].strip()
        if len(tail) >= 4 and tail not in _BARE_COMPANY_SUFFIX_SET:
            cleaned = tail
    # Strip explicit leading legal roles/labels (never bare 和/与/为)
    while True:
        new_cleaned = _COMPANY_PREFIX_STRIP.sub("", cleaned)
        if new_cleaned == cleaned:
            break
        cleaned = new_cleaned
    cleaned = cleaned.lstrip(" \t\r\n：:、，,。；;（(“\"'")
    if len(cleaned) < 4 or cleaned in _BARE_COMPANY_SUFFIX_SET:
        return None
    if re.fullmatch(r"(?:本|该|某|贵|各|我|上述|目标|标|母|子|分|总|关联)?(?:公司|集团|银行|事务所|企业|研究院)", cleaned):
        return None
    if _GENERIC_COMPANY_PHRASE_RE.search(cleaned):
        return None
    offset = raw.find(cleaned)
    if offset < 0:
        return None
    return cleaned, start + offset, start + offset + len(cleaned)


def _clean_en_company_match(raw: str, start: int) -> tuple[str, int, int] | None:
    cleaned = raw.strip()
    # Split "Foo Holdings Limited and Bar Limited" ONLY after an entity suffix
    multi_matches = list(_EN_SPLIT_MULTI_RE.finditer(cleaned))
    if multi_matches:
        tail = cleaned[multi_matches[-1].end() :].strip()
        if len(tail) >= 6:
            cleaned = tail
    while True:
        new_cleaned = _EN_PREFIX_STRIP.sub("", cleaned)
        if new_cleaned == cleaned:
            break
        cleaned = new_cleaned
    cleaned = cleaned.strip(" ,;:")
    if len(cleaned) < 6:
        return None
    offset = raw.find(cleaned)
    if offset < 0:
        return None
    return cleaned, start + offset, start + offset + len(cleaned)


def _is_plausible_person_name(name: str, strict_surname: bool = False, allow_middle_dot: bool = False) -> bool:
    name = name.strip()
    if allow_middle_dot and "·" in name:
        parts = name.split("·")
        return len(parts) == 2 and all(1 <= len(p) <= 6 and re.fullmatch(r"[\u4e00-\u9fa5]+", p) for p in parts)
    if not (2 <= len(name) <= 4):
        return False
    if name in NON_PERSON_TERMS or name in NON_PERSON_PLACES:
        return False
    if len(name) == 3 and _NON_PERSON_3CHAR_SUFFIX_RE.search(name):
        return False
    if len(name) >= 3 and name[:2] in {
        "合同", "协议", "甲方", "乙方", "公司", "有限", "股份", "董事", "监事",
        "法律", "银行", "账户", "金额", "地址", "住所", "日期", "法定", "委托",
        "受托", "出让", "受让", "签署", "发行", "上市", "保荐", "独立", "执行",
    }:
        return False
    if not re.fullmatch(r"[\u4e00-\u9fa5·]{2,4}", name):
        return False
    if strict_surname and name[0] not in _COMMON_SURNAMES and name[:2] not in _COMMON_SURNAMES:
        return False
    return True


def _has_person_context(text: str, start: int, end: int) -> bool:
    left = text[max(0, start - 6) : start]
    right = text[end : end + 6]
    return bool(_PERSON_LEFT_CLUE_RE.search(left) or _PERSON_RIGHT_CLUE_RE.search(right))


def _evaluate_jieba_nr(
    word: str,
    dict_tag: str,
    dict_freq: int,
    text: str,
    abs_s: int,
    abs_e: int,
) -> Optional[str]:
    """Return confidence ('medium' or 'low') if a jieba `nr`/`nrfg` hit passes structural guards, else None."""
    if not _is_plausible_person_name(word, strict_surname=True):
        return None
    if _TOPONYM_AFTER_RE.match(text[abs_e:]):
        return None
    if word.endswith(("先生", "女士", "小姐")):
        return None
    # Reject 4-char idioms/nouns tagged nr (e.g. 沈默寡言/石沉大海) unless starts with a real compound surname
    if len(word) == 4 and word[:2] not in COMPOUND_SURNAMES:
        return None
    # Reject 3-char abstract/unit/tech/place nouns tagged nr (e.g. 单元格/安全性/成交量/平方米)
    if len(word) == 3 and _NON_PERSON_3CHAR_NOUN_SUFFIX_RE.search(word):
        return None

    # 1. Dict POS guard: reject words jieba itself knows are verbs/adverbs/adj/places/orgs/idioms/etc.
    if dict_tag in _NON_PERSON_DICT_TAGS and dict_freq >= 15:
        return None

    has_ctx = _has_person_context(text, abs_s, abs_e)

    # 2. Common high-frequency dict entries tagged nr (明白/文明/道德/权威/荣誉/文昌/和尚/王朝...)
    #    Require explicit person-clause context!
    if dict_tag in _NOUN_LIKE_TAGS and dict_freq >= 50:
        return "low" if has_ctx else None

    # 3. 2-char dict `n`/`nz`/`nr` entries with low-medium freq
    if len(word) == 2 and dict_tag in _NOUN_LIKE_TAGS and dict_freq >= 1:
        return "low" if has_ctx else None

    # 4. OOV 3-char surname+name (e.g. 朱婉仪 / 魏程雷 / 郑文博 / 晏晓彤 / 区建民): strong signal
    if len(word) == 3 and dict_freq == 0:
        return "medium"

    if has_ctx:
        return "medium"
    return "low"


def _resolve_overlaps(candidates: List[DetectedEntity]) -> List[DetectedEntity]:
    """Resolve overlapping spans by priority DESC, length DESC, start ASC."""
    if not candidates:
        return []
    ordered = sorted(
        candidates,
        key=lambda e: (
            -CATEGORY_PRIORITY.get(e.category, 0),
            -(e.end - e.start),
            e.start,
        ),
    )
    accepted: List[DetectedEntity] = []
    for cand in ordered:
        if any(not (cand.end <= ex.start or cand.start >= ex.end) for ex in accepted):
            continue
        accepted.append(cand)
    accepted.sort(key=lambda e: (e.start, e.end))
    return accepted


def reconcile_known_entities(
    all_entity_lists: Sequence[Sequence[DetectedEntity]],
) -> Tuple[Dict[str, EntityCategory], Dict[str, str]]:
    """Build document-level safe propagation table + canonical company trim map.

    - Only propagates `high` / `medium` confidence entities (or `low` entities seen >= 2x)
      so a single noisy unanchored guess can never poison the whole document.
    - Trims any longer COMPANY string `P + C` ending in a clean shorter COMPANY `C`
      whenever `P` contains a clause/label cue character.
    """
    counts: Counter[Tuple[EntityCategory, str]] = Counter()
    best_conf: Dict[Tuple[EntityCategory, str], str] = {}
    conf_rank = {"high": 3, "medium": 2, "low": 1}

    for ents in all_entity_lists:
        for ent in ents:
            if ent.category == EntityCategory.AMOUNT or len(ent.value) < 2:
                continue
            key = (ent.category, ent.value)
            counts[key] += 1
            prev = best_conf.get(key, "low")
            if conf_rank.get(ent.confidence, 1) > conf_rank.get(prev, 1):
                best_conf[key] = ent.confidence

    companies = sorted(
        {val for (cat, val) in counts if cat == EntityCategory.COMPANY and len(val) >= 5 and not val.isascii()},
        key=len,
    )
    company_trim_map: Dict[str, str] = {}
    for long_c in companies:
        for short_c in companies:
            if len(short_c) >= len(long_c):
                break
            if long_c.endswith(short_c):
                prefix = long_c[: -len(short_c)]
                if _CANON_PREFIX_CUE_RE.search(prefix):
                    company_trim_map[long_c] = short_c
                    break

    known: Dict[str, EntityCategory] = {}
    for (cat, val), cnt in counts.items():
        if cat == EntityCategory.COMPANY and val in company_trim_map:
            val = company_trim_map[val]
        conf = best_conf.get((cat, val), "low")
        if cat == EntityCategory.PERSON:
            if val in NON_PERSON_TERMS or val in NON_PERSON_PLACES:
                continue
            if conf == "low" and cnt < 2:
                continue
        elif conf == "low" and cnt < 2:
            continue
        known.setdefault(val, cat)

    return known, company_trim_map


def apply_reconciliation_to_entities(
    text: str,
    raw_entities: List[DetectedEntity],
    options: RedactionOptions,
    known_entities: Dict[str, EntityCategory],
    company_trim_map: Dict[str, str],
) -> List[DetectedEntity]:
    """Pass 2 merge: reuse Pass 1 cached detections + trim canonical companies + propagate known entities."""
    enabled: Set[EntityCategory] = set(options.categories)
    excluded: Set[str] = {v.strip() for v in options.excluded_values if v and v.strip()}
    use_whitelist = options.enable_whitelist

    candidates: List[DetectedEntity] = []
    for ent in raw_entities:
        if ent.category == EntityCategory.COMPANY and ent.value in company_trim_map:
            canon = company_trim_map[ent.value]
            diff = len(ent.value) - len(canon)
            if canon not in excluded:
                candidates.append(
                    ent.model_copy(update={"value": canon, "start": ent.start + diff, "source": "canonical_trim"})
                )
            continue
        candidates.append(ent)

    if known_entities:
        known_key = tuple(
            sorted(
                k
                for k, cat in known_entities.items()
                if len(k) >= 2
                and cat in enabled
                and cat != EntityCategory.AMOUNT
                and k not in excluded
                and not (use_whitelist and is_whitelisted_entity(k))
                and (cat != EntityCategory.PERSON or (k not in NON_PERSON_TERMS and k not in NON_PERSON_PLACES))
            )
        )
        known_re = _compile_terms_regex(known_key, ascii_boundary=True)
        if known_re is not None:
            protected_spans = _compute_protected_spans(text, use_whitelist)
            for m in known_re.finditer(text):
                val = m.group(0)
                cat = known_entities[val]
                s, e = m.start(0), m.end(0)
                if cat == EntityCategory.PERSON and _TOPONYM_AFTER_RE.match(text[e:]):
                    continue
                if any(not (e <= ps or s >= pe) for ps, pe in protected_spans):
                    continue
                candidates.append(
                    DetectedEntity(
                        category=cat,
                        value=val,
                        start=s,
                        end=e,
                        source="known_propagation",
                        confidence="high",
                    )
                )

    return _resolve_overlaps(candidates)


def _compute_protected_spans(text: str, use_whitelist: bool) -> List[tuple[int, int]]:
    protected_spans: List[tuple[int, int]] = []
    has_cjk = bool(_HAS_CJK_RE.search(text))
    if has_cjk:
        for m in _STATUTE_BOOK_RE.finditer(text):
            protected_spans.append((m.start(), m.end()))
    if use_whitelist:
        if has_cjk:
            if _WHITELIST_CJK_RE is not None:
                for m in _WHITELIST_CJK_RE.finditer(text):
                    protected_spans.append((m.start(), m.end()))
            for m in _JUDICIAL_WHITELIST_RE.finditer(text):
                protected_spans.append((m.start(), m.end()))
        if _WHITELIST_ASCII_RE is not None:
            for m in _WHITELIST_ASCII_RE.finditer(text):
                protected_spans.append((m.start(), m.end()))
    return protected_spans


def detect_entities(
    text: str,
    options: RedactionOptions | None = None,
    context_hint: str = "",
    extra_aliases: Optional[Dict[str, str]] = None,
    known_entities: Optional[Dict[str, EntityCategory]] = None,
) -> List[DetectedEntity]:
    """Detect sensitive entities in text according to RedactionOptions."""
    if not text:
        return []
    opts = options or RedactionOptions()
    enabled: Set[EntityCategory] = set(opts.categories)
    excluded: Set[str] = {v.strip() for v in opts.excluded_values if v and v.strip()}
    use_whitelist = opts.enable_whitelist
    has_cjk = bool(_HAS_CJK_RE.search(text))

    protected_spans = _compute_protected_spans(text, use_whitelist)
    candidates: List[DetectedEntity] = []

    def _allowed(val: str) -> bool:
        if val in excluded:
            return False
        if use_whitelist and is_whitelisted_entity(val):
            return False
        return True

    def _overlaps_protected(s: int, e: int) -> bool:
        return any(not (e <= ps or s >= pe) for ps, pe in protected_spans)

    # 1. Custom terms
    if opts.custom_terms and EntityCategory.CUSTOM in enabled:
        terms_key = tuple(sorted({t.strip() for t in opts.custom_terms if t and t.strip() and t.strip() not in excluded}))
        custom_re = _compile_terms_regex(terms_key, ascii_boundary=False)
        if custom_re is not None:
            for m in custom_re.finditer(text):
                candidates.append(
                    DetectedEntity(
                        category=EntityCategory.CUSTOM,
                        value=m.group(0),
                        start=m.start(),
                        end=m.end(),
                        source="custom",
                        confidence="high",
                    )
                )

    # 2. Validated 18-digit Mainland ID card + labeled typo'd 18-char ID card (prevents USCC mislabel!)
    if EntityCategory.ID_CARD in enabled:
        for m in _ID_CARD_RE.finditer(text):
            val = m.group(1)
            if val not in excluded and is_valid_cn_id_card(val):
                candidates.append(
                    DetectedEntity(category=EntityCategory.ID_CARD, value=val, start=m.start(1), end=m.end(1), source="regex+checksum")
                )
        for m in _ID_CARD_LABELED_RE.finditer(text):
            val = m.group(1)
            if val not in excluded:
                candidates.append(
                    DetectedEntity(category=EntityCategory.ID_CARD, value=val, start=m.start(1), end=m.end(1), source="labeled_id_card")
                )

    # 3. HKID (with/without parens), Passport, Macau/Taiwan Return Permit
    if EntityCategory.HK_PASSPORT_ID in enabled:
        for m in _HKID_RE.finditer(text):
            val = m.group(1).strip()
            if val not in excluded:
                candidates.append(
                    DetectedEntity(category=EntityCategory.HK_PASSPORT_ID, value=val, start=m.start(1), end=m.end(1), source="regex_hkid")
                )
        for pat, src in (
            (_HKID_NO_PAREN_RE, "context_hkid"),
            (_MACAU_PERMIT_RE, "context_macau_permit"),
            (_TAIWAN_PERMIT_RE, "context_taiwan_permit"),
            (_PASSPORT_CONTEXT_RE, "context_passport"),
        ):
            for m in pat.finditer(text):
                val = m.group(1).strip()
                if val not in excluded and any(ch.isdigit() for ch in val):
                    candidates.append(
                        DetectedEntity(category=EntityCategory.HK_PASSPORT_ID, value=val, start=m.start(1), end=m.end(1), source=src)
                    )

    # 4. USCC
    if EntityCategory.USCC in enabled:
        for m in _USCC_RE.finditer(text):
            val = m.group(1)
            if val not in excluded:
                candidates.append(
                    DetectedEntity(category=EntityCategory.USCC, value=val, start=m.start(1), end=m.end(1), source="regex")
                )

    # 5. Case Numbers (PRC + HK)
    if EntityCategory.CASE_NUMBER in enabled:
        for pat in (_PRC_CASE_RE, _HK_CASE_RE):
            for m in pat.finditer(text):
                val = m.group(0).strip()
                if val not in excluded:
                    candidates.append(
                        DetectedEntity(category=EntityCategory.CASE_NUMBER, value=val, start=m.start(0), end=m.end(0), source="regex_case")
                    )

    # 6. IP / Patent / Trademark / Software Copyright / Real Estate Certificate Numbers
    if EntityCategory.IP_CERT_NO in enabled:
        for pat in (_PATENT_RE, _SOFT_COPYRIGHT_RE, _REAL_ESTATE_CERT_RE):
            for m in pat.finditer(text):
                val = m.group(0).strip()
                if val not in excluded:
                    candidates.append(
                        DetectedEntity(category=EntityCategory.IP_CERT_NO, value=val, start=m.start(0), end=m.end(0), source="regex_cert")
                    )
        for m in _TRADEMARK_RE.finditer(text):
            val = m.group(1).strip()
            if val not in excluded:
                candidates.append(
                    DetectedEntity(category=EntityCategory.IP_CERT_NO, value=val, start=m.start(1), end=m.end(1), source="context_trademark")
                )

    # 6b. Lawyer practice license number
    if EntityCategory.LAWYER_LICENSE in enabled:
        for m in _LAWYER_LICENSE_RE.finditer(text):
            val = m.group(1).strip()
            if val not in excluded:
                candidates.append(
                    DetectedEntity(category=EntityCategory.LAWYER_LICENSE, value=val, start=m.start(1), end=m.end(1), source="context_lawyer_license")
                )

    # 6c. PRC license plate (require >= 1 digit to avoid random uppercase words after province chars)
    if EntityCategory.LICENSE_PLATE in enabled:
        for m in _LICENSE_PLATE_RE.finditer(text):
            val = m.group(1).strip()
            if val not in excluded and any(ch.isdigit() for ch in val[2:]):
                candidates.append(
                    DetectedEntity(category=EntityCategory.LICENSE_PLATE, value=val, start=m.start(1), end=m.end(1), source="regex_plate")
                )

    # 7. Email
    if EntityCategory.EMAIL in enabled and "@" in text:
        for m in _EMAIL_RE.finditer(text):
            val = m.group(1)
            if val not in excluded:
                candidates.append(
                    DetectedEntity(category=EntityCategory.EMAIL, value=val, start=m.start(1), end=m.end(1), source="regex")
                )

    # 8. Bank account (inline label OR adjacent table-cell hint OR IBAN)
    if EntityCategory.BANK_ACCOUNT in enabled:
        for m in _BANK_CONTEXT_RE.finditer(text):
            raw = m.group(1).strip()
            digits_only = re.sub(r"[\s-]", "", raw)
            if 12 <= len(digits_only) <= 22 and raw not in excluded:
                candidates.append(
                    DetectedEntity(category=EntityCategory.BANK_ACCOUNT, value=raw, start=m.start(1), end=m.end(1), source="context_regex")
                )
        for m in _IBAN_RE.finditer(text):
            raw = m.group(1).strip()
            if raw not in excluded and sum(c.isdigit() for c in raw) >= 6:
                candidates.append(
                    DetectedEntity(category=EntityCategory.BANK_ACCOUNT, value=raw, start=m.start(1), end=m.end(1), source="regex_iban")
                )
        if context_hint and _BANK_LABEL_HINT_RE.search(context_hint):
            for m in _STANDALONE_BANK_RE.finditer(text):
                raw = m.group(1).strip()
                digits_only = re.sub(r"[\s-]", "", raw)
                if 12 <= len(digits_only) <= 22 and raw not in excluded:
                    candidates.append(
                        DetectedEntity(category=EntityCategory.BANK_ACCOUNT, value=raw, start=m.start(1), end=m.end(1), source="cell_hint_regex")
                    )

    # 9. Phone / mobile (incl. extensions; full match includes ext. suffix)
    if EntityCategory.PHONE in enabled:
        for m in _PHONE_RE.finditer(text):
            val = m.group(0).strip()
            if val not in excluded:
                candidates.append(
                    DetectedEntity(category=EntityCategory.PHONE, value=val, start=m.start(0), end=m.end(0), source="regex")
                )

    # 10. Amount / shares (optional)
    if EntityCategory.AMOUNT in enabled:
        for m in _AMOUNT_RE.finditer(text):
            val = m.group(0).strip()
            if val not in excluded:
                candidates.append(
                    DetectedEntity(category=EntityCategory.AMOUNT, value=val, start=m.start(0), end=m.end(0), source="regex")
                )

    # 11. Company / institution names (Chinese + English/offshore)
    if EntityCategory.COMPANY in enabled:
        if has_cjk:
            for m in _COMPANY_SUFFIX_RE.finditer(text):
                cleaned = _clean_company_match(m.group(1), m.start(1))
                if not cleaned:
                    continue
                val, s, e = cleaned
                # Strip a leading conjunction (与/和/及/與) ONLY when immediately preceded by an earlier
                # entity suffix or role label in the full text (never truncates brands like 和信/协和/仁和!)
                if val[0] in ("与", "和", "及", "與") and len(val) >= 5:
                    prev_ctx = text[max(0, s - 12) : s]
                    if re.search(
                        r"(?:有限公司|股份有限公司|有限责任公司|合伙企业|律师事务所|会计师事务所|集团|銀行|银行|研究院|甲方|乙方|丙方|丁方|原告|被告|申请人|被申请人|出让方|受让方|委托人|受托人|另|并|並)$",
                        prev_ctx,
                    ):
                        val = val[1:]
                        s += 1
                if not _allowed(val):
                    continue
                candidates.append(
                    DetectedEntity(category=EntityCategory.COMPANY, value=val, start=s, end=e, source="lexicon_regex", confidence="high")
                )
            for m in _GROUP_NAMED_RE.finditer(text):
                cleaned = _clean_company_match(m.group(1), m.start(1))
                if not cleaned:
                    continue
                val, s, e = cleaned
                if len(val) >= 5 and _allowed(val):
                    candidates.append(
                        DetectedEntity(category=EntityCategory.COMPANY, value=val, start=s, end=e, source="group_named_regex", confidence="high")
                    )
        for m in _EN_COMPANY_RE.finditer(text):
            cleaned = _clean_en_company_match(m.group(1), m.start(1))
            if not cleaned:
                continue
            val, s, e = cleaned
            if not _allowed(val):
                continue
            candidates.append(
                DetectedEntity(category=EntityCategory.COMPANY, value=val, start=s, end=e, source="en_company_regex", confidence="high")
            )

    # 12. Extracted defined aliases
    if extra_aliases and EntityCategory.DEFINED_ALIAS in enabled:
        alias_key = tuple(sorted(a for a in extra_aliases.keys() if _allowed(a)))
        alias_re = _compile_terms_regex(alias_key, ascii_boundary=True)
        if alias_re is not None:
            for m in alias_re.finditer(text):
                candidates.append(
                    DetectedEntity(category=EntityCategory.DEFINED_ALIAS, value=m.group(0), start=m.start(0), end=m.end(0), source="defined_alias", confidence="high")
                )

    # 13. Address (context-anchored + standalone PRC + HK/EN office)
    if EntityCategory.ADDRESS in enabled:
        if has_cjk:
            for m in _ADDRESS_CONTEXT_RE.finditer(text):
                val = m.group(1).strip()
                if len(val) < 6 or val in excluded or not _ADDRESS_UNIT_HINT_RE.search(val):
                    continue
                if val.endswith(("有限公司", "律师事务所", "会计师事务所", "行业", "前列", "地位", "市场")):
                    continue
                candidates.append(
                    DetectedEntity(category=EntityCategory.ADDRESS, value=val, start=m.start(1), end=m.end(1), source="context_regex", confidence="high")
                )
            for m in _STANDALONE_ADDRESS_RE.finditer(text):
                raw_val = m.group(0).strip()
                val = _STANDALONE_ADDR_PREFIX_STRIP_RE.sub("", raw_val).strip()
                if len(val) < 8 or val in excluded:
                    continue
                offset = raw_val.find(val)
                if offset < 0:
                    continue
                candidates.append(
                    DetectedEntity(
                        category=EntityCategory.ADDRESS,
                        value=val,
                        start=m.start(0) + offset,
                        end=m.start(0) + offset + len(val),
                        source="standalone_addr_regex",
                        confidence="high",
                    )
                )
        for m in _EN_ADDRESS_RE.finditer(text):
            val = m.group(1).strip()
            if val not in excluded:
                candidates.append(
                    DetectedEntity(category=EntityCategory.ADDRESS, value=val, start=m.start(1), end=m.end(1), source="en_addr_regex", confidence="high")
                )

    # 14. Person names (Tier 1 high-confidence anchors + Tier 2 confidence-gated jieba_nr)
    if EntityCategory.PERSON in enabled:
        if has_cjk:
            for m in _PERSON_CONTEXT_RE.finditer(text):
                val = m.group(1).strip()
                if val not in excluded and _is_plausible_person_name(val, strict_surname=False, allow_middle_dot=True):
                    candidates.append(
                        DetectedEntity(category=EntityCategory.PERSON, value=val, start=m.start(1), end=m.end(1), source="context_regex", confidence="high")
                    )

            for m in _PERSON_NO_COLON_CONTEXT_RE.finditer(text):
                val = m.group(1).strip()
                if val in excluded or not _is_plausible_person_name(val, strict_surname=True):
                    continue
                # Reject common verbs/nouns mis-anchored by role keywords (e.g. 申请人支出 / 被告全部反诉)
                jieba_mod, pseg_mod = _get_jieba()
                d_tag = pseg_mod.dt.word_tag_tab.get(val, "") if hasattr(pseg_mod, "dt") else ""
                d_freq = int(jieba_mod.dt.FREQ.get(val, 0) or 0)
                if d_tag in _NON_PERSON_DICT_TAGS and d_freq >= 15:
                    continue
                if val.endswith(("反", "诉", "请", "求", "权", "责", "费", "金")):
                    continue
                if val.startswith(("全部", "部分", "上述", "所有", "本案", "相关")):
                    continue
                candidates.append(
                    DetectedEntity(category=EntityCategory.PERSON, value=val, start=m.start(1), end=m.end(1), source="context_no_colon", confidence="high")
                )

            # Honorific-anchored full names (strips 先生/女士/小姐 cleanly)
            for m in _HONORIFIC_FULLNAME_RE.finditer(text):
                val = m.group(1).strip()
                if val not in excluded and _is_plausible_person_name(val, strict_surname=True):
                    candidates.append(
                        DetectedEntity(category=EntityCategory.PERSON, value=val, start=m.start(1), end=m.end(1), source="honorific_anchor", confidence="medium")
                    )

        for pat in (_EN_PERSON_TITLE_RE, _EN_PERSON_ROLE_RE):
            for m in pat.finditer(text):
                val = m.group(1).strip()
                if val in excluded or val.lower() in _EN_PERSON_STOPWORDS:
                    continue
                candidates.append(
                    DetectedEntity(category=EntityCategory.PERSON, value=val, start=m.start(1), end=m.end(1), source="en_person_regex", confidence="high")
                )

        if has_cjk:
            for cm in _CJK_CHUNK_RE.finditer(text):
                base = cm.start()
                for word, rel_s, rel_e, dict_tag, dict_freq in _nr_in_chunk(cm.group(0)):
                    if word in excluded:
                        continue
                    abs_s = base + rel_s
                    abs_e = base + rel_e
                    conf = _evaluate_jieba_nr(word, dict_tag, dict_freq, text, abs_s, abs_e)
                    if conf is None:
                        continue
                    candidates.append(
                        DetectedEntity(
                            category=EntityCategory.PERSON,
                            value=word,
                            start=abs_s,
                            end=abs_e,
                            source="jieba_nr",
                            confidence=conf,
                        )
                    )

    # 15. Optional direct propagation when caller passes known_entities
    if known_entities:
        known_key = tuple(
            sorted(
                k
                for k, cat in known_entities.items()
                if len(k) >= 2
                and cat in enabled
                and cat != EntityCategory.AMOUNT
                and _allowed(k)
                and (cat != EntityCategory.PERSON or (k not in NON_PERSON_TERMS and k not in NON_PERSON_PLACES))
            )
        )
        known_re = _compile_terms_regex(known_key, ascii_boundary=True)
        if known_re is not None:
            for m in known_re.finditer(text):
                val = m.group(0)
                cat = known_entities[val]
                if cat == EntityCategory.PERSON and _TOPONYM_AFTER_RE.match(text[m.end() :]):
                    continue
                candidates.append(
                    DetectedEntity(category=cat, value=val, start=m.start(0), end=m.end(0), source="known_propagation", confidence="high")
                )

    return [
        ent
        for ent in _resolve_overlaps(candidates)
        if ent.category == EntityCategory.CUSTOM or not _overlaps_protected(ent.start, ent.end)
    ]
