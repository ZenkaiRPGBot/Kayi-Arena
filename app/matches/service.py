"""Application-layer Challenge, Matchmaking, and Match Lifecycle Manager (Module 5)."""

from __future__ import annotations

import asyncio
from dataclasses import replace
import random
import secrets
import time
import uuid
from typing import TYPE_CHECKING, Callable

from app.database import CharacterDatabase, MongoCharacterDatabase
from app.engine import (
    DrawSource,
    MatchStatus,
    TerminationReason,
    assign_role,
    shuffle,
    skip_character,
    start_draft,
    terminate_draft,
)
from app.matches.errors import MatchManagementErrorCode
from app.matches.models import (
    ChallengeOperationResult,
    ChallengeRecord,
    ChallengeStatus,
    ChallengeType,
    DraftCommandSelection,
    ManagedMatch,
    MatchDisplayState,
    MatchLifecycleStatus,
    MatchOperationResult,
    MatchOutcomeReason,
    MatchOutcomeSummary,
    MessageReference,
    TimeoutPolicy,
)
from app.persistence.models import (
    TERMINAL_MATCH_STATUSES,
    HistoricalMatchRecord,
    PersistenceConflictError,
    PersistenceError,
    StartupRecoveryReport,
)
from app.resolution import DecidedBy, MatchOutcome, resolve_completed_draft
from app.scoring import DatasetKind

if TYPE_CHECKING:
    from app.persistence.store import SqliteMatchStore

_VALID_GAME_MODES = frozenset({"ranked", "friendly"})
_TERMINAL_RUNTIME_TTL_SECONDS = 600.0
_MAX_RETAINED_TERMINAL_MATCHES = 64
_MAX_RETAINED_CLOSED_CHALLENGES = 64


