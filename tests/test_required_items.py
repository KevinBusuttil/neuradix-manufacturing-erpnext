"""Required-items version form ri1 and its published vectors (ADR-0012 M12)."""

import hashlib
import json
import unittest
from pathlib import Path

from neuradix_manufacturing_erpnext.integration import required_items as ri
from neuradix_manufacturing_erpnext.integration import serialization as ser

ROOT = Path(__file__).resolve().parents[1]
VECTORS = ROOT / "neuradix_manufacturing_erpnext" / "contracts" / "examples"
VECTORS = VECTORS / "required_items_version_vectors.json"

# The first vector's canonical text, written out by hand: rows in order, members sorted.
FIRST_CANONICAL = (
    '{"items":[{"has_batch_no":true,"has_expiry_date":true,"has_serial_no":false,'
    '"include_item_in_manufacturing":true,"item_code":"NX-RM-FLOUR","operation":null,'
    '"required_qty":"60","row":1,"stock_uom":"Kg"},{"has_batch_no":false,'
    '"has_expiry_date":false,"has_serial_no":false,"include_item_in_manufacturing":true,'
    '"item_code":"NX-RM-SUGAR","operation":null,"required_qty":"15","row":2,"stock_uom":"Kg"}]}'
)


def load():
    return json.loads(VECTORS.read_text(encoding="utf-8"))


def stored_row(**changes):
    row = {
        "idx": 1,
        "item_code": "NX-RM-FLOUR",
        "operation": "",
        "stock_uom": "Kg",
        "required_qty": "60.000000000",
        "include_item_in_manufacturing": 1,
        "has_batch_no": 1,
        "has_expiry_date": "1",
        "has_serial_no": None,
        # Not members: counters change without changing what the order requires.
        "transferred_qty": "12.000000000",
        "consumed_qty": "0.000000000",
        "source_warehouse": "Stores - NXA",
    }
    row.update(changes)
    return row


class RequiredItemsVersionTests(unittest.TestCase):
    def test_published_vectors_reproduce(self):
        document = load()
        self.assertEqual(document["form"], "ri1")
        self.assertEqual(document["contract_version"], "0.7.0-draft")
        self.assertEqual(document["members"], list(ri.ITEM_MEMBERS))
        self.assertGreaterEqual(len(document["vectors"]), 5)
        for vector in document["vectors"]:
            with self.subTest(vector=vector["name"]):
                self.assertEqual(ri.canonical_text(vector["input"]), vector["canonical"])
                self.assertEqual(ri.version(vector["input"]), vector["version"])
                self.assertRegex(vector["version"], ri.PATTERN)

    def test_first_vector_matches_the_written_out_form(self):
        first = load()["vectors"][0]
        self.assertEqual(first["canonical"], FIRST_CANONICAL)
        digest = hashlib.sha256(FIRST_CANONICAL.encode("utf-8")).hexdigest()
        self.assertEqual(first["version"], "ri1:" + digest)

    def test_vectors_differ_where_the_rows_differ(self):
        versions = [vector["version"] for vector in load()["vectors"]]
        self.assertEqual(len(versions), len(set(versions)))

    def test_values_from_stored_rows(self):
        values = ri.values_from_row(stored_row())
        self.assertEqual(set(values), set(ri.ITEM_MEMBERS))
        self.assertEqual(values["required_qty"], "60")
        self.assertEqual(values["row"], 1)
        self.assertIsNone(values["operation"])
        self.assertIs(values["has_expiry_date"], True)
        self.assertIs(values["has_serial_no"], False)
        base = ri.of_rows([stored_row()])
        same_counters = stored_row(transferred_qty="40.000000000", source_warehouse="Other")
        self.assertEqual(base, ri.of_rows([same_counters]))
        for member, value in (
            ("required_qty", "60.500000000"),
            ("item_code", "NX-RM-OATS"),
            ("stock_uom", "Gram"),
            ("operation", "Mixing"),
            ("include_item_in_manufacturing", 0),
            ("has_batch_no", 0),
            ("has_expiry_date", 0),
            ("has_serial_no", 1),
            ("idx", 2),
        ):
            with self.subTest(member=member):
                self.assertNotEqual(base, ri.of_rows([stored_row(**{member: value})]))
        self.assertNotEqual(base, ri.of_rows([stored_row(), stored_row(idx=2)]))
        self.assertNotEqual(base, ri.of_rows([]))

    def test_incomplete_or_mistyped_values_are_refused(self):
        rows = load()["vectors"][0]["input"]
        first = rows[0]
        cases = {
            "not a list": {"items": rows},
            "missing member": [{k: v for k, v in first.items() if k != "row"}],
            "extra member": [dict(first, transferred_qty="1")],
            "float quantity": [dict(first, required_qty=60.0)],
            "text flag": [dict(first, has_batch_no="1")],
            "null item": [dict(first, item_code=None)],
            "number as text member": [dict(first, stock_uom=1)],
            "boolean row": [dict(first, row=True)],
            "row zero": [dict(first, row=0)],
            "rows out of order": [rows[1], rows[0]],
            "row twice": [first, dict(first, item_code="NX-RM-OTHER")],
        }
        for label, case in cases.items():
            with self.subTest(case=label), self.assertRaises(ValueError):
                ri.version(case)

    def test_stored_values_the_form_cannot_express_are_contract_errors(self):
        for row in (
            stored_row(required_qty=60.0),
            stored_row(required_qty="-1.000000000"),
            stored_row(item_code=None),
        ):
            with self.subTest(row=row), self.assertRaises(ser.ContractValueError):
                ri.of_rows([row])
        with self.assertRaises(ser.ContractValueError):
            ri.of_rows([stored_row(), stored_row()])


if __name__ == "__main__":
    unittest.main()
