# Independent Technical Audit Remediation Report

Branch: `feature/audit-remediation`<br>
Base: `main` at `5a7fa6c`<br>
Audit source: `review/independent-technical-audit` at `a0491fb`<br>
Prepared: 2026-11-30<br>
Scope: AUD-04, AUD-07, AUD-08, AUD-09 and AUD-10 only

## 1. Summary

This change set addresses the five findings assigned to this branch. Findings
AUD-01, AUD-02, AUD-03, AUD-05 and AUD-13 were deliberately left untouched
because they are assigned to a separate remediation stream. AUD-06, AUD-11 and
AUD-12 were out of scope for this branch.

| Finding | Severity | Status | Primary change |
|---|---|---|---|
| AUD-07 | Medium | Resolved | Readiness now requires completed recovery and initialized Telegram transport; recovery errors are surfaced in the status payload without failing readiness. Webhook registration is retried once and aborts startup on failure. |
| AUD-08 | Medium | Resolved | Startup resources are registered in an `AsyncExitStack` from the first acquisition. Partial initialization failures close acquired resources. |
| AUD-09 | Medium | Resolved | Media downloads stream with an in-iteration byte limit, a total request deadline, bounded concurrency, cancellable DNS lookups and connection-level address pinning. |
| AUD-10 | Medium | Resolved | Terminal matches, closed challenges and unused per-match locks are pruned after a bounded retention window, with durable-store fallbacks for idempotent lookups. |
| AUD-04 | Medium | Resolved | Browser selections are bound to the current published catalogue snapshot and stale selections are rejected. The public field allowlist is unchanged. |

## 2. AUD-07: readiness and webhook startup

### Finding

A failed webhook registration was logged, but the process kept running and
`/health` could return HTTP 200 based only on database readiness. Successful
database connectivity is not sufficient readiness for a webhook bot.

### Remediation

`app/main.py` now maintains explicit startup flags:

- `recovery_complete` is set only after `recover_on_startup()` returns.
- `recovery_errors` records the number of startup recovery errors.
- `transport_ready` is set after webhook registration succeeds, or after the
  polling task has been started.

The readiness callback used by `/health` requires all of the following:

1. the durable store's integrity check succeeds;
2. recovery has completed;
3. Telegram transport is initialized.

Recovery errors are read from the status payload for diagnostics. They no longer
fail readiness on their own: only per-match failures that cannot be repaired do
not justify an indefinitely failing health check, which would place the process
into a platform restart loop. Readiness continues to fail while recovery is still
in progress, so transient failures keep the service out of traffic until
recovery completes.

Webhook registration is attempted twice with a short bounded delay. If both
attempts fail, `run_bot()` raises `RuntimeError("webhook_registration_failed")`
and the process exits nonzero instead of serving traffic indefinitely.

`recover_from_store()` also retries transient pinned-manifest reads a small,
bounded number of times. After the manifest check awaits, the match is re-read
from the store so a webhook update that finalized the match during recovery
cannot be restored into the runtime cache or have timers scheduled for it. The
Telegram coordinator repeats that check immediately before restoring UI state
and arming inactivity or turn timers, restores message references from the
current match so a webhook update's newer messages are not overwritten by the
startup snapshot, and re-reads the current match after an awaited UI sync before
arming the inactivity or turn timer.

### Regression coverage

- `test_readiness_reflects_transport_and_recovery` verifies that `/health`
  stays at HTTP 503 while recovery is incomplete or transport is not ready, and
  reports persistent recovery errors in the status without failing readiness.
- `test_startup_closes_all_resources_when_webhook_registration_fails` verifies
  two registration attempts, the startup abort, and cleanup of every acquired
  resource.
- `test_recovery_retries_transient_manifest_load` verifies bounded retry and
  successful restoration after transient manifest failures.
- `test_startup_recovery_restores_ui_from_current_match` verifies the recovery
  loop uses the current manager match rather than the startup snapshot for UI
  references and timers.
- `test_startup_recovery_skips_timer_arming_after_ui_sync_race` verifies that a
  timer armed during an awaited recovery UI sync is not replaced by a stale
  timer.

### Remaining limitation

Polling mode marks transport ready once the polling task has been created; it
does not wait for Telegram's first successful `getUpdates` response. A polling
startup failure therefore still terminates the task and exits, but readiness can
be briefly reported before that failure is observed. Live Telegram delivery and
hosted health-check timing were not exercised in this environment.

## 3. AUD-08: partial startup cleanup

### Finding

