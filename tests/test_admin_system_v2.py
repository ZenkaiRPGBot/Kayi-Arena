"""Tests for Stage 7: System Administration (Diagnostics, Backups, Config, Audit, Restart)."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.telegram.handlers.admin import handle_admin_callback, handle_admin_input
from app.telegram.permissions import RoleRecord, StaffRecord
from tests.test_admin_foundation_2 import _make_chat, _make_msg, _make_query, _make_user, _setup_env


@pytest.mark.asyncio
async def test_system_diagnostics_backups_config_audit_restart_and_rbac(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    db, store, bot, coord = _setup_env(tmp_path, admin_ids=())
    owner = _make_user(1001, "Owner")
    priv = _make_chat(1001, "private")

    # 1. Diagnostics & Operation Center
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:diag"), coord)
    assert "Diagnostics &amp; Operation Center" in bot.edited_messages[-1]["text"]

    # 2. Backup & Owner-only Restore validation
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:sys:mkbak"), coord)
    assert "Backup created" in bot.callback_answers[-1]["text"]
    bak_files = list((tmp_path / "backups").glob("kayi_arena_state_*.sqlite3"))
    assert len(bak_files) == 1

    await handle_admin_callback(_make_query(bot, owner, priv, f"adm:sys:rest:{bak_files[0].name}"), coord)
    assert "pre-restore backup" in bot.callback_answers[-1]["text"]
    assert coord.is_maintenance_mode() is True

    # 3. Configuration (no secrets exposed)
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:sys:cfg"), coord)
    cfg_txt = bot.edited_messages[-1]["text"]
    assert "System Configuration" in cfg_txt
    assert "TESTTOKEN" not in cfg_txt

    await handle_admin_callback(_make_query(bot, owner, priv, "adm:sys:set:maintenance_notice"), coord)
    await handle_admin_input(_make_msg(owner, priv, "Scheduled upgrade in progress."), coord)
    assert store.get_setting("maintenance_notice") == "Scheduled upgrade in progress."

    # 4. Audit Logs (IST timestamps + filter)
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:sys:audit"), coord)
    audit_txt = bot.edited_messages[-1]["text"]
    assert "IST" in audit_txt
    assert "database_backup" in audit_txt

    # 5. Restart Center
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:sys:restart"), coord)
    assert "Restart &amp; Release Center" in bot.edited_messages[-1]["text"]

    # 6. RBAC: non-owner cannot restore backups or access settings/audit without perms
    store.save_admin_role(
        RoleRecord(
            role_id="diag_only",
            name="Diag Only",
            emoji="🩺",
            description="Diagnostics only",
            permissions=("overview.view", "overview.diagnostics.view", "system.backup.export"),
            universe_scope="all",
        )
    )
    store.save_admin_staff(
        StaffRecord(user_id=9595, display_name="Diag", username="diag", role_id="diag_only", status="active")
    )
    du = _make_user(9595, "Diag")
    dp = _make_chat(9595, "private")
    await handle_admin_callback(_make_query(bot, du, dp, f"adm:sys:rest:{bak_files[0].name}"), coord)
    assert "protected owner" in bot.callback_answers[-1]["text"]
    await handle_admin_callback(_make_query(bot, du, dp, "adm:sys:audit"), coord)
    assert "Permission denied" in bot.callback_answers[-1]["text"]
    await handle_admin_callback(_make_query(bot, du, dp, "adm:sys:cfg"), coord)
    assert "Permission denied" in bot.callback_answers[-1]["text"]

    await coord.shutdown()
    store.close()
    db.close()