class MatchManager:
    """Coordinates challenges, matchmaking, draft lifecycle, timeouts, and resolution."""

    def __init__(
        self,
        db: CharacterDatabase,
        *,
        dataset_kind: DatasetKind = DatasetKind.PRODUCTION,
        timeout_policy: TimeoutPolicy | None = None,
        clock: Callable[[], float] | None = None,
        draw_source: DrawSource | None = None,
        universe_rng: random.Random | None = None,
        eligibility_checker: Callable[[str], bool] | None = None,
        store: SqliteMatchStore | None = None,
    ) -> None:
        self.db = db
        self.dataset_kind = dataset_kind
        self.timeout_policy = timeout_policy or TimeoutPolicy()
        self.clock = clock or time.time
        self.draw_source = draw_source
        self._universe_rng = universe_rng or secrets.SystemRandom()
        self._eligibility_checker = eligibility_checker or (lambda _pid: True)
        self._store = store

        self._global_lock = asyncio.Lock()
        self._match_locks: dict[str, asyncio.Lock] = {}
        self._challenges: dict[str, ChallengeRecord] = {}
        self._matches: dict[str, ManagedMatch] = {}
        self._active_match_by_player: dict[str, str] = {}

    def _persist_challenge(self, challenge: ChallengeRecord) -> None:
        if self._store is not None:
            self._store.save_challenge(challenge)
        self.prune_runtime_state()

    def prune_runtime_state(self, *, now: float | None = None) -> dict[str, int]:
        """Bound in-memory runtime state without touching durable history.

        Active matches are always retained. Terminal matches and closed
        challenges are retained only for a short bounded window for UI lookup;
        historical retrieval remains the store's responsibility.
        """
        current = self.clock() if now is None else now
        terminal = [
            match
            for match in self._matches.values()
            if match.status in TERMINAL_MATCH_STATUSES
        ]
        # Without a store there is no durable fallback; terminal results must
        # remain available for idempotent lookups even if runtime grows.
        stale_ids: set[str] = set()
        if self._store is not None:
            stale_ids = {
                match.match_id
                for match in terminal
                if current - match.updated_at > _TERMINAL_RUNTIME_TTL_SECONDS
            }
            if len(terminal) > _MAX_RETAINED_TERMINAL_MATCHES:
                recent = sorted(terminal, key=lambda m: m.updated_at, reverse=True)
                stale_ids.update(
                    match.match_id
                    for match in recent[_MAX_RETAINED_TERMINAL_MATCHES:]
                )
        for match_id in stale_ids:
            self._matches.pop(match_id, None)

        closed = [
            challenge
            for challenge in self._challenges.values()
            if challenge.status is not ChallengeStatus.OPEN
        ]
        stale_challenges: set[str] = set()
        if self._store is not None:
            stale_challenges = {
                challenge.challenge_id
                for challenge in closed
                if current - challenge.created_at > _TERMINAL_RUNTIME_TTL_SECONDS
            }
            if len(closed) > _MAX_RETAINED_CLOSED_CHALLENGES:
                recent_challenges = sorted(
                    closed, key=lambda c: c.created_at, reverse=True
                )
                stale_challenges.update(
                    c.challenge_id
                    for c in recent_challenges[_MAX_RETAINED_CLOSED_CHALLENGES:]
                )
        for challenge_id in stale_challenges:
            self._challenges.pop(challenge_id, None)

        for match_id in list(self._match_locks):
            match = self._matches.get(match_id)
            if match is None or match.status in TERMINAL_MATCH_STATUSES:
                self._match_locks.pop(match_id, None)
        for player_id, match_id in list(self._active_match_by_player.items()):
            match = self._matches.get(match_id)
            if match is None or match.status is not MatchLifecycleStatus.DRAFTING:
                self._active_match_by_player.pop(player_id, None)
        return {
            "retained_matches": len(self._matches),
            "retained_challenges": len(self._challenges),
            "retained_match_locks": len(self._match_locks),
        }

    def _persist_match(
        self,
        match: ManagedMatch,
        *,
        release_players: bool = False,
        expected_generation: int | None = None,
        expected_match: ManagedMatch | None = None,
    ) -> None:
        if self._store is not None:
            history = (
                HistoricalMatchRecord.from_managed_match(match)
                if (release_players and match.outcome is not None)
                else None
            )
            try:
                self._store.save_match_transition(
                    match,
                    release_players=release_players,
                    history_record=history,
                    expected_generation=(expected_generation if expected_generation is not None else
                                         self._matches[match.match_id].generation if match.match_id in self._matches else None),
                    expected_match=expected_match if expected_match is not None else self._matches.get(match.match_id),
                )
            except PersistenceConflictError:
                self._refresh_after_persistence_conflict(match.match_id)
                raise

    def _refresh_after_persistence_conflict(self, match_id: str) -> None:
        stored = self._store.load_match(match_id) if self._store is not None else None
        cached = self._matches.get(match_id)
        players = stored.players if stored is not None else (
            cached.players if cached is not None else None
        )
        if stored is not None:
            self._matches[match_id] = stored
        else:
            self._matches.pop(match_id, None)
        if stored is None or stored.status in TERMINAL_MATCH_STATUSES:
            if players is not None:
                self._release_players(players, match_id)
            if self._store is not None:
                self._store.release_match_locks(match_id)

    def _reconcile_terminal_side_effects(self, match: ManagedMatch) -> None:
        """Ensure a terminal match has history and no lingering player locks."""
        if (
            self._store is None
            or match.outcome is None
            or match.status not in TERMINAL_MATCH_STATUSES
        ):
            return
        if self._store.get_historical_match(match.match_id) is None:
            self._store.save_match_transition(
                match,
                release_players=True,
                history_record=HistoricalMatchRecord.from_managed_match(match),
            )
        # Always clear persistent locks for a terminal match, even when history
        # already exists (e.g. reconciliation recreated locks from a stale snapshot).
        self._store.release_match_locks(match.match_id)
        self.prune_runtime_state()

    def _persist_terminal_match(
        self,
        match: ManagedMatch,
        *,
        release_players: bool = False,
        expected_generation: int,
        expected_match: ManagedMatch | None = None,
    ) -> None:
        """Persist a terminal transition and refresh the cache on conflict."""
        try:
            self._persist_match(
                match,
                release_players=release_players,
                expected_generation=expected_generation,
                expected_match=expected_match,
            )
            self._matches[match.match_id] = match
            self.prune_runtime_state()
        except PersistenceConflictError:
            stored = self._matches.get(match.match_id)
            if (
                stored is not None
                and stored.status in TERMINAL_MATCH_STATUSES
                and self._store is not None
                and self._store.get_historical_match(match.match_id) is None
            ):
                # Reconcile history missed by the original terminal write, preserving
                # the stored outcome and completion timestamp.
                self._store.save_match_transition(
                    stored,
                    release_players=True,
                    history_record=HistoricalMatchRecord.from_managed_match(stored),
                )
            raise

    def _lock_for_match(self, match_id: str) -> asyncio.Lock:
        lock = self._match_locks.get(match_id)
        if lock is None:
            lock = asyncio.Lock()
            self._match_locks[match_id] = lock
        return lock

    def _is_player_eligible(self, player_id: str) -> bool:
        return bool(player_id and player_id.strip() and self._eligibility_checker(player_id))

    def _resolve_universe_id(self, universe_arg: str) -> str | None:
        eligible = self.db.list_eligible_universes(kind=self.dataset_kind)
        arg = universe_arg.strip()
        if not arg:
            return None
        if arg.lower() == "random":
            if not eligible:
                return None
            return self._universe_rng.choice(eligible).universe_id
        for u in eligible:
            if u.universe_id.lower() == arg.lower() or u.name.lower() == arg.lower():
                return u.universe_id
        return None

    # ------------------------------------------------------------------
    # Challenge commands & lifecycle
    # ------------------------------------------------------------------

    async def handle_draft_command(
        self,
        *,
        player_id: str,
        chat_id: str,
        universe_arg: str | None = None,
        reply_to_user_id: str | None = None,
        game_mode: str = "ranked",
    ) -> tuple[DraftCommandSelection | None, ChallengeOperationResult | None]:
        """Logical /draft handler: list universes, /draft <universe>, or /draft random."""
        if universe_arg is None or not universe_arg.strip():
            eligible = tuple(
                u.universe_id for u in self.db.list_eligible_universes(kind=self.dataset_kind)
            )
            return DraftCommandSelection(
                action="list_universes", eligible_universes=eligible
            ), None

        arg = universe_arg.strip()
        if arg.lower() == "random":
            eligible = self.db.list_eligible_universes(kind=self.dataset_kind)
            if not eligible:
                return None, ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.NO_ELIGIBLE_UNIVERSES,
                    message="No active eligible universes are available",
                )
            chosen = "random"
        else:
            chosen = self._resolve_universe_id(arg)
            if chosen is None:
                return None, ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.UNIVERSE_NOT_ELIGIBLE,
                    message=f"Universe {arg!r} is not active or has no published dataset",
                )

        res = await self.create_challenge(
            challenger_id=player_id,
            chat_id=chat_id,
            universe_id=chosen,
            target_player_id=reply_to_user_id,
            game_mode=game_mode,
        )
        if not res.accepted:
            return None, res
        return DraftCommandSelection(
            action="challenge_created",
            eligible_universes=(chosen,),
            challenge=res.challenge,
        ), res

    async def create_challenge(
        self,
        *,
        challenger_id: str,
        chat_id: str,
        universe_id: str,
        target_player_id: str | None = None,
        game_mode: str = "ranked",
    ) -> ChallengeOperationResult:
        if str(chat_id).isdigit():
            return ChallengeOperationResult(
                accepted=False,
                error_code=MatchManagementErrorCode.INVALID_GAME_MODE,
                message="Challenges can only be created in groups",
            )
        if game_mode not in _VALID_GAME_MODES:
            return ChallengeOperationResult(
                accepted=False,
                error_code=MatchManagementErrorCode.INVALID_GAME_MODE,
                message="game_mode must be 'ranked' or 'friendly'",
            )
        if not self._is_player_eligible(challenger_id):
            return ChallengeOperationResult(
                accepted=False,
                error_code=MatchManagementErrorCode.PLAYER_NOT_ELIGIBLE,
                message="Challenger is not eligible",
            )
        if target_player_id is not None:
            if target_player_id == challenger_id:
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.SELF_CHALLENGE_FORBIDDEN,
                    message="Cannot challenge yourself",
                )
            if not self._is_player_eligible(target_player_id):
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.PLAYER_NOT_ELIGIBLE,
                    message="Target player is not eligible",
                )

        async with self._global_lock:
            if challenger_id in self._active_match_by_player:
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.PLAYER_ALREADY_IN_MATCH,
                    message="Challenger already has an active match",
                )
            if target_player_id is not None and target_player_id in self._active_match_by_player:
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.PLAYER_ALREADY_IN_MATCH,
                    message="Target player already has an active match",
                )

            eligible_ids = {
                u.universe_id for u in self.db.list_eligible_universes(kind=self.dataset_kind)
            }
            if not eligible_ids or (universe_id != "random" and universe_id not in eligible_ids):
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.UNIVERSE_NOT_ELIGIBLE,
                    message=f"Universe {universe_id!r} is not eligible",
                )

            now = self.clock()
            cid = f"chl-{uuid.uuid4().hex[:12]}"
            ctype = ChallengeType.DIRECT if target_player_id is not None else ChallengeType.OPEN
            record = ChallengeRecord(
                challenge_id=cid,
                challenge_type=ctype,
                challenger_id=challenger_id,
                target_player_id=target_player_id,
                universe_id=universe_id,
                game_mode=game_mode,
                chat_id=chat_id,
                status=ChallengeStatus.OPEN,
                created_at=now,
                expires_at=now + self.timeout_policy.challenge_ttl_seconds,
                generation=0,
            )
            self._persist_challenge(record)
            self._challenges[cid] = record
            return ChallengeOperationResult(accepted=True, challenge=record)

    async def _acceptance_io(self, operation, *args):
        from app.persistence.mongo_store import MongoMatchStore

        if isinstance(self._store, MongoMatchStore):
            return await asyncio.to_thread(operation, *args)
        return operation(*args)

    async def _restore_committed_acceptance(self, challenge: ChallengeRecord) -> ManagedMatch | None:
        if (self._store is None or challenge.status is not ChallengeStatus.ACCEPTED
                or challenge.match_id is None or challenge.accepted_by is None):
            return None
        match = await self._acceptance_io(self._store.load_match, challenge.match_id)
        if (match is None or match.status is not MatchLifecycleStatus.DRAFTING
                or match.challenge_id != challenge.challenge_id
                or match.players != (challenge.challenger_id, challenge.accepted_by)):
            return None
        if isinstance(self.db, MongoCharacterDatabase):
            await asyncio.to_thread(self.db.load_manifest, match.dataset_version)
        else:
            self.db.load_manifest(match.dataset_version)
        self._challenges[challenge.challenge_id] = challenge
        self._matches[match.match_id] = match
        for player in match.players:
            self._active_match_by_player[player] = match.match_id
        return match

    async def accept_challenge(
        self,
        *,
        challenge_id: str,
        player_id: str,
        expected_generation: int | None = None,
    ) -> ChallengeOperationResult:
        async with self._global_lock:
            chl = self._challenges.get(challenge_id)
            if chl is None:
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.CHALLENGE_NOT_FOUND,
                    message="Challenge not found",
                )

            if self._store is not None and chl.status is ChallengeStatus.OPEN:
                persisted = await self._acceptance_io(self._store.load_challenge, challenge_id)
                if persisted is not None:
                    chl = persisted[0]
                    if (chl.status is ChallengeStatus.ACCEPTED and chl.accepted_by == player_id
                            and (expected_generation is None or expected_generation == chl.generation - 1)):
                        restored = await self._restore_committed_acceptance(chl)
                        if restored is not None:
                            return ChallengeOperationResult(accepted=True, challenge=chl, match=restored)
                    self._challenges[challenge_id] = chl

            now = self.clock()
            if chl.status is ChallengeStatus.OPEN and now >= chl.expires_at:
                expired = ChallengeRecord(
                    **{
                        **{f: getattr(chl, f) for f in chl.__slots__},
                        "status": ChallengeStatus.EXPIRED,
                        "generation": chl.generation + 1,
                    }
                )
                self._persist_challenge(expired)
                self._challenges[challenge_id] = expired
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.CHALLENGE_EXPIRED,
                    message="Challenge has expired",
                    challenge=expired,
                )

            if chl.status is not ChallengeStatus.OPEN:
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.CHALLENGE_NOT_OPEN,
                    message=f"Challenge is already {chl.status.value}",
                    challenge=chl,
                )
            if expected_generation is not None and expected_generation != chl.generation:
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.STALE_CONTROL_GENERATION,
                    message="Challenge control is outdated",
                    challenge=chl,
                )
            if player_id == chl.challenger_id:
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.SELF_CHALLENGE_FORBIDDEN,
                    message="Challenger cannot accept their own challenge",
                    challenge=chl,
                )
            if chl.challenge_type is ChallengeType.DIRECT and player_id != chl.target_player_id:
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.NOT_CHALLENGE_TARGET,
                    message="Only the challenged player may accept",
                    challenge=chl,
                )

            # Revalidate both players' eligibility at acceptance time
            if not (self._is_player_eligible(chl.challenger_id) and self._is_player_eligible(player_id)):
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.PLAYER_NOT_ELIGIBLE,
                    message="One or both players are no longer eligible",
                    challenge=chl,
                )
            if chl.challenger_id in self._active_match_by_player or player_id in self._active_match_by_player:
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.PLAYER_ALREADY_IN_MATCH,
                    message="A player is already in an active match",
                    challenge=chl,
                )

            # Resolve deferred random universe only upon successful acceptance
            resolved_universe_id = chl.universe_id
            if resolved_universe_id == "random":
                eligible_pool = self.db.list_eligible_universes(kind=self.dataset_kind)
                if not eligible_pool:
                    return ChallengeOperationResult(
                        accepted=False,
                        error_code=MatchManagementErrorCode.NO_ELIGIBLE_UNIVERSES,
                        message="No eligible universes are available",
                        challenge=chl,
                    )
                resolved_universe_id = self._universe_rng.choice(eligible_pool).universe_id

            # Pin exact dataset_version & rarity configuration at match creation
            dver = self.db.get_latest_published_version(resolved_universe_id, kind=self.dataset_kind)
            universe = self.db.get_universe(resolved_universe_id)
            if dver is None or (self.dataset_kind is DatasetKind.PRODUCTION and not universe.active):
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.UNIVERSE_NOT_ELIGIBLE,
                    message="Universe no longer has an eligible published dataset",
                    challenge=chl,
                )
            if self.dataset_kind is DatasetKind.PRODUCTION:
                # The universe was offered earlier; its current images must still
                # pass the same gate before a named-universe match is pinned.
                image_gate = getattr(self.db, "published_images_verified", None)
                if image_gate is not None:
                    if isinstance(self.db, MongoCharacterDatabase):
                        # A synchronous Atlas query would stall every other
                        # callback and timer on the event loop.
                        images_verified = await asyncio.to_thread(image_gate, dver)
                    else:
                        images_verified = image_gate(dver)
                    if not images_verified:
                        return ChallengeOperationResult(
                            accepted=False,
                            error_code=MatchManagementErrorCode.UNIVERSE_NOT_ELIGIBLE,
                            message="Universe artwork is no longer verified",
                            challenge=chl,
                        )
                    # The image gate can wait on Atlas. Re-read activation so an
                    # operator deactivation during that wait still blocks the
                    # match instead of using the pre-wait snapshot.
                    if isinstance(self.db, MongoCharacterDatabase):
                        universe = await asyncio.to_thread(
                            self.db.get_universe, resolved_universe_id
                        )
                    else:
                        universe = self.db.get_universe(resolved_universe_id)
                    if not universe.active:
                        return ChallengeOperationResult(
                            accepted=False,
                            error_code=MatchManagementErrorCode.UNIVERSE_NOT_ELIGIBLE,
                            message="Universe is no longer active",
                            challenge=chl,
                        )
                    # Likewise, a challenge that expires while the gate waits
                    # must not be accepted. This uses the same clock that sets
                    # the match timestamps below.
                    gate_now = self.clock()
                    if gate_now >= chl.expires_at:
                        expired = ChallengeRecord(
                            **{
                                **{f: getattr(chl, f) for f in chl.__slots__},
                                "status": ChallengeStatus.EXPIRED,
                                "generation": chl.generation + 1,
                            }
                        )
                        try:
                            self._persist_challenge(expired)
                        except PersistenceConflictError:
                            current = self._challenges.get(challenge_id, chl)
                            if self._store is not None:
                                stored = self._store.load_challenge(challenge_id)
                                if stored is not None:
                                    current = stored
                                    self._challenges[challenge_id] = stored
                            return ChallengeOperationResult(
                                accepted=False,
                                error_code=MatchManagementErrorCode.STALE_CONTROL_GENERATION,
                                message="Challenge control is outdated",
                                challenge=current,
                            )
                        self._challenges[challenge_id] = expired
                        return ChallengeOperationResult(
                            accepted=False,
                            error_code=MatchManagementErrorCode.CHALLENGE_EXPIRED,
                            message="Challenge has expired",
                            challenge=expired,
                        )

            catalog, rarity_weights, pinned_version = self.db.export_draft_catalog(dver)
            if self._store is not None and hasattr(self._store, "list_disabled_gameplay_character_ids"):
                disabled_ids = self._store.list_disabled_gameplay_character_ids()
                if disabled_ids:
                    catalog = [c for c in catalog if c.character_id not in disabled_ids]
            # The image gate may have waited on the catalogue; start the match
            # clock after it completes so the first player keeps the full turn.
            now = self.clock()
            match_id = f"match-{uuid.uuid4().hex[:12]}"
            players = (chl.challenger_id, player_id)
            draft_res = start_draft(
                match_id=match_id,
                players=players,
                universe_id=resolved_universe_id,
                mode=chl.game_mode,
                catalog=catalog,
                rarity_weights=rarity_weights,
                dataset_version=pinned_version,
                draw_source=self.draw_source,
            )

            match = ManagedMatch(
                match_id=match_id,
                challenge_id=challenge_id,
                players=players,
                universe_id=resolved_universe_id,
                game_mode=chl.game_mode,
                dataset_version=pinned_version,
                status=MatchLifecycleStatus.DRAFTING,
                draft_snapshot=draft_res.snapshot,
                public_view=draft_res.public_view,
                generation=0,
                turn_started_at=now,
                turn_deadline_at=now + self.timeout_policy.turn_timeout_seconds,
                turn_number_at_start=draft_res.snapshot.turn_number or 1,
                extensions_remaining={
                    players[0]: self.timeout_policy.extensions_per_player,
                    players[1]: self.timeout_policy.extensions_per_player,
                },
                timeout_policy=self.timeout_policy,
                created_at=now,
                updated_at=now,
            )
            accepted_chl = ChallengeRecord(
                **{
                    **{f: getattr(chl, f) for f in chl.__slots__},
                    "universe_id": resolved_universe_id,
                    "status": ChallengeStatus.ACCEPTED,
                    "accepted_by": player_id,
                    "match_id": match_id,
                    "generation": chl.generation + 1,
                }
            )
            if self._store is not None:
                try:
                    await self._acceptance_io(self._store.accept_challenge_and_create_match, accepted_chl, match)
                except PersistenceError as exc:
                    # The server may have committed even if the caller lost its result.
                    # Only restore this attempt, never claim a different writer's match.
                    try:
                        persisted = await self._acceptance_io(self._store.load_challenge, challenge_id)
                        restored = (
                            await self._restore_committed_acceptance(persisted[0])
                            if persisted is not None and persisted[0].match_id == match_id
                            else None
                        )
                    except Exception:
                        persisted, restored = None, None
                    if restored is None:
                        if (isinstance(exc, PersistenceConflictError) and persisted is not None
                                and persisted[0] != chl):
                            current = persisted[0]
                            self._challenges[challenge_id] = current
                            return ChallengeOperationResult(
                                accepted=False, error_code=MatchManagementErrorCode.STALE_CONTROL_GENERATION,
                                message="Challenge control is outdated", challenge=current,
                            )
                        raise
                    return ChallengeOperationResult(accepted=True, challenge=persisted[0], match=restored)
            self._challenges[challenge_id] = accepted_chl
            self._matches[match_id] = match
            self._active_match_by_player[chl.challenger_id] = match_id
            self._active_match_by_player[player_id] = match_id
            return ChallengeOperationResult(
                accepted=True, challenge=accepted_chl, match=match
            )

    async def cancel_challenge(
        self,
        *,
        challenge_id: str,
        player_id: str,
        expected_generation: int | None = None,
    ) -> ChallengeOperationResult:
        async with self._global_lock:
            chl = self.get_challenge(challenge_id)
            if chl is None:
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.CHALLENGE_NOT_FOUND,
                    message="Challenge not found",
                )
            if player_id != chl.challenger_id:
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.NOT_CHALLENGER,
                    message="Only the challenger may cancel",
                    challenge=chl,
                )
            if chl.status is ChallengeStatus.CANCELLED:
                return ChallengeOperationResult(accepted=True, challenge=chl)
            if chl.status is not ChallengeStatus.OPEN:
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.CHALLENGE_NOT_OPEN,
                    message=f"Challenge is already {chl.status.value}",
                    challenge=chl,
                )
            if expected_generation is not None and expected_generation != chl.generation:
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.STALE_CONTROL_GENERATION,
                    message="Challenge control is outdated",
                    challenge=chl,
                )
            cancelled = ChallengeRecord(
                **{
                    **{f: getattr(chl, f) for f in chl.__slots__},
                    "status": ChallengeStatus.CANCELLED,
                    "generation": chl.generation + 1,
                }
            )
            self._persist_challenge(cancelled)
            self._challenges[challenge_id] = cancelled
            return ChallengeOperationResult(accepted=True, challenge=cancelled)

    async def decline_challenge(
        self,
        *,
        challenge_id: str,
        player_id: str,
        expected_generation: int | None = None,
    ) -> ChallengeOperationResult:
        async with self._global_lock:
            chl = self.get_challenge(challenge_id)
            if chl is None:
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.CHALLENGE_NOT_FOUND,
                    message="Challenge not found",
                )
            if chl.challenge_type is not ChallengeType.DIRECT or player_id != chl.target_player_id:
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.NOT_CHALLENGE_TARGET,
                    message="Only the challenged player may decline",
                    challenge=chl,
                )
            now = self.clock()
            if chl.status is ChallengeStatus.OPEN and now >= chl.expires_at:
                expired = ChallengeRecord(
                    **{
                        **{f: getattr(chl, f) for f in chl.__slots__},
                        "status": ChallengeStatus.EXPIRED,
                        "generation": chl.generation + 1,
                    }
                )
                self._persist_challenge(expired)
                self._challenges[challenge_id] = expired
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.CHALLENGE_EXPIRED,
                    message="Challenge has expired",
                    challenge=expired,
                )
            if chl.status is ChallengeStatus.DECLINED:
                return ChallengeOperationResult(accepted=True, challenge=chl)
            if chl.status is not ChallengeStatus.OPEN:
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.CHALLENGE_NOT_OPEN,
                    message=f"Challenge is already {chl.status.value}",
                    challenge=chl,
                )
            if expected_generation is not None and expected_generation != chl.generation:
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.STALE_CONTROL_GENERATION,
                    message="Challenge control is outdated",
                    challenge=chl,
                )
            declined = ChallengeRecord(
                **{
                    **{f: getattr(chl, f) for f in chl.__slots__},
                    "status": ChallengeStatus.DECLINED,
                    "generation": chl.generation + 1,
                }
            )
            self._persist_challenge(declined)
            self._challenges[challenge_id] = declined
            return ChallengeOperationResult(accepted=True, challenge=declined)

    async def switch_challenge_mode(
        self,
        *,
        challenge_id: str,
        player_id: str,
        game_mode: str | None = None,
        expected_generation: int | None = None,
    ) -> ChallengeOperationResult:
        """Atomically toggle or set challenge mode without resetting expiration."""
        async with self._global_lock:
            chl = self._challenges.get(challenge_id)
            if chl is None:
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.CHALLENGE_NOT_FOUND,
                    message="Challenge not found",
                )

            now = self.clock()
            if chl.status is ChallengeStatus.OPEN and now >= chl.expires_at:
                expired = ChallengeRecord(
                    **{
                        **{f: getattr(chl, f) for f in chl.__slots__},
                        "status": ChallengeStatus.EXPIRED,
                        "generation": chl.generation + 1,
                    }
                )
                self._persist_challenge(expired)
                self._challenges[challenge_id] = expired
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.CHALLENGE_EXPIRED,
                    message="Challenge has expired",
                    challenge=expired,
                )

            if player_id != chl.challenger_id:
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.NOT_CHALLENGER,
                    message="Only the challenger may change the mode",
                    challenge=chl,
                )
            if chl.status is not ChallengeStatus.OPEN:
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.CHALLENGE_NOT_OPEN,
                    message=f"Challenge is already {chl.status.value}",
                    challenge=chl,
                )
            if expected_generation is not None and expected_generation != chl.generation:
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.STALE_CONTROL_GENERATION,
                    message="Challenge control is outdated",
                    challenge=chl,
                )

            target_mode = (
                ("friendly" if chl.game_mode == "ranked" else "ranked")
                if game_mode is None
                else game_mode.strip().lower()
            )
            if target_mode not in _VALID_GAME_MODES:
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.INVALID_GAME_MODE,
                    message=f"Unsupported game mode: {target_mode!r}",
                    challenge=chl,
                )
            if target_mode == chl.game_mode:
                return ChallengeOperationResult(accepted=True, challenge=chl)

            updated = ChallengeRecord(
                **{
                    **{f: getattr(chl, f) for f in chl.__slots__},
                    "game_mode": target_mode,
                    "generation": chl.generation + 1,
                }
            )
            self._persist_challenge(updated)
            self._challenges[challenge_id] = updated
            return ChallengeOperationResult(accepted=True, challenge=updated)

    async def expire_challenge(self, challenge_id: str) -> ChallengeOperationResult:
        async with self._global_lock:
            chl = self.get_challenge(challenge_id)
            if chl is None:
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.CHALLENGE_NOT_FOUND,
                    message="Challenge not found",
                )
            if chl.status is ChallengeStatus.EXPIRED:
                return ChallengeOperationResult(accepted=True, challenge=chl)
            if chl.status is not ChallengeStatus.OPEN:
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.CHALLENGE_NOT_OPEN,
                    message=f"Challenge is already {chl.status.value}",
                    challenge=chl,
                )
            if self.clock() < chl.expires_at:
                return ChallengeOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.INACTIVITY_NOT_ELAPSED,
                    message="Challenge TTL has not elapsed",
                    challenge=chl,
                )
            expired = ChallengeRecord(
                **{
                    **{f: getattr(chl, f) for f in chl.__slots__},
                    "status": ChallengeStatus.EXPIRED,
                    "generation": chl.generation + 1,
                }
            )
            self._persist_challenge(expired)
            self._challenges[challenge_id] = expired
            return ChallengeOperationResult(accepted=True, challenge=expired)

    # ------------------------------------------------------------------
    # Draft actions
    # ------------------------------------------------------------------

    def _release_players(self, players: tuple[str, str], match_id: str) -> None:
        for pid in players:
            if self._active_match_by_player.get(pid) == match_id:
                del self._active_match_by_player[pid]

    def _validate_active_participant(
        self,
        match: ManagedMatch | None,
        *,
        player_id: str,
        expected_generation: int | None,
    ) -> MatchOperationResult | None:
        if match is None:
            return MatchOperationResult(
                accepted=False,
                error_code=MatchManagementErrorCode.MATCH_NOT_FOUND,
                message="Match not found",
            )
        if player_id not in match.players:
            return MatchOperationResult(
                accepted=False,
                error_code=MatchManagementErrorCode.NOT_MATCH_PARTICIPANT,
                message="Player is not a participant in this match",
                match=match,
            )
        if match.status is not MatchLifecycleStatus.DRAFTING:
            return MatchOperationResult(
                accepted=False,
                error_code=MatchManagementErrorCode.MATCH_NOT_ACTIVE,
                message=f"Match is already {match.status.value}",
                match=match,
            )
        if expected_generation is not None and expected_generation != match.generation:
            return MatchOperationResult(
                accepted=False,
                error_code=MatchManagementErrorCode.STALE_CONTROL_GENERATION,
                message="Obsolete match control generation",
                match=match,
            )
        return None

    async def shuffle_match(
        self,
        *,
        match_id: str,
        player_id: str,
        expected_revision: int,
        expected_generation: int | None = None,
    ) -> MatchOperationResult:
        async with self._lock_for_match(match_id):
            match = self._matches.get(match_id)
            err = self._validate_active_participant(
                match, player_id=player_id, expected_generation=expected_generation
            )
            if err is not None:
                return err
            assert match is not None

            res = shuffle(
                match.draft_snapshot,
                player_id=player_id,
                expected_revision=expected_revision,
                draw_source=self.draw_source,
            )
            if not res.accepted:
                return MatchOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.DRAFT_ACTION_REJECTED,
                    draft_error_code=res.error_code,
                    message=f"Draft shuffle rejected: {res.error_code.value}",
                    match=match,
                )
            now = self.clock()
            held = res.snapshot.held_character
            if held is not None:
                try:
                    char_rec = self.db.get_character_entry(held.character_id)
                except Exception:
                    char_rec = None
                char_name = char_rec.name if char_rec is not None else held.character_id
                char_rarity = (
                    char_rec.rarity
                    if char_rec is not None
                    else getattr(getattr(held, "rarity_tier", None), "value", "Common")
                )
                new_display = MatchDisplayState(
                    last_character_id=held.character_id,
                    last_character_name=char_name,
                    last_character_rarity=char_rarity,
                    last_action="obtained",
                    assigned_role=None,
                    assigned_by_player_id=None,
                    media_ref=None,
                    card_is_photo=match.display_state.card_is_photo,
                    extension_granted_note=False,
                )
            else:
                new_display = match.display_state
            updated = ManagedMatch(
                **{
                    **{f: getattr(match, f) for f in match.__slots__},
                    "draft_snapshot": res.snapshot,
                    "public_view": res.public_view,
                    "generation": match.generation + 1,
                    "updated_at": now,
                    "display_state": new_display,
                }
            )
            self._persist_match(updated)
            self._matches[match_id] = updated
            return MatchOperationResult(accepted=True, match=updated)

    async def skip_match_character(
        self,
        *,
        match_id: str,
        player_id: str,
        expected_revision: int,
        expected_generation: int | None = None,
    ) -> MatchOperationResult:
        """Skip held character without resetting turn_started_at (Section 5)."""
        async with self._lock_for_match(match_id):
            match = self._matches.get(match_id)
            err = self._validate_active_participant(
                match, player_id=player_id, expected_generation=expected_generation
            )
            if err is not None:
                return err
            assert match is not None

            res = skip_character(
                match.draft_snapshot,
                player_id=player_id,
                expected_revision=expected_revision,
            )
            if not res.accepted:
                return MatchOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.DRAFT_ACTION_REJECTED,
                    draft_error_code=res.error_code,
                    message=f"Draft skip rejected: {res.error_code.value}",
                    match=match,
                )
            now = self.clock()
            # Note: turn_started_at is preserved so skip never resets the turn timer.
            ds = match.display_state
            new_display = MatchDisplayState(
                last_character_id=ds.last_character_id,
                last_character_name=ds.last_character_name,
                last_character_rarity=ds.last_character_rarity,
                last_action="skipped",
                assigned_role=None,
                assigned_by_player_id=None,
                media_ref=ds.media_ref,
                card_is_photo=ds.card_is_photo,
                extension_granted_note=False,
            )
            updated = ManagedMatch(
                **{
                    **{f: getattr(match, f) for f in match.__slots__},
                    "draft_snapshot": res.snapshot,
                    "public_view": res.public_view,
                    "generation": match.generation + 1,
                    "updated_at": now,
                    "display_state": new_display,
                }
            )
            self._persist_match(updated)
            self._matches[match_id] = updated
            return MatchOperationResult(accepted=True, match=updated)

    async def assign_match_role(
        self,
        *,
        match_id: str,
        player_id: str,
        role: str,
        expected_revision: int,
        expected_generation: int | None = None,
    ) -> MatchOperationResult:
        async with self._lock_for_match(match_id):
            match = self._matches.get(match_id)
            err = self._validate_active_participant(
                match, player_id=player_id, expected_generation=expected_generation
            )
            if err is not None:
                return err
            assert match is not None

            res = assign_role(
                match.draft_snapshot,
                player_id=player_id,
                role=role,
                expected_revision=expected_revision,
            )
            if not res.accepted:
                return MatchOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.DRAFT_ACTION_REJECTED,
                    draft_error_code=res.error_code,
                    message=f"Draft assign rejected: {res.error_code.value}",
                    match=match,
                )

            now = self.clock()
            if res.snapshot.status is MatchStatus.COMPLETED and res.completed_output is not None:
                resolved = resolve_completed_draft(
                    res.completed_output, self.db, player_order=match.players
                )
                if not resolved.ok:
                    return MatchOperationResult(
                        accepted=False,
                        error_code=MatchManagementErrorCode.RESOLUTION_FAILED,
                        message=f"Resolution failed: {resolved.error_code.value}",
                        match=match,
                    )

                if resolved.decided_by is DecidedBy.MATCHUP_COUNT:
                    reason = MatchOutcomeReason.NORMAL_MATCHUP_COUNT
                elif resolved.decided_by is DecidedBy.COMBINED_SCORE:
                    reason = MatchOutcomeReason.NORMAL_COMBINED_SCORE
                else:
                    reason = MatchOutcomeReason.NORMAL_DRAW

                p1, p2 = match.players
                if resolved.outcome is MatchOutcome.PLAYER_1_WIN:
                    winner_id, loser_id = p1, p2
                elif resolved.outcome is MatchOutcome.PLAYER_2_WIN:
                    winner_id, loser_id = p2, p1
                else:
                    winner_id, loser_id = None, None

                outcome = MatchOutcomeSummary(
                    reason=reason,
                    winner_id=winner_id,
                    loser_id=loser_id,
                    affects_rating=(match.game_mode == "ranked"),
                    resolution=resolved,
                )
                completed_match = ManagedMatch(
                    **{
                        **{f: getattr(match, f) for f in match.__slots__},
                        "status": MatchLifecycleStatus.COMPLETED,
                        "draft_snapshot": res.snapshot,
                        "public_view": res.public_view,
                        "generation": match.generation + 1,
                        "inactivity_claim_offered_to": None,
                        "inactivity_claim_expires_at": None,
                        "outcome": outcome,
                        "updated_at": now,
                    }
                )
                self._persist_terminal_match(
                    completed_match,
                    release_players=True,
                    expected_generation=match.generation,
                    expected_match=match,
                )
                self._matches[match_id] = completed_match
                async with self._global_lock:
                    self._release_players(match.players, match_id)
                return MatchOperationResult(accepted=True, match=completed_match)

            # Turn passed cleanly -> start new turn timer and clear any prior inactivity offer
            ds = match.display_state
            new_display = MatchDisplayState(
                last_character_id=ds.last_character_id,
                last_character_name=ds.last_character_name,
                last_character_rarity=ds.last_character_rarity,
                last_action="assigned",
                assigned_role=role,
                assigned_by_player_id=player_id,
                media_ref=ds.media_ref,
                card_is_photo=ds.card_is_photo,
                extension_granted_note=False,
            )
            updated = ManagedMatch(
                **{
                    **{f: getattr(match, f) for f in match.__slots__},
                    "draft_snapshot": res.snapshot,
                    "public_view": res.public_view,
                    "generation": match.generation + 1,
                    "turn_started_at": now,
                    "turn_deadline_at": now + match.timeout_policy.turn_timeout_seconds,
                    "turn_number_at_start": res.snapshot.turn_number or match.turn_number_at_start,
                    "inactivity_claim_offered_to": None,
                    "inactivity_claim_expires_at": None,
                    "updated_at": now,
                    "display_state": new_display,
                }
            )
            self._persist_match(updated)
            self._matches[match_id] = updated
            return MatchOperationResult(accepted=True, match=updated)

    # ------------------------------------------------------------------
    # Forfeiture, inactivity, and external termination
    # ------------------------------------------------------------------

    async def forfeit_match(
        self,
        *,
        match_id: str,
        player_id: str,
        expected_generation: int | None = None,
    ) -> MatchOperationResult:
        async with self._lock_for_match(match_id):
            match = self.get_match(match_id)
            if match is None:
                return MatchOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.MATCH_NOT_FOUND,
                    message="Match not found",
                )
            if player_id not in match.players:
                return MatchOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.NOT_MATCH_PARTICIPANT,
                    message="Player is not in this match",
                    match=match,
                )
            if (
                match.status is MatchLifecycleStatus.FORFEITED
                and match.outcome is not None
                and match.outcome.forfeiting_player_id == player_id
            ):
                self._reconcile_terminal_side_effects(match)
                return MatchOperationResult(accepted=True, idempotent=True, match=match)

            err = self._validate_active_participant(
                match, player_id=player_id, expected_generation=expected_generation
            )
            if err is not None:
                return err

            term_res = terminate_draft(
                match.draft_snapshot,
                reason=TerminationReason.FORFEIT,
                subject_player_id=player_id,
                source_label="match_manager",
                caller_reference=f"forfeit:{player_id}",
            )
            opponent = match.players[1] if match.players[0] == player_id else match.players[0]
            outcome = MatchOutcomeSummary(
                reason=MatchOutcomeReason.VOLUNTARY_FORFEITURE,
                winner_id=opponent,
                loser_id=player_id,
                affects_rating=(match.game_mode == "ranked"),
                forfeiting_player_id=player_id,
                resolution=None,
                terminal_record=term_res.terminal_record,
            )
            now = self.clock()
            updated = ManagedMatch(
                **{
                    **{f: getattr(match, f) for f in match.__slots__},
                    "status": MatchLifecycleStatus.FORFEITED,
                    "draft_snapshot": term_res.snapshot,
                    "public_view": term_res.public_view,
                    "generation": match.generation + 1,
                    "inactivity_claim_offered_to": None,
                    "inactivity_claim_expires_at": None,
                    "outcome": outcome,
                    "updated_at": now,
                }
            )
            self._persist_terminal_match(
                updated, release_players=True, expected_generation=match.generation,
                expected_match=match,
            )
            self._matches[match_id] = updated
            async with self._global_lock:
                self._release_players(match.players, match_id)
            return MatchOperationResult(accepted=True, match=updated)

    async def handle_turn_timeout(
        self,
        *,
        match_id: str,
        expected_revision: int,
        expected_turn_number: int,
    ) -> MatchOperationResult:
        """Revalidate timeout atomically; stale callbacks never alter advanced matches."""
        async with self._lock_for_match(match_id):
            match = self._matches.get(match_id)
            if match is None:
                return MatchOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.MATCH_NOT_FOUND,
                    message="Match not found",
                )
            if match.status is not MatchLifecycleStatus.DRAFTING:
                return MatchOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.STALE_TIMEOUT_EVENT,
                    message="Match is no longer active",
                    match=match,
                )
            if (
                match.draft_snapshot.revision != expected_revision
                or match.draft_snapshot.turn_number != expected_turn_number
            ):
                return MatchOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.STALE_TIMEOUT_EVENT,
                    message="Match has already advanced past this timeout event",
                    match=match,
                )
            now = self.clock()
            if now < match.turn_deadline_at:
                return MatchOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.INACTIVITY_NOT_ELAPSED,
                    message="Turn timeout has not elapsed",
                    match=match,
                )

            active = match.draft_snapshot.active_player_id
            opponent = match.players[1] if match.players[0] == active else match.players[0]
            updated = ManagedMatch(
                **{
                    **{f: getattr(match, f) for f in match.__slots__},
                    "generation": match.generation + 1,
                    "inactivity_claim_offered_to": opponent,
                    "inactivity_claim_expires_at": now + match.timeout_policy.claim_window_seconds,
                    "updated_at": now,
                }
            )
            self._persist_match(updated)
            self._matches[match_id] = updated
            return MatchOperationResult(accepted=True, match=updated)

    async def grant_turn_extension(
        self,
        *,
        match_id: str,
        granting_player_id: str,
        expected_generation: int | None = None,
    ) -> MatchOperationResult:
        """Grant one 60s extension to the active player (only by their opponent)."""
        async with self._lock_for_match(match_id):
            match = self._matches.get(match_id)
            err = self._validate_active_participant(
                match,
                player_id=granting_player_id,
                expected_generation=expected_generation,
            )
            if err is not None:
                return err
            assert match is not None

            active = match.draft_snapshot.active_player_id
            assert active is not None
            if granting_player_id == active:
                return MatchOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.SELF_EXTENSION_FORBIDDEN,
                    message="Only the opponent may grant a turn extension",
                    match=match,
                )
            remaining = match.extensions_remaining.get(active, 0)
            if remaining <= 0:
                return MatchOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.NO_EXTENSIONS_REMAINING,
                    message="Active player has already used their match extension",
                    match=match,
                )

            now = self.clock()
            new_ext = dict(match.extensions_remaining)
            new_ext[active] = remaining - 1
            new_deadline = max(now, match.turn_deadline_at) + match.timeout_policy.extension_seconds
            ds = match.display_state
            new_display = MatchDisplayState(
                last_character_id=ds.last_character_id,
                last_character_name=ds.last_character_name,
                last_character_rarity=ds.last_character_rarity,
                last_action=ds.last_action,
                assigned_role=ds.assigned_role,
                assigned_by_player_id=ds.assigned_by_player_id,
                media_ref=ds.media_ref,
                card_is_photo=ds.card_is_photo,
                extension_granted_note=True,
            )
            updated = ManagedMatch(
                **{
                    **{f: getattr(match, f) for f in match.__slots__},
                    "generation": match.generation + 1,
                    "turn_deadline_at": new_deadline,
                    "extensions_remaining": new_ext,
                    "inactivity_claim_offered_to": None,
                    "inactivity_claim_expires_at": None,
                    "updated_at": now,
                    "display_state": new_display,
                }
            )
            self._persist_match(updated)
            self._matches[match_id] = updated
            return MatchOperationResult(accepted=True, match=updated)

    async def claim_inactivity_victory(
        self,
        *,
        match_id: str,
        player_id: str,
        expected_generation: int | None = None,
    ) -> MatchOperationResult:
        async with self._lock_for_match(match_id):
            match = self.get_match(match_id)
            if (
                match is not None
                and match.status is MatchLifecycleStatus.INACTIVITY_WIN
                and match.outcome is not None
                and match.outcome.winner_id == player_id
            ):
                self._reconcile_terminal_side_effects(match)
                return MatchOperationResult(accepted=True, idempotent=True, match=match)

            err = self._validate_active_participant(
                match, player_id=player_id, expected_generation=expected_generation
            )
            if err is not None:
                return err
            assert match is not None

            if match.inactivity_claim_offered_to != player_id:
                return MatchOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.NO_INACTIVITY_CLAIM_PENDING,
                    message="No inactivity victory claim is offered to this player",
                    match=match,
                )

            now = self.clock()
            if (
                match.inactivity_claim_expires_at is None
                or now >= match.inactivity_claim_expires_at
            ):
                return MatchOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.NO_INACTIVITY_CLAIM_PENDING,
                    message="Inactivity claim window has expired",
                    match=match,
                )

            inactive_player = (
                match.players[1] if match.players[0] == player_id else match.players[0]
            )
            term_res = terminate_draft(
                match.draft_snapshot,
                reason=TerminationReason.INACTIVITY,
                subject_player_id=inactive_player,
                source_label="match_manager",
                caller_reference=f"inactivity_claim:{player_id}",
            )
            outcome = MatchOutcomeSummary(
                reason=MatchOutcomeReason.INACTIVITY_VICTORY,
                winner_id=player_id,
                loser_id=inactive_player,
                affects_rating=(match.game_mode == "ranked"),
                inactive_player_id=inactive_player,
                resolution=None,
                terminal_record=term_res.terminal_record,
            )
            updated = ManagedMatch(
                **{
                    **{f: getattr(match, f) for f in match.__slots__},
                    "status": MatchLifecycleStatus.INACTIVITY_WIN,
                    "draft_snapshot": term_res.snapshot,
                    "public_view": term_res.public_view,
                    "generation": match.generation + 1,
                    "inactivity_claim_offered_to": None,
                    "inactivity_claim_expires_at": None,
                    "outcome": outcome,
                    "updated_at": now,
                }
            )
            self._persist_terminal_match(
                updated, release_players=True, expected_generation=match.generation,
                expected_match=match,
            )
            self._matches[match_id] = updated
            async with self._global_lock:
                self._release_players(match.players, match_id)
            return MatchOperationResult(accepted=True, match=updated)

    async def handle_claim_window_timeout(
        self,
        *,
        match_id: str,
        expected_generation: int,
    ) -> MatchOperationResult:
        """Abandon match without winner when opponent also fails to respond."""
        async with self._lock_for_match(match_id):
            match = self.get_match(match_id)
            if match is None:
                return MatchOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.MATCH_NOT_FOUND,
                    message="Match not found",
                )
            if match.status is MatchLifecycleStatus.ABANDONED:
                self._reconcile_terminal_side_effects(match)
                return MatchOperationResult(accepted=True, idempotent=True, match=match)
            if match.status is not MatchLifecycleStatus.DRAFTING:
                return MatchOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.STALE_TIMEOUT_EVENT,
                    message="Match is no longer drafting",
                    match=match,
                )
            if match.generation != expected_generation or match.inactivity_claim_expires_at is None:
                return MatchOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.STALE_TIMEOUT_EVENT,
                    message="Stale claim-window timeout",
                    match=match,
                )
            now = self.clock()
            if now < match.inactivity_claim_expires_at:
                return MatchOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.INACTIVITY_NOT_ELAPSED,
                    message="Claim window has not elapsed",
                    match=match,
                )

            term_res = terminate_draft(
                match.draft_snapshot,
                reason=TerminationReason.BOTH_INACTIVE,
                source_label="match_manager",
                caller_reference="mutual_inactivity",
            )
            outcome = MatchOutcomeSummary(
                reason=MatchOutcomeReason.MUTUAL_INACTIVITY_ABANDONMENT,
                winner_id=None,
                loser_id=None,
                affects_rating=False,
                inactive_player_id=match.draft_snapshot.active_player_id,
                resolution=None,
                terminal_record=term_res.terminal_record,
            )
            updated = ManagedMatch(
                **{
                    **{f: getattr(match, f) for f in match.__slots__},
                    "status": MatchLifecycleStatus.ABANDONED,
                    "draft_snapshot": term_res.snapshot,
                    "public_view": term_res.public_view,
                    "generation": match.generation + 1,
                    "inactivity_claim_offered_to": None,
                    "inactivity_claim_expires_at": None,
                    "outcome": outcome,
                    "updated_at": now,
                }
            )
            self._persist_terminal_match(
                updated, release_players=True, expected_generation=match.generation,
                expected_match=match,
            )
            self._matches[match_id] = updated
            async with self._global_lock:
                self._release_players(match.players, match_id)
            return MatchOperationResult(accepted=True, match=updated)

    async def terminate_match_externally(
        self,
        *,
        match_id: str,
        reason: TerminationReason = TerminationReason.ADMINISTRATIVE,
        source_label: str = "admin",
        caller_reference: str = "",
    ) -> MatchOperationResult:
        async with self._lock_for_match(match_id):
            match = self.get_match(match_id)
            if match is None:
                return MatchOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.MATCH_NOT_FOUND,
                    message="Match not found",
                )
            if match.status in {
                MatchLifecycleStatus.TERMINATED_ADMIN,
                MatchLifecycleStatus.TERMINATED_TECHNICAL,
            }:
                self._reconcile_terminal_side_effects(match)
                return MatchOperationResult(accepted=True, idempotent=True, match=match)
            if match.status is not MatchLifecycleStatus.DRAFTING:
                return MatchOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.MATCH_NOT_ACTIVE,
                    message=f"Match is already {match.status.value}",
                    match=match,
                )

            term_res = terminate_draft(
                match.draft_snapshot,
                reason=reason,
                source_label=source_label,
                caller_reference=caller_reference,
            )
            is_admin = reason is TerminationReason.ADMINISTRATIVE
            lifecycle = (
                MatchLifecycleStatus.TERMINATED_ADMIN
                if is_admin
                else MatchLifecycleStatus.TERMINATED_TECHNICAL
            )
            outcome_reason = (
                MatchOutcomeReason.ADMINISTRATIVE_TERMINATION
                if is_admin
                else MatchOutcomeReason.TECHNICAL_TERMINATION
            )
            outcome = MatchOutcomeSummary(
                reason=outcome_reason,
                winner_id=None,
                loser_id=None,
                affects_rating=False,
                resolution=None,
                terminal_record=term_res.terminal_record,
            )
            now = self.clock()
            updated = ManagedMatch(
                **{
                    **{f: getattr(match, f) for f in match.__slots__},
                    "status": lifecycle,
                    "draft_snapshot": term_res.snapshot,
                    "public_view": term_res.public_view,
                    "generation": match.generation + 1,
                    "inactivity_claim_offered_to": None,
                    "inactivity_claim_expires_at": None,
                    "outcome": outcome,
                    "updated_at": now,
                }
            )
            self._persist_terminal_match(
                updated, release_players=True, expected_generation=match.generation,
                expected_match=match,
            )
            self._matches[match_id] = updated
            async with self._global_lock:
                self._release_players(match.players, match_id)
            return MatchOperationResult(accepted=True, match=updated)

    async def resolve_match_now(self, match_id: str) -> MatchOperationResult:
        """Idempotent resolution lookup; explicitly rejects terminated matches."""
        async with self._lock_for_match(match_id):
            # Idempotent lookups must survive bounded runtime eviction; fall back
            # to the durable store before declaring the match missing.
            match = self.get_match(match_id)
            if match is None:
                return MatchOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.MATCH_NOT_FOUND,
                    message="Match not found",
                )
            if match.status is MatchLifecycleStatus.COMPLETED:
                return MatchOperationResult(accepted=True, idempotent=True, match=match)
            if match.status is MatchLifecycleStatus.DRAFTING:
                return MatchOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.MATCH_NOT_ACTIVE,
                    message="Draft is not yet completed",
                    match=match,
                )
            return MatchOperationResult(
                accepted=False,
                error_code=MatchManagementErrorCode.TERMINATED_MATCH_CANNOT_RESOLVE,
                message=f"Terminated match ({match.status.value}) cannot enter normal resolution",
                match=match,
            )

    # ------------------------------------------------------------------
    # Retrieval & /game recovery interfaces
    # ------------------------------------------------------------------

    def get_challenge(self, challenge_id: str) -> ChallengeRecord | None:
        chl = self._challenges.get(challenge_id)
        if chl is not None:
            return chl
        if self._store is not None:
            loaded = self._store.load_challenge(challenge_id)
            if loaded is not None:
                return loaded[0]
        return None

    def get_match(self, match_id: str) -> ManagedMatch | None:
        match = self._matches.get(match_id)
        if match is not None:
            return match
        if self._store is not None:
            return self._store.load_match(match_id)
        return None

    def get_active_match_for_player(self, player_id: str) -> ManagedMatch | None:
        match_id = self._active_match_by_player.get(player_id)
        return self._matches.get(match_id) if match_id is not None else None

    async def attach_message_reference(
        self, match_id: str, ref: MessageReference
    ) -> MatchOperationResult:
        async with self._lock_for_match(match_id):
            match = self._matches.get(match_id)
            if match is None:
                return MatchOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.MATCH_NOT_FOUND,
                    message="Match not found",
                )
            updated = ManagedMatch(
                **{
                    **{f: getattr(match, f) for f in match.__slots__},
                    "message_refs": match.message_refs + (ref,),
                }
            )
            self._persist_match(updated)
            self._matches[match_id] = updated
            return MatchOperationResult(accepted=True, match=updated)

    async def replace_message_references(
        self,
        match_id: str,
        refs: tuple[MessageReference, ...],
        *,
        bump_generation: bool = True,
    ) -> MatchOperationResult:
        """Atomically replace UI message references and optionally invalidate old controls."""
        async with self._lock_for_match(match_id):
            match = self._matches.get(match_id)
            if match is None:
                return MatchOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.MATCH_NOT_FOUND,
                    message="Match not found",
                )
            updated = ManagedMatch(
                **{
                    **{f: getattr(match, f) for f in match.__slots__},
                    "message_refs": refs,
                    "generation": match.generation
                    + (
                        1
                        if bump_generation
                        and match.status not in TERMINAL_MATCH_STATUSES
                        else 0
                    ),
                    "updated_at": (match.updated_at if match.status in TERMINAL_MATCH_STATUSES else self.clock()),
                }
            )
            self._persist_match(updated)
            self._matches[match_id] = updated
            return MatchOperationResult(accepted=True, match=updated)

    async def update_display_state(
        self,
        match_id: str,
        *,
        media_ref: str | None = None,
        card_is_photo: bool | None = None,
        last_character_name: str | None = None,
    ) -> MatchOperationResult:
        """Persist non-gameplay display metadata (artwork file_id / photo flag) without bumping generation."""
        async with self._lock_for_match(match_id):
            match = self._matches.get(match_id)
            if match is None:
                return MatchOperationResult(
                    accepted=False,
                    error_code=MatchManagementErrorCode.MATCH_NOT_FOUND,
                    message="Match not found",
                )
            ds = match.display_state
            new_display = MatchDisplayState(
                last_character_id=ds.last_character_id,
                last_character_name=last_character_name if last_character_name is not None else ds.last_character_name,
                last_character_rarity=ds.last_character_rarity,
                last_action=ds.last_action,
                assigned_role=ds.assigned_role,
                assigned_by_player_id=ds.assigned_by_player_id,
                media_ref=media_ref if media_ref is not None else ds.media_ref,
                card_is_photo=card_is_photo if card_is_photo is not None else ds.card_is_photo,
                extension_granted_note=ds.extension_granted_note,
            )
            if new_display == ds:
                return MatchOperationResult(accepted=True, match=match)
            updated = ManagedMatch(
                **{
                    **{f: getattr(match, f) for f in match.__slots__},
                    "display_state": new_display,
                }
            )
            self._persist_match(updated)
            self._matches[match_id] = updated
            return MatchOperationResult(accepted=True, match=updated)

    async def recover_from_store(
        self,
    ) -> tuple[
        StartupRecoveryReport,
        list[tuple[ChallengeRecord, str | None]],
        list[tuple[ChallengeRecord, str | None]],
        list[ManagedMatch],
        list[ManagedMatch],
        list[ManagedMatch],
    ]:
        """Load nonterminal challenges & matches from SQLite and reconcile deadlines."""
        if self._store is None:
            return StartupRecoveryReport(), [], [], [], [], []

        now = self.clock()

        async def _load_pinned_manifest(version: str) -> None:
            # A transient manifest-read failure must not permanently mark
            # readiness unhealthy; retry a small bounded number of times without
            # blocking the event loop during backoff.
            for attempt in range(3):
                try:
                    # CharacterDatabase uses a thread-bound SQLite connection, so
                    # the read stays on this thread while backoff uses async sleep.
                    self.db.load_manifest(version)
                    return
                except Exception:
                    if attempt == 2:
                        raise
                    await asyncio.sleep(0.05 * (attempt + 1))

        pending_challenges: list[tuple[ChallengeRecord, str | None]] = []
        expired_challenges: list[tuple[ChallengeRecord, str | None]] = []
        restored_matches: list[ManagedMatch] = []
        inactivity_prompted: list[ManagedMatch] = []
        abandoned_matches: list[ManagedMatch] = []
        errors: list[str] = []

        async with self._global_lock:
            if hasattr(self._store, "reconcile_orphan_locks"):
                self._store.reconcile_orphan_locks()
            for chl, msg_id in self._store.load_open_challenges():
                if now >= chl.expires_at:
                    expired = ChallengeRecord(
                        **{
                            **{f: getattr(chl, f) for f in chl.__slots__},
                            "status": ChallengeStatus.EXPIRED,
                            "generation": chl.generation + 1,
                        }
                    )
                    self._store.save_challenge(expired)
                    self._challenges[expired.challenge_id] = expired
                    expired_challenges.append((expired, msg_id))
                else:
                    self._challenges[chl.challenge_id] = chl
                    pending_challenges.append((chl, msg_id))

            for match in self._store.load_active_matches():
                try:
                    await _load_pinned_manifest(match.dataset_version)
                except Exception as exc:
                    current = self._store.load_match(match.match_id)
                    if current is None or current.status is not MatchLifecycleStatus.DRAFTING:
                        if current is not None:
                            self._store.release_match_locks(current.match_id)
                        continue
                    errors.append(
                        f"Match {match.match_id}: pinned dataset {match.dataset_version!r} unavailable ({type(exc).__name__})"
                    )
                    continue

                # The manifest check may have awaited while a webhook update
                # finalized this match. Re-read before restoring any cache state.
                fresh = self._store.load_match(match.match_id)
                if fresh is None:
                    continue
                if fresh.status is not MatchLifecycleStatus.DRAFTING:
                    self._store.release_match_locks(fresh.match_id)
                    continue
                if fresh.dataset_version != match.dataset_version:
                    continue
                match = fresh
                # Manifest retries advance the real clock; refresh before any
                # deadline checks or new claim windows are derived.
                now = self.clock()

                self._matches[match.match_id] = match
                if match.inactivity_claim_offered_to is not None:
                    if (
                        match.inactivity_claim_expires_at is not None
                        and now >= match.inactivity_claim_expires_at
                    ):
                        term_res = terminate_draft(
                            match.draft_snapshot,
                            reason=TerminationReason.BOTH_INACTIVE,
                            subject_player_id=None,
                            source_label="startup_recovery",
                            caller_reference="downtime_claim_expired",
                        )
                        outcome = MatchOutcomeSummary(
                            reason=MatchOutcomeReason.MUTUAL_INACTIVITY_ABANDONMENT,
                            winner_id=None,
                            loser_id=None,
                            affects_rating=False,
                            inactive_player_id=match.draft_snapshot.active_player_id,
                            resolution=None,
                            terminal_record=term_res.terminal_record,
                        )
                        abandoned = ManagedMatch(
                            **{
                                **{f: getattr(match, f) for f in match.__slots__},
                                "status": MatchLifecycleStatus.ABANDONED,
                                "draft_snapshot": term_res.snapshot,
                                "public_view": term_res.public_view,
                                "generation": match.generation + 1,
                                "inactivity_claim_offered_to": None,
                                "inactivity_claim_expires_at": None,
                                "outcome": outcome,
                                "updated_at": now,
                            }
                        )
                        try:
                            self._persist_terminal_match(
                                abandoned,
                                release_players=True,
                                expected_generation=match.generation,
                                expected_match=match,
                            )
                        except PersistenceConflictError:
                            stored = self._store.load_match(match.match_id)
                            if stored is not None and stored.status is MatchLifecycleStatus.DRAFTING:
                                self._matches[stored.match_id] = stored
                                for pid in stored.players:
                                    self._active_match_by_player[pid] = stored.match_id
                                restored_matches.append(stored)
                            continue
                        self._matches[abandoned.match_id] = abandoned
                        abandoned_matches.append(abandoned)
                    else:
                        self._matches[match.match_id] = match
                        for pid in match.players:
                            self._active_match_by_player[pid] = match.match_id
                        restored_matches.append(match)
                elif now >= match.turn_deadline_at:
                    # A concurrent UI/gameplay write may invalidate the loaded snapshot.
                    # Re-evaluate once from the refreshed state, then leave any further
                    # contention to the normal scheduler without aborting startup.
                    for _ in range(2):
                        now = self.clock()
                        current = self._matches.get(match.match_id)
                        if (current is None or current.status is not MatchLifecycleStatus.DRAFTING
                                or current.inactivity_claim_offered_to is not None
                                or now < current.turn_deadline_at):
                            break
                        active = current.draft_snapshot.active_player_id
                        opponent = current.players[1] if current.players[0] == active else current.players[0]
                        prompted = replace(current, generation=current.generation + 1,
                            inactivity_claim_offered_to=opponent,
                            inactivity_claim_expires_at=now + current.timeout_policy.claim_window_seconds,
                            updated_at=now)
                        try:
                            self._persist_match(prompted)
                        except PersistenceConflictError:
                            continue
                        self._matches[prompted.match_id] = prompted
                        inactivity_prompted.append(prompted)
                        break
                    current = self._matches.get(match.match_id)
                    if current is not None and current.status is MatchLifecycleStatus.DRAFTING:
                        for pid in current.players:
                            self._active_match_by_player[pid] = current.match_id
                        restored_matches.append(current)
                else:
                    self._matches[match.match_id] = match
                    for pid in match.players:
                        self._active_match_by_player[pid] = match.match_id
                    restored_matches.append(match)

        history_repairs = 0
        if self._store is not None:
            for match_id in self._store.load_terminal_matches_missing_history():
                terminal = self._store.load_match(match_id)
                if terminal is not None and terminal.outcome is not None:
                    self._store.save_match_transition(
                        terminal,
                        release_players=True,
                        history_record=HistoricalMatchRecord.from_managed_match(terminal),
                    )
                    self._store.release_match_locks(terminal.match_id)
                    history_repairs += 1

        report = StartupRecoveryReport(
            restored_matches=len(restored_matches),
            pending_challenges=len(pending_challenges),
            expired_challenges=len(expired_challenges),
            abandoned_matches=len(abandoned_matches),
            inactivity_prompted_matches=len(inactivity_prompted),
            history_repairs=history_repairs,
            recovery_errors=tuple(errors),
        )
        return (
            report,
            pending_challenges,
            expired_challenges,
            restored_matches,
            inactivity_prompted,
            abandoned_matches,
        )
