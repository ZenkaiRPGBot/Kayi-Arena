"""Public Character Browser Foundation (Character Catalogue Infrastructure 1.0).

Provides the read-only public allowlisted character models, universe catalogue
queries, rarity filtering, Unicode-normalized deterministic search, stable
snapshot pagination, collection statistics, and dataset-aware caching.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import hashlib
import threading
from types import MappingProxyType
from typing import Any, Mapping, Sequence
import unicodedata

from app.database.models import (
    CharacterEntry,
    EvaluationStatus,
    ImageValidationStatus,
    RARITY_SET,
    RARITY_TIERS,
    Universe,
)
from app.scoring import DatasetKind, DatasetRecord, RecordStatus

RARITY_EMOJIS: dict[str, str] = {
    "Common": "⚪",
    "Uncommon": "🟢",
    "Rare": "🔵",
    "Epic": "🟣",
    "Legendary": "🟡",
}

DEFAULT_UNIVERSE_EMOJIS: dict[str, str] = {
    "naruto": "🍥",
    "one_piece": "🏴‍☠️",
    "bleach": "🗡️",
    "dragon_ball": "🐉",
    "jujutsu_kaisen": "🤞",
    "demon_slayer": "🔥",
    "attack_on_titan": "🧱",
    "hunter_x_hunter": "🃏",
}

MAX_SEARCH_QUERY_LENGTH = 64
MAX_SEARCH_RESULTS = 200
DEFAULT_PAGE_SIZE = 8
MAX_PAGE_SIZE = 50

PUBLIC_CHARACTER_ALLOWLIST: tuple[str, ...] = (
    "character_id",
    "name",
    "canonical_version",
    "aliases",
    "universe_id",
    "universe_name",
    "universe_emoji",
    "rarity",
    "rarity_emoji",
    "availability",
    "draft_eligible",
    "dataset_version",
    "artwork",
    "description",
)


class PublicAvailabilityStatus(str, Enum):
    """Publicly visible availability states for published characters."""

    DRAFT_ELIGIBLE = "draft_eligible"
    TEMPORARILY_UNAVAILABLE = "temporarily_unavailable"


def normalize_search_text(text: str) -> str:
    """Normalize text for safe, case-insensitive, diacritic-insensitive search."""
    if not text:
        return ""
    nfkc = unicodedata.normalize("NFKC", str(text))
    nfkd = unicodedata.normalize("NFKD", nfkc)
    stripped = "".join(ch for ch in nfkd if unicodedata.category(ch) != "Mn")
    return " ".join(stripped.casefold().split())


def universe_emoji_for(universe_id: str) -> str:
    return DEFAULT_UNIVERSE_EMOJIS.get(universe_id, "🌌")


def make_selection_token(catalogue_version: str, character_id: str) -> str:
    """Create a short, deterministic callback-safe verification token."""
    raw = f"{catalogue_version}:{character_id}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:12]


@dataclass(frozen=True, slots=True)
class PublicArtworkRef:
    """Publicly safe artwork reference without internal pipeline metadata."""

    url_or_ref: str
    source_ref: str
    mime_type: str
    width: int | None
    height: int | None
    checksum: str
    validation_status: str
    has_valid_ref: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "url_or_ref": self.url_or_ref,
            "source_ref": self.source_ref,
            "mime_type": self.mime_type,
            "width": self.width,
            "height": self.height,
            "checksum": self.checksum,
            "validation_status": self.validation_status,
            "has_valid_ref": self.has_valid_ref,
        }


@dataclass(frozen=True, slots=True)
class PublicCharacterSummary:
    """Strict allowlisted read-only public character summary."""

    character_id: str
    name: str
    canonical_version: str
    aliases: tuple[str, ...]
    universe_id: str
    universe_name: str
    universe_emoji: str
    rarity: str
    rarity_emoji: str
    availability: PublicAvailabilityStatus
    draft_eligible: bool
    dataset_version: str
    artwork: PublicArtworkRef
    description: str = ""

    def to_public_dict(self) -> dict[str, Any]:
        data = {
            "character_id": self.character_id,
            "name": self.name,
            "canonical_version": self.canonical_version,
            "aliases": list(self.aliases),
            "universe_id": self.universe_id,
            "universe_name": self.universe_name,
            "universe_emoji": self.universe_emoji,
            "rarity": self.rarity,
            "rarity_emoji": self.rarity_emoji,
            "availability": self.availability.value,
            "draft_eligible": self.draft_eligible,
            "dataset_version": self.dataset_version,
            "artwork": self.artwork.to_dict(),
            "description": self.description,
        }
        return {k: data[k] for k in PUBLIC_CHARACTER_ALLOWLIST}


@dataclass(frozen=True, slots=True)
class PublicCharacterDetail:
    """Strict allowlisted read-only public character detail view."""

    summary: PublicCharacterSummary
    species: str
    version_label: str
    has_artwork: bool

    def to_public_dict(self) -> dict[str, Any]:
        out = self.summary.to_public_dict()
        out["species"] = self.species
        out["version_label"] = self.version_label
        out["has_artwork"] = self.has_artwork
        return out


@dataclass(frozen=True, slots=True)
class PublicUniverseSummary:
    """Dynamic public universe overview with rarity & artwork counts."""

    universe_id: str
    name: str
    emoji: str
    dataset_version: str
    total_characters: int
    draft_eligible_characters: int
    temporarily_unavailable_characters: int
    rarity_counts: Mapping[str, int]
    artwork_available_count: int

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "rarity_counts",
            MappingProxyType({r: int(self.rarity_counts.get(r, 0)) for r in RARITY_TIERS}),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "universe_id": self.universe_id,
            "name": self.name,
            "emoji": self.emoji,
            "dataset_version": self.dataset_version,
            "total_characters": self.total_characters,
            "draft_eligible_characters": self.draft_eligible_characters,
            "temporarily_unavailable_characters": self.temporarily_unavailable_characters,
            "rarity_counts": {r: self.rarity_counts[r] for r in RARITY_TIERS},
            "artwork_available_count": self.artwork_available_count,
        }


@dataclass(frozen=True, slots=True)
class CollectionStatistics:
    """Public collection statistics (never exposes private import/ownership metrics)."""

    total_public_characters: int
    universe_counts: Mapping[str, int]
    rarity_counts: Mapping[str, int]
    universe_rarity_counts: Mapping[str, Mapping[str, int]]
    artwork_available_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_public_characters": self.total_public_characters,
            "universe_counts": dict(self.universe_counts),
            "rarity_counts": {r: self.rarity_counts.get(r, 0) for r in RARITY_TIERS},
            "universe_rarity_counts": {
                uid: {r: counts.get(r, 0) for r in RARITY_TIERS}
                for uid, counts in self.universe_rarity_counts.items()
            },
            "artwork_available_count": self.artwork_available_count,
        }


@dataclass(frozen=True, slots=True)
class CataloguePageResult:
    """Stable paginated snapshot for Character Browser screens."""

    items: tuple[PublicCharacterSummary, ...]
    page: int
    page_size: int
    total_pages: int
    total_matching: int
    has_prev: bool
    has_next: bool
    catalogue_version: str
    item_tokens: tuple[str, ...]

    def token_for(self, index: int) -> str | None:
        if 0 <= index < len(self.item_tokens):
            return self.item_tokens[index]
        return None


@dataclass(frozen=True, slots=True)
class _IndexedPublicEntry:
    summary: PublicCharacterSummary
    entry: CharacterEntry
    norm_name: str
    norm_version: str
    norm_full: str
    norm_aliases: tuple[str, ...]
    name_tokens: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _UniverseCatalogueIndex:
    universe: Universe
    dataset_version: str
    items: tuple[_IndexedPublicEntry, ...]
    by_id: Mapping[str, _IndexedPublicEntry]
    rarity_counts: Mapping[str, int]
    draft_eligible_count: int
    unavailable_count: int
    artwork_available_count: int


def _has_usable_artwork_ref(entry: CharacterEntry) -> bool:
    ref = (entry.image.url_or_ref or "").strip()
    if not ref:
        return False
    if entry.image.status is ImageValidationStatus.FAILED:
        return False
    return True


def _to_public_summary(
    universe: Universe,
    dataset_version: str,
    entry: CharacterEntry,
    record: DatasetRecord,
) -> PublicCharacterSummary:
    draft_eligible = bool(
        universe.active
        and record.status is RecordStatus.APPROVED
        and entry.status is EvaluationStatus.APPROVED
    )
    availability = (
        PublicAvailabilityStatus.DRAFT_ELIGIBLE
        if draft_eligible
        else PublicAvailabilityStatus.TEMPORARILY_UNAVAILABLE
    )
    usable_art = _has_usable_artwork_ref(entry)
    art = PublicArtworkRef(
        url_or_ref=entry.image.url_or_ref.strip() if usable_art else "",
        source_ref=entry.image.source_ref.strip() if usable_art else "",
        mime_type=entry.image.mime_type,
        width=entry.image.width,
        height=entry.image.height,
        checksum=entry.image.checksum,
        validation_status=entry.image.status.value,
        has_valid_ref=usable_art,
    )
    return PublicCharacterSummary(
        character_id=entry.character_id,
        name=entry.name,
        canonical_version=entry.canonical_version,
        aliases=entry.aliases,
        universe_id=universe.universe_id,
        universe_name=universe.name,
        universe_emoji=universe_emoji_for(universe.universe_id),
        rarity=entry.rarity,
        rarity_emoji=RARITY_EMOJIS.get(entry.rarity, "⚪"),
        availability=availability,
        draft_eligible=draft_eligible,
        dataset_version=dataset_version,
        artwork=art,
        description="",
    )


class CharacterBrowserService:
    """Authoritative, dataset-pinned public Character Browser backend."""

    def __init__(
        self,
        db: Any,
        *,
        dataset_kind: DatasetKind = DatasetKind.PRODUCTION,
    ) -> None:
        self._db = db
        self._dataset_kind = dataset_kind
        self._lock = threading.RLock()
        self._universe_cache: dict[str, _UniverseCatalogueIndex] = {}

    def invalidate_cache(self, universe_id: str | None = None) -> None:
        with self._lock:
            if universe_id is None:
                self._universe_cache.clear()
            else:
                self._universe_cache.pop(universe_id, None)

    def _get_universe_index(self, universe: Universe) -> _UniverseCatalogueIndex | None:
        dver = self._db.get_latest_published_version(
            universe.universe_id, kind=self._dataset_kind
        )
        if dver is None:
            with self._lock:
                self._universe_cache.pop(universe.universe_id, None)
            return None

        with self._lock:
            cached = self._universe_cache.get(universe.universe_id)
            if cached is not None and cached.dataset_version == dver:
                return cached

        pairs = self._db.list_published_dataset_entries(dver)
        indexed: list[_IndexedPublicEntry] = []
        rarity_counts: dict[str, int] = {r: 0 for r in RARITY_TIERS}
        draft_eligible_count = 0
        unavailable_count = 0
        artwork_available_count = 0

        for entry, rec in pairs:
            summary = _to_public_summary(universe, dver, entry, rec)
            norm_name = normalize_search_text(entry.name)
            norm_version = normalize_search_text(entry.canonical_version)
            norm_full = normalize_search_text(f"{entry.name} {entry.canonical_version}")
            norm_aliases = tuple(
                na for a in entry.aliases if (na := normalize_search_text(a))
            )
            tokens = tuple(
                dict.fromkeys(
                    t
                    for part in (norm_name, norm_version, *norm_aliases)
                    for t in part.split()
                    if t
                )
            )
            indexed.append(
                _IndexedPublicEntry(
                    summary=summary,
                    entry=entry,
                    norm_name=norm_name,
                    norm_version=norm_version,
                    norm_full=norm_full,
                    norm_aliases=norm_aliases,
                    name_tokens=tokens,
                )
            )
            if summary.rarity in rarity_counts:
                rarity_counts[summary.rarity] += 1
            if summary.draft_eligible:
                draft_eligible_count += 1
            else:
                unavailable_count += 1
            if summary.artwork.has_valid_ref:
                artwork_available_count += 1

        indexed.sort(key=lambda x: (x.norm_name, x.norm_version, x.summary.character_id))
        by_id = {item.summary.character_id: item for item in indexed}
        idx_obj = _UniverseCatalogueIndex(
            universe=universe,
            dataset_version=dver,
            items=tuple(indexed),
            by_id=MappingProxyType(by_id),
            rarity_counts=MappingProxyType(rarity_counts),
            draft_eligible_count=draft_eligible_count,
            unavailable_count=unavailable_count,
            artwork_available_count=artwork_available_count,
        )
        with self._lock:
            self._universe_cache[universe.universe_id] = idx_obj
        return idx_obj

    def _active_universe_indexes(
        self, *, universe_id: str | None = None
    ) -> list[_UniverseCatalogueIndex]:
        universes = self._db.list_eligible_universes(kind=self._dataset_kind)
        out: list[_UniverseCatalogueIndex] = []
        for u in universes:
            if universe_id is not None and u.universe_id != universe_id:
                continue
            idx = self._get_universe_index(u)
            if idx is not None:
                out.append(idx)
        out.sort(key=lambda i: (i.universe.name.casefold(), i.universe.universe_id))
        return out

    # ------------------------------------------------------------------
    # Universe & Collection Statistics Queries
    # ------------------------------------------------------------------

    def list_public_universes(self) -> tuple[PublicUniverseSummary, ...]:
        """Return all active, published public universes with dynamic counts."""
        indexes = self._active_universe_indexes()
        return tuple(
            PublicUniverseSummary(
                universe_id=idx.universe.universe_id,
                name=idx.universe.name,
                emoji=universe_emoji_for(idx.universe.universe_id),
                dataset_version=idx.dataset_version,
                total_characters=len(idx.items),
                draft_eligible_characters=idx.draft_eligible_count,
                temporarily_unavailable_characters=idx.unavailable_count,
                rarity_counts=idx.rarity_counts,
                artwork_available_count=idx.artwork_available_count,
            )
            for idx in indexes
        )

    def get_universe_summary(self, universe_id: str) -> PublicUniverseSummary | None:
        if not universe_id or not isinstance(universe_id, str):
            return None
        indexes = self._active_universe_indexes(universe_id=universe_id.strip())
        if not indexes:
            return None
        idx = indexes[0]
        return PublicUniverseSummary(
            universe_id=idx.universe.universe_id,
            name=idx.universe.name,
            emoji=universe_emoji_for(idx.universe.universe_id),
            dataset_version=idx.dataset_version,
            total_characters=len(idx.items),
            draft_eligible_characters=idx.draft_eligible_count,
            temporarily_unavailable_characters=idx.unavailable_count,
            rarity_counts=idx.rarity_counts,
            artwork_available_count=idx.artwork_available_count,
        )

    def list_eligible_catalogue_versions(self, universe_id: str) -> tuple[str, ...]:
        if not universe_id:
            return ()
        universes = {
            u.universe_id: u for u in self._db.list_eligible_universes(kind=self._dataset_kind)
        }
        if universe_id not in universes:
            return ()
        return self._db.list_published_versions(universe_id, kind=self._dataset_kind)

    def get_collection_statistics(
        self, *, universe_id: str | None = None
    ) -> CollectionStatistics:
        indexes = self._active_universe_indexes(universe_id=universe_id)
        total = 0
        art_total = 0
        universe_counts: dict[str, int] = {}
        rarity_totals: dict[str, int] = {r: 0 for r in RARITY_TIERS}
        universe_rarity: dict[str, Mapping[str, int]] = {}
        for idx in indexes:
            uid = idx.universe.universe_id
            cnt = len(idx.items)
            total += cnt
            art_total += idx.artwork_available_count
            universe_counts[uid] = cnt
            universe_rarity[uid] = dict(idx.rarity_counts)
            for r in RARITY_TIERS:
                rarity_totals[r] += idx.rarity_counts.get(r, 0)
        return CollectionStatistics(
            total_public_characters=total,
            universe_counts=MappingProxyType(universe_counts),
            rarity_counts=MappingProxyType(rarity_totals),
            universe_rarity_counts=MappingProxyType(
                {k: MappingProxyType(dict(v)) for k, v in universe_rarity.items()}
            ),
            artwork_available_count=art_total,
        )

    # ------------------------------------------------------------------
    # Filtering, Search, and Stable Snapshot Pagination
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_rarity(rarity: str | None) -> str | None:
        if rarity is None or rarity == "" or rarity.casefold() == "all":
            return None
        for tier in RARITY_TIERS:
            if tier.casefold() == rarity.strip().casefold():
                return tier
        raise ValueError(f"Unsupported rarity filter: {rarity!r}")

    @staticmethod
    def _match_rank(item: _IndexedPublicEntry, norm_q: str) -> int | None:
        if item.norm_name == norm_q:
            return 0
        if norm_q in item.norm_aliases:
            return 1
        if item.norm_full == norm_q:
            return 2
        if item.norm_name.startswith(norm_q):
            return 3
        if any(a.startswith(norm_q) for a in item.norm_aliases):
            return 4
        if any(t.startswith(norm_q) for t in item.name_tokens):
            return 5
        if norm_q in item.norm_name:
            return 6
        if any(norm_q in a for a in item.norm_aliases):
            return 7
        if norm_q in item.norm_version:
            return 8
        return None

    def _paginate(
        self,
        items: Sequence[PublicCharacterSummary],
        *,
        page: int,
        page_size: int,
        catalogue_version: str,
    ) -> CataloguePageResult:
        safe_size = max(1, min(int(page_size), MAX_PAGE_SIZE))
        total_matching = len(items)
        total_pages = max(1, (total_matching + safe_size - 1) // safe_size)
        safe_page = max(0, min(int(page), total_pages - 1))
        start = safe_page * safe_size
        chunk = tuple(items[start : start + safe_size])
        tokens = tuple(make_selection_token(catalogue_version, c.character_id) for c in chunk)
        return CataloguePageResult(
            items=chunk,
            page=safe_page,
            page_size=safe_size,
            total_pages=total_pages,
            total_matching=total_matching,
            has_prev=safe_page > 0,
            has_next=(safe_page + 1) < total_pages,
            catalogue_version=catalogue_version,
            item_tokens=tokens,
        )

    @staticmethod
    def _compute_catalogue_version(
        indexes: Sequence[_UniverseCatalogueIndex],
        *,
        universe_id: str | None,
        rarity: str | None,
        norm_query: str,
    ) -> str:
        scope = "combined" if universe_id is None else f"universe:{universe_id}"
        dataset_raw = f"scope:{scope}|" + "|".join(
            f"{i.universe.universe_id}:{i.dataset_version}" for i in indexes
        )
        context_raw = (
            f"{dataset_raw}::{universe_id or 'all'}::{rarity or 'all'}::{norm_query}"
        )
        dataset_digest = hashlib.sha256(dataset_raw.encode("utf-8")).hexdigest()[:12]
        context_digest = hashlib.sha256(context_raw.encode("utf-8")).hexdigest()[:12]
        # Prefix separates the immutable dataset snapshot from filter context so
        # detail lookups can reject stale catalogues without needing the caller's
        # original search filters.
        return f"ds{dataset_digest}:ctx{context_digest}"

    def browse_characters(
        self,
        *,
        universe_id: str | None = None,
        rarity: str | None = None,
        draft_eligible_only: bool = False,
        page: int = 0,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> CataloguePageResult:
        """Browse public published characters with deterministic ordering & snapshot pagination."""
        clean_rarity = self._validate_rarity(rarity)
        indexes = self._active_universe_indexes(universe_id=universe_id)
        matched: list[_IndexedPublicEntry] = []
        for idx in indexes:
            for item in idx.items:
                if clean_rarity is not None and item.summary.rarity != clean_rarity:
                    continue
                if draft_eligible_only and not item.summary.draft_eligible:
                    continue
                matched.append(item)
        matched.sort(key=lambda x: (x.norm_name, x.norm_version, x.summary.character_id))
        cat_ver = self._compute_catalogue_version(
            indexes, universe_id=universe_id, rarity=clean_rarity, norm_query=""
        )
        return self._paginate(
            [m.summary for m in matched],
            page=page,
            page_size=page_size,
            catalogue_version=cat_ver,
        )

    def search_characters(
        self,
        query: str,
        *,
        universe_id: str | None = None,
        rarity: str | None = None,
        draft_eligible_only: bool = False,
        page: int = 0,
        page_size: int = DEFAULT_PAGE_SIZE,
        max_results: int = MAX_SEARCH_RESULTS,
    ) -> CataloguePageResult:
        """Search public published characters with Unicode normalization & exact-first ranking."""
        bounded_query = str(query or "")[:MAX_SEARCH_QUERY_LENGTH]
        norm_q = normalize_search_text(bounded_query)
        if not norm_q:
            return self.browse_characters(
                universe_id=universe_id,
                rarity=rarity,
                draft_eligible_only=draft_eligible_only,
                page=page,
                page_size=page_size,
            )

        clean_rarity = self._validate_rarity(rarity)
        indexes = self._active_universe_indexes(universe_id=universe_id)
        ranked: list[tuple[int, str, str, str, PublicCharacterSummary]] = []
        for idx in indexes:
            for item in idx.items:
                if clean_rarity is not None and item.summary.rarity != clean_rarity:
                    continue
                if draft_eligible_only and not item.summary.draft_eligible:
                    continue
                rank = self._match_rank(item, norm_q)
                if rank is not None:
                    ranked.append(
                        (
                            rank,
                            item.norm_name,
                            item.norm_version,
                            item.summary.character_id,
                            item.summary,
                        )
                    )
        ranked.sort(key=lambda r: (r[0], r[1], r[2], r[3]))
        safe_max = max(1, min(int(max_results), MAX_SEARCH_RESULTS))
        top_items = [r[4] for r in ranked[:safe_max]]
        cat_ver = self._compute_catalogue_version(
            indexes, universe_id=universe_id, rarity=clean_rarity, norm_query=norm_q
        )
        return self._paginate(
            top_items,
            page=page,
            page_size=page_size,
            catalogue_version=cat_ver,
        )

    # ------------------------------------------------------------------
    # Individual Character Detail Lookup (Secure & Snapshot-Bound)
    # ------------------------------------------------------------------

    def get_character_detail(
        self,
        character_id: str,
        *,
        universe_id: str | None = None,
        expected_catalogue_version: str | None = None,
        selection_token: str | None = None,
    ) -> PublicCharacterDetail | None:
        """Fetch an allowlisted public character detail record, rejecting unpublished/stale refs."""
        if not character_id or not isinstance(character_id, str):
            return None
        if expected_catalogue_version is not None and selection_token is not None:
            expected_tok = make_selection_token(expected_catalogue_version, character_id)
            if selection_token != expected_tok:
                return None

        indexes = self._active_universe_indexes(universe_id=universe_id)
        if expected_catalogue_version is not None:
            expected_snapshot = expected_catalogue_version.split(":", 1)[0]
            if universe_id is None:
                # Legacy callers may omit the universe; accept a token from any
                # currently published catalogue snapshot.
                current_snapshots = {
                    self._compute_catalogue_version(
                        (idx,), universe_id=idx.universe.universe_id,
                        rarity=None, norm_query=""
                    ).split(":", 1)[0]
                    for idx in indexes
                }
                current_snapshots.add(
                    self._compute_catalogue_version(
                        indexes, universe_id=None, rarity=None, norm_query=""
                    ).split(":", 1)[0]
                )
                if expected_snapshot not in current_snapshots:
                    return None
            else:
                current_snapshot = self._compute_catalogue_version(
                    indexes, universe_id=universe_id, rarity=None, norm_query=""
                ).split(":", 1)[0]
                if expected_snapshot != current_snapshot:
                    # A page may span all active universes while the detail
                    # lookup is scoped to one universe. Accept the combined
                    # snapshot when every active dataset is unchanged.
                    all_indexes = self._active_universe_indexes()
                    combined_snapshot = self._compute_catalogue_version(
                        all_indexes, universe_id=None, rarity=None, norm_query=""
                    ).split(":", 1)[0]
                    if expected_snapshot != combined_snapshot:
                        return None
        for idx in indexes:
            found = idx.by_id.get(character_id)
            if found is not None:
                return PublicCharacterDetail(
                    summary=found.summary,
                    species=found.entry.species.value,
                    version_label=found.entry.canonical_version,
                    has_artwork=found.summary.artwork.has_valid_ref,
                )
        return None

    def get_internal_character_for_media(
        self, character_id: str, *, universe_id: str | None = None
    ) -> CharacterEntry | None:
        """Internal-only helper for artwork delivery of published public characters."""
        indexes = self._active_universe_indexes(universe_id=universe_id)
        for idx in indexes:
            found = idx.by_id.get(character_id)
            if found is not None:
                return found.entry
        return None
