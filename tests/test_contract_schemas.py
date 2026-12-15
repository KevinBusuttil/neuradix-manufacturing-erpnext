"""The published schemas are generated, valid, and accept the observed real-site examples."""

import copy
import json
import subprocess
import sys
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = ROOT / "neuradix_manufacturing_erpnext" / "contracts"
RESULT = "neuradix.erpnext.command_result.v1"
OUTCOME = "neuradix.erpnext.command_outcome.v1"
FENCE = "neuradix.erpnext.fence_result.v1"
PRODUCTION_OUTPUT = "neuradix.erpnext.production_output.v1"
OUTPUT_TYPE = "neuradix.erpnext.record_production_output"
EXAMPLES = {
    "capabilities.json": "neuradix.erpnext.capabilities.v1",
    "capabilities_operator.json": "neuradix.erpnext.capabilities.v1",
    "capabilities_poster.json": "neuradix.erpnext.capabilities.v1",
    "work_order_page.json": "neuradix.erpnext.work_order_page.v1",
    "work_order_detail.json": "neuradix.erpnext.work_order_detail.v1",
    "work_order_deletion_page.json": "neuradix.erpnext.work_order_deletion_page.v1",
    "command_result_committed.json": RESULT,
    "command_result_replayed.json": RESULT,
    "command_result_rejected.json": RESULT,
    "command_result_fenced.json": RESULT,
    "command_result_output_committed.json": RESULT,
    "command_result_output_lot.json": RESULT,
    "command_result_transfer_committed.json": RESULT,
    "command_result_return_committed.json": RESULT,
    "command_result_quarantine_committed.json": RESULT,
    "command_result_consumption_committed.json": RESULT,
    "command_outcome_committed.json": OUTCOME,
    "command_outcome_rejected.json": OUTCOME,
    "command_outcome_fenced.json": OUTCOME,
    "command_outcome_not_found.json": OUTCOME,
    "fence_result_fenced.json": FENCE,
    "fence_result_committed.json": FENCE,
    "fence_result_in_progress.json": FENCE,
    "production_output_submitted.json": PRODUCTION_OUTPUT,
    "production_output_cancelled.json": PRODUCTION_OUTPUT,
    "production_output_deleted.json": PRODUCTION_OUTPUT,
    "stock_entry_page.json": "neuradix.erpnext.stock_entry_page.v1",
    "wip_stock_page.json": "neuradix.erpnext.wip_stock_page.v1",
}


def validator(schema_id):
    schema = json.loads((CONTRACTS / f"{schema_id}.schema.json").read_text())
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


def example(name):
    return json.loads((CONTRACTS / "examples" / name).read_text())


