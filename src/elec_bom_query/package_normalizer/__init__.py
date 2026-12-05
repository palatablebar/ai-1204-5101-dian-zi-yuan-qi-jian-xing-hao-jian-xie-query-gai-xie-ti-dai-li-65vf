"""M2: Component package, electrical unit, and temperature grade normalizer."""

from .contracts import (
    ElectricalQuantity,
    NormalizationNote,
    NormalizedPartQuery,
    NormalizerPolicy,
    PackageSpec,
    TempGrade,
    TempRangeSpec,
)
from .service import PackageNormalizerService

__all__ = [
    "ElectricalQuantity",
    "NormalizationNote",
    "NormalizedPartQuery",
    "NormalizerPolicy",
    "PackageNormalizerService",
    "PackageSpec",
    "TempGrade",
    "TempRangeSpec",
]
