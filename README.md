# Neuradix Manufacturing ERPNext

The ERP-side portion of the ERPNext connector for the independent Neuradix Manufacturing
product, installed as a Frappe companion app. The connector's Rust client, translation and
shared interface belong in Manufacturing. ERPNext remains authoritative for inventory,
valuation and accounting in the stock pools assigned to this connector.

**Status: EN-01 and EN-02 merged (development).** Provides a least-privilege
integration identity bound to Manufacturing sites, a read-only, scoped Work Order API (list,
detail, deletion markers) and, for principals that also hold the Operator role, durable command
receipts with conflict detection, fencing and outcome discovery (EN-02, wire contract
`0.4.0-draft`), all with versioned JSON Schemas. EN-03 (finished-output recording) is merged as far as
its first two increments:
increment 1 specifies it (contract `0.5.0-draft`) and increment 2 implements the posting, the
Poster role and the posted-output read (contract `0.6.0-draft`), registered only on test
configurations. ADR-0012's increment 1 (contract `0.7.0-draft`, merged) adds Operator
reads of an order's stock entries and of WIP stock and defines the material command types; its
increment 2 (merged) makes them and output payload version 2 executable, registered only on test
configurations. Production sites list no command type; stock posting, production posting and
maintenance synchronization are declared unavailable. No machine control is implemented.
**Targets Frappe/ERPNext v16 only** (Kevin's explicit decision, 29 November 2026): qualified on
Frappe v16.61.0 / ERPNext v16.61.0 (EN-01 merged with wire contract `0.3.0-draft`); v15 is not
supported.

**Approved direction, 29 November 2026:** keep Manufacturing ERP-independent, complete the
first ERPNext workflow, then add connectors driven by customer demand. Capabilities are
declared per integration profile; one ERP owns each stock pool. The immediate engineering
step, Manufacturing's **MF-02C** neutral connector/read boundary, merged together with this app's
v16 move (wire contract `0.3.0-draft`). EN-02 (receipts and outcome discovery) merged on 6 December
2026 in PR #5; the production intent's business policies stay pending and the next increment is
Kevin's selection. These are decisions and planned work: today's implementation is
still ERPNext-only, with scoped reads. See the self-contained
[approved connector direction](docs/implementation-plan.md#approved-connector-direction).

## Documentation

- [Implementation plan and M0–M8 mapping](docs/implementation-plan.md)
- [Approved connector direction and next increment](docs/implementation-plan.md#approved-connector-direction)
- [API contract: identity, scope, Work Order reads and planned transactions](docs/api-contract.md)
- [Integration identity runbook](docs/integration-identity.md)
- [Installation and validation](docs/development.md)
- [Current status and compatibility](docs/status.md)

[Manufacturing](https://github.com/KevinBusuttil/neuradix-manufacturing) contains the Flutter/Rust
product and full specification/commercial baseline (private access required).
[Robotics integration plan](https://github.com/KevinBusuttil/neuradix-robotics-platform/blob/main/docs/integrations/Neuradix-Manufacturing.md)
explains the mandatory machinery boundary independently of that private repository.
The local documentation is self-contained for companion development.

## Install on a disposable development site

Use a Frappe/ERPNext v16 Bench (Python 3.14, Node 24), with ERPNext installed first:

```bash
bench get-app https://github.com/KevinBusuttil/neuradix-manufacturing-erpnext.git
bench --site dev.localhost install-app neuradix_manufacturing_erpnext
bench setup requirements --python --dev neuradix_manufacturing_erpnext
bench --site dev.localhost set-config allow_tests true
bench --site dev.localhost set-config neuradix_enable_synthetic_commands 1   # disposable sites only
CI=1 bench --site dev.localhost run-tests --app neuradix_manufacturing_erpnext
```

The tests create synthetic companies, users and Work Orders and commit shared fixtures, so run
them only on a disposable site. See [development](docs/development.md).

The qualification target is Frappe v16.61.0 / ERPNext v16.61.0. This is a test target, not a
claim that every v16 installation is supported; v15 is no longer supported or tested. See the
current validation record.

Integration principals call authenticated GET methods under
`/api/method/neuradix_manufacturing_erpnext.api.v1.` (`capabilities`, `work_orders`, `work_order`,
`work_order_deletions`); Frappe wraps results in `message`. Principals that also hold the
`Neuradix Integration Operator` role may call `submit_command` (POST), `fence_command` (POST) and
`command_outcome` (GET). No guest access is enabled. Provision a dedicated user holding only the
`Neuradix Integration Reader` role (plus the Operator role for commands) and a principal record as
described in the [runbook](docs/integration-identity.md); never use an administrator token as the
product's integration account. Never set `neuradix_enable_synthetic_commands` on a production
site.

No ISNACK code is copied in EN-00 or EN-01. No distribution licence is selected by this scaffold;
resolve release licensing and notices before distribution.
