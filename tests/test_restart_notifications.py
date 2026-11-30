"""Regression tests for Intelligent Restart Notifications."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from app.persistence.models import StartupRecoveryReport
from app.telegram.constants import SECTION_SEPARATOR
from app.telegram.restart_notify import IST, RestartNotifier


class _MockBot:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[dict[str, object]] = []

    async def send_message(self, *, chat_id: int, text: str, parse_mode: object = None) -> None:
        if self.fail:
            raise RuntimeError("Telegram unavailable")
        self.sent.append({"chat_id": chat_id, "text": text, "parse_mode": parse_mode})


def _write_manifest(path: Path, releases: list[dict[str, object]]) -> None:
    path.write_text(json.dumps({"schema_version": 1, "releases": releases}, indent=2), encoding="utf-8")


@pytest.mark.asyncio
async def test_restart_notification_format_and_first_startup(tmp_path: Path) -> None:
    manifest = tmp_path / "release_notes.json"
    _write_manifest(
        manifest,
        [
            {
                "release_id": "2026.11.29-sg3-archive2",
                "date": "2026-11-29",
                "build": "fecfc86",
                "commits": ["9681a8f", "fecfc86"],
                "title": "SG3 & Archive 2.0",
                "notes": [
                    "Strategic Gameplay 3.0",
                    "Character Archive 2.0",
                    "Intelligent character search",
                ],
            }
        ],
    )
    state_file = tmp_path / "restart_state.json"
    bot = _MockBot()
    fixed_clock = lambda: datetime(2026, 11, 30, 11, 30, tzinfo=IST)

    notifier = RestartNotifier(
        bot,  # type: ignore[arg-type]
        owner_id=101,
        log_channel_id=-100202,
        state_path=state_file,
        manifest_path=manifest,
        reason_path=tmp_path / "missing_reason.txt",
        commit_provider=lambda: "fecfc86abcdef",
        clock=fixed_clock,
        retry_delay=0.0,
    )
    assert await notifier.notify_once() is True
    assert [m["chat_id"] for m in bot.sent] == [101, -100202]
    text = str(bot.sent[0]["text"])
    assert "⚔️ <b>𝐊𝐀𝐘𝐈 𝐀𝐑𝐄𝐍𝐀</b> · 🟢 ʙᴏᴛ ʀᴇsᴛᴀʀᴛᴇᴅ" in text
    assert SECTION_SEPARATOR in text
    assert "✨ <b>ᴡʜᴀᴛ's ɴᴇᴡ</b>" in text
    assert "◆ Strategic Gameplay 3.0" in text
    assert "◆ Character Archive 2.0" in text
    assert "◆ Intelligent character search" in text
    assert "▸ <b>Status:</b> Operational · <b>Build:</b> <code>fecfc86</code>" in text
    assert "<i>30 ɴᴏᴠᴇᴍʙᴇʀ 2026 · 11:30 ᴀᴍ ɪsᴛ</i>" in text

    persisted = json.loads(state_file.read_text(encoding="utf-8"))
    assert persisted["last_announced_build"] == "fecfc86abcdef"
    assert persisted["last_announced_release_id"] == "2026.11.29-sg3-archive2"


@pytest.mark.asyncio
async def test_same_build_restart_and_per_process_dedup(tmp_path: Path) -> None:
    manifest = tmp_path / "release_notes.json"
    _write_manifest(
        manifest,
        [
            {
                "release_id": "r1",
                "date": "2026-11-30",
                "build": "aaaa111",
                "commits": [],
                "title": "R1",
                "notes": ["Old feature"],
            }
        ],
    )
    state_file = tmp_path / "restart_state.json"
    state_file.write_text(
        json.dumps({"last_announced_build": "aaaa111222", "last_announced_release_id": "r1"}),
        encoding="utf-8",
    )
    bot = _MockBot()
    notifier = RestartNotifier(
        bot,  # type: ignore[arg-type]
        owner_id=101,
        state_path=state_file,
        manifest_path=manifest,
        reason_path=tmp_path / "missing_reason.txt",
        commit_provider=lambda: "aaaa111222",
        retry_delay=0.0,
    )
    assert await notifier.notify_once() is True
    text = str(bot.sent[0]["text"])
    assert "◆ No new updates in this restart." in text
    assert "Old feature" not in text
    # Duplicate call in same process is suppressed
    assert await notifier.notify_once() is False
    assert len(bot.sent) == 1


@pytest.mark.asyncio
async def test_skipped_builds_aggregate_only_unannounced_releases(tmp_path: Path) -> None:
    manifest = tmp_path / "release_notes.json"
    _write_manifest(
        manifest,
        [
            {"release_id": "r1", "date": "2026-11-28", "build": "1111111", "commits": [], "title": "R1", "notes": ["Already announced"]},
            {"release_id": "r2", "date": "2026-11-29", "build": "2222222", "commits": [], "title": "R2", "notes": ["Skipped release A", "Shared fix"]},
            {"release_id": "r3", "date": "2026-11-30", "build": "3333333", "commits": [], "title": "R3", "notes": ["Shared fix", "Latest release B"]},
        ],
    )
    state_file = tmp_path / "restart_state.json"
    state_file.write_text(
        json.dumps({"last_announced_build": "1111111", "last_announced_release_id": "r1"}),
        encoding="utf-8",
    )
    bot = _MockBot()
    notifier = RestartNotifier(
        bot,  # type: ignore[arg-type]
        owner_id=101,
        state_path=state_file,
        manifest_path=manifest,
        reason_path=tmp_path / "missing_reason.txt",
        commit_provider=lambda: "3333333",
        retry_delay=0.0,
    )
    assert await notifier.notify_once() is True
    text = str(bot.sent[0]["text"])
    assert "Already announced" not in text
    assert "◆ Skipped release A" in text
    assert text.count("◆ Shared fix") == 1
    assert "◆ Latest release B" in text
    assert "<b>Build:</b> <code>3333333</code>" in text


@pytest.mark.asyncio
async def test_deployment_rollback_honest_reporting(tmp_path: Path) -> None:
    manifest = tmp_path / "release_notes.json"
    _write_manifest(
        manifest,
        [
            {"release_id": "r1", "date": "2026-11-28", "build": "1111111", "commits": [], "title": "R1", "notes": ["Old feature"]},
            {"release_id": "r2", "date": "2026-11-30", "build": "2222222", "commits": [], "title": "R2", "notes": ["Newer feature"]},
        ],
    )
    state_file = tmp_path / "restart_state.json"
    state_file.write_text(
        json.dumps({"last_announced_build": "2222222", "last_announced_release_id": "r2"}),
        encoding="utf-8",
    )
    bot = _MockBot()
    notifier = RestartNotifier(
        bot,  # type: ignore[arg-type]
        owner_id=101,
        state_path=state_file,
        manifest_path=manifest,
        reason_path=tmp_path / "missing_reason.txt",
        commit_provider=lambda: "1111111",
        retry_delay=0.0,
    )
    assert await notifier.notify_once() is True
    text = str(bot.sent[0]["text"])
    assert "◆ Deployment rolled back to build 1111111 (from 2222222)." in text
    assert "Newer feature" not in text


@pytest.mark.asyncio
async def test_missing_metadata_failed_delivery_and_degraded_recovery(tmp_path: Path) -> None:
    state_file = tmp_path / "restart_state.json"
    state_file.write_text(
        json.dumps({"last_announced_build": "1111111", "last_announced_release_id": "r1"}),
        encoding="utf-8",
    )
    reason_file = tmp_path / "restart_reason.txt"
    reason_file.write_text("Hotfix applied", encoding="utf-8")

    # Failed delivery preserves state_file and reason_file
    failing_bot = _MockBot(fail=True)
    n_fail = RestartNotifier(
        failing_bot,  # type: ignore[arg-type]
        owner_id=101,
        state_path=state_file,
        manifest_path=tmp_path / "missing_manifest.json",
        reason_path=reason_file,
        commit_provider=lambda: "9999999",
        max_attempts=1,
        retry_delay=0.0,
    )
    assert await n_fail.notify_once() is False
    assert json.loads(state_file.read_text(encoding="utf-8"))["last_announced_build"] == "1111111"
    assert reason_file.exists()

    # Missing manifest without reason_file + degraded recovery report
    reason_file.unlink()
    ok_bot = _MockBot()
    report = StartupRecoveryReport(recovery_errors=("corrupt match p1",))
    n_ok = RestartNotifier(
        ok_bot,  # type: ignore[arg-type]
        owner_id=101,
        state_path=state_file,
        manifest_path=tmp_path / "missing_manifest.json",
        reason_path=reason_file,
        commit_provider=lambda: "9999999",
        retry_delay=0.0,
    )
    assert await n_ok.notify_once(recovery_report=report) is True
    text = str(ok_bot.sent[0]["text"])
    assert "◆ Release metadata unavailable for this build." in text
    assert "🟡 ʙᴏᴛ ʀᴇsᴛᴀʀᴛᴇᴅ" in text
    assert "<b>Status:</b> Degraded" in text
    assert "<b>Status:</b> Operational" not in text
    assert "▸ <b>Recovery warnings: 1</b>" in text
    assert "p1" not in text
    assert json.loads(state_file.read_text(encoding="utf-8"))["last_announced_build"] == "9999999"


@pytest.mark.asyncio
async def test_oversized_skipped_notes_are_bounded_to_telegram_limit(tmp_path: Path) -> None:
    manifest = tmp_path / "release_notes.json"
    _write_manifest(
        manifest,
        [
            {"release_id": "r0", "date": "2026-11-29", "build": "0000000", "commits": [], "title": "R0", "notes": ["Init"]},
            {
                "release_id": "r1",
                "date": "2026-11-30",
                "build": "1111111",
                "commits": [],
                "title": "R1",
                "notes": [f"Feature {i:02d} " + ("x" * 95) for i in range(60)],
            },
        ],
    )
    state_file = tmp_path / "restart_state.json"
    state_file.write_text(
        json.dumps({"last_announced_build": "0000000", "last_announced_release_id": "r0"}),
        encoding="utf-8",
    )
    bot = _MockBot()
    notifier = RestartNotifier(
        bot,  # type: ignore[arg-type]
        owner_id=101,
        state_path=state_file,
        manifest_path=manifest,
        reason_path=tmp_path / "missing_reason.txt",
        commit_provider=lambda: "1111111",
        retry_delay=0.0,
    )
    assert await notifier.notify_once() is True
    text = str(bot.sent[0]["text"])
    assert len(text) <= 4096
    assert "more updates" in text
    assert "<b>Status:</b> Operational" in text
