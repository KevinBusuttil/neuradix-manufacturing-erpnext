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
EXAMPLES = {
    "capabilities.json": "neuradix.erpnext.capabilities.v1",
    "capabilities_operator.json": "neuradix.erpnext.capabilities.v1",
    "work_order_page.json": "neuradix.erpnext.work_order_page.v1",
    "work_order_detail.json": "neuradix.erpnext.work_order_detail.v1",
    "work_order_deletion_page.json": "neuradix.erpnext.work_order_deletion_page.v1",
    "command_result_committed.json": RESULT,
    "command_result_replayed.json": RESULT,
    "command_result_rejected.json": RESULT,
    "command_result_fenced.json": RESULT,
    "command_outcome_committed.json": OUTCOME,
    "command_outcome_rejected.json": OUTCOME,
    "command_outcome_fenced.json": OUTCOME,
    "command_outcome_not_found.json": OUTCOME,
    "fence_result_fenced.json": FENCE,
    "fence_result_committed.json": FENCE,
    "fence_result_in_progress.json": FENCE,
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
        self.assertEqual(files - set(EXAMPLES), {"errors.json", "command_hash_vectors.json"})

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
            "contract_version": "0.4.0-draft",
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
