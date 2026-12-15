"""The material contract (ADR-0012, 0.7.0-draft): command payloads, receipts and the two reads.

Fast checks against the generated schemas and the observed examples. From increment 2 the
commands are executable on test configurations only (``neuradix_enable_material_posting``);
``test_material_posting`` posts them on a real site.
"""

import copy
import importlib.util
import json
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

from neuradix_manufacturing_erpnext.integration import canonical
from neuradix_manufacturing_erpnext.integration import constants as c

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = ROOT / "neuradix_manufacturing_erpnext" / "contracts"
REQUEST = "neuradix.erpnext.command_request.v1"
RESULT = "neuradix.erpnext.command_result.v1"
STOCK_ENTRY_PAGE = "neuradix.erpnext.stock_entry_page.v1"
WIP_STOCK_PAGE = "neuradix.erpnext.wip_stock_page.v1"
DETAIL = "neuradix.erpnext.work_order_detail.v1"
CAPABILITIES = "neuradix.erpnext.capabilities.v1"
FINGERPRINT = "wo1:" + "ab" * 32
ITEMS_VERSION = "ri1:" + "cd" * 32


def builder():
    spec = importlib.util.spec_from_file_location(
        "build_contract_schemas", ROOT / "tools" / "build_contract_schemas.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def validator(schema_id):
    schema = json.loads((CONTRACTS / f"{schema_id}.schema.json").read_text())
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


def example(name):
    return json.loads((CONTRACTS / "examples" / name).read_text())


def errors(schema_validator, document):
    return [e.message for e in schema_validator.iter_errors(document)]


def rows(count, name_length=40, lot=True, fill=("I", "L")):
    return [
        {
            "item_code": f"{index:02d}".ljust(name_length, fill[0]),
            "quantity": "12.345",
            "uom": "Kg",
            "lot": f"{index:02d}".ljust(name_length, fill[1]) if lot else None,
        }
        for index in range(count)
    ]


def material_payload(command_type):
    payload = {
        "order": "MFG-WO-2026-00001",
        "order_version": FINGERPRINT,
        "required_items_version": ITEMS_VERSION,
        "rows": [
            {"item_code": "RM-POWDER", "quantity": "2.5", "uom": "Kg", "lot": "LOT 7/A"},
            {"item_code": "RM-WATER", "quantity": "10", "uom": "Kg", "lot": None},
        ],
        "occurred_at": "2026-12-14T10:15:00.25+01:00",
        "deadline": "2026-12-14T09:30:00Z",
    }
    if command_type == c.TRANSFER_COMMAND_TYPE:
        payload["source_location"] = "Stores - NXA"
    elif command_type == c.RETURN_COMMAND_TYPE:
        payload.update(mode="order_return", target_location="Stores - NXA")
    return payload


def output_payload_v2(**changes):
    payload = {
        "order": "MFG-WO-2026-00001",
        "order_version": FINGERPRINT,
        "good_quantity": "12.5",
        "loss_quantity": "0",
        "uom": "Kg",
        "lot": None,
        "target_location": None,
        "material_policy": "explicit_rows",
        "required_items_version": ITEMS_VERSION,
        "measured_items": ["RM-POWDER"],
        "consumption": [
            {"item_code": "RM-POWDER", "quantity": "2.5", "uom": "Kg", "lot": "LOT 7/A"}
        ],
        "occurred_at": None,
        "deadline": "2026-12-14T09:30:00Z",
    }
    payload.update(changes)
    return payload


def request(command_type, payload_schema, payload):
    vector = json.loads((CONTRACTS / "examples" / "command_hash_vectors.json").read_text())
    hashed = vector["vectors"][0]
    return {
        "schema": REQUEST,
        "contract_version": c.CONTRACT_VERSION,
        "key": "0190a6f2-7c1e-7b3a-9f00-1d2e3f4051aa",
        "generation": 1,
        "site": "NXT-A1",
        "command_type": command_type,
        "payload_schema": payload_schema,
        "payload": payload,
        "origin": hashed["input"]["origin"],
        "payload_hash": hashed["payload_hash"],
    }


class BuilderMirrorsConstantsTests(unittest.TestCase):
    """The schema builder keeps its own lists; they must equal the runtime's."""

    def test_code_lists_and_types(self):
        built = builder()
        self.assertEqual(built.CONTRACT_VERSION, c.CONTRACT_VERSION)
        self.assertEqual(built.OUTPUT_REJECTION_CODES, list(c.OUTPUT_REJECTION_CODES))
        self.assertEqual(built.OUTPUT_V2_REJECTION_CODES, list(c.OUTPUT_V2_REJECTION_CODES))
        self.assertEqual(built.OUTPUT_PAYLOAD_SCHEMA_V2, c.OUTPUT_PAYLOAD_SCHEMA_V2)
        self.assertEqual(
            {name: list(codes) for name, codes in c.MATERIAL_REJECTION_CODES.items()},
            built.MATERIAL_REJECTION_CODES,
        )
        self.assertEqual(
            {name: schema for name, (schema, _, _) in built.MATERIAL_TYPES.items()},
            dict(c.MATERIAL_PAYLOAD_SCHEMAS),
        )
        self.assertEqual(set(built.MATERIAL_TYPES), set(c.MATERIAL_COMMAND_TYPES))
        self.assertEqual(built.MAX_MATERIAL_ROWS, c.MAX_MATERIAL_ROWS)
        self.assertEqual(built.RECEIPT_COMMAND_TYPES, sorted(c.REMARKS_PREFIXES))

    def test_version_1_codes_are_a_subset_of_version_2(self):
        self.assertLess(set(c.OUTPUT_REJECTION_CODES), set(c.OUTPUT_V2_REJECTION_CODES))
        for codes in c.MATERIAL_REJECTION_CODES.values():
            self.assertEqual(list(codes), sorted(set(codes)))

    def test_remarks_prefixes_do_not_prefix_each_other(self):
        prefixes = list(c.REMARKS_PREFIXES.values())
        for one in prefixes:
            for other in prefixes:
                if one != other:
                    self.assertFalse(other.startswith(one + " "), (one, other))


class MaterialRequestTests(unittest.TestCase):
    def setUp(self):
        self.validator = validator(REQUEST)

    def test_each_material_payload_is_bound_to_its_type(self):
        for command_type, payload_schema in c.MATERIAL_PAYLOAD_SCHEMAS.items():
            with self.subTest(command_type=command_type):
                valid = request(command_type, payload_schema, material_payload(command_type))
                self.assertEqual([], errors(self.validator, valid))
                for other_type, other_schema in c.MATERIAL_PAYLOAD_SCHEMAS.items():
                    if other_type != command_type:
                        crossed = request(command_type, other_schema, valid["payload"])
                        self.assertTrue(errors(self.validator, crossed), other_type)
                        foreign = request(other_type, other_schema, valid["payload"])
                        self.assertTrue(errors(self.validator, foreign), other_type)

    def test_material_payload_rules(self):
        def changed(command_type, change):
            payload = material_payload(command_type)
            change(payload)
            return request(command_type, c.MATERIAL_PAYLOAD_SCHEMAS[command_type], payload)

        transfer, back, used = (
            c.TRANSFER_COMMAND_TYPE,
            c.RETURN_COMMAND_TYPE,
            c.CONSUMPTION_COMMAND_TYPE,
        )
        valid = {
            "fifty rows": (used, lambda p: p.update(rows=rows(50))),
            "expired lots to quarantine": (back, lambda p: p.update(mode="expired_to_quarantine")),
            "no occurrence time": (transfer, lambda p: p.update(occurred_at=None)),
        }
        for label, (command_type, change) in valid.items():
            with self.subTest(case=label):
                self.assertEqual([], errors(self.validator, changed(command_type, change)))
        cases = {
            "no rows": (transfer, lambda p: p.update(rows=[])),
            "fifty-one rows": (transfer, lambda p: p.update(rows=rows(51))),
            "zero quantity": (used, lambda p: p["rows"][0].update(quantity="0")),
            "negative quantity": (used, lambda p: p["rows"][0].update(quantity="-1")),
            "float quantity": (used, lambda p: p["rows"][0].update(quantity=2.5)),
            "lot with edge space": (transfer, lambda p: p["rows"][0].update(lot=" LOT")),
            "row extra member": (transfer, lambda p: p["rows"][0].update(warehouse="x")),
            "row without lot member": (transfer, lambda p: p["rows"][0].pop("lot")),
            "missing items version": (used, lambda p: p.pop("required_items_version")),
            "null items version": (used, lambda p: p.update(required_items_version=None)),
            "other items version form": (
                used,
                lambda p: p.update(required_items_version="ri2:" + "cd" * 32),
            ),
            "missing deadline": (back, lambda p: p.pop("deadline")),
            "transfer without source": (transfer, lambda p: p.pop("source_location")),
            "transfer with a mode": (transfer, lambda p: p.update(mode="order_return")),
            "return without mode": (back, lambda p: p.pop("mode")),
            "return of another mode": (back, lambda p: p.update(mode="scrap")),
            "return without target": (back, lambda p: p.pop("target_location")),
            "consumption with a source": (used, lambda p: p.update(source_location="Stores")),
        }
        for label, (command_type, change) in cases.items():
            with self.subTest(case=label):
                self.assertTrue(errors(self.validator, changed(command_type, change)))

    def test_output_version_2_payload_rules(self):
        def output(payload_schema=c.OUTPUT_PAYLOAD_SCHEMA_V2, **changes):
            return request(c.OUTPUT_COMMAND_TYPE, payload_schema, output_payload_v2(**changes))

        valid = {
            "measured rows": output(),
            "measured item not consumed": output(consumption=[]),
            "as configured": output(
                material_policy="as_configured_in_erp",
                required_items_version=None,
                measured_items=[],
                consumption=[],
            ),
            "fifty rows": output(measured_items=[f"I{n}" for n in range(50)], consumption=rows(50)),
        }
        for label, case in valid.items():
            with self.subTest(case=label):
                self.assertEqual([], errors(self.validator, case))
        cases = {
            "as version 1": output(payload_schema=c.OUTPUT_PAYLOAD_SCHEMA),
            "measured rows without items version": output(required_items_version=None),
            "as configured with items version": output(
                material_policy="as_configured_in_erp", measured_items=[], consumption=[]
            ),
            "as configured with measured items": output(
                material_policy="as_configured_in_erp", required_items_version=None, consumption=[]
            ),
            "as configured with consumption": output(
                material_policy="as_configured_in_erp",
                required_items_version=None,
                measured_items=[],
            ),
            "measured item twice": output(measured_items=["RM-POWDER", "RM-POWDER"]),
            "fifty-one measured items": output(measured_items=[f"I{n}" for n in range(51)]),
            "fifty-one consumption rows": output(consumption=rows(51)),
            "zero consumption": output(
                consumption=[{"item_code": "RM", "quantity": "0", "uom": "Kg", "lot": None}]
            ),
            "other policy": output(material_policy="backflush"),
        }
        for label, case in cases.items():
            with self.subTest(case=label):
                self.assertTrue(errors(self.validator, case))
        missing = output()
        del missing["payload"]["consumption"]
        self.assertTrue(errors(self.validator, missing))

    def test_fifty_rows_of_ordinary_names_fit_the_payload_bound(self):
        """ADR-0012 M3: the bound counts UTF-8 bytes, so 50 rows fit only with short names.

        They fit with 40 ASCII characters; not at the 140-character limit, nor with 40 characters
        of a 3-byte script.
        """
        ordinary = output_payload_v2(
            measured_items=[row["item_code"] for row in rows(50)], consumption=rows(50)
        )
        self.assertLess(len(canonical.canonical_json(ordinary).encode()), c.MAX_PAYLOAD_BYTES)
        transfer = material_payload(c.TRANSFER_COMMAND_TYPE)
        transfer["rows"] = rows(50)
        self.assertLess(len(canonical.canonical_json(transfer).encode()), c.MAX_PAYLOAD_BYTES)
        longest = output_payload_v2(
            measured_items=[row["item_code"] for row in rows(50, 140)], consumption=rows(50, 140)
        )
        self.assertGreater(len(canonical.canonical_json(longest).encode()), c.MAX_PAYLOAD_BYTES)
        wide = rows(50, fill=("\u54c1", "\u6279"))
        three_byte = output_payload_v2(
            measured_items=[row["item_code"] for row in wide], consumption=wide
        )
        self.assertGreater(len(canonical.canonical_json(three_byte).encode()), c.MAX_PAYLOAD_BYTES)

    def test_results_fit_the_result_bound_with_the_longest_names(self):
        name = "N" * 140
        for command_type, result in MaterialReceiptTests.RESULTS.items():
            with self.subTest(command_type=command_type):
                longest = {
                    member: name if member != "posted_at" and member != "mode" else value
                    for member, value in result.items()
                }
                text = canonical.canonical_json(longest)
                self.assertLess(len(text.encode()), c.MAX_RESULT_BYTES)


class MaterialReceiptTests(unittest.TestCase):
    RESULTS = {
        c.TRANSFER_COMMAND_TYPE: {
            "stock_entry": "MAT-STE-2026-00001",
            "posted_at": "2026-12-14T06:14:26.925345-05:00",
            "source_warehouse": "Stores - NXA",
            "target_warehouse": "Plant A1 WIP - NXA",
        },
        c.RETURN_COMMAND_TYPE: {
            "stock_entry": "MAT-STE-2026-00002",
            "posted_at": "2026-12-14T06:14:26.925345-05:00",
            "mode": "order_return",
            "source_warehouse": "Plant A1 WIP - NXA",
            "target_warehouse": "Stores - NXA",
        },
        c.CONSUMPTION_COMMAND_TYPE: {
            "stock_entry": "MAT-STE-2026-00003",
            "posted_at": "2026-12-14T06:14:26.925345-05:00",
            "source_warehouse": "Plant A1 WIP - NXA",
        },
    }

    def setUp(self):
        self.validator = validator(RESULT)
        self.committed = example("command_result_committed.json")
        self.rejected = example("command_result_rejected.json")

    def receipt(self, base, command_type, payload_schema, **changes):
        answer = copy.deepcopy(base)
        answer["receipt"].update(
            command_type=command_type, payload_schema=payload_schema, **changes
        )
        return answer

    def test_each_material_receipt_binds_its_result_and_codes(self):
        for command_type, payload_schema in c.MATERIAL_PAYLOAD_SCHEMAS.items():
            own_codes = set(c.MATERIAL_REJECTION_CODES[command_type])
            with self.subTest(command_type=command_type):
                posted = self.receipt(
                    self.committed, command_type, payload_schema, result=self.RESULTS[command_type]
                )
                self.assertEqual([], errors(self.validator, posted))
                for code in sorted(own_codes):
                    refused = self.receipt(
                        self.rejected, command_type, payload_schema, rejection_code=code
                    )
                    self.assertEqual([], errors(self.validator, refused), code)
                for other_type, result in self.RESULTS.items():
                    if other_type != command_type:
                        crossed = self.receipt(
                            self.committed, command_type, payload_schema, result=result
                        )
                        self.assertTrue(errors(self.validator, crossed), other_type)
                foreign = (
                    set(c.OUTPUT_V2_REJECTION_CODES).union(*c.MATERIAL_REJECTION_CODES.values())
                    - own_codes
                )
                for code in sorted(foreign):
                    refused = self.receipt(
                        self.rejected, command_type, payload_schema, rejection_code=code
                    )
                    self.assertTrue(errors(self.validator, refused), code)

    def test_output_refusal_codes_follow_the_payload_version(self):
        added = sorted(set(c.OUTPUT_V2_REJECTION_CODES) - set(c.OUTPUT_REJECTION_CODES))
        self.assertIn("lot_short_in_wip", added)
        for code in added:
            with self.subTest(code=code):
                v2 = self.receipt(
                    self.rejected,
                    c.OUTPUT_COMMAND_TYPE,
                    c.OUTPUT_PAYLOAD_SCHEMA_V2,
                    rejection_code=code,
                )
                self.assertEqual([], errors(self.validator, v2))
                v1 = self.receipt(
                    self.rejected,
                    c.OUTPUT_COMMAND_TYPE,
                    c.OUTPUT_PAYLOAD_SCHEMA,
                    rejection_code=code,
                )
                self.assertTrue(errors(self.validator, v1))
        posted = example("command_result_output_committed.json")
        posted["receipt"]["payload_schema"] = c.OUTPUT_PAYLOAD_SCHEMA_V2
        self.assertEqual([], errors(self.validator, posted))


class MaterialReadTests(unittest.TestCase):
    def test_stock_entry_page_rules(self):
        page_validator = validator(STOCK_ENTRY_PAGE)
        page = example("stock_entry_page.json")
        self.assertEqual([], errors(page_validator, page))
        kinds = {item["kind"] for item in page["items"]}
        self.assertLessEqual(
            {"transfer_to_wip", "transfer", "output", "return_from_wip"}, kinds, "observed kinds"
        )

        def first(kind):
            return next(i for i, item in enumerate(page["items"]) if item["kind"] == kind)

        def mutated(kind, change):
            changed = copy.deepcopy(page)
            change(changed["items"][first(kind)])
            return changed

        def row(change):
            return lambda item: change(item["rows"][0])

        cases = {
            "in site without a name": (
                "transfer_to_wip",
                row(lambda r: r.update(target={"warehouse": None, "in_site": True})),
            ),
            "outside the site with a name": (
                "transfer_to_wip",
                row(lambda r: r.update(source={"warehouse": "Stores - NXA", "in_site": False})),
            ),
            "location without in_site": (
                "transfer_to_wip",
                row(lambda r: r.update(target={"warehouse": "Plant A1 WIP - NXA"})),
            ),
            "finished quantity on a transfer": (
                "transfer_to_wip",
                lambda item: item.update(finished_quantity="1"),
            ),
            "output without finished quantity": (
                "output",
                lambda item: item.update(finished_quantity=None),
            ),
            "output without loss": ("output", lambda item: item.update(process_loss_quantity=None)),
            "unknown kind": ("transfer", lambda item: item.update(kind="issue")),
            "draft": ("transfer", lambda item: item.update(state="draft")),
            "receipt of another type": (
                "output",
                lambda item: item.update(
                    receipt={"key": item["receipt"]["key"], "command_type": "neuradix.x.y"}
                ),
            ),
            "receipt with remarks": (
                "output",
                lambda item: item["receipt"].update(remarks="Neuradix Manufacturing"),
            ),
            "empty lots": ("return_from_wip", row(lambda r: r.update(lots=[]))),
            "negative row quantity": ("transfer", row(lambda r: r.update(quantity="-1"))),
            "unknown role": ("transfer", row(lambda r: r.update(role="scrap"))),
            "a price": ("transfer", row(lambda r: r.update(basic_rate="10"))),
            "remarks": ("transfer", lambda item: item.update(remarks="x")),
        }
        for label, (kind, change) in cases.items():
            with self.subTest(case=label):
                self.assertTrue(errors(page_validator, mutated(kind, change)))
        missing_order = copy.deepcopy(page)
        del missing_order["work_order"]
        self.assertTrue(errors(page_validator, missing_order))

    def test_wip_stock_page_rules(self):
        page_validator = validator(WIP_STOCK_PAGE)
        page = example("wip_stock_page.json")
        self.assertEqual([], errors(page_validator, page))
        tracked = next(i for i, item in enumerate(page["items"]) if item["lots"])
        untracked = next(i for i, item in enumerate(page["items"]) if item["lots"] is None)

        def mutated(index, change):
            changed = copy.deepcopy(page)
            change(changed["items"][index])
            return changed

        valid = {
            "negative balance": mutated(untracked, lambda item: item.update(quantity="-2.5")),
            "negative lot": mutated(tracked, lambda item: item["lots"][0].update(quantity="-1")),
        }
        for label, case in valid.items():
            with self.subTest(case=label):
                self.assertEqual([], errors(page_validator, case))
        cases = {
            "negative zero": mutated(untracked, lambda item: item.update(quantity="-0")),
            "float quantity": mutated(untracked, lambda item: item.update(quantity=2.5)),
            "trailing zero": mutated(untracked, lambda item: item.update(quantity="2.50")),
            "lot without code": mutated(tracked, lambda item: item["lots"][0].pop("code")),
            "a valuation": mutated(tracked, lambda item: item.update(valuation_rate="1")),
            "lots missing": mutated(untracked, lambda item: item.pop("lots")),
        }
        for label, case in cases.items():
            with self.subTest(case=label):
                self.assertTrue(errors(page_validator, case))
        missing_warehouse = copy.deepcopy(page)
        del missing_warehouse["warehouse"]
        self.assertTrue(errors(page_validator, missing_warehouse))

    def test_detail_reports_tracking_and_the_items_version(self):
        detail_validator = validator(DETAIL)
        detail = example("work_order_detail.json")
        order = detail["work_order"]
        self.assertRegex(order["required_items_version"], r"^ri1:[0-9a-f]{64}$")
        self.assertTrue(order["required_items"])

        def mutated(change):
            changed = copy.deepcopy(detail)
            change(changed["work_order"])
            return changed

        cases = {
            "no items version": mutated(lambda o: o.pop("required_items_version")),
            "null items version": mutated(lambda o: o.update(required_items_version=None)),
            "other form": mutated(lambda o: o.update(required_items_version="ri2:" + "cd" * 32)),
            "no tracking": mutated(lambda o: o["required_items"][0].pop("tracking")),
            "tracking member missing": mutated(
                lambda o: o["required_items"][0]["tracking"].pop("has_expiry_date")
            ),
            "tracking as number": mutated(
                lambda o: o["required_items"][0]["tracking"].update(has_batch_no=1)
            ),
        }
        for label, case in cases.items():
            with self.subTest(case=label):
                self.assertTrue(errors(detail_validator, case))

    def test_settings_facts_for_material_recording(self):
        caps_validator = validator(CAPABILITIES)
        caps = example("capabilities.json")
        settings = caps["erp_settings"]
        for member in (
            "extra_transfer_percentage",
            "per_bom_component_check",
            "continuous_consumption",
            "cost_from_consumption_entries",
        ):
            with self.subTest(member=member):
                self.assertIn(member, settings)
                changed = copy.deepcopy(caps)
                del changed["erp_settings"][member]
                self.assertTrue(errors(caps_validator, changed))
        cases = {
            "negative percentage": {"extra_transfer_percentage": "-1"},
            "percentage as number": {"extra_transfer_percentage": 50},
            "flag as text": {"continuous_consumption": "1"},
            "flag as null": {"per_bom_component_check": None},
        }
        for label, change in cases.items():
            with self.subTest(case=label):
                changed = copy.deepcopy(caps)
                changed["erp_settings"].update(change)
                self.assertTrue(errors(caps_validator, changed))
        unexpressed = copy.deepcopy(caps)
        unexpressed["erp_settings"]["extra_transfer_percentage"] = None
        self.assertEqual([], errors(caps_validator, unexpressed))
        commands = caps["commands"]
        self.assertEqual(commands["stock_entry_page_schema"], STOCK_ENTRY_PAGE)
        self.assertEqual(commands["wip_stock_page_schema"], WIP_STOCK_PAGE)
        # The test site enables material posting; a production site never lists these types.
        offered = {
            (entry["command_type"], entry["payload_schema"]) for entry in commands["command_types"]
        }
        self.assertTrue(set(c.MATERIAL_PAYLOAD_SCHEMAS.items()) <= offered)
        self.assertIn((c.OUTPUT_COMMAND_TYPE, c.OUTPUT_PAYLOAD_SCHEMA_V2), offered)
        self.assertFalse(caps["operations"]["post_stock"])
        self.assertFalse(caps["operations"]["post_production"])


if __name__ == "__main__":
    unittest.main()
