"""Character-aligned multi-byte/fullwidth tokenizer for electronic part queries."""

from __future__ import annotations

import re
import unicodedata

from .contracts import (
    CharAlignment,
    PartToken,
    TokenizationResult,
    TokenizerConfig,
    TokenKind,
)

ZERO_WIDTH_CHARS = frozenset({"\u200b", "\u200c", "\u200d", "\ufeff", "\u2060"})

LIGATURE_MAP: dict[str, str] = {
    "℃": "C",
    "℉": "F",
    "㎌": "uF",
    "㎋": "nF",
    "㎊": "pF",
    "㏀": "kOHM",
    "㏁": "MOHM",
    "Ω": "OHM",
    "Ω": "OHM",
    "μ": "u",
    "µ": "u",
    "±": "+-",
    "～": "~",
    "—": "-",
    "－": "-",
    "／": "/",
    "（": "(",
    "）": ")",
    "，": ",",
    "；": ";",
    "：": ":",
    "　": " ",
}

DELIMITER_CHARS = frozenset({" ", "\t", "\n", "\r", "/", ",", ";", "|", "(", ")", "[", "]", "{", "}", ":"})

CJK_CATEGORY_WORDS = (
    "贴片电容", "陶瓷电容", "电解电容", "钽电容", "电容",
    "贴片电阻", "精密电阻", "采样电阻", "电阻",
    "功率电感", "叠层电感", "磁珠", "电感",
    "运放", "放大器", "稳压", "逻辑门", "单片机", "晶振", "二极管", "三极管", "场效应管",
)

TEMP_RANGE_RE = re.compile(r"^-?\d{1,3}(?:C)?(?:~|-)\+?\d{1,3}C?$", re.IGNORECASE)
CAP_RE = re.compile(r"^(?:\d+(?:\.\d+)?(?:p|n|u|m)f|\d+p\d+|\d+n\d+|\d+u\d+)$", re.IGNORECASE)
RES_RE = re.compile(
    r"^(?:\d+(?:\.\d+)?(?:m|k|K|M|G)?(?:OHM|ohm|Ohm|R|r)|\d+[rRkKmM]\d+|\d+(?:\.\d+)?[kK])$"
)
IND_RE = re.compile(r"^(?:\d+(?:\.\d+)?(?:n|u|m)h|\d+r\d+h?)$", re.IGNORECASE)
VOLT_RE = re.compile(r"^\d+(?:\.\d+)?(?:m|k)?v$", re.IGNORECASE)
CURR_RE = re.compile(r"^\d+(?:\.\d+)?(?:u|m)?a$", re.IGNORECASE)
POWER_RE = re.compile(r"^(?:\d+(?:\.\d+)?(?:m)?w|\d+/\d+w)$", re.IGNORECASE)
TOL_RE = re.compile(r"^(?:\+-)?\d+(?:\.\d+)?%$")
DIELECTRIC_SET = frozenset({"X7R", "X5R", "X7S", "X7T", "X8R", "C0G", "NP0", "Y5V", "Z5U", "U2J"})
PACKAGE_RE = re.compile(
    r"^(?:01005|0201|0402|0603|0805|1206|1210|1812|2010|2512|"
    r"0603M|1005M|1608M|2012M|3216M|3225M|6332M|"
    r"SOP-?\d+|SOIC-?\d+|SO-?\d+|SSOP-?\d+|TSSOP-?\d+|MSOP-?\d+|"
    r"LQFP-?\d+|TQFP-?\d+|QFP-?\d+|QFN-?\d+|DFN-?\d+|MLF-?\d+|BGA-?\d+|"
    r"SOT-?23(?:-\d+)?|SOT-?223|SOT-?89|DIP-?\d+|PDIP-?\d+|TO-?220[A-Z]*|TO-?252|TO-?263|DO-?214[A-Z]*)$",
    re.IGNORECASE,
)
TEMP_GRADE_RE = re.compile(
    r"^(?:AEC-?Q100|AEC-?Q200|AUTOMOTIVE|INDUSTRIAL|COMMERCIAL|MILITARY|车规|工业级|商业级|军品)$",
    re.IGNORECASE,
)
TOL_LETTER_SET = frozenset({"B", "C", "D", "F", "G", "J", "K", "M", "Z"})


