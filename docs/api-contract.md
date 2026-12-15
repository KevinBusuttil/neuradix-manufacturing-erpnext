# Companion API contract

Contract version **0.7.0-draft** (EN-01 reads, EN-02 command receipts and outcome discovery,
EN-03's output recording and ADR-0012's material inputs, on ERPNext v16; posting runs only on test
configurations, and the material command types are defined but not executable). Draft
contracts can change incompatibly before 1.0; consumers pin the exact
`contract_version` and the per-payload `schema` identifier.

## Connector ownership and approved direction

The [approved direction](implementation-plan.md#approved-connector-direction), dated
29 November 2026, is binding unless Kevin explicitly overrides it. This is the **ERPNext
companion wire contract**, not the universal Manufacturing connector contract. Manufacturing
owns the shared Rust interface, normalized business models and adapter; this app owns ERPNext
authentication, scope, native document semantics and future transactional methods.

Manufacturing's bounded increment **MF-02C** introduces that neutral read boundary; it needed no
companion change. Kevin's [v16 decision](implementation-plan.md#override-erpnext-v16-is-the-only-target-29-november-2026)
did: this contract targets ERPNext v16 since `0.3.0-draft`. Frappe's `message` envelope, Work Order naming,
warehouse subtree mapping, timestamps, version comparisons and deletion rules below remain
ERPNext adapter concerns. They must not become requirements imposed on future ERP connectors.
A demonstrated compatibility need must be documented and versioned explicitly with coordinated
consumer tests and manifest updates, as `0.3.0-draft` to `0.7.0-draft` are.

The first complete workflow uses ERPNext; later real connectors follow customer needs and
separate qualification. Optional operations are capability-declared, and unsupported operations
stay unavailable. Assign one ERP stock/accounting authority per stock pool. EN-02's
receipt/outcome contract ([below](#commands-receipts-and-outcome-discovery-en-02-contract-040-draft))
is coordinated with Manufacturing's MF-02 increment 6; it carries no business intent, whose
policies stay pending.

## Published read contract

Machine-readable JSON Schemas (Draft 2020-12) and responses observed on a real Frappe v16.61.0 /
ERPNext v16.61.0 site are published with the app:

| Payload | Schema | Observed example |
|---|---|---|
| Capabilities | [`neuradix.erpnext.capabilities.v1`](../neuradix_manufacturing_erpnext/contracts/neuradix.erpnext.capabilities.v1.schema.json) | [capabilities.json](../neuradix_manufacturing_erpnext/contracts/examples/capabilities.json) |
| Work Order page | [`neuradix.erpnext.work_order_page.v1`](../neuradix_manufacturing_erpnext/contracts/neuradix.erpnext.work_order_page.v1.schema.json) | [work_order_page.json](../neuradix_manufacturing_erpnext/contracts/examples/work_order_page.json) |
| Work Order detail | [`neuradix.erpnext.work_order_detail.v1`](../neuradix_manufacturing_erpnext/contracts/neuradix.erpnext.work_order_detail.v1.schema.json) | [work_order_detail.json](../neuradix_manufacturing_erpnext/contracts/examples/work_order_detail.json) |
| Deletion markers | [`neuradix.erpnext.work_order_deletion_page.v1`](../neuradix_manufacturing_erpnext/contracts/neuradix.erpnext.work_order_deletion_page.v1.schema.json) | [work_order_deletion_page.json](../neuradix_manufacturing_erpnext/contracts/examples/work_order_deletion_page.json) |
| Capabilities (operator principal) | as above | [capabilities_operator.json](../neuradix_manufacturing_erpnext/contracts/examples/capabilities_operator.json) |
| Command request (sent, not returned) | [`neuradix.erpnext.command_request.v1`](../neuradix_manufacturing_erpnext/contracts/neuradix.erpnext.command_request.v1.schema.json) | hash vectors: [command_hash_vectors.json](../neuradix_manufacturing_erpnext/contracts/examples/command_hash_vectors.json) |
| Command result | [`neuradix.erpnext.command_result.v1`](../neuradix_manufacturing_erpnext/contracts/neuradix.erpnext.command_result.v1.schema.json) | `command_result_{committed,replayed,rejected,fenced}.json` |
| Command outcome lookup | [`neuradix.erpnext.command_outcome.v1`](../neuradix_manufacturing_erpnext/contracts/neuradix.erpnext.command_outcome.v1.schema.json) | `command_outcome_{committed,rejected,fenced,not_found}.json` |
| Fence result | [`neuradix.erpnext.fence_result.v1`](../neuradix_manufacturing_erpnext/contracts/neuradix.erpnext.fence_result.v1.schema.json) | `fence_result_{fenced,committed,in_progress}.json` |
| Output command results (EN-03) | as command result | `command_result_output_{committed,lot}.json` |
| Capabilities (poster principal) | as capabilities | [capabilities_poster.json](../neuradix_manufacturing_erpnext/contracts/examples/capabilities_poster.json) |
| Posted output (EN-03) | [`neuradix.erpnext.production_output.v1`](../neuradix_manufacturing_erpnext/contracts/neuradix.erpnext.production_output.v1.schema.json) | `production_output_{submitted,cancelled,deleted}.json` |
| Order fingerprint (EN-03) | — | vectors: [order_fingerprint_vectors.json](../neuradix_manufacturing_erpnext/contracts/examples/order_fingerprint_vectors.json) |
| Error statuses | — | [errors.json](../neuradix_manufacturing_erpnext/contracts/examples/errors.json) |

Schemas are generated by `tools/build_contract_schemas.py`; do not edit them by hand. The private
Manufacturing repository vendors these files verbatim with a SHA-256 manifest. Change a contract
here first, then resynchronize Manufacturing in the same coordinated increment.

## Identity and scope

A **Manufacturing site** is one physical production location served by a Neuradix Manufacturing
deployment. It is not a Frappe site: the Frappe site is the ERP instance (reported as
`source.instance`). In this contract version a Manufacturing site maps to exactly **one ERPNext
Company and one warehouse subtree** (a `Neuradix Manufacturing Site` record with a `root_warehouse`).
One ERP instance can serve several Companies and sites; one Company can have several sites with
non-overlapping subtrees. The mapping cannot be edited after creation; changing it means a new site ID.
Overlap is validated when a site is saved and re-checked on every request: if later warehouse
re-parenting nests one site's subtree in another's, both sites are refused (403) until repaired.

A Work Order belongs to a site when its Company is the site's Company, it is submitted or cancelled,
its Target Warehouse is in the subtree, and its Work-In-Progress Warehouse is empty or also in the
subtree. Default source and scrap warehouses may be shared stores and do not decide membership.
An order spanning two sites belongs to neither.

The **integration principal** is a dedicated Frappe user that holds the
`Neuradix Integration Reader` role (desk access off), optionally the EN-02
`Neuradix Integration Operator` role, and no other role, and has an enabled
`Neuradix Integration Principal` record listing its sites. Scope is resolved on the server from the
authenticated user on every call. Request parameters can select one of those sites but never add a
site, Company or warehouse; unknown parameters are ignored by Frappe and cannot widen scope.
Administrator and System Manager are bootstrap identities and are **not** integration principals.
A principal is refused if its user is disabled, its record is disabled, it holds any other role,
or the requested site is unknown, disabled or not listed — all with the same `PermissionError`.
See [integration identity](integration-identity.md) for provisioning and revocation.

The role grants read on Work Order through one Custom DocPerm and nothing else. Three layers
keep it narrow:

1. **Route allowlist.** An `auth_hooks` entry runs after Frappe authenticates each request and
   refuses (403) every request from a user holding the role (or the EN-02 Operator role) except a
   plain `GET` to the four methods below on `/api/method/` or `/api/v1/method/` and, for Operator
   holders, the three command methods with their own HTTP method. `/api/resource`, `frappe.client.*`
   (including the `validate_link` and `get(filters=...)` existence oracles), report view,
   search, `/api/v2`, `cmd` dispatch, desk pages and private files are closed to principals.
2. **Frappe permission hooks.** `permission_query_conditions` (Work Order and its Work Order Item
   and Work Order Operation child rows) and a deny-only `has_permission` hook confine the role to
   the principal's sites on every in-process read path. On v16, Frappe checks child-row lists
   (`parent_doctype` set) through the parent Work Order condition joined on `parent`, so the child
   hooks are a defensive extra layer rather than the active one. The conditions are query-builder terms, so
   Frappe v16 binds company and warehouse names as parameters (a `%` in a name stays literal); the
   hook returns `True` for "no objection", because v16 treats any falsy result as a denial.
3. **Explicit filters.** The methods below select with the site's Company, lifecycle and warehouse
   filters and re-check membership. Document sharing, which Frappe lets override a denying hook on
   single-document checks and, on v16, on list and count reads too, therefore cannot widen their
   results.

## Methods

The read methods are authenticated `GET` requests to `/api/method/neuradix_manufacturing_erpnext.api.v1.<method>`
(the EN-02 command methods are described [below](#commands-receipts-and-outcome-discovery-en-02-contract-040-draft),
and the Operator reads of ADR-0012 [further below](#material-inputs-adr-0012-contract-070-draft)).
Use Frappe token authentication (`Authorization: token <api_key>:<api_secret>`) held server-side.
Frappe returns the payload inside `message`. Query-string values are strings.

| Method | Parameters | Returns |
|---|---|---|
| `capabilities` | — | Capability profile; `principal` lists the caller's sites (null for bootstrap administrators) |
| `work_orders` | `site` (required), `page_size` 1–200 (default 50), and either `modified_since` (RFC 3339 with offset, inclusive) or `cursor` | One page of submitted and cancelled orders ordered by (`modified`, `name`) |
| `work_order` | `site`, `name` | One order with required-item and operation rows |
| `work_order_deletions` | `site`, `page_size`, and either `deleted_since` or `cursor` | Deletion markers for orders that were in the site when deleted |

| Condition | HTTP | `exc_type` |
|---|---|---|
| No credentials (Guest) | 403 | PermissionError |
| Guest request carrying an expired or unknown `sid` session cookie (v16) | 401 | SessionExpired; the backend sends no cookies |
| Valid token from an address outside the user's Restrict IP list (v16 enforces it for tokens) | 401 | AuthenticationError |
| Invalid API key or secret, or disabled user | 401 | AuthenticationError |
| Not a principal, extra role, disabled principal, or unauthorized/unknown/disabled site | 403 | PermissionError |
| Principal calling any other route, or a read method with any method other than GET | 403 | PermissionError |
| Order missing, draft, or outside the site | 404 | DoesNotExistError (identical for all cases) |
| Invalid `page_size`, cursor, timestamp or cursor+since combination | 417 | ValidationError |
| Companion not installed or method missing on that ERP | 417 | ValidationError (Frappe's "failed to get method"); check `capabilities` first |
| Stored ERP value outside the contract (for example a negative or over-wide quantity) | 500 | ContractDataError; the page fails instead of skipping the record |

Error bodies are not part of the contract: on v16 a principal (a Website User) never receives
tracebacks or exception text, only `exc_type`. Other v16 transport differences that leave the
contract unchanged: responses are encoded with orjson, so non-ASCII text arrives as raw UTF-8
instead of `\u` escapes (the parsed values are identical); every response carries
`Cache-Control: no-store,no-cache,must-revalidate,max-age=0`, and 401/403 responses may carry an
OAuth `WWW-Authenticate` header, which the consumer ignores. During `maintenance_mode` v16
serves these reads from a read-only transaction by default, where v15 answered 503
`SessionStopped`; set `allow_reads_during_maintenance: false` in the site configuration to keep
the v15 behaviour.

## Work Order DTO rules

- `name` is the ERP document identifier. A global reference is (`source.instance`, `company`, `name`).
- `lifecycle` is `submitted` (docstatus 1) or `cancelled` (docstatus 2). Drafts are never exposed.
- `status` normalizes ERPNext's status (`not_started`, `in_process`, `completed`, `stopped`,
  `closed`, `cancelled`, `submitted`); unrecognized values are `unknown` and `erp_status` keeps the
  raw text. ERPNext Stopped, Closed and Completed are ERP facts, not Manufacturing operational close.
- Quantities are exact strings from DECIMAL(21,9) columns read with `CAST(... AS CHAR)`: no float,
  no exponent, no trailing fraction zeros, at most 12 integer and 9 fraction digits. All Work Order
  and required-item quantities are in the respective `stock_uom`; ERPNext stores no other unit here.
- Timestamps are ERP wall-clock values labelled with the ERP system time zone offset
  (`source.erp_time_zone`), always with six fraction digits. They are ERP time, not site time.
  Date-only fields stay `YYYY-MM-DD`. In a repeated DST hour the first occurrence is used.
- `version` is the exact stored `modified` value in fixed-width `YYYY-MM-DD HH:MM:SS.ffffff`
  form, so string order equals stored order. Use it to detect and order changes, not as a clock.
- `amended_from` names the cancelled order this one amends, only when that order is in the same
  site; otherwise it is null. A replacement is found through `amended_from` on the amending order.
- BOM, Item, Warehouse, Workstation and Operation are referenced by name. The detail read adds a
  few derived facts from the order's BOM, item, stock unit, plan row and Manufacturing Settings,
  read server-side for a permitted order without a DocType permission check on those records
  (EN-03, [below](#output-recording-facts)); nothing else is read from linked records, and never a
  ledger, price or valuation. A changed BOM appears as a different `bom_no` (a draft edited
  before submission, or an amendment whose `amended_from` names the cancelled order).

## Incremental refresh

1. Start a pass with `modified_since` = (latest `modified_at` already applied) minus
   `sync.recommended_overlap_seconds` (3900 s) from capabilities, or omit it for a full scan.
2. Follow `next_cursor` until it is null. A cursor is opaque, bound to its method and site, and
   carries position only; scope is re-checked on every call. Every cursor fits the 1024-character
   bound, even with 140-character names in any script.
3. Upsert items by `name`; ignore an item whose `version` equals the stored one. Do not advance a
   stored watermark past a record that failed to apply.
4. Read `work_order_deletions` the same way. Apply a marker only when the stored record's
   `version` is not newer than the marker's `last_version`: Frappe can reuse a deleted order's
   name (its naming series steps back), and a newer stored version belongs to the new order.
   Restored deletions are also reported, because Frappe restores a cancelled order as a draft,
   which is no longer exposed.
5. Run a periodic full scan and treat orders absent from it as no longer in scope.

The overlap covers long transactions committing an older `modified` late and the repeated local
hour when the ERP zone leaves DST. A page may hold fewer than `page_size` items while `next_cursor`
is non-null. Full reconciliation is required because ERPNext and Frappe change or remove data
without a new `modified` value in some paths:

- required-item `transferred_qty`, `consumed_qty` and `returned_qty` are written with
  `update_modified=False` by `update_required_items`; refresh the detail of active orders before
  relying on material quantities;
- Item or Company renames rewrite references without touching `modified`;
- an order moved out of a site (for example by re-parenting a warehouse) simply stops appearing;
- company transaction deletion removes rows without Deleted Document markers, and old Deleted
  Document rows can be purged.

The deletion scan is filtered to the site's Company, lifecycle and warehouses in SQL, so a cursor
only ever refers to the site's own deletion markers.

## Compatibility and versioning

Additive fields, removed fields and changed meanings all change the payload `schema` or the
contract version while the contract is a draft. Manufacturing rejects unknown fields and exact
version mismatches until 1.0 so drift fails loudly in tests rather than in production. A breaking
change publishes a new `.vN` schema alongside the old one where a migration window is needed.
Release tags of both repositories are recorded in the compatibility matrix before pilots.

`0.7.0-draft` (14 December 2026) replaces `0.6.0-draft` for ADR-0012's increment 1
([below](#material-inputs-adr-0012-contract-070-draft)): the Operator methods `GET stock_entries`
and `GET wip_stock` and their schemas `stock_entry_page.v1` and `wip_stock_page.v1`; `tracking`
per required item and `required_items_version` (ri1) in the detail; four `erp_settings` members
and two `commands` schema ids in capabilities; the material command types, payloads, results and
rejection codes (not executable); the output payload version 2. Version 1 output payloads, the
other reads and the command methods are unchanged apart from `contract_version`. A `0.6.0-draft`
consumer refuses this contract.

`0.6.0-draft` (8 December 2026) replaces `0.5.0-draft` for EN-03 increment 2
([below](#output-recording-en-03)): `record_production_output` becomes executable where the site
configuration enables it for tests (`allow_tests` and `neuradix_enable_output_posting`; a
production site sets neither and lists no such type); the method `GET production_output` and its
error `OutputNotFound` (404); the Poster role, reported by `principal.posting_access`; the lot
code pattern spells out ECMAScript's white space (Python's and Rust's `\s` differ from it) and also
refuses C1 control characters and `<` and `>`; the rejection code `lot_date_in_future`. Payloads
are otherwise unchanged apart from `contract_version`. A `0.5.0-draft` consumer refuses this
contract.

`0.5.0-draft` (8 December 2026) replaces `0.4.0-draft` for EN-03's contract: the payload, result and refusal codes of
`neuradix.erpnext.record_production_output`; the retryable error `CommandRetryable` and the
unknown-outcome error `CommandOutcomeUnknown`; the order detail's output-recording facts; `erp_settings`, `principal.posting_access` and
`commands.production_output_schema` in capabilities; the new schema `production_output.v1`. Nothing
posts: the command type is not executable and `operations.post_production` stays `false`. A
`0.4.0-draft` consumer refuses this contract.

`0.4.0-draft` (5 December 2026) replaces `0.3.0-draft` for EN-02: three command methods and the
Operator role; new schemas `command_request.v1`, `command_result.v1`, `command_outcome.v1` and
`fence_result.v1`; in capabilities `operations.discover_command_outcome` becomes `true` and
`commands` and `principal.command_access` are added. The read payloads are unchanged apart from
`contract_version`. A `0.3.0-draft` consumer refuses this contract.

`0.3.0-draft` (29 November 2026) replaces `0.2.0-draft` for the move to ERPNext v16:
`target_erpnext_major` is `16`, the observed examples were captured on Frappe v16.61.0 / ERPNext
v16.61.0, and every other field, value format and error status is unchanged (the v16 capture
differs from the v15 one only in timestamps and generated names). A `0.2.0-draft` consumer refuses
this contract and a `0.3.0-draft` consumer refuses the v15 companion.

## Commands, receipts and outcome discovery (EN-02, contract 0.4.0-draft)

EN-02 adds durable, scoped **command receipts** and authorized **outcome discovery**. It is
infrastructure for recovering uncertain deliveries (Manufacturing MF-02 increment 6). It implements
**no production or stock posting**: the only executable command type is a synthetic, test-only
operation that proves the transaction boundary on disposable sites and is unavailable in
production (see [synthetic operation](#synthetic-test-operation)). The business policies of
Manufacturing's production-intent draft (partial and repeated output, actual consumption versus
backflush, batches and serials, unit conversions, overproduction, posting dates, corrections,
retention) stay **pending** and are not encoded here.

Four facts stay distinct: physical completion (Manufacturing/Robotics), Manufacturing acceptance
(its own intake receipt), the **ERP receipt** described here, and confirmed ERP posting (EN-03: a
committed receipt of a posting operation). A committed synthetic receipt is evidence of the
transaction boundary only.

### Roles and routes

- `Neuradix Integration Operator` (new) grants no DocType permission and has desk access off;
  install and every migrate remove any Custom DocPerm granted to it. A principal holds
  `Neuradix Integration Reader` and optionally this role; any other role still disqualifies it, and
  the Operator role alone does not make a user a principal (every call answers 403). The Reader
  role is unchanged.
- The route allowlist additionally lets a principal holding the Operator role call `POST`
  `submit_command`, `POST` `fence_command` and `GET` `command_outcome`, each only with that HTTP
  method and without a `cmd` value. A Reader-only principal gets 403 there, from the route hook and
  again inside each method. Every other route stays closed, including Frappe's generic routes to
  the receipt DocType.
- Receipts are stored in the `Neuradix Command Receipt` DocType. Only System Manager may read them
  (in desk); nobody may write, delete or rename them outside the command methods.

| Method | HTTP | Parameters | Returns (`message`) |
|---|---|---|---|
| `submit_command` | POST, JSON body | `command` (object below) | `neuradix.erpnext.command_result.v1` |
| `command_outcome` | GET | `site`, `key` | `neuradix.erpnext.command_outcome.v1` |
| `fence_command` | POST, JSON body | `site`, `key`, `through_generation` (JSON integer 1 to 2^53−1) | `neuradix.erpnext.fence_result.v1` |

The POST methods take a JSON body (`Content-Type: application/json`), for example
`{"command": {...}}`; form-encoded values arrive as strings, so a form-encoded
`through_generation` is refused (417 `InvalidCommand`).

### Command key and scope

- **Key**: a lowercase hyphenated UUID, not nil. Manufacturing sends its outbox `message_id`, so the
  key is its delivery identity end to end; the originating Manufacturing command travels in
  `origin`.
- **Uniqueness**: one receipt per key per **ERP instance** (Frappe site), enforced by the receipt
  DocType's primary key (`name` = key), not by an in-memory check.
- **Ownership**: a receipt belongs to the Manufacturing site, and therefore the Company, it was first
  recorded for. It also records the ERP instance and the principal user that first recorded it.
- **Visibility**: a receipt is returned to a caller who, at the time of the call, is an enabled
  principal holding the Operator role and authorized for the receipt's (enabled) site. It is not
  limited to the original principal, so a rotated integration user can still discover outcomes.
- A key whose receipt belongs to another site answers lookups with `not_found` and submissions or
  fences with 409 `CommandKeyConflict`, without further detail.

### Command request

`command` members (all required; unknown members are refused):

| Member | Rule |
|---|---|
| `schema` | `neuradix.erpnext.command_request.v1` |
| `contract_version` | `0.7.0-draft` |
| `key` | Command key (above) |
| `generation` | Integer 1 to 2^53−1: Manufacturing's delivery lease generation, the fencing token |
| `site` | Manufacturing site ID |
| `command_type` | `^[a-z][a-z0-9_]{0,39}(\.[a-z][a-z0-9_]{0,39}){1,4}$`; must be available on this ERP instance |
| `payload_schema` | Same pattern followed by `.v` and a version 1–9999 |
| `payload` | JSON object in the canonical subset below, nested at most 128 levels, at most 16 KiB canonical; then validated by the command type's own payload rules (unknown payload members are refused) |
| `origin` | `command_id`, `receipt_id`, `correlation_id`, `submitted_by`: UUIDs of the Manufacturing command, its intake receipt, correlation and submitting user. Stored and returned unchanged |
| `payload_hash` | `sha256:` and 64 lowercase hex digits (below) |

**Canonical hash.** `payload_hash` is the SHA-256 of the UTF-8 canonical JSON of the object with
exactly the members `command_type`, `origin`, `payload`, `payload_schema` and `site` (not `key`,
`generation`, `schema`, `contract_version` or `payload_hash`). Canonical JSON is Manufacturing's
canonical form v1, a subset of RFC 8785: object members sorted by key in UTF-16 code-unit order
(for ASCII keys this equals code-point order), no whitespace; strings escape `"` and `\`, use
`\b \t \n \f \r` for those controls and `\u00xx` (lowercase hex) for other controls below U+0020,
everything else raw UTF-8 without normalization (a lone surrogate is refused); numbers are
integers within 2^53−1 in minimal form (quantities are decimal strings); fractions, exponents
(including integral values such as `1.0`) and other numbers are refused. The server recomputes the
hash and refuses a mismatch; it never trusts the client's value. The hash algorithm is named
`sha256-canonical-v1` in capabilities.

Vectors: [`contracts/examples/command_hash_vectors.json`](../neuradix_manufacturing_erpnext/contracts/examples/command_hash_vectors.json)
(`schema` `neuradix.erpnext.command_hash_vectors.v1`, `contract_version`, `algorithm`; `vectors`:
`name`, the five-member `input`, its `canonical` text and `payload_hash`; `invalid`: `name`, the raw
`input_json` and the refusal `reason`, one of `non_integer_number`, `integer_out_of_range`,
`invalid_unicode`). The companion's fast tests check them, and also Manufacturing's own
canonical-form vectors.

The same key with the same hash is the same command, whatever its `generation`; with another hash
it is a conflict.

### Submission semantics

`submit_command` runs in its own database transaction at READ COMMITTED: it ends Frappe's
authentication transaction (which wrote nothing), sets the session isolation and key wait limit,
and restores both when it returns.

1. Validate the envelope, recompute the hash, resolve the principal (Operator role, authorized
   site), the command type and its payload rules. A failure here records nothing.
2. Claim the key by inserting the receipt. A concurrent request for the same key waits for the
   first transaction to commit or roll back (up to the key wait limit, 5 s; then 503
   `CommandKeyBusy`, nothing recorded; a database deadlock on the key answers the same) and then
   sees its outcome.
3. If a receipt exists:
   - committed or rejected with the **same** hash: return it with `replayed: true`; the effect is
     not repeated;
   - committed or rejected with **another** hash, or the key belongs to another site: 409
     `CommandKeyConflict`;
   - fenced through a generation **at or above** the request's: return outcome `fenced`
     (`replayed: false`); nothing is applied or recorded;
   - fenced through a **lower** generation: apply the command on that receipt (step 4); the
     receipt keeps its `fenced_through`.
4. Apply: under a savepoint the operation runs. An operation signals a **durable rejection** by
   raising `CommandRejected` with a stable code before any work that cannot be rolled back; the
   savepoint is rolled back, after-commit work the operation queued (callbacks, realtime events,
   webhooks, jobs enqueued after commit) is discarded, the rollback watchers it registered run (they
   clear Frappe's document cache of rows the savepoint removed; all run even if one fails, and a
   failure then rolls back the whole transaction as below), and the receipt is recorded as
   `rejected` with that code. A deadlock, lock wait timeout or snapshot conflict while the effect
   runs or the receipt is saved rolls back the whole transaction, receipt included, and answers
   503 `CommandRetryable`: nothing is recorded and the same request can be sent again. Any other
   failure also rolls back the whole transaction and answers an error (500): the request can be
   sent again too, but the caller cannot tell from the answer whether something committed before
   the failure was seen, so it looks the key up.
5. The method **commits explicitly** before it builds the answer. Frappe would otherwise serialize
   the answer before its own end-of-request commit, and a failing commit there (a `before_commit`
   callback raising) is not rolled back in v16. If the commit fails, the transaction is rolled back
   and neither receipt nor effect persists (500). If an `after_commit` callback fails once the data
   is committed, the committed receipt is detected and returned (the failure is logged). The
   receipt read back as the transaction found it (absent for a new key) means nothing was
   committed, and the error is the answer. If the check cannot be made (the receipt cannot be read
   back), or the receipt was changed by another transaction since (a fenced key applied by a later
   generation, or a key claimed by a concurrent request), the answer is 500
   `CommandOutcomeUnknown`, never the failing callback's own error, whose 417 or 403 would read as
   "nothing recorded". A failure before the commit whose check then fails also answers
   `CommandOutcomeUnknown`, although nothing was committed: the caller looks the key up, as for any
   500. If the response is lost after the commit, sending the same request again or looking it up
   returns the committed receipt.

While a submission is in flight its receipt exists only inside its own uncommitted transaction
(internally in an `applying` state that is never committed); lookups do not see it, and the
companion never reports a `pending` receipt.

### Lookup and fencing

`command_outcome` is a plain consistent read at READ COMMITTED: it never waits for or blocks
another transaction. `status` is `committed`, `rejected`, `fenced` or `not_found`. **`not_found`
proves only** that, at that read, no receipt or fence for the key was visible in the caller's
authorized scope. It does **not** prove that an in-flight or later request with that key cannot
still commit, or that the key is unused at another site.

`fence_command` is how Manufacturing obtains authoritative evidence that a key will not apply. It
serializes with submissions on the key (wait limit 2 s):

- a committed or rejected receipt is returned unchanged (the outcome is final);
- otherwise the receipt records `fenced_through = max(existing, through_generation)` and the answer
  is `fenced`. From the commit of that answer, **no request with this key and a generation at or
  below `fenced_through` will ever apply on this ERP instance**; a request with a higher generation
  can (Manufacturing's authorized retry under the same key). A fence is never lowered;
- `in_progress`: another transaction holds the key beyond the wait limit (or a deadlock occurred);
  nothing was recorded; ask again;
- a key whose receipt belongs to another site: 409 `CommandKeyConflict`.

`in_progress` from a fence is the only "still running" signal.

### Results

`command_result.v1`, `command_outcome.v1` and `fence_result.v1` are closed objects
(`additionalProperties: false`) whose members are always present:

- `schema`, `contract_version`, `generated_at` and `source` as in the reads; `site` is the same
  Site object as in the reads (`site_id`, `company`, `root_warehouse`); `key` (string);
- result: `outcome` (`committed`, `rejected` or `fenced`) and `replayed` (boolean);
- lookup and fence: `status` (lookup: `committed`, `rejected`, `fenced`, `not_found`; fence:
  `committed`, `rejected`, `fenced`, `in_progress`);
- `receipt`: null only for `not_found` (lookup) and `in_progress` (fence); otherwise a receipt whose
  `status` equals the answer's `outcome`/`status`.

Every receipt member is always present:

| Receipt member | Meaning |
|---|---|
| `key`, `site_id` | The command key and the owning Manufacturing site |
| `status` | `committed`, `rejected` or `fenced` |
| `command_type`, `payload_schema`, `payload_hash` | As submitted; null on a fence that no request has applied |
| `origin` | `{command_id, receipt_id, correlation_id, submitted_by}` as submitted; null on a fence that no request has applied |
| `applied_generation` | Generation of the request that committed or was rejected; null for a fence |
| `fenced_through` | Highest fenced generation, or null |
| `recorded_at` | ERP time of the receipt's last change, in the same offset format as `modified_at` |
| `result` | Committed only: the operation's result object (at most 4 KiB canonical); otherwise null |
| `rejection_code` | Rejected only: stable code (`^[a-z][a-z0-9_]{0,63}$`); otherwise null |
| `native_refs` | Always an array: `[{doctype, name}]` (at most 64) of documents the effect created or changed when committed, empty otherwise |

| Error | HTTP | `exc_type` | Recorded? |
|---|---|---|---|
| Invalid credentials or disabled user | 401 | AuthenticationError | No |
| Guest, not a principal, no Operator role, extra role, disabled principal, unauthorized or unknown site, wrong HTTP method, `cmd` present | 403 | PermissionError | No |
| Same key with another hash; key owned by another site | 409 | CommandKeyConflict | No |
| Malformed envelope, version, unknown member, key, generation or payload (also `key`/`through_generation` of lookup and fence) | 417 | InvalidCommand | No |
| Recomputed hash differs | 417 | PayloadHashMismatch | No |
| Command type not available on this instance | 417 | UnsupportedCommandType | No |
| Key held by another transaction beyond the wait limit, or a deadlock on it (submit) | 503 | CommandKeyBusy | No |
| Deadlock, lock wait timeout or snapshot conflict in the effect or the receipt save (submit) | 503 | CommandRetryable | No; the transaction rolled back |
| A commit failed and could not be checked, or its receipt changed since | 500 | CommandOutcomeUnknown | Unknown: look the key up |
| Any other failure, including a failing commit | 500 | (Frappe type) | No; the transaction rolled back |

As for the reads, error bodies carry only `exc_type` for a principal. Observed examples of each
answer and error are in `contracts/examples/` (`command_result_*`, `command_outcome_*`,
`fence_result_*`, `capabilities_operator.json`, `errors.json`).

### Synthetic test operation

`neuradix.test.synthetic_effect` (payload schema `neuradix.test.synthetic_effect.v1`) exists only
to prove the transaction boundary in disposable integration tests. It is available only when the
site configuration sets both `allow_tests` and `neuradix_enable_synthetic_commands`; production
sites set neither, so it answers `UnsupportedCommandType` and capabilities list no command types.
It posts nothing to stock, production or accounts.

Payload `{"marker": 1–64 characters, "behaviour": ..., "hold": optional boolean}`. Behaviours:
`commit` inserts one `ToDo` (the effect) and returns `{"todo": name}`; `reject` inserts it and
queues after-commit work, then raises a durable rejection (`synthetic_rejected`);
`fail_before_effect`, `fail_after_effect` and `fail_at_commit` (a `before_commit` callback raises)
fail the transaction; `fail_after_commit` raises in an `after_commit` callback once the data is
committed; `fail_after_commit_unverifiable` raises a `ValidationError` there and makes the next
receipt read fail, so the commit cannot be checked. The faults are transient: they fail the first
attempt of a key in the serving process and apply normally (or return the committed receipt) when
the same request is sent again. `hold: true` parks the request in
its open transaction until the test releases it, to create races deterministically.

### Capabilities (0.4.0-draft)

`operations.discover_command_outcome` is `true` (lookup and fencing are implemented); posting
operations stay `false`. `principal.command_access` (boolean) tells whether the caller holds the
Operator role. A new `commands` object:

| Member | Value |
|---|---|
| `request_schema`, `result_schema`, `outcome_schema`, `fence_schema` | `neuradix.erpnext.command_request.v1`, `…command_result.v1`, `…command_outcome.v1`, `…fence_result.v1` |
| `key_scope` | `erp_instance` |
| `hash` | `sha256-canonical-v1` |
| `command_types` | `[{command_type, payload_schema}]`, each pair once, sorted by `command_type` then `payload_schema`; empty in production |

### Retention

Receipts are kept; no purge exists, and the DocType refuses deletion and renaming. A retention
policy is a pending business decision. **Uninstalling the app drops the receipt table** (Frappe
removes an app's DocTypes and cannot be told to keep one); `bench uninstall-app` backs the site up
first unless `--no-backup` is given. Keep that backup when receipts must survive: without its
receipt, a resent command would apply again.

### Decisions and corrections recorded with the implementation (5 December 2026)

- Answer and receipt shapes as agreed with Manufacturing's coordinator: the members listed under
  [Results](#results), always present; `origin` as one object; `native_refs` always an array;
  `command_types` as `{command_type, payload_schema}` objects; the vectors file format above.
- The draft said "Frappe commits ... when the method returns". Frappe v16 serializes the answer
  before its end-of-request commit and does not roll back a failing one, so the methods commit
  explicitly (step 5).
- The draft did not bound payload nesting: 128 levels, as Manufacturing's JSON parser (serde_json)
  also refuses deeper input.
- `CommandKeyBusy` (submit) and `in_progress` (fence) also cover a database deadlock on the key.
- A failing `after_commit` callback after the commit no longer looks like a failure (the committed
  receipt is returned); the synthetic `fail_after_commit` behaviour proves it.
- The synthetic faults are transient per key, so the same request can be resent successfully.

## Output recording (EN-03)

Manufacturing's ADR-0010 (in the private Manufacturing repository; accepted for development on
8 December 2026) decides how finished output is recorded as one
ERPNext Manufacture Stock Entry per accepted intent. EN-03 is delivered in three increments:
(1) this contract, (2) the companion's posting operation, its posting role and the posted-output
read, tested with a test-only caller, and (3) Manufacturing's commands, policy and reconciliation.
**Increment 2 posts on test configurations only**: the command type is registered only where the
site configuration sets both `allow_tests` and `neuradix_enable_output_posting` (CI's and the
disposable test sites); elsewhere submitting it answers 417 `UnsupportedCommandType` and
`commands.command_types` does not list it. `operations.post_production` stays `false`. Posting is
enabled on a real site only after Kevin's go-ahead and the capability gate.

### Command `neuradix.erpnext.record_production_output`

Payload schema `neuradix.erpnext.record_production_output.v1`, sent inside `command_request.v1`
(the request schema binds this payload to this command type). All members are required and unknown
members are refused:

| Member | Rule |
|---|---|
| `order` | Work Order name |
| `order_version` | The order's `fingerprint` from the detail read, unchanged ([below](#order-fingerprint-wo1)) |
| `good_quantity` | Exact decimal above zero, in the order's stock unit |
| `loss_quantity` | Exact decimal, zero or more (process loss; required even when zero) |
| `uom` | The unit the quantities are in; anything other than the order's `stock_uom` is refused (`unit_mismatch`) |
| `lot` | Null for an untracked item; otherwise `{code, continues_existing, production_date}`: the lot code (1–140 characters, no C0, DEL or C1 control characters, no `<` or `>` (Frappe refuses them in a name and sanitizes text holding them), no leading or trailing ECMAScript white space), whether the intent continues an existing lot, and the lot's production date (`YYYY-MM-DD`, ERP time zone, never after the ERP's date at posting for a new lot; it becomes the batch's manufacturing date) |
| `target_location` | Null for the order's finished-goods warehouse, or a warehouse name that must equal it (`location_mismatch`) |
| `material_policy` | `as_configured_in_erp` (the only value: consumption follows the ERP's backflush basis) |
| `occurred_at` | When the output was declared (RFC 3339 with offset), or null; recorded, never used as the posting date |
| `deadline` | RFC 3339 with offset; a command applied after it is refused (`intent_expired`) |

A committed receipt of this type carries `result` = `{stock_entry, posted_at, finished_quantity,
process_loss_quantity, target_warehouse, batch}`, where `batch` is null or `{batch_id, created,
manufacturing_date, expiry_date}`, and the Stock Entry in `native_refs`. A rejected receipt of this
type carries one of these `rejection_code` values (the schemas bind the set to this command type):

`batch_conflict`, `erp_validation`, `exceeds_transferred`, `insufficient_material`,
`intent_expired`, `location_mismatch`, `loss_mismatch`, `lot_date_in_future`, `lot_expired`,
`lot_policy_mismatch`, `order_cancelled`, `order_changed`, `order_closed`, `order_not_found`,
`order_stopped`, `over_tolerance`, `period_closed`, `precision_exceeded`, `unit_mismatch`,
`unsupported_order`.

Their meanings and the order of the checks are ADR-0010's; increment 2 implements and tests each
([below](#posting-increment-2)). `erp_validation` is the stable code for an ERPNext refusal that
has no specific code. `lot_date_in_future` (added in increment 2, accepted for development on 13 December 2026) is a
defensive check of O4's bound: a new lot dated after the ERP's date at posting.

**Retryable answer.** The posting locks ERP rows, so a concurrent posting or an ERP user can make it
meet a deadlock, a lock wait timeout or a snapshot conflict. The companion then rolls the whole
transaction back, receipt included, and answers 503 `CommandRetryable` ([above](#submission-semantics)):
nothing is recorded and the same request may be sent again. A 500 stays an unknown outcome.
Consumers classify an answer as retryable only by `exc_type` `CommandRetryable` with status 503.

### Order fingerprint (wo1)

The detail read's `fingerprint` identifies the order's posting-relevant definition (ADR-0010 O6).
Manufacturing stores it at release and sends it back unchanged as `order_version`; at posting the
companion recomputes it under the ERP's lock and refuses a difference (`order_changed`). Consumers
treat it as opaque; the form is published so that it can be checked.

`wo1:` followed by the lowercase hex SHA-256 of the canonical JSON (`sha256-canonical-v1`'s form,
above) of an object with exactly these 18 members:

- text, null when empty: `name`, `company`, `production_item`, `bom_no`, `stock_uom`,
  `source_warehouse`, `wip_warehouse`, `fg_warehouse`, `scrap_warehouse`,
  `transfer_material_against` (the raw ERP values);
- booleans: `use_multi_level_bom`, `from_wip_warehouse`, `skip_transfer`,
  `track_semi_finished_goods`, and the order's own `has_batch_no` and `has_serial_no`;
- `creation`: the exact stored text `YYYY-MM-DD HH:MM:SS.ffffff`, so a deleted order whose name is
  reused gives another fingerprint;
- `qty`: the exact decimal without trailing fraction zeros (`"150"`, `"12.5"`).

Status and counters (produced, transferred, consumed quantities) are not members: they change
without changing what the order is, and are checked separately. Vectors:
[`contracts/examples/order_fingerprint_vectors.json`](../neuradix_manufacturing_erpnext/contracts/examples/order_fingerprint_vectors.json)
(`schema` `neuradix.erpnext.order_fingerprint_vectors.v1`, `contract_version`, `form`, `members`;
`vectors`: `name`, `note`, the member `input`, its `canonical` text and `fingerprint`), checked by
`tests/test_fingerprint.py`.

### Output-recording facts

The detail read (`work_order_detail.v1`) adds, for every order:

| Member | Meaning |
|---|---|
| `fingerprint` | Above |
| `created_at` | The order's creation time (ERP time with offset) |
| `from_wip_warehouse`, `track_semi_finished_goods` | The order's flags |
| `backflush_basis` | The basis a Manufacture entry for this order uses: the BOM's `backflush_based_on` when set, else the site default; `bom`, `material_transferred` or `unknown` |
| `bom_process_loss_percentage` | The BOM's process-loss percentage (exact decimal) |
| `stock_uom_whole_number` | The stock unit only admits whole numbers |
| `item_settings` | The production item's live `has_batch_no`, `has_serial_no`, `create_new_batch`, `has_expiry_date`, `shelf_life_in_days` (the order keeps its own copies of the first two) |
| `plan_row` | Null without a Production Plan; otherwise `{row_type, row, planned, process_loss_percentage, maximum_for_order, remaining}` in one of three shapes (below): the plan row the order draws on and the good output it still admits for this order |

`plan_row.maximum_for_order` follows ERPNext's own computation (the row's quantity with the
over-production allowance, less what the plan's other submitted orders on that row commit,
rounded up for a whole-number unit) and `remaining` is that less the order's produced quantity, at
least zero. Both are advisory: they are read without locks, so a concurrent posting can change
them; the ERP's check at posting is authoritative. The schema admits exactly three shapes:

- **No single row:** the order's plan reference names no row of its plan, or two. `row_type`,
  `row`, `planned` and `process_loss_percentage` are null, `maximum_for_order` and `remaining`
  `"0"` (ERPNext refuses posting for it).
- **Withheld:** ERPNext counts every order on the row, whatever its Company or warehouses. When the
  plan belongs to another Company, the row names a warehouse outside the caller's site, or another
  draft or submitted order on the row lies outside the site (an order spanning two sites lies
  outside both), the row's quantities would disclose another site's plan or order: `row_type` and
  `row` are reported, the four quantities are null, and no advisory check is possible.
  Withholding discloses only that something outside the site shares the row. Cancelled orders are
  ignored, as ERPNext ignores them; a row without a warehouse names no site. Both row types (plan
  item and sub-assembly) follow the same rule. Membership is per site: a principal granted two
  sites of one Company sees a row shared between them as withheld from each.
- **Known:** all six members are present.

The withholding check and ERPNext's committed-quantity read (a plain, non-locking read) must see
the same orders. Frappe runs a request in one transaction at the server's default REPEATABLE READ;
the quantities are withheld unless the session reports autocommit off and REPEATABLE READ or
SERIALIZABLE, so a server configured for READ COMMITTED withholds them rather than risk an order
joining the row between the two reads. Job-card process loss is the existing `operations[].quantities.process_loss`.

Capabilities add `erp_settings`:

| Member | Meaning |
|---|---|
| `overproduction_allowance_percentage` | Manufacturing Settings `overproduction_percentage_for_work_order` (exact decimal; empty is `"0"`), truncated toward zero to 9 fraction digits: Frappe stores a script's `100/3` as `33.333333333333336`, reported as `"33.333333333"`, never above the stored value. ERPNext computes with the float of the stored value, so a limit derived from the report can differ from the ERP's in the last digits; it stays advisory and the ERP's check at posting decides. Null when the stored value cannot be expressed (negative, which the ERP form accepts; 10^12 or more; not a number): make no advisory check from it, the ERP's check at posting decides. A single odd setting never stops `capabilities` |
| `quantity_precision` | The fewest fraction digits any quantity field the posting writes keeps (0–9); a declared quantity with more digits is refused (`precision_exceeded`) |
| `backflush_basis` | The site default (`backflush_raw_materials_based_on`); a BOM can override it, so use the order's `backflush_basis` |
| `order_created_batches` | `make_serial_no_batch_from_work_order` (ADR-0010 O4 route 2) |

and `principal.posting_access` (the principal holds the Poster role, [below](#posting-role)) and
`commands.production_output_schema` (`neuradix.erpnext.production_output.v1`).

These facts are read server-side for an order the principal may already read, without a DocType
permission check on the BOM, item, unit, plan or settings (the Reader role has none there): only
the values listed, never a ledger, price or valuation. They hold no locks, so a reading never waits
on, or delays, a posting (tested with the plan row and orders locked).

### Posting (increment 2)

Submitting the type needs the Poster role (below), checked before anything is recorded. The
effect runs inside the command layer's transaction and savepoint ([above](#submission-semantics)),
in the principal's own session:

1. Early refusals from plain, unlocked reads, in this order: `intent_expired`; `order_not_found`
   (unknown, draft, outside the site, not readable by the principal, or a name differing only in
   case); `order_cancelled`, `order_stopped`, `order_closed`; `order_changed` (fingerprint);
   `unsupported_order` (serial-tracked order or item, semi-finished tracking, subcontracting
   inward order, BOM process loss above zero, job-card loss recorded); `unit_mismatch`;
   `precision_exceeded` (more fraction digits than `quantity_precision`, or any fraction for a
   whole-number unit); `over_tolerance` (good plus loss of 10^12 or more); `precision_exceeded`
   (good plus loss of 10^(15 − p) or more, p the most fraction digits any posted quantity field
   keeps: ERPNext rounds in floats scaled by 10^p, which keeps quantities exact only below that;
   at the default precision 3 the bound is the 10^12 above); `location_mismatch`;
   `lot_policy_mismatch` (the item's and order's batch flags differ, a batch item without a lot,
   order-created batches on, or an expiry-tracked item without shelf life); `batch_conflict`;
   `lot_date_in_future` (a new lot's production date after the ERP's date; a continuation's date
   is not used); `lot_expired`. These are advisory; the checks after submit decide.
2. A companion lock row keyed `plan:<Production Plan>`, or `order:<Work Order>` for an order
   without a plan, taken before any ERP row: two postings on one plan serialize there and never
   meet in ERPNext's row locks (tested: a second order's posting waits for the first; concurrent
   postings on one plan row and on two rows commit without deadlock).
3. The batch for a batch item: an existing batch is accepted only when the intent continues the
   lot and the batch is the same item with exactly that name and `batch_id` (MariaDB compares
   names case-insensitively; the companion compares exactly), and its dates stay. Otherwise
   `batch_conflict`; with no batch, one is created named exactly the lot code, its manufacturing
   date the lot's production date (ERPNext computes the expiry from the item's shelf life) and its
   reference the order. A lot is never renamed, merged or substituted. The insert bypasses
   permission checks, as ERPNext's own automatic batch creation does, only after the principal's
   Stock Entry create and submit rights are checked. Its refusals are durable: a code Frappe
   refuses as a name (`Batch`, `New Batch …`) or a batch validation is `erp_validation`, a code
   another batch carries as its `batch_id` under another name is `batch_conflict`, and a batch
   the site names otherwise (a Document Naming Rule on Batch) is `lot_policy_mismatch`. An untracked item's lot code is recorded in
   the remarks only. Manufacturing delivers a lot's continuations only after its opening intent
   has committed (increment 3).
4. The entry: ERPNext's `make_stock_entry` for good plus loss, the declared loss (the finished row
   is good = For Quantity − loss; consumption follows For Quantity on the ERP's basis), the batch
   on the finished row, and the remarks line
   `Neuradix Manufacturing output intent <key>; lot <code|none>; occurred at <UTC|not given> (UTC).`
   The posting date is never set: ERPNext posts at its current date and time.
5. After submit, under the order's row lock: the order's status, fingerprint and live item flags
   again, the posted quantities (`loss_mismatch`), warehouse and batch, then the deadline.

ERPNext's refusals while building, inserting or submitting the entry map as follows (observed on
v16.61.0 in `tests/test_output_posting.py`); every other `ValidationError` is `erp_validation`:

| ERPNext refusal | Code |
|---|---|
| `StockOverProductionError`, `OverProductionError`, and `validate_finished_goods`' plain refusal of a For Quantity above the order quantity plus allowance (the bound as ERPNext computes it, in floats: 1.36 of 1 at 36 % is above it) | `over_tolerance` |
| `OperationsNotCompleteError` (raised by `make_stock_entry` itself) | `unsupported_order` |
| `NegativeStockError`, `BatchNegativeStockError` | `insufficient_material` |
| `validate_qty_against_transferred_qty` | `exceeds_transferred` |
| `StockFreezeError`, `ClosedAccountingPeriod`, `BackDatedStockTransaction` caused by a ledger row dated after now, the accounts freeze (`check_freezing_date`), a stock closing entry, a later valuation adjustment | `period_closed` |
| `BackDatedStockTransaction` caused by a row another transaction committed after the posting was dated (a race: a resend posts after it) | 503 `CommandRetryable`, nothing recorded |
| `UOMMustBeIntegerError` | `precision_exceeded` |
| The order status check (`_validate_work_order`) | the order's status as re-read, else `erp_validation` |
| A batch validation | `lot_expired` when the finished batch has expired, else `erp_validation` |

A plain refusal is attributed to the ERPNext function that raised it (the caller of
`frappe.throw`); one raised by a function such a check calls (`lock_plan_row` inside
`validate_qty_against_transferred_qty`) is `erp_validation`. ERPNext's back-dating check applies
only while Stock Settings `role_allowed_to_create_edit_back_dated_transactions` names a role the
principal lacks; the posting is dated when it is validated, so a concurrent commit can trip it. The
accounts freeze applies only to an entry that makes GL entries: a Manufacture entry whose
warehouses share one stock account and whose valuation does not change makes none, and ERPNext
posts it despite the freeze (observed); the stock freeze always applies. A concurrent
modification (`TimestampMismatchError`), a deadlock or a lock wait timeout answers 503
`CommandRetryable` with nothing recorded.

A refused posting leaves no batch, entry, ledger row or global-search entry (tested). Frappe queues
global-search entries in Redis at save, beyond any rollback, so indexing is off during the effect;
after commit the entry and a created batch are indexed. A site's own save-time customizations
(Server Scripts, other apps' hooks, a Document Naming Rule on Batch) are outside this guarantee
and are reviewed per site before posting is enabled. Command receipts survive a company's transaction deletion
(`company_data_to_be_ignored`), so a deleted company's postings stay discoverable.

### Posted output read

`GET production_output` with `site` and `key` answers `neuradix.erpnext.production_output.v1`:
the answer members of the command methods plus `output` = `{stock_entry, state, version,
posted_at, work_order, amended_by, finished_quantity, process_loss_quantity, rows, batch}`, the
current ERP state of the Stock Entry that a committed output receipt references. `state` is
`submitted`, `cancelled` or `deleted` (a deleted entry keeps only its name; every other member is
then null or empty). The entry is the one of that name whose remarks begin with the intent's
`Neuradix Manufacturing output intent <key>;`: Frappe gives a deleted entry's name to the next
entry of its naming series, and that entry reads as `deleted` for this key (tested; remarks are
fixed once submitted). The entry, its rows, its amendment and its batch come from one statement, so
one read view covers that check and every member returned, even at READ COMMITTED (tested with a
deletion and a reuse committed during the read). Manufacturing reconciles with it (cancellations, amendments and deletions done
in the ERP). Any Operator principal authorized for the site may read it, with or without the
Poster role. A key with no committed output receipt of this site answers 404 `OutputNotFound`,
alike for an unknown key, another site's key, another command type's key and a rejected or fenced
key; an unauthorized site answers 403 and a malformed key 417 `InvalidCommand`.

### Posting role

Posting needs Stock Entry and batch rights, which the Reader and Operator roles must not gain. The
role `Neuradix Integration Poster` has desk access off and exactly the rights ADR-0010's validation
found sufficient: Work Order and BOM read; Stock Entry and Serial and Batch Bundle create, write
and submit (no cancel, amend or delete). Install and every migrate set exactly these, clearing
every other Check field of the row (`mask` and `if_owner` too), and strip anything else granted to
it (tested); uninstall removes them and disables the role. A principal
may hold it only together with the Reader and Operator roles; the Poster role without the Operator
role disqualifies the user (403 on every method), and `principal.posting_access` reports it. These
rights would also allow other Stock Entry purposes, so Frappe's generic routes stay closed to
principals (tested: REST v1 insert and list, `frappe.client.insert` and `submit`,
`run_doc_method`, Batch list) and the posting operation fixes the purpose.

### Decisions and corrections recorded with the contract (8 December 2026)

- The command type is `neuradix.erpnext.record_production_output`: a bare
  `record_production_output` does not match the command-type pattern (at least two dotted parts).
- The fingerprint's `qty` is the exact stored decimal, not "normalized to the field precision"
  (ADR-0010 O6's wording): the stored value already is the posted precision, and an exact form
  needs no precision lookup to verify. ADR-0010 records the change.
- A BOM can override the site's backflush basis (ERPNext `get_backflush_based_on`), which ADR-0010
  did not list: the detail reports the effective basis per order, capabilities the site default.
- `stock_uom_whole_number` was added so that Manufacturing can refuse a fractional quantity of a
  whole-number unit at intake (O1) rather than at posting.
- The order's `subcontracting_inward_order` is not a fingerprint member: increment 2 refuses such
  orders (`unsupported_order`).
- The detail rule "linked records are referenced by name only" is narrowed to the facts above.
- The posted-output read is specified now and implemented with the posting (increment 2).
- Increment 2 (`0.6.0-draft`): over-allowance output is refused by ERPNext's
  `validate_finished_goods` with a plain error, not `StockOverProductionError` (that one appears
  on the concurrent path); both map to `over_tolerance`. The accounts freeze does not refuse an
  entry without GL entries. The lot code pattern no longer depends on the regex dialect's `\s`.
- Increment 2 review corrections (verified on the test site, each with a test and a mutation): lot
  codes refuse `<` and `>` (Frappe's name check answered 409 with nothing recorded, and remarks
  holding a tag were sanitized and cut); batch creation refusals are durable codes instead of 409
  or 417; a site's own batch naming is `lot_policy_mismatch`; the allowance bound is computed as
  ERPNext computes it; quantities ERPNext's float rounding would change are `precision_exceeded`
  instead of `loss_mismatch`; a back-dating refusal caused by a race is retryable instead of a
  durable `period_closed`; plain refusals are attributed to the raising function; the output read
  checks the remarks key (a reused entry name read as the posted output); migrate clears `mask`;
  a new lot dated after the ERP's date is `lot_date_in_future`.
- Accepted residual: fencing needs the Operator role only, so an Operator principal without the
  Poster role can fence its site's output keys, which stops those intents from posting; it cannot
  post. Both credentials belong to the same Manufacturing deployment and site scope.
- Review corrections before the pull request: the plan row's quantities are withheld when the row
  is shared outside the caller's site, names another site's warehouse, the plan belongs to another
  Company, or the reads cannot share one snapshot (they disclosed the other orders' quantity); the
  allowance is truncated or null instead of failing `capabilities` for every site; a commit that
  fails and cannot be checked, or whose receipt another transaction changed before the check,
  answers `CommandOutcomeUnknown` (EN-02 paths that could answer 417 or 403 after a committed
  command or fence).

## Material inputs (ADR-0012, contract 0.7.0-draft)

Manufacturing's ADR-0012 (private Manufacturing repository; accepted for development on
14 December 2026) decides how measured material inputs are recorded: transfers to the order's WIP
with explicit rows and lots, explicit raw-material rows on each output's Manufacture entry (option
A), a consumption-only entry after the last output, and the order's return once ERPNext shows it
Completed or Closed. Increment 1 defined this contract and implemented its two reads. Increment 2
(15 December 2026) implements the three material command types and output payload version 2 **on
test configurations only**: they are registered only where the site configuration sets
`allow_tests` and `neuradix_enable_material_posting` (version 2 also needs
`neuradix_enable_output_posting`). Elsewhere no site lists them in `commands.command_types` and
submitting one answers 417 `UnsupportedCommandType`. `post_stock` and `post_production` stay
`false` everywhere.

### Stock entries of an order

`GET stock_entries` with `site`, `order`, and optionally `cursor` and `page_size` (1–200,
default 50) answers `neuradix.erpnext.stock_entry_page.v1`: the read envelope, `work_order`,
`page_size`, `items` and `next_cursor`. It lists every submitted or cancelled Stock Entry whose
`work_order` is the order (drafts never), ordered by (`modified`, `name`) and paged by a keyset
cursor bound to the method, site and order (another order's cursor answers 417). Each item:

| Member | Meaning |
|---|---|
| `stock_entry`, `version`, `state` | Name, exact `modified`, `submitted` or `cancelled` |
| `kind` | `transfer_to_wip` (Material Transfer for Manufacture), `return_from_wip` (the same purpose with `is_return`, ERPNext's order return), `consumption` (Material Consumption for Manufacture), `output` (Manufacture), `transfer` (a plain Material Transfer naming the order), `other` |
| `erp_purpose` | ERPNext's purpose text |
| `posted_at` | Posting date and time, ERP time with offset |
| `amended_from`, `amended_by` | The cancelled entry this one amends and the newest entry amending this one, each only when it names the same order and is submitted or cancelled; otherwise null |
| `for_quantity` | ERPNext's For Quantity (`fg_completed_qty`); `0` when none was given |
| `finished_quantity`, `process_loss_quantity` | Outputs only (the sum of the finished rows, and the entry's loss); null for every other kind |
| `rows` | Per row (in `row` order; two rows of one index are a contract data error, never merged): `row` (its index), `item_code`, `quantity` and `stock_uom` (the stock quantity), `role` (`finished`, `secondary` for co- and by-products and scrap, else `material`), `source` and `target`, and `lots` |
| `receipt` | `{key, command_type}` when a committed receipt of this site names the entry; else null |

- **Withheld locations.** `source` and `target` are null when the row has none, else
  `{warehouse, in_site}`: the warehouse is named only when it lies in the site's subtree;
  otherwise `warehouse` is null and `in_site` false. Raw rows can name shared stores.
- **Lots.** A submitted row's lots come from the Serial and Batch Bundle the row references, only
  when that bundle names this entry and this row; a batch on several bundle rows is summed. The
  bundle is one leg (the outward one for a transfer), so quantities are magnitudes in the stock
  unit. ERPNext unlinks the bundle and clears `batch_no` when it cancels an entry, keeping the
  bundle as cancelled, so a cancelled row's lots come from the bundle that names this entry and this
  row on the same leg (outward when the row has a source, else inward): a cancelled entry reports
  the lots its rows moved. More than one such bundle is a contract data error, never a guess. A
  submitted row without a bundle uses its `batch_no` with the row's quantity. Otherwise `lots` is
  null (untracked items, and serial-only bundles, which this version does not report).
- **Receipts.** The remarks prefix of each command type (below) followed by a key and `;` only
  proposes a key. The receipt decides: it must be committed, of this site, of the command type that
  prefix belongs to, and its `native_refs` must name this Stock Entry, which must be of a kind that
  command type posts (output: `output`; transfer: `transfer_to_wip`; return: `return_from_wip`, or
  `transfer` for expired lots to quarantine; consumption: `consumption`). A forged or reused remarks
  line therefore reads as no receipt (tested: other site, rejected, other type, names another
  entry, no prefix, a kind the type does not post). Remarks text is never returned.
- **What it never returns:** prices, rates, valuation, amounts, accounts or remarks.
- **Consistency.** The page's entries, rows, amendments and lots come from one statement, so one
  read view covers them even at READ COMMITTED. Receipts are read separately; committed receipts
  are final. A modified entry moves to a later page: a consumer that has passed it sees it again
  there, and the later copy supersedes. A deleted entry (Frappe allows deleting a cancelled one)
  disappears from the read.

### WIP stock

`GET wip_stock` with `site`, `warehouse`, and optionally `cursor` and `page_size` answers
`neuradix.erpnext.wip_stock_page.v1`: the read envelope, `warehouse`, `page_size`, `items` and
`next_cursor`. The warehouse must be in the site's subtree and be the WIP warehouse of an order
the principal may read; anything else (stores, a finished-goods warehouse, another site's WIP, a
name differing in case) answers 404 `DoesNotExistError`, identical for all cases. Each item is an
item with a non-zero ERP balance in that warehouse, ordered by `item_code` and paged by a keyset
cursor bound to the warehouse: `{item_code, stock_uom, quantity, lots}`. `quantity` is the Bin's
actual quantity and can be negative where the site allows negative stock (`signed_decimal`: an
optional `-`, never `-0`). `lots` is null for an item without batches; otherwise the lots with a
non-zero balance, by code, summed from the non-cancelled stock ledger (bundle entries, and legacy
entries with a batch and no bundle). Balances are ERP facts; nothing here reserves stock. The page
is one statement.

### Access

Both reads are command-role methods: only an **Operator** principal authorized for the site may
call them, with `GET` only (403 for the Reader role alone, another site's operator, or `POST`). The
order must pass the detail read's checks (404 for a missing, draft or out-of-site order, identical
for all cases). The documents are then read server-side without a DocType permission check, since
the integration roles hold none on Stock Entry, Bin or the stock ledger; the members above are all
they return. Capabilities name the schemas in `commands.stock_entry_page_schema` and
`commands.wip_stock_page_schema`.

### Read-model additions

- Each required item of the detail read gains `tracking`: `{has_batch_no, has_expiry_date,
  has_serial_no}`, the item's live flags.
- The detail gains `required_items_version`, form **ri1**: `ri1:` and the SHA-256 of the canonical
  JSON (the EN-02 hash rules) of `{"items": [...]}`, one object per required item in row order with
  exactly the members `row` (its index), `item_code`, `operation`, `stock_uom`, `required_qty`
  (exact decimal text), `include_item_in_manufacturing`, `has_batch_no`, `has_expiry_date` and
  `has_serial_no`. Counters (transferred, consumed, returned) are not members: transfers and
  outputs do not change it; an edit of a required quantity, a row or an item's tracking does.
  Material intents carry it and are refused (`required_items_changed`) when it differs. Published
  vectors: `contracts/examples/required_items_version_vectors.json`.
- `erp_settings` gains `extra_transfer_percentage` (Manufacturing Settings
  `transfer_extra_materials_percentage`, reported as the over-production allowance is: truncated,
  or null when it cannot be expressed), `per_bom_component_check`
  (`validate_components_quantities_per_bom`), `continuous_consumption` (`material_consumption`)
  and `cost_from_consumption_entries` (`get_rm_cost_from_consumption_entry`). Option A needs the
  per-BOM check off, and cost from consumption entries off while continuous consumption is on;
  Manufacturing checks them before enabling the measured-rows policy.

### Material command types

Each is sent inside `command_request.v1` with payload schema `<command type>.v1`; the request
schema binds each type to its payload schema and definition, and each receipt to its typed result
and rejection codes.

| Command type | Payload members besides the common ones | Result |
|---|---|---|
| `neuradix.erpnext.transfer_material_to_wip` | `source_location` | `{stock_entry, posted_at, source_warehouse, target_warehouse}` |
| `neuradix.erpnext.return_material_from_wip` | `mode` (`order_return` or `expired_to_quarantine`), `target_location` | `{stock_entry, posted_at, mode, source_warehouse, target_warehouse}` |
| `neuradix.erpnext.record_material_consumption` | — | `{stock_entry, posted_at, source_warehouse}` |

Common members, all required: `order`, `order_version` (wo1), `required_items_version` (ri1),
`rows` (1–50 of `{item_code, quantity, uom, lot}`: a positive exact quantity, and a lot code under
the output lot's pattern or null; an item and lot appear once, else `duplicate_row`),
`occurred_at` (instant or null) and `deadline`.

Rejection codes. Every type: `erp_validation`, `intent_expired`, `order_cancelled`,
`order_changed`, `order_not_found`, `order_stopped`, `period_closed`, `precision_exceeded`,
`required_items_changed`, `unit_mismatch`, `unsupported_order`, `component_not_required`,
`duplicate_row`, `lot_not_found`, `lot_policy_mismatch`. Transfer adds `insufficient_material`,
`location_mismatch`, `lot_expired`, `order_closed`, `transfer_above_requirement`; return adds
`location_mismatch`, `lot_expired`, `lot_not_expired`, `lot_short_in_wip`, `order_not_completed`;
consumption adds `lot_expired`, `lot_short_in_wip`, `order_closed`.

Remarks prefixes, each followed by ` <key>;`: `Neuradix Manufacturing material transfer`,
`Neuradix Manufacturing material return`, `Neuradix Manufacturing material consumption` (the
output's stays `Neuradix Manufacturing output intent`).

### Output payload version 2

`neuradix.erpnext.record_production_output.v2` keeps every version 1 member and adds:

- `material_policy`: `as_configured_in_erp` or `explicit_rows`;
- `required_items_version`: null under `as_configured_in_erp`, required (ri1) otherwise;
- `measured_items`: the components the site measures for this order (0–50 distinct names; empty
  under `as_configured_in_erp`);
- `consumption`: 0–50 rows of `{item_code, quantity, uom, lot}` from the order's WIP, each of a
  measured component (empty under `as_configured_in_erp`).

Under `explicit_rows` the companion writes the Manufacture entry's raw-material rows itself: the
consumption rows for measured components, and every other included component at its BOM share,
the required quantity × (good + loss) ÷ the order quantity at the stored precision, under both
backflush bases. Version 2 adds the rejection codes `component_not_measured`,
`component_not_required`, `consumption_not_recorded`, `consumption_settings_unsupported`,
`duplicate_row`, `input_lot_expired`, `input_lot_not_found`, `input_lot_policy_mismatch`,
`lot_short_in_wip`, `required_items_changed` and `unmeasured_batch_component`; the result is
version 1's. Version 1 stays valid and unchanged.

Size: the 16 KiB bound counts the canonical payload's UTF-8 bytes, so it depends on the names'
length in bytes, not only the row count. 50 measured items and 50 consumption rows with lot codes
of the same length fit with ASCII names of about 40 characters (9,422 bytes); they do not fit with
ASCII names of 140 characters (24,422 bytes), nor with 40-character names in a 3-byte script such
as CJK (20,822 bytes), and such a request is refused as oversized before any receipt exists
(tested on the canonical text). 50 rows is therefore a row bound, not a promise that 50 rows
always fit: Manufacturing must also bound the payload's bytes before it sends. Every material
result fits the 4 KiB result bound even with 140-character names.

Kevin's increment 2 decision 1 (15 December 2026) keeps both bounds and enforces them
independently: at most 50 rows (and 50 measured items) and at most 16 KiB of canonical UTF-8
payload, whichever is reached first, with the 4 KiB result bound. An intent over either bound is
refused as `InvalidCommand` (417) before a receipt exists or anything is posted; nothing is ever
truncated or split. Tested at exactly 16,384 bytes (accepted) and 16,385 (refused), with the same
character count crossing the bound through one 2-byte character, 50 rows over 16 KiB, and 51 rows
far below it (`tests/test_material_bounds.py`), and over HTTP with no receipt stored.

### Operation rules (increment 2, as built)

- **Who.** Only a principal with the **Poster** role (`posting_access`), authorized for the
  command's site, may submit a material type or output version 2 (403 otherwise, before any
  receipt). The rights the posting role needs were measured on a disposable v16.61.0 site
  (`tools/validation/adr0012/probe.py rights`): Work Order and BOM read, and create, write and
  submit on Stock Entry and Serial and Batch Bundle. That is the existing Poster role, unchanged.
- **Order.** In this order: the deadline; the order in the site's scope (`order_not_found`); its
  state (`order_cancelled`, `order_stopped`; `order_closed`, except for the return, which in both
  modes needs Completed or Closed, else `order_not_completed`); `order_version`; `required_items_version`;
  orders the operation does not support (`unsupported_order`: skip transfer, no WIP, transfer
  against Job Card, semi-finished goods tracking, subcontracting inward, reserved stock, alternative
  items allowed, since ERPNext would split a backflush over alternatives no row names); the rows
  against the order's included components; lot expiry; locations; quantities; then the posting
  rights, the lock, and the post.
- **Rows.** Each row's item is an included required item (`component_not_required`) at most once
  per lot (`duplicate_row`), in its stock unit (`unit_mismatch`), within the stored precision and
  whole-number units (`precision_exceeded`). A batch item needs a lot and an untracked item none
  (`lot_policy_mismatch`); the lot must be that item's batch with exactly that name
  (`lot_not_found`). A serial-tracked component is `unsupported_order`.
- **Expiry.** A transfer, an order return and a consumption entry refuse an expired lot
  (`lot_expired`); `expired_to_quarantine` takes only expired lots (`lot_not_expired`), checked
  again after ERPNext posts with each lot's row locked, since ERPNext checks no expiry on a plain
  transfer.
- **Locations.** A transfer's source must be a non-group, enabled warehouse of the site's subtree
  and company, and neither the order's WIP, the site's quarantine warehouse nor the WIP of any
  submitted order. A return's target must be the site's configured return warehouse
  (`order_return`) or quarantine warehouse (`expired_to_quarantine`), set per site on the site
  record (Kevin's decision 2), different from each other, from the WIP and from the WIP of any
  submitted order (which would hand the material to that order). An order whose own WIP is the
  site's return or quarantine warehouse takes no material at all (no material type and no version
  2 `explicit_rows` output), so production never draws from those stores. Anything else is
  `location_mismatch`; an unset warehouse refuses its mode.
- **Quantities.** A transfer is bounded by ERPNext's own pending requirement (required plus the
  extra-transfer percentage, less transferred) under both backflush bases
  (`transfer_above_requirement`) and by the source's stock (`insufficient_material`). Returns and
  consumption are bounded by the lot's stock in the WIP (`lot_short_in_wip`); ERPNext also bounds
  the order return by what the order has left unconsumed.
- **Entries.** A transfer is Material Transfer for Manufacture from `source_location` to the
  order's WIP, with explicit rows and lots and no For Quantity. The order return is ERPNext's
  (`make_stock_return_entry`: the same purpose with `is_return`) from the WIP to the return
  warehouse. Expired lots go from the WIP to the quarantine warehouse as a plain Material Transfer
  naming the order. The consumption-only entry is Material Consumption for Manufacture from the
  WIP with a For Quantity of 1 of the order's unit, which ERPNext requires and which has no output
  meaning. Rows are posted sorted by item and lot, with the remarks line of the type.
- **One lock, re-checked.** Transfers, returns, consumption and outputs take the same companion
  lock key: `plan:<Production Plan>`, else `order:<Work Order>`. After ERPNext posts, the order is
  re-read under `FOR UPDATE` (state, `order_version`, supported flags, `required_items_version`,
  and for a transfer its pending requirement again, which ERPNext does not check under the
  transferred basis), and the posted entry is read back: purpose, return flag, order, For
  Quantity and the exact multiset of rows and lots. Any difference rolls the whole effect back.
- **ERPNext's refusals** map to the same codes as the companion's own checks: negative stock to
  `insufficient_material` (transfer) or `lot_short_in_wip`; an excess transfer to
  `transfer_above_requirement`; an expired batch (`BatchExpiredError`, or the Stock Entry's own
  batch check) to `lot_expired`; the return's status and quantity checks to `order_not_completed`
  and `lot_short_in_wip`; an order closed or stopped meanwhile to its state; an operation not yet
  completed for the For Quantity to `unsupported_order`; frozen, closed or back-dated periods to
  `period_closed`; anything else to `erp_validation`. Under output version 2, negative stock is
  `lot_short_in_wip` when a consumption row is short in the WIP (read without the refused entry's
  own ledger rows) and stays `insufficient_material` when only a BOM share is. A deadlock or a
  concurrent back-dated entry answers 503 `CommandRetryable` with no receipt.
- **Output version 2.** `explicit_rows` needs the per-BOM check off and not both continuous
  consumption and cost from consumption entries (`consumption_settings_unsupported`), the order
  supported as above, every measured item an included component, each consumption row valid for
  its item (`component_not_measured`, `input_lot_policy_mismatch`, `input_lot_not_found`,
  `input_lot_expired`) and in the WIP (`lot_short_in_wip`), and every batch-tracked component
  measured (`unmeasured_batch_component`). An unmeasured component's share is cumulative and net:
  its BOM share of the good and lost quantity the order holds after this output, rounded half up
  at the stored precision (to whole units in a whole-number unit), less what the order's
  submitted Manufacture entries already posted of it from the WIP, and never below zero. Partial
  outputs therefore add up to the rounded BOM share of the order's total (2/3 Kg a unit posts
  0.667, 0.666, 0.667; a third of a whole unit posts 0, 1, 0), and so do the outputs left after
  an earlier one is cancelled and declared again, or after outputs posted by version 1 or in the
  ERP. Consumption-only entries are measured records of their own and do not reduce a share. A
  component measured in some of an order's outputs and not in others gets the remainder after what
  was measured; Manufacturing keeps an order's measured items fixed. A share of 0 is left out; an
  output with no raw row at all is `consumption_not_recorded`. The shares are planned again under
  the lock from the order as it then stands, and checked after submit under the order's row lock
  (every Manufacture submit and cancellation updates that row): if an entry made directly in the
  ERP changed the order's quantities or postings in between, the command answers 503
  `CommandRetryable` with no receipt. The posted entry is checked against the intent first, so an
  entry ERPNext stored with another quantity or loss is a durable `loss_mismatch`, not a retry.
  `as_configured_in_erp` posts exactly as version 1.

#### What ERPNext v16.61.0 showed (increment 2 evidence)

- Measured rows replace ERPNext's backflush, so each measured kilogram leaves the WIP once; a
  cancelled output or transfer reverses exactly and a new command posts again.
- ERPNext checks batch expiry on every Stock Entry except a Material Issue and a plain Material
  Transfer. A consumption entry and an order return of an expired lot are refused by ERPNext as
  well as by the companion; the quarantine move is not, which is why it is a plain transfer.
- Late consumption after the order's last output is expensed (stock to the stock adjustment
  account), not capitalised into the finished goods, and ERPNext refuses to cancel it once the
  order is Completed. On an order with operations ERPNext refuses a consumption entry whose For
  Quantity exceeds the completed operations (`unsupported_order`).
- A quarantine move does not reduce what ERPNext lets the order return.
- In a WIP shared by orders that take different locks, the companion checks the warehouse's
  stock of the lot, not each order's entitlement: one order may consume a lot another order
  received. In the concurrent run of two such consumptions only one posted and the lot never went
  negative. Per-order, item and lot entitlement is Manufacturing's, at intake, in ADR-0012
  increment 3.

### Decisions recorded with the contract (14 December 2026)

- Both reads are Operator-only, like the posted-output read: the Reader role keeps the Work Order
  disclosure alone.
- `wip_stock` names one warehouse per call; Manufacturing calls it for each WIP warehouse of the
  site's orders.
- A plain Material Transfer naming the order is listed as `transfer`: ERPNext keeps the order on
  that purpose, and the expired-lot route posts one.
- Rows of an `other` entry (for example a Material Issue that kept the order) are listed with the
  same withholding.

## Not implemented

Outside test configurations no method creates, submits, cancels or posts any stock, production
or accounting document: `record_production_output`, the material command types, output payload
version 2 and the synthetic test operation are registered only where the site configuration
enables them for tests. No method cancels or amends a posted entry. Stock posting, production posting and maintenance synchronization remain `false`
in capabilities.

No PLC or robot credentials, control methods or direct actuator calls belong in this app.
Machine tasks always pass from Manufacturing through Neuradix Robotics Platform.
