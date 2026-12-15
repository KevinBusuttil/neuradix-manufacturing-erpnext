"""The two independent bounds of a material intent (Kevin's increment 2 decision 1, ADR-0012).

A command's canonical payload is at most 16 KiB of UTF-8 (``parse_command``) and a material
payload has at most 50 rows (the material parser); a version 2 output payload has at most 50
measured items and 50 consumption rows. Each bound holds on its own: 50 rows can exceed the byte
bound, and 51 rows can be far below it. Both refusals are ``InvalidCommand`` before any receipt
(the HTTP test in ``test_material_posting`` shows that no receipt is stored). Nothing is ever
truncated or split.
"""

import copy
import datetime as dt
import unittest
import uuid

from neuradix_manufacturing_erpnext.integration import canonical
from neuradix_manufacturing_erpnext.integration import constants as c
from neuradix_manufacturing_erpnext.integration.command_errors import InvalidCommand
from neuradix_manufacturing_erpnext.integration.command_request import parse_command
from neuradix_manufacturing_erpnext.integration.material_request import (
    parse_material_payload,
    parse_output_v2,
    remarks_line,
)
from neuradix_manufacturing_erpnext.integration.output_request import MAX_NAME_LENGTH

THREE_BYTE = "品"  # a CJK character: 3 bytes in UTF-8
TWO_BYTE = "é"  # e acute: 2 bytes


def size(payload):
    return len(canonical.canonical_json(payload).encode("utf-8"))


def command(command_type, payload_schema, payload):
    sent = {
        "schema": c.SCHEMA_COMMAND_REQUEST,
        "contract_version": c.CONTRACT_VERSION,
        "key": str(uuid.UUID(int=1)),
        "generation": 1,
        "site": "NXT-A1",
        "command_type": command_type,
        "payload_schema": payload_schema,
        "payload": payload,
        "origin": {
            member: str(uuid.UUID(int=index + 2))
            for index, member in enumerate(("command_id", "receipt_id", "correlation_id"))
        }
        | {"submitted_by": str(uuid.UUID(int=9))},
    }
    sent["payload_hash"] = canonical.command_hash(sent)[1]
    return sent


def rows(count):
    return [
        {"item_code": f"RM-{index:02d}", "quantity": "1.5", "uom": "Kg", "lot": None}
        for index in range(count)
    ]


def transfer(count):
    return {
        "order": "MFG-WO-2026-00001",
        "order_version": "wo1:" + "ab" * 32,
        "required_items_version": "ri1:" + "cd" * 32,
        "rows": rows(count),
        "occurred_at": None,
        "deadline": "2026-12-15T09:30:00Z",
        "source_location": "Plant A1 Stores - NXA",
    }


def output(measured, consumed):
    return {
        "order": "MFG-WO-2026-00001",
        "order_version": "wo1:" + "ab" * 32,
        "good_quantity": "12.5",
        "loss_quantity": "0",
        "uom": "Kg",
        "lot": None,
        "target_location": None,
        "material_policy": "explicit_rows",
        "required_items_version": "ri1:" + "cd" * 32,
        "measured_items": [f"RM-{index:02d}" for index in range(measured)],
        "consumption": rows(consumed),
        "occurred_at": None,
        "deadline": "2026-12-15T09:30:00Z",
    }


def fill_to(payload, codes, target):
    """Pad item codes (3-byte characters, then ASCII) until the payload is exactly ``target``
    bytes; every code stays within the 140-character name limit. ``codes`` yields
    ``(container, member)`` slots holding an item code."""
    current = size(payload)  # neither padding character is escaped, so each adds its bytes
    for container, member in codes(payload):
        while current + 3 <= target and len(container[member]) < MAX_NAME_LENGTH:
            container[member] += THREE_BYTE
            current += 3
        while current < target and len(container[member]) < MAX_NAME_LENGTH:
            container[member] += "x"
            current += 1
        if current == target:
            assert size(payload) == target
            return payload
    raise AssertionError("the payload cannot reach the target size")


