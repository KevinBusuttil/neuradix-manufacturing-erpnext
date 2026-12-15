"""The output payload parser agrees with the published schema (EN-03 increment 2)."""

import copy
import datetime as dt
import json
import unittest
from decimal import Decimal
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

from neuradix_manufacturing_erpnext.integration.command_errors import InvalidCommand
from neuradix_manufacturing_erpnext.integration.output_request import (
    LOT_CODE_PATTERN,
    fraction_digits,
    instant,
    parse_payload,
    remarks_line,
)

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = ROOT / "neuradix_manufacturing_erpnext" / "contracts"
OUTPUT_TYPE = "neuradix.erpnext.record_production_output"

PAYLOAD = {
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
}


def changed(**members):
    payload = copy.deepcopy(PAYLOAD)
    payload.update(members)
    return payload


def lot(**members):
    payload = copy.deepcopy(PAYLOAD)
    payload["lot"].update(members)
    return payload


def without(member):
    payload = copy.deepcopy(PAYLOAD)
    del payload[member]
    return payload


class OutputRequestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = CONTRACTS / "neuradix.erpnext.command_request.v1.schema.json"
        cls.request_validator = Draft202012Validator(
            json.loads(path.read_text()), format_checker=FormatChecker()
        )

    def schema_accepts(self, payload):
        request = {
            "schema": "neuradix.erpnext.command_request.v1",
            "contract_version": "0.7.0-draft",
            "key": "0190a6f2-7c1e-7b3a-9f00-1d2e3f4051aa",
            "generation": 1,
            "site": "NXT-A1",
            "command_type": OUTPUT_TYPE,
            "payload_schema": OUTPUT_TYPE + ".v1",
            "payload": payload,
            "origin": {
                "command_id": "0190a6f2-7c1e-7b3a-9f00-1d2e3f4051ab",
                "receipt_id": "0190a6f2-7c1e-7b3a-9f00-1d2e3f4051ac",
                "correlation_id": "0190a6f2-7c1e-7b3a-9f00-1d2e3f4051ad",
                "submitted_by": "0190a6f2-7c1e-7b3a-9f00-1d2e3f4051ae",
            },
            "payload_hash": "sha256:" + "0" * 64,
        }
        return not list(self.request_validator.iter_errors(request))

    def parser_accepts(self, payload):
        try:
            parse_payload(payload)
        except InvalidCommand:
            return False
        return True

    def test_parser_and_schema_agree(self):
        cases = {
            "valid": (PAYLOAD, True),
            "untracked, nothing optional": (
                changed(lot=None, occurred_at=None, target_location="Plant A1 FG - NXA"),
                True,
            ),
            "smallest quantity": (changed(good_quantity="0.000000001"), True),
            "largest quantity": (changed(good_quantity="999999999999.999999999"), True),
            "loss with fraction": (changed(loss_quantity="0.5"), True),
            "lot code of 140": (lot(code="L" * 140), True),
            "lot code of one": (lot(code="L"), True),
            "lot code inner spaces": (lot(code="A  B"), True),
            "continued lot": (lot(continues_existing=True), True),
            "nanosecond deadline": (changed(deadline="2026-12-08T09:30:00.123456789Z"), True),
            "negative offset": (changed(occurred_at="2026-12-08T04:15:00-05:00"), True),
            "not an object": ([], False),
            "missing deadline": (without("deadline"), False),
            "missing lot": (without("lot"), False),
            "extra member": (changed(operator="x"), False),
            "zero good": (changed(good_quantity="0"), False),
            "leading zero": (changed(good_quantity="012"), False),
            "trailing fraction zero": (changed(good_quantity="12.50"), False),
            "bare point": (changed(good_quantity="12."), False),
            "exponent": (changed(good_quantity="1e3"), False),
            "thirteen integer digits": (changed(good_quantity="1000000000000"), False),
            "ten fraction digits": (changed(good_quantity="0.0000000001"), False),
            "number not string": (changed(good_quantity=12.5), False),
            "negative loss": (changed(loss_quantity="-1"), False),
            "loss zero point zero": (changed(loss_quantity="0.0"), False),
            "empty order": (changed(order=""), False),
            "order of 141": (changed(order="W" * 141), False),
            "order not string": (changed(order=7), False),
            "empty uom": (changed(uom=""), False),
            "empty location": (changed(target_location=""), False),
            "other policy": (changed(material_policy="backflush"), False),
            "other fingerprint form": (changed(order_version="wo2:" + "ab" * 32), False),
            "uppercase fingerprint": (changed(order_version="wo1:" + "AB" * 32), False),
            "short fingerprint": (changed(order_version="wo1:abc"), False),
            "naive deadline": (changed(deadline="2026-12-08T09:30:00"), False),
            "space separator": (changed(occurred_at="2026-12-08 10:15:00Z"), False),
            "lowercase zone": (changed(deadline="2026-12-08T09:30:00z"), False),
            "ten fraction digits in time": (
                changed(deadline="2026-12-08T09:30:00.1234567890Z"),
                False,
            ),
            "null deadline": (changed(deadline=None), False),
            "lot not object": (changed(lot="LOT-1"), False),
            "lot extra member": (lot(expiry_date="2027-12-07"), False),
            "lot missing member": (
                changed(lot={"code": "L", "continues_existing": False}),
                False,
            ),
            "lot flag not boolean": (lot(continues_existing=0), False),
            "lot date not a date": (lot(production_date="2026-02-30"), False),
            "lot date with time": (lot(production_date="2026-12-07T00:00:00Z"), False),
            "lot date null": (lot(production_date=None), False),
            "lot code empty": (lot(code=""), False),
            "lot code of 141": (lot(code="L" * 141), False),
            "lot code leading space": (lot(code=" LOT"), False),
            "lot code trailing tab": (lot(code="LOT\t"), False),
            "lot code trailing no-break space": (lot(code="LOT "), False),
            "lot code leading line separator": (lot(code=" LOT"), False),
            "lot code trailing BOM": (lot(code="LOT﻿"), False),
            "lot code trailing ideographic space": (lot(code="LOT　"), False),
            "lot code control": (lot(code="LOT\x01A"), False),
            "lot code newline": (lot(code="LOT\nA"), False),
            "lot code delete": (lot(code="LOT\x7fA"), False),
            "lot code C1 control inside": (lot(code="LOT\x85A"), False),
            "lot code C1 control at the end": (lot(code="LOT\x9f"), False),
            "lot code less-than": (lot(code="LOT<A"), False),
            "lot code greater-than at the end": (lot(code="LOT>"), False),
            "lot code less-than at the start": (lot(code="<LOT"), False),
            "lot code ampersand": (lot(code="A&B"), True),
            "lot code inner no-break space": (lot(code="LOT\u00a0A"), True),
            "lot code astral character": (lot(code="LOT-\U0001f600"), True),
        }
        for label, (payload, accepted) in cases.items():
            with self.subTest(case=label):
                self.assertEqual(self.schema_accepts(payload), accepted)
                self.assertEqual(self.parser_accepts(payload), accepted)

    def test_lot_code_pattern_is_the_schemas_own_text(self):
        schema = json.loads(
            (CONTRACTS / "neuradix.erpnext.command_request.v1.schema.json").read_text()
        )
        patterns = []

        def walk(node):
            if isinstance(node, dict):
                for key, value in node.items():
                    if key in ("code", "lot") and isinstance(value, dict):
                        # A lot code (output lot) or a material row's nullable lot.
                        for option in [value, *value.get("anyOf", [])]:
                            if "pattern" in option:
                                patterns.append(option["pattern"])
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        walk(schema)
        # Output payload versions 1 and 2, and the material row.
        self.assertEqual(set(patterns), {LOT_CODE_PATTERN})
        self.assertGreaterEqual(len(patterns), 3)

    def test_impossible_instants_are_refused(self):
        # The schema states format date-time; its pattern alone admits these.
        for value in (
            "2026-02-30T09:30:00Z",
            "2026-12-08T24:00:00Z",
            "2026-12-08T09:60:00Z",
            "2026-12-08T09:30:00+24:00",
            "2026-12-08T09:30:00+01:60",
        ):
            with self.subTest(value=value):
                with self.assertRaises(InvalidCommand):
                    instant(value)
                self.assertFalse(self.parser_accepts(changed(deadline=value)))

    def test_typed_values(self):
        intent = parse_payload(changed(good_quantity="2.125", loss_quantity="0.5"))
        self.assertEqual(intent.good_quantity, Decimal("2.125"))
        self.assertEqual(intent.total_quantity, Decimal("2.625"))
        self.assertEqual(intent.lot.production_date, dt.date(2026, 12, 7))
        self.assertEqual(
            intent.occurred_at,
            dt.datetime(2026, 12, 8, 9, 15, 0, 250000, tzinfo=dt.timezone.utc),
        )
        self.assertEqual(instant("2026-12-08T09:30:00.123456789Z").microsecond, 123456)
        self.assertEqual(
            instant("2026-12-08T04:30:00-05:00"),
            dt.datetime(2026, 12, 8, 9, 30, tzinfo=dt.timezone.utc),
        )

    def test_fraction_digits(self):
        for value, digits in (("12", 0), ("12.5", 1), ("0.001", 3), ("100", 0), ("1.000000001", 9)):
            with self.subTest(value=value):
                self.assertEqual(fraction_digits(Decimal(value)), digits)

    def test_remarks_line(self):
        intent = parse_payload(PAYLOAD)
        self.assertEqual(
            remarks_line("K-1", intent),
            "Neuradix Manufacturing output intent K-1; lot LOT 2026-12-08/A; "
            "occurred at 2026-12-08T09:15:00.250000+00:00 (UTC).",
        )
        untracked = parse_payload(changed(lot=None, occurred_at=None))
        self.assertEqual(
            remarks_line("K-2", untracked),
            "Neuradix Manufacturing output intent K-2; lot none; occurred at not given (UTC).",
        )


if __name__ == "__main__":
    unittest.main()
