"""SQLite durable persistence store for Kayi Arena (Module 7).

Provides versioned schema migrations, atomic transactions (`BEGIN IMMEDIATE`),
active-player global lock enforcement at the database level, and historical
match storage for Module 8.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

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
    CorruptStateError,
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

SCHEMA_VERSION = 15

_MIGRATIONS: dict[int, tuple[str, ...]] = {
    1: (
        """
        CREATE TABLE IF NOT EXISTS challenges (
            challenge_id TEXT PRIMARY KEY,
            challenge_type TEXT NOT NULL,
            challenger_id TEXT NOT NULL,
            target_player_id TEXT,
            universe_id TEXT NOT NULL,
            game_mode TEXT NOT NULL,
            chat_id TEXT NOT NULL,
            message_id TEXT,
            status TEXT NOT NULL,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL,
            generation INTEGER NOT NULL,
            accepted_by TEXT,
            match_id TEXT
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_challenges_status ON challenges(status)",
        """
        CREATE TABLE IF NOT EXISTS matches (
            match_id TEXT PRIMARY KEY,
            challenge_id TEXT NOT NULL,
            player_1_id TEXT NOT NULL,
            player_2_id TEXT NOT NULL,
            universe_id TEXT NOT NULL,
            game_mode TEXT NOT NULL,
            dataset_version TEXT NOT NULL,
            status TEXT NOT NULL,
            generation INTEGER NOT NULL,
            draft_revision INTEGER NOT NULL,
            turn_started_at REAL NOT NULL,
            turn_deadline_at REAL NOT NULL,
            turn_number_at_start INTEGER NOT NULL,
            inactivity_claim_offered_to TEXT,
            inactivity_claim_expires_at REAL,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            draft_snapshot_json TEXT NOT NULL,
            timeout_policy_json TEXT NOT NULL,
            extensions_remaining_json TEXT NOT NULL,
            message_refs_json TEXT NOT NULL,
            outcome_json TEXT
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_matches_status ON matches(status)",
        """
        CREATE TABLE IF NOT EXISTS active_player_locks (
            player_id TEXT PRIMARY KEY,
            match_id TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS player_profiles (
            player_id TEXT PRIMARY KEY,
            display_name TEXT NOT NULL,
            username TEXT,
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS match_history (
            match_id TEXT PRIMARY KEY,
            universe_id TEXT NOT NULL,
            game_mode TEXT NOT NULL,
            dataset_version TEXT NOT NULL,
            resolution_version TEXT,
            scoring_version TEXT,
            player_1_id TEXT NOT NULL,
            player_2_id TEXT NOT NULL,
            status TEXT NOT NULL,
            outcome_reason TEXT NOT NULL,
            winner_id TEXT,
            loser_id TEXT,
            affects_rating INTEGER NOT NULL,
            wins_player_1 INTEGER,
            wins_player_2 INTEGER,
            draws INTEGER,
            total_player_1 INTEGER,
            total_player_2 INTEGER,
            decided_by TEXT,
            completed_at REAL NOT NULL,
            outcome_json TEXT NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_history_p1 ON match_history(player_1_id, completed_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_history_p2 ON match_history(player_2_id, completed_at DESC)",
        """
        CREATE TABLE IF NOT EXISTS media_cache (
            media_key TEXT PRIMARY KEY,
            character_id TEXT,
            telegram_file_id TEXT NOT NULL,
            source_ref TEXT,
            updated_at TEXT NOT NULL
        )
        """,
    ),
    2: (
        """
        CREATE TABLE IF NOT EXISTS admin_audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            actor_id TEXT NOT NULL,
            action TEXT NOT NULL,
            target_type TEXT NOT NULL,
            target_id TEXT NOT NULL,
            details_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_audit_created ON admin_audit_log(id DESC)",
        """
        CREATE TABLE IF NOT EXISTS bot_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS known_chats (
            chat_id TEXT PRIMARY KEY,
            chat_type TEXT NOT NULL,
            title TEXT,
            updated_at TEXT NOT NULL
        )
        """,
    ),
    3: (
        """
        CREATE TABLE IF NOT EXISTS media_assets (
            media_key TEXT PRIMARY KEY,
            character_id TEXT NOT NULL,
            universe_id TEXT NOT NULL,
            source_url TEXT NOT NULL,
            telegram_file_id TEXT NOT NULL,
            telegram_file_unique_id TEXT NOT NULL,
            channel_id TEXT NOT NULL,
            channel_message_id INTEGER,
            bot_username TEXT NOT NULL,
            image_hash TEXT NOT NULL,
            verification_status TEXT NOT NULL,
            upload_status TEXT NOT NULL,
            attribution TEXT NOT NULL,
            last_error TEXT NOT NULL DEFAULT '',
            last_validated_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_media_assets_char ON media_assets(character_id)",
        "CREATE INDEX IF NOT EXISTS idx_media_assets_univ ON media_assets(universe_id, upload_status)",
    ),
    4: (
        "ALTER TABLE matches ADD COLUMN display_state_json TEXT NOT NULL DEFAULT '{}'",
    ),
    5: (
        """
        CREATE TABLE IF NOT EXISTS admin_roles (
            role_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            emoji TEXT NOT NULL,
            description TEXT NOT NULL,
            permissions_json TEXT NOT NULL,
            universe_scope TEXT NOT NULL,
            allowed_universes_json TEXT NOT NULL,
            is_archived INTEGER NOT NULL DEFAULT 0,
            is_system INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS admin_staff (
            user_id TEXT PRIMARY KEY,
            display_name TEXT NOT NULL,
            username TEXT,
            role_id TEXT NOT NULL,
            status TEXT NOT NULL,
            expires_at TEXT,
            added_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_admin_staff_role ON admin_staff(role_id)",
    ),
    6: (
        """
        CREATE TABLE IF NOT EXISTS character_descriptions (
            character_id TEXT PRIMARY KEY,
            draft_text TEXT NOT NULL,
            published_text TEXT NOT NULL,
            approved INTEGER NOT NULL DEFAULT 0,
            updated_by TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            published_at TEXT
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS character_revisions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            character_id TEXT NOT NULL,
            revision_kind TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            actor_id TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_char_rev_cid ON character_revisions(character_id, revision_kind, id DESC)",
        """
        CREATE TABLE IF NOT EXISTS character_wizard_drafts (
            admin_id TEXT PRIMARY KEY,
            universe_id TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS character_archive_state (
            character_id TEXT PRIMARY KEY,
            is_archived INTEGER NOT NULL DEFAULT 0,
            gameplay_enabled INTEGER NOT NULL DEFAULT 1,
            updated_by TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
    ),
    7: (
        """
        CREATE TABLE IF NOT EXISTS bulk_import_history (
            import_id TEXT PRIMARY KEY,
            universe_id TEXT NOT NULL,
            actor_id TEXT NOT NULL,
            summary_json TEXT NOT NULL,
            undo_payload_json TEXT NOT NULL,
            undone INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_bulk_import_created ON bulk_import_history(created_at DESC)",
    ),
    8: (
        """
        CREATE TABLE IF NOT EXISTS universe_metadata (
            universe_id TEXT PRIMARY KEY,
            aliases_json TEXT NOT NULL,
            emoji TEXT NOT NULL,
            artwork_url TEXT NOT NULL,
            canon_guidelines TEXT NOT NULL,
            ranked_enabled INTEGER NOT NULL DEFAULT 1,
            friendly_enabled INTEGER NOT NULL DEFAULT 1,
            is_archived INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        )
        """,
    ),
    9: (
        """
        CREATE TABLE IF NOT EXISTS user_moderation (
            user_id TEXT PRIMARY KEY,
            warnings_json TEXT NOT NULL,
            restriction_type TEXT NOT NULL,
            restricted_until TEXT,
            reason TEXT NOT NULL,
            staff_note TEXT NOT NULL,
            updated_by TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS group_settings (
            chat_id TEXT PRIMARY KEY,
            ranked_enabled INTEGER NOT NULL DEFAULT 1,
            friendly_enabled INTEGER NOT NULL DEFAULT 1,
            allowed_universes_json TEXT NOT NULL,
            is_restricted INTEGER NOT NULL DEFAULT 0,
            updated_by TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS support_tickets (
            ticket_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            category TEXT NOT NULL,
            priority TEXT NOT NULL,
            status TEXT NOT NULL,
            subject TEXT NOT NULL,
            messages_json TEXT NOT NULL,
            staff_notes_json TEXT NOT NULL,
            assigned_to TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_tickets_user ON support_tickets(user_id, updated_at DESC)",
        """
        CREATE TABLE IF NOT EXISTS broadcast_history (
            broadcast_id TEXT PRIMARY KEY,
            actor_id TEXT NOT NULL,
            audience TEXT NOT NULL,
            text TEXT NOT NULL,
            status TEXT NOT NULL,
            sent_count INTEGER NOT NULL DEFAULT 0,
            failed_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        )
        """,
    ),
    10: (
        """
        CREATE TABLE IF NOT EXISTS player_stat_adjustments (
            player_id TEXT PRIMARY KEY,
            delta_wins INTEGER NOT NULL DEFAULT 0,
            delta_losses INTEGER NOT NULL DEFAULT 0,
            delta_draws INTEGER NOT NULL DEFAULT 0,
            updated_by TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT ''
        )
        """,
    ),
    11: (
        """
        CREATE TABLE IF NOT EXISTS admin_allowed_groups (
            chat_id TEXT PRIMARY KEY,
            title TEXT NOT NULL DEFAULT '',
            added_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
    ),
    12: (
        "ALTER TABLE media_assets ADD COLUMN source_checksum TEXT NOT NULL DEFAULT ''",
    ),
    13: (
        "ALTER TABLE media_assets ADD COLUMN last_error TEXT NOT NULL DEFAULT ''",
    ),
    14: (
        """
        CREATE TABLE IF NOT EXISTS media_channel_posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            character_id TEXT NOT NULL,
            universe_id TEXT NOT NULL,
            media_key TEXT NOT NULL,
            channel_id TEXT NOT NULL,
            message_id INTEGER NOT NULL,
            telegram_file_id TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active',
            superseded_reason TEXT NOT NULL DEFAULT '',
            last_delete_error TEXT NOT NULL DEFAULT '',
            delete_attempts INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(channel_id, message_id)
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_mcp_char_status ON media_channel_posts(character_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_mcp_status ON media_channel_posts(status, universe_id)",
        """
        CREATE TABLE IF NOT EXISTS media_upload_locks (
            lock_key TEXT PRIMARY KEY,
            owner_id TEXT NOT NULL,
            expires_at REAL NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
    ),
    15: (
        """
        CREATE TABLE IF NOT EXISTS error_events (
            error_id TEXT PRIMARY KEY,
            fingerprint TEXT NOT NULL UNIQUE,
            severity TEXT NOT NULL DEFAULT 'error',
            status TEXT NOT NULL DEFAULT 'open',
            module TEXT NOT NULL DEFAULT '',
            handler TEXT NOT NULL DEFAULT '',
            command TEXT NOT NULL DEFAULT '',
            callback_data TEXT NOT NULL DEFAULT '',
            character_id TEXT NOT NULL DEFAULT '',
            universe_id TEXT NOT NULL DEFAULT '',
            match_id TEXT NOT NULL DEFAULT '',
            job_id TEXT NOT NULL DEFAULT '',
            error_type TEXT NOT NULL DEFAULT '',
            message TEXT NOT NULL DEFAULT '',
            traceback TEXT NOT NULL DEFAULT '',
            context_json TEXT NOT NULL DEFAULT '{}',
            occurrence_count INTEGER NOT NULL DEFAULT 1,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            resolved_at TEXT,
            resolved_by INTEGER,
            last_retest_at TEXT,
            last_retest_result TEXT NOT NULL DEFAULT ''
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_error_events_status_last ON error_events(status, last_seen_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_error_events_severity ON error_events(severity, last_seen_at DESC)",
    ),
}


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class SqliteMatchStore:
    """Durable SQLite persistence store for challenges, active matches, and history."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path, isolation_level=None, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._configure_pragmas()
        self._run_migrations()

    def _configure_pragmas(self) -> None:
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA busy_timeout = 5000")
        if self._db_path != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA synchronous = NORMAL")

    def _run_migrations(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL
            )
            """
        )
        applied = {
            int(row["version"])
            for row in self._conn.execute("SELECT version FROM schema_migrations").fetchall()
        }
        for version in sorted(_MIGRATIONS):
            if version in applied:
                continue
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                for stmt in _MIGRATIONS[version]:
                    try:
                        self._conn.execute(stmt)
                    except sqlite3.OperationalError as exc:
                        # Fresh databases may already include columns added by
                        # later ALTER migrations in the base schema.
                        if "duplicate column name" not in str(exc).lower():
                            raise
                self._conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (version, _utc_iso()),
                )
                self._conn.execute("COMMIT")
            except Exception as exc:
                self._conn.execute("ROLLBACK")
                raise PersistenceError(f"Migration v{version} failed: {exc}") from exc

    def current_schema_version(self) -> int:
        row = self._conn.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()
        return int(row["v"]) if row and row["v"] is not None else 0

    def close(self) -> None:
        self._conn.close()

    def backup_to(self, dest_path: str | Path) -> None:
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        target = sqlite3.connect(str(dest))
        try:
            self._conn.backup(target)
        finally:
            target.close()

    # ------------------------------------------------------------------
    # Challenges
    # ------------------------------------------------------------------

    def save_challenge(self, challenge: ChallengeRecord, *, message_id: str | None = None) -> None:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            existing = self.load_challenge(challenge.challenge_id)
            if existing is not None and (existing[0].status is not ChallengeStatus.OPEN or
                                         existing[0].generation != challenge.generation - 1):
                raise PersistenceConflictError("Challenge changed since it was read")
            if existing is None and challenge.generation != 0:
                raise PersistenceConflictError("Expected challenge no longer exists")
            self._upsert_challenge_in_tx(challenge, message_id=message_id)
            self._conn.execute("COMMIT")
        except PersistenceConflictError:
            self._conn.execute("ROLLBACK")
            raise
        except Exception as exc:
            self._conn.execute("ROLLBACK")
            raise PersistenceError(f"Failed saving challenge {challenge.challenge_id}: {exc}") from exc

    def _upsert_challenge_in_tx(
        self, challenge: ChallengeRecord, *, message_id: str | None = None
    ) -> None:
        if message_id is None:
            existing = self._conn.execute(
                "SELECT message_id FROM challenges WHERE challenge_id = ?",
                (challenge.challenge_id,),
            ).fetchone()
            if existing is not None:
                message_id = existing["message_id"]

        self._conn.execute(
            """
            INSERT INTO challenges (
                challenge_id, challenge_type, challenger_id, target_player_id,
                universe_id, game_mode, chat_id, message_id, status,
                created_at, expires_at, generation, accepted_by, match_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(challenge_id) DO UPDATE SET
                challenge_type = excluded.challenge_type,
                challenger_id = excluded.challenger_id,
                target_player_id = excluded.target_player_id,
                universe_id = excluded.universe_id,
                game_mode = excluded.game_mode,
                chat_id = excluded.chat_id,
                message_id = COALESCE(excluded.message_id, challenges.message_id),
                status = excluded.status,
                created_at = excluded.created_at,
                expires_at = excluded.expires_at,
                generation = excluded.generation,
                accepted_by = excluded.accepted_by,
                match_id = excluded.match_id
            """,
            (
                challenge.challenge_id,
                challenge.challenge_type.value,
                challenge.challenger_id,
                challenge.target_player_id,
                challenge.universe_id,
                challenge.game_mode,
                challenge.chat_id,
                message_id,
                challenge.status.value,
                float(challenge.created_at),
                float(challenge.expires_at),
                int(challenge.generation),
                challenge.accepted_by,
                challenge.match_id,
            ),
        )

    def set_challenge_message(self, challenge_id: str, chat_id: str, message_id: str) -> None:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                "UPDATE challenges SET chat_id = ?, message_id = ? WHERE challenge_id = ?",
                (chat_id, message_id, challenge_id),
            )
            self._conn.execute("COMMIT")
        except Exception as exc:
            self._conn.execute("ROLLBACK")
            raise PersistenceError(f"Failed updating challenge message ref: {exc}") from exc

    def _row_to_challenge(self, row: sqlite3.Row) -> tuple[ChallengeRecord, str | None]:
        try:
            chl = ChallengeRecord(
                challenge_id=str(row["challenge_id"]),
                challenge_type=ChallengeType(str(row["challenge_type"])),
                challenger_id=str(row["challenger_id"]),
                target_player_id=row["target_player_id"],
                universe_id=str(row["universe_id"]),
                game_mode=str(row["game_mode"]),
                chat_id=str(row["chat_id"]),
                status=ChallengeStatus(str(row["status"])),
                created_at=float(row["created_at"]),
                expires_at=float(row["expires_at"]),
                generation=int(row["generation"]),
                accepted_by=row["accepted_by"],
                match_id=row["match_id"],
            )
            return chl, row["message_id"]
        except Exception as exc:
            raise CorruptStateError(f"Corrupt challenge row {row['challenge_id']}: {exc}") from exc

    def load_challenge(self, challenge_id: str) -> tuple[ChallengeRecord, str | None] | None:
        row = self._conn.execute(
            "SELECT * FROM challenges WHERE challenge_id = ?", (challenge_id,)
        ).fetchone()
        return self._row_to_challenge(row) if row is not None else None

    def load_open_challenges(self) -> list[tuple[ChallengeRecord, str | None]]:
        rows = self._conn.execute(
            "SELECT * FROM challenges WHERE status = ? ORDER BY created_at ASC",
            (ChallengeStatus.OPEN.value,),
        ).fetchall()
        return [self._row_to_challenge(r) for r in rows]

    # ------------------------------------------------------------------
    # Matches & Atomic Locks
    # ------------------------------------------------------------------

    def accept_challenge_and_create_match(
        self, challenge: ChallengeRecord, match: ManagedMatch
    ) -> None:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            existing = self.load_challenge(challenge.challenge_id)
            if existing is None or existing[0].status is not ChallengeStatus.OPEN or existing[0].generation != challenge.generation - 1:
                raise PersistenceConflictError("Challenge acceptance lost its generation fence")
            self._upsert_challenge_in_tx(challenge)
            for pid in match.players:
                self._conn.execute(
                    "INSERT INTO active_player_locks (player_id, match_id) VALUES (?, ?)",
                    (pid, match.match_id),
                )
            self._upsert_match_in_tx(match)
            self._conn.execute("COMMIT")
        except PersistenceConflictError:
            self._conn.execute("ROLLBACK")
            raise
        except sqlite3.IntegrityError as exc:
            self._conn.execute("ROLLBACK")
            raise PersistenceError(f"Active match lock conflict: {exc}") from exc
        except Exception as exc:
            self._conn.execute("ROLLBACK")
            raise PersistenceError(f"Failed accepting challenge {challenge.challenge_id}: {exc}") from exc

    def save_match_transition(
        self,
        match: ManagedMatch,
        *,
        release_players: bool = False,
        history_record: HistoricalMatchRecord | None = None,
        expected_generation: int | None = None,
        expected_match: ManagedMatch | None = None,
    ) -> None:
        if expected_match is not None and (
            match.generation < expected_match.generation
            or (expected_generation is not None and expected_generation != expected_match.generation)
        ):
            raise PersistenceConflictError("Inconsistent match generation fence")
        refs_json = json.dumps(
            [{"chat_id": r.chat_id, "message_id": r.message_id, "kind": r.kind} for r in match.message_refs],
            separators=(",", ":"),
        )
        display_json = json.dumps(display_state_to_dict(match.display_state), separators=(",", ":"))
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            existing = self._conn.execute(
                "SELECT * FROM matches WHERE match_id = ?",
                (match.match_id,),
            ).fetchone()
            if existing is None and expected_generation is not None:
                raise PersistenceConflictError("Expected match no longer exists")
            if expected_match is not None and (existing is None or self._row_to_match(existing) != expected_match):
                raise PersistenceConflictError("Match changed since it was read")
            if existing is not None:
                existing_status = MatchLifecycleStatus(str(existing["status"]))
                if existing_status in TERMINAL_MATCH_STATUSES:
                    terminal_same = (
                        existing_status is match.status
                        and int(existing["generation"]) == int(match.generation)
                        and (existing["outcome_json"] or None)
                        == (
                            json.dumps(
                                outcome_to_dict(match.outcome), separators=(",", ":")
                            )
                            if match.outcome is not None
                            else None
                        )
                    )
                    if terminal_same:
                        # Preserve terminal gameplay data, but keep UI metadata current.
                        if expected_match is not None:
                            self._conn.execute(
                                "UPDATE matches SET message_refs_json = ?, display_state_json = ? "
                                "WHERE match_id = ?",
                                (refs_json, display_json, match.match_id),
                            )
                        if release_players:
                            self._conn.execute(
                                "DELETE FROM active_player_locks WHERE match_id = ?",
                                (match.match_id,),
                            )
                        if history_record is not None:
                            persisted_completed_at = existing["updated_at"]
                            replay_history = (
                                replace(
                                    history_record,
                                    completed_at=float(persisted_completed_at),
                                )
                                if persisted_completed_at is not None
                                else history_record
                            )
                            self._insert_history_in_tx(replay_history)
                        self._conn.execute("COMMIT")
                        return
                    raise PersistenceConflictError(
                        f"Terminal match {match.match_id} cannot be overwritten"
                    )
            if existing is not None and expected_match is None and (expected_generation is None or match.generation != expected_generation + 1):
                raise PersistenceConflictError("Active replacement requires an advancing CAS or exact prior state")
            if expected_generation is not None and existing is not None:
                if int(existing["generation"]) != int(expected_generation):
                    raise PersistenceConflictError(
                        f"Concurrent modification on match {match.match_id}: "
                        f"expected gen {expected_generation}"
                    )
            self._upsert_match_in_tx(match)
            if release_players:
                self._conn.execute(
                    "DELETE FROM active_player_locks WHERE match_id = ?",
                    (match.match_id,),
                )
            if history_record is not None:
                self._insert_history_in_tx(history_record)
            self._conn.execute("COMMIT")
        except PersistenceConflictError:
            self._conn.execute("ROLLBACK")
            raise
        except Exception as exc:
            self._conn.execute("ROLLBACK")
            raise PersistenceError(f"Failed saving match {match.match_id}: {exc}") from exc

    def _upsert_match_in_tx(self, match: ManagedMatch) -> None:
        refs_json = json.dumps(
            [{"chat_id": r.chat_id, "message_id": r.message_id, "kind": r.kind} for r in match.message_refs],
            separators=(",", ":"),
        )
        policy_json = json.dumps(timeout_policy_to_dict(match.timeout_policy), separators=(",", ":"))
        ext_json = json.dumps(
            {str(k): int(v) for k, v in match.extensions_remaining.items()},
            separators=(",", ":"),
        )
        outcome_json = (
            json.dumps(outcome_to_dict(match.outcome), separators=(",", ":"))
            if match.outcome is not None
            else None
        )
        snap_json = match.draft_snapshot.to_json()
        display_json = json.dumps(display_state_to_dict(match.display_state), separators=(",", ":"))

        self._conn.execute(
            """
            INSERT INTO matches (
                match_id, challenge_id, player_1_id, player_2_id, universe_id,
                game_mode, dataset_version, status, generation, draft_revision,
                turn_started_at, turn_deadline_at, turn_number_at_start,
                inactivity_claim_offered_to, inactivity_claim_expires_at,
                created_at, updated_at, draft_snapshot_json, timeout_policy_json,
                extensions_remaining_json, message_refs_json, outcome_json, display_state_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(match_id) DO UPDATE SET
                status = excluded.status,
                generation = excluded.generation,
                draft_revision = excluded.draft_revision,
                turn_started_at = excluded.turn_started_at,
                turn_deadline_at = excluded.turn_deadline_at,
                turn_number_at_start = excluded.turn_number_at_start,
                inactivity_claim_offered_to = excluded.inactivity_claim_offered_to,
                inactivity_claim_expires_at = excluded.inactivity_claim_expires_at,
                updated_at = excluded.updated_at,
                draft_snapshot_json = excluded.draft_snapshot_json,
                timeout_policy_json = excluded.timeout_policy_json,
                extensions_remaining_json = excluded.extensions_remaining_json,
                message_refs_json = excluded.message_refs_json,
                outcome_json = excluded.outcome_json,
                display_state_json = excluded.display_state_json
            """,
            (
                match.match_id,
                match.challenge_id,
                match.players[0],
                match.players[1],
                match.universe_id,
                match.game_mode,
                match.dataset_version,
                match.status.value,
                int(match.generation),
                int(match.draft_snapshot.revision),
                float(match.turn_started_at),
                float(match.turn_deadline_at),
                int(match.turn_number_at_start),
                match.inactivity_claim_offered_to,
                float(match.inactivity_claim_expires_at)
                if match.inactivity_claim_expires_at is not None
                else None,
                float(match.created_at),
                float(match.updated_at),
                snap_json,
                policy_json,
                ext_json,
                refs_json,
                outcome_json,
                display_json,
            ),
        )

    def _row_to_match(self, row: sqlite3.Row) -> ManagedMatch:
        try:
            snap = DraftSnapshot.from_dict(json.loads(row["draft_snapshot_json"]))
            policy = timeout_policy_from_dict(json.loads(row["timeout_policy_json"]))
            ext = {str(k): int(v) for k, v in json.loads(row["extensions_remaining_json"]).items()}
            refs = tuple(
                MessageReference(
                    chat_id=str(item["chat_id"]),
                    message_id=str(item["message_id"]),
                    kind=str(item.get("kind", "game")),
                )
                for item in json.loads(row["message_refs_json"])
            )
            outcome_raw = row["outcome_json"]
            outcome = outcome_from_dict(json.loads(outcome_raw)) if outcome_raw else None
            display_raw = (
                row["display_state_json"]
                if "display_state_json" in row.keys() and row["display_state_json"]
                else None
            )
            display_state = display_state_from_dict(json.loads(display_raw)) if display_raw else display_state_from_dict(None)
            return ManagedMatch(
                match_id=str(row["match_id"]),
                challenge_id=str(row["challenge_id"]),
                players=(str(row["player_1_id"]), str(row["player_2_id"])),
                universe_id=str(row["universe_id"]),
                game_mode=str(row["game_mode"]),
                dataset_version=str(row["dataset_version"]),
                status=MatchLifecycleStatus(str(row["status"])),
                draft_snapshot=snap,
                public_view=project_public_view(snap),
                generation=int(row["generation"]),
                turn_started_at=float(row["turn_started_at"]),
                turn_deadline_at=float(row["turn_deadline_at"]),
                turn_number_at_start=int(row["turn_number_at_start"]),
                extensions_remaining=ext,
                timeout_policy=policy,
                created_at=float(row["created_at"]),
                updated_at=float(row["updated_at"]),
                inactivity_claim_offered_to=row["inactivity_claim_offered_to"],
                inactivity_claim_expires_at=row["inactivity_claim_expires_at"],
                message_refs=refs,
                outcome=outcome,
                display_state=display_state,
            )
        except Exception as exc:
            raise CorruptStateError(f"Corrupt match row {row['match_id']}: {exc}") from exc

    def load_match(self, match_id: str) -> ManagedMatch | None:
        row = self._conn.execute("SELECT * FROM matches WHERE match_id = ?", (match_id,)).fetchone()
        return self._row_to_match(row) if row is not None else None

    def load_active_matches(self) -> list[ManagedMatch]:
        rows = self._conn.execute(
            "SELECT * FROM matches WHERE status = ? ORDER BY created_at ASC",
            (MatchLifecycleStatus.DRAFTING.value,),
        ).fetchall()
        return [self._row_to_match(r) for r in rows]

    def load_terminal_matches(self) -> list[ManagedMatch]:
        statuses = tuple(status.value for status in TERMINAL_MATCH_STATUSES)
        placeholders = ",".join("?" for _ in statuses)
        rows = self._conn.execute(
            f"SELECT * FROM matches WHERE status IN ({placeholders}) ORDER BY created_at ASC",
            statuses,
        ).fetchall()
        return [self._row_to_match(r) for r in rows]

    def load_terminal_matches_missing_history(self) -> list[str]:
        statuses = tuple(status.value for status in TERMINAL_MATCH_STATUSES)
        placeholders = ",".join("?" for _ in statuses)
        rows = self._conn.execute(
            f"""
            SELECT m.match_id FROM matches m
            LEFT JOIN match_history h ON m.match_id = h.match_id
            WHERE h.match_id IS NULL AND m.status IN ({placeholders})
            ORDER BY m.created_at ASC
            """,
            statuses,
        ).fetchall()
        return [str(row["match_id"]) for row in rows]

    def load_active_player_locks(self) -> dict[str, str]:
        rows = self._conn.execute("SELECT player_id, match_id FROM active_player_locks").fetchall()
        return {str(r["player_id"]): str(r["match_id"]) for r in rows}

    def reconcile_orphan_locks(self) -> int:
        return 0

    def release_match_locks(self, match_id: str) -> None:
        """Release persistent player locks for a match by ID (idempotent)."""
        self._conn.execute(
            "DELETE FROM active_player_locks WHERE match_id = ?", (match_id,)
        )

    # ------------------------------------------------------------------
    # Historical Match Records
    # ------------------------------------------------------------------

    def _insert_history_in_tx(self, rec: HistoricalMatchRecord) -> None:
        self._conn.execute(
            """
            INSERT INTO match_history (
                match_id, universe_id, game_mode, dataset_version,
                resolution_version, scoring_version, player_1_id, player_2_id,
                status, outcome_reason, winner_id, loser_id, affects_rating,
                wins_player_1, wins_player_2, draws, total_player_1, total_player_2,
                decided_by, completed_at, outcome_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(match_id) DO NOTHING
            """,
            (
                rec.match_id,
                rec.universe_id,
                rec.game_mode,
                rec.dataset_version,
                rec.resolution_version,
                rec.scoring_version,
                rec.player_1_id,
                rec.player_2_id,
                rec.status.value,
                rec.outcome_reason.value,
                rec.winner_id,
                rec.loser_id,
                1 if rec.affects_rating else 0,
                rec.wins_player_1,
                rec.wins_player_2,
                rec.draws,
                rec.total_player_1,
                rec.total_player_2,
                rec.decided_by,
                float(rec.completed_at),
                json.dumps(outcome_to_dict(rec.outcome), separators=(",", ":")),
            ),
        )

    def _row_to_history(self, row: sqlite3.Row) -> HistoricalMatchRecord:
        return HistoricalMatchRecord(
            match_id=str(row["match_id"]),
            universe_id=str(row["universe_id"]),
            game_mode=str(row["game_mode"]),
            dataset_version=str(row["dataset_version"]),
            resolution_version=row["resolution_version"],
            scoring_version=row["scoring_version"],
            player_1_id=str(row["player_1_id"]),
            player_2_id=str(row["player_2_id"]),
            status=MatchLifecycleStatus(str(row["status"])),
            outcome_reason=outcome_from_dict(json.loads(row["outcome_json"])).reason,
            winner_id=row["winner_id"],
            loser_id=row["loser_id"],
            affects_rating=bool(row["affects_rating"]),
            wins_player_1=row["wins_player_1"],
            wins_player_2=row["wins_player_2"],
            draws=row["draws"],
            total_player_1=row["total_player_1"],
            total_player_2=row["total_player_2"],
            decided_by=row["decided_by"],
            completed_at=float(row["completed_at"]),
            outcome=outcome_from_dict(json.loads(row["outcome_json"])),
        )

    def get_historical_match(self, match_id: str) -> HistoricalMatchRecord | None:
        row = self._conn.execute(
            "SELECT * FROM match_history WHERE match_id = ?", (match_id,)
        ).fetchone()
        return self._row_to_history(row) if row is not None else None

    def list_match_history(
        self, player_id: str | None = None, *, limit: int | None = 20, offset: int = 0
    ) -> list[HistoricalMatchRecord]:
        if player_id is None:
            if limit is None:
                rows = self._conn.execute(
                    "SELECT * FROM match_history ORDER BY completed_at DESC"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM match_history ORDER BY completed_at DESC LIMIT ? OFFSET ?",
                    (limit, offset),
                ).fetchall()
        else:
            if limit is None:
                rows = self._conn.execute(
                    """
                    SELECT * FROM match_history
                    WHERE player_1_id = ? OR player_2_id = ?
                    ORDER BY completed_at DESC
                    """,
                    (player_id, player_id),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM match_history
                    WHERE player_1_id = ? OR player_2_id = ?
                    ORDER BY completed_at DESC LIMIT ? OFFSET ?
                    """,
                    (player_id, player_id, limit, offset),
                ).fetchall()
        return [self._row_to_history(r) for r in rows]

    def query_player_history(
        self,
        player_id: str,
        *,
        game_mode: str = "ranked",
        universe_id: str | None = None,
        limit: int = 5,
        offset: int = 0,
    ) -> tuple[list[HistoricalMatchRecord], int]:
        statuses = tuple(s.value for s in COUNTED_HISTORY_STATUSES)
        placeholders = ",".join("?" for _ in statuses)
        where = (
            f"(player_1_id = ? OR player_2_id = ?) AND game_mode = ? "
            f"AND status IN ({placeholders})"
        )
        params: list[Any] = [player_id, player_id, game_mode, *statuses]
        if universe_id and universe_id != "all":
            where += " AND universe_id = ?"
            params.append(universe_id)

        total_row = self._conn.execute(
            f"SELECT COUNT(*) AS cnt FROM match_history WHERE {where}",
            tuple(params),
        ).fetchone()
        total = int(total_row["cnt"]) if total_row is not None else 0

        rows = self._conn.execute(
            f"""
            SELECT * FROM match_history
            WHERE {where}
            ORDER BY completed_at DESC, match_id DESC
            LIMIT ? OFFSET ?
            """,
            (*params, max(1, int(limit)), max(0, int(offset))),
        ).fetchall()
        return [self._row_to_history(r) for r in rows], total

    def compute_genuine_player_statistics(
        self,
        player_id: str,
        *,
        game_mode: str = "ranked",
        universe_id: str | None = None,
    ) -> PlayerStatsSummary:
        """Compute unmodified lifetime statistics strictly from match_history."""
        statuses = tuple(s.value for s in COUNTED_HISTORY_STATUSES)
        placeholders = ",".join("?" for _ in statuses)
        where = (
            f"(player_1_id = ? OR player_2_id = ?) AND game_mode = ? "
            f"AND status IN ({placeholders})"
        )
        params: list[Any] = [player_id, player_id, game_mode, *statuses]
        if universe_id and universe_id != "all":
            where += " AND universe_id = ?"
            params.append(universe_id)
        rows = self._conn.execute(
            f"SELECT * FROM match_history WHERE {where} ORDER BY completed_at ASC, match_id ASC",
            tuple(params),
        ).fetchall()
        return summarize_player_records([self._row_to_history(r) for r in rows], player_id)

    def get_player_stat_adjustment(self, player_id: str) -> PlayerStatAdjustment | None:
        row = self._conn.execute(
            "SELECT * FROM player_stat_adjustments WHERE player_id = ?",
            (str(player_id),),
        ).fetchone()
        if row is None:
            return None
        return PlayerStatAdjustment(
            player_id=str(row["player_id"]),
            delta_wins=int(row["delta_wins"]),
            delta_losses=int(row["delta_losses"]),
            delta_draws=int(row["delta_draws"]),
            updated_by=str(row["updated_by"]),
            updated_at=str(row["updated_at"]),
            reason=str(row["reason"] or ""),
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
        """Atomically apply an owner-only statistics adjustment without altering match_history."""
        pid = str(player_id)
        now = _utc_iso()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            genuine = self.compute_genuine_player_statistics(pid, game_mode="ranked", universe_id=None)
            cur_adj = self.get_player_stat_adjustment(pid)
            prev_stats = apply_stat_adjustment(genuine, cur_adj)

            if mode == "restore":
                self._conn.execute(
                    "DELETE FROM player_stat_adjustments WHERE player_id = ?",
                    (pid,),
                )
                self._conn.execute("COMMIT")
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
            self._conn.execute(
                """
                INSERT INTO player_stat_adjustments
                    (player_id, delta_wins, delta_losses, delta_draws, updated_by, updated_at, reason)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(player_id) DO UPDATE SET
                    delta_wins = excluded.delta_wins,
                    delta_losses = excluded.delta_losses,
                    delta_draws = excluded.delta_draws,
                    updated_by = excluded.updated_by,
                    updated_at = excluded.updated_at,
                    reason = excluded.reason
                """,
                (pid, dw, dl, dd, str(updated_by), now, str(reason)),
            )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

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
        statuses = tuple(s.value for s in COUNTED_HISTORY_STATUSES)
        placeholders = ",".join("?" for _ in statuses)
        rows = self._conn.execute(
            f"""
            SELECT DISTINCT universe_id FROM match_history
            WHERE (player_1_id = ? OR player_2_id = ?) AND status IN ({placeholders})
            ORDER BY universe_id ASC
            """,
            (player_id, player_id, *statuses),
        ).fetchall()
        return [str(r["universe_id"]) for r in rows]

    def get_match_duration_seconds(self, match_id: str) -> float | None:
        row = self._conn.execute(
            "SELECT created_at, updated_at FROM matches WHERE match_id = ?",
            (match_id,),
        ).fetchone()
        if row is None:
            return None
        return max(0.0, float(row["updated_at"]) - float(row["created_at"]))

    def get_player_display_names(self, player_ids: list[str] | tuple[str, ...]) -> dict[str, str]:
        cleaned = [str(pid) for pid in player_ids if pid]
        if not cleaned:
            return {}
        placeholders = ",".join("?" for _ in cleaned)
        rows = self._conn.execute(
            f"SELECT player_id, display_name FROM player_profiles WHERE player_id IN ({placeholders})",
            tuple(cleaned),
        ).fetchall()
        return {str(r["player_id"]): str(r["display_name"]) for r in rows}

    # ------------------------------------------------------------------
    # Player Profiles & Media Cache
    # ------------------------------------------------------------------

    def upsert_player_profile(
        self, player_id: str, display_name: str, username: str | None = None
    ) -> None:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO player_profiles (player_id, display_name, username, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(player_id) DO UPDATE SET
                    display_name = excluded.display_name,
                    username = COALESCE(excluded.username, player_profiles.username),
                    updated_at = excluded.updated_at
                """,
                (player_id, display_name, username, _utc_iso()),
            )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")

    def load_player_names(self) -> dict[str, str]:
        rows = self._conn.execute("SELECT player_id, display_name FROM player_profiles").fetchall()
        return {str(r["player_id"]): str(r["display_name"]) for r in rows}

    def save_media_cache(
        self,
        media_key: str,
        telegram_file_id: str,
        *,
        character_id: str | None = None,
        source_ref: str = "",
    ) -> None:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO media_cache (media_key, character_id, telegram_file_id, source_ref, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(media_key) DO UPDATE SET
                    telegram_file_id = excluded.telegram_file_id,
                    updated_at = excluded.updated_at
                """,
                (media_key, character_id, telegram_file_id, source_ref, _utc_iso()),
            )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")

    def get_media_cache(self, media_key: str) -> str | None:
        row = self._conn.execute(
            "SELECT telegram_file_id FROM media_assets WHERE media_key = ? AND upload_status = 'uploaded'",
            (media_key,),
        ).fetchone()
        if row is not None and row["telegram_file_id"]:
            return str(row["telegram_file_id"])
        row2 = self._conn.execute(
            "SELECT telegram_file_id FROM media_cache WHERE media_key = ?", (media_key,)
        ).fetchone()
        return str(row2["telegram_file_id"]) if row2 is not None else None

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
        now = _utc_iso()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO media_assets (
                    media_key, character_id, universe_id, source_url,
                    telegram_file_id, telegram_file_unique_id, channel_id,
                    channel_message_id, bot_username, image_hash,
                    source_checksum,
                    verification_status, upload_status, attribution,
                    last_error, last_validated_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(media_key) DO UPDATE SET
                    source_url = excluded.source_url,
                    telegram_file_id = excluded.telegram_file_id,
                    telegram_file_unique_id = excluded.telegram_file_unique_id,
                    channel_id = excluded.channel_id,
                    channel_message_id = excluded.channel_message_id,
                    bot_username = excluded.bot_username,
                    image_hash = excluded.image_hash,
                    source_checksum = excluded.source_checksum,
                    verification_status = excluded.verification_status,
                    upload_status = excluded.upload_status,
                    attribution = excluded.attribution,
                    last_error = excluded.last_error,
                    last_validated_at = excluded.last_validated_at,
                    updated_at = excluded.updated_at
                """,
                (
                    media_key,
                    character_id,
                    universe_id,
                    source_url,
                    telegram_file_id,
                    telegram_file_unique_id,
                    channel_id,
                    channel_message_id,
                    bot_username,
                    image_hash,
                    source_checksum,
                    verification_status,
                    upload_status,
                    attribution,
                    last_error,
                    now,
                    now,
                ),
            )
            self._conn.execute("COMMIT")
        except Exception as exc:
            self._conn.execute("ROLLBACK")
            raise PersistenceError(f"Failed saving media asset {media_key}: {exc}") from exc

    def get_media_asset_by_character(self, character_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM media_assets WHERE character_id = ? ORDER BY (upload_status = 'invalidated') ASC, updated_at DESC, rowid DESC LIMIT 1",
            (character_id,),
        ).fetchone()
        return dict(row) if row is not None else None

    def get_media_stats(self, universe_id: str | None = None) -> dict[str, int]:
        where = "WHERE universe_id = ?" if universe_id else ""
        params = (universe_id,) if universe_id else ()
        rows = self._conn.execute(
            f"SELECT upload_status, COUNT(*) AS cnt FROM media_assets {where} GROUP BY upload_status",
            params,
        ).fetchall()
        counts = {str(r["upload_status"]): int(r["cnt"]) for r in rows}
        return {
            "total": sum(counts.values()),
            "uploaded": counts.get("uploaded", 0),
            "pending": counts.get("pending", 0),
            "failed": counts.get("failed", 0),
        }

    def list_failed_media_assets(
        self, universe_id: str | None = None, *, limit: int = 200
    ) -> list[dict[str, Any]]:
        where = "WHERE universe_id = ?" if universe_id else ""
        params: list[Any] = [universe_id] if universe_id else []
        rows = self._conn.execute(
            f"SELECT * FROM media_assets {where} ORDER BY updated_at DESC, media_key ASC",
            tuple(params),
        ).fetchall()
        latest_by_char: dict[str, dict[str, Any]] = {}
        for r in rows:
            cid = str(r["character_id"])
            if cid not in latest_by_char:
                latest_by_char[cid] = dict(r)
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
        where = "WHERE universe_id = ?" if universe_id else ""
        params: tuple[Any, ...] = (universe_id,) if universe_id else ()
        rows = self._conn.execute(
            f"SELECT * FROM media_assets {where} ORDER BY updated_at DESC, media_key ASC LIMIT ?",
            (*params, limit),
        ).fetchall()
        return [dict(r) for r in rows]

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
        now = _utc_iso()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO media_channel_posts (
                    character_id, universe_id, media_key, channel_id, message_id,
                    telegram_file_id, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(channel_id, message_id) DO UPDATE SET
                    character_id = excluded.character_id,
                    universe_id = excluded.universe_id,
                    media_key = excluded.media_key,
                    telegram_file_id = excluded.telegram_file_id,
                    status = excluded.status,
                    updated_at = excluded.updated_at
                """,
                (
                    character_id,
                    universe_id,
                    media_key,
                    str(channel_id),
                    int(message_id),
                    telegram_file_id,
                    status,
                    now,
                    now,
                ),
            )
            self._conn.execute("COMMIT")
        except Exception as exc:
            self._conn.execute("ROLLBACK")
            raise PersistenceError(f"Failed recording media channel post: {exc}") from exc

    def list_media_channel_posts(
        self,
        universe_id: str | None = None,
        *,
        character_id: str | None = None,
        status: str | None = None,
        limit: int = 5000,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if universe_id:
            clauses.append("universe_id = ?")
            params.append(universe_id)
        if character_id:
            clauses.append("character_id = ?")
            params.append(character_id)
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"SELECT * FROM media_channel_posts {where} ORDER BY id DESC LIMIT ?",
            (*params, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def mark_channel_post_superseded(
        self,
        *,
        character_id: str,
        keep_message_id: int | None = None,
        channel_id: str | None = None,
        reason: str = "replaced",
    ) -> list[dict[str, Any]]:
        now = _utc_iso()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            clauses = ["character_id = ?", "status = 'active'"]
            params: list[Any] = [character_id]
            if keep_message_id is not None:
                clauses.append("message_id != ?")
                params.append(int(keep_message_id))
            if channel_id is not None:
                clauses.append("channel_id = ?")
                params.append(str(channel_id))
            where = " AND ".join(clauses)
            rows = self._conn.execute(
                f"SELECT * FROM media_channel_posts WHERE {where}",
                tuple(params),
            ).fetchall()
            if rows:
                self._conn.execute(
                    f"UPDATE media_channel_posts SET status = 'superseded', superseded_reason = ?, updated_at = ? WHERE {where}",
                    (reason, now, *params),
                )
            self._conn.execute("COMMIT")
            return [dict(r) for r in rows]
        except Exception:
            self._conn.execute("ROLLBACK")
            return []

    def mark_channel_post_deleted(self, channel_id: str, message_id: int) -> None:
        now = _utc_iso()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                "UPDATE media_channel_posts SET status = 'deleted', last_delete_error = '', updated_at = ? WHERE channel_id = ? AND message_id = ?",
                (now, str(channel_id), int(message_id)),
            )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")

    def record_channel_post_delete_failure(
        self, channel_id: str, message_id: int, error: str
    ) -> None:
        now = _utc_iso()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                UPDATE media_channel_posts
                SET status = 'pending_deletion',
                    last_delete_error = ?,
                    delete_attempts = delete_attempts + 1,
                    updated_at = ?
                WHERE channel_id = ? AND message_id = ?
                """,
                (error[:300], now, str(channel_id), int(message_id)),
            )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")

    def acquire_media_upload_lock(
        self, lock_key: str, owner_id: str, *, ttl_seconds: float = 60.0
    ) -> bool:
        import time as _time

        now_ts = _time.time()
        expires_at = now_ts + max(5.0, ttl_seconds)
        now_iso = _utc_iso()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._conn.execute(
                "SELECT owner_id, expires_at FROM media_upload_locks WHERE lock_key = ?",
                (lock_key,),
            ).fetchone()
            if row is not None and float(row["expires_at"]) > now_ts and str(row["owner_id"]) != owner_id:
                self._conn.execute("COMMIT")
                return False
            self._conn.execute(
                """
                INSERT INTO media_upload_locks (lock_key, owner_id, expires_at, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(lock_key) DO UPDATE SET
                    owner_id = excluded.owner_id,
                    expires_at = excluded.expires_at,
                    updated_at = excluded.updated_at
                """,
                (lock_key, owner_id, expires_at, now_iso),
            )
            self._conn.execute("COMMIT")
            return True
        except Exception:
            self._conn.execute("ROLLBACK")
            return False

    def release_media_upload_lock(self, lock_key: str, owner_id: str) -> None:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                "DELETE FROM media_upload_locks WHERE lock_key = ? AND owner_id = ?",
                (lock_key, owner_id),
            )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")

    # ------------------------------------------------------------------
    # Error Events (v15)
    # ------------------------------------------------------------------

    def record_error_event(self, payload: dict[str, Any]) -> dict[str, Any]:
        now = str(payload.get("last_seen_at") or _utc_iso())
        fingerprint = str(payload.get("fingerprint") or "")
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            existing = self._conn.execute(
                "SELECT * FROM error_events WHERE fingerprint = ?",
                (fingerprint,),
            ).fetchone()
            if existing is not None:
                error_id = str(existing["error_id"])
                new_status = "open" if str(existing["status"]) == "resolved" else str(existing["status"])
                self._conn.execute(
                    """
                    UPDATE error_events
                    SET severity = ?,
                        status = ?,
                        message = ?,
                        traceback = ?,
                        context_json = ?,
                        occurrence_count = occurrence_count + 1,
                        last_seen_at = ?
                    WHERE error_id = ?
                    """,
                    (
                        str(payload.get("severity") or existing["severity"]),
                        new_status,
                        str(payload.get("message") or existing["message"]),
                        str(payload.get("traceback") or existing["traceback"]),
                        json.dumps(payload.get("context") or {}),
                        now,
                        error_id,
                    ),
                )
            else:
                error_id = str(payload.get("error_id") or "")
                self._conn.execute(
                    """
                    INSERT INTO error_events (
                        error_id, fingerprint, severity, status, module, handler, command,
                        callback_data, character_id, universe_id, match_id, job_id,
                        error_type, message, traceback, context_json, occurrence_count,
                        first_seen_at, last_seen_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        error_id,
                        fingerprint,
                        str(payload.get("severity") or "error"),
                        str(payload.get("status") or "open"),
                        str(payload.get("module") or ""),
                        str(payload.get("handler") or ""),
                        str(payload.get("command") or ""),
                        str(payload.get("callback_data") or ""),
                        str(payload.get("character_id") or ""),
                        str(payload.get("universe_id") or ""),
                        str(payload.get("match_id") or ""),
                        str(payload.get("job_id") or ""),
                        str(payload.get("error_type") or ""),
                        str(payload.get("message") or ""),
                        str(payload.get("traceback") or ""),
                        json.dumps(payload.get("context") or {}),
                        now,
                        now,
                    ),
                )
            row = self._conn.execute(
                "SELECT * FROM error_events WHERE error_id = ?",
                (error_id,),
            ).fetchone()
            self._conn.execute("COMMIT")
            return self._row_to_error_event(row) if row is not None else {"error_id": error_id}
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    @staticmethod
    def _row_to_error_event(row: sqlite3.Row) -> dict[str, Any]:
        try:
            ctx = json.loads(row["context_json"] or "{}")
        except Exception:
            ctx = {}
        return {
            "error_id": row["error_id"],
            "fingerprint": row["fingerprint"],
            "severity": row["severity"],
            "status": row["status"],
            "module": row["module"],
            "handler": row["handler"],
            "command": row["command"],
            "callback_data": row["callback_data"],
            "character_id": row["character_id"],
            "universe_id": row["universe_id"],
            "match_id": row["match_id"],
            "job_id": row["job_id"],
            "error_type": row["error_type"],
            "message": row["message"],
            "traceback": row["traceback"],
            "context": ctx,
            "occurrence_count": int(row["occurrence_count"] or 1),
            "first_seen_at": row["first_seen_at"],
            "last_seen_at": row["last_seen_at"],
            "resolved_at": row["resolved_at"],
            "resolved_by": row["resolved_by"],
            "last_retest_at": row["last_retest_at"],
            "last_retest_result": row["last_retest_result"],
        }

    def list_error_events(
        self,
        *,
        status: str | None = None,
        severity: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if severity:
            clauses.append("severity = ?")
            params.append(severity)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(limit, 500)))
        rows = self._conn.execute(
            f"SELECT * FROM error_events {where} ORDER BY last_seen_at DESC LIMIT ?",
            tuple(params),
        ).fetchall()
        return [self._row_to_error_event(r) for r in rows]

    def get_error_event(self, error_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM error_events WHERE error_id = ?",
            (error_id,),
        ).fetchone()
        return self._row_to_error_event(row) if row is not None else None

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
        now = _utc_iso()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            existing = self._conn.execute(
                "SELECT * FROM error_events WHERE error_id = ?",
                (error_id,),
            ).fetchone()
            if existing is None:
                self._conn.execute("COMMIT")
                return None
            new_status = "muted" if muted is True else (status if status is not None else str(existing["status"]))
            resolved_at = now if new_status == "resolved" else (None if status is not None else existing["resolved_at"])
            new_resolved_by = resolved_by if new_status == "resolved" else (None if status is not None else existing["resolved_by"])
            retest_str = last_retest_result
            if retest_str is None and retest_entry is not None:
                retest_str = f"{retest_entry.get('status', '')}: {retest_entry.get('detail', '')}"[:240]
            retest_at = now if retest_str is not None else existing["last_retest_at"]
            retest_res = retest_str if retest_str is not None else existing["last_retest_result"]
            self._conn.execute(
                """
                UPDATE error_events
                SET status = ?,
                    resolved_at = ?,
                    resolved_by = ?,
                    last_retest_at = ?,
                    last_retest_result = ?
                WHERE error_id = ?
                """,
                (new_status, resolved_at, new_resolved_by, retest_at, retest_res, error_id),
            )
            row = self._conn.execute(
                "SELECT * FROM error_events WHERE error_id = ?",
                (error_id,),
            ).fetchone()
            self._conn.execute("COMMIT")
            return self._row_to_error_event(row) if row is not None else None
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    # ------------------------------------------------------------------
    # Admin Audit Log, Settings, Known Chats, Diagnostics & Stats (v2)
    # ------------------------------------------------------------------

    def record_admin_action(
        self,
        *,
        actor_id: str,
        action: str,
        target_type: str,
        target_id: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO admin_audit_log (actor_id, action, target_type, target_id, details_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    actor_id,
                    action,
                    target_type,
                    target_id,
                    json.dumps(details or {}, separators=(",", ":")),
                    _utc_iso(),
                ),
            )
            self._conn.execute("COMMIT")
        except Exception as exc:
            self._conn.execute("ROLLBACK")
            raise PersistenceError(f"Failed recording audit action: {exc}") from exc

    def list_admin_audit_log(self, *, limit: int = 20) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM admin_audit_log ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [
            {
                "id": int(r["id"]),
                "actor_id": str(r["actor_id"]),
                "action": str(r["action"]),
                "target_type": str(r["target_type"]),
                "target_id": str(r["target_id"]),
                "details": json.loads(r["details_json"]),
                "created_at": str(r["created_at"]),
            }
            for r in rows
        ]

    def get_setting(self, key: str, default: str = "") -> str:
        row = self._conn.execute(
            "SELECT value FROM bot_settings WHERE key = ?", (key,)
        ).fetchone()
        return str(row["value"]) if row is not None else default

    def set_setting(self, key: str, value: str) -> None:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO bot_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (key, value, _utc_iso()),
            )
            self._conn.execute("COMMIT")
        except Exception as exc:
            self._conn.execute("ROLLBACK")
            raise PersistenceError(f"Failed updating setting {key}: {exc}") from exc

    def upsert_known_chat(
        self, chat_id: str, chat_type: str, title: str | None = None
    ) -> None:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO known_chats (chat_id, chat_type, title, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    chat_type = excluded.chat_type,
                    title = COALESCE(excluded.title, known_chats.title),
                    updated_at = excluded.updated_at
                """,
                (chat_id, chat_type, title, _utc_iso()),
            )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")

    def list_known_chats(self, *, chat_type: str | None = None) -> list[str]:
        if chat_type is None:
            rows = self._conn.execute("SELECT chat_id FROM known_chats").fetchall()
        else:
            rows = self._conn.execute(
                "SELECT chat_id FROM known_chats WHERE chat_type = ?", (chat_type,)
            ).fetchall()
        return [str(r["chat_id"]) for r in rows]

    def integrity_check(self) -> tuple[bool, str]:
        try:
            row = self._conn.execute("PRAGMA integrity_check").fetchone()
            msg = str(row[0]) if row else "unknown"
            return msg.lower() == "ok", msg
        except Exception as exc:
            return False, type(exc).__name__

    def get_stats_snapshot(self) -> dict[str, int]:
        def _count(sql: str, params: tuple[Any, ...] = ()) -> int:
            row = self._conn.execute(sql, params).fetchone()
            return int(row[0]) if row else 0

        return {
            "total_users": _count("SELECT COUNT(*) FROM player_profiles"),
            "private_chats": _count(
                "SELECT COUNT(*) FROM known_chats WHERE chat_type = 'private'"
            ),
            "group_chats": _count(
                "SELECT COUNT(*) FROM known_chats WHERE chat_type != 'private'"
            ),
            "active_matches": _count(
                "SELECT COUNT(*) FROM matches WHERE status = ?",
                (MatchLifecycleStatus.DRAFTING.value,),
            ),
            "completed_matches": _count(
                "SELECT COUNT(*) FROM match_history WHERE status = ?",
                (MatchLifecycleStatus.COMPLETED.value,),
            ),
            "total_history": _count("SELECT COUNT(*) FROM match_history"),
            "open_challenges": _count(
                "SELECT COUNT(*) FROM challenges WHERE status = ?",
                (ChallengeStatus.OPEN.value,),
            ),
        }

    # ------------------------------------------------------------------
    # Roles & Staff Persistence
    # ------------------------------------------------------------------

    def list_admin_roles(self, *, include_archived: bool = False) -> list[Any]:
        from app.telegram.permissions import RoleRecord

        if include_archived:
            rows = self._conn.execute(
                "SELECT * FROM admin_roles ORDER BY is_archived ASC, name COLLATE NOCASE ASC"
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM admin_roles WHERE is_archived = 0 ORDER BY name COLLATE NOCASE ASC"
            ).fetchall()
        return [
            RoleRecord(
                role_id=str(r["role_id"]),
                name=str(r["name"]),
                emoji=str(r["emoji"]),
                description=str(r["description"]),
                permissions=tuple(json.loads(r["permissions_json"])),
                universe_scope=str(r["universe_scope"]),
                allowed_universes=tuple(json.loads(r["allowed_universes_json"])),
                is_archived=bool(r["is_archived"]),
                is_system=bool(r["is_system"]),
                created_at=str(r["created_at"]),
                updated_at=str(r["updated_at"]),
            )
            for r in rows
        ]

    def get_admin_role(self, role_id: str) -> Any | None:
        from app.telegram.permissions import RoleRecord

        row = self._conn.execute(
            "SELECT * FROM admin_roles WHERE role_id = ?", (role_id,)
        ).fetchone()
        if row is None:
            return None
        return RoleRecord(
            role_id=str(row["role_id"]),
            name=str(row["name"]),
            emoji=str(row["emoji"]),
            description=str(row["description"]),
            permissions=tuple(json.loads(row["permissions_json"])),
            universe_scope=str(row["universe_scope"]),
            allowed_universes=tuple(json.loads(row["allowed_universes_json"])),
            is_archived=bool(row["is_archived"]),
            is_system=bool(row["is_system"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def save_admin_role(self, role: Any) -> None:
        now = _utc_iso()
        created = role.created_at or now
        updated = role.updated_at or now
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO admin_roles (
                    role_id, name, emoji, description, permissions_json,
                    universe_scope, allowed_universes_json, is_archived,
                    is_system, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(role_id) DO UPDATE SET
                    name = excluded.name,
                    emoji = excluded.emoji,
                    description = excluded.description,
                    permissions_json = excluded.permissions_json,
                    universe_scope = excluded.universe_scope,
                    allowed_universes_json = excluded.allowed_universes_json,
                    is_archived = excluded.is_archived,
                    is_system = excluded.is_system,
                    updated_at = excluded.updated_at
                """,
                (
                    role.role_id,
                    role.name,
                    role.emoji,
                    role.description,
                    json.dumps(list(role.permissions), separators=(",", ":")),
                    role.universe_scope,
                    json.dumps(list(role.allowed_universes), separators=(",", ":")),
                    1 if role.is_archived else 0,
                    1 if role.is_system else 0,
                    created,
                    updated,
                ),
            )
            self._conn.execute("COMMIT")
        except Exception as exc:
            self._conn.execute("ROLLBACK")
            raise PersistenceError(f"Failed saving admin role {role.role_id}: {exc}") from exc

    def list_admin_staff(self, *, include_removed: bool = False) -> list[Any]:
        from app.telegram.permissions import StaffRecord

        if include_removed:
            rows = self._conn.execute(
                "SELECT * FROM admin_staff ORDER BY display_name COLLATE NOCASE ASC"
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM admin_staff WHERE status != 'removed' ORDER BY display_name COLLATE NOCASE ASC"
            ).fetchall()
        return [
            StaffRecord(
                user_id=int(r["user_id"]),
                display_name=str(r["display_name"]),
                username=str(r["username"]) if r["username"] is not None else None,
                role_id=str(r["role_id"]),
                status=str(r["status"]),
                expires_at=str(r["expires_at"]) if r["expires_at"] is not None else None,
                added_by=int(r["added_by"]) if str(r["added_by"]).isdigit() else 0,
                created_at=str(r["created_at"]),
                updated_at=str(r["updated_at"]),
            )
            for r in rows
        ]

    def get_admin_staff(self, user_id: int | str) -> Any | None:
        from app.telegram.permissions import StaffRecord

        row = self._conn.execute(
            "SELECT * FROM admin_staff WHERE user_id = ?", (str(user_id),)
        ).fetchone()
        if row is None:
            return None
        return StaffRecord(
            user_id=int(row["user_id"]),
            display_name=str(row["display_name"]),
            username=str(row["username"]) if row["username"] is not None else None,
            role_id=str(row["role_id"]),
            status=str(row["status"]),
            expires_at=str(row["expires_at"]) if row["expires_at"] is not None else None,
            added_by=int(row["added_by"]) if str(row["added_by"]).isdigit() else 0,
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def save_admin_staff(self, staff: Any) -> None:
        now = _utc_iso()
        created = staff.created_at or now
        updated = staff.updated_at or now
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO admin_staff (
                    user_id, display_name, username, role_id, status,
                    expires_at, added_by, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    display_name = excluded.display_name,
                    username = excluded.username,
                    role_id = excluded.role_id,
                    status = excluded.status,
                    expires_at = excluded.expires_at,
                    updated_at = excluded.updated_at
                """,
                (
                    str(staff.user_id),
                    staff.display_name,
                    staff.username,
                    staff.role_id,
                    staff.status,
                    staff.expires_at,
                    str(staff.added_by),
                    created,
                    updated,
                ),
            )
            self._conn.execute("COMMIT")
        except Exception as exc:
            self._conn.execute("ROLLBACK")
            raise PersistenceError(f"Failed saving admin staff {staff.user_id}: {exc}") from exc

    def list_known_users(self, *, limit: int = 30, search: str = "") -> list[dict[str, Any]]:
        q = search.strip().lower()
        if q:
            like = f"%{q}%"
            rows = self._conn.execute(
                """
                SELECT player_id, display_name, username
                FROM player_profiles
                WHERE LOWER(display_name) LIKE ? OR LOWER(COALESCE(username, '')) LIKE ? OR player_id LIKE ?
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (like, like, like, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT player_id, display_name, username
                FROM player_profiles
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [
            {
                "user_id": str(r["player_id"]),
                "display_name": str(r["display_name"]),
                "username": str(r["username"]) if r["username"] is not None else None,
            }
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Character Management 2.0 Persistence
    # ------------------------------------------------------------------

    def get_character_description_state(self, character_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM character_descriptions WHERE character_id = ?",
            (character_id,),
        ).fetchone()
        if row is None:
            return None
        return {
            "character_id": str(row["character_id"]),
            "draft_text": str(row["draft_text"]),
            "published_text": str(row["published_text"]),
            "approved": bool(row["approved"]),
            "updated_by": str(row["updated_by"]),
            "updated_at": str(row["updated_at"]),
            "published_at": str(row["published_at"]) if row["published_at"] is not None else None,
        }

    def list_character_description_states(self) -> list[dict[str, Any]]:
        rows = self._conn.execute("SELECT * FROM character_descriptions").fetchall()
        return [
            {
                "character_id": str(r["character_id"]),
                "draft_text": str(r["draft_text"]),
                "published_text": str(r["published_text"]),
                "approved": bool(r["approved"]),
                "updated_by": str(r["updated_by"]),
                "updated_at": str(r["updated_at"]),
                "published_at": str(r["published_at"]) if r["published_at"] is not None else None,
            }
            for r in rows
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
        now = _utc_iso()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO character_descriptions (
                    character_id, draft_text, published_text, approved,
                    updated_by, updated_at, published_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(character_id) DO UPDATE SET
                    draft_text = excluded.draft_text,
                    published_text = excluded.published_text,
                    approved = excluded.approved,
                    updated_by = excluded.updated_by,
                    updated_at = excluded.updated_at,
                    published_at = COALESCE(excluded.published_at, character_descriptions.published_at)
                """,
                (
                    character_id,
                    draft_text,
                    published_text,
                    1 if approved else 0,
                    str(updated_by),
                    now,
                    published_at,
                ),
            )
            self._conn.execute("COMMIT")
        except Exception as exc:
            self._conn.execute("ROLLBACK")
            raise PersistenceError(f"Failed saving character description {character_id}: {exc}") from exc

    def record_character_revision(
        self,
        character_id: str,
        *,
        revision_kind: str,
        payload: dict[str, Any],
        actor_id: str,
    ) -> str:
        now = _utc_iso()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            cur = self._conn.execute(
                """
                INSERT INTO character_revisions (character_id, revision_kind, payload_json, actor_id, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    character_id,
                    revision_kind,
                    json.dumps(payload, separators=(",", ":"), default=str),
                    str(actor_id),
                    now,
                ),
            )
            self._conn.execute("COMMIT")
            return str(cur.lastrowid)
        except Exception as exc:
            self._conn.execute("ROLLBACK")
            raise PersistenceError(f"Failed recording character revision: {exc}") from exc

    def list_character_revisions(
        self,
        character_id: str,
        *,
        revision_kind: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        if revision_kind is None:
            rows = self._conn.execute(
                "SELECT * FROM character_revisions WHERE character_id = ? ORDER BY id DESC LIMIT ?",
                (character_id, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM character_revisions WHERE character_id = ? AND revision_kind = ? ORDER BY id DESC LIMIT ?",
                (character_id, revision_kind, limit),
            ).fetchall()
        return [
            {
                "revision_id": str(r["id"]),
                "character_id": str(r["character_id"]),
                "revision_kind": str(r["revision_kind"]),
                "payload": json.loads(r["payload_json"]),
                "actor_id": str(r["actor_id"]),
                "created_at": str(r["created_at"]),
            }
            for r in rows
        ]

    def get_character_revision(self, revision_id: str | int) -> dict[str, Any] | None:
        try:
            rid = int(revision_id)
        except (TypeError, ValueError):
            return None
        row = self._conn.execute(
            "SELECT * FROM character_revisions WHERE id = ?", (rid,)
        ).fetchone()
        if row is None:
            return None
        return {
            "revision_id": str(row["id"]),
            "character_id": str(row["character_id"]),
            "revision_kind": str(row["revision_kind"]),
            "payload": json.loads(row["payload_json"]),
            "actor_id": str(row["actor_id"]),
            "created_at": str(row["created_at"]),
        }

    def get_character_wizard_draft(self, admin_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM character_wizard_drafts WHERE admin_id = ?", (str(admin_id),)
        ).fetchone()
        if row is None:
            return None
        return {
            "admin_id": str(row["admin_id"]),
            "universe_id": str(row["universe_id"]),
            "payload": json.loads(row["payload_json"]),
            "updated_at": str(row["updated_at"]),
        }

    def save_character_wizard_draft(
        self, admin_id: str, universe_id: str, payload: dict[str, Any]
    ) -> None:
        now = _utc_iso()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO character_wizard_drafts (admin_id, universe_id, payload_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(admin_id) DO UPDATE SET
                    universe_id = excluded.universe_id,
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (str(admin_id), universe_id, json.dumps(payload, separators=(",", ":"), default=str), now),
            )
            self._conn.execute("COMMIT")
        except Exception as exc:
            self._conn.execute("ROLLBACK")
            raise PersistenceError(f"Failed saving wizard draft: {exc}") from exc

    def clear_character_wizard_draft(self, admin_id: str) -> None:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                "DELETE FROM character_wizard_drafts WHERE admin_id = ?", (str(admin_id),)
            )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")

    def get_character_archive_state(self, character_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM character_archive_state WHERE character_id = ?", (character_id,)
        ).fetchone()
        if row is None:
            return None
        return {
            "character_id": str(row["character_id"]),
            "is_archived": bool(row["is_archived"]),
            "gameplay_enabled": bool(row["gameplay_enabled"]),
            "updated_by": str(row["updated_by"]),
            "updated_at": str(row["updated_at"]),
        }

    def set_character_archive_state(
        self,
        character_id: str,
        *,
        is_archived: bool,
        gameplay_enabled: bool = True,
        updated_by: str,
    ) -> None:
        now = _utc_iso()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO character_archive_state (
                    character_id, is_archived, gameplay_enabled, updated_by, updated_at
                )
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(character_id) DO UPDATE SET
                    is_archived = excluded.is_archived,
                    gameplay_enabled = excluded.gameplay_enabled,
                    updated_by = excluded.updated_by,
                    updated_at = excluded.updated_at
                """,
                (
                    character_id,
                    1 if is_archived else 0,
                    1 if gameplay_enabled else 0,
                    str(updated_by),
                    now,
                ),
            )
            self._conn.execute("COMMIT")
        except Exception as exc:
            self._conn.execute("ROLLBACK")
            raise PersistenceError(f"Failed saving archive state for {character_id}: {exc}") from exc

    def list_archived_character_ids(self) -> set[str]:
        rows = self._conn.execute(
            "SELECT character_id FROM character_archive_state WHERE is_archived = 1"
        ).fetchall()
        return {str(r["character_id"]) for r in rows}

    def list_disabled_gameplay_character_ids(self) -> set[str]:
        rows = self._conn.execute(
            "SELECT character_id FROM character_archive_state WHERE is_archived = 1 OR gameplay_enabled = 0"
        ).fetchall()
        return {str(r["character_id"]) for r in rows}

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
        now = _utc_iso()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO bulk_import_history (
                    import_id, universe_id, actor_id, summary_json, undo_payload_json, undone, created_at
                )
                VALUES (?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    import_id,
                    universe_id,
                    str(actor_id),
                    json.dumps(summary, separators=(",", ":"), default=str),
                    json.dumps(undo_payload, separators=(",", ":"), default=str),
                    now,
                ),
            )
            self._conn.execute("COMMIT")
        except Exception as exc:
            self._conn.execute("ROLLBACK")
            raise PersistenceError(f"Failed recording bulk import {import_id}: {exc}") from exc

    def list_bulk_imports(self, *, limit: int = 10) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM bulk_import_history ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [
            {
                "import_id": str(r["import_id"]),
                "universe_id": str(r["universe_id"]),
                "actor_id": str(r["actor_id"]),
                "summary": json.loads(r["summary_json"]),
                "undo_payload": json.loads(r["undo_payload_json"]),
                "undone": bool(r["undone"]),
                "created_at": str(r["created_at"]),
            }
            for r in rows
        ]

    def get_bulk_import(self, import_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM bulk_import_history WHERE import_id = ?", (import_id,)
        ).fetchone()
        if row is None:
            return None
        return {
            "import_id": str(row["import_id"]),
            "universe_id": str(row["universe_id"]),
            "actor_id": str(row["actor_id"]),
            "summary": json.loads(row["summary_json"]),
            "undo_payload": json.loads(row["undo_payload_json"]),
            "undone": bool(row["undone"]),
            "created_at": str(row["created_at"]),
        }

    def mark_bulk_import_undone(self, import_id: str) -> None:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                "UPDATE bulk_import_history SET undone = 1 WHERE import_id = ?", (import_id,)
            )
            self._conn.execute("COMMIT")
        except Exception as exc:
            self._conn.execute("ROLLBACK")
            raise PersistenceError(f"Failed marking bulk import {import_id} undone: {exc}") from exc

    # ------------------------------------------------------------------
    # Dynamic Universe Metadata
    # ------------------------------------------------------------------

    def get_universe_metadata(self, universe_id: str) -> dict[str, Any]:
        row = self._conn.execute(
            "SELECT * FROM universe_metadata WHERE universe_id = ?", (universe_id,)
        ).fetchone()
        if row is None:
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
            "universe_id": str(row["universe_id"]),
            "aliases": list(json.loads(row["aliases_json"])),
            "emoji": str(row["emoji"]),
            "artwork_url": str(row["artwork_url"]),
            "canon_guidelines": str(row["canon_guidelines"]),
            "ranked_enabled": bool(row["ranked_enabled"]),
            "friendly_enabled": bool(row["friendly_enabled"]),
            "is_archived": bool(row["is_archived"]),
            "updated_at": str(row["updated_at"]),
        }

    def save_universe_metadata(self, universe_id: str, **updates: Any) -> dict[str, Any]:
        cur = self.get_universe_metadata(universe_id)
        cur.update(updates)
        now = _utc_iso()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO universe_metadata (
                    universe_id, aliases_json, emoji, artwork_url, canon_guidelines,
                    ranked_enabled, friendly_enabled, is_archived, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(universe_id) DO UPDATE SET
                    aliases_json = excluded.aliases_json,
                    emoji = excluded.emoji,
                    artwork_url = excluded.artwork_url,
                    canon_guidelines = excluded.canon_guidelines,
                    ranked_enabled = excluded.ranked_enabled,
                    friendly_enabled = excluded.friendly_enabled,
                    is_archived = excluded.is_archived,
                    updated_at = excluded.updated_at
                """,
                (
                    universe_id,
                    json.dumps(list(cur.get("aliases", [])), separators=(",", ":")),
                    str(cur.get("emoji") or "🌌"),
                    str(cur.get("artwork_url") or ""),
                    str(cur.get("canon_guidelines") or ""),
                    1 if cur.get("ranked_enabled", True) else 0,
                    1 if cur.get("friendly_enabled", True) else 0,
                    1 if cur.get("is_archived", False) else 0,
                    now,
                ),
            )
            self._conn.execute("COMMIT")
            return self.get_universe_metadata(universe_id)
        except Exception as exc:
            self._conn.execute("ROLLBACK")
            raise PersistenceError(f"Failed saving universe metadata {universe_id}: {exc}") from exc

    # ------------------------------------------------------------------
    # Community: User Moderation, Groups, Support & Broadcasts
    # ------------------------------------------------------------------

    def get_user_moderation(self, user_id: str | int) -> dict[str, Any]:
        row = self._conn.execute(
            "SELECT * FROM user_moderation WHERE user_id = ?", (str(user_id),)
        ).fetchone()
        if row is None:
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
            "user_id": str(row["user_id"]),
            "warnings": list(json.loads(row["warnings_json"])),
            "restriction_type": str(row["restriction_type"]),
            "restricted_until": str(row["restricted_until"]) if row["restricted_until"] is not None else None,
            "reason": str(row["reason"]),
            "staff_note": str(row["staff_note"]),
            "updated_by": str(row["updated_by"]),
            "updated_at": str(row["updated_at"]),
        }

    def save_user_moderation(self, user_id: str | int, **updates: Any) -> dict[str, Any]:
        cur = self.get_user_moderation(user_id)
        cur.update(updates)
        now = _utc_iso()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO user_moderation (
                    user_id, warnings_json, restriction_type, restricted_until,
                    reason, staff_note, updated_by, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    warnings_json = excluded.warnings_json,
                    restriction_type = excluded.restriction_type,
                    restricted_until = excluded.restricted_until,
                    reason = excluded.reason,
                    staff_note = excluded.staff_note,
                    updated_by = excluded.updated_by,
                    updated_at = excluded.updated_at
                """,
                (
                    str(user_id),
                    json.dumps(list(cur.get("warnings", [])), separators=(",", ":")),
                    str(cur.get("restriction_type") or "none"),
                    cur.get("restricted_until"),
                    str(cur.get("reason") or ""),
                    str(cur.get("staff_note") or ""),
                    str(cur.get("updated_by") or ""),
                    now,
                ),
            )
            self._conn.execute("COMMIT")
            return self.get_user_moderation(user_id)
        except Exception as exc:
            self._conn.execute("ROLLBACK")
            raise PersistenceError(f"Failed saving moderation for {user_id}: {exc}") from exc

    def list_known_groups(self, *, limit: int = 30, search: str = "") -> list[dict[str, Any]]:
        q = search.strip().lower()
        if q:
            like = f"%{q}%"
            rows = self._conn.execute(
                """
                SELECT chat_id, chat_type, title, updated_at
                FROM known_chats
                WHERE chat_type != 'private'
                  AND (LOWER(COALESCE(title, '')) LIKE ? OR LOWER(chat_id) LIKE ?)
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (like, like, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT chat_id, chat_type, title, updated_at FROM known_chats WHERE chat_type != 'private' ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            {
                "chat_id": str(r["chat_id"]),
                "chat_type": str(r["chat_type"]),
                "title": str(r["title"] or r["chat_id"]),
                "updated_at": str(r["updated_at"]),
            }
            for r in rows
        ]

    def get_group_settings(self, chat_id: str | int) -> dict[str, Any]:
        row = self._conn.execute(
            "SELECT * FROM group_settings WHERE chat_id = ?", (str(chat_id),)
        ).fetchone()
        if row is None:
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
            "chat_id": str(row["chat_id"]),
            "ranked_enabled": bool(row["ranked_enabled"]),
            "friendly_enabled": bool(row["friendly_enabled"]),
            "allowed_universes": list(json.loads(row["allowed_universes_json"])),
            "is_restricted": bool(row["is_restricted"]),
            "updated_by": str(row["updated_by"]),
            "updated_at": str(row["updated_at"]),
        }

    def save_group_settings(self, chat_id: str | int, **updates: Any) -> dict[str, Any]:
        cur = self.get_group_settings(chat_id)
        cur.update(updates)
        now = _utc_iso()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO group_settings (
                    chat_id, ranked_enabled, friendly_enabled, allowed_universes_json,
                    is_restricted, updated_by, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    ranked_enabled = excluded.ranked_enabled,
                    friendly_enabled = excluded.friendly_enabled,
                    allowed_universes_json = excluded.allowed_universes_json,
                    is_restricted = excluded.is_restricted,
                    updated_by = excluded.updated_by,
                    updated_at = excluded.updated_at
                """,
                (
                    str(chat_id),
                    1 if cur.get("ranked_enabled", True) else 0,
                    1 if cur.get("friendly_enabled", True) else 0,
                    json.dumps(list(cur.get("allowed_universes", [])), separators=(",", ":")),
                    1 if cur.get("is_restricted", False) else 0,
                    str(cur.get("updated_by") or ""),
                    now,
                ),
            )
            self._conn.execute("COMMIT")
            return self.get_group_settings(chat_id)
        except Exception as exc:
            self._conn.execute("ROLLBACK")
            raise PersistenceError(f"Failed saving group settings {chat_id}: {exc}") from exc

    def save_support_ticket(self, ticket: dict[str, Any]) -> None:
        now = _utc_iso()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO support_tickets (
                    ticket_id, user_id, category, priority, status, subject,
                    messages_json, staff_notes_json, assigned_to, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(ticket_id) DO UPDATE SET
                    priority = excluded.priority,
                    status = excluded.status,
                    messages_json = excluded.messages_json,
                    staff_notes_json = excluded.staff_notes_json,
                    assigned_to = excluded.assigned_to,
                    updated_at = excluded.updated_at
                """,
                (
                    str(ticket["ticket_id"]),
                    str(ticket["user_id"]),
                    str(ticket.get("category", "general")),
                    str(ticket.get("priority", "normal")),
                    str(ticket.get("status", "open")),
                    str(ticket.get("subject", "")),
                    json.dumps(list(ticket.get("messages", [])), separators=(",", ":")),
                    json.dumps(list(ticket.get("staff_notes", [])), separators=(",", ":")),
                    ticket.get("assigned_to"),
                    str(ticket.get("created_at") or now),
                    now,
                ),
            )
            self._conn.execute("COMMIT")
        except Exception as exc:
            self._conn.execute("ROLLBACK")
            raise PersistenceError(f"Failed saving support ticket: {exc}") from exc

    def get_support_ticket(self, ticket_id: str) -> dict[str, Any] | None:
        r = self._conn.execute(
            "SELECT * FROM support_tickets WHERE ticket_id = ?", (ticket_id,)
        ).fetchone()
        if r is None:
            return None
        return {
            "ticket_id": str(r["ticket_id"]),
            "user_id": str(r["user_id"]),
            "category": str(r["category"]),
            "priority": str(r["priority"]),
            "status": str(r["status"]),
            "subject": str(r["subject"]),
            "messages": list(json.loads(r["messages_json"])),
            "staff_notes": list(json.loads(r["staff_notes_json"])),
            "assigned_to": str(r["assigned_to"]) if r["assigned_to"] is not None else None,
            "created_at": str(r["created_at"]),
            "updated_at": str(r["updated_at"]),
        }

    def list_support_tickets(
        self, *, user_id: str | None = None, status: str | None = None, limit: int = 30
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if user_id is not None:
            clauses.append("user_id = ?")
            params.append(str(user_id))
        if status is not None and status != "all":
            clauses.append("status = ?")
            params.append(status)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(limit)
        rows = self._conn.execute(
            f"SELECT * FROM support_tickets {where} ORDER BY updated_at DESC LIMIT ?",
            tuple(params),
        ).fetchall()
        return [
            {
                "ticket_id": str(r["ticket_id"]),
                "user_id": str(r["user_id"]),
                "category": str(r["category"]),
                "priority": str(r["priority"]),
                "status": str(r["status"]),
                "subject": str(r["subject"]),
                "messages": list(json.loads(r["messages_json"])),
                "staff_notes": list(json.loads(r["staff_notes_json"])),
                "assigned_to": str(r["assigned_to"]) if r["assigned_to"] is not None else None,
                "created_at": str(r["created_at"]),
                "updated_at": str(r["updated_at"]),
            }
            for r in rows
        ]

    def record_broadcast_history(self, record: dict[str, Any]) -> None:
        now = _utc_iso()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO broadcast_history (
                    broadcast_id, actor_id, audience, text, status, sent_count, failed_count, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(record["broadcast_id"]),
                    str(record["actor_id"]),
                    str(record.get("audience", "all")),
                    str(record.get("text", "")),
                    str(record.get("status", "completed")),
                    int(record.get("sent_count", 0)),
                    int(record.get("failed_count", 0)),
                    str(record.get("created_at") or now),
                ),
            )
            self._conn.execute("COMMIT")
        except Exception as exc:
            self._conn.execute("ROLLBACK")
            raise PersistenceError(f"Failed recording broadcast history: {exc}") from exc

    def list_broadcast_history(self, *, limit: int = 10) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM broadcast_history ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Owner-Controlled Admin Group Allowlist
    # ------------------------------------------------------------------

    def is_admin_group_allowed(self, chat_id: str | int) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM admin_allowed_groups WHERE chat_id = ?",
            (str(chat_id),),
        ).fetchone()
        return row is not None

    def get_admin_allowed_group(self, chat_id: str | int) -> dict[str, str] | None:
        row = self._conn.execute(
            """
            SELECT a.chat_id,
                   COALESCE(NULLIF(a.title, ''), k.title, '') AS title,
                   a.added_by, a.created_at, a.updated_at
            FROM admin_allowed_groups a
            LEFT JOIN known_chats k ON k.chat_id = a.chat_id
            WHERE a.chat_id = ?
            """,
            (str(chat_id),),
        ).fetchone()
        return dict(row) if row is not None else None

    def list_admin_allowed_groups(self) -> list[dict[str, str]]:
        rows = self._conn.execute(
            """
            SELECT a.chat_id,
                   COALESCE(NULLIF(a.title, ''), k.title, '') AS title,
                   a.added_by, a.created_at, a.updated_at
            FROM admin_allowed_groups a
            LEFT JOIN known_chats k ON k.chat_id = a.chat_id
            ORDER BY a.created_at ASC, a.chat_id ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]

    def allow_admin_group(
        self, chat_id: str | int, *, title: str = "", added_by: str
    ) -> bool:
        """Add chat_id to the admin allowlist. Returns True if newly added, False if already allowed."""
        cid = str(chat_id)
        now = _utc_iso()
        clean_title = str(title or "").strip()[:120]
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            existing = self._conn.execute(
                "SELECT title FROM admin_allowed_groups WHERE chat_id = ?",
                (cid,),
            ).fetchone()
            if existing is not None:
                if clean_title and clean_title != str(existing["title"] or ""):
                    self._conn.execute(
                        "UPDATE admin_allowed_groups SET title = ?, updated_at = ? WHERE chat_id = ?",
                        (clean_title, now, cid),
                    )
                self._conn.execute("COMMIT")
                return False
            self._conn.execute(
                """
                INSERT INTO admin_allowed_groups (chat_id, title, added_by, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (cid, clean_title, str(added_by), now, now),
            )
            self._conn.execute("COMMIT")
            return True
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def deny_admin_group(self, chat_id: str | int) -> bool:
        """Remove chat_id from the admin allowlist. Returns True if removed, False if not present."""
        cid = str(chat_id)
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            cur = self._conn.execute(
                "DELETE FROM admin_allowed_groups WHERE chat_id = ?",
                (cid,),
            )
            self._conn.execute("COMMIT")
            return cur.rowcount > 0
        except Exception:
            self._conn.execute("ROLLBACK")
            raise
