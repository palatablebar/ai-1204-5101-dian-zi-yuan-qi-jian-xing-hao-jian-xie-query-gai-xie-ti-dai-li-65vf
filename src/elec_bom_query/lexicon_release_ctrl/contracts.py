"""Public contracts and error types for versioned BOM lexicon release control."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class VersionConflictError(RuntimeError):
    """Raised when an edition write fails optimistic version comparison (TRAP-26)."""


class EditionNotFoundError(KeyError):
    """Raised when a requested edition ID or version does not exist."""


@dataclass(frozen=True)
class SynonymEdgeSpec:
    """Declarative synonym edge linking a source component/spec to an alternative part."""

    source: str
    target: str
    weight: float
    bidirectional: bool = False
    relation: str = "ALT"
    package: str = ""
    temp_grade: str = "UNKNOWN"
    voltage_v: float = 0.0
    dielectric: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SynonymEdgeSpec":
        return cls(
            source=str(data["source"]).strip().upper(),
            target=str(data["target"]).strip().upper(),
            weight=max(0.0, min(1.0, float(data.get("weight", 0.5)))),
            bidirectional=bool(data.get("bidirectional", False)),
            relation=str(data.get("relation", "ALT")).strip().upper(),
            package=str(data.get("package", "")).strip().upper(),
            temp_grade=str(data.get("temp_grade", "UNKNOWN")).strip().upper(),
            voltage_v=float(data.get("voltage_v", 0.0)),
            dielectric=str(data.get("dielectric", "")).strip().upper(),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "target": self.target,
            "weight": round(self.weight, 6),
            "bidirectional": self.bidirectional,
            "relation": self.relation,
            "package": self.package,
            "temp_grade": self.temp_grade,
            "voltage_v": self.voltage_v,
            "dielectric": self.dielectric,
        }


@dataclass(frozen=True)
class EolRuleSpec:
    """Versioned EOL / RoHS / prohibition compliance rule with effective time window."""

    rule_id: str
    pattern: str
    match_type: str
    status: str
    reason: str
    effective_from: str
    effective_until: str | None = None
    rohs_compliant: bool = True
    recommended_replacement: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EolRuleSpec":
        eff_until = data.get("effective_until")
        return cls(
            rule_id=str(data["rule_id"]).strip(),
            pattern=str(data["pattern"]).strip().upper(),
            match_type=str(data.get("match_type", "EXACT")).strip().upper(),
            status=str(data.get("status", "EOL")).strip().upper(),
            reason=str(data.get("reason", "")).strip(),
            effective_from=str(data["effective_from"]).strip(),
            effective_until=str(eff_until).strip() if eff_until else None,
            rohs_compliant=bool(data.get("rohs_compliant", True)),
            recommended_replacement=str(data.get("recommended_replacement", "")).strip().upper(),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "pattern": self.pattern,
            "match_type": self.match_type,
            "status": self.status,
            "reason": self.reason,
            "effective_from": self.effective_from,
            "effective_until": self.effective_until,
            "rohs_compliant": self.rohs_compliant,
            "recommended_replacement": self.recommended_replacement,
        }


@dataclass(frozen=True)
class RankerPolicySpec:
    """Edition-scoped calibration and OOD rejection parameters."""

    temperature: float = 1.35
    min_raw_logit: float = 0.85
    max_free_energy: float = -0.45
    min_token_coverage: float = 0.35
    min_accept_probability: float = 0.38

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "RankerPolicySpec":
        if not data:
            return cls()
        return cls(
            temperature=float(data.get("temperature", 1.35)),
            min_raw_logit=float(data.get("min_raw_logit", 0.85)),
            max_free_energy=float(data.get("max_free_energy", -0.45)),
            min_token_coverage=float(data.get("min_token_coverage", 0.35)),
            min_accept_probability=float(data.get("min_accept_probability", 0.38)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "temperature": round(self.temperature, 6),
            "min_raw_logit": round(self.min_raw_logit, 6),
            "max_free_energy": round(self.max_free_energy, 6),
            "min_token_coverage": round(self.min_token_coverage, 6),
            "min_accept_probability": round(self.min_accept_probability, 6),
        }


@dataclass(frozen=True)
class EditionPayload:
    """Full immutable lexicon content stored for a single edition."""

    synonyms: tuple[SynonymEdgeSpec, ...] = field(default_factory=tuple)
    eol_rules: tuple[EolRuleSpec, ...] = field(default_factory=tuple)
    ranker_policy: RankerPolicySpec = field(default_factory=RankerPolicySpec)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EditionPayload":
        syns = tuple(SynonymEdgeSpec.from_dict(item) for item in data.get("synonyms", []))
        rules = tuple(EolRuleSpec.from_dict(item) for item in data.get("eol_rules", []))
        rpol = RankerPolicySpec.from_dict(data.get("ranker_policy"))
        return cls(synonyms=syns, eol_rules=rules, ranker_policy=rpol)

    def to_canonical_dict(self) -> dict[str, Any]:
        sorted_syns = sorted(
            (s.to_dict() for s in self.synonyms),
            key=lambda x: (x["source"], x["target"], x["relation"], x["weight"]),
        )
        sorted_rules = sorted(
            (r.to_dict() for r in self.eol_rules),
            key=lambda x: (x["rule_id"], x["pattern"], x["effective_from"]),
        )
        return {
            "synonyms": sorted_syns,
            "eol_rules": sorted_rules,
            "ranker_policy": self.ranker_policy.to_dict(),
        }


@dataclass(frozen=True)
class EditionSnapshot:
    """Published lexicon edition with deterministic config_hash for downstream cache binding."""

    edition_version: int
    edition_id: str
    description: str
    config_hash: str
    payload: EditionPayload
    created_at_utc: str
    routed_via: str = "ACTIVE"

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "edition_version": self.edition_version,
            "edition_id": self.edition_id,
            "description": self.description,
            "config_hash": self.config_hash,
            "synonym_count": len(self.payload.synonyms),
            "eol_rule_count": len(self.payload.eol_rules),
            "created_at_utc": self.created_at_utc,
            "routed_via": self.routed_via,
        }


@dataclass(frozen=True)
class CanaryRoutingState:
    """Current active and optional canary traffic split pointer."""

    active_version: int
    active_edition_id: str
    canary_version: int | None
    canary_edition_id: str | None
    canary_percent: int
    canary_salt: str
    updated_at_utc: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "active_version": self.active_version,
            "active_edition_id": self.active_edition_id,
            "canary_version": self.canary_version,
            "canary_edition_id": self.canary_edition_id,
            "canary_percent": self.canary_percent,
            "canary_salt": self.canary_salt,
            "updated_at_utc": self.updated_at_utc,
        }


@dataclass(frozen=True)
class ReleaseCommitRequest:
    """Command payload for publishing a new lexicon edition under optimistic locking."""

    edition_id: str
    description: str
    payload: EditionPayload
    expected_version: int
    activate_immediately: bool = True
    canary_percent: int = 0


@dataclass(frozen=True)
class EditionDiff:
    """Structured difference summary between two lexicon editions."""

    from_edition_id: str
    to_edition_id: str
    from_config_hash: str
    to_config_hash: str
    added_synonyms: tuple[str, ...]
    removed_synonyms: tuple[str, ...]
    added_eol_rules: tuple[str, ...]
    removed_eol_rules: tuple[str, ...]
    ranker_policy_changed: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "from_edition_id": self.from_edition_id,
            "to_edition_id": self.to_edition_id,
            "from_config_hash": self.from_config_hash,
            "to_config_hash": self.to_config_hash,
            "added_synonyms": list(self.added_synonyms),
            "removed_synonyms": list(self.removed_synonyms),
            "added_eol_rules": list(self.added_eol_rules),
            "removed_eol_rules": list(self.removed_eol_rules),
            "ranker_policy_changed": self.ranker_policy_changed,
        }
