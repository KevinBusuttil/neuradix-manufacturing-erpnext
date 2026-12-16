# Current status and compatibility

Updated: **16 December 2026** (on 15 December, at Kevin's request PR #17, ADR-0012 increment 2, below, merged at
`1a17c1f`, with Manufacturing PR #46; post-merge CI run 49575040702 passed: package and
frappe-site. Each merge commit holds its head's tree, and the automated Codex review of each head
found nothing. Record PR #18 merged at `2351d5c`, post-merge CI run 49593408626 passed;
record PR #19 at `27c266b`, post-merge CI run 49626866103 passed;
record PR #20 at `cbac7df`, post-merge CI run 49635673148 passed on a re-run (the first attempt stopped
before any test when the runner's `packages.microsoft.com` package source returned 403);
record PR #21 at `b361df1`, post-merge CI run 49645515622 passed;
record PR #22 at `fde8b0d`, post-merge CI run 49658787310 passed;
record PR #23 at `c0aeddb` on 16 December, post-merge CI run 49731052786 passed;
record PR #24 at `71a50bc` the same day, post-merge CI run 49768644833 passed; record PR #25 at `81f0d60` the same day, post-merge CI run 49785602456 passed; record PR #26 at `925486b` the same day, post-merge CI run 49806048273 passed. Increment 2 was built on 15 December: the material operations and output payload
version 2 on test configurations only, contract still `0.7.0-draft`. Earlier that day Kevin selected it, the material operations on
test configurations only: 50 material rows and the 16 KiB canonical UTF-8 payload are enforced
independently, the 4 KiB result bound kept, and an oversized payload is refused before any receipt
or posting, never truncated or split; return and quarantine warehouses are configured per site,
synthetic in tests. The minimum posting rights are established first, on a disposable site. Record
PR #16 merged at `f0dad56`, post-merge CI run 49494233511 passed. Earlier that day, at Kevin's request PR #14, the ADR-0012 valuation run, merged at
`8675dbb` and PR #15, ADR-0012 increment 1, contract `0.7.0-draft`, below, at `20a593c`, with
Manufacturing PRs #43 and #44; post-merge CI runs 49484474510 and 49484538229 passed: package and
frappe-site. 14 December 2026: increment 1 built; before it, ADR-0012 checks on a disposable site and its valuation run, no app change. Record PR #11 merged at `2569b87`, post-merge CI run 49232465240
passed: package and frappe-site; no code change. 13 December 2026: record PR #10 merged at `3936a8a`, post-merge CI run 48154094638
passed; `lot_date_in_future` and the Operator fencing residual accepted for development; no code
change. 8 December 2026: ADR-0010 checks and one EN-02 fix, EN-03 increment 1, contract
`0.5.0-draft`, then increment 2, contract `0.6.0-draft`, below; merged that day at Kevin's
request in PRs #7, #8 and #9, the last at `2432fb7`, with Manufacturing PRs #25–#29; post-merge CI run 48148462167 failed in one test whose case variant of a random lot code equalled the code when its random digits held no letter, about one run in 43, fixed with this record). Merged executable baseline before them `fb226ff` (PR #5, 6 December 2026; post-merge CI run 47705296561 passed): EN-01 scoped identity and read-only Work Order API, and
EN-02 durable command receipts and outcome discovery (selected 5 December 2026), on
**ERPNext v16 only** (Kevin's explicit decision of 29 November 2026; see the
[plan](implementation-plan.md#override-erpnext-v16-is-the-only-target-29-november-2026)), wire
contract `0.4.0-draft`, **development** maturity, evidence below. The previous baseline was
`550f250` (PR #4, 30 November 2026; post-merge CI run 46370202590 passed), contract `0.3.0-draft`.
EN-03 (first output posting) is selected: Kevin accepted ADR-0010's business decisions for
development on 8 December 2026. Its increment 1 (the contract) and increment 2 (posting on test
configurations only, below) are merged; nothing posts on a production site. Not connector certification
(EN-05) and not an M2 acceptance claim.

The [approved connector direction](implementation-plan.md#approved-connector-direction) makes
this companion the ERP-side part of an independent Manufacturing product's ERPNext connector.
The planned shared Rust interface lives in Manufacturing. The current implementation remains
ERPNext-only. Manufacturing's bounded **MF-02C** neutral connector/read boundary merged together
with this v16 move (Manufacturing PR #11). EN-02 merged together with
Manufacturing's MF-02 increment 6 (this repository's PR #5, then Manufacturing PR #12); the production intent's business policies stay pending. No other real ERP connector is implemented
or certified by this decision.

| Area | Status |
|---|---|
| Installable Python/Frappe app metadata | Implemented |
| Target ERP | Frappe/ERPNext v16 only (qualified pair v16.61.0 / v16.61.0, merged in PR #4); v15 no longer supported |
| Capability metadata endpoint | Implemented; contract 0.3.0-draft (merged in PR #4); 0.4.0-draft (EN-02, merged in PR #5) adds `commands`, `principal.command_access` and `discover_command_outcome: true`; Guest and non-principals denied |
| Scoped integration identity | Implemented: `Neuradix Integration Reader` role (Work Order read only), principal and Manufacturing Site records, server-side scope |
| Work Order list/detail and deletion markers | Implemented read-only; submitted and cancelled orders; keyset pagination; exact decimals |
| Least-privilege enforcement | Route allowlist for principals (`auth_hooks`), scope hooks on Work Order and its child rows, explicit filters in every method |
| Shared ERP-neutral connector/read boundary | Implemented in Manufacturing (MF-02C, merged); no companion change |
| Durable transactional command receipts | Implemented (EN-02, merged in PR #5): `Neuradix Command Receipt`, `Neuradix Integration Operator` role, `submit_command`, `command_outcome`, `fence_command`; only a synthetic test-only command type exists |
| ERPNext stock/production posting | EN-03 in progress: increment 1 (contract `0.5.0-draft`) and increment 2 (contract `0.6.0-draft`: posting and the posted-output read, registered only on test configurations) merged; disabled elsewhere (`post_stock`/`post_production` false) |
| Material inputs (ADR-0012) | Increment 1 merged (PR #15): contract `0.7.0-draft` with the Operator reads of an order's stock entries and of WIP stock, implemented. Increment 2 merged (PR #17): the four material command types and output payload version 2, executable only where the site config sets `allow_tests` and `neuradix_enable_material_posting` (version 2 also the output flag); `post_stock`/`post_production` stay false |
| Quality and maintenance synchronization | Planned EN-04 |
| Supported production connector | Pending EN-05 and physical integration qualification |
| Machinery control | Owned by Robotics Platform; never implemented here |

## ADR-0012 increment 2: material operations on test configurations (15 December 2026; merged in PR #17 at `1a17c1f`)

Record: [validation](validation/adr-0012-increment-2-2026-12-15.md); rules in the
[API contract](api-contract.md) (operation rules and output version 2). Contract unchanged at
`0.7.0-draft`: increment 1 defined the types, schemas and codes.

- **Rights, measured first** on a disposable v16.61.0 site: a material posting needs exactly the
  existing Poster role (Work Order and BOM read; Stock Entry and Serial and Batch Bundle create,
  write and submit).
- **Operations**: transfer for manufacture into the WIP with explicit rows and lots and no For
  Quantity; the order return (Completed or Closed) to the site's return warehouse; expired lots to
  the site's quarantine warehouse as a plain transfer; consumption-only entries; output version 2
  with measured rows and BOM shares under both backflush bases, cumulative over the order and net
  of what its outputs already posted. Version 1 and `as_configured_in_erp` post alike.
- **Bounds** (Kevin's decision 1): 16,384 canonical UTF-8 payload bytes and 50 rows per list,
  independently, refused before any receipt (417); the 4 KiB result bound kept.
- **One lock** (`plan:` or `order:`) for material and output postings, the order re-read under
  `FOR UPDATE` after ERPNext posts and the entry read back; any difference rolls the effect back.
- **Two adversarial review rounds**: seven confirmed or plausible findings fixed, each with a test
  that fails with its fix removed (11 mutations).
- **Evidence**: `test_material_posting` 38 tests and `test_material_bounds` 7, all passing; fast
  suite 89 OK; schema check clean; full real-site suite on the final code (`5b5cf07`): 208 tests,
  OK; with the CI-found fixture fix (`a1d7ddf`) and MariaDB's snapshot isolation on, as in CI: 208
  tests, OK.
- **Remaining**: per-order entitlement in a shared WIP is Manufacturing's (increment 3); a
  quarantine move does not reduce what the order may return; Kevin may relax the conservative
  choices listed in the record.

## ADR-0012 increment 1: material contract 0.7.0-draft (14 December 2026; merged in PR #15)

- `GET stock_entries` (an order's submitted and cancelled Stock Entries: neutral kind, amendments,
  rows with out-of-site warehouses withheld, lots from the row's own bundle (a cancelled row's from
  the bundle ERPNext keeps as cancelled, on the row's own leg; two such bundles are refused), the
  receipt only when a
  committed receipt of the site names the entry) and `GET wip_stock` (one WIP warehouse's stock by
  item and lot), Operator only, keyset-paged, one statement per page; no price, valuation or
  remarks.
- The detail gains `tracking` per required item and `required_items_version` (form `ri1`, with
  published vectors); capabilities gain four settings facts and two schema ids.
- Transfer, return and consumption command types, their payloads, results, codes and remarks
  prefixes, and output payload version 2 (`explicit_rows`), are defined only: no site lists or
  accepts them until increment 2.
- Evidence on `test.localhost` (Frappe/ERPNext v16.61.0, MariaDB): 7 new site tests (a committed
  journey over HTTP: transfer, cancelled and amended plain transfer, companion-posted output, the
  order's return; access and 404 cases; forged and mismatched receipts; withheld locations and
  cross-order amendments; the ri1 version) and the full suite, 168 tests, passed with capture; all
  examples recaptured. Fast tests: 81 passed. After the review fixes: 9 stock-read site tests and
  the full suite, 170 tests, and 82 fast tests passed.
- After review (two rounds): a cancelled entry reported `lots: null` on batch rows, because ERPNext
  unlinks a row's bundle and clears its batch on cancel; fixed as above, with site tests that cancel
  a batch transfer to WIP, a plain transfer back and the order's return, and plant a second bundle
  (three mutations caught). Round 2: a receipt is reported only on an entry of a kind its command
  type posts; rows are grouped by detail row, and two rows of one index are refused rather than
  merged; cursors keep names in UTF-8 and bind the order or warehouse by digest, so a 140-character
  name of any script fits the 1024-character bound (six mutations caught). The size text now
  counts UTF-8 bytes: 50 rows fit only with short names (refused at 140 ASCII characters and with 40
  characters of a 3-byte script), so Manufacturing must also bound the payload's bytes. The command
  request table names `0.7.0-draft`.

## ADR-0012 checks: measured material inputs (14 December 2026)

Manufacturing's ADR-0012 (accepted for development on 14 December 2026) relies on how v16.61.0
treats transfers to work in progress, measured consumption, returns and raw-material batches.
Checked on a disposable site:
[validation record](validation/adr-0012-erpnext-2026-12-14.md); probe in
`tools/validation/adr0012`. Direct document operations only: no companion operation, contract or
right was added or checked, and `post_stock`/`post_production` stay false. After review the probe's
guard reads only the site's own configuration (a bench-wide flag is refused; the ADR-0010 probe's
guard has the same change, checked the same way), its cases were
corrected and extended (stopped and closed orders, cancellation in an order's own WIP, the two
transfer caps, unmeasured surplus), and every command was rerun once on a new site; the record
reports that run. A second review corrected one count and added `leftovers` (an order's return
after a plain transfer back, in its own WIP, and a lot that expired in WIP), run once on that site.

After ADR-0012 was accepted, `valuation` ran once on the same site, as the first step of its
increment 1: under both backflush bases the finished good is valued from the measured raw-material
rows as submitted, loss included (RM-V1 12 where the BOM says 10 gave 29.8 per unit, against 27 at
the BOM share), and a consumption entry after the order completed charges its cost to
`Stock Adjustment` without changing the finished good's value.

## ADR-0010 checks and a rejected effect's side effects (8 December 2026)

Merged in PR #7 at `fdf915c` on 8 December 2026.

Manufacturing's output-recording decision record (ADR-0010, then proposed; accepted for development
the same day) was checked on a disposable
v16.61.0 site on MariaDB 11.8.10: batch dates of a delayed posting, both backflush bases, the
rights a posting needs, a refused posting's side effects and concurrent posting on one Production
Plan. Results, reproduction and limits:
[validation record](validation/adr-0010-erpnext-2026-12-08.md); probe in
`tools/validation/adr0010`. One companion change followed: a durable rejection now runs the
rollback watchers its effect registered and drops its webhooks (`commands.discard_work_since`), so
a refused posting leaves no uncommitted document in Frappe's cache; every watcher runs even if one
fails. The tests fail when any part is removed (six mutations). A refused save's global-search
entry stays queued in Redis, as after any Frappe rollback; ADR-0010 proposes how EN-03 avoids it.
No posting operation exists; `post_production` stays false.

## EN-03 increment 2: posting on test configurations, contract 0.6.0-draft (8 December 2026; merged in PR #9 at `2432fb7`)

Implemented as the [contract](api-contract.md#posting-increment-2) specifies: the
`record_production_output` effect (early refusals, the companion's plan or order lock, batch
creation with the lot's production date, ERPNext's `make_stock_entry` with the declared loss,
checks after submit, refusal mapping, global search deferred to commit), the posted-output read
`production_output` and the Poster role with exact rights. Registered only where the site sets
`allow_tests` and `neuradix_enable_output_posting` (CI does; a production site sets neither);
`post_production` stays false. The caller is the test suite.

Evidence on the local bench (v16.61.0 pair, MariaDB 10.11.14, site `test.localhost`):
full bench suite 161 tests OK; fast tests 59 OK; ruff and schema check clean. The posting tests
commit their orders and entries, so run them on a disposable site;
`test_request_parameters_cannot_expand_scope` now reads every page, so a site holding over 200
orders no longer fails it. `test_output_posting` (32 tests) posts over real HTTP threads with
API keys, including concurrent postings on one order and on one plan, an ERP user posting beside
the companion, frozen stock and accounts, cancellation and deletion read back, and a company's transaction deletion. Mutations caught (each makes a test
fail): the Poster check, the Poster-without-Operator rule, the output read opened to Readers, the
rights check before the batch insert, migrate keeping Poster rows on other DocTypes, global search
left on during the effect, a lock per order instead of per plan, a batch of another item accepted,
an opening lot accepting an existing batch.

One adversarial review of the diff (authorization, the Poster role and its one permission bypass,
the output read): no authorization bypass. Its seven findings and three suspicions were each
verified twice, by read-only source tracing and by reproduction on the bench; the confirmed ones
are fixed, each with a test and a mutation the test catches:

- Lot codes with `<` or `>` answered 409 with nothing recorded, every resend alike, and an
  untracked lot's remarks were sanitized and cut; the codes are now refused by the schema. The
  batch insert's other refusals (`Batch`, `New Batch …`, a code held as another batch's
  `batch_id`) are durable codes instead of 409 or 417; a Document Naming Rule on Batch, which
  renames the batch, is `lot_policy_mismatch` (it gave `erp_validation`, or a 500 with one setting).
- The reconciliation read trusted the entry name, which Frappe reuses after the newest entry of a
  series is deleted: it reported another order's entry as the posted output (reproduced). It now
  requires the remarks line carrying the key.
- A back-dating refusal caused by a concurrent commit was a durable `period_closed`; it is now 503
  `CommandRetryable` (a ledger row dated after now stays `period_closed`).
- The allowance bound (1.36 of 1 at 36 % gave `erp_validation`), quantities ERPNext's float
  rounding changes at precision 4 or more (`loss_mismatch`; now `precision_exceeded` at 10^(15 − p)
  or more), plain refusals attributed to a mapped caller instead of the raiser, and `mask` kept by
  migrate on the integration roles' rows.
- A new lot dated after the ERP's date posted, lengthening shelf life (and 9999-12-31 gave a 500);
  now `lot_date_in_future`, a draft code accepted for development on 13 December 2026.
- Accepted residual (confirmed 13 December 2026): an Operator without the Poster role can fence its site's output
  keys. No second review round: the first found no important issue.

An automated review of the PR then found that the read ran its statements at READ COMMITTED: a
deletion and a reuse of the name between them paired this entry's header with another entry's rows,
another site's included (reproduced). The entry, rows, amendment and batch now come from one
statement; the new test commits both changes during the read and fails on the previous code.

Not run: a production-like site, real tablets.

## EN-03 increment 1: contract 0.5.0-draft (8 December 2026; merged in PR #8 at `0a0fc35`)

Specified in the [contract](api-contract.md#output-recording-en-03): the
`neuradix.erpnext.record_production_output` payload, result and refusal codes (not executable:
submitting it answers `UnsupportedCommandType`); `CommandRetryable` (503) for a deadlock, lock wait
timeout or snapshot conflict in an effect, now live for every command type; the order fingerprint
`wo1` with vectors; the detail's output-recording facts (effective backflush basis, BOM loss, live
item settings, whole-number unit, advisory plan-row headroom read with ERPNext's own computation and
no locks); `erp_settings`, `principal.posting_access` (always false) and the
`production_output.v1` schema (method in increment 2). The posting role is decided, not built.

Evidence on the local bench (v16.61.0 pair, MariaDB 10.11.14), before the final full run:
`test_http_api` (12 tests) and `test_commands_http` (27) OK, also capturing the examples, and the
five new `TestOutputRecordingFacts` tests OK; fast tests 52 OK. Mutations caught: a locking plan-row
read (the no-lock HTTP test fails with a 500 `QueryTimeoutError`), the retryable mapping removed
(both retryable tests answer 500), a constant fingerprint `creation` (the fingerprint test fails).
The deadlock case is simulated (the effect raises `QueryDeadlockError`); real concurrent deadlocks
are increment 2's tests. The full suite result is recorded in the PR.

Review before the pull request (one adversarial pass, each finding verified on the bench) found and
fixed:

- **Scope (important):** ERPNext counts every order on a plan row, whatever its Company or
  warehouses, so the headroom disclosed another site's order quantity. The row's quantities are
  now withheld when the plan belongs to another Company or another draft or submitted order on the
  row lies outside the site. Tests: another site's draft, then submitted, then cancelled; an order
  spanning two sites; another Company's plan. Mutations caught: no plan-Company check, no
  other-order check, drafts ignored, the spanning rule dropped.
- **Availability:** Frappe stores a script's `100/3` allowance as `33.333333333333336` (reproduced),
  and a negative one from the form; either made `capabilities` answer 500 for every site. The
  allowance is now truncated to 9 digits or null. Mutations caught: no truncation, negatives not
  null.
- **Outcome truth (EN-02 path):** a commit whose `after_commit` callback raised a 417 and whose
  check read failed answered that 417 (reproduced: "nothing recorded" for a committed command). It
  now answers 500 `CommandOutcomeUnknown`. Mutation caught: the old re-raise.

A second round, run because the first found important issues, found and fixed:

- **Outcome truth (fence):** a fence whose `after_commit` callback raised, and whose key a later
  generation applied before the check, answered the 417. The check now compares the receipt with
  its state before the transaction: unchanged answers the error, anything else
  `CommandOutcomeUnknown`. Test: the race forced with patched internals over real HTTP threads.
  Mutations caught: the old re-raise (417 returned), a fenced key's prior state dropped.
- **Scope:** the row's own warehouse could name another site (now withheld), and the one-snapshot
  assumption is now checked (withheld unless autocommit is off at REPEATABLE READ or
  SERIALIZABLE). Sub-assembly rows are now tested. Mutations caught: no warehouse check, no
  snapshot guard, no autocommit condition, assembly-row reference hard-coded.
- Accepted as documented: a failure before the commit with a failed check answers unknown;
  principals granted two sites see rows shared between them withheld; the reported allowance is
  advisory against ERPNext's float.

## EN-02 evidence (merged in PR #5, 6 December 2026)

Executed in a cloud workspace on the local disposable bench of the EN-01 v16 record: Frappe
v16.61.0 (`8b19f8c`), ERPNext v16.61.0 (`d770a3a`), Python 3.14.6, MariaDB 10.11.14, Redis 7.0.15,
site `test.localhost`.

```bash
bench --site test.localhost set-config neuradix_enable_synthetic_commands 1   # allow_tests already set
bench --site test.localhost migrate
CI=1 NEURADIX_CONTRACT_CAPTURE_DIR=<dir> bench --site test.localhost run-tests --app neuradix_manufacturing_erpnext
```

- Real-site suite: **107 tests, OK** (final run; also OK in the run before it). That is the 65 EN-01
  tests (one expectation changed: `discover_command_outcome` is now true), 19 in-process EN-02 tests
  (`test_commands.py`) and 23 HTTP EN-02 tests (`test_commands_http.py`). An earlier full run
  passed 105 tests, before two session-restore tests were added.
- Covered over real HTTP with API-key authentication, each request on its own connection: commit
  and replay (no second effect; a later generation of the same delivery replays); same key with
  another payload or origin (409, receipt unchanged); durable rejection (savepoint rolled back,
  queued after-commit work discarded, replayed); faults before the effect, after the effect and at
  commit (nothing persisted, lookup `not_found`, the same request then commits once); a failing
  after-commit callback (answer still `committed`); lost response recovered by lookup and resend;
  six concurrent duplicates (exactly one effect, the others replay or answer 503); a duplicate
  waiting on a held key and replaying its outcome; a duplicate beyond the 5 s wait (503
  `CommandKeyBusy`); a lookup racing a held key (`not_found` without waiting); a fence racing a
  held key beyond 2 s (`in_progress`, nothing recorded), waiting for a committing holder
  (`committed`) and for a failing holder (`fenced`, the late request then answers `fenced`); fence
  then late request (`fenced`), a higher generation applying over the fence, a fence never
  lowered, fencing a final receipt (unchanged); rejection over a fence; other site and Company
  (409 / `not_found`, 403 for an unauthorized site); a rotated principal discovering, replaying
  and fencing its predecessor's keys; Guest, Reader-only principal, Operator role alone, disabled
  principal, principal with an extra role (403), disabled user and bad secret (401); invalid
  envelopes, hash mismatch, invalid lookup/fence parameters (417); the synthetic type unavailable
  without its configuration (417, no command types in capabilities); wrong HTTP methods and `cmd`
  smuggling (403); Frappe's generic list/count/get/report and `/api/v2` routes to receipts (403
  for both Reader-only and Operator principals). In process: receipt immutability, deletion and
  rename refusal, System Manager read only, the configuration gate, discarding a rejected effect's
  queued work, session isolation and lock-wait restore, route hook decisions (including desk
  pages, which cannot render their HTML 403 over WSGI on this asset-less bench), install, migrate
  and uninstall role handling.
- Lifecycle on `test.localhost` (not on a second fresh site, see below): `uninstall-app` (with its
  backup) dropped all four app tables, 42 test receipts included, disabled both roles and left no
  Custom DocPerm for either role or for Work Order; `install-app` recreated both roles (desk access
  off), one read-only Work Order row for the Reader role, none for the Operator role, and the
  receipt DocType readable only by System Manager; two further `migrate` runs kept that state.
  The two full runs above followed this reinstall.
- Mutation checks, applied to the bench copy only: removing the rejection's savepoint rollback
  (2 HTTP tests fail), not discarding the rejected effect's queued work (1), letting Frappe commit
  at the end of the request instead of the method (the fail-at-commit and fail-after-commit tests
  error: the callback exception escapes Frappe's handler and no answer is produced), a fence
  off-by-one (3), skipping the hash comparison on replay (1) and resolving a Reader-only principal
  for submission (caught in process; over HTTP the route hook still refuses it).
- Contract capture: the committed examples (`command_result_*`, `command_outcome_*`,
  `fence_result_*`, `capabilities*.json`, read examples and `errors.json`) were replaced by this
  capture; a later capture had identical shapes.
- Fast checks on Python 3.14: ruff check and format, schema generation check, 41 unit tests
  (including the published hash vectors and Manufacturing's canonical-form vectors), wheel build
  of 0.4.0.
- **GitHub CI** (MariaDB 11.8, a fresh site with `allow_tests` and
  `neuradix_enable_synthetic_commands`, the full real-site suite and the package job): passed on
  `e6b198c` (runs 47506540900, 47506544099) and on the review-fix head `fdb2e5a` (runs
  47509553098, 47509559760), on the final head `0e35f73` (runs 47510165373, 47510168316) and, after
  the merge on 6 December 2026, on `main` at `fb226ff` (run 47705296561). The READ COMMITTED isolation of the command methods therefore also
  holds on MariaDB 11.8 with `innodb_snapshot_isolation`.
- **Review:** a multi-agent adversarial review of the EN-02 diff (atomicity, contract, security,
  tests) reported 9 findings; one was confirmed and fixed in `fdb2e5a`: the synthetic operation
  answered 500 (an unknown outcome to a caller) instead of 417 `InvalidCommand` for a correctly
  hashed payload whose `behaviour` was a list or object. The HTTP validation test now sends nine
  such payloads (each 417, nothing recorded); a mutation reverting the fix fails it. The other 8
  were refuted for EN-02 (no reachable failure today); the operation rules they motivate for EN-03
  are now stated in `integration/operations.py`: `apply` never commits, rolls back or runs DDL; a
  durable rejection then dropped queued commit callbacks without running rollback watchers or
  trimming Frappe's webhook queue (fixed on 8 December 2026, see below). The capabilities schema
  now describes `command_types` as unique pairs sorted by the pair, as implemented. After the fix:
  real-site suite 107 tests OK, ruff, schema check and 41 unit tests clean.
- **Manufacturing consumer** (Manufacturing PR #12, merged after this one at `6b8a441`; vendored
  contract at `fdb2e5a`): its ERPNext
  client and adapter decode every observed fixture and refuse the negative fixtures; its live tests
  against this companion on the same local v16 bench pass: discovery and fencing through the
  site's binding, and end-to-end delivery by Manufacturing's real outbox worker of the synthetic
  command (a lost committed answer confirmed applied, a 500 before the effect fenced and retried
  once under generation 2, a lost durable rejection confirmed rejected, abandon changing nothing
  here). Manufacturing's CI repeats them in its `erpnext-live` job.
- **Not executed:** the lifecycle on a second, freshly created site (creating the database
  administrator that `bench new-site` needs was not permitted in this workspace; CI's fresh site
  covers install only); any stock, production or posting behaviour (none exists). The synthetic
  command proves the receipt boundary only; it is not posting qualification.

## EN-01 on ERPNext v16 evidence (merged in PR #4)

Executed on 29 November 2026 in a cloud workspace on a local disposable bench: Frappe v16.61.0
(`8b19f8c`), ERPNext v16.61.0 (`d770a3a`), Python 3.14.6, Node 24.22.3, MariaDB 10.11.14 (inside
Frappe v16's supported 10.6–11.8 range; CI runs 11.8) and Redis 7.0. The pull request's CI on its
final head `e11a569` and the post-merge CI on `550f250` (run 46370202590) passed on the pinned CI
stack; the record below is otherwise kept as written at review time.

- The unchanged v15 code failed on v16 in four ways, each fixed:
  1. **Permission hook semantics.** v16 treats any falsy `has_permission` hook result as a
     denial (v15 skipped `None`). The hook's `None` ("no objection") would have denied **every**
     user Work Order read, ERPNext's own users included. It now returns `True`; it still cannot
     grant, because role DocPerms are checked separately.
  2. **Bound query parameters.** v16 applies permission-query conditions in its query-builder
     engine and binds every query's values, so a raw SQL condition's `%` broke the `%`-in-name
     case. The conditions are now query-builder terms with bound values.
  3. **Test runner.** v16 runs `before_tests` only for `IntegrationTestCase` tests, and ERPNext v16
     removed its `before_tests` hook. The suite's base class and bootstrap were adapted (see
     [development](development.md)).
  4. **Job Cards on cancel.** v16 keeps an order's Job Cards when it is cancelled, so the test
     fixtures delete them before deleting the order.
- Real-site suite: 65 tests pass on a freshly created site. Reverting fix 1 fails three
  permission tests, including the ERPNext Manufacturing User keeping Work Order read; reverting
  fix 2 fails the `%`-in-name test.
- Lifecycle on a second fresh site: `install-app` adds the role's read-only Custom DocPerm (with
  Work Order's copied standard rows) and enables the role; `bench migrate` succeeds and keeps it;
  `uninstall-app` leaves no Work Order Custom DocPerm, disables the role and removes the app's
  DocTypes.
- Contract capture on v16: every response has the same fields, value formats and error statuses
  and `exc_type`s as the v15 capture; only `contract_version`, `target_erpnext_major`, timestamps
  and generated names differ. The examples were replaced with the v16 capture.
- Manufacturing's live synchronization tests (`live_companion`, 2 tests) pass against this v16
  site over real HTTP with token authentication. They need two fixture entry points added for v16:
  `make_work_order_ref` (v16 Work Order documents cannot be serialized by `bench execute`) and
  `delete_work_order` (Job Cards first).
- A source review of v15 against v16 covered the HTTP/authentication and identity/permission
  areas; the other planned review areas did not run (review capacity ran out), so the real-site
  suite remains the evidence there. Its verified v16 differences (Restrict IP enforced for tokens,
  `SessionExpired` for stale cookies, sharing on list reads, child rows checked through the parent,
  reads during maintenance, orjson encoding, new headers, company-restriction hooks, field masking,
  new `/api/v2` discovery and MCP routes) leave the consumer's contract unchanged; they are
  documented in the [API contract](api-contract.md) and the
  [runbook](integration-identity.md), and the principal route test now covers the new routes.
- Fast checks on Python 3.14: ruff, schema generation check, 19 unit tests, wheel build. Ruff
  0.12.12 notes that Python 3.14 support is in preview; it still checks and passes.
- Not executed: upgrading an existing v15 site with the companion to v16 (no such deployment
  exists; development only), MariaDB 11.8 locally (CI only), and any stock or posting behaviour.

## EN-01 evidence (ERPNext v15, historical)

Executed on 28 September 2026 on disposable sites of the pinned pair (Frappe v15.98.0, ERPNext
v15.87.2, MariaDB 10.6, Redis 6, Python 3.11, Node 18):

- Real-site suite, 65 tests, passing on an upgraded site (`bench migrate`) and on a freshly created
  site (`after_install`); `uninstall-app` then left no Work Order Custom DocPerm, disabled the role
  and removed the DocTypes. Includes real HTTP token-authentication tests through Frappe's WSGI
  application.
  Covered: Guest denial, authenticated user without role, ERPNext Manufacturing User, role without
  principal, disabled principal and user, principal gaining another role, Administrator,
  unauthorized/unknown/disabled sites, identical not-found for foreign/draft/missing identifiers,
  403 for principals on `/api/resource`, `frappe.client` count/get/validate_link/child lists, `/api/v2`,
  `cmd` dispatch and non-API paths while other users keep their routes; in-process confinement of
  `get_list`, counts, child-table lists and document checks; role DocPerm required; no
  BOM/Item/Warehouse access; sharing does not escape the API; request parameters cannot widen scope; exact decimals beyond float precision, ERP time zone labelling,
  gapless keyset pagination across identical `modified` values, page-size and cursor validation,
  stopped/closed/cancelled/amended orders, BOM change through amendment, site-scoped deletion
  markers whose cursor never scans other scopes, restored and reused-name deletion markers,
  hidden cross-site amendment sources, `%` in scope names, sites refused after warehouse
  re-parenting makes them overlap, the role DocPerm required by all three read methods, and loud
  failure on out-of-contract stored values. Uninstall disables the role and restores standard Work
  Order permissions unless the copied rows were customized.
- Mutation checks: disabling the route allowlist, the query-condition hook, the child-row
  conditions, the document hook, the extra-role check, the explicit WIP filter, `%`-safe
  escaping, the overlap re-check, amendment-source scoping or the deletion DocPerm check each
  made the suite fail. Removing only the Company filter of the deletion scan did not, because its warehouse
  filters already imply the Company (a redundant layer).
- Fast checks: ruff, schema generation check, 19 unit tests, wheel build.
- A multi-agent review of the EN-01 diffs found 21 issues across the coordinated repositories;
  the companion ones (escaping, name reuse after deletion, restored markers, overlap drift,
  disclosure through `amended_from`, DocPerm on deletions, test and doc gaps) are fixed and
  covered by the tests above.
- Non-API paths (desk, private files) are refused by the route hook; on the asset-less test bench
  Frappe cannot render its HTML 403 page, so those paths are tested by invoking the hook with real
  werkzeug requests rather than through the WSGI application.

The merged `main` revision `9176b62` passed
[CI run 36463977846](https://github.com/KevinBusuttil/neuradix-manufacturing-erpnext/actions/runs/36463977846)
on 28 September 2026: `package` and `frappe-site` jobs both succeeded. This recorded run is
evidence for that executable baseline; no fresh test run is claimed here. Customer configuration
review and acceptance remain open.

### Local environment deviations (not code changes)

For the v16 evidence, GitHub was reachable over git, so Yarn fetched `air-datepicker` and
`install-app` resolved `erpnext` from `sites/apps.txt` without workarounds.

The cloud workspace that produced the v15 evidence above blocks `codeload.github.com` and
`api.github.com`. Frappe's `air-datepicker` JS dependency was therefore built from the same Git
commit into a yarn offline mirror, and `install-app` was run through a wrapper that answers Frappe's
required-app GitHub lookup locally (`erpnext` → `frappe/erpnext`). CI performs the standard steps.

## Compatibility

Qualified test target: Frappe v16.61.0 / ERPNext v16.61.0 only, with exact tags
pinned in CI (Python 3.14, Node 24, MariaDB 11.8, Redis 7). v15 is no longer supported: the
package dependency ranges are Frappe `>=16.51.0,<17.0.0` (the command layer uses
`CallbackManager.cut`, added in v16.51.0) and ERPNext `>=16.0.0,<17.0.0`, which permit development
installation on other v16 releases without certifying them.

Contract 0.4.0-draft (EN-02, merged in PR #5) replaces 0.3.0-draft: command methods, the Operator role, four
command schemas and the capability additions; read payloads change only in `contract_version`.
Manufacturing moved to it in the same coordinated increment (Manufacturing PR #12).

Contract 0.3.0-draft replaces 0.2.0-draft: `target_erpnext_major` is 16 and the observed
examples come from v16; shapes, value formats and error statuses are unchanged. Manufacturing's
consumer requires the exact version, so both repositories change and deploy together.

Contract 0.2.0-draft replaced 0.1.0-draft: `maturity` is `development`, `read_work_orders` is
true, and `schema`, `read_contracts`, `limits`, `sync`, `principal` and `source` were added.
The capability endpoint now also answers integration principals. Manufacturing consumes the
contract from its vendored copy; update both repositories together.

## Known limits

- One Company and one warehouse subtree per Manufacturing site; orders spanning sites are excluded.
- Some ERPNext paths change required-item quantities or renamed references without a new
  `modified`; full reconciliation and detail refresh are required (see the API contract).
- Deletion markers come from Frappe's Deleted Document log and miss bulk company deletion.
- ERP timestamps inherit Frappe's naive local storage; the recommended overlap covers DST fall-back.
- The integration role's Custom DocPerm freezes Work Order's copied standard permissions on that
  site until reviewed (Frappe behaviour for any custom permission).
- No audit log of reads is written; access is recorded only by Frappe's request logging.
- On ERPNext v16 a cancelled Work Order keeps its Job Cards; deleting the order (which produces the
  deletion marker) requires deleting them first.
- Public File attachments are readable by anyone by Frappe design; attach nothing sensitive
  publicly to Work Orders.

- Command receipts are never purged (retention is a pending business decision) and are dropped
  with the app's tables on uninstall; keep the uninstall backup if they must survive.
- Only the synthetic test command type exists; production sites list no command types.

Commercial milestones remain open. Update this file after each implementation increment.
