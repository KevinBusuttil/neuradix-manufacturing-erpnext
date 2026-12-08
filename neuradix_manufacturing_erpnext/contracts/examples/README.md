# Observed contract examples

These are `message` bodies returned over HTTP by a real Frappe v16.61.0 / ERPNext v16.61.0 site
(Python 3.14, MariaDB 10.11 for this capture, time zone America/New_York), captured on
8 December 2026 (contract 0.5.0-draft) by `neuradix_manufacturing_erpnext/tests/test_http_api.py` (reads, to the
synthetic Reader principal `nx-int-a1@example.test`) and `test_commands_http.py` (EN-02 command
results, lookups and fences, and `capabilities_operator.json`, to the synthetic operator principal
`nx-op-a1@example.test`) with `NEURADIX_CONTRACT_CAPTURE_DIR` set. `errors.json` keeps only the
HTTP status and Frappe `exc_type` of each error case; Frappe error bodies are not part of this
contract.

The capture site enables the test-only synthetic command type, so both capabilities examples list
`neuradix.test.synthetic_effect` in `commands.command_types`; a production site lists none. The
command examples' keys, origins, hashes and `ToDo` names are random per run.

`command_hash_vectors.json` is not a capture: it publishes canonical-JSON and payload-hash vectors
(and refused inputs) for `sha256-canonical-v1`, checked by `tests/test_canonical.py`. Nor is
`order_fingerprint_vectors.json`: it publishes Work Order fingerprint vectors (form `wo1`),
checked by `tests/test_fingerprint.py`. The detail example's order belongs to a synthetic
Production Plan, so its `plan_row` is filled. `production_output.v1` has no example until
EN-03 increment 2 implements its method.

All companies, users, items and documents are synthetic test fixtures. `test.localhost` is the
disposable site name. The fast test `tests/test_contract_schemas.py` validates every example
against its schema; Manufacturing vendors these files verbatim with a SHA-256 manifest.
