"""M4: Versioned EOL, prohibition, and RoHS compliance gate with UTC effective-window enforcement."""

from .contracts import (
    ComplianceEvaluationResult,
    ComplianceGateConfig,
    ComplianceInterceptTicket,
    ComplianceStatus,
    EvaluatedCandidate,
    GateCacheTelemetry,
    InterceptDecision,
)
from .service import EolComplianceGateService

__all__ = [
    "ComplianceEvaluationResult",
    "ComplianceGateConfig",
    "ComplianceInterceptTicket",
    "ComplianceStatus",
    "EolComplianceGateService",
    "EvaluatedCandidate",
    "GateCacheTelemetry",
    "InterceptDecision",
]
