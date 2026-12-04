"""Centralized RBAC permission registry, custom roles, and staff authorization.

All new permissions default to denied for custom roles. Only the protected
`OWNER_ID` can manage roles and staff initially. Configured `ADMIN_IDS` are
safely migrated to a legacy role without silently granting new or owner-only
privileges, and revoked/suspended staff states are preserved across restarts.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from app.telegram.config import BotConfig


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_iso_datetime(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


@dataclass(frozen=True, slots=True)
class PermissionDefinition:
    """Single atomic permission in the centralized registry."""

    key: str
    category_id: str
    label: str
    description: str
    owner_only: bool = False
    implemented: bool = True


@dataclass(frozen=True, slots=True)
class PermissionCategory:
    """Logical group of permissions rendered as a collapsible category."""

    category_id: str
    label: str
    emoji: str
    permissions: tuple[PermissionDefinition, ...]


PERMISSION_CATEGORIES: tuple[PermissionCategory, ...] = (
    PermissionCategory(
        category_id="overview",
        label="Overview & Analytics",
        emoji="📊",
        permissions=(
            PermissionDefinition("overview.view", "overview", "View Dashboard", "Open /admin overview"),
            PermissionDefinition("overview.stats.view", "overview", "View Statistics", "Open bot statistics"),
            PermissionDefinition("overview.diagnostics.view", "overview", "View Diagnostics", "Open system diagnostics"),
            PermissionDefinition("overview.audit.view", "overview", "View Audit Logs", "Inspect admin audit history", implemented=False),
        ),
    ),
    PermissionCategory(
        category_id="universes",
        label="Universes",
        emoji="🌐",
        permissions=(
            PermissionDefinition("universes.view", "universes", "View Universes", "List and inspect universes"),
            PermissionDefinition("universes.edit", "universes", "Edit Universes", "Enable, disable, and configure universes"),
            PermissionDefinition("universes.create", "universes", "Create Universes", "Create new universes", implemented=False),
            PermissionDefinition("universes.archive", "universes", "Archive Universes", "Archive or delete universes", implemented=False),
        ),
    ),
    PermissionCategory(
        category_id="characters",
        label="Characters & Descriptions",
        emoji="📚",
        permissions=(
            PermissionDefinition("characters.view", "characters", "View Characters", "Browse and inspect characters"),
            PermissionDefinition("characters.edit", "characters", "Edit Characters", "Reopen or edit character entries"),
            PermissionDefinition("characters.approve", "characters", "Approve Characters", "Submit and approve characters"),
            PermissionDefinition("characters.create", "characters", "Create Characters", "Create character entries", implemented=False),
            PermissionDefinition("characters.archive", "characters", "Archive Characters", "Archive or delete characters", implemented=False),
            PermissionDefinition("characters.restore", "characters", "Restore Characters", "Restore archived characters", implemented=False),
            PermissionDefinition("characters.import", "characters", "Import Characters", "Import character datasets", implemented=False),
            PermissionDefinition("characters.export", "characters", "Export Characters", "Export character datasets", implemented=False),
            PermissionDefinition("descriptions.view", "characters", "View Descriptions", "View staged descriptions", implemented=False),
            PermissionDefinition("descriptions.edit", "characters", "Edit Descriptions", "Edit character descriptions", implemented=False),
            PermissionDefinition("descriptions.approve", "characters", "Approve Descriptions", "Approve staged descriptions", implemented=False),
            PermissionDefinition("descriptions.publish", "characters", "Publish Descriptions", "Publish descriptions live", implemented=False),
        ),
    ),
    PermissionCategory(
        category_id="datasets",
        label="Datasets & Scoring",
        emoji="📦",
        permissions=(
            PermissionDefinition("datasets.view", "datasets", "View Datasets", "Inspect dataset versions"),
            PermissionDefinition("datasets.publish", "datasets", "Publish Datasets", "Publish production or test datasets"),
            PermissionDefinition("datasets.export", "datasets", "Export Datasets", "Export dataset manifests", implemented=False),
        ),
    ),
    PermissionCategory(
        category_id="media",
        label="Artwork & Media",
        emoji="🖼️",
        permissions=(
            PermissionDefinition("media.view", "media", "View Media", "View media status and review queue"),
            PermissionDefinition("media.sync", "media", "Sync Media", "Sync media queue"),
            PermissionDefinition("media.edit", "media", "Edit / Upload Media", "Upload, retry, or replace artwork"),
            PermissionDefinition("media.welcome_video", "media", "Welcome Video", "Set or clear welcome video"),
        ),
    ),
    PermissionCategory(
        category_id="matches",
        label="Matches",
        emoji="🎮",
        permissions=(
            PermissionDefinition("matches.view", "matches", "View Matches", "List active matches"),
            PermissionDefinition("matches.terminate", "matches", "Terminate Matches", "Force terminate active matches"),
        ),
    ),
    PermissionCategory(
        category_id="community",
        label="Community & Broadcast",
        emoji="📢",
        permissions=(
            PermissionDefinition("community.broadcast", "community", "Send Broadcast", "Broadcast messages to chats"),
            PermissionDefinition("community.users.view", "community", "View Users", "Inspect user profiles", implemented=False),
            PermissionDefinition("community.users.edit", "community", "Moderate Users", "Ban or moderate users", implemented=False),
            PermissionDefinition("community.stats.edit", "community", "Edit Player Statistics", "Set, add, subtract, reset, or restore displayed player statistics"),
            PermissionDefinition("community.groups.view", "community", "View Groups", "Inspect known groups", implemented=False),
            PermissionDefinition("community.groups.edit", "community", "Manage Groups", "Configure group access", implemented=False),
            PermissionDefinition("community.support.view", "community", "View Support", "View support tickets", implemented=False),
        ),
    ),
    PermissionCategory(
        category_id="system",
        label="System & Backups",
        emoji="⚙️",
        permissions=(
            PermissionDefinition("system.maintenance", "system", "Maintenance Mode", "Toggle maintenance mode"),
            PermissionDefinition("system.backup.export", "system", "Export Backups", "Download SQLite database backup"),
            PermissionDefinition("system.settings.edit", "system", "Edit Settings", "Edit runtime settings", implemented=False),
            PermissionDefinition("system.restart", "system", "Restart Bot", "Trigger bot restart", implemented=False),
        ),
    ),
    PermissionCategory(
        category_id="access",
        label="Roles & Staff",
        emoji="🛡️",
        permissions=(
            PermissionDefinition("access.roles.manage", "access", "Manage Roles", "Create, edit, and archive roles", owner_only=True),
            PermissionDefinition("access.staff.manage", "access", "Manage Staff", "Assign, suspend, and remove staff", owner_only=True),
        ),
    ),
    PermissionCategory(
        category_id="studio",
        label="Character Studio",
        emoji="🎨",
        permissions=(
            PermissionDefinition("studio.manage", "studio", "Run Character Studio", "Launch and inspect Character Studio research jobs"),
            PermissionDefinition("studio.approve", "studio", "Approve Studio Candidates", "Approve and publish Character Studio candidates", owner_only=True),
        ),
    ),
)

PERMISSION_REGISTRY: dict[str, PermissionDefinition] = {
    perm.key: perm
    for cat in PERMISSION_CATEGORIES
    for perm in cat.permissions
}

CATEGORY_BY_ID: dict[str, PermissionCategory] = {
    cat.category_id: cat for cat in PERMISSION_CATEGORIES
}

ALL_PERMISSION_KEYS: frozenset[str] = frozenset(PERMISSION_REGISTRY.keys())
ASSIGNABLE_PERMISSION_KEYS: frozenset[str] = frozenset(
    k for k, p in PERMISSION_REGISTRY.items() if not p.owner_only
)

# Baseline operational permissions for migrating legacy configured ADMIN_IDS.
# Excludes owner-only role/staff management and all unimplemented/new permissions.
LEGACY_ADMIN_ROLE_ID = "legacy_admin"
LEGACY_ADMIN_PERMISSION_KEYS: frozenset[str] = frozenset(
    k
    for k, p in PERMISSION_REGISTRY.items()
    if p.implemented and not p.owner_only and k != "community.stats.edit"
)


@dataclass(frozen=True, slots=True)
class PermissionPreset:
    preset_id: str
    name: str
    emoji: str
    description: str
    permissions: frozenset[str]


PERMISSION_PRESETS: dict[str, PermissionPreset] = {
    "content_mod": PermissionPreset(
        preset_id="content_mod",
        name="Content Moderator",
        emoji="📚",
        description="Review characters, media, and view universes/datasets.",
        permissions=frozenset(
            {
                "overview.view",
                "overview.stats.view",
                "universes.view",
                "characters.view",
                "characters.edit",
                "characters.approve",
                "datasets.view",
                "media.view",
                "media.edit",
            }
        ),
    ),
    "match_referee": PermissionPreset(
        preset_id="match_referee",
        name="Match Referee",
        emoji="🎮",
        description="Inspect active matches and terminate stuck games.",
        permissions=frozenset(
            {
                "overview.view",
                "overview.stats.view",
                "matches.view",
                "matches.terminate",
            }
        ),
    ),
    "media_curator": PermissionPreset(
        preset_id="media_curator",
        name="Media Curator",
        emoji="🖼️",
        description="Manage character artwork queue and welcome video.",
        permissions=frozenset(
            {
                "overview.view",
                "characters.view",
                "media.view",
                "media.sync",
                "media.edit",
                "media.welcome_video",
            }
        ),
    ),
    "analyst": PermissionPreset(
        preset_id="analyst",
        name="Read-Only Analyst",
        emoji="🔍",
        description="View dashboard, stats, diagnostics, universes, and matches.",
        permissions=frozenset(
            {
                "overview.view",
                "overview.stats.view",
                "overview.diagnostics.view",
                "universes.view",
                "characters.view",
                "datasets.view",
                "media.view",
                "matches.view",
            }
        ),
    ),
}


@dataclass(frozen=True, slots=True)
class RoleRecord:
    """Persistent custom RBAC role."""

    role_id: str
    name: str
    emoji: str
    description: str
    permissions: tuple[str, ...]
    universe_scope: str = "all"  # "all" | "selected"
    allowed_universes: tuple[str, ...] = ()
    is_archived: bool = False
    is_system: bool = False
    created_at: str = ""
    updated_at: str = ""

    def permission_set(self) -> frozenset[str]:
        return frozenset(p for p in self.permissions if p in ASSIGNABLE_PERMISSION_KEYS)

    def universe_set(self) -> frozenset[str]:
        return frozenset(u for u in self.allowed_universes if u)


@dataclass(frozen=True, slots=True)
class StaffRecord:
    """Persistent staff assignment (one role per staff member initially)."""

    user_id: int
    display_name: str
    username: str | None
    role_id: str
    status: str = "active"  # "active" | "suspended" | "removed"
    expires_at: str | None = None
    added_by: int = 0
    created_at: str = ""
    updated_at: str = ""

    def is_expired(self, *, now: datetime | None = None) -> bool:
        exp = parse_iso_datetime(self.expires_at)
        if exp is None:
            return False
        ref = now or datetime.now(timezone.utc)
        return ref >= exp


@dataclass(frozen=True, slots=True)
class EffectiveAccess:
    """Server-side resolved access evaluated at execution time."""

    user_id: int
    is_owner: bool
    is_active: bool
    role: RoleRecord | None
    permissions: frozenset[str]
    universe_scope: str
    allowed_universes: frozenset[str]
    denial_reason: str = ""

    def has(self, permission: str, *, universe_id: str | None = None) -> bool:
        if self.is_owner:
            return True
        if not self.is_active:
            return False
        perm_def = PERMISSION_REGISTRY.get(permission)
        if perm_def is None or perm_def.owner_only:
            return False
        if permission not in self.permissions:
            return False
        if universe_id is not None and self.universe_scope == "selected":
            return universe_id in self.allowed_universes
        return True

    def can_access_universe(self, universe_id: str) -> bool:
        if self.is_owner:
            return True
        if not self.is_active:
            return False
        if self.universe_scope != "selected":
            return True
        return universe_id in self.allowed_universes

    def has_any(self, permissions: Sequence[str]) -> bool:
        return any(self.has(p) for p in permissions)


def build_role_preview_access(owner_id: int, role: RoleRecord) -> EffectiveAccess:
    """Build a non-owner EffectiveAccess representing what `role` can see."""
    return EffectiveAccess(
        user_id=owner_id,
        is_owner=False,
        is_active=not role.is_archived,
        role=role,
        permissions=role.permission_set(),
        universe_scope=role.universe_scope,
        allowed_universes=role.universe_set(),
        denial_reason="" if not role.is_archived else "Role is archived.",
    )


def ensure_migrated_admins(store: Any, config: BotConfig) -> None:
    """Safely migrate configured ADMIN_IDS without granting owner/new privileges."""
    if store is None:
        return
    legacy_ids = [uid for uid in config.admin_ids if uid and not config.is_owner(uid)]
    if not legacy_ids:
        return

    existing_role = store.get_admin_role(LEGACY_ADMIN_ROLE_ID)
    now = utc_now_iso()
    if existing_role is None:
        existing_role = RoleRecord(
            role_id=LEGACY_ADMIN_ROLE_ID,
            name="Legacy Admin",
            emoji="🛡️",
            description="Migrated configured ADMIN_IDS baseline role.",
            permissions=tuple(sorted(LEGACY_ADMIN_PERMISSION_KEYS)),
            universe_scope="all",
            allowed_universes=(),
            is_archived=False,
            is_system=True,
            created_at=now,
            updated_at=now,
        )
        store.save_admin_role(existing_role)

    for uid in legacy_ids:
        # Never overwrite an existing record (preserves suspensions/removals/role edits).
        if store.get_admin_staff(uid) is not None:
            continue
        store.save_admin_staff(
            StaffRecord(
                user_id=int(uid),
                display_name=f"Admin {uid}",
                username=None,
                role_id=existing_role.role_id,
                status="active",
                expires_at=None,
                added_by=int(config.owner_id or 0),
                created_at=now,
                updated_at=now,
            )
        )


def resolve_effective_access(
    store: Any,
    config: BotConfig,
    user_id: int | None,
    *,
    now: datetime | None = None,
) -> EffectiveAccess:
    """Resolve current server-side permissions from persistent store."""
    if user_id is None or int(user_id) == 0:
        return EffectiveAccess(
            user_id=0,
            is_owner=False,
            is_active=False,
            role=None,
            permissions=frozenset(),
            universe_scope="selected",
            allowed_universes=frozenset(),
            denial_reason="Unauthorized. This action is restricted to bot staff.",
        )

    uid = int(user_id)
    if config.is_owner(uid):
        return EffectiveAccess(
            user_id=uid,
            is_owner=True,
            is_active=True,
            role=None,
            permissions=ALL_PERMISSION_KEYS,
            universe_scope="all",
            allowed_universes=frozenset(),
        )

    if store is None:
        # Fallback only if no persistent store is attached (e.g., minimal unit test).
        if config.is_admin(uid):
            return EffectiveAccess(
                user_id=uid,
                is_owner=False,
                is_active=True,
                role=None,
                permissions=LEGACY_ADMIN_PERMISSION_KEYS,
                universe_scope="all",
                allowed_universes=frozenset(),
            )
        return EffectiveAccess(
            user_id=uid,
            is_owner=False,
            is_active=False,
            role=None,
            permissions=frozenset(),
            universe_scope="selected",
            allowed_universes=frozenset(),
            denial_reason="Unauthorized. This action is restricted to bot staff.",
        )

    ensure_migrated_admins(store, config)
    staff = store.get_admin_staff(uid)
    if staff is None or staff.status == "removed":
        return EffectiveAccess(
            user_id=uid,
            is_owner=False,
            is_active=False,
            role=None,
            permissions=frozenset(),
            universe_scope="selected",
            allowed_universes=frozenset(),
            denial_reason="Unauthorized. Your staff access has been removed or was not granted.",
        )
    if staff.status == "suspended":
        return EffectiveAccess(
            user_id=uid,
            is_owner=False,
            is_active=False,
            role=None,
            permissions=frozenset(),
            universe_scope="selected",
            allowed_universes=frozenset(),
            denial_reason="Access suspended. Contact the bot owner.",
        )
    if staff.is_expired(now=now):
        return EffectiveAccess(
            user_id=uid,
            is_owner=False,
            is_active=False,
            role=None,
            permissions=frozenset(),
            universe_scope="selected",
            allowed_universes=frozenset(),
            denial_reason="Staff access has expired. Contact the bot owner.",
        )

    role = store.get_admin_role(staff.role_id)
    if role is None:
        return EffectiveAccess(
            user_id=uid,
            is_owner=False,
            is_active=False,
            role=None,
            permissions=frozenset(),
            universe_scope="selected",
            allowed_universes=frozenset(),
            denial_reason="Assigned role no longer exists.",
        )
    if role.is_archived:
        return EffectiveAccess(
            user_id=uid,
            is_owner=False,
            is_active=False,
            role=role,
            permissions=frozenset(),
            universe_scope="selected",
            allowed_universes=frozenset(),
            denial_reason="Assigned role is archived.",
        )

    return EffectiveAccess(
        user_id=uid,
        is_owner=False,
        is_active=True,
        role=role,
        permissions=role.permission_set(),
        universe_scope=role.universe_scope,
        allowed_universes=role.universe_set(),
    )


def sanitize_role_permissions(permissions: Sequence[str] | set[str]) -> tuple[str, ...]:
    """Strip unknown or owner-only permissions so privilege escalation is impossible."""
    return tuple(sorted(p for p in permissions if p in ASSIGNABLE_PERMISSION_KEYS))