def row_codes(payload):
    return [(row, "item_code") for row in payload["rows"]]


def output_codes(payload):
    measured = payload["measured_items"]
    return [(measured, index) for index in range(len(measured))] + [
        (row, "item_code") for row in payload["consumption"]
    ]


class PayloadByteBoundTests(unittest.TestCase):
    def assert_accepted(self, payload, parse, command_type, payload_schema):
        self.assertEqual(size(payload), c.MAX_PAYLOAD_BYTES)
        parsed = parse_command(command(command_type, payload_schema, payload))
        self.assertEqual(parsed.payload, payload)
        parse(payload)

    def assert_refused(self, payload, command_type, payload_schema):
        with self.assertRaises(InvalidCommand):
            parse_command(command(command_type, payload_schema, payload))

    def test_a_transfer_of_exactly_16_kib_is_accepted_and_one_byte_more_refused(self):
        schema = c.MATERIAL_PAYLOAD_SCHEMAS[c.TRANSFER_COMMAND_TYPE]
        exact = fill_to(transfer(50), row_codes, c.MAX_PAYLOAD_BYTES)
        self.assertTrue(any(THREE_BYTE in row["item_code"] for row in exact["rows"]))
        self.assert_accepted(
            exact,
            lambda p: parse_material_payload(c.TRANSFER_COMMAND_TYPE, p),
            c.TRANSFER_COMMAND_TYPE,
            schema,
        )
        # One ASCII character more somewhere short enough to take it.
        over = copy.deepcopy(exact)
        slot = next(row for row in over["rows"] if len(row["item_code"]) < MAX_NAME_LENGTH)
        slot["item_code"] += "x"
        self.assertEqual(size(over), c.MAX_PAYLOAD_BYTES + 1)
        self.assert_refused(over, c.TRANSFER_COMMAND_TYPE, schema)
        # The same number of characters, one of them two bytes: the bound counts bytes.
        wide = copy.deepcopy(exact)
        slot = next(row for row in wide["rows"] if row["item_code"].endswith("x"))
        slot["item_code"] = slot["item_code"][:-1] + TWO_BYTE
        self.assertEqual(len(canonical.canonical_json(wide)), len(canonical.canonical_json(exact)))
        self.assertEqual(size(wide), c.MAX_PAYLOAD_BYTES + 1)
        self.assert_refused(wide, c.TRANSFER_COMMAND_TYPE, schema)

    def test_each_material_type_shares_the_byte_bound(self):
        for command_type, extra in (
            (c.RETURN_COMMAND_TYPE, {"mode": "order_return", "target_location": "Returns"}),
            (c.CONSUMPTION_COMMAND_TYPE, {}),
        ):
            with self.subTest(command_type=command_type):
                payload = transfer(50)
                del payload["source_location"]
                payload.update(extra)
                exact = fill_to(payload, row_codes, c.MAX_PAYLOAD_BYTES)
                schema = c.MATERIAL_PAYLOAD_SCHEMAS[command_type]
                self.assert_accepted(
                    exact,
                    lambda p, t=command_type: parse_material_payload(t, p),
                    command_type,
                    schema,
                )
                slot = next(row for row in exact["rows"] if row["item_code"].endswith("x"))
                slot["item_code"] = slot["item_code"][:-1] + TWO_BYTE
                self.assertEqual(size(exact), c.MAX_PAYLOAD_BYTES + 1)
                self.assert_refused(exact, command_type, schema)

    def test_an_output_of_exactly_16_kib_is_accepted_and_one_byte_more_refused(self):
        exact = fill_to(output(50, 50), output_codes, c.MAX_PAYLOAD_BYTES)
        self.assert_accepted(
            exact, parse_output_v2, c.OUTPUT_COMMAND_TYPE, c.OUTPUT_PAYLOAD_SCHEMA_V2
        )
        exact["consumption"][-1]["quantity"] = "1.25"  # one byte more
        self.assertEqual(size(exact), c.MAX_PAYLOAD_BYTES + 1)
        self.assert_refused(exact, c.OUTPUT_COMMAND_TYPE, c.OUTPUT_PAYLOAD_SCHEMA_V2)

    def test_fifty_rows_over_the_byte_bound_are_refused_by_bytes_alone(self):
        payload = transfer(50)
        for row in payload["rows"]:
            row["item_code"] = THREE_BYTE * MAX_NAME_LENGTH
        self.assertGreater(size(payload), c.MAX_PAYLOAD_BYTES)
        parse_material_payload(c.TRANSFER_COMMAND_TYPE, payload)  # the row rules accept it
        self.assert_refused(
            payload,
            c.TRANSFER_COMMAND_TYPE,
            c.MATERIAL_PAYLOAD_SCHEMAS[c.TRANSFER_COMMAND_TYPE],
        )


