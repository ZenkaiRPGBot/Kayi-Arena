"""Structured candidate, artwork, and job models for Kayi Character Studio."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from app.scoring import SCORING_ROLES


@dataclass(slots=True)
class StudioCandidate:
    character_id: str
    universe_id: str
    name: str
    aliases: list[str] = field(default_factory=list)
    canonical_version: str = "Standard"
    description: str = ""
    abilities: list[str] = field(default_factory=list)
    affiliation: str = ""
    power: int = 3
    fit: dict[str, int] = field(default_factory=lambda: {r: 3 for r in SCORING_ROLES})
    role_scores: dict[str, float] = field(default_factory=dict)
    rarity: str = "Rare"
    evidence: list[dict[str, str]] = field(default_factory=list)
    source_references: list[str] = field(default_factory=list)
    confidence: str = "medium"
    unresolved_concerns: list[str] = field(default_factory=list)
    artwork_candidates: list[dict[str, Any]] = field(default_factory=list)
    selected_artwork_url: str = ""
    artwork_checksum: str = ""
    artwork_technical_valid: bool = False
    usage_rights_cleared: bool = False
    usage_notes: str = ""
    review_status: str = "pending"  # pending | approved | rejected | held
    validation_issues: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> StudioCandidate:
        return cls(
            character_id=str(data.get("character_id") or ""),
            universe_id=str(data.get("universe_id") or ""),
            name=str(data.get("name") or ""),
            aliases=list(data.get("aliases") or []),
            canonical_version=str(data.get("canonical_version") or "Standard"),
            description=str(data.get("description") or ""),
            abilities=list(data.get("abilities") or []),
            affiliation=str(data.get("affiliation") or ""),
            power=int(data.get("power") or 3),
            fit={str(k): int(v) for k, v in (data.get("fit") or {}).items()},
            role_scores={str(k): float(v) for k, v in (data.get("role_scores") or {}).items()},
            rarity=str(data.get("rarity") or "Rare"),
            evidence=list(data.get("evidence") or []),
            source_references=list(data.get("source_references") or []),
            confidence=str(data.get("confidence") or "medium"),
            unresolved_concerns=list(data.get("unresolved_concerns") or []),
            artwork_candidates=list(data.get("artwork_candidates") or []),
            selected_artwork_url=str(data.get("selected_artwork_url") or ""),
            artwork_checksum=str(data.get("artwork_checksum") or ""),
            artwork_technical_valid=bool(data.get("artwork_technical_valid", False)),
            usage_rights_cleared=bool(data.get("usage_rights_cleared", False)),
            usage_notes=str(data.get("usage_notes") or ""),
            review_status=str(data.get("review_status") or "pending"),
            validation_issues=list(data.get("validation_issues") or []),
        )


@dataclass(slots=True)
class StudioJob:
    job_id: str
    universe_id: str
    mode: str
    batch_size: int = 5
    status: str = "running"  # running | paused | completed | failed
    target_query: str = ""
    processed_names: list[str] = field(default_factory=list)
    candidates: list[StudioCandidate] = field(default_factory=list)
    api_usage: dict[str, int] = field(
        default_factory=lambda: {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    )
    max_requests: int = 25
    token_budget: int = 100000
    last_error: str = ""
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "universe_id": self.universe_id,
            "mode": self.mode,
            "batch_size": self.batch_size,
            "status": self.status,
            "target_query": self.target_query,
            "processed_names": list(self.processed_names),
            "candidates": [c.to_dict() for c in self.candidates],
            "api_usage": dict(self.api_usage),
            "max_requests": self.max_requests,
            "token_budget": self.token_budget,
            "last_error": self.last_error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> StudioJob:
        return cls(
            job_id=str(data.get("job_id") or ""),
            universe_id=str(data.get("universe_id") or ""),
            mode=str(data.get("mode") or "discover_missing"),
            batch_size=int(data.get("batch_size") or 5),
            status=str(data.get("status") or "running"),
            target_query=str(data.get("target_query") or ""),
            processed_names=list(data.get("processed_names") or []),
            candidates=[StudioCandidate.from_dict(c) for c in (data.get("candidates") or [])],
            api_usage=dict(data.get("api_usage") or {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}),
            max_requests=int(data.get("max_requests") or 25),
            token_budget=int(data.get("token_budget") or 100000),
            last_error=str(data.get("last_error") or ""),
            created_at=str(data.get("created_at") or ""),
            updated_at=str(data.get("updated_at") or ""),
        )
