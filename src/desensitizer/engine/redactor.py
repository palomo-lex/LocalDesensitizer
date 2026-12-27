"""Deterministic redaction session and reversible restoration utilities."""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timezone
from typing import Dict, List, Tuple

from desensitizer import __version__
from desensitizer.models import (
    CATEGORY_ASCII_PREFIX,
    CATEGORY_LABELS,
    CATEGORY_PLACEHOLDER_PREFIX,
    DetectedEntity,
    EntityCategory,
    EntityGroup,
    MappingEntry,
    MappingTable,
    RedactionStrategy,
)


def format_delivery_mask(category: EntityCategory, value: str) -> str:
    """Format an irreversible human-readable mask suitable for external delivery."""
    v = value.strip()
    if not v:
        return "****"
    if category == EntityCategory.PERSON:
        if "\u4e00" <= v[0] <= "\u9fa5":
            return f"{v[0]}某"
        return f"{v[0]}***"
    if category == EntityCategory.PHONE:
        return f"{v[:3]}****{v[-4:]}" if len(v) >= 8 else "****"
    if category == EntityCategory.ID_CARD:
        return f"{v[:6]}********{v[-4:]}" if len(v) >= 14 else "****"
    if category == EntityCategory.HK_PASSPORT_ID:
        return f"{v[:2]}****{v[-2:]}" if len(v) >= 6 else "****"
    if category == EntityCategory.BANK_ACCOUNT:
        return f"{v[:4]}********{v[-4:]}" if len(v) >= 10 else "****"
    if category == EntityCategory.USCC:
        return f"{v[:4]}**********{v[-4:]}" if len(v) >= 12 else "****"
    if category == EntityCategory.EMAIL:
        return f"{v[0]}***@***" if "@" in v else "***"
    if category == EntityCategory.COMPANY:
        for suffix in (
            "股份有限公司",
            "有限责任公司",
            "有限責任公司",
            "律师事务所",
            "律師事務所",
            "会计师事务所",
            "會計師事務所",
            "有限合伙企业",
            "有限合夥企業",
            "合伙企业",
            "合夥企業",
            "有限公司",
        ):
            if v.endswith(suffix):
                return f"某{suffix}"
        for en_suf in ("Holdings Limited", "Group Limited", "Limited", "Ltd.", "Inc.", "LLC", "LLP"):
            if v.endswith(en_suf):
                return f"*** {en_suf}"
        return "某企业"
    if category == EntityCategory.ADDRESS:
        return f"{v[:3]}****" if len(v) >= 6 else "****"
    return "****"


def _index_to_letter(idx: int) -> str:
    """1 -> A, 2 -> B, ..., 26 -> Z, 27 -> AA."""
    result = []
    n = idx
    while n > 0:
        n, rem = divmod(n - 1, 26)
        result.append(chr(ord("A") + rem))
    return "".join(reversed(result))


def _canonical_dedup_key(category: EntityCategory, value: str) -> str:
    """Normalize equivalent surface forms so identical phones/emails share one placeholder."""
    v = value.strip()
    if category == EntityCategory.EMAIL:
        return f"EMAIL::{v.lower()}"
    if category == EntityCategory.PHONE:
        digits = re.sub(r"\D", "", v)
        if digits.startswith("86") and len(digits) == 13:
            digits = digits[2:]
        if len(digits) >= 7:
            return f"PHONE::{digits}"
    return f"{category.value}::{v}"