class RowCountBoundTests(unittest.TestCase):
    def test_fifty_material_rows_are_accepted_and_fifty_one_refused_far_below_16_kib(self):
        for command_type in c.MATERIAL_PAYLOAD_SCHEMAS:
            with self.subTest(command_type=command_type):
                payload = transfer(c.MAX_MATERIAL_ROWS)
                if command_type != c.TRANSFER_COMMAND_TYPE:
                    del payload["source_location"]
                if command_type == c.RETURN_COMMAND_TYPE:
                    payload.update(mode="order_return", target_location="Returns")
                parse_material_payload(command_type, payload)
                payload["rows"] = rows(c.MAX_MATERIAL_ROWS + 1)
                self.assertLess(size(payload), c.MAX_PAYLOAD_BYTES // 2)
                # The command itself is accepted: only the material rule refuses it.
                parse_command(
                    command(command_type, c.MATERIAL_PAYLOAD_SCHEMAS[command_type], payload)
                )
                with self.assertRaises(InvalidCommand):
                    parse_material_payload(command_type, payload)
                payload["rows"] = []
                with self.assertRaises(InvalidCommand):
                    parse_material_payload(command_type, payload)

    def test_fifty_measured_items_and_consumption_rows_each(self):
        parse_output_v2(output(50, 50))
        parse_output_v2(output(50, 0))
        for measured, consumed in ((51, 50), (50, 51)):
            with self.subTest(measured=measured, consumed=consumed):
                payload = output(measured, consumed)
                self.assertLess(size(payload), c.MAX_PAYLOAD_BYTES)
                with self.assertRaises(InvalidCommand):
                    parse_output_v2(payload)


class RemarksTests(unittest.TestCase):
    def test_the_remarks_line_names_the_command_and_the_instant_in_utc(self):
        payload = transfer(1)
        payload["occurred_at"] = "2026-12-15T09:30:00.25+01:00"
        intent = parse_material_payload(c.TRANSFER_COMMAND_TYPE, payload)
        key = str(uuid.UUID(int=1))
        line = remarks_line(key, intent)
        self.assertEqual(
            line,
            f"{c.REMARKS_PREFIXES[c.TRANSFER_COMMAND_TYPE]} {key}; occurred at "
            "2026-12-15T08:30:00.250000+00:00 (UTC).",
        )
        # The stock read's pattern (stock_reads.REMARKS_KEY) finds the key after the prefix.
        self.assertTrue(line.startswith(f"{c.REMARKS_PREFIXES[c.TRANSFER_COMMAND_TYPE]} {key};"))
        payload = transfer(1)
        del payload["source_location"]
        payload.update(mode="expired_to_quarantine", target_location="Quarantine")
        intent = parse_material_payload(c.RETURN_COMMAND_TYPE, payload)
        self.assertEqual(
            remarks_line(key, intent),
            f"{c.REMARKS_PREFIXES[c.RETURN_COMMAND_TYPE]} {key}; mode expired_to_quarantine; "
            "occurred at not given (UTC).",
        )
        self.assertIsInstance(intent.deadline, dt.datetime)


if __name__ == "__main__":
    unittest.main()
