"""Tests for the One Piece artwork collector's review-preservation rules."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any

import pytest

from scripts import collect_one_piece_artwork as collector

CID = "one_piece_test_character"
TITLE = "Test Character"


def _write_manifest(path: Path, entry: dict[str, Any]) -> None:
    path.write_text(
        json.dumps(
            {"universe_id": "one_piece", "total_characters": 1, "entries": [entry]},
            indent=2,
        ),
        encoding="utf-8",
    )


def _previous_entry(**overrides: Any) -> dict[str, Any]:
    entry = {
        "character_id": CID,
        "name": TITLE,
        "canonical_incarnation": collector.DEFAULT_INCARNATION,
        "candidate_image_url": "https://static.wikia.nocookie.net/onepiece/images/x/test.png",
        "width": 800,
        "height": 1200,
        "mime_type": "image/png",
        "checksum": "aaaa",
        "technical_validation_status": "technically_valid_candidate",
        "identity_verification_status": "verified",
        "incarnation_verification_status": "verified",
        "appropriate_visual_representation": True,
        "verification_notes": "Reviewed by hand.",
        "usage_rights_status": "unresolved_wiki_fair_use_pending_owner_clearance",
        "usage_permission_cleared": False,
        "publication_cleared": False,
        "telegram_caching_status": "not_cached",
    }
    entry.update(overrides)
    return entry


@pytest.fixture()
def collector_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    dataset_path = tmp_path / "dataset.json"
    dataset_path.write_text(
        json.dumps(
            {
                "evaluations": [
                    {
                        "character_id": CID,
                        "name": TITLE,
                        "power": 3,
                        "fit": {},
                        "rarity": "Rare",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    manifest_path = tmp_path / "manifest.json"
    monkeypatch.setattr(collector, "DATASET_PATH", dataset_path)
    monkeypatch.setattr(collector, "MANIFEST_OUT", manifest_path)
    monkeypatch.setattr(
        collector,
        "_batch_metadata_map",
        lambda: ({CID: TITLE}, {}),
    )
    monkeypatch.setattr(
        collector,
        "_verify_image_accessible",
        lambda url, timeout=10.0: (True, 200, "image/webp"),
    )
    monkeypatch.setattr(
        collector,
        "_probe_image_bytes",
        lambda url, timeout=30.0: ("aaaa", 800, 1200, "image/png", 200),
    )
    monkeypatch.setattr(collector, "_contact_sheet_html", lambda manifest: "")
    monkeypatch.setattr(collector, "CONTACT_SHEET_OUT", tmp_path / "sheet.html")

    def fake_fetch(params: dict[str, Any]) -> dict[str, Any]:
        if params.get("prop") == "pageimages|info":
            return {
                "query": {
                    "pages": {
                        "1": {
                            "title": TITLE,
                            "pageimage": "test.png",
                            "original": {
                                "source": "https://static.wikia.nocookie.net/onepiece/images/x/test.png",
                                "width": 800,
                                "height": 1200,
                            },
                        }
                    }
                }
            }
        return {
            "query": {
                "pages": {
                    "2": {"title": "File:test.png", "imageinfo": [{"width": 800, "height": 1200, "mime": "image/png"}]}
                }
            }
        }

    monkeypatch.setattr(collector, "_fetch_json", fake_fetch)
    return manifest_path


def test_unreadable_manifest_aborts_instead_of_overwriting(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    collector_env.write_text("{not json", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Cannot read existing artwork manifest"):
        collector.collect_one_piece_artwork(offline=False)


def test_missing_previously_reviewed_character_aborts_before_write(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = json.dumps(
        {
            "universe_id": "one_piece",
            "total_characters": 1,
            "entries": [_previous_entry(), _previous_entry(character_id="other")],
        }
    )
    collector_env.write_text(before, encoding="utf-8")

    with pytest.raises(RuntimeError, match="previously reviewed characters"):
        collector.collect_one_piece_artwork(offline=False)

    # The reviewed artifacts are untouched.
    assert collector_env.read_text(encoding="utf-8") == before


def test_duplicate_audited_character_id_aborts_before_write(
    collector_env: Path,
) -> None:
    before = json.dumps(
        {
            "universe_id": "one_piece",
            "total_characters": 1,
            "entries": [_previous_entry()],
        }
    )
    collector_env.write_text(before, encoding="utf-8")
    dataset_path = collector.DATASET_PATH
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    dataset["evaluations"].append(dict(dataset["evaluations"][0]))
    dataset_path.write_text(json.dumps(dataset), encoding="utf-8")

    with pytest.raises(RuntimeError, match="repeats character ids"):
        collector.collect_one_piece_artwork(offline=False)

    assert collector_env.read_text(encoding="utf-8") == before


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_replacing_the_manifest_preserves_its_file_mode(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(collector_env, _previous_entry())
    os.chmod(collector_env, 0o640)

    collector.collect_one_piece_artwork(offline=False)

    assert stat.S_IMODE(collector_env.stat().st_mode) == 0o640


def test_changed_bytes_discard_prior_review(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(collector_env, _previous_entry())
    monkeypatch.setattr(
        collector, "_probe_image_bytes", lambda url, timeout=30.0: ("bbbb", 800, 1200, "image/png", 200)
    )

    collector.collect_one_piece_artwork(offline=False)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["checksum_recheck_status"] == "bytes_changed"
    assert entry["identity_verification_status"] == "unreviewed"
    assert entry["incarnation_verification_status"] == "unreviewed"
    assert entry.get("verification_notes") in (None, "")


def test_failed_checksum_fetch_keeps_prior_review(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(collector_env, _previous_entry())
    monkeypatch.setattr(
        collector, "_probe_image_bytes", lambda url, timeout=30.0: None
    )

    collector.collect_one_piece_artwork(offline=False)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["checksum_recheck_status"] == "unavailable_kept_prior_checksum"
    assert entry["checksum"] == "aaaa"
    assert entry["identity_verification_status"] == "verified"
    assert entry["verification_notes"] == "Reviewed by hand."


def test_confirmed_recheck_preserves_an_operator_cleared_checksum_review(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(
        collector_env, _previous_entry(checksum_review_required=False)
    )
    monkeypatch.setattr(
        collector,
        "_probe_image_bytes",
        lambda url, timeout=30.0: ("aaaa", 800, 1200, "image/png", 200),
    )

    collector.collect_one_piece_artwork(offline=False)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["checksum_recheck_status"] == "confirmed"
    # A completed digest review is recorded in the manifest; a matching fetch
    # alone must not re-flag the bytes.
    assert not entry.get("checksum_review_required")


def test_confirmed_recheck_keeps_an_unreviewed_baseline_flag(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(collector_env, _previous_entry(checksum_review_required=True))
    monkeypatch.setattr(
        collector,
        "_probe_image_bytes",
        lambda url, timeout=30.0: ("aaaa", 800, 1200, "image/png", 200),
    )

    collector.collect_one_piece_artwork(offline=False)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["checksum_recheck_status"] == "confirmed"
    assert entry["checksum_review_required"] is True


def test_confirmed_checksum_keeps_review_but_not_stale_incarnation_approval(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(collector_env, _previous_entry(canonical_incarnation="Manga canon"))
    monkeypatch.setattr(
        collector, "_probe_image_bytes", lambda url, timeout=30.0: ("aaaa", 800, 1200, "image/png", 200)
    )

    collector.collect_one_piece_artwork(offline=False)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["checksum_recheck_status"] == "confirmed"
    assert entry["identity_verification_status"] == "verified"
    assert entry["incarnation_verification_status"] == "unreviewed"
    assert entry["appropriate_visual_representation"] is None


def test_missing_image_observation_keeps_prior_review(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(collector_env, _previous_entry())

    def page_without_image(params: dict[str, Any]) -> dict[str, Any]:
        return {"query": {"pages": {"1": {"title": TITLE}}}}

    monkeypatch.setattr(collector, "_fetch_json", page_without_image)
    monkeypatch.setattr(
        collector, "_probe_image_bytes", lambda url, timeout=30.0: ("aaaa", 800, 1200, "image/png", 200)
    )

    collector.collect_one_piece_artwork(offline=False)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["candidate_image_url"] == "https://static.wikia.nocookie.net/onepiece/images/x/test.png"
    assert entry["identity_verification_status"] == "verified"
    assert entry["checksum"] == "aaaa"
    assert "checksum_recheck_status" not in entry


def test_non_list_entries_aborts_instead_of_overwriting(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    collector_env.write_text(
        json.dumps({"entries": {CID: _previous_entry()}}), encoding="utf-8"
    )
    with pytest.raises(RuntimeError, match="no list 'entries'"):
        collector.collect_one_piece_artwork(offline=False)


def test_checksum_download_rejects_urls_outside_the_image_cdn() -> None:
    assert collector._is_allowed_image_url("https://static.wikia.nocookie.net/a.png")
    assert not collector._is_allowed_image_url("http://static.wikia.nocookie.net/a.png")
    assert not collector._is_allowed_image_url("https://evil.example.org/a.png")
    assert not collector._is_allowed_image_url("https://[broken/a.png")
    assert collector._download_sha256("https://evil.example.org/a.png") is None


def test_confirmed_recheck_lifts_checksum_block_but_not_incarnation_block(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(
        collector_env,
        _previous_entry(
            publication_cleared=True,
            publication_blocked_reason="checksum_unavailable",
            incarnation_verification_status="verified",
        ),
    )
    monkeypatch.setattr(
        collector, "_probe_image_bytes", lambda url, timeout=30.0: ("aaaa", 800, 1200, "image/png", 200)
    )

    collector.collect_one_piece_artwork(offline=False)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["checksum_recheck_status"] == "confirmed"
    assert "publication_blocked_reason" not in entry


def test_unreviewed_incarnation_keeps_publication_blocked(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(
        collector_env,
        _previous_entry(
            publication_cleared=True,
            incarnation_verification_status="unreviewed",
        ),
    )
    monkeypatch.setattr(
        collector, "_probe_image_bytes", lambda url, timeout=30.0: ("aaaa", 800, 1200, "image/png", 200)
    )

    collector.collect_one_piece_artwork(offline=False)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["publication_blocked_reason"] == "incarnation_unverified"
    assert entry["publication_cleared"] is True


def test_duplicate_character_ids_abort_instead_of_overwriting(
    collector_env: Path,
) -> None:
    collector_env.write_text(
        json.dumps(
            {
                "entries": [
                    _previous_entry(identity_verification_status="verified"),
                    _previous_entry(identity_verification_status="unreviewed"),
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="duplicate character_id"):
        collector.collect_one_piece_artwork(offline=False)


def test_successful_recheck_replaces_a_prior_technical_failure(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(
        collector_env,
        _previous_entry(technical_validation_status="inaccessible_url"),
    )
    monkeypatch.setattr(
        collector, "_probe_image_bytes", lambda url, timeout=30.0: ("aaaa", 800, 1200, "image/png", 200)
    )
    collector.collect_one_piece_artwork(offline=False)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["checksum_recheck_status"] == "confirmed"
    assert entry["technical_validation_status"] == "technically_valid_candidate"
    manifest = json.loads(collector_env.read_text(encoding="utf-8"))
    assert manifest["technically_valid_candidates"] == 1


def test_observation_failure_keeps_a_manual_publication_hold(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(
        collector_env,
        _previous_entry(
            publication_cleared=True,
            publication_blocked_reason="owner_hold",
            incarnation_verification_status="verified",
        ),
    )

    def page_without_image(params: dict[str, Any]) -> dict[str, Any]:
        return {"query": {"pages": {"1": {"title": TITLE}}}}

    monkeypatch.setattr(collector, "_fetch_json", page_without_image)
    collector.collect_one_piece_artwork(offline=False)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["publication_blocked_reason"] == "owner_hold"


def test_byte_change_evidence_survives_a_later_confirmed_rerun(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(collector_env, _previous_entry())
    monkeypatch.setattr(
        collector, "_probe_image_bytes", lambda url, timeout=30.0: ("bbbb", 800, 1200, "image/png", 200)
    )
    collector.collect_one_piece_artwork(offline=False)

    first = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert first["checksum_recheck_status"] == "bytes_changed"
    assert first["checksum_changed_since_review"] is True
    assert first["checksum"] == "bbbb"

    # A second run sees the same bytes, but the change still predates any review.
    collector.collect_one_piece_artwork(offline=False)
    second = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert second["checksum_recheck_status"] == "confirmed"
    assert second["checksum_changed_since_review"] is True
    assert second["identity_verification_status"] == "unreviewed"


def test_failed_download_keeps_a_manual_publication_hold(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(
        collector_env,
        _previous_entry(
            publication_cleared=True,
            publication_blocked_reason="manual_owner_hold",
            incarnation_verification_status="verified",
        ),
    )
    monkeypatch.setattr(
        collector, "_probe_image_bytes", lambda url, timeout=30.0: None
    )
    collector.collect_one_piece_artwork(offline=False)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["publication_blocked_reason"] == "manual_owner_hold"


def test_offline_run_drops_an_off_cdn_retained_url(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(
        collector_env,
        _previous_entry(candidate_image_url="https://evil.example.org/stale.png"),
    )
    collector.collect_one_piece_artwork(offline=True)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["candidate_image_url"] == ""
    assert entry["rejected_candidate_image_url"] == "https://evil.example.org/stale.png"
    assert entry["technical_validation_status"] == "disallowed_image_host"


def test_first_checksum_is_recorded_as_a_baseline_not_a_change(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(collector_env, _previous_entry(checksum=""))
    monkeypatch.setattr(
        collector,
        "_probe_image_bytes",
        lambda url, timeout=30.0: ("dddd", 800, 1200, "image/png", 200),
    )
    collector.collect_one_piece_artwork(offline=False)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["checksum"] == "dddd"
    assert entry["checksum_recheck_status"] == "baseline_recorded"
    assert "checksum_changed_since_review" not in entry
    assert entry["identity_verification_status"] == "verified"
    assert entry["checksum_review_required"] is True


def test_legacy_sha256_field_is_used_for_the_checksum_recheck(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    previous = _previous_entry(checksum="")
    previous.pop("checksum")
    previous["sha256"] = "aaaa"
    _write_manifest(collector_env, previous)
    monkeypatch.setattr(
        collector,
        "_probe_image_bytes",
        lambda url, timeout=30.0: ("aaaa", 800, 1200, "image/png", 200),
    )
    collector.collect_one_piece_artwork(offline=False)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["checksum"] == "aaaa"
    assert entry["checksum_recheck_status"] == "confirmed"
    assert not entry.get("checksum_review_required")
    assert not entry.get("checksum_changed_since_review")


def test_decoded_get_is_valid_even_when_head_fails(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Start from a failed verdict so a retained status cannot satisfy this test.
    _write_manifest(
        collector_env,
        _previous_entry(
            technical_validation_status="inaccessible_url",
            width=111,
            height=222,
        ),
    )
    monkeypatch.setattr(
        collector,
        "_verify_image_accessible",
        lambda url, timeout=10.0: (False, 503, ""),
    )
    collector.collect_one_piece_artwork(offline=False)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    # The decoded GET supplied both the verdict and the dimensions.
    assert entry["technical_validation_status"] == "technically_valid_candidate"
    assert (entry["width"], entry["height"]) == (800, 1200)


def test_correctly_matched_incarnation_is_not_downgraded(collector_env: Path) -> None:
    _write_manifest(
        collector_env,
        _previous_entry(
            publication_cleared=True,
            incarnation_verification_status="correctly_matched",
        ),
    )
    collector.collect_one_piece_artwork(offline=True)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert "publication_blocked_reason" not in entry


def test_incarnation_change_keeps_an_independent_manual_hold(
    collector_env: Path,
) -> None:
    _write_manifest(
        collector_env,
        _previous_entry(
            canonical_incarnation="A different incarnation",
            publication_cleared=True,
            publication_blocked_reason="owner_hold",
            incarnation_verification_status="verified",
        ),
    )
    collector.collect_one_piece_artwork(offline=True)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["publication_blocked_reason"] == "owner_hold"
    assert entry["incarnation_verification_status"] == "unreviewed"


def test_manifest_edit_during_collection_aborts(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(collector_env, _previous_entry())

    def _probe_and_edit(url: str, timeout: float = 30.0) -> tuple[str, int, int, str]:
        _write_manifest(
            collector_env, _previous_entry(identity_verification_status="unreviewed")
        )
        return ("aaaa", 800, 1200, "image/png", 200)

    monkeypatch.setattr(collector, "_probe_image_bytes", _probe_and_edit)
    with pytest.raises(RuntimeError, match="changed during collection"):
        collector.collect_one_piece_artwork(offline=False)


def test_override_records_the_candidate_it_replaces(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_url = "https://static.wikia.nocookie.net/onepiece/images/x/manga.png"
    new_url = "https://static.wikia.nocookie.net/onepiece/images/x/anime.png"
    monkeypatch.setitem(
        collector.MANUAL_IMAGE_OVERRIDES,
        CID,
        {
            "candidate_image_url": new_url,
            "width": 400,
            "height": 600,
            "mime_type": "image/webp",
        },
    )
    _write_manifest(collector_env, _previous_entry(candidate_image_url=old_url))
    monkeypatch.setattr(
        collector,
        "_verify_image_accessible",
        lambda url: (url == new_url, 200, "image/webp"),
    )
    monkeypatch.setattr(
        collector, "_probe_image_bytes", lambda url, timeout=30.0: ("cccc", 400, 600, "image/webp", 200)
    )
    collector.collect_one_piece_artwork(offline=False)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["candidate_image_url"] == new_url
    assert entry["replaced_candidate_image_url"] == old_url
    assert entry["width"] == 400 and entry["height"] == 600


def test_wiki_replacement_records_the_previous_candidate(
    collector_env: Path,
) -> None:
    old_url = "https://static.wikia.nocookie.net/onepiece/images/x/old.png"
    _write_manifest(collector_env, _previous_entry(candidate_image_url=old_url))
    collector.collect_one_piece_artwork(offline=False)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["candidate_image_url"].endswith("/x/test.png")
    assert entry["replaced_candidate_image_url"] == old_url


def test_failed_replacement_probe_keeps_the_reviewed_candidate(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_url = "https://static.wikia.nocookie.net/onepiece/images/x/reviewed.png"
    new_url = "https://static.wikia.nocookie.net/onepiece/images/x/unavailable.png"
    monkeypatch.setitem(
        collector.MANUAL_IMAGE_OVERRIDES,
        CID,
        {
            "candidate_image_url": new_url,
            "width": 400,
            "height": 600,
            "mime_type": "image/webp",
        },
    )
    _write_manifest(collector_env, _previous_entry(candidate_image_url=old_url))
    monkeypatch.setattr(
        collector,
        "_verify_image_accessible",
        lambda url: (False, 403, ""),
    )
    monkeypatch.setattr(
        collector, "_probe_image_bytes", lambda url, timeout=30.0: None
    )
    collector.collect_one_piece_artwork(offline=False)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["candidate_image_url"] == old_url
    assert entry["checksum"] == "aaaa"
    assert entry["identity_verification_status"] == "verified"
    assert entry.get("replaced_candidate_image_url") is None
    assert entry["rejected_observation_url"] == new_url
    assert entry["publication_blocked_reason"] == "replacement_unavailable"


def test_rejected_marker_survives_a_new_rejected_observation(
    collector_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marker = "https://static.wikia.nocookie.net/onepiece/images/y/prior.png"
    override_url = (
        "https://static.wikia.nocookie.net/onepiece/images/z/override.png"
    )
    _write_manifest(
        collector_env,
        _previous_entry(
            candidate_image_url="",
            rejected_candidate_image_url=marker,
            checksum="",
        ),
    )
    monkeypatch.setitem(
        collector.MANUAL_IMAGE_OVERRIDES,
        CID,
        {
            "candidate_image_url": override_url,
            "width": 800,
            "height": 1200,
            "mime_type": "image/webp",
        },
    )

    def off_cdn_fetch(params: dict[str, Any]) -> dict[str, Any]:
        if params.get("prop") == "pageimages|info":
            return {
                "query": {
                    "pages": {
                        "1": {
                            "title": TITLE,
                            "pageimage": "other.png",
                            "original": {
                                "source": "https://evil.example.com/other.png",
                                "width": 800,
                                "height": 1200,
                            },
                        }
                    }
                }
            }
        return {
            "query": {
                "pages": {
                    "2": {
                        "title": "File:other.png",
                        "imageinfo": [
                            {"width": 800, "height": 1200, "mime": "image/png"}
                        ],
                    }
                }
            }
        }

    monkeypatch.setattr(collector, "_fetch_json", off_cdn_fetch)
    collector.collect_one_piece_artwork(offline=False)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["candidate_image_url"] == override_url
    # The reconciliation marker is retained; the new rejected URL is diagnostic.
    assert entry["rejected_candidate_image_url"] == marker
    assert entry["rejected_observation_url"] == "https://evil.example.com/other.png"


def test_identity_totals_accept_both_review_verdicts(
    collector_env: Path,
) -> None:
    _write_manifest(
        collector_env,
        _previous_entry(identity_verification_status="correctly_matched"),
    )
    result = collector.collect_one_piece_artwork(offline=True)
    assert result["identity_verified"] == 1
    manifest = json.loads(collector_env.read_text(encoding="utf-8"))
    assert manifest["identity_verified"] == 1


def test_contact_sheet_shows_publication_holds() -> None:
    entry = _previous_entry(
        candidate_image_url="https://static.wikia.nocookie.net/onepiece/images/x/test.png",
        publication_blocked_reason="checksum_unavailable",
    )
    html = collector._contact_sheet_html(
        {"total_characters": 1, "technically_valid_candidates": 1, "missing_or_incompatible": 0, "entries": [entry]}
    )
    assert "Publication hold: checksum_unavailable" in html
    assert 'data-problem="true"' in html


def test_failed_replacement_resets_a_changed_incarnation_approval(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_url = "https://static.wikia.nocookie.net/onepiece/images/x/reviewed.png"
    new_url = "https://static.wikia.nocookie.net/onepiece/images/x/unavailable.png"
    monkeypatch.setitem(
        collector.MANUAL_IMAGE_OVERRIDES,
        CID,
        {
            "candidate_image_url": new_url,
            "width": 400,
            "height": 600,
            "mime_type": "image/webp",
        },
    )
    # The selected incarnation differs from the reviewed one.
    monkeypatch.setattr(
        collector,
        "_batch_metadata_map",
        lambda: ({CID: TITLE}, {CID: "A different incarnation"}),
    )
    _write_manifest(
        collector_env,
        _previous_entry(
            candidate_image_url=old_url,
            incarnation_verification_status="verified",
            publication_cleared=True,
        ),
    )
    monkeypatch.setattr(collector, "_verify_image_accessible", lambda url: (False, 403, ""))
    monkeypatch.setattr(collector, "_probe_image_bytes", lambda url, timeout=30.0: None)
    collector.collect_one_piece_artwork(offline=False)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["candidate_image_url"] == old_url
    assert entry["incarnation_verification_status"] == "unreviewed"
    assert entry["appropriate_visual_representation"] is None
    # A hold is present (replacement_unavailable takes precedence), and the old
    # incarnation approval is not carried onto the new incarnation.
    assert entry["publication_blocked_reason"] in {
        "replacement_unavailable",
        "incarnation_changed",
    }


def test_failed_replacement_sanitizes_an_off_cdn_retained_url(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_url = "https://evil.example.com/reviewed.png"
    new_url = "https://static.wikia.nocookie.net/onepiece/images/x/unavailable.png"
    monkeypatch.setitem(
        collector.MANUAL_IMAGE_OVERRIDES,
        CID,
        {
            "candidate_image_url": new_url,
            "width": 400,
            "height": 600,
            "mime_type": "image/webp",
        },
    )
    _write_manifest(collector_env, _previous_entry(candidate_image_url=old_url))
    monkeypatch.setattr(collector, "_verify_image_accessible", lambda url: (False, 403, ""))
    monkeypatch.setattr(collector, "_probe_image_bytes", lambda url, timeout=30.0: None)
    collector.collect_one_piece_artwork(offline=False)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["candidate_image_url"] == ""
    assert entry["rejected_candidate_image_url"] == old_url
    assert entry["technical_validation_status"] == "disallowed_image_host"


def test_confirmed_recheck_clears_an_automatic_replacement_hold(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = "https://static.wikia.nocookie.net/onepiece/images/x/test.png"
    _write_manifest(
        collector_env,
        _previous_entry(
            candidate_image_url=url,
            publication_blocked_reason="replacement_unavailable",
        ),
    )
    monkeypatch.setattr(
        collector,
        "_probe_image_bytes",
        lambda url, timeout=30.0: ("aaaa", 800, 1200, "image/png", 200),
    )
    collector.collect_one_piece_artwork(offline=False)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry.get("publication_blocked_reason") is None
    assert entry["checksum_recheck_status"] == "confirmed"


def test_contact_sheet_escapes_hold_notes_and_labels_preview() -> None:
    entry = _previous_entry(
        candidate_image_url="https://static.wikia.nocookie.net/onepiece/images/x/test.png",
        publication_blocked_reason="<script>alert(1)</script>",
    )
    page = collector._contact_sheet_html(
        {
            "total_characters": 1,
            "technically_valid_candidates": 1,
            "missing_or_incompatible": 0,
            "entries": [entry],
        }
    )
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;" in page
    assert "Live preview (not the reviewed bytes)" in page
    assert 'data-problem="true"' in page


def test_decoded_dimensions_override_reported_metadata(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(collector_env, _previous_entry())
    monkeypatch.setattr(
        collector, "_probe_image_bytes", lambda url, timeout=30.0: ("aaaa", 640, 960, "image/png", 200)
    )
    collector.collect_one_piece_artwork(offline=False)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["width"] == 640 and entry["height"] == 960
    assert entry["technical_validation_status"] == "technically_valid_candidate"


def test_failed_decode_preserves_review_but_blocks_publication(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(collector_env, _previous_entry())
    monkeypatch.setattr(
        collector, "_probe_image_bytes", lambda url, timeout=30.0: None
    )
    collector.collect_one_piece_artwork(offline=False)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["identity_verification_status"] == "verified"
    assert entry["publication_blocked_reason"] == "checksum_unavailable"
    assert entry["technical_validation_status"] == "technically_valid_candidate"


def test_manifest_is_written_atomically(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(collector_env, _previous_entry())
    before = collector_env.read_bytes()
    real_replace = collector.os.replace
    replaced: list[tuple[Path, Path]] = []

    def _replace(src: str, dst: str) -> None:
        replaced.append((Path(src), Path(dst)))
        if Path(dst) == collector.CONTACT_SHEET_OUT:
            raise OSError("sheet locked")
        real_replace(src, dst)

    monkeypatch.setattr(collector.os, "replace", _replace)
    with pytest.raises(OSError, match="sheet locked"):
        collector.collect_one_piece_artwork(offline=True)

    # Publishing used uniquely named staged files for both artifacts.
    assert replaced
    assert replaced[0][1] == collector_env
    assert replaced[0][0].name.startswith(collector_env.name + ".")
    assert replaced[0][0].suffix == ".tmp"
    # A failed sheet replacement rolls the manifest back to its prior bytes.
    assert collector_env.read_bytes() == before
    assert not list(collector_env.parent.glob(collector_env.name + ".*.tmp"))


def test_baseline_probe_cannot_lift_a_checksum_hold(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(
        collector_env,
        _previous_entry(
            checksum="",
            publication_cleared=True,
            publication_blocked_reason="checksum_unavailable",
        ),
    )
    monkeypatch.setattr(
        collector,
        "_probe_image_bytes",
        lambda url, timeout=30.0: ("dddd", 800, 1200, "image/png", 200),
    )
    collector.collect_one_piece_artwork(offline=False)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["checksum_recheck_status"] == "baseline_recorded"
    # A digest that was never compared with reviewed bytes cannot clear the
    # publication block, even when the bytes now match that baseline.
    assert entry["publication_blocked_reason"] == "checksum_unavailable"
    assert entry["checksum_review_required"] is True

    # A later successful re-fetch matches the unreviewed baseline; it still
    # must not lift the hold.
    collector.collect_one_piece_artwork(offline=False)
    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["checksum_recheck_status"] == "confirmed"
    assert entry["publication_blocked_reason"] == "checksum_unavailable"


def test_legacy_usage_clearance_is_preserved_and_counted(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(
        collector_env,
        _previous_entry(
            usage_permission_cleared=False,
            usage_rights_cleared=True,
            usage_rights_status="owner_cleared",
            publication_cleared=True,
            checksum="a" * 64,
        ),
    )
    collector.collect_one_piece_artwork(offline=True)

    manifest = json.loads(collector_env.read_text(encoding="utf-8"))
    entry = manifest["entries"][0]
    assert entry["usage_rights_cleared"] is True
    assert manifest["usage_rights_cleared"] == 1
    assert manifest["publication_ready"] == 1


def test_publication_readiness_requires_a_recorded_digest(
    collector_env: Path,
) -> None:
    _write_manifest(
        collector_env,
        _previous_entry(
            usage_permission_cleared=True,
            usage_rights_cleared=True,
            usage_rights_status="owner_cleared",
            publication_cleared=True,
            checksum="",
        ),
    )
    collector.collect_one_piece_artwork(offline=True)

    manifest = json.loads(collector_env.read_text(encoding="utf-8"))
    assert manifest["publication_ready"] == 0
    # The review decisions are preserved so the operator can add the digest.
    assert manifest["entries"][0]["identity_verification_status"] == "verified"


def test_offline_override_keeps_reviewed_decoded_dimensions(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    override_url = "https://static.wikia.nocookie.net/onepiece/images/x/anime.png"
    monkeypatch.setitem(
        collector.MANUAL_IMAGE_OVERRIDES,
        CID,
        {
            "candidate_image_url": override_url,
            "width": 400,
            "height": 600,
            "mime_type": "image/webp",
        },
    )
    _write_manifest(
        collector_env,
        _previous_entry(
            candidate_image_url=override_url,
            width=111,
            height=222,
            mime_type="image/webp",
        ),
    )
    collector.collect_one_piece_artwork(offline=True)

    entry = json.loads(collector_env.read_text(encoding="utf-8"))["entries"][0]
    assert entry["width"] == 111 and entry["height"] == 222
    assert entry["mime_type"] == "image/webp"


def test_override_transition_is_counted_as_a_replacement(
    collector_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_url = "https://static.wikia.nocookie.net/onepiece/images/x/manga.png"
    new_url = "https://static.wikia.nocookie.net/onepiece/images/x/anime.png"
    monkeypatch.setitem(
        collector.MANUAL_IMAGE_OVERRIDES,
        CID,
        {
            "candidate_image_url": new_url,
            "width": 400,
            "height": 600,
            "mime_type": "image/webp",
        },
    )
    _write_manifest(collector_env, _previous_entry(candidate_image_url=old_url))
    monkeypatch.setattr(
        collector,
        "_verify_image_accessible",
        lambda url: (url == new_url, 200, "image/webp"),
    )
    monkeypatch.setattr(
        collector, "_probe_image_bytes", lambda url, timeout=30.0: ("cccc", 400, 600, "image/webp", 200)
    )
    collector.collect_one_piece_artwork(offline=False)

    manifest = json.loads(collector_env.read_text(encoding="utf-8"))
    assert manifest["artwork_replaced"] == 1


def test_unrenderable_retained_entry_aborts_before_write(collector_env: Path) -> None:
    entry = _previous_entry()
    del entry["width"]
    _write_manifest(collector_env, entry)
    with pytest.raises(RuntimeError, match="missing"):
        collector.collect_one_piece_artwork(offline=True)
    raw = json.loads(collector_env.read_text(encoding="utf-8"))
    assert raw["entries"][0].get("width") is None
