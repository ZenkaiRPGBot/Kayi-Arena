"""One Piece Roster Balance & Pre-Publication Staging Validation Lab."""

from __future__ import annotations

import asyncio
import json
import math
import random
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.database import (
    CharacterBrowserService,
    CharacterDatabase,
    DEFAULT_RARITY_WEIGHTS,
    DatabaseError,
    IMPORT_FORMAT_VERSION,
    ImageMetadata,
    ImageValidationStatus,
    MongoCharacterDatabase,
    RARITY_TIERS,
    import_catalogue_batch,
    import_evaluation_batch,
)
from app.engine import CatalogEntry, MatchStatus, SeededDrawSource, assign_role, shuffle, skip_character, start_draft
from app.matches import MatchLifecycleStatus, MatchManager
from app.persistence import SqliteMatchStore
from app.resolution import MatchResolutionSuccess, resolve_completed_draft
from app.scoring import (
    DatasetKind,
    DatasetRecord,
    GoverningVersions,
    RatingInput,
    RecordStatus,
    SCORE_1_0_CONFIG,
    SCORING_ROLES,
    build_signed_manifest,
    classify_rarity_v02,
    score_record,
)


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


def _load_audited_one_piece() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    audit_dir = REPO_ROOT / "data" / "audit"
    eval_doc = json.loads((audit_dir / "one_piece_audited_candidate_dataset.json").read_text(encoding="utf-8"))
    val_doc = json.loads((audit_dir / "one_piece_audit_validation_report.json").read_text(encoding="utf-8"))
    return eval_doc["evaluations"], val_doc


ARTWORK_COMMIT = "b6e4493a76eba48a3e5497ed8d623dc3a4d8143a"