Bootstrap, HTTP startup or recovery failures could escape before the cleanup
`try/finally`, leaving Telegram sessions, database clients, the HTTP runner or
background tasks alive until process teardown.

### Remediation

`app/main.py` now opens an `AsyncExitStack` before acquiring the database, match
store, bot, dispatcher, coordinator, HTTP runner and background tasks. Each
successfully acquired resource is registered immediately:

- Mongo client, character database and match store closers;
- Telegram bot session close;
- coordinator shutdown;
- HTTP runner cleanup;
- restart-notification, self-ping, polling and stop-wait task cancellation.

Cleanup is therefore LIFO and runs on normal shutdown and on failure at any
later startup stage. Background task cancellation is centralized in
`_cancel_and_await()`, which awaits the task and logs failures without masking
the startup exception.

`start_http_server()` also cleans up its `AppRunner` if `TCPSite.start()` fails,
so a partially initialized HTTP server is not leaked before the runner can be
registered with the outer stack.

### Regression coverage

- `test_startup_closes_acquired_resources_on_bootstrap_failure` verifies the
  database and store close when bootstrap fails before bot creation.
- `test_startup_closes_all_resources_when_webhook_registration_fails` verifies
  session, coordinator, HTTP runner, store and database cleanup on a late
  startup failure.
- `test_http_server_start_failure_cleans_up_runner` verifies runner cleanup when
  the TCP site cannot start.

### Remaining limitation

`AsyncExitStack` follows normal Python exception chaining: if a resource closer
itself raises while another startup exception is active, the closer exception
becomes the reported failure. Cleanup still continues for the remaining
resources. Resource construction failures inside third-party libraries before a
resource handle is returned cannot be cleaned up by this process.

## 4. AUD-09: streaming media limits and request duration

### Finding

The media pipeline downloaded the complete response body before checking
`max_bytes`. A large allowed-origin response could allocate far beyond the
declared 10 MiB bound. Redirect and URL validation did not impose a streaming
size limit or a total request deadline.

### Remediation

`app/telegram/media.py` now:

- opens responses with `client.stream()` and checks status and content type
  before reading the body;
- iterates `response.aiter_bytes()` and raises `MediaDownloadError` as soon as
  the cumulative size exceeds `max_bytes`;
- requests `Accept-Encoding: identity` and rejects any non-identity
  `Content-Encoding` before reading, because httpx decodes a compressed read
  before the byte counter sees it;
- validates every redirect target before following it, with the existing
  three-redirect bound, and rejects malformed ports before DNS work;
- applies one 20-second deadline to the entire operation, including waiting for
  a download slot, DNS validation, redirects and body streaming;
- limits concurrent media downloads to four with `_MEDIA_DOWNLOAD_SEMAPHORE`;
- resolves DNS with `dnspython`'s async resolver and an 8-second per-query
  lifetime, so a timed-out download cancels the lookup instead of leaving a
  worker thread occupied;
- pins every validated download hop to the resolved global address through an
  httpcore async network backend, retains the full validated address list and
  tries the next pinned address on connection failure, so a DNS rebind between
  validation and connect cannot route the download to a private or loopback
  address;
- uses one canonical hostname for DNS validation, pin storage and pin lookup:
  ASCII hosts (including underscore labels and IP literals) pass through
  unchanged, while Unicode hosts are IDNA-encoded with the package httpx uses;
  this prevents a Unicode host from validating one name and connecting through
  another;
- stores pins on the backend the client actually uses and releases them when the
  last in-flight download completes, so a shared sequential client cannot reuse
  stale pins or lose a concurrent caller's pins;
- fails closed when a real httpx transport cannot expose its network backend or
  when a caller supplies mounted transports, instead of silently sending
  unpinned traffic; mock transports remain exempt;
- closes a client it created on every path.

The download semaphore is held for the full lookup and request chain, and the
deadline starts before semaphore acquisition. A queued fifth download therefore
cannot wait indefinitely and then receive a fresh full timeout.

### Regression coverage

- `test_media_stream_rejects_oversize_before_full_buffer` uses a chunked async
  body, a small `max_bytes` value and a consumption counter to prove streaming
  stops before the body is exhausted.
- `test_media_rejects_encoded_response_before_reading_body` verifies compressed
  responses are rejected without consuming the body.
- `test_media_stream_enforces_total_request_duration` verifies the total
  deadline.
- `test_media_deadline_covers_semaphore_wait` verifies that the deadline also
  covers waiting for a download slot.
