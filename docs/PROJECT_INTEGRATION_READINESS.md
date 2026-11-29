# Project Integration Readiness

Audit date: 2026-11-29. Baseline `c1e3929`. Read alongside [the independent audit](INDEPENDENT_TECHNICAL_AUDIT.md) and [the backlog](PRIORITIZED_TECHNICAL_BACKLOG.md).

## Release assessment

**Conditional hold for production certification; hold for One Piece publication and experimental ranking/disclosure integration.** This does not assert that the currently deployed service is down. No deployed service was inspected. The blockers are unproven operational guarantees and independently reproduced defects, not the mere existence of unmerged branches.

| Component | Integration status | Readiness boundary |
|---|---|---|
| Core drafting/scoring/resolution | Integrated on main | Deterministic validation and simulations are useful evidence; active-store CAS gap remains outside the pure engine. |
| Player Profile 2.0 | Integrated (`fce49aa`, `f81d13a`, owner-only restriction `c1aacdf`) | Authorization paths inspected; local profile tests rerun. Statistics reflect recorded history, not a proof that legacy history is complete. |
| Character Browser foundation | `cc4f1ed` is an ancestor of main | Public allowlist foundation is available; stale catalogue selections are not rejected (AUD-04). Do not interpret this as approval for new disclosure fields/UI. |
| Competitive Integrity Foundation | `46c033e` is an ancestor of main | Terminal-history deduplication is present. Active writes are not generally CAS-safe; rating calculation remains deferred. |
| Production reliability | `c1e3929`, identical to main | Startup configuration checks and cleanup improvements exist; failed webhook readiness and partial-startup cleanup still need work. |
| One Piece audit | `162c4c9`, main-only/branch-only commits 2/1 | Candidate data, not published production content. |
| One Piece staging | `22299b3`, divergence 2/2 | Isolated SQLite workflow and Mongo fixture pass; no live Mongo publication/import proof. |
| One Piece supplemental verification | `9407a49`, divergence 2/2 | Separate 43-record investigation: 11 verified supplemental, 32 held/excluded. Do not silently append to 178. |
| Strategic gameplay/disclosure research | `08cd702`, divergence 6/3 | Offline research only; mathematical approximation and disclosure decision remain open. |
| Competitive ranking research | `064405d`, divergence 0/1 | Offline models/experiments only; rating policy and production ledger implementation not approved. |

`git merge-base` confirmed ancestry and `git merge-tree <base> origin/main <branch>` found no textual conflict markers for the five unmerged branches above. This is a read-only merge preview, not a combined runtime test. Comparing branch tips directly shows older branches lack newer reliability files; this does **not** mean a normal three-way merge would delete those changes. Do not replace main with an older branch tree. No branch was merged by this audit.

## One Piece: independently checked state

The evaluated candidate file at `22299b3` has Git-blob-byte SHA-256 `d5ff3a8846eff6075fb096d7deb4c13f2c0f545e8b7cd60a47eaa2977e71999b` (identical at `162c4c9`). The Windows archive extraction has CRLF bytes and SHA-256 `3088ed1fc75e43adf7673fb6a8bac5c799077b8cea110233417bc7d7c786b846`; normalized contents were verified identical.

- 178 records and 178 unique IDs. Current main recomputed zero RARITY-0.2 mismatches.
- Current main imported a projected catalogue of 178 and then all 178 evaluations through KA-IMPORT-1.0 into a fresh in-memory SQLite database. No production publication was performed; eligible universes remained zero.
- The original package boundary is 183: 169 accepted, 9 correction-proposed records incorporated into the candidate package, and 5 held/excluded. This audit checked structure and computational compatibility, not every canon judgment or source claim.
- The evaluation payload alone is not a catalogue seeder: catalogue identities must exist first. Duplicate catalogue rejection and evaluation re-import are different behaviors, not a generic idempotent import guarantee.
- Staging tests were rerun on `22299b3`: they exercise isolated SQLite publication and a full synthetic match plus a fake Mongo browser path. Their `rollback_atomic_ok` check supplies one invalid first record. The new audit tests show that a valid prefix is not rolled back.
- Staging replaces image metadata with `example.invalid` fixture URLs marked VERIFIED (`scripts/run_one_piece_staging_lab.py:311-323`, `:389-401`). Thus a successful staging publication does not establish artwork readiness.
- The committed artwork manifest claims 178 technical successes, no missing/invalid/duplicate images, but **0 visual identity verifications and 0 publication permissions**. These are manifest claims, not a fresh download, visual review or legal determination by this audit.
- Roster balance/design approval remains open. This audit neither changes evaluations nor decides whether the observed specialist scarcity is acceptable. The five held records remain excluded; supplemental work needs its own identity, artwork and approval gates.

