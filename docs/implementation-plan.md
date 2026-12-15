# ERPNext companion implementation plan

Technical baseline aligned to Neuradix Manufacturing specification v0.3 and commercial plan v0.2,
27 September 2026. This public document intentionally contains the technical work and acceptance
criteria needed here; private customer information and commercial budgeting remain in Manufacturing.

## Approved connector direction

Approved by Kevin on **29 November 2026**. This section is the binding, self-contained direction
for the public companion repository. It takes precedence over older wording that assumes an
ERPNext-specific Manufacturing product or sends implementation directly to EN-02/03. Follow it
unless Kevin explicitly overrides the affected decision. A general instruction to continue,
fix or extend the project is not an override. Record an explicit change with its date, scope
and reason here and in the affected cross-repository decision/contract documents.

1. **Independent product and connector ownership.** Manufacturing owns factory workflows,
   normalized business models, the shared Rust connector interface and ERP adapter clients.
   This companion is the ERP-side portion of the ERPNext connector: it enforces ERPNext scope,
   validations and, when implemented, transactional posting and outcome discovery. It is not
   the Manufacturing product or a universal server required by every future ERP connector.
2. **ERPNext first, later connectors driven by customers.** Complete and qualify the first
   selected ERPNext workflow before building further real connectors. A later adapter uses
   its ERP's supported APIs and, where needed, an ERP-side extension; it does not inherit
   Frappe, ERPNext document types or ERPNext timestamp semantics as universal requirements.
3. **Declared capabilities.** Keep the common contract small and tied to selected workflows.
   The selected connector profile distinguishes supported, read-only and unsupported
   operations; unsupported features remain unavailable. Do not claim universal feature parity
   or silently emulate missing ERP transaction guarantees. A second test adapter demonstrates
   a boundary, not ERP support.
4. **One authority per stock pool.** Assign one ERP inventory/valuation/accounting authority
   to each stock pool. Multiple connectors must not post one physical movement to competing
   authoritative ledgers. Mapping and migration must preserve that ownership and reconciliation.
   All ERP posting uses the owning ERP's validated transaction engine, never direct ledger SQL.
5. **Physical execution boundary.** Manufacturing owns operational intent; Robotics Platform
   owns qualified equipment execution. The companion never controls machinery. Physical
   completion and confirmed ERP posting remain separate facts. Existing hardware and
   commercial acceptance gates remain in force.