- `test_media_deadline_cancels_slow_dns_lookup` verifies a stalled DNS query is
  cancelled with the download deadline and no thread-pool executor is used.
- `test_async_media_validation_rejects_private_ip_literals` verifies the async
  path still rejects loopback, private and link-local IP-literal URLs.
- `test_media_download_pins_validated_address` verifies the SSRF address pin is
  applied for validated downloads, including multi-address retention and
  trailing-dot hostname normalization.
- `test_media_client_uses_pinned_network_backend` verifies the media client uses
  the pinned httpcore backend.
- `test_media_download_pins_installed_backend_with_idna_host` verifies pins are
  recorded on the installed backend with the same ASCII host httpx uses for the
  connection, and that idle pins are cleared after the download.
- `test_media_download_supports_ip_literal_target` verifies a public IP-literal
  URL still downloads instead of failing hostname encoding.
- `test_media_shared_client_discards_stale_pins_between_downloads` verifies a
  client reused for sequential downloads does not carry pins from the previous
  target.
- `test_media_rejects_real_transport_without_pinning_backend` and
  `test_media_client_build_fails_without_pinning_backend` verify a real transport
  without `_network_backend` fails closed instead of using system DNS.
- `test_media_rejects_client_with_mounted_transport` verifies a supplied client
  with mounted transports cannot bypass the pinned backend.
- `test_async_media_validation_keeps_ascii_underscore_host` and
  `test_media_download_preserves_ascii_hostname_with_underscore` verify ASCII
  hostnames are passed through unchanged by both DNS validation and pinning.
- `test_async_media_validation_rejects_invalid_port` and
  `test_media_download_rejects_invalid_port_from_pin_target` verify malformed
  ports are reported through `UnsafeMediaURLError` before DNS work and during
  pin setup.

### Remaining limitation

The 20-second deadline is a process-level bound, not a guarantee from the remote
server. DNS queries use an 8-second per-query lifetime inside that deadline.
Address pinning now covers both pipeline downloads and batch universe syncs,
which previously used an unpinned client. DNS rebinding cannot move a download
from a validated global address to a private one through this path; hostile egress
proxies, resolver behavior in every hosting environment and real Telegram media
upload behavior were not certified. Image decoding and standardization happen
after the download deadline and retain their existing independent failure
handling. `dnspython`, `httpx` and `httpcore` are declared runtime dependencies
with tested upper bounds in `requirements.txt` and `pyproject.toml`; the pinning
hook depends on the httpx/httpcore transport layout these bounds cover.

## 5. AUD-10: bounded runtime state

### Finding

Long-lived `MatchManager` state grew with completed matches, closed challenges
and per-match locks. There was no steady-state pruning path, even though
terminal history is persisted by the store.

### Remediation

`app/matches/service.py` now exposes `prune_runtime_state()` and calls it after
terminal match persistence/reconciliation and challenge persistence.

Retention rules:

- active matches are never pruned;
- terminal matches are retained for 600 seconds and capped at 64 entries;
- closed challenges are retained for 600 seconds and capped at 64 entries;
- per-match locks for terminal or missing matches are removed;
- active-player index entries that no longer point at a drafting match are
  removed;
- pruning only evicts state when a durable store exists, because the store is
  the fallback for historical and idempotent retrieval.

Idempotent operations that previously read `_matches` or `_challenges` directly
now use `get_match()` / `get_challenge()`, which fall back to the durable store
when runtime state has been evicted. This preserves resolution, cancellation,
decline and expiry behavior after pruning. Recovery also re-reads a match after
manifest validation so a concurrently finalized match is not restored.

Because the durable lookup can surface a persisted inactivity window that
recovery has not yet cached, `claim_inactivity_victory()` now checks
`inactivity_claim_expires_at` before terminal persistence. An expired claim is
rejected, so recovery still performs the required mutual-inactivity
abandonment instead of allowing an expired claimant to take a ranked win.

### Regression coverage

- `test_manager_prunes_terminal_state_but_keeps_active_matches` verifies active
  retention, terminal/challenge caps, lock removal and active-player cleanup.
- `test_expired_inactivity_claim_is_rejected` verifies an expired persisted
  claim cannot be converted into an inactivity victory.
- `test_idempotent_resolution_survives_runtime_eviction` verifies that an
  idempotent resolution succeeds from the durable store after eviction.

### Remaining limitation

Pruning is invoked on terminal/challenge persistence rather than by a periodic
background job. A process that never persists another terminal transition keeps
its existing bounded state but does not shrink further. In-memory operation
without a store intentionally retains terminal matches to preserve idempotent
lookups; that mode is not intended for long-lived production use.

