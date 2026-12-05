"""Public data contracts for electronic component query tokenization."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class TokenKind(str, Enum):
    """Semantic category assigned to each segmented component token."""

    MPN_CORE = "MPN_CORE"
    CAPACITANCE = "CAPACITANCE"
    RESISTANCE = "RESISTANCE"
    INDUCTANCE = "INDUCTANCE"
    VOLTAGE = "VOLTAGE"
    TOLERANCE = "TOLERANCE"
    TEMP_RANGE = "TEMP_RANGE"
    TEMP_GRADE = "TEMP_GRADE"
    PACKAGE = "PACKAGE"
    DIELECTRIC = "DIELECTRIC"
    CURRENT = "CURRENT"
    POWER = "POWER"
    CJK_CATEGORY = "CJK_CATEGORY"
    DELIMITER = "DELIMITER"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class TokenizerConfig:
    """Configuration controlling query truncation and zero-width handling."""

    max_query_chars: int = 512
    strip_zero_width: bool = True
    preserve_delimiters: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "TokenizerConfig":
        if not data:
            return cls()
        return cls(
            max_query_chars=max(16, int(data.get("max_query_chars", 512))),
            strip_zero_width=bool(data.get("strip_zero_width", True)),
            preserve_delimiters=bool(data.get("preserve_delimiters", False)),
        )


@dataclass(frozen=True)
class CharAlignment:
    """Maps one normalized character back to its original codepoint and UTF-8 byte span."""

    norm_char: str
    orig_char_start: int
    orig_char_end: int
    orig_byte_start: int
    orig_byte_end: int


@dataclass(frozen=True)
class PartToken:
    """Single token segmented from a BOM query with exact source spans."""

    index: int
    raw_surface: str
    normalized_text: str
    kind: TokenKind
    char_start: int
    char_end: int
    byte_start: int
    byte_end: int
    contains_cjk: bool = False
    was_fullwidth: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "raw_surface": self.raw_surface,
            "normalized_text": self.normalized_text,
            "kind": self.kind.value,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "byte_start": self.byte_start,
            "byte_end": self.byte_end,
            "contains_cjk": self.contains_cjk,
            "was_fullwidth": self.was_fullwidth,
        }


@dataclass(frozen=True)
class TokenizationResult:
    """Complete tokenization output including alignment diagnostics and truncation flags."""

    raw_query: str
    canonical_stream: str
    tokens: tuple[PartToken, ...] = field(default_factory=tuple)
    truncated: bool = False
    stripped_zero_width_count: int = 0
    total_utf8_bytes: int = 0
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_query": self.raw_query,
            "canonical_stream": self.canonical_stream,
            "tokens": [tok.to_dict() for tok in self.tokens],
            "truncated": self.truncated,
            "stripped_zero_width_count": self.stripped_zero_width_count,
            "total_utf8_bytes": self.total_utf8_bytes,
            "warnings": list(self.warnings),
        }