def _is_cjk_char(ch: str) -> bool:
    code = ord(ch)
    return (
        0x4E00 <= code <= 0x9FFF
        or 0x3400 <= code <= 0x4DBF
        or 0xF900 <= code <= 0xFAFF
    )


def _is_fullwidth_char(ch: str) -> bool:
    return unicodedata.east_asian_width(ch) == "F" or ch in LIGATURE_MAP


def build_char_alignment(raw_query: str, config: TokenizerConfig) -> tuple[str, list[CharAlignment], bool, int, int]:
    """Normalize fullwidth/ligature characters while recording exact original codepoint and byte offsets.

    Solving TRAP-45: Every emitted normalized character points back to its exact
    [orig_char_start, orig_char_end) and [orig_byte_start, orig_byte_end) span in raw_query.
    """
    truncated = len(raw_query) > config.max_query_chars
    working = raw_query[: config.max_query_chars]
    alignments: list[CharAlignment] = []
    norm_chars: list[str] = []
    stripped_zw = 0
    byte_cursor = 0

    for char_idx, ch in enumerate(working):
        ch_bytes = len(ch.encode("utf-8"))
        byte_start = byte_cursor
        byte_end = byte_cursor + ch_bytes
        byte_cursor = byte_end

        if config.strip_zero_width and ch in ZERO_WIDTH_CHARS:
            stripped_zw += 1
            continue
        if ord(ch) < 32 and ch not in ("\t", "\n", "\r"):
            continue

        if ch in LIGATURE_MAP:
            mapped = LIGATURE_MAP[ch]
        elif 0xFF01 <= ord(ch) <= 0xFF5E:
            mapped = chr(ord(ch) - 0xFEE0)
        elif ch == "\u3000":
            mapped = " "
        else:
            mapped = ch

        for out_ch in mapped:
            norm_chars.append(out_ch)
            alignments.append(
                CharAlignment(
                    norm_char=out_ch,
                    orig_char_start=char_idx,
                    orig_char_end=char_idx + 1,
                    orig_byte_start=byte_start,
                    orig_byte_end=byte_end,
                )
            )

    return "".join(norm_chars), alignments, truncated, stripped_zw, byte_cursor


def _should_split_boundary(prev_ch: str, next_ch: str, current_buf: str) -> bool:
    """Detect CJK-to-ASCII transitions and inline tolerance glue like X7R+-10%."""
    prev_cjk = _is_cjk_char(prev_ch)
    next_cjk = _is_cjk_char(next_ch)
    if prev_cjk != next_cjk:
        return True
    if next_ch == "+" and current_buf and not current_buf.endswith("~"):
        return True
    return False


