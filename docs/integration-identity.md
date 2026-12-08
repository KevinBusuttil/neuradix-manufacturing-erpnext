# Integration identity runbook

How a System Manager provisions, rotates and revokes the principal used by a Neuradix
Manufacturing backend: read-only (Reader role) or, for command receipts and outcome discovery
(EN-02), Reader plus the Operator role. Use synthetic data on development sites; never reuse test
credentials at a customer.

## Provision

1. Install or migrate the app. `after_install`/`after_migrate` create the `Neuradix Integration Reader`
   role (desk access off) and exactly one Work Order Custom DocPerm for it granting `read` only.
   Adding that first Custom DocPerm copies Work Order's standard permissions into Custom DocPerm, as
   Frappe's Role Permission Manager does; review ERPNext upgrades that change standard Work Order
   permissions on such sites. Uninstall restores the standard permissions if nobody edited the
   copies.
2. Create one `Neuradix Manufacturing Site` per physical site: a stable uppercase `site_id`, its
   Company and the root warehouse of that site's warehouse subtree. Subtrees of one Company must not
   overlap. Company and root warehouse cannot be changed afterwards. Re-parenting warehouses so
   that two sites overlap makes both unavailable until the tree or sites are corrected.
3. Create a dedicated user per Manufacturing deployment. Give it **only** the
   `Neuradix Integration Reader` role; any other role makes every call fail.
4. Create a `Neuradix Integration Principal` for that user and list only the sites it serves.
5. Generate the user's API key and secret from the User record and store them only in the
   Manufacturing backend's secret store (MF-02). Never place them in Flutter, device configuration
   or source control.
6. Call `capabilities` with the new credentials and check `principal.sites` (and
   `principal.command_access` for an operator, below).
7. Recommended on ERPNext v16: set the user's **Restrict IP** to the Manufacturing backend's
   egress addresses. v16 enforces it for API-key requests (v15 did not); behind a proxy Frappe
   uses the first `X-Forwarded-For` hop.

Scope comes only from the principal record. Do not give the integration user User Permission
records: on v16, ERPNext's company-restriction permission hooks would then also filter Work
Orders by linked masters. Field masking (v16 `mask` on Work Order fields) is not supported for
the integration role; masked scope fields would make in-scope orders disappear. When System
Settings' *Log API Requests* is enabled, each read is logged with its path and user.

The principal can call only the four GET read methods. Every other route, including
`/api/resource`, `frappe.client`, desk pages and private files, returns 403 for it.

## Operator principals (EN-02 command receipts)

A Manufacturing backend that submits commands and must recover uncertain deliveries needs an
**operator principal**: the same kind of dedicated user and principal record, holding both
`Neuradix Integration Reader` and `Neuradix Integration Operator` and no other role.

1. Install or migrate the app; it creates the Operator role with desk access off and **no**
   DocType permission. Do not add permissions to it: every migrate removes any Custom DocPerm
   granted to it. The command methods authorize callers themselves.
2. Give the dedicated user both roles, create (or keep) its `Neuradix Integration Principal` with
   the sites it serves, and issue API credentials as in *Provision*.
3. Call `capabilities`: `principal.command_access` must be `true`. Production sites list no
   `commands.command_types` until a later increment (EN-03) adds a production operation.

### Posting principal (EN-03; test configurations only)

The third role, `Neuradix Integration Poster`, is granted separately to a principal that posts
finished output. It carries exactly Work Order and BOM read and Stock Entry and Serial and Batch
Bundle create, write and submit (see the [contract](api-contract.md#posting-role)); every migrate
re-applies exactly these. A principal may hold it only together with the Reader and Operator
roles: the Poster role without the Operator role makes every call answer 403. `capabilities`
reports it as `principal.posting_access`. The output command type is registered only where the
site configuration sets `allow_tests` and `neuradix_enable_output_posting`; do not grant the role
on a real site before Kevin's go-ahead and the capability gate.

The Operator role alone does not make a user a principal (every call answers 403). An operator
principal keeps the four read methods and may additionally call `POST submit_command`,
`POST fence_command` and `GET command_outcome`; a Reader-only principal gets 403 there. Receipts
themselves are readable only by System Managers in desk; no integration user can open them through
`/api/resource`, `frappe.client` or desk routes.

## Command receipts after rotation

A command receipt belongs to the Manufacturing site it was first recorded for, not to the user who
recorded it (that user is kept as `first_principal` for audit). Any enabled operator principal
authorized for that site can look up, replay or fence the key. Rotating the integration user,
including replacing it by a new user, therefore does not lose outcome discovery:

1. Provision the new operator principal for the same sites and store its credentials.
2. Switch the backend to it. Lookups and resends of keys recorded by the old user return the
   recorded receipt (`command_outcome`, `submit_command` with `replayed: true`, `fence_command`).
3. Disable the old user or principal record.

Removing a site from every operator principal, or disabling the site record, makes its receipts
unreachable over the API until a principal is authorized for it again; the receipts are kept.
Uninstalling the app drops them (see [development](development.md)); keep the uninstall backup if
they must survive.

## Rotate and revoke

- Rotate by generating a new secret, updating the backend, then confirming the old secret returns 401.
- Revoke immediately by disabling the user (token authentication then fails with 401) or the
  principal record (authenticated calls then fail with 403). Removing the Operator role withdraws
  command access only; the reads keep working.
- Remove a site from the principal to narrow scope; disable a site record to withdraw it for everyone.

## Verify

The real-site test suite (`bench --site <site> run-tests --app neuradix_manufacturing_erpnext`) covers
Guest, role-less users, ERPNext Manufacturing Users, principals without records, disabled users,
disabled principals, principals that gain another role, unauthorized and unknown sites, direct
identifier probing, Frappe's generic list/count/document routes and token authentication over HTTP.
For operators it also covers the Operator role alone, Reader-only principals on command methods,
wrong HTTP methods, `cmd` smuggling, generic routes to receipts, other sites and Companies, and
outcome discovery by a rotated principal.
