"""Optional MongoDB Atlas persistence backend for Kayi Arena.

Implements the same store interface as SqliteMatchStore so callers, MatchManager,
and ArenaTelegramCoordinator work identically with either SQLite (default) or MongoDB.
Never stores image binaries in MongoDB; only lightweight Telegram file_id metadata.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.database.transactions import mongo_transaction

from app.engine import DraftSnapshot, project_public_view
from app.matches.models import (
    ChallengeRecord,
    ChallengeStatus,
    ChallengeType,
    ManagedMatch,
    MatchLifecycleStatus,
    MessageReference,
)
from app.persistence.models import (
    COUNTED_HISTORY_STATUSES,
    TERMINAL_MATCH_STATUSES,
    HistoricalMatchRecord,
    PersistenceConflictError,
    PersistenceError,
    PlayerStatAdjustment,
    PlayerStatsSummary,
    apply_stat_adjustment,
    display_state_from_dict,
    display_state_to_dict,
    outcome_from_dict,
    outcome_to_dict,
    summarize_player_records,
    timeout_policy_from_dict,
    timeout_policy_to_dict,
)

logger = logging.getLogger(__name__)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _serialize_challenge(c: ChallengeRecord, *, message_id: str | None = None) -> dict[str, Any]:
    return {
        "_id": c.challenge_id,
        "challenge_id": c.challenge_id,
        "challenge_type": c.challenge_type.value,
        "challenger_id": c.challenger_id,
        "target_player_id": c.target_player_id,
        "universe_id": c.universe_id,
        "game_mode": c.game_mode,
        "chat_id": c.chat_id,
        "status": c.status.value,
        "created_at": float(c.created_at),
        "expires_at": float(c.expires_at),
        "generation": int(c.generation),
        "accepted_by": c.accepted_by,
        "match_id": c.match_id,
        "message_id": message_id,
        "updated_at": _utc_now(),
    }


def _challenge_generation_filter(generation: int) -> dict[str, Any]:
    # Readers interpret pre-generation documents as generation 1.
    if generation == 1:
        return {"$or": [{"generation": 1}, {"generation": {"$exists": False}}]}
    return {"generation": generation}


def _doc_to_challenge(doc: dict[str, Any]) -> tuple[ChallengeRecord, str | None]:
    chl = ChallengeRecord(
        challenge_id=str(doc["challenge_id"]),
        challenge_type=ChallengeType(str(doc["challenge_type"])),
        challenger_id=str(doc["challenger_id"]),
        target_player_id=doc.get("target_player_id"),
        universe_id=str(doc["universe_id"]),
        game_mode=str(doc["game_mode"]),
        chat_id=str(doc["chat_id"]),
        status=ChallengeStatus(str(doc["status"])),
        created_at=float(doc["created_at"]),
        expires_at=float(doc["expires_at"]),
        generation=int(doc.get("generation", 1)),
        accepted_by=doc.get("accepted_by"),
        match_id=doc.get("match_id"),
    )
    msg_id = doc.get("message_id")
    return chl, str(msg_id) if msg_id is not None else None


def _serialize_match(m: ManagedMatch) -> dict[str, Any]:
    return {
        "_id": m.match_id,
        "match_id": m.match_id,
        "challenge_id": m.challenge_id,
        "player_1_id": m.players[0],
        "player_2_id": m.players[1],
        "universe_id": m.universe_id,
        "game_mode": m.game_mode,
        "dataset_version": m.dataset_version,
        "status": m.status.value,
        "generation": int(m.generation),
        "draft_revision": int(m.draft_snapshot.revision),
        "turn_started_at": float(m.turn_started_at),
        "turn_deadline_at": float(m.turn_deadline_at),
        "turn_number_at_start": int(m.turn_number_at_start),
        "inactivity_claim_offered_to": m.inactivity_claim_offered_to,
        "inactivity_claim_expires_at": (
            float(m.inactivity_claim_expires_at)
            if m.inactivity_claim_expires_at is not None
            else None
        ),
        "created_at": float(m.created_at),
        "updated_at": float(m.updated_at),
        "draft_snapshot": json.loads(m.draft_snapshot.to_json()),
        "timeout_policy": timeout_policy_to_dict(m.timeout_policy),
        "extensions_remaining": {str(k): int(v) for k, v in m.extensions_remaining.items()},
        "message_refs": [
            {"chat_id": r.chat_id, "message_id": r.message_id, "kind": r.kind}
            for r in m.message_refs
        ],
        "outcome": outcome_to_dict(m.outcome) if m.outcome is not None else None,
        "display_state": display_state_to_dict(m.display_state),
    }


def _doc_to_match(doc: dict[str, Any]) -> ManagedMatch:
    snap = DraftSnapshot.from_dict(doc["draft_snapshot"])
    policy = timeout_policy_from_dict(doc["timeout_policy"])
    ext = {str(k): int(v) for k, v in doc.get("extensions_remaining", {}).items()}
    refs = tuple(
        MessageReference(
            chat_id=str(item["chat_id"]),
            message_id=str(item["message_id"]),
            kind=str(item.get("kind", "game")),
        )
        for item in doc.get("message_refs", [])
    )
    outcome_raw = doc.get("outcome")
    outcome = outcome_from_dict(outcome_raw) if outcome_raw else None
    return ManagedMatch(
        match_id=str(doc["match_id"]),
        challenge_id=str(doc["challenge_id"]),
        players=(str(doc["player_1_id"]), str(doc["player_2_id"])),
        universe_id=str(doc["universe_id"]),
        game_mode=str(doc["game_mode"]),
        dataset_version=str(doc["dataset_version"]),
        status=MatchLifecycleStatus(str(doc["status"])),
        draft_snapshot=snap,
        public_view=project_public_view(snap),
        generation=int(doc["generation"]),
        turn_started_at=float(doc["turn_started_at"]),
        turn_deadline_at=float(doc["turn_deadline_at"]),
        turn_number_at_start=int(doc["turn_number_at_start"]),
        extensions_remaining=ext,
        timeout_policy=policy,
        created_at=float(doc["created_at"]),
        updated_at=float(doc["updated_at"]),
        inactivity_claim_offered_to=doc.get("inactivity_claim_offered_to"),
        inactivity_claim_expires_at=doc.get("inactivity_claim_expires_at"),
        message_refs=refs,
        outcome=outcome,
        display_state=display_state_from_dict(doc.get("display_state")),
    )


def _serialize_history(rec: HistoricalMatchRecord) -> dict[str, Any]:
    return {
        "_id": rec.match_id,
        "match_id": rec.match_id,
        "universe_id": rec.universe_id,
        "game_mode": rec.game_mode,
        "dataset_version": rec.dataset_version,
        "resolution_version": rec.resolution_version,
        "scoring_version": rec.scoring_version,
        "player_1_id": rec.player_1_id,
        "player_2_id": rec.player_2_id,
        "status": rec.status.value,
        "outcome_reason": rec.outcome_reason.value,
        "winner_id": rec.winner_id,
        "loser_id": rec.loser_id,
        "affects_rating": bool(rec.affects_rating),
        "wins_player_1": rec.wins_player_1,
        "wins_player_2": rec.wins_player_2,
        "draws": rec.draws,
        "total_player_1": rec.total_player_1,
        "total_player_2": rec.total_player_2,
        "decided_by": rec.decided_by,
        "completed_at": float(rec.completed_at),
        "outcome": outcome_to_dict(rec.outcome),
    }


def _doc_to_history(doc: dict[str, Any]) -> HistoricalMatchRecord:
    outcome = outcome_from_dict(doc["outcome"])
    return HistoricalMatchRecord(
        match_id=str(doc["match_id"]),
        universe_id=str(doc["universe_id"]),
        game_mode=str(doc["game_mode"]),
        dataset_version=str(doc["dataset_version"]),
        resolution_version=doc.get("resolution_version"),
        scoring_version=doc.get("scoring_version"),
        player_1_id=str(doc["player_1_id"]),
        player_2_id=str(doc["player_2_id"]),
        status=MatchLifecycleStatus(str(doc["status"])),
        outcome_reason=outcome.reason,
        winner_id=doc.get("winner_id"),
        loser_id=doc.get("loser_id"),
        affects_rating=bool(doc["affects_rating"]),
        wins_player_1=doc.get("wins_player_1"),
        wins_player_2=doc.get("wins_player_2"),
        draws=doc.get("draws"),
        total_player_1=doc.get("total_player_1"),
        total_player_2=doc.get("total_player_2"),
        decided_by=doc.get("decided_by"),
        completed_at=float(doc["completed_at"]),
        outcome=outcome,
    )


class MongoMatchStore:
    """MongoDB Atlas-backed persistence store matching SqliteMatchStore's interface."""

    def __init__(
        self,
        uri: str = "",
        *,
        database_name: str = "kayi_arena",
        client: Any = None,
        database: Any = None,
    ) -> None:
        self._owns_client = False
        if database is not None:
            self._client = client
            self._db = database
        else:
            try:
                from pymongo import MongoClient
            except ImportError as exc:
                raise RuntimeError(
                    "pymongo is required when DB_BACKEND=mongodb. Install pymongo>=4.6."
                ) from exc
            if client is None and not uri:
                raise ValueError("MONGODB_URI is required when DB_BACKEND=mongodb.")
            self._client = client or MongoClient(
                uri,
                serverSelectionTimeoutMS=5000,
                connectTimeoutMS=5000,
                socketTimeoutMS=10000,
            )
            self._owns_client = client is None
            self._db = self._client[database_name]
        self._ensure_indexes()

    def _ensure_indexes(self) -> None:
        try:
            self._db.command("ping")
            self._db["challenges"].create_index([("status", 1), ("created_at", 1)])
            self._db["matches"].create_index([("status", 1), ("updated_at", 1)])
            self._db["match_history"].create_index([("player_1_id", 1), ("completed_at", -1)])
            self._db["match_history"].create_index([("player_2_id", 1), ("completed_at", -1)])
            self._db["media_assets"].create_index([("character_id", 1)])
            self._db["media_assets"].create_index([("universe_id", 1), ("upload_status", 1)])
            self._db["admin_audit_log"].create_index([("created_at", -1)])
            self._db["media_upload_locks"].create_index([("lock_key", 1)], unique=True)
        except Exception as exc:
            logger.debug("Index creation skipped or deferred: %s", exc)

    def close(self) -> None:
        if self._owns_client and self._client is not None:
            self._client.close()

    def backup_to(self, dest_path: str | Path) -> None:
        """Export a JSON snapshot of MongoDB collections for local disaster recovery."""
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "exported_at": _utc_now(),
            "challenges": list(self._db["challenges"].find({})),
            "matches": list(self._db["matches"].find({})),
            "active_player_locks": list(self._db["active_player_locks"].find({})),
            "match_history": list(self._db["match_history"].find({})),
            "player_profiles": list(self._db["player_profiles"].find({})),
            "media_assets": list(self._db["media_assets"].find({})),
            "bot_settings": list(self._db["bot_settings"].find({})),
            "known_chats": list(self._db["known_chats"].find({})),
            "admin_roles": list(self._db["admin_roles"].find({})),
            "admin_staff": list(self._db["admin_staff"].find({})),
        }
        dest.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")

    # ------------------------------------------------------------------
    # Challenges
    # ------------------------------------------------------------------

    def save_challenge(self, challenge: ChallengeRecord, *, message_id: str | None = None) -> None:
        existing = self._db["challenges"].find_one({"_id": challenge.challenge_id})
        doc = _serialize_challenge(challenge, message_id=message_id)
        if existing is None:
            if challenge.generation != 0:
                raise PersistenceConflictError("Expected challenge no longer exists")
            self._db["challenges"].insert_one(doc)
        else:
            doc.pop("_id")
            if message_id is None:
                doc.pop("message_id", None)
                doc.pop("chat_id", None)
            result = self._db["challenges"].update_one(
                {"_id": challenge.challenge_id, **_challenge_generation_filter(challenge.generation - 1),
                 "status": ChallengeStatus.OPEN.value}, {"$set": doc})
            if result.matched_count != 1:
                raise PersistenceConflictError("Challenge changed since it was read")

    def set_challenge_message(self, challenge_id: str, chat_id: str, message_id: str) -> None:
        self._db["challenges"].update_one(
            {"_id": challenge_id},
            {"$set": {"chat_id": chat_id, "message_id": str(message_id), "updated_at": _utc_now()}},
        )

    def load_challenge(self, challenge_id: str) -> tuple[ChallengeRecord, str | None] | None:
        doc = self._db["challenges"].find_one({"_id": challenge_id})
        return _doc_to_challenge(doc) if doc is not None else None

    def load_open_challenges(self) -> list[tuple[ChallengeRecord, str | None]]:
        docs = self._db["challenges"].find({"status": ChallengeStatus.OPEN.value})
        items = [_doc_to_challenge(d) for d in docs]
        items.sort(key=lambda pair: pair[0].created_at)
        return items

    # ------------------------------------------------------------------
    # Matches & Active Player Locks
    # ------------------------------------------------------------------

    def accept_challenge_and_create_match(
        self, challenge: ChallengeRecord, match: ManagedMatch
    ) -> None:
        def accept(db: Any) -> None:
            current = db["challenges"].find_one({"_id": challenge.challenge_id})
            # Replaying the SAME acceptance attempt never rewrites an advanced match.
            if (current is not None and current.get("status") == ChallengeStatus.ACCEPTED.value
                    and current.get("match_id") == match.match_id):
                saved = db["matches"].find_one({"_id": match.match_id})
                if saved is not None and saved.get("acceptance_owner") == match.match_id:
                    return
                raise PersistenceConflictError("Accepted challenge requires explicit legacy recovery")
            predicate = {"_id": challenge.challenge_id, "status": ChallengeStatus.OPEN.value,
                         **_challenge_generation_filter(challenge.generation - 1)}
            doc = _serialize_challenge(challenge, message_id=current.get("message_id") if current else None)
            doc.pop("_id")
            doc.pop("chat_id", None)
            doc.pop("message_id", None)
            result = db["challenges"].update_one(predicate, {"$set": doc})
            if result.matched_count != 1:
                raise PersistenceConflictError("Challenge acceptance lost its generation fence")
            from pymongo.errors import DuplicateKeyError
            for pid in match.players:
                try:
                    db["active_player_locks"].insert_one(
                        {"_id": pid, "player_id": pid, "match_id": match.match_id, "updated_at": _utc_now()})
                except DuplicateKeyError as exc:
                    raise PersistenceConflictError("Player already has an active match") from exc
            doc = _serialize_match(match)
            doc["acceptance_owner"] = match.match_id
            db["matches"].insert_one(doc)
        try:
            from pymongo import timeout
            with timeout(15):
                mongo_transaction(self._db, accept)
        except PersistenceConflictError:
            raise
        except Exception as exc:
            # with_transaction handles transient/unknown-commit retries. Never compensate
            # an ambiguous commit by deleting another writer's durable records.
            raise PersistenceError("Atomic acceptance failed: " + type(exc).__name__) from exc

    def save_match_transition(
        self,
        match: ManagedMatch,
        *,
        release_players: bool = False,
        history_record: HistoricalMatchRecord | None = None,
        expected_generation: int | None = None,
        expected_match: ManagedMatch | None = None,
    ) -> None:
        doc = _serialize_match(match)
        existing = self._db["matches"].find_one({"_id": match.match_id})
        prior = _serialize_match(expected_match) if expected_match is not None else None
        if expected_match is not None and (
            match.generation < expected_match.generation
            or (expected_generation is not None and expected_generation != expected_match.generation)
        ):
            raise PersistenceConflictError("Inconsistent match generation fence")
        if expected_match is not None:
            if existing is None or _doc_to_match(existing) != expected_match:
                raise PersistenceConflictError("Match changed since it was read")
            # Legacy optional fields may be absent. Compare their read-time absence,
            # not their deserialized default, in the actual atomic predicate.
            prior = {k: existing[k] if k in existing else {"$exists": False} for k in prior}
        if existing is not None:
            if "acceptance_owner" in existing:
                doc["acceptance_owner"] = existing["acceptance_owner"]
            existing_status = MatchLifecycleStatus(str(existing.get("status")))
            if existing_status in TERMINAL_MATCH_STATUSES:
                terminal_same = (
                    existing_status is match.status
                    and int(existing.get("generation", 1)) == int(match.generation)
                    and existing.get("outcome") == doc.get("outcome")
                )
                if terminal_same:
                    # Idempotent replay: preserve terminal gameplay data, but keep
                    # UI metadata current and complete any missed side effects.
                    if prior is not None:
                        result = self._db["matches"].update_one(
                            prior,
                            {"$set": {
                                "message_refs": doc.get("message_refs", []),
                                "display_state": doc.get("display_state", {}),
                            }},
                        )
                    if prior is not None and result.matched_count != 1:
                        raise PersistenceConflictError("Terminal metadata changed since it was read")
                    if release_players:
                        self._db["active_player_locks"].delete_many(
                            {"match_id": match.match_id}
                        )
                    if history_record is not None:
                        persisted_completed_at = existing.get("updated_at")
                        replay_history = history_record
                        if persisted_completed_at is not None:
                            replay_history = replace(
                                history_record, completed_at=float(persisted_completed_at)
                            )
                        self._db["match_history"].update_one(
                            {"_id": replay_history.match_id},
                            {"$setOnInsert": _serialize_history(replay_history)},
                            upsert=True,
                        )
                    return
                raise PersistenceConflictError(
                    f"Terminal match {match.match_id} cannot be overwritten"
                )
        if existing is not None:
            if prior is None and (expected_generation is None or match.generation != expected_generation + 1):
                raise PersistenceConflictError("Active replacement requires an advancing CAS or exact prior state")
            predicate = prior or {"_id": match.match_id, "generation": expected_generation}
            predicate = {**predicate, "status": {"$nin": [s.value for s in TERMINAL_MATCH_STATUSES]},
                         "pending_commit": {"$ne": True}}
            result = self._db["matches"].replace_one(predicate, doc)
            if result.matched_count != 1:
                raise PersistenceConflictError("Concurrent match modification")
        elif expected_match is not None or expected_generation is not None:
            raise PersistenceConflictError("Expected match no longer exists")
        else:
            self._db["matches"].insert_one(doc)
        if release_players:
            self._db["active_player_locks"].delete_many({"match_id": match.match_id})
        if history_record is not None:
            self._db["match_history"].update_one(
                {"_id": history_record.match_id},
                {"$setOnInsert": _serialize_history(history_record)},
                upsert=True,
            )

    def load_match(self, match_id: str) -> ManagedMatch | None:
        doc = self._db["matches"].find_one({"_id": match_id, "pending_commit": {"$ne": True}})
        return _doc_to_match(doc) if doc is not None else None

    def load_active_matches(self) -> list[ManagedMatch]:
        docs = self._db["matches"].find(
            {"status": MatchLifecycleStatus.DRAFTING.value, "pending_commit": {"$ne": True}}
        )
        items = [_doc_to_match(d) for d in docs]
        items.sort(key=lambda m: m.created_at)
        return items

    def load_terminal_matches(self) -> list[ManagedMatch]:
        docs = self._db["matches"].find(
            {
                "status": {
                    "$in": [status.value for status in TERMINAL_MATCH_STATUSES]
                }
            }
        )
        items = [_doc_to_match(d) for d in docs]
        items.sort(key=lambda m: m.created_at)
        return items

    def load_terminal_matches_missing_history(self) -> list[str]:
        match_ids = [
            str(doc.get("match_id", doc.get("_id", "")))
            for doc in self._db["matches"].find(
                {
                    "status": {
                        "$in": [status.value for status in TERMINAL_MATCH_STATUSES]
                    }
                },
                {"match_id": 1},
            )
        ]
        match_ids = [mid for mid in match_ids if mid]
        if not match_ids:
            return []
        present = {
            str(doc["_id"])
            for doc in self._db["match_history"].find(
                {"_id": {"$in": match_ids}}, {"_id": 1}
            )
        }
        return [mid for mid in match_ids if mid not in present]

    def load_active_player_locks(self) -> dict[str, str]:
        return {
            str(d["player_id"]): str(d["match_id"])
            for d in self._db["active_player_locks"].find({})
        }

    def release_match_locks(self, match_id: str) -> None:
        """Release persistent player locks for a match by ID (idempotent)."""
        self._db["active_player_locks"].delete_many({"match_id": match_id})

    def reconcile_orphan_locks(self, *, min_age_seconds: float = 0.0) -> int:
        """Repair orphan locks transactionally; quarantine legacy pending accepts."""
        def reconcile(db: Any) -> int:
            removed = 0
            for lock in list(db["active_player_locks"].find({})):
                match = db["matches"].find_one({"_id": lock.get("match_id")})
                # Legacy pending accepts have no reliable owner lease. Quarantine them;
                # age alone cannot establish that an old process has stopped writing.
                if match is not None and match.get("pending_commit") is True:
                    continue
                if match is None or match.get("status") in {s.value for s in TERMINAL_MATCH_STATUSES}:
                    result = db["active_player_locks"].delete_many(
                        {"_id": lock["_id"], "match_id": lock.get("match_id")})
                    removed += result.deleted_count
            for match in db["matches"].find({"status": MatchLifecycleStatus.DRAFTING.value,
                                             "pending_commit": {"$ne": True}}):
                # A real write creates a conflict with concurrent terminal transitions;
                # snapshot reads alone cannot fence recreation of missing locks.
                db["matches"].update_one(
                    {"_id": match["_id"], "status": MatchLifecycleStatus.DRAFTING.value},
                    {"$inc": {"recovery_revision": 1}})
                for pid in (match["player_1_id"], match["player_2_id"]):
                    db["active_player_locks"].update_one(
                        {"_id": pid}, {"$setOnInsert": {"_id": pid, "player_id": pid,
                        "match_id": match["match_id"], "updated_at": _utc_now()}}, upsert=True)
            return removed
        return mongo_transaction(self._db, reconcile)

    def recover_legacy_pending_acceptance(self, match_id: str, *, writers_stopped: bool = False) -> bool:
        """Abort and archive one incomplete legacy acceptance during maintenance only.

        The operator must stop every old writer externally. A timestamp cannot prove
        quiescence. This method never operates on terminal or committed matches.
        """
        if writers_stopped is not True:
            raise PersistenceConflictError("Recovery requires all legacy writers to be stopped")

        def recover(db: Any) -> bool:
            match = db["matches"].find_one({"_id": match_id})
            if match is None:
                return False
            if (match.get("pending_commit") is not True
                    or match.get("status") != MatchLifecycleStatus.DRAFTING.value
                    or db["match_history"].find_one({"_id": match_id}) is not None):
                raise PersistenceConflictError("Only an uncommitted legacy acceptance can be recovered")
            challenge = db["challenges"].find_one({"_id": match.get("challenge_id")})
            if challenge is None or challenge.get("status") not in {
                ChallengeStatus.OPEN.value, ChallengeStatus.ACCEPTED.value
            } or challenge.get("match_id") not in {None, match_id}:
                raise PersistenceConflictError("Legacy challenge ownership requires manual investigation")
            locks = list(db["active_player_locks"].find({"match_id": match_id}))
            # Preserve every removed record in the private database, never in logs/Git.
            db["acceptance_recovery_archive"].insert_one({
                "_id": match_id, "match": match, "challenge": challenge,
                "locks": locks, "action": "abort_legacy_pending", "recovered_at": _utc_now(),
            })
            generation = int(challenge.get("generation", 1))
            result = db["challenges"].update_one(
                {"_id": challenge["_id"], **_challenge_generation_filter(generation)},
                {"$set": {"status": ChallengeStatus.OPEN.value, "accepted_by": None,
                          "match_id": None, "generation": generation + 1}},
            )
            if result.matched_count != 1:
                raise PersistenceConflictError("Legacy challenge changed during recovery")
            db["active_player_locks"].delete_many({"match_id": match_id})
            db["matches"].delete_many({"_id": match_id, "pending_commit": True})
            return True

        return mongo_transaction(self._db, recover)

    # ------------------------------------------------------------------
    # History & Profiles
    # ------------------------------------------------------------------

    def get_historical_match(self, match_id: str) -> HistoricalMatchRecord | None:
        doc = self._db["match_history"].find_one({"_id": match_id})
        return _doc_to_history(doc) if doc is not None else None

    def list_match_history(
        self, *, player_id: str | None = None, limit: int | None = 20, offset: int = 0
    ) -> list[HistoricalMatchRecord]:
        query: dict[str, Any] = {}
        if player_id is not None:
            query = {"$or": [{"player_1_id": player_id}, {"player_2_id": player_id}]}
        cursor = self._db["match_history"].find(query).sort("completed_at", -1)
        if offset:
            cursor = cursor.skip(offset)
        if limit is not None:
            cursor = cursor.limit(limit)
        return [_doc_to_history(d) for d in cursor]

    def query_player_history(
        self,
        player_id: str,
        *,
        game_mode: str = "ranked",
        universe_id: str | None = None,
        limit: int = 5,
        offset: int = 0,
    ) -> tuple[list[HistoricalMatchRecord], int]:
        statuses = [s.value for s in COUNTED_HISTORY_STATUSES]
        query: dict[str, Any] = {
            "$or": [{"player_1_id": player_id}, {"player_2_id": player_id}],
            "game_mode": game_mode,
            "status": {"$in": statuses},
        }
        if universe_id and universe_id != "all":
            query["universe_id"] = universe_id
        docs = list(self._db["match_history"].find(query))
        docs.sort(
            key=lambda d: (float(d.get("completed_at", 0.0)), str(d.get("match_id", ""))),
            reverse=True,
        )
        total = len(docs)
        return [_doc_to_history(d) for d in docs[offset : offset + limit]], total

    def compute_genuine_player_statistics(
        self,
        player_id: str,
        *,
        game_mode: str = "ranked",
        universe_id: str | None = None,
    ) -> PlayerStatsSummary:
        """Compute unmodified lifetime statistics strictly from match_history."""
        statuses = [s.value for s in COUNTED_HISTORY_STATUSES]
        query: dict[str, Any] = {
            "$or": [{"player_1_id": player_id}, {"player_2_id": player_id}],
            "game_mode": game_mode,
            "status": {"$in": statuses},
        }
        if universe_id and universe_id != "all":
            query["universe_id"] = universe_id
        docs = list(self._db["match_history"].find(query))
        return summarize_player_records([_doc_to_history(d) for d in docs], player_id)

    def get_player_stat_adjustment(self, player_id: str) -> PlayerStatAdjustment | None:
        doc = self._db["player_stat_adjustments"].find_one({"_id": str(player_id)})
        if doc is None:
            return None
        return PlayerStatAdjustment(
            player_id=str(doc.get("player_id") or doc["_id"]),
            delta_wins=int(doc.get("delta_wins", 0)),
            delta_losses=int(doc.get("delta_losses", 0)),
            delta_draws=int(doc.get("delta_draws", 0)),
            updated_by=str(doc.get("updated_by", "")),
            updated_at=str(doc.get("updated_at", "")),
            reason=str(doc.get("reason") or ""),
        )

    def compute_player_statistics(
        self,
        player_id: str,
        *,
        game_mode: str = "ranked",
        universe_id: str | None = None,
        include_admin_adjustments: bool = True,
    ) -> PlayerStatsSummary:
        genuine = self.compute_genuine_player_statistics(
            player_id, game_mode=game_mode, universe_id=universe_id
        )
        if include_admin_adjustments and game_mode == "ranked" and universe_id in (None, "", "all"):
            adj = self.get_player_stat_adjustment(player_id)
            return apply_stat_adjustment(genuine, adj)
        return genuine

    def apply_player_stats_mutation(
        self,
        player_id: str,
        *,
        mode: str,
        wins: int | None = None,
        losses: int | None = None,
        draws: int | None = None,
        updated_by: str,
        reason: str = "",
    ) -> tuple[PlayerStatsSummary, PlayerStatsSummary, PlayerStatAdjustment | None]:
        """Apply an owner-only statistics adjustment without altering match_history."""
        pid = str(player_id)
        now = _utc_now()
        genuine = self.compute_genuine_player_statistics(pid, game_mode="ranked", universe_id=None)
        cur_adj = self.get_player_stat_adjustment(pid)
        prev_stats = apply_stat_adjustment(genuine, cur_adj)

        if mode == "restore":
            self._db["player_stat_adjustments"].delete_one({"_id": pid})
            return prev_stats, genuine, None

        if mode == "reset":
            new_w, new_l, new_d = 0, 0, 0
        elif mode == "set":
            new_w = prev_stats.victories if wins is None else int(wins)
            new_l = prev_stats.defeats if losses is None else int(losses)
            new_d = prev_stats.draws if draws is None else int(draws)
        elif mode == "add":
            new_w = prev_stats.victories + (0 if wins is None else int(wins))
            new_l = prev_stats.defeats + (0 if losses is None else int(losses))
            new_d = prev_stats.draws + (0 if draws is None else int(draws))
        else:
            raise ValueError(f"Unsupported stats mutation mode: {mode}")

        if new_w < 0 or new_l < 0 or new_d < 0:
            raise ValueError("Resulting victories, defeats, and draws must be non-negative integers.")

        dw = new_w - int(genuine.victories)
        dl = new_l - int(genuine.defeats)
        dd = new_d - int(genuine.draws)
        self._db["player_stat_adjustments"].replace_one(
            {"_id": pid},
            {
                "_id": pid,
                "player_id": pid,
                "delta_wins": dw,
                "delta_losses": dl,
                "delta_draws": dd,
                "updated_by": str(updated_by),
                "updated_at": now,
                "reason": str(reason),
            },
            upsert=True,
        )
        new_adj = PlayerStatAdjustment(
            player_id=pid,
            delta_wins=dw,
            delta_losses=dl,
            delta_draws=dd,
            updated_by=str(updated_by),
            updated_at=now,
            reason=str(reason),
        )
        return prev_stats, apply_stat_adjustment(genuine, new_adj), new_adj

    def list_player_history_universes(self, player_id: str) -> list[str]:
        statuses = [s.value for s in COUNTED_HISTORY_STATUSES]
        docs = list(
            self._db["match_history"].find(
                {
                    "$or": [{"player_1_id": player_id}, {"player_2_id": player_id}],
                    "status": {"$in": statuses},
                }
            )
        )
        return sorted({str(d.get("universe_id", "")) for d in docs if d.get("universe_id")})

    def get_match_duration_seconds(self, match_id: str) -> float | None:
        doc = self._db["matches"].find_one({"_id": match_id})
        if doc is None:
            return None
        return max(0.0, float(doc.get("updated_at", 0.0)) - float(doc.get("created_at", 0.0)))

    def get_player_display_names(self, player_ids: list[str] | tuple[str, ...]) -> dict[str, str]:
        cleaned = [str(pid) for pid in player_ids if pid]
        if not cleaned:
            return {}
        docs = list(self._db["player_profiles"].find({"_id": {"$in": cleaned}}))
        return {str(d["player_id"]): str(d["display_name"]) for d in docs if d.get("display_name")}

    def upsert_player_profile(
        self, player_id: str, display_name: str, username: str | None = None
    ) -> None:
        self._db["player_profiles"].replace_one(
            {"_id": player_id},
            {
                "_id": player_id,
                "player_id": player_id,
                "display_name": display_name,
                "username": username,
                "updated_at": _utc_now(),
            },
            upsert=True,
        )

    def load_player_names(self) -> dict[str, str]:
        return {
            str(d["player_id"]): str(d["display_name"])
            for d in self._db["player_profiles"].find({})
            if d.get("display_name")
        }

    # ------------------------------------------------------------------
    # Media Assets & Cache (metadata only, NO binaries)
    # ------------------------------------------------------------------

    def save_media_cache(
        self,
        media_key: str,
        telegram_file_id: str,
        *,
        character_id: str = "",
        source_ref: str = "",
    ) -> None:
        self.upsert_media_asset(
            media_key=media_key,
            character_id=character_id,
            universe_id="",
            source_url=source_ref,
            telegram_file_id=telegram_file_id,
            upload_status="uploaded",
        )

    def get_media_cache(self, media_key: str) -> str | None:
        doc = self._db["media_assets"].find_one({"_id": media_key})
        if doc and doc.get("upload_status") == "uploaded" and doc.get("telegram_file_id"):
            return str(doc["telegram_file_id"])
        return None

    def upsert_media_asset(
        self,
        *,
        media_key: str,
        character_id: str,
        universe_id: str,
        source_url: str,
        telegram_file_id: str,
        telegram_file_unique_id: str = "",
        channel_id: str = "",
        channel_message_id: int | None = None,
        bot_username: str = "",
        image_hash: str = "",
        source_checksum: str = "",
        verification_status: str = "pending",
        upload_status: str = "uploaded",
        attribution: str = "",
        last_error: str = "",
    ) -> None:
        now = _utc_now()
        self._db["media_assets"].replace_one(
            {"_id": media_key},
            {
                "_id": media_key,
                "media_key": media_key,
                "character_id": character_id,
                "universe_id": universe_id,
                "source_url": source_url,
                "telegram_file_id": telegram_file_id,
                "telegram_file_unique_id": telegram_file_unique_id,
                "channel_id": channel_id,
                "channel_message_id": channel_message_id,
                "bot_username": bot_username,
                "image_hash": image_hash,
                "source_checksum": source_checksum,
                "verification_status": verification_status,
                "upload_status": upload_status,
                "attribution": attribution,
                "last_error": last_error,
                "last_validated_at": now,
                "updated_at": now,
            },
            upsert=True,
        )

    def get_media_asset_by_character(self, character_id: str) -> dict[str, Any] | None:
        docs = list(self._db["media_assets"].find({"character_id": character_id}))
        if not docs:
            return None
        docs.sort(key=lambda d: str(d.get("updated_at", "")), reverse=True)
        return dict(docs[0])

    def get_media_stats(self, universe_id: str | None = None) -> dict[str, int]:
        query = {"universe_id": universe_id} if universe_id else {}
        docs = list(self._db["media_assets"].find(query))
        counts: dict[str, int] = {}
        for d in docs:
            st = str(d.get("upload_status", "pending"))
            counts[st] = counts.get(st, 0) + 1
        return {
            "total": len(docs),
            "uploaded": counts.get("uploaded", 0),
            "pending": counts.get("pending", 0),
            "failed": counts.get("failed", 0),
        }

    def list_failed_media_assets(
        self, universe_id: str | None = None, *, limit: int = 200
    ) -> list[dict[str, Any]]:
        query: dict[str, Any] = {"universe_id": universe_id} if universe_id else {}
        docs = sorted(
            self._db["media_assets"].find(query),
            key=lambda d: (str(d.get("updated_at", "")), str(d.get("media_key", ""))),
            reverse=True,
        )
        latest_by_char: dict[str, dict[str, Any]] = {}
        for d in docs:
            cid = str(d.get("character_id", ""))
            if cid not in latest_by_char:
                latest_by_char[cid] = {k: v for k, v in d.items() if k != "_id"}
        failed = [
            d
            for d in latest_by_char.values()
            if str(d.get("upload_status") or "") == "failed"
        ]
        failed.sort(key=lambda d: (str(d.get("universe_id", "")), str(d.get("character_id", ""))))
        return failed[:limit]

    def list_media_assets(
        self, universe_id: str | None = None, *, limit: int = 5000
    ) -> list[dict[str, Any]]:
        query: dict[str, Any] = {"universe_id": universe_id} if universe_id else {}
        docs = sorted(
            self._db["media_assets"].find(query),
            key=lambda d: (str(d.get("updated_at", "")), str(d.get("media_key", ""))),
            reverse=True,
        )
        return [{k: v for k, v in d.items() if k != "_id"} for d in docs[:limit]]

    def record_media_channel_post(
        self,
        *,
        character_id: str,
        universe_id: str,
        media_key: str,
        channel_id: str,
        message_id: int,
        telegram_file_id: str = "",
        status: str = "active",
    ) -> None:
        now = _utc_now()
        cid_str = str(channel_id)
        mid_int = int(message_id)
        self._db["media_channel_posts"].update_one(
            {"channel_id": cid_str, "message_id": mid_int},
            {
                "$set": {
                    "character_id": character_id,
                    "universe_id": universe_id,
                    "media_key": media_key,
                    "channel_id": cid_str,
                    "message_id": mid_int,
                    "telegram_file_id": telegram_file_id,
                    "status": status,
                    "updated_at": now,
                },
                "$setOnInsert": {
                    "superseded_reason": "",
                    "last_delete_error": "",
                    "delete_attempts": 0,
                    "created_at": now,
                },
            },
            upsert=True,
        )

    def list_media_channel_posts(
        self,
        universe_id: str | None = None,
        *,
        character_id: str | None = None,
        status: str | None = None,
        limit: int = 5000,
    ) -> list[dict[str, Any]]:
        query: dict[str, Any] = {}
        if universe_id:
            query["universe_id"] = universe_id
        if character_id:
            query["character_id"] = character_id
        if status:
            query["status"] = status
        docs = sorted(
            self._db["media_channel_posts"].find(query),
            key=lambda d: str(d.get("updated_at", "")),
            reverse=True,
        )
        return [{k: v for k, v in d.items() if k != "_id"} for d in docs[:limit]]

    def mark_channel_post_superseded(
        self,
        *,
        character_id: str,
        keep_message_id: int | None = None,
        channel_id: str | None = None,
        reason: str = "replaced",
    ) -> list[dict[str, Any]]:
        now = _utc_now()
        query: dict[str, Any] = {"character_id": character_id, "status": "active"}
        if keep_message_id is not None:
            query["message_id"] = {"$ne": int(keep_message_id)}
        if channel_id is not None:
            query["channel_id"] = str(channel_id)
        matches = [{k: v for k, v in d.items() if k != "_id"} for d in self._db["media_channel_posts"].find(query)]
        if matches:
            self._db["media_channel_posts"].update_many(
                query,
                {"$set": {"status": "superseded", "superseded_reason": reason, "updated_at": now}},
            )
        return matches

    def mark_channel_post_deleted(self, channel_id: str, message_id: int) -> None:
        now = _utc_now()
        self._db["media_channel_posts"].update_one(
            {"channel_id": str(channel_id), "message_id": int(message_id)},
            {"$set": {"status": "deleted", "last_delete_error": "", "updated_at": now}},
        )

    def record_channel_post_delete_failure(
        self, channel_id: str, message_id: int, error: str
    ) -> None:
        now = _utc_now()
        self._db["media_channel_posts"].update_one(
            {"channel_id": str(channel_id), "message_id": int(message_id)},
            {
                "$set": {"status": "pending_deletion", "last_delete_error": error[:300], "updated_at": now},
                "$inc": {"delete_attempts": 1},
            },
        )

    def acquire_media_upload_lock(
        self, lock_key: str, owner_id: str, *, ttl_seconds: float = 60.0
    ) -> bool:
        import time as _time
        from pymongo.errors import DuplicateKeyError

        now_ts = _time.time()
        expires_at = now_ts + max(5.0, ttl_seconds)
        now_iso = _utc_now()
        try:
            self._db["media_upload_locks"].update_one(
                {
                    "lock_key": lock_key,
                    "$or": [{"expires_at": {"$lte": now_ts}}, {"owner_id": owner_id}],
                },
                {
                    "$set": {
                        "lock_key": lock_key,
                        "owner_id": owner_id,
                        "expires_at": expires_at,
                        "updated_at": now_iso,
                    }
                },
                upsert=True,
            )
            return True
        except DuplicateKeyError:
            return False

    def release_media_upload_lock(self, lock_key: str, owner_id: str) -> None:
        self._db["media_upload_locks"].delete_one({"lock_key": lock_key, "owner_id": owner_id})

    def record_error_event(self, event: dict[str, Any]) -> tuple[str, int, bool]:
        now = _utc_now()
        fp = str(event["fingerprint"])
        existing = self._db["error_events"].find_one({"fingerprint": fp})
        if existing is not None:
            eid = str(existing["error_id"])
            cnt = int(existing.get("occurrence_count", 1)) + 1
            new_status = "open" if existing.get("status") == "resolved" else str(existing.get("status", "open"))
            self._db["error_events"].update_one(
                {"error_id": eid},
                {
                    "$set": {
                        "last_seen": now,
                        "status": new_status,
                        "build_commit": str(event.get("build_commit") or ""),
                        "message": str(event.get("message") or ""),
                        "traceback": str(event.get("traceback") or ""),
                    },
                    "$inc": {"occurrence_count": 1},
                },
            )
            return eid, cnt, False
        eid = str(event["error_id"])
        self._db["error_events"].insert_one(
            {
                "error_id": eid,
                "fingerprint": fp,
                "severity": str(event.get("severity") or "error"),
                "build_commit": str(event.get("build_commit") or ""),
                "exception_type": str(event.get("exception_type") or "Exception"),
                "message": str(event.get("message") or ""),
                "traceback": str(event.get("traceback") or ""),
                "file_path": str(event.get("file_path") or ""),
                "line_no": int(event.get("line_no") or 0),
                "module": str(event.get("module") or ""),
                "handler": str(event.get("handler") or ""),
                "command": str(event.get("command") or ""),
                "callback_data": str(event.get("callback_data") or ""),
                "character_id": str(event.get("character_id") or ""),
                "universe_id": str(event.get("universe_id") or ""),
                "match_id": str(event.get("match_id") or ""),
                "job_id": str(event.get("job_id") or ""),
                "context": dict(event.get("context") or {}),
                "occurrence_count": 1,
                "first_seen": now,
                "last_seen": now,
                "status": "open",
                "muted": 0,
                "resolution_note": "",
                "retest_history": [],
            }
        )
        return eid, 1, True

    def list_error_events(
        self,
        *,
        status: str | None = None,
        severity: str | None = None,
        module: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        query: dict[str, Any] = {}
        if status:
            query["status"] = status
        if severity:
            query["severity"] = severity
        if module:
            query["module"] = module
        docs = sorted(
            self._db["error_events"].find(query),
            key=lambda d: str(d.get("last_seen", "")),
            reverse=True,
        )
        return [{k: v for k, v in d.items() if k != "_id"} for d in docs[:limit]]

    def get_error_event(self, error_id: str) -> dict[str, Any] | None:
        doc = self._db["error_events"].find_one({"error_id": error_id})
        return {k: v for k, v in doc.items() if k != "_id"} if doc is not None else None

    def update_error_event_status(
        self,
        error_id: str,
        *,
        status: str | None = None,
        resolved_by: int | None = None,
        muted: bool | None = None,
        resolution_note: str | None = None,
        last_retest_result: str | None = None,
        retest_entry: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        cur = self.get_error_event(error_id)
        if cur is None:
            return None
        updates: dict[str, Any] = {}
        if status is not None:
            updates["status"] = status
        if resolved_by is not None:
            updates["resolved_by"] = resolved_by
        if muted is not None:
            updates["muted"] = int(muted)
            if muted:
                updates["status"] = "muted"
        if resolution_note is not None:
            updates["resolution_note"] = resolution_note
        if last_retest_result is not None:
            updates["last_retest_result"] = last_retest_result
        if retest_entry is not None:
            hist = list(cur.get("retest_history") or [])
            hist.append(retest_entry)
            updates["retest_history"] = hist[-20:]
            updates["last_retest_result"] = f"{retest_entry.get('status', '')}: {retest_entry.get('detail', '')}"[:240]
        if updates:
            self._db["error_events"].update_one({"error_id": error_id}, {"$set": updates})
        return self.get_error_event(error_id)

    # ------------------------------------------------------------------
    # Admin Audit, Settings & Known Chats
    # ------------------------------------------------------------------

    def record_admin_action(
        self,
        *,
        actor_id: str,
        action: str,
        target_type: str = "",
        target_id: str = "",
        details: dict[str, Any] | None = None,
    ) -> None:
        self._db["admin_audit_log"].insert_one(
            {
                "actor_id": actor_id,
                "action": action,
                "target_type": target_type,
                "target_id": target_id,
                "details": details or {},
                "created_at": _utc_now(),
            }
        )

    def list_admin_audit_log(self, *, limit: int = 20) -> list[dict[str, Any]]:
        docs = list(self._db["admin_audit_log"].find({}))
        docs.sort(key=lambda d: str(d.get("created_at", "")), reverse=True)
        return [dict(d) for d in docs[:limit]]

    def get_setting(self, key: str, default: str = "") -> str:
        doc = self._db["bot_settings"].find_one({"_id": key})
        return str(doc["value"]) if doc is not None and "value" in doc else default

    def set_setting(self, key: str, value: str) -> None:
        self._db["bot_settings"].replace_one(
            {"_id": key},
            {"_id": key, "key": key, "value": str(value), "updated_at": _utc_now()},
            upsert=True,
        )

    def upsert_known_chat(self, chat_id: str, chat_type: str, title: str | None = None) -> None:
        self._db["known_chats"].replace_one(
            {"_id": str(chat_id)},
            {
                "_id": str(chat_id),
                "chat_id": str(chat_id),
                "chat_type": chat_type,
                "title": title,
                "updated_at": _utc_now(),
            },
            upsert=True,
        )

    def list_known_chats(self, *, chat_type: str | None = None) -> list[str]:
        query = {"chat_type": chat_type} if chat_type else {}
        return [str(d["chat_id"]) for d in self._db["known_chats"].find(query)]

    def integrity_check(self) -> tuple[bool, str]:
        try:
            self._db.command("ping")
            return True, "mongodb ok"
        except Exception as exc:
            return False, f"mongodb error: {type(exc).__name__}"

    def get_stats_snapshot(self) -> dict[str, int]:
        return {
            "total_users": self._db["player_profiles"].count_documents({}),
            "private_chats": self._db["known_chats"].count_documents({"chat_type": "private"}),
            "group_chats": self._db["known_chats"].count_documents(
                {"chat_type": {"$in": ["group", "supergroup"]}}
            ),
            "active_matches": self._db["matches"].count_documents(
                {"status": MatchLifecycleStatus.DRAFTING.value}
            ),
            "completed_matches": self._db["matches"].count_documents(
                {"status": {"$ne": MatchLifecycleStatus.DRAFTING.value}}
            ),
            "total_history": self._db["match_history"].count_documents({}),
            "open_challenges": self._db["challenges"].count_documents(
                {"status": ChallengeStatus.OPEN.value}
            ),
        }

    # ------------------------------------------------------------------
    # Roles & Staff Persistence
    # ------------------------------------------------------------------

    def list_admin_roles(self, *, include_archived: bool = False) -> list[Any]:
        from app.telegram.permissions import RoleRecord

        query = {} if include_archived else {"is_archived": {"$ne": True}}
        docs = list(self._db["admin_roles"].find(query))
        docs.sort(key=lambda d: (bool(d.get("is_archived", False)), str(d.get("name", "")).lower()))
        return [
            RoleRecord(
                role_id=str(d["role_id"]),
                name=str(d["name"]),
                emoji=str(d.get("emoji", "🛡️")),
                description=str(d.get("description", "")),
                permissions=tuple(d.get("permissions", ())),
                universe_scope=str(d.get("universe_scope", "all")),
                allowed_universes=tuple(d.get("allowed_universes", ())),
                is_archived=bool(d.get("is_archived", False)),
                is_system=bool(d.get("is_system", False)),
                created_at=str(d.get("created_at", "")),
                updated_at=str(d.get("updated_at", "")),
            )
            for d in docs
        ]

    def get_admin_role(self, role_id: str) -> Any | None:
        from app.telegram.permissions import RoleRecord

        d = self._db["admin_roles"].find_one({"_id": role_id})
        if d is None:
            return None
        return RoleRecord(
            role_id=str(d["role_id"]),
            name=str(d["name"]),
            emoji=str(d.get("emoji", "🛡️")),
            description=str(d.get("description", "")),
            permissions=tuple(d.get("permissions", ())),
            universe_scope=str(d.get("universe_scope", "all")),
            allowed_universes=tuple(d.get("allowed_universes", ())),
            is_archived=bool(d.get("is_archived", False)),
            is_system=bool(d.get("is_system", False)),
            created_at=str(d.get("created_at", "")),
            updated_at=str(d.get("updated_at", "")),
        )

    def save_admin_role(self, role: Any) -> None:
        now = _utc_now()
        self._db["admin_roles"].replace_one(
            {"_id": role.role_id},
            {
                "_id": role.role_id,
                "role_id": role.role_id,
                "name": role.name,
                "emoji": role.emoji,
                "description": role.description,
                "permissions": list(role.permissions),
                "universe_scope": role.universe_scope,
                "allowed_universes": list(role.allowed_universes),
                "is_archived": bool(role.is_archived),
                "is_system": bool(role.is_system),
                "created_at": role.created_at or now,
                "updated_at": role.updated_at or now,
            },
            upsert=True,
        )

    def list_admin_staff(self, *, include_removed: bool = False) -> list[Any]:
        from app.telegram.permissions import StaffRecord

        query = {} if include_removed else {"status": {"$ne": "removed"}}
        docs = list(self._db["admin_staff"].find(query))
        docs.sort(key=lambda d: str(d.get("display_name", "")).lower())
        return [
            StaffRecord(
                user_id=int(d["user_id"]),
                display_name=str(d.get("display_name", "")),
                username=d.get("username"),
                role_id=str(d["role_id"]),
                status=str(d.get("status", "active")),
                expires_at=d.get("expires_at"),
                added_by=int(d.get("added_by", 0) or 0),
                created_at=str(d.get("created_at", "")),
                updated_at=str(d.get("updated_at", "")),
            )
            for d in docs
        ]

    def get_admin_staff(self, user_id: int | str) -> Any | None:
        from app.telegram.permissions import StaffRecord

        d = self._db["admin_staff"].find_one({"_id": str(user_id)})
        if d is None:
            return None
        return StaffRecord(
            user_id=int(d["user_id"]),
            display_name=str(d.get("display_name", "")),
            username=d.get("username"),
            role_id=str(d["role_id"]),
            status=str(d.get("status", "active")),
            expires_at=d.get("expires_at"),
            added_by=int(d.get("added_by", 0) or 0),
            created_at=str(d.get("created_at", "")),
            updated_at=str(d.get("updated_at", "")),
        )

    def save_admin_staff(self, staff: Any) -> None:
        now = _utc_now()
        uid = str(staff.user_id)
        self._db["admin_staff"].replace_one(
            {"_id": uid},
            {
                "_id": uid,
                "user_id": uid,
                "display_name": staff.display_name,
                "username": staff.username,
                "role_id": staff.role_id,
                "status": staff.status,
                "expires_at": staff.expires_at,
                "added_by": str(staff.added_by),
                "created_at": staff.created_at or now,
                "updated_at": staff.updated_at or now,
            },
            upsert=True,
        )

    def list_known_users(self, *, limit: int = 30, search: str = "") -> list[dict[str, Any]]:
        import re

        q = search.strip()
        query: dict[str, Any] = {}
        if q:
            pattern = re.escape(q)
            query = {
                "$or": [
                    {"display_name": {"$regex": pattern, "$options": "i"}},
                    {"username": {"$regex": pattern, "$options": "i"}},
                    {"player_id": {"$regex": pattern, "$options": "i"}},
                ]
            }
        cursor = (
            self._db["player_profiles"]
            .find(query, {"player_id": 1, "display_name": 1, "username": 1})
            .sort("updated_at", -1)
            .limit(max(1, int(limit)))
        )
        return [
            {
                "user_id": str(d.get("player_id") or d.get("_id") or ""),
                "display_name": str(d.get("display_name") or ""),
                "username": d.get("username"),
            }
            for d in cursor
        ]

    # ------------------------------------------------------------------
    # Character Management 2.0 Persistence
    # ------------------------------------------------------------------

    def get_character_description_state(self, character_id: str) -> dict[str, Any] | None:
        d = self._db["character_descriptions"].find_one({"_id": character_id})
        if d is None:
            return None
        return {
            "character_id": str(d["character_id"]),
            "draft_text": str(d.get("draft_text", "")),
            "published_text": str(d.get("published_text", "")),
            "approved": bool(d.get("approved", False)),
            "updated_by": str(d.get("updated_by", "")),
            "updated_at": str(d.get("updated_at", "")),
            "published_at": d.get("published_at"),
        }

    def list_character_description_states(self) -> list[dict[str, Any]]:
        return [
            {
                "character_id": str(d["character_id"]),
                "draft_text": str(d.get("draft_text", "")),
                "published_text": str(d.get("published_text", "")),
                "approved": bool(d.get("approved", False)),
                "updated_by": str(d.get("updated_by", "")),
                "updated_at": str(d.get("updated_at", "")),
                "published_at": d.get("published_at"),
            }
            for d in self._db["character_descriptions"].find({})
        ]

    def save_character_description_state(
        self,
        character_id: str,
        *,
        draft_text: str,
        published_text: str,
        approved: bool,
        updated_by: str,
        published_at: str | None = None,
    ) -> None:
        existing = self.get_character_description_state(character_id)
        pub_at = published_at or (existing.get("published_at") if existing else None)
        self._db["character_descriptions"].replace_one(
            {"_id": character_id},
            {
                "_id": character_id,
                "character_id": character_id,
                "draft_text": draft_text,
                "published_text": published_text,
                "approved": bool(approved),
                "updated_by": str(updated_by),
                "updated_at": _utc_now(),
                "published_at": pub_at,
            },
            upsert=True,
        )

    def record_character_revision(
        self,
        character_id: str,
        *,
        revision_kind: str,
        payload: dict[str, Any],
        actor_id: str,
    ) -> str:
        import uuid as _uuid

        rid = f"rev_{_uuid.uuid4().hex[:12]}"
        self._db["character_revisions"].insert_one(
            {
                "_id": rid,
                "revision_id": rid,
                "character_id": character_id,
                "revision_kind": revision_kind,
                "payload": payload,
                "actor_id": str(actor_id),
                "created_at": _utc_now(),
            }
        )
        return rid

    def list_character_revisions(
        self,
        character_id: str,
        *,
        revision_kind: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        query: dict[str, Any] = {"character_id": character_id}
        if revision_kind is not None:
            query["revision_kind"] = revision_kind
        cursor = (
            self._db["character_revisions"]
            .find(query)
            .sort("created_at", -1)
            .limit(max(1, int(limit)))
        )
        return [
            {
                "revision_id": str(d.get("revision_id") or d["_id"]),
                "character_id": str(d["character_id"]),
                "revision_kind": str(d["revision_kind"]),
                "payload": dict(d.get("payload", {})),
                "actor_id": str(d.get("actor_id", "")),
                "created_at": str(d.get("created_at", "")),
            }
            for d in cursor
        ]

    def get_character_revision(self, revision_id: str | int) -> dict[str, Any] | None:
        d = self._db["character_revisions"].find_one({"_id": str(revision_id)})
        if d is None:
            return None
        return {
            "revision_id": str(d.get("revision_id") or d["_id"]),
            "character_id": str(d["character_id"]),
            "revision_kind": str(d["revision_kind"]),
            "payload": dict(d.get("payload", {})),
            "actor_id": str(d.get("actor_id", "")),
            "created_at": str(d.get("created_at", "")),
        }

    def get_character_wizard_draft(self, admin_id: str) -> dict[str, Any] | None:
        d = self._db["character_wizard_drafts"].find_one({"_id": str(admin_id)})
        if d is None:
            return None
        return {
            "admin_id": str(d["admin_id"]),
            "universe_id": str(d["universe_id"]),
            "payload": dict(d.get("payload", {})),
            "updated_at": str(d.get("updated_at", "")),
        }

    def save_character_wizard_draft(
        self, admin_id: str, universe_id: str, payload: dict[str, Any]
    ) -> None:
        self._db["character_wizard_drafts"].replace_one(
            {"_id": str(admin_id)},
            {
                "_id": str(admin_id),
                "admin_id": str(admin_id),
                "universe_id": universe_id,
                "payload": payload,
                "updated_at": _utc_now(),
            },
            upsert=True,
        )

    def clear_character_wizard_draft(self, admin_id: str) -> None:
        self._db["character_wizard_drafts"].delete_one({"_id": str(admin_id)})

    def get_character_archive_state(self, character_id: str) -> dict[str, Any] | None:
        d = self._db["character_archive_state"].find_one({"_id": character_id})
        if d is None:
            return None
        return {
            "character_id": str(d["character_id"]),
            "is_archived": bool(d.get("is_archived", False)),
            "gameplay_enabled": bool(d.get("gameplay_enabled", True)),
            "updated_by": str(d.get("updated_by", "")),
            "updated_at": str(d.get("updated_at", "")),
        }

    def set_character_archive_state(
        self,
        character_id: str,
        *,
        is_archived: bool,
        gameplay_enabled: bool = True,
        updated_by: str,
    ) -> None:
        self._db["character_archive_state"].replace_one(
            {"_id": character_id},
            {
                "_id": character_id,
                "character_id": character_id,
                "is_archived": bool(is_archived),
                "gameplay_enabled": bool(gameplay_enabled),
                "updated_by": str(updated_by),
                "updated_at": _utc_now(),
            },
            upsert=True,
        )

    def list_archived_character_ids(self) -> set[str]:
        return {
            str(d["character_id"])
            for d in self._db["character_archive_state"].find({"is_archived": True}, {"character_id": 1})
        }

    def list_disabled_gameplay_character_ids(self) -> set[str]:
        return {
            str(d["character_id"])
            for d in self._db["character_archive_state"].find(
                {"$or": [{"is_archived": True}, {"gameplay_enabled": False}]},
                {"character_id": 1},
            )
        }

    # ------------------------------------------------------------------
    # Bulk Import History
    # ------------------------------------------------------------------

    def record_bulk_import(
        self,
        *,
        import_id: str,
        universe_id: str,
        actor_id: str,
        summary: dict[str, Any],
        undo_payload: dict[str, Any],
    ) -> None:
        self._db["bulk_import_history"].insert_one(
            {
                "_id": import_id,
                "import_id": import_id,
                "universe_id": universe_id,
                "actor_id": str(actor_id),
                "summary": summary,
                "undo_payload": undo_payload,
                "undone": False,
                "created_at": _utc_now(),
            }
        )

    def list_bulk_imports(self, *, limit: int = 10) -> list[dict[str, Any]]:
        cursor = (
            self._db["bulk_import_history"]
            .find({})
            .sort("created_at", -1)
            .limit(max(1, int(limit)))
        )
        return [
            {
                "import_id": str(d["import_id"]),
                "universe_id": str(d["universe_id"]),
                "actor_id": str(d.get("actor_id", "")),
                "summary": dict(d.get("summary", {})),
                "undo_payload": dict(d.get("undo_payload", {})),
                "undone": bool(d.get("undone", False)),
                "created_at": str(d.get("created_at", "")),
            }
            for d in cursor
        ]

    def get_bulk_import(self, import_id: str) -> dict[str, Any] | None:
        d = self._db["bulk_import_history"].find_one({"_id": import_id})
        if d is None:
            return None
        return {
            "import_id": str(d["import_id"]),
            "universe_id": str(d["universe_id"]),
            "actor_id": str(d.get("actor_id", "")),
            "summary": dict(d.get("summary", {})),
            "undo_payload": dict(d.get("undo_payload", {})),
            "undone": bool(d.get("undone", False)),
            "created_at": str(d.get("created_at", "")),
        }

    def mark_bulk_import_undone(self, import_id: str) -> None:
        self._db["bulk_import_history"].update_one(
            {"_id": import_id}, {"$set": {"undone": True}}
        )

    # ------------------------------------------------------------------
    # Dynamic Universe Metadata
    # ------------------------------------------------------------------

    def get_universe_metadata(self, universe_id: str) -> dict[str, Any]:
        d = self._db["universe_metadata"].find_one({"_id": universe_id})
        if d is None:
            return {
                "universe_id": universe_id,
                "aliases": [],
                "emoji": "🌌",
                "artwork_url": "",
                "canon_guidelines": "",
                "ranked_enabled": True,
                "friendly_enabled": True,
                "is_archived": False,
                "updated_at": "",
            }
        return {
            "universe_id": str(d["universe_id"]),
            "aliases": list(d.get("aliases", [])),
            "emoji": str(d.get("emoji", "🌌")),
            "artwork_url": str(d.get("artwork_url", "")),
            "canon_guidelines": str(d.get("canon_guidelines", "")),
            "ranked_enabled": bool(d.get("ranked_enabled", True)),
            "friendly_enabled": bool(d.get("friendly_enabled", True)),
            "is_archived": bool(d.get("is_archived", False)),
            "updated_at": str(d.get("updated_at", "")),
        }

    def save_universe_metadata(self, universe_id: str, **updates: Any) -> dict[str, Any]:
        cur = self.get_universe_metadata(universe_id)
        cur.update(updates)
        now = _utc_now()
        self._db["universe_metadata"].replace_one(
            {"_id": universe_id},
            {
                "_id": universe_id,
                "universe_id": universe_id,
                "aliases": list(cur.get("aliases", [])),
                "emoji": str(cur.get("emoji") or "🌌"),
                "artwork_url": str(cur.get("artwork_url") or ""),
                "canon_guidelines": str(cur.get("canon_guidelines") or ""),
                "ranked_enabled": bool(cur.get("ranked_enabled", True)),
                "friendly_enabled": bool(cur.get("friendly_enabled", True)),
                "is_archived": bool(cur.get("is_archived", False)),
                "updated_at": now,
            },
            upsert=True,
        )
        return self.get_universe_metadata(universe_id)

    # ------------------------------------------------------------------
    # Community: User Moderation, Groups, Support & Broadcasts
    # ------------------------------------------------------------------

    def get_user_moderation(self, user_id: str | int) -> dict[str, Any]:
        d = self._db["user_moderation"].find_one({"_id": str(user_id)})
        if d is None:
            return {
                "user_id": str(user_id),
                "warnings": [],
                "restriction_type": "none",
                "restricted_until": None,
                "reason": "",
                "staff_note": "",
                "updated_by": "",
                "updated_at": "",
            }
        return {
            "user_id": str(d["user_id"]),
            "warnings": list(d.get("warnings", [])),
            "restriction_type": str(d.get("restriction_type", "none")),
            "restricted_until": d.get("restricted_until"),
            "reason": str(d.get("reason", "")),
            "staff_note": str(d.get("staff_note", "")),
            "updated_by": str(d.get("updated_by", "")),
            "updated_at": str(d.get("updated_at", "")),
        }

    def save_user_moderation(self, user_id: str | int, **updates: Any) -> dict[str, Any]:
        cur = self.get_user_moderation(user_id)
        cur.update(updates)
        cur["_id"] = str(user_id)
        cur["user_id"] = str(user_id)
        cur["updated_at"] = _utc_now()
        self._db["user_moderation"].replace_one({"_id": str(user_id)}, cur, upsert=True)
        return self.get_user_moderation(user_id)

    def list_known_groups(self, *, limit: int = 30, search: str = "") -> list[dict[str, Any]]:
        import re

        query: dict[str, Any] = {"chat_type": {"$ne": "private"}}
        if search.strip():
            pat = re.escape(search.strip())
            query["$or"] = [
                {"title": {"$regex": pat, "$options": "i"}},
                {"chat_id": {"$regex": pat, "$options": "i"}},
            ]
        cursor = self._db["known_chats"].find(query).sort("updated_at", -1).limit(max(1, int(limit)))
        return [
            {
                "chat_id": str(d["chat_id"]),
                "chat_type": str(d.get("chat_type", "group")),
                "title": str(d.get("title") or d["chat_id"]),
                "updated_at": str(d.get("updated_at", "")),
            }
            for d in cursor
        ]

    def get_group_settings(self, chat_id: str | int) -> dict[str, Any]:
        d = self._db["group_settings"].find_one({"_id": str(chat_id)})
        if d is None:
            return {
                "chat_id": str(chat_id),
                "ranked_enabled": True,
                "friendly_enabled": True,
                "allowed_universes": [],
                "is_restricted": False,
                "updated_by": "",
                "updated_at": "",
            }
        return {
            "chat_id": str(d["chat_id"]),
            "ranked_enabled": bool(d.get("ranked_enabled", True)),
            "friendly_enabled": bool(d.get("friendly_enabled", True)),
            "allowed_universes": list(d.get("allowed_universes", [])),
            "is_restricted": bool(d.get("is_restricted", False)),
            "updated_by": str(d.get("updated_by", "")),
            "updated_at": str(d.get("updated_at", "")),
        }

    def save_group_settings(self, chat_id: str | int, **updates: Any) -> dict[str, Any]:
        cur = self.get_group_settings(chat_id)
        cur.update(updates)
        cur["_id"] = str(chat_id)
        cur["chat_id"] = str(chat_id)
        cur["updated_at"] = _utc_now()
        self._db["group_settings"].replace_one({"_id": str(chat_id)}, cur, upsert=True)
        return self.get_group_settings(chat_id)

    def save_support_ticket(self, ticket: dict[str, Any]) -> None:
        doc = dict(ticket)
        doc["_id"] = str(ticket["ticket_id"])
        doc["updated_at"] = _utc_now()
        doc.setdefault("created_at", doc["updated_at"])
        self._db["support_tickets"].replace_one({"_id": doc["_id"]}, doc, upsert=True)

    def get_support_ticket(self, ticket_id: str) -> dict[str, Any] | None:
        d = self._db["support_tickets"].find_one({"_id": ticket_id})
        if d is None:
            return None
        d.pop("_id", None)
        return dict(d)

    def list_support_tickets(
        self, *, user_id: str | None = None, status: str | None = None, limit: int = 30
    ) -> list[dict[str, Any]]:
        query: dict[str, Any] = {}
        if user_id is not None:
            query["user_id"] = str(user_id)
        if status is not None and status != "all":
            query["status"] = status
        cursor = self._db["support_tickets"].find(query).sort("updated_at", -1).limit(max(1, int(limit)))
        out = []
        for d in cursor:
            d.pop("_id", None)
            out.append(dict(d))
        return out

    def record_broadcast_history(self, record: dict[str, Any]) -> None:
        doc = dict(record)
        doc["_id"] = str(record["broadcast_id"])
        doc.setdefault("created_at", _utc_now())
        self._db["broadcast_history"].insert_one(doc)

    def list_broadcast_history(self, *, limit: int = 10) -> list[dict[str, Any]]:
        return [
            {k: v for k, v in d.items() if k != "_id"}
            for d in self._db["broadcast_history"].find({}).sort("created_at", -1).limit(max(1, int(limit)))
        ]

    # ------------------------------------------------------------------
    # Owner-Controlled Admin Group Allowlist
    # ------------------------------------------------------------------

    def is_admin_group_allowed(self, chat_id: str | int) -> bool:
        return self._db["admin_allowed_groups"].find_one({"_id": str(chat_id)}) is not None

    def get_admin_allowed_group(self, chat_id: str | int) -> dict[str, str] | None:
        cid = str(chat_id)
        doc = self._db["admin_allowed_groups"].find_one({"_id": cid})
        if doc is None:
            return None
        title = str(doc.get("title") or "")
        if not title:
            kc = self._db["known_chats"].find_one({"_id": cid})
            if kc:
                title = str(kc.get("title") or "")
        return {
            "chat_id": cid,
            "title": title,
            "added_by": str(doc.get("added_by", "")),
            "created_at": str(doc.get("created_at", "")),
            "updated_at": str(doc.get("updated_at", "")),
        }

    def list_admin_allowed_groups(self) -> list[dict[str, str]]:
        known_titles = {
            str(d.get("chat_id") or d["_id"]): str(d.get("title") or "")
            for d in self._db["known_chats"].find({})
            if d.get("title")
        }
        docs = sorted(
            self._db["admin_allowed_groups"].find({}),
            key=lambda d: (str(d.get("created_at", "")), str(d.get("chat_id") or d["_id"])),
        )
        out: list[dict[str, str]] = []
        for d in docs:
            cid = str(d.get("chat_id") or d["_id"])
            title = str(d.get("title") or "") or known_titles.get(cid, "")
            out.append(
                {
                    "chat_id": cid,
                    "title": title,
                    "added_by": str(d.get("added_by", "")),
                    "created_at": str(d.get("created_at", "")),
                    "updated_at": str(d.get("updated_at", "")),
                }
            )
        return out

    def allow_admin_group(
        self, chat_id: str | int, *, title: str = "", added_by: str
    ) -> bool:
        cid = str(chat_id)
        now = _utc_now()
        clean_title = str(title or "").strip()[:120]
        existing = self._db["admin_allowed_groups"].find_one({"_id": cid})
        if existing is not None:
            if clean_title and clean_title != str(existing.get("title") or ""):
                self._db["admin_allowed_groups"].replace_one(
                    {"_id": cid},
                    {
                        "_id": cid,
                        "chat_id": cid,
                        "title": clean_title,
                        "added_by": str(existing.get("added_by", added_by)),
                        "created_at": str(existing.get("created_at", now)),
                        "updated_at": now,
                    },
                    upsert=True,
                )
            return False
        self._db["admin_allowed_groups"].replace_one(
            {"_id": cid},
            {
                "_id": cid,
                "chat_id": cid,
                "title": clean_title,
                "added_by": str(added_by),
                "created_at": now,
                "updated_at": now,
            },
            upsert=True,
        )
        return True

    def deny_admin_group(self, chat_id: str | int) -> bool:
        res = self._db["admin_allowed_groups"].delete_one({"_id": str(chat_id)})
        return int(getattr(res, "deleted_count", 0)) > 0
