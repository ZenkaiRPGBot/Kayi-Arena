"""Owner-only Roles & Permissions and Staff Management UI handlers."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from app.telegram.constants import STYLE_DANGER, STYLE_PRIMARY, STYLE_SUCCESS
from app.telegram.identity import esc_html as _esc_id, format_user_identity
from app.telegram.permissions import (
    ASSIGNABLE_PERMISSION_KEYS,
    CATEGORY_BY_ID,
    PERMISSION_CATEGORIES,
    PERMISSION_PRESETS,
    PERMISSION_REGISTRY,
    RoleRecord,
    StaffRecord,
    ensure_migrated_admins,
    sanitize_role_permissions,
    utc_now_iso,
)
from app.telegram.rich_messages import (
    RichButton,
    RichCollapsibleSection,
    RichDocument,
    RichExpandableQuote,
    RichParagraph,
    RichTable,
)
from app.telegram.safe_api import (
    answer_callback_safe,
    edit_rich_message_safe,
    send_message_safe,
    send_rich_message_safe,
)
from app.telegram.service import ArenaTelegramCoordinator
from app.telegram.texts import esc


def _back_to_admin_btn() -> RichButton:
    return RichButton("« Back to Admin", callback_data="adm:dash", style=STYLE_PRIMARY)


def _new_role_id() -> str:
    return f"r_{uuid.uuid4().hex[:8]}"


def _role_staff_count(coordinator: ArenaTelegramCoordinator, role_id: str) -> int:
    if coordinator.store is None:
        return 0
    return sum(
        1
        for s in coordinator.store.list_admin_staff(include_removed=False)
        if s.role_id == role_id
    )


def _render_roles_list(
    coordinator: ArenaTelegramCoordinator, *, show_archived: bool = False
) -> RichDocument:
    ensure_migrated_admins(coordinator.store, coordinator.config)
    roles = (
        coordinator.store.list_admin_roles(include_archived=show_archived)
        if coordinator.store
        else []
    )
    rows: list[tuple[str, str]] = []
    buttons: list[tuple[RichButton, ...]] = [
        (
            RichButton("+ New Role", callback_data="adm:rnew", style=STYLE_SUCCESS),
            RichButton(
                "Hide Archived" if show_archived else "Show Archived",
                callback_data=f"adm:roles:{0 if show_archived else 1}",
                style=STYLE_PRIMARY if show_archived else None,
            ),
        )
    ]
    for r in roles:
        cnt = len(r.permission_set())
        total = len(ASSIGNABLE_PERMISSION_KEYS)
        staff_cnt = _role_staff_count(coordinator, r.role_id)
        scope = "All" if r.universe_scope == "all" else f"{len(r.universe_set())} univ"
        tag = " [Archived]" if r.is_archived else ""
        rows.append((f"{r.emoji} {r.name}{tag}", f"{cnt}/{total} perms · {scope} · {staff_cnt} staff"))
        buttons.append(
            (RichButton(f"{r.emoji} {r.name}{tag}", callback_data=f"adm:rview:{r.role_id}"),)
        )

    blocks: list[Any] = []
    if rows:
        blocks.append(RichTable(headers=("Role", "Summary"), rows=tuple(rows)))
    else:
        blocks.append(RichParagraph("No roles configured yet. Create a blank role or start from a preset."))

    return RichDocument(
        title="🛡️ Roles & Permissions",
        subtitle="Custom roles default to all new permissions denied.",
        blocks=tuple(blocks),
        top_buttons=tuple(buttons),
        footer_buttons=((_back_to_admin_btn(),),),
    )


def _render_role_create_menu() -> RichDocument:
    rows: list[tuple[RichButton, ...]] = [
        (RichButton("Blank Role (All Denied)", callback_data="adm:rpreset:blank", style=STYLE_SUCCESS),),
    ]
    for pid, preset in PERMISSION_PRESETS.items():
        rows.append(
            (
                RichButton(
                    f"{preset.emoji} Preset: {preset.name}",
                    callback_data=f"adm:rpreset:{pid}",
                ),
            )
        )
    return RichDocument(
        title="➕ Create Role",
        subtitle="Choose a blank role or a permission preset.",
        blocks=(
            RichTable(
                headers=("Preset", "Description"),
                rows=tuple((f"{p.emoji} {p.name}", p.description) for p in PERMISSION_PRESETS.values()),
            ),
        ),
        top_buttons=tuple(rows),
        footer_buttons=((RichButton("« Back to Roles", callback_data="adm:roles", style=STYLE_PRIMARY),),),
    )


def _render_role_detail(
    coordinator: ArenaTelegramCoordinator,
    actor_id: str,
    role: RoleRecord,
) -> RichDocument:
    granted = role.permission_set()
    total_assignable = len(ASSIGNABLE_PERMISSION_KEYS)
    staff_cnt = _role_staff_count(coordinator, role.role_id)
    scope_txt = (
        "All universes"
        if role.universe_scope == "all"
        else f"Selected ({len(role.universe_set())})"
    )
    expanded = coordinator.get_expanded_role_categories(actor_id)

    info_table = RichTable(
        headers=("Field", "Value"),
        rows=(
            ("Name", f"{role.emoji} {role.name}"),
            ("Status", "Archived" if role.is_archived else "Active"),
            ("Scope", scope_txt),
            ("Permissions", f"{len(granted)}/{total_assignable} granted"),
            ("Assigned Staff", str(staff_cnt)),
        ),
    )

    granted_labels = [
        f"• {PERMISSION_REGISTRY[k].label} ({k})"
        for k in sorted(granted)
        if k in PERMISSION_REGISTRY
    ]
    preview_quote = RichExpandableQuote(
        "\n".join(granted_labels) if granted_labels else "No permissions granted yet.",
        label="Effective Permissions Preview",
    )

    blocks: list[Any] = [
        RichParagraph(role.description or "No description", bold_label="Description"),
        info_table,
        preview_quote,
    ]

    for cat in PERMISSION_CATEGORIES:
        # Owner-only category is displayed read-only / locked so escalation is impossible.
        if all(p.owner_only for p in cat.permissions):
            continue
        assignable_perms = [p for p in cat.permissions if not p.owner_only]
        cat_granted = sum(1 for p in assignable_perms if p.key in granted)
        is_exp = cat.category_id in expanded
        embedded: list[tuple[RichButton, ...]] = [
            (
                RichButton(
                    "Grant All",
                    callback_data=f"adm:rgrant:{role.role_id}:{cat.category_id}",
                    style=STYLE_SUCCESS,
                ),
                RichButton(
                    "Clear All",
                    callback_data=f"adm:rclear:{role.role_id}:{cat.category_id}",
                    style=STYLE_DANGER,
                ),
            )
        ]
        perm_rows: list[RichButton] = []
        for idx, perm in enumerate(cat.permissions):
            if perm.owner_only:
                continue
            is_on = perm.key in granted
            mark = "✅" if is_on else "⬜"
            perm_rows.append(
                RichButton(
                    f"{mark} {perm.label}",
                    callback_data=f"adm:rperm:{role.role_id}:{cat.category_id}:{idx}",
                    style=STYLE_SUCCESS if is_on else None,
                )
            )
            if len(perm_rows) == 2:
                embedded.append(tuple(perm_rows))
                perm_rows = []
        if perm_rows:
            embedded.append(tuple(perm_rows))

        blocks.append(
            RichCollapsibleSection(
                summary=f"{cat.emoji} {cat.label}",
                count_label=f"{cat_granted}/{len(assignable_perms)}",
                expanded=is_exp,
                toggle_callback=f"adm:rcat:{role.role_id}:{cat.category_id}",
                blocks=(
                    RichParagraph(
                        "Tap permissions below to toggle.",
                    ),
                ),
                embedded_buttons=tuple(embedded),
            )
        )

    arch_btn = (
        RichButton("Restore Role", callback_data=f"adm:runarch:{role.role_id}", style=STYLE_SUCCESS)
        if role.is_archived
        else RichButton("Archive Role", callback_data=f"adm:rarch:{role.role_id}", style=STYLE_DANGER)
    )
    actions_section = RichCollapsibleSection(
        summary="Role Actions & Preview",
        expanded=True,
        embedded_buttons=(
            (
                RichButton("✏️ Rename", callback_data=f"adm:rname:{role.role_id}"),
                RichButton("😀 Emoji", callback_data=f"adm:remoji:{role.role_id}"),
                RichButton("📝 Desc", callback_data=f"adm:rdesc:{role.role_id}"),
            ),
            (
                RichButton("🌐 Universes", callback_data=f"adm:runiv:{role.role_id}"),
                RichButton("📋 Duplicate", callback_data=f"adm:rdup:{role.role_id}"),
                arch_btn,
            ),
            (
                RichButton("👁️ Preview UI", callback_data=f"adm:rprev:{role.role_id}", style=STYLE_PRIMARY),
            ),
        ),
    )
    blocks.insert(2, actions_section)
    return RichDocument(
        title=f"{role.emoji} Role: {role.name}",
        blocks=tuple(blocks),
        footer_buttons=(
            (
                RichButton("« Back to Roles", callback_data="adm:roles", style=STYLE_PRIMARY),
                _back_to_admin_btn(),
            ),
        ),
    )


def _render_role_universes(
    coordinator: ArenaTelegramCoordinator, role: RoleRecord
) -> RichDocument:
    universes = coordinator.db.list_universes(active_only=False)
    allowed = role.universe_set()
    is_all = role.universe_scope == "all"
    buttons: list[tuple[RichButton, ...]] = [
        (
            RichButton(
                "All Universes ✅" if is_all else "All Universes",
                callback_data=f"adm:runivmode:{role.role_id}:all",
                style=STYLE_SUCCESS if is_all else None,
            ),
            RichButton(
                "Selected Only ✅" if not is_all else "Selected Only",
                callback_data=f"adm:runivmode:{role.role_id}:selected",
                style=STYLE_SUCCESS if not is_all else None,
            ),
        )
    ]
    if not is_all:
        for u in universes:
            on = u.universe_id in allowed
            buttons.append(
                (
                    RichButton(
                        f"{'✅' if on else '⬜'} {u.name}",
                        callback_data=f"adm:runivtog:{role.role_id}:{u.universe_id}",
                        style=STYLE_SUCCESS if on else None,
                    ),
                )
            )
    return RichDocument(
        title=f"🌐 Universe Access · {role.name}",
        subtitle="Restrict role to selected universes or grant all universes.",
        blocks=(
            RichParagraph(
                "All Universes" if is_all else f"Selected ({len(allowed)})",
                bold_label="Current Mode",
            ),
        ),
        top_buttons=tuple(buttons),
        footer_buttons=(
            (RichButton("« Back to Role", callback_data=f"adm:rview:{role.role_id}", style=STYLE_PRIMARY),),
        ),
    )


def _render_staff_list(coordinator: ArenaTelegramCoordinator) -> RichDocument:
    ensure_migrated_admins(coordinator.store, coordinator.config)
    staff_list = coordinator.store.list_admin_staff(include_removed=False) if coordinator.store else []
    roles_by_id = {
        r.role_id: r
        for r in (coordinator.store.list_admin_roles(include_archived=True) if coordinator.store else [])
    }
    rows: list[tuple[str, str]] = [
        (f"👑 Owner ({coordinator.config.owner_id})", "Protected Owner · Full Access")
    ]
    buttons: list[tuple[RichButton, ...]] = [
        (RichButton("+ Add Staff", callback_data="adm:sadd", style=STYLE_SUCCESS),)
    ]
    now = datetime.now(timezone.utc)
    for st in staff_list:
        role = roles_by_id.get(st.role_id)
        role_label = f"{role.emoji} {role.name}" if role else st.role_id
        state = st.status
        if state == "active" and st.is_expired(now=now):
            state = "expired"
        badge = "✅" if state == "active" else ("⏸️" if state == "suspended" else "⌛")
        ident = format_user_identity(
            st.user_id,
            coordinator=coordinator,
            historical_name=st.display_name,
            show_id=True,
        )
        rows.append((f"{badge} {ident}", f"{_esc_id(role_label)} · {_esc_id(state)}"))
        buttons.append(
            (RichButton(f"{badge} {st.display_name} ({st.user_id})", callback_data=f"adm:sview:{st.user_id}"),)
        )
    return RichDocument(
        title="👥 Staff Management",
        subtitle="One role per staff member. Protected Owner cannot be modified.",
        blocks=(RichTable(headers=("Member", "Role & Status"), rows=tuple(rows), raw_html=True),),
        top_buttons=tuple(buttons),
        footer_buttons=((_back_to_admin_btn(),),),
    )


def _render_staff_add_menu(coordinator: ArenaTelegramCoordinator, *, page: int = 0) -> RichDocument:
    known = coordinator.store.list_known_users(limit=30) if coordinator.store else []
    owner_id = str(coordinator.config.owner_id)
    known = [u for u in known if u["user_id"] != owner_id]
    per_page = 6
    total_pages = max(1, (len(known) + per_page - 1) // per_page)
    safe_page = max(0, min(page, total_pages - 1))
    chunk = known[safe_page * per_page : (safe_page + 1) * per_page]

    buttons: list[tuple[RichButton, ...]] = [
        (RichButton("🔢 Enter User ID", callback_data="adm:snewid", style=STYLE_PRIMARY),)
    ]
    for u in chunk:
        uname = f"@{u['username']}" if u.get("username") else u["user_id"]
        buttons.append(
            (RichButton(f"👤 {u['display_name']} ({uname})", callback_data=f"adm:spickuser:{u['user_id']}"),)
        )
    nav: list[RichButton] = []
    if safe_page > 0:
        nav.append(RichButton("« Prev", callback_data=f"adm:spick:{safe_page - 1}"))
    if safe_page + 1 < total_pages:
        nav.append(RichButton("Next »", callback_data=f"adm:spick:{safe_page + 1}"))
    if nav:
        buttons.append(tuple(nav))

    return RichDocument(
        title="➕ Add Staff Member",
        subtitle="Pick a known user or enter a Telegram user ID.",
        blocks=(
            RichParagraph(f"{len(known)} known user(s)", bold_label="Directory"),
        ),
        top_buttons=tuple(buttons),
        footer_buttons=(
            (RichButton("« Back to Staff", callback_data="adm:staff", style=STYLE_PRIMARY),),
        ),
    )


def _render_staff_detail(
    coordinator: ArenaTelegramCoordinator, staff: StaffRecord
) -> RichDocument:
    role = coordinator.store.get_admin_role(staff.role_id) if coordinator.store else None
    role_label = f"{role.emoji} {role.name}" if role else staff.role_id
    state = "expired" if staff.status == "active" and staff.is_expired() else staff.status
    exp_txt = staff.expires_at[:10] if staff.expires_at else "Never"

    granted_labels = []
    if role is not None and not role.is_archived and state == "active":
        granted_labels = [
            f"• {PERMISSION_REGISTRY[k].label}"
            for k in sorted(role.permission_set())
            if k in PERMISSION_REGISTRY
        ]

    top_buttons: list[tuple[RichButton, ...]] = [
        (
            RichButton("🎭 Change Role", callback_data=f"adm:srole:{staff.user_id}"),
            RichButton("⏳ Expiration", callback_data=f"adm:sexp:{staff.user_id}"),
        ),
        (
            RichButton(
                "▶️ Reactivate" if staff.status == "suspended" else "⏸️ Suspend",
                callback_data=(
                    f"adm:sact:{staff.user_id}"
                    if staff.status == "suspended"
                    else f"adm:ssusp:{staff.user_id}"
                ),
                style=STYLE_SUCCESS if staff.status == "suspended" else STYLE_DANGER,
            ),
            RichButton("🗑️ Remove", callback_data=f"adm:srem:{staff.user_id}", style=STYLE_DANGER),
        ),
    ]
    return RichDocument(
        title=f"👤 Staff: {staff.display_name}",
        blocks=(
            RichTable(
                headers=("Field", "Value"),
                rows=(
                    (
                        "Member",
                        format_user_identity(
                            staff.user_id,
                            coordinator=coordinator,
                            historical_name=staff.display_name,
                            show_id=True,
                        ),
                    ),
                    ("Username", _esc_id(f"@{staff.username}" if staff.username else "—")),
                    ("Role", _esc_id(role_label)),
                    ("Status", _esc_id(state)),
                    ("Expires", _esc_id(exp_txt)),
                ),
                raw_html=True,
            ),
            RichExpandableQuote(
                "\n".join(granted_labels) if granted_labels else "No active permissions.",
                label="Effective Permissions",
            ),
        ),
        top_buttons=tuple(top_buttons),
        footer_buttons=(
            (
                RichButton("« Back to Staff", callback_data="adm:staff", style=STYLE_PRIMARY),
                _back_to_admin_btn(),
            ),
        ),
    )


def _render_staff_role_picker(
    coordinator: ArenaTelegramCoordinator, target_uid: int
) -> RichDocument:
    roles = coordinator.store.list_admin_roles(include_archived=False) if coordinator.store else []
    buttons = tuple(
        (RichButton(f"{r.emoji} {r.name}", callback_data=f"adm:ssetrole:{target_uid}:{r.role_id}"),)
        for r in roles
    )
    return RichDocument(
        title=f"🎭 Assign Role · User {target_uid}",
        subtitle="Select an active role to assign.",
        blocks=(RichParagraph("No active roles available." if not roles else f"{len(roles)} active role(s) available."),),
        top_buttons=buttons,
        footer_buttons=(
            (RichButton("« Back to Staff", callback_data="adm:staff", style=STYLE_PRIMARY),),
        ),
    )


async def handle_access_input(
    message: Message,
    coordinator: ArenaTelegramCoordinator,
    mode: str,
    target_id: str,
) -> bool:
    """Handle pending text input for Roles & Staff (owner-only). Returns True if handled."""
    if message.from_user is None or not coordinator.config.is_owner(message.from_user.id):
        return False
    uid = str(message.from_user.id)
    text = (message.text or "").strip()
    if not text:
        return True

    if mode in {"role_name", "role_emoji", "role_desc"} and target_id:
        role = coordinator.store.get_admin_role(target_id) if coordinator.store else None
        if role is None:
            coordinator.clear_admin_input_state(uid)
            await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⚠️ Role not found.")
            return True
        now = utc_now_iso()
        if mode == "role_name":
            updated = RoleRecord(
                role_id=role.role_id,
                name=text[:40],
                emoji=role.emoji,
                description=role.description,
                permissions=role.permissions,
                universe_scope=role.universe_scope,
                allowed_universes=role.allowed_universes,
                is_archived=role.is_archived,
                is_system=role.is_system,
                created_at=role.created_at,
                updated_at=now,
            )
            audit_action = "role_renamed"
        elif mode == "role_emoji":
            updated = RoleRecord(
                role_id=role.role_id,
                name=role.name,
                emoji=text[:8],
                description=role.description,
                permissions=role.permissions,
                universe_scope=role.universe_scope,
                allowed_universes=role.allowed_universes,
                is_archived=role.is_archived,
                is_system=role.is_system,
                created_at=role.created_at,
                updated_at=now,
            )
            audit_action = "role_emoji_updated"
        else:
            updated = RoleRecord(
                role_id=role.role_id,
                name=role.name,
                emoji=role.emoji,
                description=text[:160],
                permissions=role.permissions,
                universe_scope=role.universe_scope,
                allowed_universes=role.allowed_universes,
                is_archived=role.is_archived,
                is_system=role.is_system,
                created_at=role.created_at,
                updated_at=now,
            )
            audit_action = "role_description_updated"
        coordinator.store.save_admin_role(updated)
        coordinator.clear_admin_input_state(uid)
        coordinator.record_admin_audit(uid, audit_action, target_type="role", target_id=role.role_id)
        doc = _render_role_detail(coordinator, uid, updated)
        await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)
        return True

    if mode == "staff_add_id":
        try:
            target_uid = int(text)
        except ValueError:
            await send_message_safe(
                coordinator.bot,
                chat_id=message.chat.id,
                text="⚠️ Please enter a numeric Telegram user ID.",
            )
            return True
        if target_uid <= 0 or coordinator.config.is_owner(target_uid):
            await send_message_safe(
                coordinator.bot,
                chat_id=message.chat.id,
                text="⛔ Cannot add the protected owner or an invalid user ID.",
            )
            return True
        coordinator.clear_admin_input_state(uid)
        doc = _render_staff_role_picker(coordinator, target_uid)
        await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)
        return True

    return False


async def handle_access_callback(
    query: CallbackQuery,
    coordinator: ArenaTelegramCoordinator,
    action: str,
    args: list[str],
) -> bool:
    """Handle Roles & Staff callbacks. Returns True if action belonged to access module."""
    access_actions = {
        "roles", "rnew", "rpreset", "rview", "rname", "remoji", "rdesc",
        "rdup", "rarch", "runarch", "rcat", "rperm", "rgrant", "rclear",
        "runiv", "runivmode", "runivtog", "rprev",
        "staff", "sadd", "spick", "spickuser", "snewid", "ssetrole",
        "sview", "srole", "ssusp", "sact", "sexp", "sexpset", "srem", "sremc",
    }
    if action not in access_actions:
        return False

    assert query.message is not None and query.from_user is not None
    actor_id = str(query.from_user.id)
    chat_id = str(query.message.chat.id)
    msg_id = query.message.message_id

    # Strict server-side owner-only check at execution time.
    if not coordinator.config.is_owner(query.from_user.id):
        coordinator.clear_admin_input_state(actor_id)
        coordinator.record_admin_audit(
            actor_id,
            "permission_denied",
            target_type="access",
            target_id=action,
            details={"reason": "owner_only"},
        )
        await answer_callback_safe(
            query,
            "⛔ Only the protected bot owner can manage roles and staff.",
            show_alert=True,
        )
        return True

    if coordinator.store is None:
        await answer_callback_safe(query, "⚠️ Persistent store unavailable.", show_alert=True)
        return True

    # Role Preview exit does not require role lookup
    if action == "rprev" and args and args[0] == "exit":
        coordinator.set_admin_preview_role(actor_id, None)
        coordinator.record_admin_audit(actor_id, "role_preview_exit", target_type="role", target_id="")
        from app.telegram.handlers.admin import _render_dashboard_doc

        doc = _render_dashboard_doc(coordinator, tab="system", user_id=query.from_user.id)
        await edit_rich_message_safe(
            coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc
        )
        await answer_callback_safe(query, "Exited role preview.")
        return True

    if action == "roles":
        show_archived = bool(args and args[0] == "1")
        doc = _render_roles_list(coordinator, show_archived=show_archived)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if action == "rnew":
        doc = _render_role_create_menu()
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if action == "rpreset" and args:
        pid = args[0]
        now = utc_now_iso()
        if pid == "blank":
            role = RoleRecord(
                role_id=_new_role_id(),
                name="New Role",
                emoji="🛡️",
                description="Custom staff role.",
                permissions=(),
                universe_scope="all",
                allowed_universes=(),
                created_at=now,
                updated_at=now,
            )
        elif pid in PERMISSION_PRESETS:
            preset = PERMISSION_PRESETS[pid]
            role = RoleRecord(
                role_id=_new_role_id(),
                name=preset.name,
                emoji=preset.emoji,
                description=preset.description,
                permissions=sanitize_role_permissions(preset.permissions),
                universe_scope="all",
                allowed_universes=(),
                created_at=now,
                updated_at=now,
            )
        else:
            await answer_callback_safe(query, "Preset not found.", show_alert=True)
            return True
        coordinator.store.save_admin_role(role)
        coordinator.record_admin_audit(
            actor_id, "role_created", target_type="role", target_id=role.role_id, details={"preset": pid}
        )
        doc = _render_role_detail(coordinator, actor_id, role)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query, f"Created {role.name}")
        return True

    if action == "rview" and args:
        role = coordinator.store.get_admin_role(args[0])
        if role is None:
            await answer_callback_safe(query, "Role not found.", show_alert=True)
            return True
        doc = _render_role_detail(coordinator, actor_id, role)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if action in {"rname", "remoji", "rdesc"} and args:
        rid = args[0]
        role = coordinator.store.get_admin_role(rid)
        if role is None:
            await answer_callback_safe(query, "Role not found.", show_alert=True)
            return True
        mode_map = {"rname": "role_name", "remoji": "role_emoji", "rdesc": "role_desc"}
        prompt_map = {
            "rname": "Send the new role name (max 40 chars):",
            "remoji": "Send the new role emoji:",
            "rdesc": "Send the new role description (max 160 chars):",
        }
        coordinator.set_admin_input_state(actor_id, mode_map[action], rid)
        await send_message_safe(coordinator.bot, chat_id=chat_id, text=prompt_map[action])
        await answer_callback_safe(query)
        return True

    if action == "rdup" and args:
        src = coordinator.store.get_admin_role(args[0])
        if src is None:
            await answer_callback_safe(query, "Role not found.", show_alert=True)
            return True
        now = utc_now_iso()
        dup = RoleRecord(
            role_id=_new_role_id(),
            name=f"{src.name} Copy"[:40],
            emoji=src.emoji,
            description=src.description,
            permissions=sanitize_role_permissions(src.permissions),
            universe_scope=src.universe_scope,
            allowed_universes=src.allowed_universes,
            is_archived=False,
            is_system=False,
            created_at=now,
            updated_at=now,
        )
        coordinator.store.save_admin_role(dup)
        coordinator.record_admin_audit(
            actor_id, "role_duplicated", target_type="role", target_id=dup.role_id, details={"source": src.role_id}
        )
        doc = _render_role_detail(coordinator, actor_id, dup)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query, "Role duplicated.")
        return True

    if action in {"rarch", "runarch"} and args:
        role = coordinator.store.get_admin_role(args[0])
        if role is None:
            await answer_callback_safe(query, "Role not found.", show_alert=True)
            return True
        archiving = action == "rarch"
        if archiving and _role_staff_count(coordinator, role.role_id) > 0:
            await answer_callback_safe(
                query,
                "⚠️ Reassign or remove active staff from this role before archiving.",
                show_alert=True,
            )
            return True
        updated = RoleRecord(
            role_id=role.role_id,
            name=role.name,
            emoji=role.emoji,
            description=role.description,
            permissions=role.permissions,
            universe_scope=role.universe_scope,
            allowed_universes=role.allowed_universes,
            is_archived=archiving,
            is_system=role.is_system,
            created_at=role.created_at,
            updated_at=utc_now_iso(),
        )
        coordinator.store.save_admin_role(updated)
        coordinator.record_admin_audit(
            actor_id, "role_archived" if archiving else "role_restored", target_type="role", target_id=role.role_id
        )
        doc = _render_role_detail(coordinator, actor_id, updated)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query, "Role archived." if archiving else "Role restored.")
        return True

    if action == "rcat" and len(args) >= 2:
        rid, cat_id = args[0], args[1]
        role = coordinator.store.get_admin_role(rid)
        if role is None or cat_id not in CATEGORY_BY_ID:
            await answer_callback_safe(query, "Category or role not found.", show_alert=True)
            return True
        coordinator.toggle_expanded_role_category(actor_id, cat_id)
        doc = _render_role_detail(coordinator, actor_id, role)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if action == "rperm" and len(args) >= 3:
        rid, cat_id, idx_raw = args[0], args[1], args[2]
        role = coordinator.store.get_admin_role(rid)
        cat = CATEGORY_BY_ID.get(cat_id)
        if role is None or cat is None:
            await answer_callback_safe(query, "Role or category not found.", show_alert=True)
            return True
        try:
            idx = int(idx_raw)
            perm = cat.permissions[idx]
        except (ValueError, IndexError):
            await answer_callback_safe(query, "Permission not found.", show_alert=True)
            return True
        if perm.owner_only:
            await answer_callback_safe(query, "⛔ Owner-only permission cannot be delegated.", show_alert=True)
            return True
        perms = set(role.permission_set())
        if perm.key in perms:
            perms.remove(perm.key)
        else:
            perms.add(perm.key)
        updated = RoleRecord(
            role_id=role.role_id,
            name=role.name,
            emoji=role.emoji,
            description=role.description,
            permissions=sanitize_role_permissions(perms),
            universe_scope=role.universe_scope,
            allowed_universes=role.allowed_universes,
            is_archived=role.is_archived,
            is_system=role.is_system,
            created_at=role.created_at,
            updated_at=utc_now_iso(),
        )
        coordinator.store.save_admin_role(updated)
        if cat_id not in coordinator.get_expanded_role_categories(actor_id):
            coordinator.toggle_expanded_role_category(actor_id, cat_id)
        coordinator.record_admin_audit(
            actor_id,
            "role_permission_toggled",
            target_type="role",
            target_id=role.role_id,
            details={"permission": perm.key, "granted": perm.key in perms},
        )
        doc = _render_role_detail(coordinator, actor_id, updated)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if action in {"rgrant", "rclear"} and len(args) >= 2:
        rid, cat_id = args[0], args[1]
        role = coordinator.store.get_admin_role(rid)
        cat = CATEGORY_BY_ID.get(cat_id)
        if role is None or cat is None:
            await answer_callback_safe(query, "Role or category not found.", show_alert=True)
            return True
        perms = set(role.permission_set())
        cat_keys = {p.key for p in cat.permissions if not p.owner_only}
        if action == "rgrant":
            perms |= cat_keys
        else:
            perms -= cat_keys
        updated = RoleRecord(
            role_id=role.role_id,
            name=role.name,
            emoji=role.emoji,
            description=role.description,
            permissions=sanitize_role_permissions(perms),
            universe_scope=role.universe_scope,
            allowed_universes=role.allowed_universes,
            is_archived=role.is_archived,
            is_system=role.is_system,
            created_at=role.created_at,
            updated_at=utc_now_iso(),
        )
        coordinator.store.save_admin_role(updated)
        if cat_id not in coordinator.get_expanded_role_categories(actor_id):
            coordinator.toggle_expanded_role_category(actor_id, cat_id)
        coordinator.record_admin_audit(
            actor_id,
            "role_category_grant_all" if action == "rgrant" else "role_category_clear_all",
            target_type="role",
            target_id=role.role_id,
            details={"category": cat_id},
        )
        doc = _render_role_detail(coordinator, actor_id, updated)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if action == "runiv" and args:
        role = coordinator.store.get_admin_role(args[0])
        if role is None:
            await answer_callback_safe(query, "Role not found.", show_alert=True)
            return True
        doc = _render_role_universes(coordinator, role)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if action == "runivmode" and len(args) >= 2:
        rid, mode_val = args[0], args[1]
        role = coordinator.store.get_admin_role(rid)
        if role is None or mode_val not in {"all", "selected"}:
            await answer_callback_safe(query, "Invalid universe mode.", show_alert=True)
            return True
        updated = RoleRecord(
            role_id=role.role_id,
            name=role.name,
            emoji=role.emoji,
            description=role.description,
            permissions=role.permissions,
            universe_scope=mode_val,
            allowed_universes=role.allowed_universes,
            is_archived=role.is_archived,
            is_system=role.is_system,
            created_at=role.created_at,
            updated_at=utc_now_iso(),
        )
        coordinator.store.save_admin_role(updated)
        coordinator.record_admin_audit(
            actor_id, "role_universe_scope", target_type="role", target_id=rid, details={"scope": mode_val}
        )
        doc = _render_role_universes(coordinator, updated)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if action == "runivtog" and len(args) >= 2:
        rid, univ_id = args[0], args[1]
        role = coordinator.store.get_admin_role(rid)
        if role is None:
            await answer_callback_safe(query, "Role not found.", show_alert=True)
            return True
        allowed = set(role.universe_set())
        if univ_id in allowed:
            allowed.remove(univ_id)
        else:
            allowed.add(univ_id)
        updated = RoleRecord(
            role_id=role.role_id,
            name=role.name,
            emoji=role.emoji,
            description=role.description,
            permissions=role.permissions,
            universe_scope="selected",
            allowed_universes=tuple(sorted(allowed)),
            is_archived=role.is_archived,
            is_system=role.is_system,
            created_at=role.created_at,
            updated_at=utc_now_iso(),
        )
        coordinator.store.save_admin_role(updated)
        coordinator.record_admin_audit(
            actor_id,
            "role_universe_toggled",
            target_type="role",
            target_id=rid,
            details={"universe_id": univ_id, "allowed": univ_id in allowed},
        )
        doc = _render_role_universes(coordinator, updated)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if action == "rprev" and args:
        role = coordinator.store.get_admin_role(args[0])
        if role is None:
            await answer_callback_safe(query, "Role not found.", show_alert=True)
            return True
        coordinator.set_admin_preview_role(actor_id, role.role_id)
        coordinator.record_admin_audit(
            actor_id, "role_preview_enter", target_type="role", target_id=role.role_id
        )
        from app.telegram.handlers.admin import _render_dashboard_doc

        tab = coordinator.get_admin_tab(actor_id)
        doc = _render_dashboard_doc(coordinator, tab=tab, user_id=query.from_user.id)
        await edit_rich_message_safe(
            coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc
        )
        await answer_callback_safe(query, f"Previewing {role.name}")
        return True

    # Staff Management
    if action == "staff":
        doc = _render_staff_list(coordinator)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if action == "sadd":
        doc = _render_staff_add_menu(coordinator, page=0)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if action == "spick" and args:
        page = int(args[0]) if args[0].isdigit() else 0
        doc = _render_staff_add_menu(coordinator, page=page)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if action == "snewid":
        coordinator.set_admin_input_state(actor_id, "staff_add_id", "")
        await send_message_safe(
            coordinator.bot,
            chat_id=chat_id,
            text="Send the Telegram user ID to add as staff:",
        )
        await answer_callback_safe(query)
        return True

    if action == "spickuser" and args:
        try:
            target_uid = int(args[0])
        except ValueError:
            await answer_callback_safe(query, "Invalid user ID.", show_alert=True)
            return True
        if coordinator.config.is_owner(target_uid):
            await answer_callback_safe(query, "⛔ Cannot modify protected owner.", show_alert=True)
            return True
        doc = _render_staff_role_picker(coordinator, target_uid)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if action == "ssetrole" and len(args) >= 2:
        try:
            target_uid = int(args[0])
        except ValueError:
            await answer_callback_safe(query, "Invalid user ID.", show_alert=True)
            return True
        if coordinator.config.is_owner(target_uid):
            await answer_callback_safe(query, "⛔ Cannot modify protected owner.", show_alert=True)
            return True
        role = coordinator.store.get_admin_role(args[1])
        if role is None or role.is_archived:
            await answer_callback_safe(query, "Role not found or archived.", show_alert=True)
            return True

        existing = coordinator.store.get_admin_staff(target_uid)
        known = {u["user_id"]: u for u in coordinator.store.list_known_users(limit=200)}
        profile = known.get(str(target_uid))
        now = utc_now_iso()
        staff = StaffRecord(
            user_id=target_uid,
            display_name=(
                existing.display_name
                if existing is not None
                else (profile["display_name"] if profile else f"User {target_uid}")
            ),
            username=(
                existing.username
                if existing is not None
                else (profile["username"] if profile else None)
            ),
            role_id=role.role_id,
            status="active",
            expires_at=existing.expires_at if existing is not None else None,
            added_by=query.from_user.id,
            created_at=existing.created_at if existing is not None else now,
            updated_at=now,
        )
        coordinator.store.save_admin_staff(staff)
        coordinator.record_admin_audit(
            actor_id,
            "staff_role_assigned",
            target_type="staff",
            target_id=str(target_uid),
            details={"role_id": role.role_id},
        )
        doc = _render_staff_detail(coordinator, staff)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query, f"Assigned {role.name}")
        return True

    if action == "sview" and args:
        try:
            target_uid = int(args[0])
        except ValueError:
            await answer_callback_safe(query, "Invalid user ID.", show_alert=True)
            return True
        staff = coordinator.store.get_admin_staff(target_uid)
        if staff is None or staff.status == "removed":
            await answer_callback_safe(query, "Staff member not found.", show_alert=True)
            return True
        doc = _render_staff_detail(coordinator, staff)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if action == "srole" and args:
        try:
            target_uid = int(args[0])
        except ValueError:
            await answer_callback_safe(query, "Invalid user ID.", show_alert=True)
            return True
        if coordinator.config.is_owner(target_uid):
            await answer_callback_safe(query, "⛔ Cannot modify protected owner.", show_alert=True)
            return True
        doc = _render_staff_role_picker(coordinator, target_uid)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if action in {"ssusp", "sact"} and args:
        try:
            target_uid = int(args[0])
        except ValueError:
            await answer_callback_safe(query, "Invalid user ID.", show_alert=True)
            return True
        if coordinator.config.is_owner(target_uid):
            await answer_callback_safe(query, "⛔ Cannot suspend protected owner.", show_alert=True)
            return True
        staff = coordinator.store.get_admin_staff(target_uid)
        if staff is None or staff.status == "removed":
            await answer_callback_safe(query, "Staff member not found.", show_alert=True)
            return True
        new_status = "suspended" if action == "ssusp" else "active"
        updated = StaffRecord(
            user_id=staff.user_id,
            display_name=staff.display_name,
            username=staff.username,
            role_id=staff.role_id,
            status=new_status,
            expires_at=staff.expires_at,
            added_by=staff.added_by,
            created_at=staff.created_at,
            updated_at=utc_now_iso(),
        )
        coordinator.store.save_admin_staff(updated)
        coordinator.record_admin_audit(
            actor_id,
            "staff_suspended" if new_status == "suspended" else "staff_reactivated",
            target_type="staff",
            target_id=str(target_uid),
        )
        doc = _render_staff_detail(coordinator, updated)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query, f"Staff {new_status}.")
        return True

    if action == "sexp" and args:
        try:
            target_uid = int(args[0])
        except ValueError:
            await answer_callback_safe(query, "Invalid user ID.", show_alert=True)
            return True
        doc = RichDocument(
            title=f"⏳ Access Expiration · User {target_uid}",
            subtitle="Set optional staff access expiration.",
            top_buttons=(
                (
                    RichButton("7 Days", callback_data=f"adm:sexpset:{target_uid}:7", style=STYLE_PRIMARY),
                    RichButton("30 Days", callback_data=f"adm:sexpset:{target_uid}:30", style=STYLE_PRIMARY),
                ),
                (
                    RichButton("No Expiration", callback_data=f"adm:sexpset:{target_uid}:0", style=STYLE_SUCCESS),
                ),
            ),
            footer_buttons=(
                (RichButton("« Back", callback_data=f"adm:sview:{target_uid}", style=STYLE_PRIMARY),),
            ),
        )
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if action == "sexpset" and len(args) >= 2:
        try:
            target_uid = int(args[0])
            days = int(args[1])
        except ValueError:
            await answer_callback_safe(query, "Invalid expiration.", show_alert=True)
            return True
        staff = coordinator.store.get_admin_staff(target_uid)
        if staff is None or staff.status == "removed":
            await answer_callback_safe(query, "Staff member not found.", show_alert=True)
            return True
        exp = (
            (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()
            if days > 0
            else None
        )
        updated = StaffRecord(
            user_id=staff.user_id,
            display_name=staff.display_name,
            username=staff.username,
            role_id=staff.role_id,
            status=staff.status,
            expires_at=exp,
            added_by=staff.added_by,
            created_at=staff.created_at,
            updated_at=utc_now_iso(),
        )
        coordinator.store.save_admin_staff(updated)
        coordinator.record_admin_audit(
            actor_id,
            "staff_expiration_updated",
            target_type="staff",
            target_id=str(target_uid),
            details={"days": days},
        )
        doc = _render_staff_detail(coordinator, updated)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query, "Expiration updated.")
        return True

    if action == "srem" and args:
        try:
            target_uid = int(args[0])
        except ValueError:
            await answer_callback_safe(query, "Invalid user ID.", show_alert=True)
            return True
        if coordinator.config.is_owner(target_uid):
            await answer_callback_safe(query, "⛔ Cannot remove protected owner.", show_alert=True)
            return True
        doc = RichDocument(
            title=f"🗑️ Remove Staff · User {target_uid}",
            blocks=(RichParagraph("Are you sure you want to remove this staff member's access?"),),
            top_buttons=(
                (
                    RichButton("Confirm Remove", callback_data=f"adm:sremc:{target_uid}", style=STYLE_DANGER),
                    RichButton("Cancel", callback_data=f"adm:sview:{target_uid}", style=STYLE_PRIMARY),
                ),
            ),
        )
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if action == "sremc" and args:
        try:
            target_uid = int(args[0])
        except ValueError:
            await answer_callback_safe(query, "Invalid user ID.", show_alert=True)
            return True
        if coordinator.config.is_owner(target_uid):
            await answer_callback_safe(query, "⛔ Cannot remove protected owner.", show_alert=True)
            return True
        staff = coordinator.store.get_admin_staff(target_uid)
        if staff is None:
            await answer_callback_safe(query, "Staff member not found.", show_alert=True)
            return True
        updated = StaffRecord(
            user_id=staff.user_id,
            display_name=staff.display_name,
            username=staff.username,
            role_id=staff.role_id,
            status="removed",
            expires_at=staff.expires_at,
            added_by=staff.added_by,
            created_at=staff.created_at,
            updated_at=utc_now_iso(),
        )
        coordinator.store.save_admin_staff(updated)
        coordinator.record_admin_audit(
            actor_id, "staff_removed", target_type="staff", target_id=str(target_uid)
        )
        doc = _render_staff_list(coordinator)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query, "Staff member removed.")
        return True

    return True
