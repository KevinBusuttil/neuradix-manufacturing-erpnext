# Working in the ERPNext companion

Read README.md, docs/status.md, docs/implementation-plan.md and docs/api-contract.md first.

## Binding product direction (approved 29 November 2026)

The [approved connector direction](docs/implementation-plan.md#approved-connector-direction)
is normative for this public repository. Follow it unless Kevin explicitly overrides the
affected decision. A general request to continue, fix or extend the project does not change
that direction. Record an explicit override with its date, scope and reason in the affected
decision/plan documents and coordinate any shared-contract change with Manufacturing.

- Neuradix Manufacturing is an independent product. This app is the ERP-side portion of its
  ERPNext connector; shared Rust interfaces, normalized models and the ERPNext client/adapter
  remain in Manufacturing. Do not move factory workflows into Frappe or make ERPNext's model
  the universal contract for future ERPs.
- Complete the first ERPNext workflow before implementing further customer-led ERP connectors.
  Declare optional capabilities honestly and keep unsupported operations unavailable.
- There is one ERP stock/accounting authority for each stock pool. Multiple connectors must
  not post the same physical movement to competing authoritative ledgers.
- Manufacturing's bounded **MF-02C** connector/read-boundary increment is complete (merged with
  this repository's v16 move). Change companion contracts only with explicit versioning and
  coordinated Manufacturing tests.
- **Target ERPNext v16 only** (Kevin's explicit override, 29 November 2026; see the
  [plan](docs/implementation-plan.md#override-erpnext-v16-is-the-only-target-29-november-2026)):
  Frappe v16.61.0 / ERPNext v16.61.0, wire contract `0.4.0-draft` (EN-02, merged in PR #5;
  `0.3.0-draft` before it); `0.5.0-draft` (EN-03 increment 1, contract only) and `0.6.0-draft`
  (increment 2, posting on test configurations only) merged on 8 December 2026; `0.7.0-draft`
  (ADR-0012 increment 1: material reads and command definitions) merged on 15 December 2026
  (PR #15); increment 2, merged on 15 December 2026 (PR #17), makes the material command types and
  output payload version 2 executable on test configurations only, under the same contract
  version. Do not reintroduce v15.
- EN-02 (receipts, conflict detection and outcome discovery), selected by Kevin on 5 December
  2026 from the neutral intent draft with its business policies pending, merged on 6 December 2026
  in PR #5, coordinated with Manufacturing's MF-02 increment 6 (Manufacturing PR #12). On
  8 December 2026 Kevin asked for EN-03 (first output posting, Manufacturing's ADR-0010) and
  settled its business decisions the same day (ADR-0010 accepted for development); real-tablet
  acceptance no longer blocks it (Manufacturing's revised sequence). Posting stays disabled until
  its evidence exists and Kevin gives the go-ahead. A documentation
  decision or test adapter does not implement or certify another ERP connector.

## Working rules

- Preserve user changes and use a reviewable task branch.
- Keep ERP-specific transactional Python here; Flutter/Rust live in Manufacturing.
- ERPNext remains stock/accounting authority. Use validated document methods, not direct ledger SQL.
- No machinery/robot control, PLC credentials or independent maintenance recurrence engine here.
- Before business APIs, enforce server-side role/company/site scope and test negative access.
- Do not implement posting before durable command identity and outcome recovery.
- Preserve client ISNACK separately; do not copy customer settings, data or private commercial plans here.
- Keep docs/status.md and versioned contracts honest; list unexecuted integration checks explicitly.
- Run affected fast and disposable Bench checks from docs/development.md.
- Do not infer equipment readiness from ERP maintenance completion.
