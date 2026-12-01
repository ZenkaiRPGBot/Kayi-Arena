# Independent audit remediation — Phase 1

Date: 2026-12-01. Baseline: `c1e3929`, integrated main `5ea6651`; audit reference: `a0491fb`.
Branch: `codex/audit-remediation-phase-1`. Includes the latest profile, UI, archive and operational work from main.

## Finding-to-fix map

| Finding | Implementation | Reproducible evidence | Remaining limits |
| --- | --- | --- | --- |
| AUD-01 — active-state concurrency | `app/matches/service.py:162` passes the exact cached prior state for every match write. `app/persistence/store.py:419` checks it inside BEGIN IMMEDIATE; `app/persistence/mongo_store.py:380` uses it in the atomic update predicate. Same-generation UI changes are fenced, missing expected records cannot be recreated, and inconsistent generation fences are rejected. | `tests/test_writer_cas.py`, `tests/test_independent_audit.py`, real competing UI/gameplay writers in `tests/test_mongo_replica_contracts.py`. | Persistent state is protected; this does not make external Telegram sends transactional or provide global callback ordering. Old unfenced writers must be stopped before deployment. |
| AUD-03 — unsafe Mongo acceptance recovery | `app/persistence/mongo_store.py:340` atomically commits challenge acceptance, both player locks and match creation. Challenge generation and unique lock/match IDs fence ownership. Same-attempt retries preserve advanced state. Recovery at `:525` never deletes a legacy pending acceptance by age. | Real competing acceptors for same and different challenges, interruption after each of four server writes, commit-command connection interruption, post-commit result loss at the application boundary, retry and legacy quarantine contracts. | A supported maintenance recovery archives incomplete records and reopens their challenge only with explicit stopped-writer confirmation; see the operational guide. No automatic timeout can prove an old writer has stopped. |
| AUD-02 — non-atomic imports | `app/database/repository.py:144` uses an outer SQLite transaction with nested savepoints. Both import functions in `app/database/io.py` run the whole batch inside `atomic_operation`; Mongo uses snapshot transactions. | Invalid second catalogue/evaluation rows roll back the valid prefix; strict audit expected failures now pass. Real Mongo duplicate and rollback tests exercise the server. | Imports are bounded by backend transaction/resource limits; failures remain failures, with no nontransactional fallback. |
| AUD-05 — Mongo imports/publication | `app/database/mongo_repository.py:92` supplies operation-local session views; imports no longer access SQLite `_conn`. `:565` validates and inserts an immutable publication snapshot inside a transaction, with a shared catalogue transaction write fence initialized outside transactions. | Real synthetic competing publishers produce exactly one immutable version. Pinned One Piece package imports into both backends without activation or publication. | Synthetic image metadata validates code paths only. It does not establish rights or artwork identity for real content. |
| AUD-13 — Mongo verification infrastructure | `tests/test_mongo_replica_contracts.py` opts into an actual loopback replica set through `KAYI_TEST_MONGO_URI`, creates UUID-named disposable databases, and cleans only those databases. | MongoDB 8.0.17, single-node replica set `ka_audit_rs`, real PyMongo sessions and server transactions. Test-only failCommand injection requires enableTestCommands. | Not Atlas, not multi-node election testing, and not proof of durability through majority-node loss. Without the opt-in URI these contracts explicitly skip. Unit fakes are not counted as real Mongo evidence. |