The coordinated Manufacturing decision is
[ADR-0006: ERP-independent connectors](https://github.com/KevinBusuttil/neuradix-manufacturing/blob/main/docs/decisions/ADR-0006-erp-independent-connectors.md)
and its next implementation brief is
[MF-02C continuation prompt](https://github.com/KevinBusuttil/neuradix-manufacturing/blob/main/docs/prompts/next-connector-task.md).
Those files require private repository access; all companion obligations are stated here.

### Override: ERPNext v16 is the only target (29 November 2026)

Kevin's explicit instruction on 29 November 2026: "It is actually important that the connector
supports version 16 not version 15." It replaces the earlier version decision (qualify the v15 pair
first, qualify v16 separately later).

- **Target.** This app targets Frappe/ERPNext v16 only. The qualified development pair is Frappe
  v16.61.0 / ERPNext v16.61.0 (Python 3.14, Node 24, MariaDB 11.8, as Frappe v16's own CI). v15 is no
  longer tested or installable: the dependency ranges are `>=16.0.0,<17.0.0`. There is no dual support.
- **Contract.** The wire contract moves from `0.2.0-draft` to `0.3.0-draft`: `target_erpnext_major`
  is 16 and the examples are observed on v16. Manufacturing's client requires the exact contract
  version, so the old and new versions refuse each other rather than misread each other. Change,
  test and merge both repositories together, this one first.
- **Scope.** Qualification covers the EN-01 read contract. Stock, serial/batch and posting behaviour
  must be proven on v16 by EN-02/EN-03. The rest of this direction and sequence is unchanged.

### Sequence: MF-02C before companion writes (MF-02C and EN-02 done)

- **MF-02C (Manufacturing):** introduce the bounded ERP-neutral connector/read interface and
  normalized models, adapt the existing ERPNext read flow and verify the boundary with a
  deliberately different test adapter. Preserve exact quantities, external identity, site
  scope, freshness, reconciliation and the real ERPNext checks. Done: merged in Manufacturing
  PR #11 (with this repository's v16 move, PR #4); it is not an implemented multi-ERP framework.
- **Companion during MF-02C:** keep the existing EN-01 `0.2.0-draft` methods, schemas and
  fixtures unchanged (superseded by the v16 override above: `0.3.0-draft` on v16). No companion code change is expected. If implementation proves a
  compatibility change necessary, document the evidence and coordinate its explicit contract
  version, manifest, migration and affected tests; do not silently alter the existing wire.
- **EN-02 (selected by Kevin on 5 December 2026; merged on 6 December 2026):** implement persistent
  command receipts, payload conflict detection and outcome discovery, defining the technical
  command, receipt and discovery contracts from the neutral intent draft while its business
  policies stay pending. Coordinate it with Manufacturing's MF-02
  increment 6 (elevated re-authentication and audited uncertain-delivery resolution).
  Implemented with contract `0.4.0-draft` and merged in PR #5 at `fb226ff`; Manufacturing's side
  merged after it (Manufacturing PR #12); see [status](status.md#en-02-evidence-merged-in-pr-5-6-december-2026).
- **EN-03 / MF-04:** only after those guarantees, implement and prove the first selected
  production posting flow, including duplicate delivery, lost-response recovery and reconciliation.
  On 8 December 2026 Kevin asked for EN-03 (record finished output, Manufacturing's ADR-0010),
  settled that record's business decisions the same day, and deferred Manufacturing's real-tablet
  acceptance to the first complete output workflow, so it no longer blocks EN-03. The record's
  ERPNext assumptions were checked first
  ([validation record](validation/adr-0010-erpnext-2026-12-08.md)). EN-03 runs in three
  increments with coordinated Manufacturing PRs: (1) contract `0.5.0-draft`
  ([contract](api-contract.md#output-recording-en-03); merged in PR #8), (2) the
  posting operation, posting role and posted-output read with a test-only caller (contract
  `0.6.0-draft`; merged in PR #9), (3)
  Manufacturing's commands, policy and reconciliation. Manufacturing's ADR-0012 (measured material
  inputs, accepted for development on 14 December 2026) follows in five increments; increment 1 is
  contract `0.7.0-draft` ([contract](api-contract.md#material-inputs-adr-0012-contract-070-draft)).
  Increment 2 (selected by Kevin on 15 December 2026) implements the material command types and
  output payload version 2 on test configurations only, with no contract version change
  ([operation rules](api-contract.md#operation-rules-increment-2-as-built)); production posting
  stays disabled. The same day Kevin deferred comprehensive tablet acceptance until the integrated
  material and production workflow exists; Manufacturing's MF-02 stays formally unaccepted.
  Subsequent ERP connectors follow demonstrated customer needs and separate qualification.

## Scope and ownership

This app owns scoped ERPNext methods and future transactional methods and outcome discovery.
EN-01 scoped reads and EN-02 command receipts and outcome discovery (with a synthetic, test-only
command type) are merged; EN-02 merged in PR #5, before Manufacturing PR #12. Rust invokes the companion's methods; it does not
write stock/accounting tables or reconstruct ERPNext submit/cancel rules.
ERPNext controls its inventory ledger and Asset Maintenance schedule. Manufacturing controls factory
workflow and equipment-release decisions. Robotics Platform controls qualified equipment execution.

| ID | Gate | Work | Dependencies | Exit evidence |
|---|---|---|---|---|
| EN-00 | Foundation | App package, metadata endpoint, tests, CI and documentation | None | Installable scaffold; all business capabilities false |
| EN-01 | M0–M2 | Pin ERP configuration, integration role/user scope, company/site mapping and Work Order read API | MF-01/02 decisions | Cross-company denial, pagination, status/cancellation fixtures, no guest read |
| EN-02 | M2–M3 | Persistent command receipt, key/payload conflict detection and outcome lookup | EN-01; MF-02C; agreed ERP-neutral commands; coordination with MF-02 increment 6 | Commit/rollback tests; duplicate callers; lost-response discovery |
| EN-03 | M3 | Staging, issue, consumption, output, scrap, return and reversal through ERPNext methods | EN-02; MF-04; selected manufacturing settings | Quantities reconcile; actual/backflush policy; serial/batch mapping; duplicate protection |
| EN-04 | M4 | Quality holds, inspection mappings, maintenance occurrences, spares and verification mapping | MF-05; selected authority matrix | Alternate posting paths respect holds; zero vs missing; completion distinct from release |
| EN-05 | M5 | Connector certification, reconciliation, upgrade/restore and permission review | EN-01–04; exact ERP versions/settings | Selected acceptance scenarios pass on real ERPNext site |
| EN-06 | M6–M8 | Pilot support, second-site install, migrations, supported release | Qualified integration | Repeatable install, support runbook and compatibility matrix |

## Commercial milestone context

M0 is discovery and scope; M1 freezes reviewed contracts/prototype and hardware feasibility; M2 supplies
foundations; M3 is a connected demonstration on an actual machine and robot; M4 integrates all hubs;
M5 qualifies the production profile; M6 is first paid pilot; M7 proves a second site; M8 is commercial
release. These gates are shared with Manufacturing, not additional elapsed phases.

EN-00 does not close M0, M1 or M2. Product work can proceed while Robotics Platform develops its
required subset. Physical integration must pass M3/M5; mock ERP or robot fixtures do not qualify it.

## EN-01 scoped read API (implemented, development maturity)

1. Development pair: Frappe v16.61.0 / ERPNext v16.61.0 (Frappe v15.98.0 / ERPNext v15.87.2 until
   the 29 November 2026 v16 decision); synthetic fixtures with two Companies and
   three Manufacturing sites. A Manufacturing site maps to one Company and one warehouse subtree and
   is distinct from the Frappe site (ERP instance).
2. Least-privilege `Neuradix Integration Reader` role (Work Order read only) plus a server-side
   principal record; scope is bound to the authenticated user, and permission hooks confine the role
   on Frappe's generic routes. Users who lack the role, extra roles and disabled records are refused.
3. Versioned DTOs (contract 0.3.0-draft, JSON Schemas and observed examples), exact decimal strings,
   ERP-zone timestamps, opaque versions and keyset cursors; see [API contract](api-contract.md).
4. Authorized list/detail and deletion markers; closed, stopped, cancelled and amended orders and BOM
   changes are covered. No stock or document mutation exists.
5. Real Frappe site tests including HTTP token authentication; Manufacturing vendors the schemas and
   observed examples and decodes them in its Rust consumer tests.

Remaining for EN-01 acceptance: review of the site mapping and DTO by Manufacturing (MF-01/02)
and named customer ERP configuration inventory (M0). The merged revision `9176b62` passed
[CI run 36463977846](https://github.com/KevinBusuttil/neuradix-manufacturing-erpnext/actions/runs/36463977846)
on 28 September 2026 (package and real Frappe-site jobs); this closes the earlier pending
merged-CI evidence item, not customer acceptance. The next executable companion increment was
EN-02, after the MF-02C boundary and agreed neutral command contract described above; it merged
on 6 December 2026 in PR #5.

## Posting and maintenance rules for later increments

A command receipt and the resulting ERP operation must share an appropriate transaction boundary.
A repeated key with different content fails. A timeout means outcome unknown until discovered;
never infer that the ledger write failed. Record command/site/company/principal and document references.
Do not manually commit half a command or swallow a failed submission. Qualify concurrent requests.

Separate material request, draft issue and submitted consumption. Preserve chosen v16 serial/batch
handling, actual vs backflush policy, WIP, corrections and cancellation. Do not mutate historical
ledger entries merely to populate Manufacturing.

Asset Maintenance / Asset Maintenance Log remain recurrence authority in ERPNext-led mode. Distinguish
work physically complete, supervisor verified and equipment released; the last decision is not
inferred from a completed ERP schedule entry. Only one scheduler creates each maintenance occurrence.

## Definition of done

Each increment updates docs/status.md with executed evidence, fixtures, compatibility and known limits.
Target ERPNext v16 only; qualify a later v16 release before relying on it. No stock-posting or hardware claim follows from a
successful app installation. Align release tags with Manufacturing and the Robotics device profile.
