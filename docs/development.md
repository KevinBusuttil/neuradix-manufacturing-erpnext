# Development and validation

## Fast checks without a Bench

Python 3.14 package (the runtime Frappe v16 requires), tested by CI on Python 3.14:

```bash
python -m pip install -e . build ruff==0.12.12 jsonschema==4.25.1
python -m ruff check .
python -m ruff format --check .
python tools/build_contract_schemas.py --check
python -m unittest discover -s tests -v
python -m build
```

These cover the contract schemas, the observed examples, exact-decimal/time/cursor encoding,
capability flags, the route allowlist, command envelope validation and the canonical command hash
(including the published vectors in `contracts/examples/command_hash_vectors.json`, which are also
checked against Manufacturing's own canonical-form vectors). They import no Frappe code and prove
nothing about authentication, permissions, transactions, installation or ERP data. The real-site
suite below is the required evidence for those.

## Disposable ERPNext integration site

Pinned target: Frappe v16.61.0, ERPNext v16.61.0, Python 3.14, Node 24, MariaDB 11.8 and Redis 7,
as Frappe v16's own CI runs (Frappe v16 accepts MariaDB 10.6 to 11.8). v15 is not a target. The CI
integration job creates a fresh development site, installs ERPNext and this app, installs the
app's test-only dev dependency and runs:

```bash
bench setup requirements --python --dev neuradix_manufacturing_erpnext   # jsonschema for tests
bench --site test.localhost set-config allow_tests true
bench --site test.localhost set-config neuradix_enable_synthetic_commands 1   # test sites only
CI=1 bench --site test.localhost run-tests --app neuradix_manufacturing_erpnext
```

### Site configuration flags

| Key | Where | Effect |
|---|---|---|
| `allow_tests` | Disposable test sites only | Frappe's own switch for `bench run-tests` |
| `neuradix_enable_synthetic_commands` | Disposable test sites only | Together with `allow_tests`, registers the test-only command type `neuradix.test.synthetic_effect` (EN-02). With either key absent or false the type answers `UnsupportedCommandType` and capabilities list no command types |

Production sites set neither key. The synthetic operation only inserts a `ToDo`; it never touches
stock, production or accounts, but it is a command that commits data, so it must not be enabled on
a site with real users.

`CI` makes `bench run-tests` exit non-zero on failure (GitHub Actions sets it). Frappe v16 runs
`before_tests` hooks only for integration tests, which it recognises by `IntegrationTestCase`, so
the suite's base class derives from it. ERPNext v16 no longer ships a `before_tests` hook (its own
suites build a large preset data set on importing `erpnext.tests.utils`, which this app never
imports), so the app's hook performs the same minimal set-up ERPNext's v15 hook did: setup wizard,
fiscal year, Administrator roles, test defaults and time zone America/New_York.

On v16, cancelling a Work Order keeps its Job Cards (draft ones are discarded) instead of deleting
them, so deleting the cancelled order needs its Job Cards deleted first; the fixtures'
`delete_work_order` does that.

The suite (`neuradix_manufacturing_erpnext/tests/`) uses real users, roles, DocPerms and Frappe's
permission engine on synthetic fixtures: two Companies (`NX Test Alpha/Beta Manufacturing Ltd`),
three Manufacturing sites (`NXT-A1`, `NXT-A2` in Alpha; `NXT-B1` in Beta) with separate warehouse
subtrees, one finished item and two raw materials with three submitted BOMs (one with an
operation), and principals with distinct scopes. Shared
fixtures are committed because `test_http_api.py` sends real HTTP requests through Frappe's WSGI
application in another thread and database connection with API-key token authentication. That
class also commits its own Work Orders, Job Cards, API keys and Deleted Document rows, which
persist; every other test's changes are rolled back. The fixtures disable Manufacturing Settings
capacity planning so accumulated Job Cards cannot block later runs. Use a disposable site only.

The command suite (`test_commands.py` in-process, `test_commands_http.py` over HTTP) also needs
`neuradix_enable_synthetic_commands`. Each HTTP request runs in its own thread with its own
database connection and commits or rolls back on its own; the response is closed in that thread
(which runs Frappe's after-response work and closes its connection there). Tests use fresh UUID
keys and markers, roll back the test connection before reading what a request committed, and
never hold locks on it while a request runs. Concurrency tests park a request inside its
transaction with the synthetic operation's `hold` flag and detect a waiting request through
`information_schema.PROCESSLIST` (visible to the site's own database user). Command receipts and
the synthetic `ToDo` rows they create persist on the test site; receipts are never deleted.

Set `NEURADIX_CONTRACT_CAPTURE_DIR=<dir>` to write the HTTP responses observed by `test_http_api.py`
and `test_commands_http.py`.
CI uploads them as the `companion-contract-capture` artifact. The committed examples in
`neuradix_manufacturing_erpnext/contracts/examples/` are normalized `message` bodies from such a
capture (see that directory's README); refresh them and Manufacturing's vendored copy together.

Credentials in the ephemeral CI service configuration are test-only; never reuse them at a customer.
The application declares `required_apps = ["erpnext"]` and Frappe/ERPNext v16 dependencies in
`pyproject.toml`. Installation adds three configuration DocTypes, the command receipt DocType,
two Roles (Reader and Operator, both without desk access) and one read-only Custom DocPerm for the
Reader role. The Operator role holds no DocType permission; install and every migrate remove any
Custom DocPerm someone granted it. Frappe copies Work Order's standard permissions into Custom
DocPerm when that first custom rule is added. Uninstall removes the Reader role's rule, disables
both roles, and resets Work Order to its standard permissions only when the remaining custom rows
are unmodified copies. It creates no stock documents, scheduled jobs or equipment integration.

**Uninstalling drops the command receipts.** Frappe deletes an app's DocTypes and drops their
tables on uninstall; it cannot be told to keep one. `bench uninstall-app` takes a site backup
first unless `--no-backup` is passed: keep that backup (or export `tabNeuradix Command Receipt`)
when receipts must survive, because Manufacturing can no longer discover outcomes of keys whose
receipts were dropped, and a resent command would apply again.

Sources: [Frappe app structure](https://docs.frappe.io/framework/user/en/basics/apps),
[hooks](https://docs.frappe.io/framework/user/en/python-api/hooks),
[REST API and token authentication](https://docs.frappe.io/framework/user/en/guides/integration/rest_api)
and the pinned Frappe/ERPNext source.