def _audit_artwork_manifests(candidate_ids: set[str]) -> dict[str, Any]:
    chk = subprocess.run(
        ["git", "cat-file", "-e", f"{ARTWORK_COMMIT}^{{commit}}"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    if chk.returncode != 0:
        raise RuntimeError(
            f"Required artwork manifest commit {ARTWORK_COMMIT} is missing; fetch 'content/one-piece-batch-001' before running."
        )
    commit = ARTWORK_COMMIT
    by_cid: dict[str, dict[str, Any]] = {}
    for b in ("001", "002", "003"):
        raw = subprocess.check_output(
            ["git", "show", f"{commit}:data/one_piece_batch_{b}_image_manifest.json"], cwd=REPO_ROOT
        )
        m = json.loads(raw.decode("utf-8"))
        for item in m.get("images", []):
            cid = item.get("candidate_id")
            if cid:
                by_cid[cid] = item

    tech_valid = missing = invalid = dup = id_verified = rights_cleared = 0
    seen_sha256: set[str] = set()
    for cid in sorted(candidate_ids):
        item = by_cid.get(cid)
        if not item:
            missing += 1
            continue
        sha = str(item.get("sha256") or "").strip()
        has_fields = (
            bool(str(item.get("image_url") or "").strip())
            and isinstance(item.get("width"), int)
            and item["width"] > 0
            and isinstance(item.get("height"), int)
            and item["height"] > 0
            and bool(sha)
        )
        if item.get("status") == "duplicate" or (sha and sha in seen_sha256):
            dup += 1
        elif (item.get("status") == "valid" or item.get("technical_validation") == "valid") and has_fields:
            tech_valid += 1
            seen_sha256.add(sha)
        elif item.get("status") == "missing":
            missing += 1
        else:
            invalid += 1
        if item.get("visual_identity_verification") == "verified":
            id_verified += 1
        if item.get("publication_permission") == "approved":
            rights_cleared += 1

    return {
        "source_commit": commit,
        "audited_candidates": len(candidate_ids),
        "technically_valid": tech_valid,
        "missing": missing,
        "invalid": invalid,
        "duplicates": dup,
        "visual_identity_verified": id_verified,
        "publication_rights_cleared": rights_cleared,
    }


def _compute_roster_diagnostics(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(candidates)
    pwr_dist = Counter(c["power"] for c in candidates)
    rar_dist = Counter(c["rarity"] for c in candidates)
    versatile_count = 0
    weak_count = 0
    peak_scores: list[int] = []
    role_stats: dict[str, Any] = {}

    for c in candidates:
        scored = score_record(RatingInput(character_id=c["character_id"], power=c["power"], fit=c["fit"]))
        peak = max(scored.scores.values())
        peak_scores.append(peak)
        if sum(1 for r in SCORING_ROLES if c["fit"][r] >= 3) >= 3:
            versatile_count += 1
        if c["power"] <= 2 and max(c["fit"].values()) <= 2:
            weak_count += 1

    by_tier: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in candidates:
        by_tier[c["rarity"]].append(c)
    active_w = sum(DEFAULT_RARITY_WEIGHTS[t] for t in by_tier if by_tier[t])

    for role in SCORING_ROLES:
        fits = [c["fit"][role] for c in candidates]
        scores = [
            score_record(RatingInput(character_id=c["character_id"], power=c["power"], fit=c["fit"])).scores[role]
            for c in candidates
        ]
        p_ge_3 = 0.0
        p_ge_4 = 0.0
        p_0 = 0.0
        for t, tchars in by_tier.items():
            if not tchars:
                continue
            tp = DEFAULT_RARITY_WEIGHTS[t] / active_w
            for c in tchars:
                if c["fit"][role] == 0:
                    p_0 += tp / len(tchars)
                if c["fit"][role] >= 3:
                    p_ge_3 += tp / len(tchars)
                if c["fit"][role] >= 4:
                    p_ge_4 += tp / len(tchars)
        role_stats[role] = {
            "fit_0_count": sum(1 for f in fits if f == 0),
            "fit_ge_3_count": sum(1 for f in fits if f >= 3),
            "fit_ge_4_count": sum(1 for f in fits if f >= 4),
            "mean_score": round(sum(scores) / n, 2),
            "rarity_weighted_p_fit_0": round(p_0, 4),
            "rarity_weighted_p_fit_ge_3": round(p_ge_3, 4),
            "rarity_weighted_p_fit_ge_4": round(p_ge_4, 4),
        }

    return {
        "count": n,
        "power_distribution": {str(k): pwr_dist[k] for k in sorted(pwr_dist)},
        "rarity_distribution": {t: rar_dist.get(t, 0) for t in RARITY_TIERS},
        "versatile_ge_3_roles_count": versatile_count,
        "weak_characters_count": weak_count,
        "mean_peak_score": round(sum(peak_scores) / n, 2),
        "role_stats": role_stats,
    }


def _run_staging_import_and_browser_checks(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    cat_payload = {
        "format_version": IMPORT_FORMAT_VERSION,
        "batch_type": "catalogue",
        "universe_id": "one_piece",
        "characters": [
            {
                "character_id": c["character_id"],
                "universe_id": "one_piece",
                "name": c["name"],
                "canonical_version": c["canonical_version"],
                "rarity": c["rarity"],
                "aliases": c["aliases"],
                "species": c["species"],
                "source_references": c["source_references"],
            }
            for c in candidates
        ],
    }
    eval_payload = {
        "format_version": IMPORT_FORMAT_VERSION,
        "batch_type": "evaluation",
        "universe_id": "one_piece",
        "evaluations": candidates,
    }

    # 1. SQLite staging + idempotency + rollback + Browser + MatchManager
    db = CharacterDatabase(":memory:")
    db.create_universe("one_piece", "One Piece", active=False)
    c1 = import_catalogue_batch(db, cat_payload)
    e1 = import_evaluation_batch(db, eval_payload)
    # Idempotency & duplicate-catalogue rejection checks
    dup_cat_rejected = False
    try:
        import_catalogue_batch(db, cat_payload)
    except DatabaseError as exc:
        dup_cat_rejected = (
            exc.code.value == "CHARACTER_EXISTS"
            and len(db.list_characters("one_piece")) == len(candidates)
        )
    e2 = import_evaluation_batch(db, eval_payload)

    # Atomic rollback check on invalid evaluation batch
    bad_eval = {
        "format_version": IMPORT_FORMAT_VERSION,
        "batch_type": "evaluation",
        "universe_id": "one_piece",
        "evaluations": [
            {**candidates[0], "power": 99},  # invalid power -> must roll back!
        ],
    }
    rollback_ok = False
    try:
        import_evaluation_batch(db, bad_eval)
    except DatabaseError:
        rollback_ok = db.get_character_entry(candidates[0]["character_id"]).power == candidates[0]["power"]

    # Browser before activation/publication -> 0 public universes
    browser = CharacterBrowserService(db, dataset_kind=DatasetKind.PRODUCTION)
    assert browser.list_public_universes() == ()

    # Approve & publish TEST dataset in isolated staging
    for c in candidates:
        cid = c["character_id"]
        db.update_image_metadata(
            cid,
            ImageMetadata(
                url_or_ref=f"https://example.invalid/{cid}.jpg",
                source_ref="staging_fixture",
                mime_type="image/jpeg",
                width=512,
                height=512,
                checksum=f"sha:{cid}",
                status=ImageValidationStatus.VERIFIED,
            ),
        )
        db.submit_for_review(cid)
        db.approve_character(cid)
    db.set_universe_active("one_piece", True)
    # Active but unpublished -> still hidden from Browser
    assert browser.list_public_universes() == ()
    manifest, health = db.publish_dataset("one_piece", "op-staging-v1", kind=DatasetKind.PRODUCTION)
    assert len(manifest.records) == len(candidates)

    pub_u = browser.list_public_universes()
    assert len(pub_u) == 1 and pub_u[0].total_characters == len(candidates)

    # Published but deactivated -> hidden again even after Browser indexed it
    db.set_universe_active("one_piece", False)
    assert browser.list_public_universes() == ()
    db.set_universe_active("one_piece", True)

    # End-to-end MatchManager + SqliteMatchStore historical snapshot
    async def _run_match() -> str:
        store = SqliteMatchStore(":memory:")
        mgr = MatchManager(db, dataset_kind=DatasetKind.PRODUCTION, store=store)
        ch = (await mgr.create_challenge(challenger_id="p1", chat_id="-1001", universe_id="one_piece", game_mode="ranked")).challenge
        assert ch is not None
        m = (await mgr.accept_challenge(challenge_id=ch.challenge_id, player_id="p2")).match
        assert m is not None
        roles_p1 = list(SCORING_ROLES)
        roles_p2 = list(SCORING_ROLES)
        i1 = i2 = 0
        while m.status is not MatchLifecycleStatus.COMPLETED:
            sn = m.draft_snapshot
            pid = sn.active_player_id
            assert pid is not None
            if sn.phase.value == "AWAITING_SHUFFLE":
                m = (await mgr.shuffle_match(match_id=m.match_id, player_id=pid, expected_revision=sn.revision)).match
                assert m is not None
                sn = m.draft_snapshot
            rl = roles_p1[i1] if pid == "p1" else roles_p2[i2]
            if pid == "p1":
                i1 += 1
            else:
                i2 += 1
            m = (await mgr.assign_match_role(match_id=m.match_id, player_id=pid, role=rl.title(), expected_revision=sn.revision)).match
            assert m is not None
        rec = store.get_historical_match(m.match_id)
        assert rec is not None and rec.dataset_version == "op-staging-v1"
        return m.match_id

    match_id = asyncio.run(_run_match())
    db.close()

    # 2. Isolated MongoDB staging fixture check (using add_character; import_*_batch is SQLite-only)
    from app.database.models import EvaluationStatus, EvidenceItem, SpeciesKind

    mdb = MongoCharacterDatabase(database=_MemDB())
    mdb.create_universe("one_piece", "One Piece", active=False)
    for c in candidates:
        cid = c["character_id"]
        mdb.add_character(
            character_id=cid,
            universe_id="one_piece",
            name=c["name"],
            aliases=tuple(c.get("aliases") or ()),
            species=SpeciesKind(c.get("species", SpeciesKind.HUMAN.value)),
            canonical_version=c["canonical_version"],
            rarity=c["rarity"],
            power=c["power"],
            fit=c["fit"],
            evidence=tuple(EvidenceItem.from_dict(e) for e in (c.get("evidence") or ())),
            source_references=tuple(c.get("source_references") or ()),
            image=ImageMetadata(
                url_or_ref=f"https://example.invalid/{cid}.jpg",
                source_ref="staging_fixture",
                mime_type="image/jpeg",
                width=512,
                height=512,
                checksum=f"sha:{cid}",
                status=ImageValidationStatus.VERIFIED,
            ),
            status=EvaluationStatus.DRAFT,
            revision_ref=str(c.get("revision_ref", "op-staging-1")),
        )
        mdb.submit_for_review(cid)
        mdb.approve_character(cid)
    mdb.set_universe_active("one_piece", True)
    m_manifest, _ = mdb.publish_dataset("one_piece", "op-mongo-staging-v1", kind=DatasetKind.PRODUCTION)
    m_browser = CharacterBrowserService(mdb, dataset_kind=DatasetKind.PRODUCTION)
    m_pub_u = m_browser.list_public_universes()
    assert len(m_pub_u) == 1 and m_pub_u[0].total_characters == len(candidates)
    mdb.close()

    return {
        "sqlite_first_import": {"catalogue": c1.imported_count, "evaluations": e1.imported_count},
        "sqlite_duplicate_catalogue_rejected": dup_cat_rejected,
        "sqlite_idempotent_evaluation_reimport": e2.imported_count,
        "rollback_atomic_ok": rollback_ok,
        "published_staging_version": manifest.dataset_version,
        "browser_public_count_when_active": pub_u[0].total_characters,
        "e2e_match_completed_id": match_id,
        "mongo_fixture_staged_and_published": {
            "characters": len(m_manifest.records),
            "browser_public_count": m_pub_u[0].total_characters,
            "dataset_version": m_manifest.dataset_version,
        },
    }


def _run_balance_simulations(candidates: list[dict[str, Any]], *, num_paired_seeds: int = 200) -> list[dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    records: dict[str, DatasetRecord] = {}
    for c in candidates:
        cid = c["character_id"]
        sc = score_record(RatingInput(character_id=cid, power=c["power"], fit=c["fit"]))
        expected_rarity = classify_rarity_v02(power=c["power"], role_fits=c["fit"], role_scores=sc.scores).final_rarity
        if c["rarity"] != expected_rarity:
            raise ValueError(f"RARITY-0.2 mismatch for {cid}: audited={c['rarity']!r}, computed={expected_rarity!r}")
        by_id[cid] = {**c, "scores": dict(sc.scores)}
        records[cid] = DatasetRecord(
            character_id=cid,
            power=sc.power,
            fit=dict(sc.fit),
            scores=dict(sc.scores),
            status=RecordStatus.APPROVED,
            revision_ref="op-staging",
            scoring_version=SCORE_1_0_CONFIG.version,
        )
    ordered = sorted(by_id.keys())
    catalog = tuple(CatalogEntry(character_id=cid, rarity_id=by_id[cid]["rarity"]) for cid in ordered)
    manifest = build_signed_manifest(
        dataset_version="op-balance-lab",
        kind=DatasetKind.PRODUCTION,
        config=SCORE_1_0_CONFIG,
        records=tuple(records[cid] for cid in ordered),
        governing_versions=GoverningVersions("UP-1.0", "ANCHOR-1.0", "CAL-1.0"),
        created_at="2026-11-29T00:00:00Z",
    )

    class _Reader:
        def load_manifest(self, dv: str) -> Any:
            return manifest

        def get_character(self, dv: str, cid: str) -> DatasetRecord:
            return records[cid]

    reader = _Reader()
    mean_by_role = {r: sum(by_id[cid]["scores"][r] for cid in ordered) / len(ordered) for r in SCORING_ROLES}

    def _pick(snap: Any, pid: str, pol: str, rng: random.Random) -> tuple[str, str | None]:
        rem = snap.remaining_roles()[pid]
        cid = snap.held_character.character_id
        ch = by_id[cid]
        if pol == "random":
            return ("assign", rng.choice(rem))
        scores = {r: float(ch["scores"][r.lower()]) for r in rem}
        best_r = max(rem, key=lambda r: (scores[r], r))
        if pol != "ev_no_skip" and snap.can_skip() and scores[best_r] < (44.0 if snap.skips_remaining[pid] == 2 else 40.0):
            return ("skip", None)
        if pol == "greedy":
            return ("assign", best_r)
        other = [p for p in snap.players if p != pid][0]
        opp_team = snap.teams[other]
        vals = {}
        for r in rem:
            ov = scores[r]
            if r in opp_team:
                opv = float(by_id[opp_team[r]]["scores"][r.lower()])
                m = ov - opv
                if pol == "counter":
                    vals[r] = (100.0 - 0.25 * m) if m > 0 else (50.0 if m == 0 else 0.5 * m)
                else:
                    vals[r] = (1.0 if m > 0 else (0.5 if m == 0 else 0.0)) + 0.002 * m
            else:
                vals[r] = 0.5 + 0.015 * (ov - mean_by_role[r.lower()])
        return ("assign", max(rem, key=lambda r: (vals[r], scores[r], r)))

    pairings = [
        ("EV_vs_RANDOM", "ev", "random"),
        ("GREEDY_vs_RANDOM", "greedy", "random"),
        ("EV_vs_GREEDY", "ev", "greedy"),
        ("COUNTER_vs_GREEDY", "counter", "greedy"),
        ("SKIP_EV_vs_NO_SKIP", "ev", "ev_no_skip"),
    ]
    out_rows: list[dict[str, Any]] = []
    tier_totals = Counter(c.rarity_id for c in catalog)

    for label, p1, p2 in pairings:
        wins = losses = draws = healer_both_0 = p1_skips = p2_skips = 0
        s1_sum = s2_sum = 0
        seed_scores: list[float] = []
        first_mover_wins = second_mover_wins = 0.0
        first_mover_games = second_mover_games = 0
        empties = Counter()
        for i in range(num_paired_seeds):
            seed = 40_000 + i
            pair_sum = 0.0
            for flip in (False, True):
                ds_src = SeededDrawSource(seed=seed)
                rng_a = random.Random(seed * 23 + (2 if flip else 1))
                rng_b = random.Random(seed * 23 + (1 if flip else 2))
                snap = start_draft(
                    match_id=f"op-{label}-{seed}-{int(flip)}",
                    players=("A", "B"),
                    universe_id="one_piece",
                    mode="ranked",
                    catalog=catalog,
                    rarity_weights=DEFAULT_RARITY_WEIGHTS,
                    dataset_version="op-balance-lab",
                    draw_source=ds_src,
                ).snapshot
                p1_is_first = snap.starting_player_id == ("A" if not flip else "B")
                while snap.status is MatchStatus.ACTIVE:
                    act_p = snap.active_player_id
                    assert act_p is not None
                    snap = shuffle(snap, player_id=act_p, expected_revision=snap.revision, draw_source=ds_src).snapshot
                    pol = (p1 if act_p == "A" else p2) if not flip else (p2 if act_p == "A" else p1)
                    at, rl = _pick(snap, act_p, pol, rng_a if act_p == "A" else rng_b)
                    if at == "skip" and snap.can_skip():
                        snap = skip_character(snap, player_id=act_p, expected_revision=snap.revision).snapshot
                    else:
                        snap = assign_role(snap, player_id=act_p, role=rl or snap.remaining_roles()[act_p][0], expected_revision=snap.revision).snapshot
                assigned_tiers = Counter(
                    by_id[cid]["rarity"]
                    for team in snap.teams.values()
                    for cid in team.values()
                )
                for t, tot in tier_totals.items():
                    if assigned_tiers[t] >= tot:
                        empties[t] += 1
                res = resolve_completed_draft(snap, reader)
                assert isinstance(res, MatchResolutionSuccess)
                if by_id[snap.teams["A"]["Healer"]]["fit"]["healer"] == 0 and by_id[snap.teams["B"]["Healer"]]["fit"]["healer"] == 0:
                    healer_both_0 += 1
                ska = 2 - snap.skips_remaining["A"]
                skb = 2 - snap.skips_remaining["B"]
                p1_skips += ska if not flip else skb
                p2_skips += skb if not flip else ska
                s1_sum += res.summary.total_player_1 if not flip else res.summary.total_player_2
                s2_sum += res.summary.total_player_2 if not flip else res.summary.total_player_1
                ov = res.outcome.value
                if p1_is_first:
                    first_mover_games += 1
                else:
                    second_mover_games += 1
                if ov == "draw":
                    draws += 1
                    pair_sum += 0.5
                    if p1_is_first:
                        first_mover_wins += 0.5
                    else:
                        second_mover_wins += 0.5
                elif (ov == "player_1_win" and not flip) or (ov == "player_2_win" and flip):
                    wins += 1
                    pair_sum += 1.0
                    if p1_is_first:
                        first_mover_wins += 1.0
                    else:
                        second_mover_wins += 1.0
                else:
                    losses += 1
            seed_scores.append(pair_sum / 2.0)

        total = 2 * num_paired_seeds
        mean_e = sum(seed_scores) / num_paired_seeds
        var_e = sum((x - mean_e) ** 2 for x in seed_scores) / max(1, num_paired_seeds - 1)
        se = math.sqrt(var_e / num_paired_seeds)
        out_rows.append(
            {
                "label": label,
                "matches": total,
                "wins": wins,
                "losses": losses,
                "draws": draws,
                "expected_score": round(mean_e, 4),
                "paired_95_ci": [round(mean_e - 1.96 * se, 4), round(mean_e + 1.96 * se, 4)],
                "seat1_wr": round(first_mover_wins / max(1, first_mover_games), 4),
                "seat2_wr": round(second_mover_wins / max(1, second_mover_games), 4),
                "p1_mean_score": round(s1_sum / total, 2),
                "p2_mean_score": round(s2_sum / total, 2),
                "p1_mean_skips": round(p1_skips / total, 3),
                "p2_mean_skips": round(p2_skips / total, 3),
                "healer_both_fit0_rate": round(healer_both_0 / total, 4),
                "tier_depletion_rate": {t: round(empties[t] / total, 4) for t in RARITY_TIERS},
            }
        )
    return out_rows


def main() -> None:
    t0 = time.perf_counter()
    candidates, val_doc = _load_audited_one_piece()
    diagnostics = _compute_roster_diagnostics(candidates)
    artwork = _audit_artwork_manifests({c["character_id"] for c in candidates})
    staging = _run_staging_import_and_browser_checks(candidates)
    failed_gates: list[str] = []
    if not staging["sqlite_duplicate_catalogue_rejected"]:
        failed_gates.append("sqlite_duplicate_catalogue_rejected")
    if not staging["rollback_atomic_ok"]:
        failed_gates.append("rollback_atomic_ok")
    if staging["sqlite_idempotent_evaluation_reimport"] != len(candidates):
        failed_gates.append("sqlite_idempotent_evaluation_reimport")
    if staging["browser_public_count_when_active"] != len(candidates):
        failed_gates.append("browser_public_count_when_active")
    if artwork["technically_valid"] != len(candidates) or artwork["duplicates"] != 0:
        failed_gates.append("artwork_technical_validation")
    if failed_gates:
        print(f"Staging validation failed gates: {', '.join(failed_gates)}", file=sys.stderr)
        sys.exit(1)
    sims = _run_balance_simulations(candidates, num_paired_seeds=200)
    elapsed = round(time.perf_counter() - t0, 2)

    out = {
        "runtime_seconds": elapsed,
        "dataset_boundaries": {
            "original_draft_roster": 183,
            "audited_candidate_roster": len(candidates),
            "held_excluded": 5,
            "corrections_applied": 9,
        },
        "diagnostics": diagnostics,
        "artwork_audit": artwork,
        "staging_validation": staging,
        "balance_simulations": sims,
    }
    out_path = REPO_ROOT / "data" / "audit" / "one_piece_staging_validation_results.json"
    out_path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Completed One Piece staging lab in {elapsed}s")
    print("Rarity dist (178):", json.dumps(diagnostics["rarity_distribution"]))
    print("Healer stats:", json.dumps(diagnostics["role_stats"]["healer"]))
    print("Artwork:", json.dumps(artwork))
    print("Staging:", json.dumps(staging))
    for s in sims:
        print(" ", s["label"], f"W/L/D={s['wins']}/{s['losses']}/{s['draws']}", f"exp={s['expected_score']}", f"CI={s['paired_95_ci']}", f"HealerFit0={s['healer_both_fit0_rate']}", f"depl={s['tier_depletion_rate']}")


if __name__ == "__main__":
    main()