def classify_token(normalized_text: str, raw_surface: str) -> TokenKind:
    """Assign a domain semantic kind to a segmented electronic component token."""
    text = normalized_text.strip()
    if not text:
        return TokenKind.UNKNOWN
    if all(ch in DELIMITER_CHARS for ch in text):
        return TokenKind.DELIMITER
    upper = text.upper()
    if any(word in text for word in CJK_CATEGORY_WORDS):
        return TokenKind.CJK_CATEGORY
    if TEMP_GRADE_RE.match(text):
        return TokenKind.TEMP_GRADE
    if TEMP_RANGE_RE.match(upper):
        return TokenKind.TEMP_RANGE
    if upper in DIELECTRIC_SET:
        return TokenKind.DIELECTRIC
    if TOL_RE.match(text) or upper in TOL_LETTER_SET:
        return TokenKind.TOLERANCE
    if PACKAGE_RE.match(upper):
        return TokenKind.PACKAGE
    if CAP_RE.match(text):
        return TokenKind.CAPACITANCE
    if IND_RE.match(text) and ("h" in text.lower() or "r" in text.lower()):
        if "h" in text.lower():
            return TokenKind.INDUCTANCE
    if RES_RE.match(text):
        return TokenKind.RESISTANCE
    if VOLT_RE.match(text):
        return TokenKind.VOLTAGE
    if CURR_RE.match(text):
        return TokenKind.CURRENT
    if POWER_RE.match(text):
        return TokenKind.POWER
    if re.match(r"^\d+PINS?$", upper):
        return TokenKind.UNKNOWN
    if re.match(r"^[A-Z0-9][A-Z0-9._-]{3,}$", upper) and any(c.isalpha() for c in upper) and any(c.isdigit() for c in upper):
        return TokenKind.MPN_CORE
    if re.match(r"^\d{3}[A-Z]?$", upper):
        return TokenKind.CAPACITANCE
    if any(_is_cjk_char(ch) for ch in raw_surface):
        return TokenKind.UNKNOWN
    return TokenKind.UNKNOWN


def tokenize_query(raw_query: str, config: TokenizerConfig | None = None) -> TokenizationResult:
    """Segment a raw BOM shorthand query into character- and byte-aligned tokens."""
    cfg = config or TokenizerConfig()
    if not isinstance(raw_query, str):
        raw_query = "" if raw_query is None else str(raw_query)

    norm_stream, alignments, truncated, stripped_zw, total_bytes = build_char_alignment(raw_query, cfg)
    warnings: list[str] = []
    if truncated:
        warnings.append(f"query_truncated_to_{cfg.max_query_chars}_chars")
    if stripped_zw > 0:
        warnings.append(f"stripped_{stripped_zw}_zero_width_chars")
    if not norm_stream.strip():
        warnings.append("empty_after_normalization")

    spans: list[tuple[int, int]] = []
    start_idx: int | None = None

    for idx, ch in enumerate(norm_stream):
        if ch in DELIMITER_CHARS:
            if start_idx is not None:
                spans.append((start_idx, idx))
                start_idx = None
            if cfg.preserve_delimiters:
                spans.append((idx, idx + 1))
            continue

        if start_idx is None:
            start_idx = idx
            continue

        prev_ch = norm_stream[idx - 1]
        cur_buf = norm_stream[start_idx:idx]
        if _should_split_boundary(prev_ch, ch, cur_buf):
            spans.append((start_idx, idx))
            start_idx = idx

    if start_idx is not None:
        spans.append((start_idx, len(norm_stream)))

    tokens: list[PartToken] = []
    for tok_idx, (n_start, n_end) in enumerate(spans):
        seg_align = alignments[n_start:n_end]
        if not seg_align:
            continue
        char_start = seg_align[0].orig_char_start
        char_end = seg_align[-1].orig_char_end
        byte_start = seg_align[0].orig_byte_start
        byte_end = seg_align[-1].orig_byte_end
        raw_surface = raw_query[char_start:char_end]
        norm_text = norm_stream[n_start:n_end]
        kind = classify_token(norm_text, raw_surface)
        contains_cjk = any(_is_cjk_char(ch) for ch in raw_surface)
        was_fw = any(_is_fullwidth_char(ch) for ch in raw_surface)
        tokens.append(
            PartToken(
                index=tok_idx,
                raw_surface=raw_surface,
                normalized_text=norm_text,
                kind=kind,
                char_start=char_start,
                char_end=char_end,
                byte_start=byte_start,
                byte_end=byte_end,
                contains_cjk=contains_cjk,
                was_fullwidth=was_fw,
            )
        )

    return TokenizationResult(
        raw_query=raw_query,
        canonical_stream=re.sub(r"\s+", " ", norm_stream).strip(),
        tokens=tuple(tokens),
        truncated=truncated,
        stripped_zero_width_count=stripped_zw,
        total_utf8_bytes=total_bytes,
        warnings=tuple(warnings),
    )
