"""Competitive foundation utilities for future ranking work.

This package intentionally excludes rating formulas, ranks, tiers, rewards and
matchmaking changes. It provides read-only eligibility, audit, reconciliation,
event, telemetry and offline simulation interfaces.
"""

from app.competitive.audit import (
    SEVERITY_CRITICAL,
    SEVERITY_INFO,
    SEVERITY_MAJOR,
    SEVERITY_MINOR,
    AuditResult,
    Finding,
    audit_competitive_records,
)
from app.competitive.eligibility import (
    EligibilityDecision,
    classify_competitive_result,
    is_ranking_eligible,
    is_statistics_eligible,
)
from app.competitive.events import CompetitiveResultEvent, build_competitive_result_events
from app.competitive.fixtures import demo_records
from app.competitive.reconciliation import (
    Difference,
    ReconciliationReport,
    reconcile_player_statistics,
)
from app.competitive.simulation import (
    NullRatingFormula,
    RatingFormula,
    SimulationResult,
    SyntheticMatch,
    run_offline_simulation,
)
from app.competitive.telemetry import TelemetryReport, build_telemetry_report

__all__ = [
    "AuditResult",
    "CompetitiveResultEvent",
    "Difference",
    "EligibilityDecision",
    "Finding",
    "NullRatingFormula",
    "RatingFormula",
    "ReconciliationReport",
    "SEVERITY_CRITICAL",
    "SEVERITY_INFO",
    "SEVERITY_MAJOR",
    "SEVERITY_MINOR",
    "SimulationResult",
    "SyntheticMatch",
    "TelemetryReport",
    "audit_competitive_records",
    "build_competitive_result_events",
    "build_telemetry_report",
    "classify_competitive_result",
    "demo_records",
    "is_ranking_eligible",
    "is_statistics_eligible",
    "reconcile_player_statistics",
    "run_offline_simulation",
]
