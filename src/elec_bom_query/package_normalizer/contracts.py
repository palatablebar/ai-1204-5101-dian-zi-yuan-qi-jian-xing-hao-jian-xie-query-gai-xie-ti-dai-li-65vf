"""Public data contracts for package, electrical unit, and temperature grade normalization."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class TempGrade(str, Enum):
    """Standardized operating temperature grade tiers ordered by stringency."""

    UNKNOWN = "UNKNOWN"
    COMMERCIAL = "COMMERCIAL"
    INDUSTRIAL = "INDUSTRIAL"
    AUTOMOTIVE_G1 = "AUTOMOTIVE_G1"
    MILITARY = "MILITARY"

    @property
    def severity_rank(self) -> int:
        order = {
            "UNKNOWN": 0,
            "COMMERCIAL": 1,
            "INDUSTRIAL": 2,
            "AUTOMOTIVE_G1": 3,
            "MILITARY": 4,
        }
        return order[self.value]


@dataclass(frozen=True)
class NormalizerPolicy:
    """Configuration controlling metric/imperial conversion and EIA code decoding."""

    default_package_system: str = "IMPERIAL"
    infer_eia_three_digit_codes: bool = True
    strict_dielectric_match: bool = True

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "NormalizerPolicy":
        if not data:
            return cls()
        return cls(
            default_package_system=str(data.get("default_package_system", "IMPERIAL")).upper(),
            infer_eia_three_digit_codes=bool(data.get("infer_eia_three_digit_codes", True)),
            strict_dielectric_match=bool(data.get("strict_dielectric_match", True)),
        )


@dataclass(frozen=True)
class ElectricalQuantity:
    """Canonicalized passive electrical parameter in SI base units."""

    dimension: str
    si_value: float
    canonical_display: str
    raw_source: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "dimension": self.dimension,
            "si_value": self.si_value,
            "canonical_display": self.canonical_display,
            "raw_source": self.raw_source,
        }


@dataclass(frozen=True)
class PackageSpec:
    """Normalized physical package code with imperial/metric mapping."""

    canonical_code: str
    package_family: str
    imperial_code: str = ""
    metric_code: str = ""
    raw_source: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "canonical_code": self.canonical_code,
            "package_family": self.package_family,
            "imperial_code": self.imperial_code,
            "metric_code": self.metric_code,
            "raw_source": self.raw_source,
        }


@dataclass(frozen=True)
class TempRangeSpec:
    """Normalized temperature operating envelope and qualification tier."""

    grade: TempGrade
    min_c: int | None
    max_c: int | None
    aec_qualified: bool = False
    raw_source: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "grade": self.grade.value,
            "min_c": self.min_c,
            "max_c": self.max_c,
            "aec_qualified": self.aec_qualified,
            "raw_source": self.raw_source,
        }


@dataclass(frozen=True)
class NormalizationNote:
    """Trace entry describing one normalization transformation applied."""

    field_name: str
    raw_value: str
    normalized_value: str
    rule_name: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "field_name": self.field_name,
            "raw_value": self.raw_value,
            "normalized_value": self.normalized_value,
            "rule_name": self.rule_name,
        }


@dataclass(frozen=True)
class NormalizedPartQuery:
    """Canonical structured representation of a tokenized electronic BOM query."""

    raw_query: str
    component_family: str
    mpn_candidates: tuple[str, ...] = field(default_factory=tuple)
    package_spec: PackageSpec | None = None
    primary_quantity: ElectricalQuantity | None = None
    voltage_v: float | None = None
    tolerance_pct: float | None = None
    dielectric: str = ""
    temp_spec: TempRangeSpec | None = None
    canonical_spec_key: str = ""
    lookup_seeds: tuple[str, ...] = field(default_factory=tuple)
    token_coverage_ratio: float = 0.0
    notes: tuple[NormalizationNote, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_query": self.raw_query,
            "component_family": self.component_family,
            "mpn_candidates": list(self.mpn_candidates),
            "package_spec": self.package_spec.to_dict() if self.package_spec else None,
            "primary_quantity": self.primary_quantity.to_dict() if self.primary_quantity else None,
            "voltage_v": self.voltage_v,
            "tolerance_pct": self.tolerance_pct,
            "dielectric": self.dielectric,
            "temp_spec": self.temp_spec.to_dict() if self.temp_spec else None,
            "canonical_spec_key": self.canonical_spec_key,
            "lookup_seeds": list(self.lookup_seeds),
            "token_coverage_ratio": round(self.token_coverage_ratio, 4),
            "notes": [n.to_dict() for n in self.notes],
        }
