"""Work Order fingerprint form wo1 and its published vectors (ADR-0010 O6)."""

import datetime as dt
import hashlib
import json
import unittest
from pathlib import Path

from neuradix_manufacturing_erpnext.integration import fingerprint as fp

ROOT = Path(__file__).resolve().parents[1]
VECTORS = ROOT / "neuradix_manufacturing_erpnext" / "contracts" / "examples"
VECTORS = VECTORS / "order_fingerprint_vectors.json"

# The first vector's canonical text, written out by hand: members sorted, compact, nulls kept.
FIRST_CANONICAL = (
    '{"bom_no":"BOM-NX-FG-0001-001","company":"NX Test Alpha Manufacturing Ltd",'
    '"creation":"2026-12-08 09:15:02.123456","fg_warehouse":"Finished Goods A1 - NXA",'
    '"from_wip_warehouse":false,"has_batch_no":true,"has_serial_no":false,'
    '"name":"MFG-WO-2026-00001","production_item":"NX-FG-0001","qty":"150",'
    '"scrap_warehouse":null,"skip_transfer":false,"source_warehouse":"Stores - NXA",'
    '"stock_uom":"Kg","track_semi_finished_goods":false,"transfer_material_against":"Work Order",'
    '"use_multi_level_bom":true,"wip_warehouse":"Work In Progress A1 - NXA"}'
)


def load():
    return json.loads(VECTORS.read_text(encoding="utf-8"))


class FingerprintTests(unittest.TestCase):
    def test_published_vectors_reproduce(self):
        document = load()
        self.assertEqual(document["form"], "wo1")
        self.assertEqual(document["contract_version"], "0.5.0-draft")
        self.assertEqual(document["members"], list(fp.MEMBERS))
        self.assertGreaterEqual(len(document["vectors"]), 4)
        for vector in document["vectors"]:
            with self.subTest(vector=vector["name"]):
                self.assertEqual(fp.canonical_text(vector["input"]), vector["canonical"])
                self.assertEqual(fp.fingerprint(vector["input"]), vector["fingerprint"])
                self.assertRegex(vector["fingerprint"], fp.PATTERN)

    def test_first_vector_matches_the_written_out_form(self):
        first = load()["vectors"][0]
        self.assertEqual(first["canonical"], FIRST_CANONICAL)
        digest = hashlib.sha256(FIRST_CANONICAL.encode("utf-8")).hexdigest()
        self.assertEqual(first["fingerprint"], "wo1:" + digest)

    def test_vectors_differ_where_the_order_differs(self):
        prints = [vector["fingerprint"] for vector in load()["vectors"]]
        self.assertEqual(len(prints), len(set(prints)))

    def test_values_from_a_database_row(self):
        row = {
            "name": "WO-1",
            "creation": dt.datetime(2026, 12, 8, 9, 15, 2, 123456),
            "company": "C",
            "production_item": "I",
            "bom_no": "B",
            "use_multi_level_bom": 1,
            "qty": "150.000000000",
            "stock_uom": "Kg",
            "source_warehouse": "",
            "wip_warehouse": None,
            "fg_warehouse": "FG",
            "scrap_warehouse": "",
            "from_wip_warehouse": 0,
            "skip_transfer": "1",
            "transfer_material_against": "",
            "track_semi_finished_goods": 0,
            "has_batch_no": 1,
            "has_serial_no": 0,
            "status": "In Process",  # not a member: status is checked separately
            "produced_qty": "5.000000000",
        }
        values = fp.values_from_row(row)
        self.assertEqual(set(values), set(fp.MEMBERS))
        self.assertEqual(values["creation"], "2026-12-08 09:15:02.123456")
        self.assertEqual(values["qty"], "150")
        self.assertIsNone(values["source_warehouse"])
        self.assertIsNone(values["transfer_material_against"])
        self.assertIs(values["skip_transfer"], True)
        self.assertIs(values["use_multi_level_bom"], True)
        same_counters = dict(row, produced_qty="9.000000000", status="Completed")
        self.assertEqual(fp.of_row(row), fp.of_row(same_counters))
        for member, value in (
            ("qty", "151.000000000"),
            ("fg_warehouse", "FG2"),
            ("creation", dt.datetime(2026, 12, 8, 9, 15, 2, 123457)),
            ("has_batch_no", 0),
            ("transfer_material_against", "Job Card"),
        ):
            with self.subTest(member=member):
                self.assertNotEqual(fp.of_row(row), fp.of_row(dict(row, **{member: value})))

    def test_incomplete_or_mistyped_values_are_refused(self):
        values = load()["vectors"][0]["input"]
        cases = {
            "missing member": {k: v for k, v in values.items() if k != "qty"},
            "extra member": dict(values, status="Completed"),
            "float quantity": dict(values, qty=150.0),
            "text flag": dict(values, has_batch_no="1"),
            "number as text member": dict(values, company=1),
            "null creation": dict(values, creation=None),
        }
        for label, case in cases.items():
            with self.subTest(case=label), self.assertRaises(ValueError):
                fp.fingerprint(case)


if __name__ == "__main__":
    unittest.main()
