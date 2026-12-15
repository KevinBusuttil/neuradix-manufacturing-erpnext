"""Fast checks of exact decimals, ERP time labelling, cursors and parameter bounds."""

import datetime as dt
import unittest
from decimal import Decimal
from zoneinfo import ZoneInfo

from neuradix_manufacturing_erpnext.integration import serialization as ser

NEW_YORK = ZoneInfo("America/New_York")


class SignedDecimalTests(unittest.TestCase):
    def test_signed_balances(self):
        cases = {
            "0.000000000": "0",
            "-0.000000000": "0",
            "-12.500000000": "-12.5",
            "100.000000000": "100",
            "-0.000000001": "-0.000000001",
            Decimal("-3"): "-3",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(ser.signed_decimal(raw), expected)
        for bad in (None, True, -1.5, "1e3", "--1", "1234567890123", " 1", "NaN"):
            with self.subTest(bad=bad), self.assertRaises(ser.ContractValueError):
                ser.signed_decimal(bad)


class DecimalTests(unittest.TestCase):
    def test_canonical_exact_strings(self):
        cases = {
            "0.000000000": "0",
            "12.500000000": "12.5",
            "100.000000000": "100",
            "0.000000001": "0.000000001",
            "123456789012.123456789": "123456789012.123456789",
            Decimal("28.125000000"): "28.125",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(ser.exact_decimal(raw), expected)

    def test_inexact_or_unsupported_values_are_rejected(self):
        for raw in (
            12.5,
            None,
            True,
            "1e3",
            "NaN",
            "-1.000000000",
            "1234567890123",
            "1.0000000001",
            "",
        ):
            with self.subTest(raw=raw), self.assertRaises(ser.ContractValueError):
                ser.exact_decimal(raw)


class TimeTests(unittest.TestCase):
    def test_erp_timestamp_carries_zone_offset_and_microseconds(self):
        summer = dt.datetime(2026, 9, 28, 12, 0, 0)
        winter = dt.datetime(2026, 12, 1, 12, 0, 0, 5)
        self.assertEqual(ser.erp_timestamp(summer, NEW_YORK), "2026-09-28T12:00:00.000000-04:00")
        self.assertEqual(ser.erp_timestamp(winter, NEW_YORK), "2026-12-01T12:00:00.000005-05:00")
        self.assertIsNone(ser.erp_timestamp(None, NEW_YORK))

    def test_repeated_fall_back_hour_uses_first_occurrence(self):
        ambiguous = dt.datetime(2026, 11, 1, 1, 30)
        self.assertEqual(ser.erp_timestamp(ambiguous, NEW_YORK), "2026-11-01T01:30:00.000000-04:00")

    def test_since_requires_offset_and_converts_to_erp_wall_clock(self):
        self.assertEqual(
            ser.parse_since("2026-09-28T16:00:00Z", NEW_YORK), dt.datetime(2026, 9, 28, 12, 0)
        )
        self.assertEqual(
            ser.parse_since("2026-09-28T18:00:00.000001+02:00", NEW_YORK),
            dt.datetime(2026, 9, 28, 12, 0, 0, 1),
        )
        for bad in ("2026-09-28T12:00:00", "2026-09-28", "yesterday", 5, "x" * 65):
            with self.subTest(value=bad), self.assertRaises(ser.ContractValueError):
                ser.parse_since(bad, NEW_YORK)

    def test_dates_stay_dates(self):
        self.assertEqual(ser.erp_date(dt.date(2026, 9, 30)), "2026-09-30")
        with self.assertRaises(ser.ContractValueError):
            ser.erp_date(dt.datetime(2026, 9, 30, 1, 0))

    def test_version_is_exact_stored_value(self):
        self.assertEqual(
            ser.erp_version(dt.datetime(2026, 9, 28, 12, 0, 0, 7)), "2026-09-28 12:00:00.000007"
        )


class CursorAndPageTests(unittest.TestCase):
    def test_cursor_round_trip_is_bound_to_method_and_site(self):
        token = ser.encode_cursor("work_orders", "NXT-A1", "2026-09-28 12:00:00.000007", "WO-1")
        position, name = ser.decode_cursor(token, "work_orders", "NXT-A1")
        self.assertEqual(position, dt.datetime(2026, 9, 28, 12, 0, 0, 7))
        self.assertEqual(name, "WO-1")
        for kind, site in (("work_order_deletions", "NXT-A1"), ("work_orders", "NXT-B1")):
            with self.subTest(kind=kind, site=site), self.assertRaises(ser.ContractValueError):
                ser.decode_cursor(token, kind, site)

    def test_malformed_cursors_are_rejected(self):
        for token in ("", "!!!", "e30", "a" * 1025, None, 7):
            with self.subTest(token=token), self.assertRaises(ser.ContractValueError):
                ser.decode_cursor(token, "work_orders", "NXT-A1")

    def test_scoped_cursor_is_bound_to_method_site_and_record(self):
        token = ser.encode_scoped_cursor(
            "stock_entries", "NXT-A1", "WO-1", "STE-9", "2026-09-28 12:00:00.000007"
        )
        position, name = ser.decode_scoped_cursor(token, "stock_entries", "NXT-A1", "WO-1", True)
        self.assertEqual(position, dt.datetime(2026, 9, 28, 12, 0, 0, 7))
        self.assertEqual(name, "STE-9")
        for kind, site, record, positioned in (
            ("wip_stock", "NXT-A1", "WO-1", True),
            ("stock_entries", "NXT-B1", "WO-1", True),
            ("stock_entries", "NXT-A1", "WO-2", True),
            ("stock_entries", "NXT-A1", "WO-1", False),
        ):
            with self.subTest(kind=kind, site=site, record=record, positioned=positioned):
                with self.assertRaises(ser.ContractValueError):
                    ser.decode_scoped_cursor(token, kind, site, record, positioned)
        # A name keyset carries no position, and a cursor of another shape is refused.
        by_name = ser.encode_scoped_cursor("wip_stock", "NXT-A1", "WIP - A", "NX-RM-1")
        self.assertEqual(
            ser.decode_scoped_cursor(by_name, "wip_stock", "NXT-A1", "WIP - A", False),
            (None, "NX-RM-1"),
        )
        with self.assertRaises(ser.ContractValueError):
            ser.decode_scoped_cursor(by_name, "wip_stock", "NXT-A1", "WIP - A", True)
        plain = ser.encode_cursor("wip_stock", "NXT-A1", "2026-09-28 12:00:00.000007", "X")
        with self.assertRaises(ser.ContractValueError):
            ser.decode_scoped_cursor(plain, "wip_stock", "NXT-A1", "WIP - A", True)
        with self.assertRaises(ser.ContractValueError):
            ser.decode_cursor(token, "stock_entries", "NXT-A1")

    def test_cursors_with_the_longest_names_of_any_script_fit_the_bound(self):
        site = "S" * 64
        position = "2026-09-28 12:00:00.000007"
        # One to four UTF-8 bytes per character, and characters JSON escapes.
        for char in ("A", "\u00e9", "\u54c1", "\U0001d538", '"', "\\"):
            name = char * ser.MAX_NAME_LENGTH
            with self.subTest(char=char):
                for kind in ("work_order_deletions", "work_orders"):
                    token = ser.encode_cursor(kind, site, position, name)
                    self.assertLessEqual(len(token), ser.MAX_CURSOR_LENGTH)
                    self.assertEqual(ser.decode_cursor(token, kind, site)[1], name)
                for kind, positioned in (("stock_entries", True), ("wip_stock", False)):
                    token = ser.encode_scoped_cursor(
                        kind, site, name, name, position if positioned else None
                    )
                    self.assertLessEqual(len(token), ser.MAX_CURSOR_LENGTH)
                    self.assertEqual(
                        ser.decode_scoped_cursor(token, kind, site, name, positioned)[1], name
                    )
                    with self.assertRaises(ser.ContractValueError):
                        ser.decode_scoped_cursor(token, kind, site, name[:-1], positioned)

    def test_page_size_bounds(self):
        self.assertEqual(ser.page_size(None), 50)
        self.assertEqual(ser.page_size("200"), 200)
        self.assertEqual(ser.page_size(1), 1)
        for bad in (0, 201, "0", "-1", "1.5", "abc", True, 2.0, "٣"):
            with self.subTest(value=bad), self.assertRaises(ser.ContractValueError):
                ser.page_size(bad)


class StatusTests(unittest.TestCase):
    def test_settings_are_exact_decimals_and_known_values(self):
        for stored, reported in (
            (None, "0"),
            ("", "0"),
            ("0", "0"),
            ("10.0", "10"),
            ("2.50", "2.5"),
            (" 7 ", "7"),
            ("1e-05", "0.00001"),
            # Frappe stores a script's 100/3 as given; the report keeps 9 digits, never rounding up.
            ("33.333333333333336", "33.333333333"),
            ("66.6666666666666666", "66.666666666"),
            ("0.0000000001", "0"),
            ("999999999999.9999999999", "999999999999.999999999"),
        ):
            with self.subTest(stored=stored):
                self.assertEqual(ser.allowance_decimal(stored), reported)
        # Values the contract cannot express are reported as unknown, never as an error.
        for unexpressed in ("-1", "-0.5", "abc", "NaN", "Infinity", "1e12", "1000000000000"):
            with self.subTest(stored=unexpressed):
                self.assertIsNone(ser.allowance_decimal(unexpressed))
        for bad in (12.5, True):
            with self.subTest(value=bad), self.assertRaises(ser.ContractValueError):
                ser.allowance_decimal(bad)
        self.assertEqual(ser.precision(3), 3)
        for bad in (-1, 10, "3", True, 3.0):
            with self.subTest(precision=bad), self.assertRaises(ser.ContractValueError):
                ser.precision(bad)
        self.assertEqual(ser.backflush_basis("BOM"), "bom")
        self.assertEqual(ser.backflush_basis(""), "bom")
        self.assertEqual(ser.backflush_basis(None), "bom")
        self.assertEqual(
            ser.backflush_basis("Material Transferred for Manufacture"), "material_transferred"
        )
        self.assertEqual(ser.backflush_basis("Material Transferred for Subcontract"), "unknown")

    def test_status_mapping_keeps_unknown_values_explicit(self):
        self.assertEqual(ser.work_order_status("In Process"), "in_process")
        self.assertEqual(ser.work_order_status("Something New"), "unknown")
        self.assertEqual(ser.operation_status("Work in Progress"), "work_in_progress")
        self.assertEqual(ser.lifecycle(2), "cancelled")
        with self.assertRaises(ser.ContractValueError):
            ser.lifecycle(0)


class AuthAllowlistTests(unittest.TestCase):
    def test_only_plain_gets_to_the_read_methods_are_allowed(self):
        from neuradix_manufacturing_erpnext.integration.routes import is_allowed_request

        ok = "/api/method/neuradix_manufacturing_erpnext.api.v1.work_orders"
        self.assertTrue(is_allowed_request("GET", ok, {}))
        self.assertTrue(is_allowed_request("GET", ok.replace("/api/", "/api/v1/"), {}))
        refused = [
            ("POST", ok, {}),
            ("HEAD", ok, {}),
            ("GET", ok, {"cmd": "frappe.client.get_list"}),
            ("GET", ok + "/", {}),
            ("GET", "/api/v2/method/neuradix_manufacturing_erpnext.api.v1.work_orders", {}),
            ("GET", "/api/resource/Work Order", {}),
            ("GET", "/api/method/frappe.client.validate_link", {}),
            ("GET", "/api/method/neuradix_manufacturing_erpnext.api.v1.describe", {}),
        ]
        for method, path, form in refused:
            with self.subTest(method=method, path=path, form=form):
                self.assertFalse(is_allowed_request(method, path, form))
                self.assertFalse(is_allowed_request(method, path, form, operator=True))

    def test_command_methods_need_the_operator_role_and_their_http_method(self):
        from neuradix_manufacturing_erpnext.integration.routes import is_allowed_request

        base = "/api/method/neuradix_manufacturing_erpnext.api.v1."
        allowed = {"submit_command": "POST", "fence_command": "POST", "command_outcome": "GET"}
        for method, http in allowed.items():
            for prefix in (base, base.replace("/api/", "/api/v1/")):
                path = prefix + method
                with self.subTest(path=path):
                    self.assertTrue(is_allowed_request(http, path, {}, operator=True))
                    self.assertFalse(is_allowed_request(http, path, {}))
                    other = "GET" if http == "POST" else "POST"
                    self.assertFalse(is_allowed_request(other, path, {}, operator=True))
                    self.assertFalse(
                        is_allowed_request(http, path, {"cmd": "frappe.client.get"}, operator=True)
                    )
        self.assertFalse(
            is_allowed_request(
                "POST",
                "/api/v2/method/neuradix_manufacturing_erpnext.api.v1.submit_command",
                {},
                operator=True,
            )
        )
        # Operators keep the read methods (GET only).
        self.assertTrue(is_allowed_request("GET", base + "work_orders", {}, operator=True))
        self.assertFalse(is_allowed_request("POST", base + "work_orders", {}, operator=True))


if __name__ == "__main__":
    unittest.main()