class RedactionSession:
    """Maintains consistent value -> placeholder/mask mappings across a document or batch."""

    def __init__(self, strategy: RedactionStrategy = RedactionStrategy.PLACEHOLDER) -> None:
        self.strategy = strategy
        self._value_to_entry: Dict[str, MappingEntry] = {}
        self._canon_to_ph: Dict[str, Tuple[str, str]] = {}
        self._category_counters: Counter[EntityCategory] = Counter()
        self.total_hits: int = 0

    def get_or_assign(self, category: EntityCategory, value: str, count_hit: bool = True) -> MappingEntry:
        if value in self._value_to_entry:
            entry = self._value_to_entry[value]
            if count_hit:
                entry.count += 1
                self.total_hits += 1
            return entry

        canon_key = _canonical_dedup_key(category, value)
        if canon_key in self._canon_to_ph:
            placeholder, ascii_placeholder = self._canon_to_ph[canon_key]
        elif self.strategy == RedactionStrategy.DELIVERY_MASK:
            placeholder = format_delivery_mask(category, value)
            ascii_placeholder = "***"
            self._canon_to_ph[canon_key] = (placeholder, ascii_placeholder)
        else:
            self._category_counters[category] += 1
            idx = self._category_counters[category]
            cn_prefix = CATEGORY_PLACEHOLDER_PREFIX[category]
            ascii_prefix = CATEGORY_ASCII_PREFIX[category]

            if category == EntityCategory.COMPANY:
                suffix = _index_to_letter(idx)
                placeholder = f"[{cn_prefix}{suffix}]"
                ascii_placeholder = f"[{ascii_prefix}-{suffix}]"
            else:
                placeholder = f"[{cn_prefix}{idx}]"
                ascii_placeholder = f"[{ascii_prefix}-{idx}]"
            self._canon_to_ph[canon_key] = (placeholder, ascii_placeholder)

        entry = MappingEntry(
            placeholder=placeholder,
            ascii_placeholder=ascii_placeholder,
            category=category,
            original=value,
            count=1 if count_hit else 0,
        )
        self._value_to_entry[value] = entry
        if count_hit:
            self.total_hits += 1
        return entry

    def redact_text(
        self,
        text: str,
        entities: List[DetectedEntity],
        use_ascii: bool = False,
    ) -> str:
        """Assign placeholders left-to-right for natural numbering, then replace right-to-left."""
        if not entities or not text:
            return text
        ordered = sorted(entities, key=lambda e: e.start)
        tags: List[Tuple[int, int, str]] = []
        for ent in ordered:
            entry = self.get_or_assign(ent.category, ent.value, count_hit=True)
            tag = entry.ascii_placeholder if use_ascii else entry.placeholder
            tags.append((ent.start, ent.end, tag))
        out = text
        for start, end, tag in reversed(tags):
            out = out[:start] + tag + out[end:]
        return out

    def get_entries(self) -> List[MappingEntry]:
        return list(self._value_to_entry.values())

    def get_category_counts(self) -> Dict[str, int]:
        counts: Counter[str] = Counter()
        for entry in self._value_to_entry.values():
            if entry.count > 0:
                counts[CATEGORY_LABELS[entry.category]] += entry.count
        return dict(counts)

    def get_entity_groups(self) -> List[EntityGroup]:
        return [
            EntityGroup(
                category=entry.category,
                category_label=CATEGORY_LABELS[entry.category],
                value=entry.original,
                count=entry.count,
                placeholder=entry.placeholder,
            )
            for entry in self._value_to_entry.values()
        ]

    def build_mapping_table(self, source_filename: str, source_sha256: str) -> MappingTable:
        return MappingTable(
            version=__version__,
            created_at=datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            source_filename=source_filename,
            source_sha256=source_sha256,
            entries=self.get_entries(),
        )


def build_restore_pairs(mapping: MappingTable) -> List[Tuple[str, str]]:
    """Build (placeholder, original) pairs sorted longest-first to avoid prefix collisions."""
    pairs: List[Tuple[str, str]] = []
    for entry in mapping.entries:
        if entry.placeholder:
            pairs.append((entry.placeholder, entry.original))
        if entry.ascii_placeholder and entry.ascii_placeholder != entry.placeholder:
            pairs.append((entry.ascii_placeholder, entry.original))
    pairs.sort(key=lambda item: len(item[0]), reverse=True)
    return pairs


def find_restore_spans(text: str, pairs: List[Tuple[str, str]]) -> List[Tuple[int, int, str]]:
    """Find non-overlapping (start, end, original) replacement spans for placeholders in text."""
    reps: List[Tuple[int, int, str]] = []
    occupied = [False] * len(text)
    for ph, original in pairs:
        start = 0
        while True:
            idx = text.find(ph, start)
            if idx == -1:
                break
            end = idx + len(ph)
            if not any(occupied[idx:end]):
                reps.append((idx, end, original))
                for i in range(idx, end):
                    occupied[i] = True
            start = end
    return reps


def restore_text(text: str, mapping: MappingTable) -> Tuple[str, int]:
    """Restore placeholders (Chinese or ASCII) back to original values."""
    if not text or not mapping.entries:
        return text, 0
    pairs = build_restore_pairs(mapping)
    restored = text
    total_replacements = 0
    for placeholder, original in pairs:
        occurrences = restored.count(placeholder)
        if occurrences:
            restored = restored.replace(placeholder, original)
            total_replacements += occurrences
    return restored, total_replacements