class ContractSchemaTests(unittest.TestCase):
    def test_committed_schemas_are_current(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "build_contract_schemas.py"), "--check"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_observed_examples_are_valid(self):
        for name, schema_id in EXAMPLES.items():
            with self.subTest(example=name):
                errors = list(validator(schema_id).iter_errors(example(name)))
                self.assertEqual([], [error.message for error in errors])

    def test_contract_rejects_lossy_or_ambiguous_values(self):
        page_validator = validator("neuradix.erpnext.work_order_page.v1")
        base = example("work_order_page.json")
        self.assertTrue(base["items"], "example page must contain orders")

        def mutated(change):
            payload = copy.deepcopy(base)
            change(payload["items"][0])
            return payload

        cases = {
            "float quantity": lambda item: item["quantities"].__setitem__("planned", 12.5),
            "exponent": lambda item: item["quantities"].__setitem__("planned", "1E+2"),
            "trailing zero": lambda item: item["quantities"].__setitem__("planned", "12.50"),
            "negative": lambda item: item["quantities"].__setitem__("planned", "-1"),
            "naive time": lambda item: item.__setitem__("modified_at", "2026-09-28T12:00:00"),
            "draft": lambda item: item.__setitem__("lifecycle", "draft"),
            "extra field": lambda item: item.__setitem__("valuation", "10"),
            "missing fg": lambda item: item["warehouses"].__setitem__("fg", None),
        }
        for label, change in cases.items():
            with self.subTest(case=label):
                self.assertTrue(list(page_validator.iter_errors(mutated(change))))

    def test_every_example_file_is_listed(self):
        files = {path.name for path in (CONTRACTS / "examples").glob("*.json")}
        self.assertEqual(
            files - set(EXAMPLES),
            {
                "errors.json",
                "command_hash_vectors.json",
                "order_fingerprint_vectors.json",
                "required_items_version_vectors.json",
            },
        )

    def test_observed_command_examples_cover_each_outcome(self):
        self.assertEqual(example("command_result_replayed.json")["replayed"], True)
        for name, member, value in (
            ("command_result_committed.json", "outcome", "committed"),
            ("command_result_rejected.json", "outcome", "rejected"),
            ("command_result_fenced.json", "outcome", "fenced"),
            ("command_outcome_not_found.json", "status", "not_found"),
            ("fence_result_in_progress.json", "status", "in_progress"),
            ("fence_result_committed.json", "status", "committed"),
        ):
            with self.subTest(example=name):
                self.assertEqual(example(name)[member], value)
        operator = example("capabilities_operator.json")
        self.assertTrue(operator["principal"]["command_access"])
        self.assertFalse(example("capabilities.json")["principal"]["command_access"])

    def test_command_answers_reject_inconsistent_receipts(self):
        committed = example("command_result_committed.json")
        rejected = example("command_result_rejected.json")
        fenced = example("fence_result_fenced.json")

        def receipt_change(base, change):
            payload = copy.deepcopy(base)
            change(payload["receipt"])
            return payload

        cases = {
            "committed without result": (RESULT, committed, lambda r: r.update(result=None)),
            "committed with rejection": (
                RESULT,
                committed,
                lambda r: r.update(rejection_code="synthetic_rejected"),
            ),
            "native refs null": (RESULT, committed, lambda r: r.update(native_refs=None)),
            "native ref extra member": (
                RESULT,
                committed,
                lambda r: r["native_refs"][0].update(owner="x"),
            ),
            "missing member": (RESULT, committed, lambda r: r.pop("fenced_through")),
            "extra member": (RESULT, committed, lambda r: r.update(principal="x")),
            "uppercase hash": (
                RESULT,
                committed,
                lambda r: r.update(payload_hash=r["payload_hash"].upper()),
            ),
            "naive recorded_at": (
                RESULT,
                committed,
                lambda r: r.update(recorded_at="2026-09-28T12:00:00"),
            ),
            "pending status": (RESULT, committed, lambda r: r.update(status="pending")),
            "applying status": (RESULT, committed, lambda r: r.update(status="applying")),
            "rejected with result": (RESULT, rejected, lambda r: r.update(result={"a": 1})),
            "rejected with refs": (
                RESULT,
                rejected,
                lambda r: r.update(native_refs=[{"doctype": "ToDo", "name": "x"}]),
            ),
            "rejected without code": (RESULT, rejected, lambda r: r.update(rejection_code=None)),
            "fence with origin": (
                FENCE,
                fenced,
                lambda r: r.update(origin=committed["receipt"]["origin"]),
            ),
            "fence without fenced_through": (
                FENCE,
                fenced,
                lambda r: r.update(fenced_through=None),
            ),
            "fence with generation zero": (FENCE, fenced, lambda r: r.update(fenced_through=0)),
        }
        for label, (schema_id, base, change) in cases.items():
            with self.subTest(case=label):
                self.assertTrue(
                    list(validator(schema_id).iter_errors(receipt_change(base, change)))
                )

    def test_command_answers_reject_inconsistent_envelopes(self):
        not_found = example("command_outcome_not_found.json")
        in_progress = example("fence_result_in_progress.json")
        committed_result = example("command_result_committed.json")
        receipt = committed_result["receipt"]
        cases = {
            "not_found with receipt": (OUTCOME, dict(not_found, receipt=receipt)),
            "in_progress with receipt": (FENCE, dict(in_progress, receipt=receipt)),
            "committed lookup without receipt": (
                OUTCOME,
                dict(not_found, status="committed"),
            ),
            "result in progress": (RESULT, dict(committed_result, outcome="in_progress")),
            "outcome differs from receipt": (RESULT, dict(committed_result, outcome="fenced")),
            "lookup differs from receipt": (
                OUTCOME,
                dict(example("command_outcome_committed.json"), status="rejected"),
            ),
            "result without replayed": (
                RESULT,
                {k: v for k, v in committed_result.items() if k != "replayed"},
            ),
            "result with status": (RESULT, dict(committed_result, status="committed")),
            "older contract": (RESULT, dict(committed_result, contract_version="0.3.0-draft")),
            "site id only": (RESULT, dict(committed_result, site="NXT-A1")),
        }
        for label, (schema_id, payload) in cases.items():
            with self.subTest(case=label):
                self.assertTrue(list(validator(schema_id).iter_errors(payload)))

    def test_command_request_schema(self):
        request_validator = validator("neuradix.erpnext.command_request.v1")
        vector = json.loads((CONTRACTS / "examples" / "command_hash_vectors.json").read_text())
        hashed = vector["vectors"][0]
        request = {
            "schema": "neuradix.erpnext.command_request.v1",
            "contract_version": "0.7.0-draft",
            "key": "0190a6f2-7c1e-7b3a-9f00-1d2e3f4051aa",
            "generation": 1,
            **hashed["input"],
            "payload_hash": hashed["payload_hash"],
        }
        self.assertEqual([], [e.message for e in request_validator.iter_errors(request)])
        cases = {
            "nil key": dict(request, key="00000000-0000-0000-0000-000000000000"),
            "uppercase key": dict(request, key=request["key"].upper()),
            "generation zero": dict(request, generation=0),
            "generation above 2^53-1": dict(request, generation=2**53),
            "generation text": dict(request, generation="1"),
            "unknown member": dict(request, extra=1),
            "origin missing member": dict(request, origin={"command_id": request["key"]}),
            "payload array": dict(request, payload=[]),
            "hash without prefix": dict(request, payload_hash=hashed["payload_hash"][7:]),
            "payload schema without version": dict(request, payload_schema="neuradix.test.x"),
        }
        for label, payload in cases.items():
            with self.subTest(case=label):
                self.assertTrue(list(request_validator.iter_errors(payload)))

    def output_request(self):
        vector = json.loads((CONTRACTS / "examples" / "command_hash_vectors.json").read_text())
        hashed = vector["vectors"][0]
        return {
            "schema": "neuradix.erpnext.command_request.v1",
            "contract_version": "0.7.0-draft",
            "key": "0190a6f2-7c1e-7b3a-9f00-1d2e3f4051aa",
            "generation": 1,
            "site": "NXT-A1",
            "command_type": OUTPUT_TYPE,
            "payload_schema": OUTPUT_TYPE + ".v1",
            "payload": {
                "order": "MFG-WO-2026-00001",
                "order_version": "wo1:" + "ab" * 32,
                "good_quantity": "12.5",
                "loss_quantity": "0",
                "uom": "Kg",
                "lot": {
                    "code": "LOT 2026-12-08/A",
                    "continues_existing": False,
                    "production_date": "2026-12-07",
                },
                "target_location": None,
                "material_policy": "as_configured_in_erp",
                "occurred_at": "2026-12-08T10:15:00.25+01:00",
                "deadline": "2026-12-08T09:30:00Z",
            },
            "origin": hashed["input"]["origin"],
            "payload_hash": hashed["payload_hash"],
        }

    def test_output_command_request_binds_its_payload(self):
        request_validator = validator("neuradix.erpnext.command_request.v1")
        request = self.output_request()
        self.assertEqual([], [e.message for e in request_validator.iter_errors(request)])
        untracked = copy.deepcopy(request)
        untracked["payload"].update(lot=None, occurred_at=None, target_location="Stores - NXA")
        self.assertEqual([], [e.message for e in request_validator.iter_errors(untracked)])

        def payload(**changes):
            changed = copy.deepcopy(request)
            changed["payload"].update(changes)
            return changed

        def lot(**changes):
            changed = copy.deepcopy(request)
            changed["payload"]["lot"].update(changes)
            return changed

        missing = copy.deepcopy(request)
        del missing["payload"]["deadline"]
        cases = {
            "other payload version": dict(request, payload_schema=OUTPUT_TYPE + ".v3"),
            "version 1 payload as version 2": dict(request, payload_schema=OUTPUT_TYPE + ".v2"),
            "bare command type": dict(request, command_type="record_production_output"),
            "missing deadline": missing,
            "extra member": payload(operator="x"),
            "zero good quantity": payload(good_quantity="0"),
            "float quantity": payload(good_quantity=12.5),
            "trailing zero": payload(good_quantity="12.50"),
            "negative loss": payload(loss_quantity="-1"),
            "other material policy": payload(material_policy="backflush"),
            "naive deadline": payload(deadline="2026-12-08T09:30:00"),
            "naive occurred_at": payload(occurred_at="2026-12-08 10:15:00"),
            "other fingerprint form": payload(order_version="wo2:" + "ab" * 32),
            "uppercase fingerprint": payload(order_version="wo1:" + "AB" * 32),
            "lot code leading space": lot(code=" LOT"),
            "lot code trailing space": lot(code="LOT "),
            "lot code control character": lot(code="LOT\n1"),
            "lot code too long": lot(code="L" * 141),
            "lot without production date": lot(production_date=None),
            "lot extra member": lot(expiry_date="2027-12-07"),
        }
        for label, case in cases.items():
            with self.subTest(case=label):
                self.assertTrue(list(request_validator.iter_errors(case)))
        self.assertEqual(
            [], [e.message for e in request_validator.iter_errors(lot(code="L" * 140))]
        )

    def test_output_receipts_bind_their_result_and_refusal_codes(self):
        result_validator = validator(RESULT)
        rejected = example("command_result_rejected.json")
        committed = example("command_result_committed.json")

        def as_output(base, **changes):
            answer = copy.deepcopy(base)
            answer["receipt"].update(
                command_type=OUTPUT_TYPE, payload_schema=OUTPUT_TYPE + ".v1", **changes
            )
            return answer

        output_result = {
            "stock_entry": "MAT-STE-2026-00001",
            "posted_at": "2026-12-08T06:14:26.925345-05:00",
            "finished_quantity": "12.5",
            "process_loss_quantity": "0",
            "target_warehouse": "Finished Goods A1 - NXA",
            "batch": {
                "batch_id": "LOT 2026-12-08/A",
                "created": True,
                "manufacturing_date": "2026-12-07",
                "expiry_date": None,
            },
        }
        valid = {
            "known refusal": as_output(rejected, rejection_code="over_tolerance"),
            "posted output": as_output(committed, result=output_result),
        }
        for label, answer in valid.items():
            with self.subTest(case=label):
                self.assertEqual([], [e.message for e in result_validator.iter_errors(answer)])
        cases = {
            "unknown refusal": as_output(rejected, rejection_code="synthetic_rejected"),
            "result of another shape": as_output(committed, result={"a": 1}),
            "zero finished quantity": as_output(
                committed, result=dict(output_result, finished_quantity="0")
            ),
            "batch extra member": as_output(
                committed, result=dict(output_result, batch={**output_result["batch"], "x": 1})
            ),
        }
        for label, answer in cases.items():
            with self.subTest(case=label):
                self.assertTrue(list(result_validator.iter_errors(answer)))
        # Codes outside the output set stay open to other command types.
        self.assertEqual([], list(result_validator.iter_errors(rejected)))

    def test_output_recording_facts_are_closed(self):
        detail_validator = validator("neuradix.erpnext.work_order_detail.v1")
        caps_validator = validator("neuradix.erpnext.capabilities.v1")
        detail = example("work_order_detail.json")
        caps = example("capabilities.json")
        self.assertRegex(detail["work_order"]["fingerprint"], r"^wo1:[0-9a-f]{64}$")
        self.assertIsNotNone(detail["work_order"]["plan_row"])
        self.assertEqual(caps["commands"]["production_output_schema"], PRODUCTION_OUTPUT)

        def order(change):
            payload = copy.deepcopy(detail)
            change(payload["work_order"])
            return payload

        def capabilities(change):
            payload = copy.deepcopy(caps)
            change(payload)
            return payload

        cases = {
            "fingerprint form": (
                detail_validator,
                order(lambda o: o.update(fingerprint="wo2:" + "0" * 64)),
            ),
            "missing fingerprint": (detail_validator, order(lambda o: o.pop("fingerprint"))),
            "raw backflush text": (
                detail_validator,
                order(lambda o: o.update(backflush_basis="BOM")),
            ),
            "plan row extra member": (
                detail_validator,
                order(lambda o: o["plan_row"].update(owner="x")),
            ),
            "plan row float": (
                detail_validator,
                order(lambda o: o["plan_row"].update(remaining=1.5)),
            ),
            "item settings missing": (
                detail_validator,
                order(lambda o: o["item_settings"].pop("has_expiry_date")),
            ),
            "naive created_at": (
                detail_validator,
                order(lambda o: o.update(created_at="2026-12-08T06:14:14")),
            ),
            "precision above 9": (
                caps_validator,
                capabilities(lambda c: c["erp_settings"].update(quantity_precision=10)),
            ),
            "negative allowance": (
                caps_validator,
                capabilities(
                    lambda c: c["erp_settings"].update(overproduction_allowance_percentage="-1")
                ),
            ),
            "missing posting access": (
                caps_validator,
                capabilities(lambda c: c["principal"].pop("posting_access")),
            ),
            "posting access as text": (
                caps_validator,
                capabilities(lambda c: c["principal"].update(posting_access="false")),
            ),
            "other output schema": (
                caps_validator,
                capabilities(
                    lambda c: c["commands"].update(production_output_schema="neuradix.x.v2")
                ),
            ),
        }
        for label, (case_validator, payload) in cases.items():
            with self.subTest(case=label):
                self.assertTrue(list(case_validator.iter_errors(payload)))

    def test_plan_row_is_one_of_three_closed_shapes(self):
        detail_validator = validator("neuradix.erpnext.work_order_detail.v1")
        caps_validator = validator("neuradix.erpnext.capabilities.v1")
        detail = example("work_order_detail.json")
        known = detail["work_order"]["plan_row"]
        self.assertIsNotNone(known["maximum_for_order"])
        no_single_row = dict.fromkeys(known, None) | {"maximum_for_order": "0", "remaining": "0"}
        withheld = {
            "row_type": known["row_type"],
            "row": known["row"],
            "planned": None,
            "process_loss_percentage": None,
            "maximum_for_order": None,
            "remaining": None,
        }

        def with_row(plan_row):
            payload = copy.deepcopy(detail)
            payload["work_order"]["plan_row"] = plan_row
            return payload

        for label, plan_row in (
            ("known", known),
            ("no single row", no_single_row),
            ("withheld", withheld),
        ):
            with self.subTest(valid=label):
                self.assertEqual(list(detail_validator.iter_errors(with_row(plan_row))), [])
        invalid = {
            "no row with headroom": no_single_row | {"maximum_for_order": "5"},
            "no row but a type": no_single_row | {"row_type": "production_plan_item"},
            "withheld with planned": withheld | {"planned": "10"},
            "withheld with one quantity": withheld | {"remaining": "3"},
            "withheld without row": withheld | {"row": None},
            "known without maximum": known | {"maximum_for_order": None},
            "known without loss": known | {"process_loss_percentage": None},
        }
        for label, plan_row in invalid.items():
            with self.subTest(invalid=label):
                self.assertTrue(list(detail_validator.iter_errors(with_row(plan_row))))
        caps = example("capabilities.json")
        unexpressed = copy.deepcopy(caps)
        unexpressed["erp_settings"]["overproduction_allowance_percentage"] = None
        self.assertEqual(list(caps_validator.iter_errors(unexpressed)), [])
        for bad in ("33.3333333333", 33.3, "1e2"):
            with self.subTest(allowance=bad):
                payload = copy.deepcopy(caps)
                payload["erp_settings"]["overproduction_allowance_percentage"] = bad
                self.assertTrue(list(caps_validator.iter_errors(payload)))

    def test_production_output_state_rules(self):
        output_validator = validator(PRODUCTION_OUTPUT)
        base = {
            "schema": PRODUCTION_OUTPUT,
            "contract_version": "0.7.0-draft",
            **{
                member: example("command_result_committed.json")[member]
                for member in ("generated_at", "source", "site", "key")
            },
            "output": {
                "stock_entry": "MAT-STE-2026-00001",
                "state": "submitted",
                "version": "2026-12-08 06:14:26.925345",
                "posted_at": "2026-12-08T06:14:26.925345-05:00",
                "work_order": "MFG-WO-2026-00001",
                "amended_by": None,
                "finished_quantity": "12.5",
                "process_loss_quantity": "0",
                "rows": [
                    {
                        "row": 1,
                        "item_code": "NX-FG-0001",
                        "quantity": "12.5",
                        "stock_uom": "Kg",
                        "source_warehouse": None,
                        "target_warehouse": "Finished Goods A1 - NXA",
                        "finished": True,
                        "batch_no": None,
                    }
                ],
                "batch": None,
            },
        }
        deleted = copy.deepcopy(base)
        deleted["output"].update(
            state="deleted",
            version=None,
            posted_at=None,
            work_order=None,
            finished_quantity=None,
            process_loss_quantity=None,
            rows=[],
        )
        for label, payload in (("submitted", base), ("deleted", deleted)):
            with self.subTest(case=label):
                self.assertEqual([], [e.message for e in output_validator.iter_errors(payload)])

        def output(source, **changes):
            payload = copy.deepcopy(source)
            payload["output"].update(changes)
            return payload

        cases = {
            "deleted with rows": output(deleted, rows=base["output"]["rows"]),
            "deleted with version": output(deleted, version=base["output"]["version"]),
            "submitted without version": output(base, version=None),
            "cancelled without quantity": output(base, state="cancelled", finished_quantity=None),
            "draft state": output(base, state="draft"),
            "row zero": output(base, rows=[dict(base["output"]["rows"][0], row=0)]),
        }
        for label, payload in cases.items():
            with self.subTest(case=label):
                self.assertTrue(list(output_validator.iter_errors(payload)))

    def test_capabilities_never_enable_writes(self):
        caps_validator = validator("neuradix.erpnext.capabilities.v1")
        payload = example("capabilities.json")
        for operation in ("post_stock", "post_production", "maintenance_sync"):
            with self.subTest(operation=operation):
                enabled = copy.deepcopy(payload)
                enabled["operations"][operation] = True
                self.assertTrue(list(caps_validator.iter_errors(enabled)))


if __name__ == "__main__":
    unittest.main()