Publication gates: approve the exact hashed candidate revision; repair/validate the selected import path and rollback behavior; complete artwork review; make the roster-design decision; stage against the actual supported Mongo deployment topology with failure injection; verify current main integration; only then obtain explicit authorization to activate/publish. No bot upload or production publication was attempted.

## Reproducibility and research review

Research snapshots were extracted from fetched Git objects, without editing agent worktrees. The strategic tests reran deterministic mirrored matches, reconstruction/identifiability checks, evidence reconciliation and specialist comparisons. The ranking tests recomputed Glicko-1/Glicko-2 worked examples and ran the small SQLite replay experiment twice with matching ledger hash. Glicko-2 was also compared directly with [Mark Glickman's published example (2022)](https://www.glicko.net/glicko/glicko2.pdf), pages 4-6: the lab reports rating 1464.05, RD 151.52 and rounded volatility 0.06, versus the paper's 1464.06, 151.52 and 0.05999. These agree within the test tolerance; this is not a claim of identical printed rounding. The paper uses rating periods, so event-at-a-time adoption remains a policy/model choice. Artifact completeness assertions were distinguished from recomputation: the entire synthetic-population lab and every 2,000-match One Piece balance result were **not** regenerated.

The strategic final validation has paired-seed and cluster-bootstrap intervals; its separately labelled naive Wilson interval should not be used as the primary uncertainty estimate for correlated mirrored games with half-credit draws. Multi-draw scarcity remains an independent-draw approximation (AUD-11). Ranking's tail-crash demonstration does not prove arbitrary-hole replay or Mongo durability (AUD-12).

Ranking's One Piece loader (`064405d`, `scripts/run_competitive_ranking_lab.py:467-481`) obtains data from Git objects rather than a bundled file. Preserve/fetch the referenced commit and record the resolved input hash; a shallow checkout or source ZIP may pass artifact tests but cannot reproduce that experiment without its Git data dependency. Never replace pinned inputs with an unnoticed moving branch fallback.

## Test execution and limits

Environment: Windows, Python 3.14.3, pytest 9.1.1; deployment configuration declares Python 3.12. Dependencies were already installed globally; the README's `.venv` path did not exist. No dependency or credential changes were made.

| Command / scope | Observed result |
|---|---|
| Baseline `python -m pytest tests -q --tb=short` | 217 passed, 42 temporary-directory permission errors, 1 wall-clock performance failure; 612.85 s. This environment-contaminated run is not a product regression verdict. |
| `python -m pytest tests -v --tb=short --basetemp=.audit-tmp-full` | 259 passed, 4 strict xfailed audit reproducers, 1 browser timing failure; 1060.74 s. Includes the 100,000-draft simulation. Two additional audit tests were added after collection and verified separately below. |
| Final post-review regression: `python -m pytest tests -v --tb=short --basetemp=.audit-tmp-final-full` | **260 passed, 6 xfailed; exit 0; 809.48 s.** Includes the 100,000-draft simulation and the browser benchmark. |
| Audit tests with strict exception-constrained xfails | 6 xfailed, 44.79 s; `python -m pytest tests/test_independent_audit.py -q --tb=short --basetemp=.audit-tmp-final-repro`. |
| Isolated browser benchmark rerun | Earlier rerun failed: 18,469 ms vs 5,000 ms initial catalogue-index construction threshold; 198.83 s overall. The earlier full-suite failure measured 5,290 ms. No threshold was relaxed. |
| `python -m pytest tests/test_independent_audit.py --runxfail -q --tb=short --basetemp=.audit-tmp-repro2` | 6 expected defect failures; 65.00 s. Five assertions expose state/import/token failures; one raises the observed Mongo `_conn` AttributeError. |
| Staging snapshot: `python -m pytest tests/test_one_piece_independent_audit.py tests/test_one_piece_staging_lab.py -q --tb=short --basetemp=.audit-temp` | 3 passed, 5.80 s. |
| Strategy snapshot: `python -m pytest tests/test_strategic_research_lab.py -q --tb=short --basetemp=.audit-temp` | 4 passed, 5.34 s. |
| Ranking snapshot: `python -m pytest tests/test_competitive_ranking_lab.py -q --tb=short --basetemp=.audit-temp` | 3 passed, 2.70 s. |
| Current-main candidate compatibility | 178 catalogue + 178 evaluation imports; unique IDs 178; recomputed rarity mismatches 0; eligible universes 0. |

Audit reproducers are strict xfails in the normal suite because fixes are intentionally outside this branch. Use a fresh workspace-local `--basetemp` for each run. The final full suite exits successfully with the six documented expected failures. Earlier browser timing failures remain part of the evidence: the final benchmark passed without changing its threshold, so these runs demonstrate timing variability, not a consistently reproducible production slowdown. The underlying cause was not established. Timing assertions under local load are not deployment capacity measurements. Rerun on the declared Python 3.12 Linux deployment environment before release.

No live Atlas test, Telegram delivery test, Render readiness probe, production restart exercise, privacy penetration test or real-player reconciliation was performed. The existing reliability and integrity reports also explicitly disclose their fixture-only limitations; their passing results were not treated as production evidence.

## Deployment acceptance gates

1. Resolve AUD-01/AUD-03 or enforce and verify one writer without deployment overlap; test stale draft/UI writes, cancel/accept races and every Mongo acceptance interruption point.
2. Verify terminal/history/lock repair and duplicate accounting on real MongoDB with the deployed write concern and retry settings. Test corrupt/missing pinned data without silently losing active player locks.
3. Make readiness fail when webhook registration or essential recovery fails; ensure partial-startup cleanup is deterministic.
4. Rerun the suite on Python 3.12 Linux, then perform a controlled deployment/restart and synthetic Telegram smoke test. Keep production secrets and user content out of logs/review attachments.
5. Complete the separate One Piece gates above. Rankings and disclosure changes need their own approved specification and ledger/abuse policy; an offline research pass is not approval.

## Reproducing the ranking middle-hole experiment

In a disposable checkout of `064405d`, run the following Python. It extends the existing experiment **in memory**, without editing the branch or creating a production ledger. The later event uses players disjoint from the missing event. Only Boolean outcomes are printed.

```python
import inspect
import scripts.run_competitive_ranking_lab as lab

original = lab.run_part_f_architecture_ledger_tests
assert original()["crash_repair_matches_replay"] is True
source = inspect.getsource(original)
source = source.replace('("p1", "p2", "p3")', '("p1", "p2", "p3", "p4")')
assert source.count("        conn.close()") == 1
source = source.replace(
    "        conn.close()",
    '        ev3 = _make_event("m3", "p2", "p4", "p2", 300.0)\n'
    '        _apply_sql(conn, ev3)\n        conn.close()',
    1,
)
needle = '            SyntheticMatch("m2", "p1", "p3", "p3", 200.0),'
assert source.count(needle) == 1
source = source.replace(needle, needle + '\n            SyntheticMatch("m3", "p2", "p4", "p2", 300.0),')
namespace = dict(vars(lab))
exec(compile(source, "<audit-middle-hole>", "exec"), namespace)
result = namespace[original.__name__]()["crash_repair_matches_replay"]
print(result)  # Independently observed: False
assert result is False
```

An independent enumeration through current main's `score_record` also reproduced the mathematical identifiability result: among 30 legal (power, role-fit) inputs, the role-specific distinct-score counts are 22, 30, 10, 10, 30, 30, 30 in SCORING_ROLES order. This examines the public formula's domain, not private character evaluations.

The final targeted recheck after accepting either a safely rejected or safely patched stale UI write also returned 6 xfailed (34.75 s). The complete post-review regression above then covered that final test version.

## External review

CodeRabbit CLI authentication succeeded outside the sandbox. The initial untracked-only run reported `review_skipped`, so it is not counted as a review. After explicitly staging only the three reports and synthetic tests, `coderabbit review --agent --uncommitted` completed on all four files with one minor finding: record the full-suite rerun outcome. The command and exact result are now recorded above. No critical or major findings were returned. Database files, credentials and raw character payloads were not staged or included in the change set.
