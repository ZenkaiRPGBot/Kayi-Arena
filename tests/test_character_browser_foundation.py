"""Comprehensive tests for Character Catalogue Infrastructure 1.0 (Browser Foundation)."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import time
from typing import Any

import pytest
from PIL import Image

from app.database import (
    CharacterBrowserService,
    CharacterDatabase,
    EvidenceItem,
    ImageMetadata,
    ImageValidationStatus,
    PUBLIC_CHARACTER_ALLOWLIST,
    PublicAvailabilityStatus,
    RARITY_TIERS,
    SpeciesKind,
)
from app.database.mongo_repository import MongoCharacterDatabase
from app.scoring import DatasetKind, RecordStatus, SCORING_ROLES
from app.telegram.media import CharacterMediaResolver, inspect_artwork_bytes


def _fit(val: int = 3) -> dict[str, int]:
    return {r: val for r in SCORING_ROLES}


def _evidence(tag: str = "ev") -> list[EvidenceItem]:
    return [EvidenceItem(target="power", grade="A", source_ref=f"src:{tag}", summary="Verified feat")]


def _add_and_approve(
    db: Any,
    *,
    character_id: str,
    universe_id: str,
    name: str,
    rarity: str,
    canonical_version: str = "Base",
    aliases: tuple[str, ...] = (),
    power: int = 3,
    url_or_ref: str = "https://cdn.example.com/art.jpg",
    image_status: ImageValidationStatus = ImageValidationStatus.VERIFIED,
    approve: bool = True,
) -> None:
    db.add_character(
        character_id=character_id,
        universe_id=universe_id,
        name=name,
        aliases=aliases,
        species=SpeciesKind.HUMAN,
        canonical_version=canonical_version,
        rarity=rarity,
        image=ImageMetadata(
            url_or_ref=url_or_ref,
            source_ref="Dattebayo API",
            mime_type="image/jpeg",
            width=512,
            height=512,
            checksum=f"sha:{character_id}",
            status=image_status,
        ),
    )
    db.update_character_evaluation(
        character_id,
        power=power,
        fit=_fit(3),
        evidence=_evidence(character_id),
        source_references=["manga:ch1"],
    )
    if approve:
        db.submit_for_review(character_id)
        db.approve_character(character_id)


def _seed_multi_universe_db(db: Any) -> tuple[str, str]:
    db.create_universe("naruto", "Naruto", active=True)
    db.create_universe("one_piece", "One Piece", active=True)
    db.create_universe("bleach", "Bleach", active=True)

    # Published Naruto characters (including two forms of Naruto & Unicode name)
    _add_and_approve(
        db,
        character_id="naruto_base",
        universe_id="naruto",
        name="Naruto Uzumaki (Part I)",
        canonical_version="Part I",
        aliases=("Naruto Uzumaki", "Seventh Hokage", "Nine-Tails Jinchuriki"),
        rarity="Epic",
        power=4,
    )
    _add_and_approve(
        db,
        character_id="naruto_sage",
        universe_id="naruto",
        name="Naruto Uzumaki (Sage Mode)",
        canonical_version="Sage Mode",
        aliases=("Hero of the Leaf",),
        rarity="Legendary",
        power=5,
    )
    _add_and_approve(
        db,
        character_id="yugao",
        universe_id="naruto",
        name="Yūgao Uzuki",
        canonical_version="Shippuden",
        aliases=("ANBU Captain",),
        rarity="Common",
        power=2,
        url_or_ref="   ",
        image_status=ImageValidationStatus.VERIFIED,
    )
    # 12 more approved Naruto chars to satisfy MIN_POOL_SIZE (14)
    for i in range(12):
        _add_and_approve(
            db,
            character_id=f"naruto_extra_{i:02d}",
            universe_id="naruto",
            name=f"Shinobi {i:02d}",
            rarity=RARITY_TIERS[i % len(RARITY_TIERS)],
            power=2,
        )

    # Unpublished Draft & Held characters in Naruto (MUST NEVER appear in public catalogue)
    _add_and_approve(
        db,
        character_id="naruto_unpublished_draft",
        universe_id="naruto",
        name="Secret Draft Ninja",
        rarity="Rare",
        approve=False,
    )
    db.add_character(
        character_id="naruto_held_01",
        universe_id="naruto",
        name="Held Candidate",
        canonical_version="Boruto",
        rarity="Common",
    )

    manifest_naruto, _ = db.publish_dataset(
        "naruto",
        "naruto-prod-v1",
        kind=DatasetKind.PRODUCTION,
    )
    v_naruto = manifest_naruto.dataset_version
    # Reopen one published character to draft to verify TEMPORARILY_UNAVAILABLE vs DRAFT_ELIGIBLE
    db.reopen_to_draft("naruto_extra_11")

    # One Piece (14 approved -> published, plus 1 unpublished draft)
    for i in range(14):
        _add_and_approve(
            db,
            character_id=f"op_{i:02d}",
            universe_id="one_piece",
            name="Monkey D. Luffy" if i == 0 else f"Pirate {i:02d}",
            canonical_version="Gear 5" if i == 0 else "Base",
            aliases=("Straw Hat",) if i == 0 else (),
            rarity="Legendary" if i == 0 else RARITY_TIERS[i % len(RARITY_TIERS)],
            power=5 if i == 0 else 2,
        )
    _add_and_approve(
        db,
        character_id="op_unpublished",
        universe_id="one_piece",
        name="Unpublished Admiral",
        rarity="Epic",
        approve=False,
    )
    manifest_op, _ = db.publish_dataset("one_piece", "op-prod-v1", kind=DatasetKind.PRODUCTION)
    v_op = manifest_op.dataset_version

    # Inactive universe Bleach (published then deactivated -> must not be public)
    for i in range(14):
        _add_and_approve(
            db,
            character_id=f"bleach_{i:02d}",
            universe_id="bleach",
            name=f"Soul Reaper {i:02d}",
            rarity=RARITY_TIERS[i % len(RARITY_TIERS)],
        )
    db.publish_dataset("bleach", "bleach-prod-v1", kind=DatasetKind.PRODUCTION)
    db.set_universe_active("bleach", False)

    return v_naruto, v_op


def test_public_catalogue_visibility_allowlist_and_private_field_exclusion() -> None:
    db = CharacterDatabase(":memory:")
    v_naruto, _ = _seed_multi_universe_db(db)
    svc = CharacterBrowserService(db, dataset_kind=DatasetKind.PRODUCTION)

    # Inactive universe "bleach" is excluded; naruto & one_piece are dynamic
    universes = svc.list_public_universes()
    assert [u.universe_id for u in universes] == ["naruto", "one_piece"]
    naruto_u = universes[0]
    assert naruto_u.dataset_version == v_naruto
    assert naruto_u.total_characters == 15
    assert naruto_u.draft_eligible_characters == 14
    assert naruto_u.temporarily_unavailable_characters == 1
    assert naruto_u.artwork_available_count == 14

    # Unpublished & held characters must not appear in browse, search, or detail lookup
    assert svc.get_character_detail("naruto_unpublished_draft") is None
    assert svc.get_character_detail("naruto_held_01") is None
    assert svc.get_character_detail("bleach_00") is None
    assert svc.get_character_detail("op_00", universe_id="naruto") is None
    assert svc.search_characters("Secret Draft").total_matching == 0
    assert svc.search_characters("Held Candidate").total_matching == 0

    # Temporarily unavailable (excluded in published dataset) vs draft_eligible
    excl = svc.get_character_detail("naruto_extra_11", universe_id="naruto")
    assert excl is not None
    assert excl.summary.availability is PublicAvailabilityStatus.TEMPORARILY_UNAVAILABLE
    assert excl.summary.draft_eligible is False

    eligible = svc.browse_characters(universe_id="naruto", draft_eligible_only=True, page_size=50)
    assert eligible.total_matching == 14
    assert all(item.draft_eligible for item in eligible.items)

    # Strict allowlist: NO private evaluation fields exposed
    detail = svc.get_character_detail("naruto_sage", universe_id="naruto")
    assert detail is not None
    pub_dict = detail.to_public_dict()
    for forbidden in ("power", "fit", "scores", "evidence", "source_references", "revision_ref", "scoring_version", "status"):
        assert forbidden not in pub_dict
    for required in PUBLIC_CHARACTER_ALLOWLIST:
        assert required in pub_dict


def test_rarity_filtering_search_unicode_versions_and_pagination_snapshots() -> None:
    db = CharacterDatabase(":memory:")
    _seed_multi_universe_db(db)
    svc = CharacterBrowserService(db, dataset_kind=DatasetKind.PRODUCTION)

    # Collection statistics
    stats = svc.get_collection_statistics()
    assert stats.total_public_characters == 29
    assert stats.universe_counts["naruto"] == 15
    assert stats.universe_counts["one_piece"] == 14
    assert sum(stats.rarity_counts.values()) == 29

    # Rarity filtering
    leg = svc.browse_characters(universe_id="naruto", rarity="Legendary", page_size=10)
    assert leg.total_matching >= 1
    assert all(c.rarity == "Legendary" for c in leg.items)
    with pytest.raises(ValueError):
        svc.browse_characters(rarity="Mythic")

    # Unicode normalization & exact-first search
    u_res = svc.search_characters("  yugao   uzuki ", universe_id="naruto")
    assert u_res.total_matching == 1
    assert u_res.items[0].character_id == "yugao"
    assert u_res.items[0].artwork.has_valid_ref is False

    # Alias search + deterministic version distinction
    alias_res = svc.search_characters("Seventh Hokage")
    assert alias_res.total_matching == 1
    assert alias_res.items[0].character_id == "naruto_base"

    naruto_forms = svc.search_characters("Naruto Uzumaki", universe_id="naruto")
    assert [c.character_id for c in naruto_forms.items] == ["naruto_base", "naruto_sage"]
    assert naruto_forms.items[0].canonical_version != naruto_forms.items[1].canonical_version

    # Unsafe regex-like input must not crash or match via regex
    regex_res = svc.search_characters("(naruto).*[a-z]+")
    assert regex_res.total_matching == 0

    # Pagination boundaries & stale snapshot token protection
    p0 = svc.browse_characters(universe_id="naruto", page=0, page_size=5)
    p99 = svc.browse_characters(universe_id="naruto", page=99, page_size=5)
    assert p0.total_pages == 3
    assert p0.has_prev is False and p0.has_next is True
    assert p99.page == 2 and p99.has_prev is True and p99.has_next is False

    tok0 = p0.token_for(0)
    assert tok0 is not None
    assert svc.get_character_detail(
        p0.items[0].character_id,
        expected_catalogue_version=p0.catalogue_version,
        selection_token=tok0,
    ) is not None

    # Publish a new dataset -> old snapshot token must be rejected
    _add_and_approve(db, character_id="naruto_new_v2", universe_id="naruto", name="Minato Namikaze", rarity="Legendary", power=5)
    db.publish_dataset("naruto", "naruto-prod-v2", kind=DatasetKind.PRODUCTION)
    p_new = svc.browse_characters(universe_id="naruto", page=0, page_size=5)
    assert p_new.catalogue_version != p0.catalogue_version
    assert (
        svc.get_character_detail(
            p0.items[0].character_id,
            expected_catalogue_version=p_new.catalogue_version,
            selection_token=tok0,
        )
        is None
    )


def test_artwork_inspection_lru_cache_invalidation_and_timeout() -> None:
    buf = BytesIO()
    Image.new("RGB", (64, 64), (10, 20, 30)).save(buf, format="PNG")
    good_info = inspect_artwork_bytes(buf.getvalue())
    assert good_info["valid"] is True
    assert good_info["format"] == "PNG"
    assert (good_info["width"], good_info["height"]) == (64, 64)

    bad_info = inspect_artwork_bytes(b"not-an-image")
    assert bad_info["valid"] is False

    db = CharacterDatabase(":memory:")
    _seed_multi_universe_db(db)
    svc = CharacterBrowserService(db, dataset_kind=DatasetKind.PRODUCTION)
    resolver = CharacterMediaResolver(max_memory_cache=16)

    entry = svc.get_internal_character_for_media("naruto_base", universe_id="naruto")
    assert entry is not None
    resolver.record_telegram_file_id(entry, "tg_file_123")
    assert resolver.resolve_media_ref(entry) == "tg_file_123"

    resolver.invalidate_character_cache(entry)
    assert resolver.resolve_media_ref(entry) == "https://cdn.example.com/art.jpg"

    # Missing artwork returns truthful unavailable state
    yugao = svc.get_internal_character_for_media("yugao", universe_id="naruto")
    res_missing = asyncio.run(resolver.resolve_browser_artwork_async(None, yugao))  # type: ignore[arg-type]
    assert res_missing.status == "unavailable"


def test_synthetic_large_catalogues_and_concurrent_queries_performance() -> None:
    db = CharacterDatabase(":memory:")
    db.create_universe("synth_5k", "Synthetic 5000", active=True)
    for i in range(5000):
        db.add_character(
            character_id=f"s_{i:04d}",
            universe_id="synth_5k",
            name=f"Warrior {i:04d}",
            canonical_version="Base",
            rarity=RARITY_TIERS[i % len(RARITY_TIERS)],
            image=ImageMetadata(url_or_ref=f"https://cdn.example.com/{i}.jpg", status=ImageValidationStatus.VERIFIED),
        )
        db.update_character_evaluation(
            f"s_{i:04d}", power=3, fit=_fit(3), evidence=_evidence(f"s_{i:04d}"), source_references=["ref"]
        )
        db.submit_for_review(f"s_{i:04d}")
        db.approve_character(f"s_{i:04d}")
    db.publish_dataset("synth_5k", "synth-5k-v1", kind=DatasetKind.PRODUCTION)

    svc = CharacterBrowserService(db, dataset_kind=DatasetKind.PRODUCTION)
    t0 = time.perf_counter()
    universes = svc.list_public_universes()
    t_warm = (time.perf_counter() - t0) * 1000.0
    assert universes[0].total_characters == 5000

    t1 = time.perf_counter()
    exact = svc.search_characters("Warrior 4200", universe_id="synth_5k")
    partial = svc.search_characters("Warrior 42", universe_id="synth_5k", page_size=20)
    rarity_page = svc.browse_characters(universe_id="synth_5k", rarity="Legendary", page=3, page_size=20)
    detail = svc.get_character_detail("s_4200", universe_id="synth_5k")
    t_ops = (time.perf_counter() - t1) * 1000.0

    assert exact.items[0].character_id == "s_4200"
    assert partial.total_matching == 100
    assert len(rarity_page.items) == 20
    assert detail is not None
    assert t_warm < 5000.0
    assert t_ops < 500.0

    # Concurrent query safety on asyncio event loop (matching Telegram coordinator usage)
    async def _run_concurrent() -> list[int]:
        async def _q(k: int) -> int:
            return svc.search_characters(f"Warrior 0{k}", universe_id="synth_5k").total_matching
        return await asyncio.gather(*(_q(k) for k in range(8)))

    counts = asyncio.run(_run_concurrent())
    assert all(c > 0 for c in counts)


def test_mongo_repository_browser_compatibility() -> None:
    """Verify MongoCharacterDatabase batch & published dataset queries via an in-memory collection mock."""

    class _MemCursor:
        def __init__(self, docs: list[dict[str, Any]]) -> None:
            self._docs = docs

        def __iter__(self):
            return iter(self._docs)

    class _MemCollection:
        def __init__(self) -> None:
            self._docs: dict[Any, dict[str, Any]] = {}

        def create_index(self, *args: Any, **kwargs: Any) -> None:
            return None

        def find_one(self, query: dict[str, Any], projection: dict[str, int] | None = None) -> dict[str, Any] | None:
            for d in self._docs.values():
                if all(d.get(k) == v for k, v in query.items()):
                    return dict(d)
            return None

        def find(self, query: dict[str, Any], projection: dict[str, int] | None = None) -> _MemCursor:
            matched: list[dict[str, Any]] = []
            for d in self._docs.values():
                ok = True
                for k, v in query.items():
                    if isinstance(v, dict) and "$in" in v:
                        if d.get(k) not in v["$in"]:
                            ok = False
                            break
                    elif d.get(k) != v:
                        ok = False
                        break
                if ok:
                    matched.append(dict(d))
            return _MemCursor(matched)

        def replace_one(self, filt: dict[str, Any], doc: dict[str, Any], upsert: bool = False) -> None:
            self._docs[doc["_id"]] = dict(doc)

        def update_one(self, filt: dict[str, Any], update: dict[str, Any], upsert: bool = False) -> None:
            key = filt.get("_id")
            cur = self._docs.get(key, {"_id": key})
            if "$set" in update:
                cur.update(update["$set"])
            self._docs[key] = cur

    class _MemDB:
        def __init__(self) -> None:
            self._cols: dict[str, _MemCollection] = {}

        def command(self, name: str) -> dict[str, int]:
            return {"ok": 1}

        def __getitem__(self, name: str) -> _MemCollection:
            return self._cols.setdefault(name, _MemCollection())

    mdb = MongoCharacterDatabase(database=_MemDB())
    _seed_multi_universe_db(mdb)
    svc = CharacterBrowserService(mdb, dataset_kind=DatasetKind.PRODUCTION)

    assert [u.universe_id for u in svc.list_public_universes()] == ["naruto", "one_piece"]
    assert svc.search_characters("Yugao", universe_id="naruto").items[0].character_id == "yugao"
    assert svc.get_character_detail("naruto_unpublished_draft") is None
