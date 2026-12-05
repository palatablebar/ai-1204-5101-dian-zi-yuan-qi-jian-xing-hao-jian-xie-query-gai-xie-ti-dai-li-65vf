"""Unit tests for M1 part_tokenizer including TRAP-45 multi-byte/fullwidth offset mapping."""

from __future__ import annotations

import unittest

from elec_bom_query.part_tokenizer import (
    PartTokenizerService,
    TokenizerConfig,
    TokenKind,
)


class TestPartTokenizer(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = PartTokenizerService()

    def test_trap45_multibyte_cjk_fullwidth_offset_mapping(self) -> None:
        """TRAP-45: CJK + fullwidth + ligatures + zero-width chars preserve exact char & UTF-8 byte spans."""
        raw = "贴片电容\u200b　０８０５／０．１㎌／５０Ｖ／Ｘ７Ｒ±１０％　－４０℃～１２５℃"
        res = self.svc.tokenize(raw)
        inv = self.svc.verify_offset_invariants(res)
        self.assertTrue(inv["valid"], inv["violations"])
        self.assertGreaterEqual(res.stripped_zero_width_count, 1)

        norms = [tok.normalized_text for tok in res.tokens]
        self.assertIn("0805", norms)
        self.assertIn("0.1uF", norms)
        self.assertIn("50V", norms)
        self.assertIn("X7R", norms)
        self.assertIn("+-10%", norms)
        self.assertIn("-40C~125C", norms)

        # Anti-naive verification: char_end < byte_end for multi-byte CJK/ligatures
        cap_tok = next(t for t in res.tokens if t.normalized_text == "0.1uF")
        self.assertEqual(raw[cap_tok.char_start : cap_tok.char_end], "０．１㎌")
        self.assertGreater(cap_tok.byte_end - cap_tok.byte_start, cap_tok.char_end - cap_tok.char_start)
        self.assertTrue(cap_tok.was_fullwidth)

    def test_trap45_micro_and_ohm_unicode_variants(self) -> None:
        """TRAP-45: Greek mu, micro sign, and Ohm sign map cleanly without corrupting offsets."""
        raw = "10μF 4.7kΩ 22µF 100Ω"
        res = self.svc.tokenize(raw)
        self.assertTrue(self.svc.verify_offset_invariants(res)["valid"])
        norms = [t.normalized_text for t in res.tokens]
        self.assertEqual(norms, ["10uF", "4.7kOHM", "22uF", "100OHM"])
        self.assertEqual(res.tokens[0].kind, TokenKind.CAPACITANCE)
        self.assertEqual(res.tokens[1].kind, TokenKind.RESISTANCE)

    def test_mpn_hyphenated_and_parenthesized_package(self) -> None:
        raw = "STM32F103C8T6(LQFP48) AMS1117-3.3/SOT-223"
        res = self.svc.tokenize(raw)
        self.assertTrue(self.svc.verify_offset_invariants(res)["valid"])
        kinds = {t.normalized_text: t.kind for t in res.tokens}
        self.assertEqual(kinds["STM32F103C8T6"], TokenKind.MPN_CORE)
        self.assertEqual(kinds["LQFP48"], TokenKind.PACKAGE)
        self.assertEqual(kinds["AMS1117-3.3"], TokenKind.MPN_CORE)
        self.assertEqual(kinds["SOT-223"], TokenKind.PACKAGE)

    def test_cjk_ascii_boundary_auto_split(self) -> None:
        raw = "车规电阻0603精密4K7"
        res = self.svc.tokenize(raw)
        self.assertTrue(self.svc.verify_offset_invariants(res)["valid"])
        surfaces = [t.raw_surface for t in res.tokens]
        self.assertEqual(surfaces, ["车规电阻", "0603", "精密", "4K7"])
        self.assertEqual(res.tokens[1].kind, TokenKind.PACKAGE)
        self.assertEqual(res.tokens[3].kind, TokenKind.RESISTANCE)

    def test_empty_and_zero_width_only_query_degrades_cleanly(self) -> None:
        raw = "   \u200b\u200c\ufeff  "
        res = self.svc.tokenize(raw)
        self.assertEqual(res.tokens, ())
        self.assertIn("empty_after_normalization", res.warnings)
        self.assertTrue(self.svc.verify_offset_invariants(res)["valid"])

    def test_max_query_chars_truncation_guard(self) -> None:
        svc = PartTokenizerService(TokenizerConfig(max_query_chars=24))
        raw = "0805 100nF 50V X7R STM32F103C8T6 EXTRA_TAIL"
        res = svc.tokenize(raw)
        self.assertTrue(res.truncated)
        self.assertTrue(any("truncated" in w for w in res.warnings))
        self.assertTrue(svc.verify_offset_invariants(res)["valid"])

    def test_batch_tokenization_preserves_order(self) -> None:
        batch = self.svc.tokenize_batch(["0603 10uF 25V", "LM358DR SOIC-8"])
        self.assertEqual(len(batch), 2)
        self.assertEqual(batch[0].tokens[0].normalized_text, "0603")
        self.assertEqual(batch[1].tokens[0].normalized_text, "LM358DR")


if __name__ == "__main__":
    unittest.main()