Acceptance and several mutation/display paths remain cache-backed and are not
store-backed after eviction: `accept_challenge`, `switch_challenge_mode`,
`shuffle_match`, `skip_match_character`, `assign_match_role`,
`handle_turn_timeout`, `grant_turn_extension` and `update_display_state` still
read runtime state. Pruning introduces a behavior change for these stale
operations: once the 600-second window or 64-entry cap evicts the record, they
return `CHALLENGE_NOT_FOUND` or `MATCH_NOT_FOUND` instead of the prior
`CHALLENGE_NOT_OPEN`, `MATCH_NOT_ACTIVE` or `STALE_TIMEOUT_EVENT` result. Callers
should map those not-found codes to the same user-facing "no longer available"
message. This does not affect the idempotent resolution path tested here.

## 6. AUD-04: stale browser selections

### Finding

A valid browser token from catalogue version 1 still returned current character
details after version 2 was published. The token check compared the
caller-supplied version and character ID with each other but not against the
current catalogue.

### Remediation

`app/database/browser.py` now builds catalogue versions as
`ds<dataset-digest>:ctx<context-digest>`:

- the `ds` digest covers the active universes and their published dataset
  versions, prefixed by `combined` or `universe:<id>` so a combined snapshot
  cannot collide with a single-universe snapshot;
- the `ctx` digest covers the dataset digest plus universe, rarity and
  normalized query filters;
- `get_character_detail()` extracts the `ds` digest and compares it with the
  current published catalogue snapshot before returning a detail record.

A selection created against an older published snapshot is therefore rejected
after a new snapshot is published. When the caller omits `universe_id`, a token
from any currently published universe snapshot is accepted for backward
compatibility. A universe-scoped detail lookup also accepts a token from a
combined page while every active published dataset is unchanged. The returned
detail object remains restricted to the existing public allowlist: summary,
species, version label and artwork availability.

### Regression coverage

- `test_browser_rejects_stale_catalogue_selection` obtains a valid token from
  v1, publishes v2, and verifies that the old token no longer resolves.
- `test_browser_accepts_combined_page_token_for_universe_detail` verifies a
  combined-page selection still resolves through a universe-scoped detail
  lookup while the published datasets are unchanged.
- `test_browser_rejects_combined_token_after_new_universe_publishes` verifies
  that a combined snapshot cannot be mistaken for a single-universe snapshot
  after a new universe publishes a dataset.

### Remaining limitation

The catalogue token is a consistency mechanism, not an authentication secret.
Detail lookup validates the dataset snapshot but does not re-run the original
rarity/query filters because those filters are not supplied to the detail
endpoint; a token from the current dataset can still resolve a public character
that was not on the caller's filtered page. Character eligibility and the public
field allowlist are still enforced by the current published index. No private
evaluation or evidence field is exposed.

## 7. Verification record

### CodeRabbit follow-up findings resolved

