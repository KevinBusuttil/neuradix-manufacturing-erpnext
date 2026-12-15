# Observed contract examples

These are `message` bodies returned over HTTP by a real Frappe v16.61.0 / ERPNext v16.61.0 site
(Python 3.14, MariaDB 10.11 for this capture, time zone America/New_York), captured on
14 December 2026 (contract 0.7.0-draft; the three capabilities examples and the four material
command results on 15 December, ADR-0012 increment 2) by
`neuradix_manufacturing_erpnext/tests/test_http_api.py`
(reads, to the synthetic Reader principal `nx-int-a1@example.test`), `test_commands_http.py`
(EN-02 command results, lookups and fences, and `capabilities_operator.json`, to the synthetic
operator principal `nx-op-a1@example.test`) and `test_output_posting.py` (EN-03 output results,
posted-output reads and `capabilities_poster.json`, to the synthetic poster principal
`nx-post-a1@example.test`), `test_material_posting.py` (the four material command results:
transfer, order return, quarantine and consumption, to the same poster) and `test_stock_reads.py` (`stock_entry_page.json` and
`wip_stock_page.json`, ADR-0012's material reads, to the synthetic operator principal: one
order's transfer, cancelled and amended plain transfer, companion-posted output and return, and
the WIP's stock before the return) with `NEURADIX_CONTRACT_CAPTURE_DIR` set. `errors.json` keeps only the
HTTP status and Frappe `exc_type` of each error case; Frappe error bodies are not part of this
contract.

The capture site enables every test-only command type, so the capabilities examples list the
three material types, `neuradix.erpnext.record_production_output` with payload versions 1 and 2,
and `neuradix.test.synthetic_effect` in `commands.command_types`; a production site lists none. The command examples' keys, origins,
hashes, document names and lot codes are random per run.

`command_hash_vectors.json` is not a capture: it publishes canonical-JSON and payload-hash vectors
(and refused inputs) for `sha256-canonical-v1`, checked by `tests/test_canonical.py`. Nor is
`order_fingerprint_vectors.json`: it publishes Work Order fingerprint vectors (form `wo1`),
checked by `tests/test_fingerprint.py`. Nor is `required_items_version_vectors.json`: it
publishes required-items version vectors (form `ri1`), checked by `tests/test_required_items.py`. The detail example's order belongs to a synthetic
Production Plan, so its `plan_row` is filled.

All companies, users, items and documents are synthetic test fixtures. `test.localhost` is the
disposable site name. The fast test `tests/test_contract_schemas.py` validates every example
against its schema; Manufacturing vendors these files verbatim with a SHA-256 manifest.
