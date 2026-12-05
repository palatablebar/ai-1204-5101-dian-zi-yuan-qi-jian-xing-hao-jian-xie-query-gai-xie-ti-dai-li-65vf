"""Unit tests for M2 package_normalizer covering metric/imperial packages, SI units, and temp grades."""

from __future__ import annotations

import unittest

from elec_bom_query.package_normalizer import PackageNormalizerService, TempGrade
from elec_bom_query.part_tokenizer import PartTokenizerService


class TestPackageNormalizer(unittest.TestCase):
    def setUp(self) -> None:
        self.tok = PartTokenizerService()
        self.norm = PackageNormalizerService()

    def test_metric_and_imperial_mlcc_shorthands_converge(self) -> None:
        q1 = self.norm.normalize(self.tok.tokenize("贴片电容 0805 100nF 50V X7R ±10%"))
        q2 = self.norm.normalize(self.tok.tokenize("2012M 0.1uF 50V X7R K"))
        q3 = self.norm.normalize(self.tok.tokenize("0805 104K 50V X7R"))

        self.assertEqual(q1.canonical_spec_key, "CAP:0805:100nF:50V:X7R")
        self.assertEqual(q2.canonical_spec_key, "CAP:0805:100nF:50V:X7R")
        self.assertEqual(q3.canonical_spec_key, "CAP:0805:100nF:50V:X7R")
        self.assertEqual(
            self.norm.equivalence_signature(q1),
            self.norm.equivalence_signature(q2),
        )
        self.assertEqual(q3.tolerance_pct, 10.0)

    def test_resistor_r_notation_and_eia_equivalence(self) -> None:
        q1 = self.norm.normalize(self.tok.tokenize("电阻 0603 4K7 1%"))
        q2 = self.norm.normalize(self.tok.tokenize("1608M 4.7kΩ F"))
        self.assertEqual(q1.canonical_spec_key, "RES:0603:4.7kOHM:1%")
        self.assertEqual(q2.canonical_spec_key, "RES:0603:4.7kOHM:1%")
        self.assertAlmostEqual(q1.primary_quantity.si_value, 4700.0, places=4)

    def test_inductor_r_notation_disambiguated_by_cjk_family(self) -> None:
        q = self.norm.normalize(self.tok.tokenize("电感 2012M 2R2 -40~85℃"))
        self.assertEqual(q.component_family, "IND")
        self.assertEqual(q.canonical_spec_key, "IND:0805:2.2uH")
        self.assertEqual(q.temp_spec.grade, TempGrade.INDUSTRIAL)

    def test_ic_package_aliases_normalize_canonically(self) -> None:
        self.assertEqual(self.norm.resolve_package_alias("SOP8"), "SOIC-8")
        self.assertEqual(self.norm.resolve_package_alias("SO-8"), "SOIC-8")
        self.assertEqual(self.norm.resolve_package_alias("LQFP48"), "LQFP-48")
        self.assertEqual(self.norm.resolve_package_alias("SOT23"), "SOT-23-3")
        self.assertEqual(self.norm.resolve_package_alias("PDIP8"), "DIP-8")

    def test_temperature_envelope_and_aec_qualification_mapping(self) -> None:
        q_auto = self.norm.normalize(self.tok.tokenize("0805 100nF 50V X7R -40~125℃ AEC-Q200"))
        q_comm = self.norm.normalize(self.tok.tokenize("LM358N 0~70℃"))
        q_mil = self.norm.normalize(self.tok.tokenize("0603 10uF 25V -55~125℃"))
        self.assertEqual(q_auto.temp_spec.grade, TempGrade.AUTOMOTIVE_G1)
        self.assertEqual(q_comm.temp_spec.grade, TempGrade.COMMERCIAL)
        self.assertEqual(q_mil.temp_spec.grade, TempGrade.MILITARY)

    def test_np0_dielectric_normalizes_to_c0g(self) -> None:
        q = self.norm.normalize(self.tok.tokenize("0402 100pF 50V NP0 ±5%"))
        self.assertEqual(q.dielectric, "C0G")
        self.assertEqual(q.canonical_spec_key, "CAP:0402:100pF:50V:C0G")

    def test_non_bom_sentence_yields_zero_token_coverage(self) -> None:
        q = self.norm.normalize(self.tok.tokenize("请帮我订一份午饭和两杯美式咖啡"))
        self.assertEqual(q.lookup_seeds, ())
        self.assertEqual(q.token_coverage_ratio, 0.0)


if __name__ == "__main__":
    unittest.main()