`app/database/transactions.py` centralizes snapshot read concern, majority write concern,
primary reads and driver transaction retries. Session state belongs to each operation,
not a shared mutable repository field. Unsupported standalone Mongo deployments fail
closed for transactional operations. See [MongoDB transaction documentation](https://www.mongodb.com/docs/manual/core/transactions/).

## Verification evidence

- Focused audit/persistence/database suite before final hardening: **38 passed, 1 xfailed**.
- Independent SQLite writer and cross-backend generation contracts: **3 passed**.
- Initial real replica-set run: **9 passed, 1 failed**. The failure was a synthetic legacy lock missing its required `player_id`; the fixture was corrected, not the product assertion.
- First complete run: **273 passed, 1 xfailed, 2 failed**. The failures were an obsolete browser mock (updated to the shared fake) and the unchanged 5-second warm-catalogue timing limit (17.30 seconds under this run). A targeted browser rerun passed all **5** tests in 131.53 seconds without relaxing thresholds.
- All **10** initial real replica-set contracts passed in that full run. Additional real recovery/completion-race contracts passed in the review-fix focused run.
- CodeRabbit completed with **12 findings**. Confirmed issues were fixed: challenge metadata preservation, typed lock contention, terminal cache timestamps, unavailable-dataset cache exclusion, reconciliation write fencing, SQLite cleanup error preservation, optimization-safe staging checks, evaluation REVIEW parity with SQLite, explicit legacy maintenance recovery, first-publication fence initialization, isolated/serialized failpoints, and legacy optional-field CAS handling.
- Post-review focused run: **33 passed, 1 xfailed, 1 failed**. The failure was a new assertion treating the read-only persisted-match accessor as a playable-cache lookup. The corrected regression directly verifies shuffle rejection and unchanged persistence when the dataset is missing.
- The follow-up review identified five more issues. Acceptance now preserves the stored chat/message pair. Rating edits and approval transitions share a transaction fence. A failed nested Mongo operation marks the whole transaction for rollback. Evaluation imports require both ratings on either backend. Startup retries a stale overdue write from refreshed state and continues to later matches.
- Focused validation on the integrated tree initially reported **78 passed, 1 failed**, including **14 passing real MongoDB contracts**. The startup regression unpacked the wrong return list, which was corrected for the final run.
- An earlier integrated run was interrupted by a full disk, which also stopped the local Mongo server and CodeRabbit. A disposable download archive was removed, the server restarted, and the clean retry passed **350 tests**, including both added server contracts for legacy challenge generations and name uniqueness.
- Integrated CodeRabbit review found gaps in SQLite publication snapshots, terminal-match fencing and commit-result recovery. The fixes wrap publication reads and writes together, fence all terminal writes with the loaded snapshot, refresh the application clock on recovery retries, and recover committed acceptance by the original match ID.
- The final CodeRabbit review completed with **10 findings**. Changes refresh challenge generations, restore an accepted match for the original accepter on retry, pass the prior snapshot from every terminal writer, and move the Mongo acceptance transaction and readback off the event loop with a 15-second transaction operation budget. Test changes observe the actual catalogue fence command, assert the injected interruption and losing challenge state, verify the commit failpoint fired, pin the driver to the loopback primary, and assert the missing-match error code. SQLite still uses its connection owner.
- Post-review focused run: **83 passed**, including **17 real MongoDB contracts**. An earlier integrated rerun had a timing failure and 10 setup errors after MongoDB aborted on an interim diagnostics file write. The server was restarted with diagnostics capture disabled. The timing regression passed separately at the unchanged threshold.
- Final integrated run: **352 passed in 652.71 seconds**, including **17 real MongoDB contracts**, the browser timing regression, and the upstream UI, profile and operational suites. The intentionally omitted unchanged 100,000-draft simulation passed in both earlier integrated runs. Combined evidence covers all **353 collected tests** without rerunning that unchanged simulation.
- Main already contains the AUD-04 fix in `1ccdca9`. The original assertion now passes as a regular regression. See the original audit and subsequent operational remediation report for findings outside this phase.

## One Piece candidate revalidation

Run `python scripts/verify_one_piece_remediation.py`; optionally set the loopback-only
`KAYI_TEST_MONGO_URI` to exercise the real Mongo backend. No production configuration or
`.env` is loaded. The script reads the pinned Git blob in memory and prints aggregate
results only.

Source: `162c4c9:data/audit/one_piece_audited_candidate_dataset.json`.
SHA-256: `d5ff3a8846eff6075fb096d7deb4c13f2c0f545e8b7cd60a47eaa2977e71999b`.

Verified on SQLite and the real local Mongo replica set: **178 catalogue rows,
178 evaluation updates, 178 drafts, zero eligible universes, zero published datasets**.
Recomputed SCORE-1.0 inputs and RARITY-0.2 classifications have zero rarity mismatches;
stored power/fit values match the candidate package. No candidate evaluations or player
records are reproduced here. The excluded five candidates and separate supplemental
package were not imported or silently combined with these 178.

Publication remains blocked on the existing content approval, actual artwork identity
and rights checks, and deployment/integration gates. Successful import does not approve
characters or resolve those content decisions. No repository permissions were changed.

## Deployment and recovery requirements

1. Use a transaction-capable Mongo replica set/sharded deployment and credentials with
   appropriate transaction privileges. Validate Atlas separately in an authorized test
   environment; no production database or private records were used here.
2. Stop all older application writers before switching versions. A mixed deployment
   containing unconditional writers cannot provide the new CAS guarantee.
3. Follow the legacy maintenance procedure in `docs/OPERATIONAL_RECOVERY_GUIDE.md`.
   Stop all writers before using `recover_legacy_pending_acceptance`; it archives rather
   than discarding the incomplete attempt. Never infer abandonment solely from time.
4. Keep candidate universes inactive and records draft until the existing approval and
   publication requirements are satisfied. This remediation publishes no characters.
5. Preserve terminal history reconciliation. Mongo terminal state and history repair
   remain separately idempotent operations; this phase does not claim every historical
   side effect is one transaction or resolve unassigned accounting findings.

## Review decisions and supported boundaries

Evaluation imports retain SQLite's existing policy: DRAFT and REVIEW records may be
edited; APPROVED records require reopening. No stored evaluation was changed by this
policy alignment. Catalogue transactions serialize through one pre-created fence,
trading administrative import/publication throughput for deterministic ordering and
avoiding first-upsert transaction retry assumptions on newer Mongo versions. Rating edits and approval transitions share this fence. Direct metadata helpers are outside that transaction boundary.
The tested server is 8.0.17; newer server-version compatibility is not a test result.

To reproduce the server contracts, start a dedicated MongoDB process with a fresh
data directory, loopback binding, `--port 27083 --replSet ka_audit_rs` and
`--setParameter enableTestCommands=1`. On Windows start it hidden. Initialize its
single member as `127.0.0.1:27083` using `replSetInitiate` and wait until `hello`
reports a writable primary. Never enable test commands on a production server.
The verification run used the official MongoDB Windows 8.0.17 archive and verified
its download against the accompanying SHA-256 file.

```powershell
$env:KAYI_TEST_MONGO_URI = 'mongodb://127.0.0.1:27083/?replicaSet=ka_audit_rs'
python -m pytest tests/test_mongo_replica_contracts.py -v
python -O scripts/verify_one_piece_remediation.py
python -m pytest tests -v
```

The replica contracts create/drop only their UUID-named test databases; the staging
script independently creates/drops its UUID-named staging database. Stop only the
dedicated server process you started when verification is complete. Do not point
these failpoint tests at a shared or production server.

The staging verifier was rerun with `python -O` and still performed both 178-row imports
and all explicit checks. Its report uses observed counts rather than assertions with
side effects. Real failpoint testing filters by a unique client appName and serializes
configuration across local test processes; use a dedicated local server.

The failCommand case drops the connection before executing the targeted commit.
The separate result-loss case commits on the real server and injects the failure
after the store call, at the manager boundary. It verifies application recovery
from durable state without claiming to simulate a network proxy losing a commit reply.
