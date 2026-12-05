"""UTC effective-window compliance engine with deterministic severity precedence (TRAP-25)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone

from ..bom_synonym_graph.contracts import RewriteCandidate
from ..lexicon_release_ctrl.contracts import EditionSnapshot, EolRuleSpec
from .contracts import (
    ComplianceGateConfig,
    ComplianceInterceptTicket,
    ComplianceStatus,
    EvaluatedCandidate,
    InterceptDecision,
)


def parse_utc_timestamp(raw_ts: str | None) -> tuple[datetime, bool]:
    """Parse ISO-8601 timestamps with timezone offsets into normalized UTC datetime (TRAP-25).

    Returns (utc_datetime, parsed_cleanly). Naive timestamps are interpreted as UTC.
    Malformed timestamps fall back to current UTC time with parsed_cleanly=False.
    """
    if not raw_ts or not isinstance(raw_ts, str):
        return datetime.now(timezone.utc), False
    cleaned = raw_ts.strip()
    if not cleaned:
        return datetime.now(timezone.utc), False
    if cleaned.endswith("Z") or cleaned.endswith("z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        return datetime.now(timezone.utc), False
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc), True
    return dt.astimezone(timezone.utc), True


def format_utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class CompiledEolRule:
    """Pre-parsed compliance rule with normalized UTC half-open [start, end) bounds."""

    spec: EolRuleSpec
    status: ComplianceStatus
    prefix_needle: str
    effective_from_dt: datetime
    effective_until_dt: datetime | None
    valid_window: bool

    def matches_part(self, part_code: str) -> bool:
        upper = part_code.strip().upper()
        if self.spec.match_type == "PREFIX":
            return upper.startswith(self.prefix_needle)
        if self.spec.match_type == "CONTAINS":
            return self.prefix_needle in upper
        return upper == self.spec.pattern

    def is_active_at(self, eval_dt: datetime) -> bool:
        """Evaluate half-open interval [effective_from, effective_until) in UTC (TRAP-25)."""
        if not self.valid_window:
            return False
        if eval_dt < self.effective_from_dt:
            return False
        if self.effective_until_dt is not None and eval_dt >= self.effective_until_dt:
            return False
        return True


class CompiledComplianceTable:
    """Compiled rule index bound to a single lexicon edition."""

    def __init__(self, edition: EditionSnapshot) -> None:
        self.edition_id = edition.edition_id
        self.config_hash = edition.config_hash
        compiled: list[CompiledEolRule] = []

        for rule in edition.payload.eol_rules:
            start_dt, ok_start = parse_utc_timestamp(rule.effective_from)
            end_dt: datetime | None = None
            ok_end = True
            if rule.effective_until is not None:
                end_dt, ok_end = parse_utc_timestamp(rule.effective_until)
            valid_win = ok_start and ok_end and (end_dt is None or start_dt < end_dt)

            try:
                status = ComplianceStatus(rule.status)
            except ValueError:
                status = ComplianceStatus.EOL

            needle = rule.pattern.rstrip("*") if rule.match_type == "PREFIX" else rule.pattern
            compiled.append(
                CompiledEolRule(
                    spec=rule,
                    status=status,
                    prefix_needle=needle,
                    effective_from_dt=start_dt,
                    effective_until_dt=end_dt,
                    valid_window=valid_win,
                )
            )

        compiled.sort(key=lambda r: (-r.status.severity_rank, r.spec.rule_id))
        self.rules = tuple(compiled)

    def match_most_severe(self, part_code: str, eval_dt: datetime) -> CompiledEolRule | None:
        """Return the highest-precedence active rule matching part_code at eval_dt."""
        matched = [r for r in self.rules if r.matches_part(part_code) and r.is_active_at(eval_dt)]
        if not matched:
            return None
        matched.sort(key=lambda r: (-r.status.severity_rank, r.spec.rule_id))
        return matched[0]


def make_ticket_id(edition_id: str, part_code: str, rule_id: str, eval_iso: str) -> str:
    digest = hashlib.sha256(f"{edition_id}|{part_code}|{rule_id}|{eval_iso}".encode("utf-8")).hexdigest()[:12]
    return f"INT-{digest.upper()}"


def evaluate_candidates_against_table(
    candidates: tuple[RewriteCandidate, ...],
    table: CompiledComplianceTable,
    eval_dt: datetime,
    config: ComplianceGateConfig,
) -> tuple[list[EvaluatedCandidate], list[ComplianceInterceptTicket], list[ComplianceInterceptTicket]]:
    """Evaluate rewrite candidates and partition them into allowed/warned vs blocked intercept tickets."""
    eval_iso = format_utc_iso(eval_dt)
    passed: list[EvaluatedCandidate] = []
    blocked_tickets: list[ComplianceInterceptTicket] = []
    warned_tickets: list[ComplianceInterceptTicket] = []

    for cand in candidates:
        rule = table.match_most_severe(cand.part_code, eval_dt)
        if rule is None:
            passed.append(
                EvaluatedCandidate(
                    candidate=cand,
                    status=ComplianceStatus.ACTIVE,
                    decision=InterceptDecision.ALLOW,
                )
            )
            continue

        status_name = rule.status.value
        rohs_violation = config.default_rohs_required and not rule.spec.rohs_compliant
        if status_name in config.block_statuses or rohs_violation:
            decision = InterceptDecision.BLOCK
        elif status_name in config.warn_statuses:
            decision = InterceptDecision.WARN
        else:
            decision = InterceptDecision.ALLOW

        ticket = ComplianceInterceptTicket(
            ticket_id=make_ticket_id(table.edition_id, cand.part_code, rule.spec.rule_id, eval_iso),
            part_code=cand.part_code,
            rule_id=rule.spec.rule_id,
            status=rule.status,
            decision=decision,
            reason=rule.spec.reason,
            effective_from_utc=format_utc_iso(rule.effective_from_dt),
            effective_until_utc=format_utc_iso(rule.effective_until_dt) if rule.effective_until_dt else None,
            evaluated_at_utc=eval_iso,
            edition_id=table.edition_id,
            rohs_compliant=rule.spec.rohs_compliant,
            recommended_replacement=rule.spec.recommended_replacement,
        )

        if decision == InterceptDecision.BLOCK:
            blocked_tickets.append(ticket)
        elif decision == InterceptDecision.WARN:
            warned_tickets.append(ticket)
            passed.append(
                EvaluatedCandidate(
                    candidate=cand,
                    status=rule.status,
                    decision=decision,
                    matched_rule_id=rule.spec.rule_id,
                    warning_reason=rule.spec.reason,
                    recommended_replacement=rule.spec.recommended_replacement,
                )
            )
        else:
            passed.append(
                EvaluatedCandidate(
                    candidate=cand,
                    status=rule.status,
                    decision=InterceptDecision.ALLOW,
                    matched_rule_id=rule.spec.rule_id,
                )
            )

    return passed, blocked_tickets, warned_tickets
