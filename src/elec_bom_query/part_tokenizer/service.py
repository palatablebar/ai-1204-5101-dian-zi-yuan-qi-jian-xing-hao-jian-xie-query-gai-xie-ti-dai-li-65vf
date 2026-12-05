"""Service facade for electronic component shorthand tokenization and offset verification."""

from __future__ import annotations

from typing import Any, Iterable

from .contracts import TokenizationResult, TokenizerConfig, TokenKind
from .tokenizer import tokenize_query


class PartTokenizerService:
    """Stateful service entry point for BOM shorthand tokenization."""

    def __init__(self, config: TokenizerConfig | None = None) -> None:
        self._config = config or TokenizerConfig()

    @property
    def config(self) -> TokenizerConfig:
        return self._config

    def tokenize(self, raw_query: str) -> TokenizationResult:
        """Tokenize a single query and return character/byte-aligned tokens."""
        return tokenize_query(raw_query, self._config)

    def tokenize_batch(self, queries: Iterable[str]) -> list[TokenizationResult]:
        """Tokenize a sequence of queries deterministically."""
        return [self.tokenize(q) for q in queries]

    def verify_offset_invariants(self, result: TokenizationResult) -> dict[str, Any]:
        """Verify TRAP-45 invariants: exact raw slices, UTF-8 byte alignment, monotonic spans."""
        raw_bytes = result.raw_query.encode("utf-8")
        violations: list[str] = []
        prev_char_end = 0
        prev_byte_end = 0

        for tok in result.tokens:
            if tok.char_start < 0 or tok.char_end > len(result.raw_query) or tok.char_start > tok.char_end:
                violations.append(f"token[{tok.index}] invalid char span ({tok.char_start}, {tok.char_end})")
                continue
            if tok.char_start < prev_char_end:
                violations.append(f"token[{tok.index}] overlapping char span start {tok.char_start} < {prev_char_end}")
            prev_char_end = tok.char_end

            sliced_str = result.raw_query[tok.char_start : tok.char_end]
            if sliced_str != tok.raw_surface:
                violations.append(
                    f"token[{tok.index}] char slice mismatch: expected {tok.raw_surface!r}, got {sliced_str!r}"
                )

            if tok.byte_start < prev_byte_end or tok.byte_end > len(raw_bytes):
                violations.append(f"token[{tok.index}] invalid byte span ({tok.byte_start}, {tok.byte_end})")
                continue
            prev_byte_end = tok.byte_end

            try:
                decoded = raw_bytes[tok.byte_start : tok.byte_end].decode("utf-8")
                if decoded != tok.raw_surface:
                    violations.append(
                        f"token[{tok.index}] byte slice mismatch: expected {tok.raw_surface!r}, got {decoded!r}"
                    )
            except UnicodeDecodeError as exc:
                violations.append(f"token[{tok.index}] mid-codepoint UTF-8 slice error: {exc}")

        recognized = sum(
            1 for t in result.tokens if t.kind not in (TokenKind.UNKNOWN, TokenKind.DELIMITER)
        )
        return {
            "valid": not violations,
            "token_count": len(result.tokens),
            "recognized_count": recognized,
            "violations": violations,
        }