| Review finding | Resolution | Regression coverage |
|---|---|---|
| Expired inactivity claims could still be accepted during recovery | Re-check the claim deadline after awaited store reads | `test_expired_inactivity_claim_is_rejected` |
| Startup UI restore could overwrite newer webhook message references | Restore references from the current manager match | `test_startup_recovery_restores_ui_from_current_match` |
| Timer could be armed from a stale snapshot after an awaited UI sync | Re-read the match after `sync_match_ui()` and skip state changes once it leaves `DRAFTING` | `test_startup_recovery_skips_timer_arming_after_ui_sync_race` |
| Combined catalogue pages could not validate universe-scoped detail tokens | Accept a combined snapshot while published datasets are unchanged | `test_browser_accepts_combined_page_token_for_universe_detail` |
| Combined and scoped catalogue digests could collide | Prefix the dataset digest with the catalogue scope | `test_browser_rejects_combined_token_after_new_universe_publishes` |
| Readiness errors from one match could restart-loop the process | Keep `recovery_errors` in status only and gate readiness on recovery completion, transport and database health | `test_readiness_reflects_transport_and_recovery` |
| DNS resolution could block the event loop | Use `dnspython`'s cancellable async resolver inside the request deadline | `test_media_deadline_cancels_slow_dns_lookup` |
| Batch media sync used an unpinned client | Build the batch client with the pinned backend | `test_media_client_uses_pinned_network_backend` |
| Address pinning kept only one address and missed trailing-dot keys | Retain all validated addresses and normalize trailing dots | `test_media_download_pins_validated_address` |
| Unicode hosts could validate one name and connect through another | Use one IDNA-encoded ASCII host for DNS, pin storage and pin lookup; fail closed on a pin miss | `test_media_download_pins_installed_backend_with_idna_host` |
| IP literals or invalid hostnames could raise outside the media error contract | Skip IDNA for IP literals, encode hostnames once and convert encoding failures to `UnsafeMediaURLError` | `test_media_download_supports_ip_literal_target` |
| A shared client could drop another download's pins when its backend was swapped | Reuse the installed backend, return it for per-download pins and clear pins when idle | `test_media_shared_client_discards_stale_pins_between_downloads` |
| A hostname was treated as an invalid IP literal during pin setup | Treat `ValueError` from `ipaddress` as "not a literal" and IDNA-encode the hostname | `test_media_download_pins_installed_backend_with_idna_host` |
| The integration guide showed the old 16-character catalogue version and omitted callback-length guidance | Update the sample to `ds<12 hex>:ctx<12 hex>` and document the 64-byte callback limit with a session-storage alternative | Documentation review |
| The guide's replacement sample still used 16- and 15-character digest parts | Use exactly 12 hex characters in both examples and keep the 30-character total | Documentation review |
| The report claimed challenge acceptance survived runtime eviction | Correct the claim and list the cache-backed operations as a remaining limitation | Documentation review |
| The report described stale-operation result changes as unchanged from prior behavior | State that pruning can change stale results to `CHALLENGE_NOT_FOUND` or `MATCH_NOT_FOUND` and callers should present a user-friendly message | Documentation review |
| A real httpx transport without `_network_backend` could silently lose address pins | Fail closed on missing pinning support for real transports, bound httpx/httpcore to tested releases and keep the mock bypass | `test_media_rejects_real_transport_without_pinning_backend`, `test_media_client_build_fails_without_pinning_backend` |
| The default-client path assigned `_network_backend` directly and bypassed the fail-closed helper | Build the default client with `_build_media_http_client()` and attach through `_attach_pinned_backend()` for both branches | `test_media_client_build_fails_without_pinning_backend` |
| IDNA encoding rejected ASCII hostnames containing underscores | Encode only non-ASCII hosts; pass ASCII hosts through in async validation and pin setup | `test_async_media_validation_keeps_ascii_underscore_host`, `test_media_download_preserves_ascii_hostname_with_underscore` |
| An invalid URL port could raise a raw `ValueError` after DNS validation | Convert malformed ports to `UnsafeMediaURLError` and validate before DNS work, including redirect targets | `test_async_media_validation_rejects_invalid_port`, `test_media_download_rejects_invalid_port_from_pin_target` |
| Mounted httpx transports could bypass the pinned backend | Reject clients carrying mounted transports before any media request | `test_media_rejects_client_with_mounted_transport` |

Commands run from the repository root:

```text
python -X utf8 -m pytest tests/test_audit_remediation.py -q
python -X utf8 -m pytest -q
coderabbit review --committed --base main --agent
```

Final results on 2026-11-30:

- Focused regression suite: `35 passed`.
- Full regression suite on the rebased tree with Strategic Gameplay 3.0,
  Character Archive 2.0 and intelligent restart notifications: `311 passed`.
- CodeRabbit: iterative findings resolved; the final committed-diff review after
  rebasing onto `main` at `5a7fa6c` reported `0 findings`.

The focused suite covers readiness through the production callback, webhook
registration failure, bootstrap cleanup, HTTP runner cleanup, polling failure
propagation, media size/encoding/deadline/semaphore behavior, media address
pinning, runtime pruning, durable idempotent lookup, expired inactivity claims,
manifest retry, current match UI restoration and stale/combined-page browser
selections.

One intermediate full-suite run during development reported `271 passed,
1 failed`: the existing 5,000-character browser performance test exceeded its
5-second warm budget by about 0.6 seconds under load. The same test passed when
rerun in isolation, and the final full suite passed without failures.

## 8. Operational notes

- `/health` intentionally returns HTTP 503 during startup until recovery and
  transport initialization complete. Deployment health checks need a startup
  grace period at least as long as recovery and Telegram registration.
- A webhook registration failure now exits the process; the platform's restart
  policy is the recovery mechanism.
- Media size and duration limits are enforced per download. The existing
  four-download semaphore bounds aggregate concurrent media work.
- Runtime pruning depends on durable match history. Do not disable the store in
  a long-lived deployment.
- No gameplay rules, scoring formulas, profile rendering, authorization checks,
  approved UI or character evaluations were changed.
