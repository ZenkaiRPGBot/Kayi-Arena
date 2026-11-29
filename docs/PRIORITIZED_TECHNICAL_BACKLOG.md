# Prioritized Technical Backlog

Baseline `c1e3929`; audit 2026-11-29. Each item references [the independent audit](INDEPENDENT_TECHNICAL_AUDIT.md). Priorities distinguish production correctness from experimental work; these are recommendations, not authorization to change gameplay or disclosure.

| Priority | IDs | Action / suggested owner | Acceptance evidence |
|---|---|---|---|
| P0 before multi-writer deployment | AUD-01, AUD-03 | Persistence owner: require CAS for all active-state changes; isolate UI metadata patches; introduce acceptance leases/fencing or transactions and safe reconciliation. Operational owner: enforce one writer while this is unresolved. | Two real processes cannot roll back generation/revision, consume the same action twice or delete each other's fresh acceptance. Crash at each Mongo write; verify challenge, match, locks and history converge. |
| P0 disclosure decision | AUD-06 | Repository owner: determine which committed evaluation material is intended public; assess historical exposure without printing it. Any visibility/history changes require a separate explicit decision. | Documented disclosure boundary covering Git, artifacts, bot output and review tools. Secret rotation only if an actual exposed credential is confirmed. |
| P1 before content publication | AUD-02, AUD-05 | Content/storage owner: implement whole-batch validation plus backend-specific atomic application; document supported Mongo import path. | Valid-invalid-valid batches leave zero changes on both supported backends; duplicate IDs and review-state failures roll back; 178-record hashed package passes the selected route in disposable staging. |
| P1 before readiness certification | AUD-07, AUD-08 | Reliability owner: gate health on recovery/transport, add registration retry/fail-fast, close partially initialized resources. | Failed webhook registration returns 503 or exits nonzero; injected failure at each startup step closes clients, sessions, HTTP server and timers. |
| P1 before workload expansion | AUD-09, AUD-10 | Telegram/runtime owner: stream bounded artwork downloads and prune terminal in-memory state safely. | Oversized chunked responses stop at the byte budget; long-run retained objects reach a bound; historical retrieval still works through persistence. |
| P1 verification infrastructure | AUD-13 | Test owner: consolidate Mongo doubles and add a real replica-set contract suite; run Python 3.12 Linux CI with isolated temp storage. | Full predicates, duplicate-key behavior and acknowledged results match PyMongo; network/commit ambiguity and two-worker races are tested. No live secrets in artifacts. |
| P2 browser correctness | AUD-04 | Browser owner: bind selection to current catalogue/search snapshot and filter state. | Old v1 selection after v2 publish is rejected; eligibility/filter changes invalidate appropriately; public-field allowlist remains unchanged. |
| P2 research correction | AUD-11 | Research owner: label independence approximation or replace it with exact/engine-backed draw estimates; preserve seed clusters and input hashes. | Synthetic finite-pool counterexample passes; compare estimates against engine runs with stated opponent policy and uncertainty. No evaluation edits implied. |
| P1 before ranking implementation | AUD-12 | Ranking owner: specify a durable event-application ledger and contiguous replay/checkpoint rule. | Missing middle event plus later disjoint event, partial player update, duplicates and reordered delivery all converge to a clean replay on SQLite and Mongo. No production rating activation implied. |
| Publication gate | One Piece | Content/design/artwork owners: approve exact revision, resolve artwork identity/permission gates and roster design; keep 5 held records excluded and 11 supplemental candidates separate. | Written approval and backend staging evidence against current main; zero unreviewed automatic activation. |
| P2 reproducibility | Research branches | Research owner: document Git-object inputs and hashes, distinguish artifact assertions from experiment reruns, pin runtime/dependencies. | A fresh checkout can obtain exact inputs and reproduce selected aggregate results; full-run manifests include seed schedules, versions and hashes. |

## Fix order and verification discipline

Start with writer correctness and the disclosure decision, then imports and deployment health. These are independent of choosing a ranking formula or changing gameplay. Keep fixes in separate branches so reviewers can distinguish operational correctness from product decisions.

For each confirmed defect, turn its strict xfail into a passing regression test only after the fix is verified. Do not remove assertions or relabel fixture tests as live tests. CodeRabbit review and the relevant/full regression suite are required by AGENTS.md; live Atlas checks apply when database code changes. This audit branch changes only documentation and synthetic tests.

## Intentionally not authorized here

No character publication, scoring/evaluation adjustment, ranking activation, disclosure expansion, repository-permission change, production database mutation or experimental merge is included. Approval should concern a concrete tested follow-up change, not an abstract blanket exception.
