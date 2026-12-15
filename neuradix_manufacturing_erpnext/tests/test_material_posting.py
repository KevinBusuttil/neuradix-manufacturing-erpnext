"""Real HTTP tests of the material operations and output payload version 2 (ADR-0012 increment 2)
on ERPNext v16.61.0.

Every request runs in its own thread through Frappe's WSGI application with API-key
authentication, as ``test_commands_http`` describes. The test site enables the test-only
configuration (``allow_tests``, ``neuradix_enable_output_posting`` and
``neuradix_enable_material_posting``). Orders, lots and stock are committed because the request
threads cannot see uncommitted rows; every order, key and lot code is fresh. Untracked material
accumulates in the site's shared WIP warehouse across tests and runs, so assertions on WIP stock
use fresh lots or differences, never totals.

The scenarios are synthetic: a finished item whose BOM takes 2 Kg of an untracked powder and 1 Kg
of a batch- and expiry-tracked powder per unit, valued at 10 a Kg (FIFO).

Set ``NEURADIX_CONTRACT_CAPTURE_DIR`` to also write the observed responses.
"""

import contextlib
import copy
import json
import os
import threading
import time
import uuid
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.utils import add_days, flt, nowdate

from neuradix_manufacturing_erpnext.integration import fingerprint as fp
from neuradix_manufacturing_erpnext.integration import material_posting, output_posting, work_orders
from neuradix_manufacturing_erpnext.integration import required_items as ri
from neuradix_manufacturing_erpnext.integration.command_errors import CommandRejected
from neuradix_manufacturing_erpnext.integration.constants import (
    CONSUMPTION_COMMAND_TYPE,
    CONTRACT_VERSION,
    MATERIAL_PAYLOAD_SCHEMAS,
    OUTPUT_COMMAND_TYPE,
    OUTPUT_PAYLOAD_SCHEMA,
    OUTPUT_PAYLOAD_SCHEMA_V2,
    RECEIPT_DOCTYPE,
    RETURN_COMMAND_TYPE,
    SCHEMA_CAPABILITIES,
    SCHEMA_COMMAND_OUTCOME,
    SCHEMA_COMMAND_REQUEST,
    SCHEMA_FENCE_RESULT,
    SCHEMA_STOCK_ENTRY_PAGE,
    SITE_DOCTYPE,
    TRANSFER_COMMAND_TYPE,
)
from neuradix_manufacturing_erpnext.tests import fixtures as fx
from neuradix_manufacturing_erpnext.tests import test_output_posting as top
from neuradix_manufacturing_erpnext.tests.base import RealSiteTestCase
from neuradix_manufacturing_erpnext.tests.test_commands_http import new_key, rehash, with_generation

USERS = (fx.USER_POST_A1, fx.USER_POST_B1, fx.USER_OP_A1, fx.USER_A1)
STORES = fx.site_warehouse(fx.SITE_A1, fx.STORES)
WIP = fx.site_warehouse(fx.SITE_A1, fx.WIP)
FG = fx.site_warehouse(fx.SITE_A1, fx.FG)
RETURNS = fx.site_warehouse(fx.SITE_A1, fx.RETURNS)
QUARANTINE = fx.site_warehouse(fx.SITE_A1, fx.QUARANTINE)
BASES = ("BOM", "Material Transferred for Manufacture")
OCCURRED = "2026-12-15T09:30:00.123456+01:00"


def command(command_type, payload, payload_schema=None, key=None, site=fx.SITE_A1, generation=1):
    return rehash(
        {
            "schema": SCHEMA_COMMAND_REQUEST,
            "contract_version": CONTRACT_VERSION,
            "key": key or new_key(),
            "generation": generation,
            "site": site,
            "command_type": command_type,
            "payload_schema": payload_schema or MATERIAL_PAYLOAD_SCHEMAS[command_type],
            "payload": payload,
            "origin": {
                "command_id": new_key(),
                "receipt_id": new_key(),
                "correlation_id": new_key(),
                "submitted_by": new_key(),
            },
        }
    )


def row(item_code, quantity, lot=None, uom=fx.UOM):
    return {"item_code": item_code, "quantity": quantity, "uom": uom, "lot": lot}


def versions(order_name):
    """The order's wo1 fingerprint and ri1 required-items version, as the detail read gives."""
    frappe.db.rollback()
    order = output_posting._order(order_name)
    return fp.of_row(order), ri.of_rows(work_orders._required_item_rows(order_name))


class TestMaterialPosting(RealSiteTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        fx.ensure_material_posting_fixtures()
        cls.site_name = frappe.local.site
        cls.tokens = {user: fx.issue_api_keys(user) for user in USERS}
        cls.captured = {}

    @classmethod
    def tearDownClass(cls):
        target = os.environ.get("NEURADIX_CONTRACT_CAPTURE_DIR")
        if target and cls.captured:
            path = Path(target)
            path.mkdir(parents=True, exist_ok=True)
            for name, body in cls.captured.items():
                (path / f"{name}.json").write_text(
                    json.dumps(body, indent=2, sort_keys=True) + "\n"
                )
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        frappe.db.rollback()
        # Every scenario starts from the site's own settings, restored after it.
        self.committed_setting("Manufacturing Settings", "backflush_raw_materials_based_on", "BOM")
        self.committed_setting("Manufacturing Settings", "transfer_extra_materials_percentage", 0)

    # Requests, settings and assertions shared with the output tests.
    start = top.TestOutputPosting.start
    call = top.TestOutputPosting.call
    start_post = top.TestOutputPosting.start_post
    post = top.TestOutputPosting.post
    capture = top.TestOutputPosting.capture
    committed_setting = top.TestOutputPosting.committed_setting
    _restore_single = top.TestOutputPosting._restore_single
    _restore_value = top.TestOutputPosting._restore_value
    committed = top.TestOutputPosting.committed
    rejected = top.TestOutputPosting.rejected
    error = top.TestOutputPosting.error

    # Fixtures ---------------------------------------------------------------------------------
    #
    # Each fixture that writes first ends the test connection's transaction: its REPEATABLE READ
    # snapshot may predate a request's commit, and with innodb_snapshot_isolation (MariaDB 11.6
    # and later by default) updating a row changed since then fails with error 1020. Committing
    # keeps a scenario's own pending writes (a warehouse it just ensured).

    def fresh(self):
        frappe.db.commit()

    def order(self, qty="10", item=fx.MATERIAL_FG_ITEM, **extra):
        self.fresh()
        name = fx.make_work_order(fx.SITE_A1, qty=qty, item=item, **extra).name
        frappe.db.commit()
        return name

    def lot(self, qty="100", warehouse=STORES, item=fx.RM_LOT_ITEM, expiry_date=None):
        code = f"NXR-{uuid.uuid4().hex[:10].upper()}"
        self.fresh()
        fx.receive_lot(fx.ALPHA, item, qty, code, warehouse=warehouse, expiry_date=expiry_date)
        frappe.db.commit()
        return code

    def expire(self, code):
        self.fresh()
        frappe.db.set_value("Batch", code, "expiry_date", add_days(nowdate(), -1))
        frappe.db.commit()

    def material(self, command_type, order_name, rows, site=fx.SITE_A1, **members):
        order_version, items_version = versions(order_name)
        payload = {
            "order": order_name,
            "order_version": order_version,
            "required_items_version": items_version,
            "rows": rows,
            "occurred_at": OCCURRED,
            "deadline": top.deadline(),
        }
        if command_type == TRANSFER_COMMAND_TYPE:
            payload["source_location"] = STORES
        elif command_type == RETURN_COMMAND_TYPE:
            payload.update(mode="order_return", target_location=RETURNS)
        payload.update(members)
        return command(command_type, payload, site=site)

    def transfer(self, order_name, rows, **members):
        return self.material(TRANSFER_COMMAND_TYPE, order_name, rows, **members)

    def give_back(self, order_name, rows, **members):
        return self.material(RETURN_COMMAND_TYPE, order_name, rows, **members)

    def consume(self, order_name, rows, **members):
        return self.material(CONSUMPTION_COMMAND_TYPE, order_name, rows, **members)

    def output(
        self,
        order_name,
        good,
        consumption=(),
        loss="0",
        measured=(fx.RM_LOT_ITEM,),
        policy="explicit_rows",
        **members,
    ):
        order_version, items_version = versions(order_name)
        explicit = policy == "explicit_rows"
        payload = {
            "order": order_name,
            "order_version": order_version,
            "good_quantity": good,
            "loss_quantity": loss,
            "uom": fx.UOM,
            "lot": None,
            "target_location": None,
            "material_policy": policy,
            "required_items_version": items_version if explicit else None,
            "measured_items": list(measured) if explicit else [],
            "consumption": list(consumption),
            "occurred_at": OCCURRED,
            "deadline": top.deadline(),
        }
        payload.update(members)
        return command(OUTPUT_COMMAND_TYPE, payload, payload_schema=OUTPUT_PAYLOAD_SCHEMA_V2)

    def posted(self, command_, user=fx.USER_POST_A1):
        """Post a command that must commit; returns its result."""
        return self.committed(self.post(command_, user))["result"]

    def stocked_order(self, qty="10", rm="20", lot_qty="10", **extra):
        """An order with its untracked component and one fresh lot transferred into the WIP."""
        order_name = self.order(qty=qty, **extra)
        code = self.lot()
        self.posted(
            self.transfer(order_name, [row(fx.RM_ITEM, rm), row(fx.RM_LOT_ITEM, lot_qty, code)])
        )
        return order_name, code

    def cancel(self, entry_name):
        frappe.db.rollback()
        frappe.get_doc("Stock Entry", entry_name).cancel()
        frappe.db.commit()

    # ERP reads --------------------------------------------------------------------------------

    def entry(self, name):
        frappe.db.rollback()
        return frappe.get_doc("Stock Entry", name)

    def entries(self, order_name):
        frappe.db.rollback()
        return frappe.get_all(
            "Stock Entry",
            filters={"work_order": order_name},
            fields=["name", "purpose", "docstatus", "is_return"],
            order_by="creation asc",
        )

    def balance(self, warehouse, code=None, item=fx.RM_LOT_ITEM):
        frappe.db.rollback()
        return material_posting.balance(item, warehouse, code)

    def counters(self, order_name):
        """``{item: (transferred, consumed, returned)}`` of the order's required items."""
        frappe.db.rollback()
        totals = {}
        for item in frappe.get_all(
            "Work Order Item",
            filters={"parent": order_name, "parenttype": "Work Order"},
            fields=["item_code", "transferred_qty", "consumed_qty", "returned_qty"],
        ):
            current = totals.get(item.item_code, (0, 0, 0))
            totals[item.item_code] = tuple(
                round(a + flt(b), 6)
                for a, b in zip(
                    current,
                    (item.transferred_qty, item.consumed_qty, item.returned_qty),
                    strict=True,
                )
            )
        return totals

    def ledger(self, entry_name):
        """``{(item, warehouse, batch): (qty, value)}`` of an entry's live stock ledger rows."""
        frappe.db.rollback()
        rows = frappe.db.sql(
            """
            select ledger.item_code, ledger.warehouse, ledger.actual_qty,
                ledger.stock_value_difference, ledger.serial_and_batch_bundle, ledger.batch_no
            from `tabStock Ledger Entry` ledger
            where ledger.voucher_type = 'Stock Entry' and ledger.voucher_no = %(name)s
                and ledger.is_cancelled = 0
            """,
            {"name": entry_name},
            as_dict=True,
        )
        moved = {}
        for entry in rows:
            batch = entry.batch_no or None
            if entry.serial_and_batch_bundle:
                batches = frappe.get_all(
                    "Serial and Batch Entry",
                    filters={"parent": entry.serial_and_batch_bundle},
                    pluck="batch_no",
                )
                batch = batches[0] if len(set(batches)) == 1 else tuple(sorted(set(batches)))
            key = (entry.item_code, entry.warehouse, batch)
            qty, value = moved.get(key, (0.0, 0.0))
            moved[key] = (
                round(qty + flt(entry.actual_qty), 6),
                round(value + flt(entry.stock_value_difference), 6),
            )
        return moved

    def gl(self, entry_name):
        frappe.db.rollback()
        sums = {}
        for line in frappe.get_all(
            "GL Entry",
            filters={"voucher_type": "Stock Entry", "voucher_no": entry_name, "is_cancelled": 0},
            fields=["account", "debit", "credit"],
        ):
            sums[line.account] = round(sums.get(line.account, 0) + line.debit - line.credit, 6)
        return {account: value for account, value in sums.items() if value}

    def order_state(self, order_name):
        frappe.db.rollback()
        return frappe.db.get_value(
            "Work Order",
            order_name,
            ["status", "produced_qty", "material_transferred_for_manufacturing"],
            as_dict=True,
        )

    # Transfers --------------------------------------------------------------------------------

    def test_a_transfer_posts_explicit_rows_and_lots_into_the_orders_wip(self):
        order_name = self.order(qty="10")
        code = self.lot("30")
        before = self.balance(STORES, code), self.balance(WIP, code)
        transfer = self.transfer(
            order_name, [row(fx.RM_LOT_ITEM, "6", code), row(fx.RM_ITEM, "9.5")]
        )
        answer = self.post(transfer)
        receipt = self.committed(answer)
        self.capture("command_result_transfer_committed", answer)
        result = receipt["result"]
        self.assertEqual((result["source_warehouse"], result["target_warehouse"]), (STORES, WIP))
        self.assertEqual(
            receipt["native_refs"], [{"doctype": "Stock Entry", "name": result["stock_entry"]}]
        )
        entry = self.entry(result["stock_entry"])
        self.assertEqual(
            (entry.docstatus, entry.purpose, entry.work_order, entry.owner, entry.is_return),
            (1, "Material Transfer for Manufacture", order_name, fx.USER_POST_A1, 0),
        )
        self.assertEqual(entry.fg_completed_qty, 0)
        self.assertTrue(
            entry.remarks.startswith(f"Neuradix Manufacturing material transfer {transfer['key']};")
        )
        self.assertIn("2026-12-15T08:30:00.123456+00:00", entry.remarks)
        # Rows in item and lot order, exactly as sent.
        self.assertEqual(
            [(r.item_code, r.transfer_qty, r.s_warehouse, r.t_warehouse) for r in entry.items],
            [(fx.RM_ITEM, 9.5, STORES, WIP), (fx.RM_LOT_ITEM, 6, STORES, WIP)],
        )
        self.assertEqual(
            self.ledger(entry.name),
            {
                (fx.RM_ITEM, STORES, None): (-9.5, -95.0),
                (fx.RM_ITEM, WIP, None): (9.5, 95.0),
                (fx.RM_LOT_ITEM, STORES, code): (-6.0, -60.0),
                (fx.RM_LOT_ITEM, WIP, code): (6.0, 60.0),
            },
        )
        self.assertEqual(
            (self.balance(STORES, code), self.balance(WIP, code)),
            (before[0] - 6, before[1] + 6),
        )
        # A transfer moves value between warehouses of one stock account: no net GL effect.
        self.assertEqual(self.gl(entry.name), {})
        counters = self.counters(order_name)
        self.assertEqual((counters[fx.RM_ITEM][0], counters[fx.RM_LOT_ITEM][0]), (9.5, 6.0))
        # Replayed, never posted twice; the per-order read lists it with its receipt.
        self.assertEqual(self.committed(self.post(transfer), replayed=True)["result"], result)
        self.assertEqual(len(self.entries(order_name)), 1)
        page = self.call("stock_entries", params={"site": fx.SITE_A1, "order": order_name})
        self.assertEqual(page.status, 200, page.body)
        self.assert_contract(page.message, SCHEMA_STOCK_ENTRY_PAGE)
        (listed,) = page.message["items"]
        self.assertEqual(
            (listed["kind"], listed["receipt"]),
            ("transfer_to_wip", {"key": transfer["key"], "command_type": TRANSFER_COMMAND_TYPE}),
        )

    def test_the_transfer_requirement_holds_under_both_backflush_bases(self):
        for basis in BASES:
            with self.subTest(basis=basis):
                self.committed_setting(
                    "Manufacturing Settings", "backflush_raw_materials_based_on", basis
                )
                self.committed_setting(
                    "Manufacturing Settings", "transfer_extra_materials_percentage", 10
                )
                order_name = self.order(qty="10")  # 20 Kg required, 22 Kg transferable
                self.posted(self.transfer(order_name, [row(fx.RM_ITEM, "21")]))
                self.rejected(
                    self.post(self.transfer(order_name, [row(fx.RM_ITEM, "1.5")])),
                    "transfer_above_requirement",
                )
                self.posted(self.transfer(order_name, [row(fx.RM_ITEM, "1")]))
                self.rejected(
                    self.post(self.transfer(order_name, [row(fx.RM_ITEM, "0.001")])),
                    "transfer_above_requirement",
                )
                self.assertEqual(self.counters(order_name)[fx.RM_ITEM][0], 22.0)

    # Output version 2 -------------------------------------------------------------------------

    def test_measured_rows_and_bom_shares_post_under_both_backflush_bases(self):
        """Overuse, then underuse, of the measured lot across a complete order; the surplus returns.

        The untracked component posts its BOM share (2 Kg a unit); the lot posts what was
        measured. The finished good's value follows the rows posted, and nothing is deducted twice.
        """
        for basis in BASES:
            with self.subTest(basis=basis):
                self.committed_setting(
                    "Manufacturing Settings", "backflush_raw_materials_based_on", basis
                )
                order_name, code = self.stocked_order(qty="10", rm="20", lot_qty="10")
                wip_lot = self.balance(WIP, code)
                first = self.posted(
                    self.output(order_name, "4", [row(fx.RM_LOT_ITEM, "4.5", code)])
                )
                entry = self.entry(first["stock_entry"])
                raw = sorted(
                    (r.item_code, r.transfer_qty, r.s_warehouse)
                    for r in entry.items
                    if not r.is_finished_item
                )
                self.assertEqual(raw, [(fx.RM_ITEM, 8.0, WIP), (fx.RM_LOT_ITEM, 4.5, WIP)])
                ledger = self.ledger(entry.name)
                self.assertEqual(ledger[(fx.RM_LOT_ITEM, WIP, code)], (-4.5, -45.0))
                self.assertEqual(ledger[(fx.RM_ITEM, WIP, None)], (-8.0, -80.0))
                # 4 units valued at the measured inputs: (45 + 80) / 4 = 31.25 a unit.
                self.assertEqual(ledger[(fx.MATERIAL_FG_ITEM, FG, None)], (4.0, 125.0))
                self.assertEqual(self.balance(WIP, code), wip_lot - Decimal("4.5"))

                second = self.posted(
                    self.output(order_name, "6", [row(fx.RM_LOT_ITEM, "5.3", code)])
                )
                ledger = self.ledger(second["stock_entry"])
                self.assertEqual(ledger[(fx.RM_LOT_ITEM, WIP, code)], (-5.3, -53.0))
                self.assertEqual(ledger[(fx.RM_ITEM, WIP, None)], (-12.0, -120.0))
                self.assertEqual(ledger[(fx.MATERIAL_FG_ITEM, FG, None)], (6.0, 173.0))
                state = self.order_state(order_name)
                self.assertEqual((state.status, state.produced_qty), ("Completed", 10))
                # 9.8 of the lot's 10 consumed over the order: 0.2 is left and returns.
                self.assertEqual(self.balance(WIP, code), wip_lot - Decimal("9.8"))
                counters = self.counters(order_name)
                self.assertEqual(counters[fx.RM_LOT_ITEM][:2], (10.0, 9.8))
                self.assertEqual(counters[fx.RM_ITEM][:2], (20.0, 20.0))
                back = self.posted(self.give_back(order_name, [row(fx.RM_LOT_ITEM, "0.2", code)]))
                self.assertEqual(
                    self.ledger(back["stock_entry"]),
                    {
                        (fx.RM_LOT_ITEM, WIP, code): (-0.2, -2.0),
                        (fx.RM_LOT_ITEM, RETURNS, code): (0.2, 2.0),
                    },
                )
                self.assertEqual(self.balance(WIP, code), wip_lot - 10)
                # Each measured kilogram left the WIP once: by the rows above, nowhere else.
                self.assertEqual(
                    sorted(
                        (e.purpose, e.is_return)
                        for e in self.entries(order_name)
                        if e.docstatus == 1
                    ),
                    [
                        ("Manufacture", 0),
                        ("Manufacture", 0),
                        ("Material Transfer for Manufacture", 0),
                        ("Material Transfer for Manufacture", 1),
                    ],
                )

    # Returns, quarantine and late consumption --------------------------------------------------

    def surplus_allowed(self):
        """Half as much again may be transferred, so material can be left over."""
        self.committed_setting("Manufacturing Settings", "transfer_extra_materials_percentage", 50)

    def test_the_order_return_waits_for_completion_and_is_bounded_by_the_order(self):
        self.surplus_allowed()
        order_name, code = self.stocked_order(qty="2", rm="5", lot_qty="3")
        self.rejected(
            self.post(self.give_back(order_name, [row(fx.RM_ITEM, "1")])), "order_not_completed"
        )
        self.posted(self.output(order_name, "2", [row(fx.RM_LOT_ITEM, "2.2", code)]))
        # The shared WIP holds plenty of the untracked powder, but this order has only 1 Kg left.
        self.rejected(
            self.post(self.give_back(order_name, [row(fx.RM_ITEM, "1.5")])), "lot_short_in_wip"
        )
        self.rejected(
            self.post(
                self.give_back(order_name, [row(fx.RM_ITEM, "1")], target_location=QUARANTINE)
            ),
            "location_mismatch",
        )
        answer = self.post(
            self.give_back(order_name, [row(fx.RM_ITEM, "1"), row(fx.RM_LOT_ITEM, "0.8", code)])
        )
        result = self.committed(answer)["result"]
        self.capture("command_result_return_committed", answer)
        self.assertEqual(
            (result["mode"], result["source_warehouse"], result["target_warehouse"]),
            ("order_return", WIP, RETURNS),
        )
        entry = self.entry(result["stock_entry"])
        self.assertEqual(
            (entry.purpose, entry.is_return, entry.work_order),
            ("Material Transfer for Manufacture", 1, order_name),
        )
        counters = self.counters(order_name)
        self.assertEqual((counters[fx.RM_ITEM][2], counters[fx.RM_LOT_ITEM][2]), (1.0, 0.8))
        page = self.call("stock_entries", params={"site": fx.SITE_A1, "order": order_name})
        kinds = {item["stock_entry"]: item["kind"] for item in page.message["items"]}
        self.assertEqual(kinds[entry.name], "return_from_wip")

    def test_expired_lots_move_to_quarantine_after_the_order_closes(self):
        order_name, code = self.stocked_order(qty="10", rm="20", lot_qty="6")
        fresh = self.lot("5")
        self.posted(self.transfer(order_name, [row(fx.RM_LOT_ITEM, "2", fresh)]))
        self.expire(code)
        quarantine = {"mode": "expired_to_quarantine", "target_location": QUARANTINE}
        self.rejected(
            self.post(self.give_back(order_name, [row(fx.RM_LOT_ITEM, "6", code)], **quarantine)),
            "order_not_completed",
        )
        fx.close(order_name)
        frappe.db.commit()
        # The order return refuses an expired lot; quarantine refuses anything but one.
        self.rejected(
            self.post(self.give_back(order_name, [row(fx.RM_LOT_ITEM, "6", code)])), "lot_expired"
        )
        for label, rows in (
            ("unexpired lot", [row(fx.RM_LOT_ITEM, "2", fresh)]),
            ("untracked item", [row(fx.RM_ITEM, "1")]),
            ("one of two", [row(fx.RM_LOT_ITEM, "6", code), row(fx.RM_LOT_ITEM, "2", fresh)]),
        ):
            with self.subTest(label):
                self.rejected(
                    self.post(self.give_back(order_name, rows, **quarantine)), "lot_not_expired"
                )
        self.rejected(
            self.post(
                self.give_back(
                    order_name,
                    [row(fx.RM_LOT_ITEM, "6", code)],
                    mode="expired_to_quarantine",
                    target_location=RETURNS,
                )
            ),
            "location_mismatch",
        )
        answer = self.post(
            self.give_back(order_name, [row(fx.RM_LOT_ITEM, "6", code)], **quarantine)
        )
        result = self.committed(answer)["result"]
        self.capture("command_result_quarantine_committed", answer)
        self.assertEqual(
            (result["mode"], result["target_warehouse"]), ("expired_to_quarantine", QUARANTINE)
        )
        entry = self.entry(result["stock_entry"])
        self.assertEqual(
            (entry.purpose, entry.is_return, entry.work_order),
            ("Material Transfer", 0, order_name),
        )
        self.assertEqual(self.balance(QUARANTINE, code), 6)
        self.assertEqual(self.balance(WIP, code), 0)
        # The unexpired lot still returns the ordinary way.
        self.posted(self.give_back(order_name, [row(fx.RM_LOT_ITEM, "2", fresh)]))
        page = self.call("stock_entries", params={"site": fx.SITE_A1, "order": order_name})
        kinds = {item["stock_entry"]: item for item in page.message["items"]}
        self.assertEqual(kinds[entry.name]["kind"], "transfer")
        self.assertEqual(kinds[entry.name]["receipt"]["command_type"], RETURN_COMMAND_TYPE)

    def test_late_consumption_after_the_last_output_is_expensed_not_capitalised(self):
        self.surplus_allowed()
        order_name, code = self.stocked_order(qty="2", rm="4", lot_qty="3")
        self.posted(self.output(order_name, "2", [row(fx.RM_LOT_ITEM, "2", code)]))
        frappe.db.rollback()
        fg_before = frappe.db.get_value(
            "Bin", {"item_code": fx.MATERIAL_FG_ITEM, "warehouse": FG}, "stock_value"
        )
        answer = self.post(self.consume(order_name, [row(fx.RM_LOT_ITEM, "0.4", code)]))
        result = self.committed(answer)["result"]
        self.capture("command_result_consumption_committed", answer)
        self.assertEqual(result["source_warehouse"], WIP)
        entry = self.entry(result["stock_entry"])
        self.assertEqual(
            (entry.purpose, entry.fg_completed_qty, entry.work_order),
            ("Material Consumption for Manufacture", 1, order_name),
        )
        self.assertEqual(
            [(r.item_code, r.transfer_qty, r.s_warehouse, r.t_warehouse) for r in entry.items],
            [(fx.RM_LOT_ITEM, 0.4, WIP, None)],
        )
        self.assertEqual(self.ledger(entry.name), {(fx.RM_LOT_ITEM, WIP, code): (-0.4, -4.0)})
        # The cost leaves stock for the stock adjustment account: the finished goods keep their
        # value, and the order's produced quantity is unchanged by the For Quantity of 1.
        self.assertEqual(
            self.gl(entry.name), {"Stock In Hand - NXA": -4.0, "Stock Adjustment - NXA": 4.0}
        )
        frappe.db.rollback()
        self.assertEqual(
            frappe.db.get_value(
                "Bin", {"item_code": fx.MATERIAL_FG_ITEM, "warehouse": FG}, "stock_value"
            ),
            fg_before,
        )
        state = self.order_state(order_name)
        self.assertEqual((state.status, state.produced_qty), ("Completed", 2))
        self.assertEqual(self.counters(order_name)[fx.RM_LOT_ITEM][1], 2.4)
        self.assertEqual(self.balance(WIP, code), Decimal("0.6"))

    # Refusals ---------------------------------------------------------------------------------

    def assert_refused(self, command_, code, order_name, user=fx.USER_POST_A1):
        """A durable rejection with ``code`` and nothing posted for the order."""
        before = len(self.entries(order_name))
        receipt = self.rejected(self.post(command_, user), code)
        self.assertEqual((receipt["result"], receipt["native_refs"]), (None, []))
        self.assertEqual(len(self.entries(order_name)), before)
        # Durable: the same delivery replays the same rejection.
        replay = self.post(command_, user)
        self.assertEqual(replay.message["receipt"]["rejection_code"], code)
        self.assertTrue(replay.message["replayed"])
        return receipt

    def test_transfer_refusals_name_the_rule_and_post_nothing(self):
        order_name = self.order(qty="10")
        code = self.lot("5")
        expired = self.lot("5")
        self.expire(expired)
        other_item = self.lot("5", item=fx.LOT_ITEM)
        company, plant = fx.SITES[fx.SITE_A1]
        another_wip = fx.ensure_warehouse(company, f"{plant} WIP Line 2", company.warehouse(plant))
        self.order(qty="1", wip_warehouse=another_wip)
        zero = "0" * 64
        cases = (
            ("component_not_required", {"rows": [row(fx.RM_ITEM_2, "1")]}),
            ("component_not_required", {"rows": [row(fx.MATERIAL_FG_ITEM, "1")]}),
            ("duplicate_row", {"rows": [row(fx.RM_ITEM, "1"), row(fx.RM_ITEM, "2")]}),
            ("duplicate_row", {"rows": [row(fx.RM_LOT_ITEM, "1", code)] * 2}),
            ("unit_mismatch", {"rows": [row(fx.RM_ITEM, "1", uom="Nos")]}),
            ("precision_exceeded", {"rows": [row(fx.RM_ITEM, "1.0001")]}),
            ("lot_policy_mismatch", {"rows": [row(fx.RM_ITEM, "1", code)]}),
            ("lot_policy_mismatch", {"rows": [row(fx.RM_LOT_ITEM, "1")]}),
            ("lot_not_found", {"rows": [row(fx.RM_LOT_ITEM, "1", "NXR-UNKNOWN")]}),
            ("lot_not_found", {"rows": [row(fx.RM_LOT_ITEM, "1", other_item)]}),
            ("lot_not_found", {"rows": [row(fx.RM_LOT_ITEM, "1", code.lower())]}),
            ("lot_expired", {"rows": [row(fx.RM_LOT_ITEM, "1", expired)]}),
            ("insufficient_material", {"rows": [row(fx.RM_LOT_ITEM, "6", code)]}),
            ("location_mismatch", {"source_location": fx.ALPHA.warehouse("Stores")}),
            ("location_mismatch", {"source_location": WIP}),
            ("location_mismatch", {"source_location": another_wip}),
            ("location_mismatch", {"source_location": QUARANTINE}),
            ("location_mismatch", {"source_location": fx.ALPHA.warehouse(plant)}),
            ("location_mismatch", {"source_location": STORES.lower()}),
            ("location_mismatch", {"source_location": fx.site_warehouse(fx.SITE_A2, fx.FG)}),
            ("location_mismatch", {"source_location": fx.BETA.warehouse("Stores")}),
            ("order_changed", {"order_version": f"wo1:{zero}"}),
            ("required_items_changed", {"required_items_version": f"ri1:{zero}"}),
            ("intent_expired", {"deadline": "2026-01-01T00:00:00Z"}),
        )
        for code_, members in cases:
            with self.subTest(code=code_, members=members):
                rows = members.pop("rows", [row(fx.RM_ITEM, "1")])
                self.assert_refused(self.transfer(order_name, rows, **members), code_, order_name)
        self.assertEqual(self.counters(order_name)[fx.RM_ITEM][0], 0)

    def test_orders_that_cannot_take_material_are_refused(self):
        unknown = self.transfer(self.order(), [row(fx.RM_ITEM, "1")], order="MFG-WO-NONE-0")
        self.rejected(self.post(unknown), "order_not_found")
        other_site = fx.make_work_order(fx.SITE_A2, qty="1", item=fx.MATERIAL_FG_ITEM).name
        frappe.db.commit()
        cases = (
            ("order_not_found", other_site, None),
            ("order_stopped", self.order(), fx.stop),
            ("order_closed", self.order(), fx.close),
            (
                "order_cancelled",
                self.order(),
                lambda name: frappe.get_doc("Work Order", name).cancel(),
            ),
            ("unsupported_order", self.order(skip_transfer=True), None),
            # ERPNext would split a backflush over alternatives no material row names.
            ("unsupported_order", self.order(allow_alternative_item=1), None),
            (
                "unsupported_order",
                self.order(item=fx.FG_ITEM, transfer_material_against="Job Card"),
                None,
            ),
        )
        for code_, order_name, change in cases:
            with self.subTest(code=code_, order=order_name):
                transfer = self.transfer(order_name, [row(fx.RM_ITEM, "1")])
                if change is not None:
                    frappe.db.rollback()
                    change(order_name)
                    frappe.db.commit()
                self.assert_refused(transfer, code_, order_name)

    def test_only_a_poster_of_the_site_may_move_material(self):
        order_name = self.order()
        transfer = self.transfer(order_name, [row(fx.RM_ITEM, "1")])
        for user in (fx.USER_OP_A1, fx.USER_A1, fx.USER_POST_B1):
            with self.subTest(user=user):
                self.error(self.post(transfer, user=user), 403, "PermissionError")
        frappe.db.rollback()
        self.assertFalse(frappe.db.exists(RECEIPT_DOCTYPE, transfer["key"]))
        # On the poster's own site, another site's order does not exist.
        elsewhere = self.transfer(order_name, [row(fx.RM_ITEM, "1")], site=fx.SITE_B1)
        self.assert_refused(elsewhere, "order_not_found", order_name, user=fx.USER_POST_B1)
        self.assertEqual(self.entries(order_name), [])

    def test_material_types_are_listed_only_on_test_configurations(self):
        posting = {
            (TRANSFER_COMMAND_TYPE, MATERIAL_PAYLOAD_SCHEMAS[TRANSFER_COMMAND_TYPE]),
            (RETURN_COMMAND_TYPE, MATERIAL_PAYLOAD_SCHEMAS[RETURN_COMMAND_TYPE]),
            (CONSUMPTION_COMMAND_TYPE, MATERIAL_PAYLOAD_SCHEMAS[CONSUMPTION_COMMAND_TYPE]),
        }
        v1 = (OUTPUT_COMMAND_TYPE, OUTPUT_PAYLOAD_SCHEMA)
        v2 = (OUTPUT_COMMAND_TYPE, OUTPUT_PAYLOAD_SCHEMA_V2)

        def listed():
            answer = self.call("capabilities")
            self.assertEqual(answer.status, 200, answer.body)
            self.assert_contract(answer.message, SCHEMA_CAPABILITIES)
            return answer.message, {
                (entry["command_type"], entry["payload_schema"])
                for entry in answer.message["commands"]["command_types"]
            }

        message, types = listed()
        self.assertTrue(posting | {v1, v2} <= types)
        self.assertFalse(message["operations"]["post_stock"])
        self.assertFalse(message["operations"]["post_production"])
        order_name = self.order()
        with patch.object(material_posting, "material_posting_enabled", return_value=False):
            _, types = listed()
            refused = self.post(self.transfer(order_name, [row(fx.RM_ITEM, "1")]))
        self.assertFalse(posting & types)
        self.assertEqual((v1 in types, v2 in types), (True, False))
        self.error(refused, 417, "UnsupportedCommandType")
        with patch.object(output_posting, "output_posting_enabled", return_value=False):
            _, types = listed()
        self.assertTrue(posting <= types)
        self.assertFalse({v1, v2} & types)

    # The ERP's own refusals, with the companion's advisory check taken away ------------------

    def test_the_erps_refusals_map_to_the_material_codes(self):
        """With a companion pre-check switched off, ERPNext refuses and the code is the same."""
        order_name = self.order(qty="10")
        code = self.lot("5")
        expired = self.lot("5")
        self.expire(expired)
        with patch.object(material_posting, "_check_transfer_requirement"):
            self.assert_refused(
                self.transfer(order_name, [row(fx.RM_ITEM, "21")]),
                "transfer_above_requirement",
                order_name,
            )
        with patch.object(material_posting, "_check_stock"):
            self.assert_refused(
                self.transfer(order_name, [row(fx.RM_LOT_ITEM, "6", code)]),
                "insufficient_material",
                order_name,
            )
        with patch.object(material_posting, "_check_expiry"):
            self.assert_refused(
                self.transfer(order_name, [row(fx.RM_LOT_ITEM, "1", expired)]),
                "lot_expired",
                order_name,
            )
        self.posted(self.transfer(order_name, [row(fx.RM_LOT_ITEM, "2", code)]))
        with patch.object(material_posting, "_check_stock"):
            self.assert_refused(
                self.consume(order_name, [row(fx.RM_LOT_ITEM, "3", code)]),
                "lot_short_in_wip",
                order_name,
            )
        with patch.object(material_posting, "_check_status"):
            self.assert_refused(
                self.give_back(order_name, [row(fx.RM_LOT_ITEM, "1", code)]),
                "order_not_completed",
                order_name,
            )
        stopped = self.order(qty="10")
        transfer = self.transfer(stopped, [row(fx.RM_ITEM, "1")])
        fx.stop(stopped)
        frappe.db.commit()
        with patch.object(material_posting, "_check_status"):
            self.assert_refused(transfer, "order_stopped", stopped)

    def test_under_the_transferred_basis_only_the_companion_bounds_a_transfer(self):
        self.committed_setting(
            "Manufacturing Settings",
            "backflush_raw_materials_based_on",
            "Material Transferred for Manufacture",
        )
        order_name = self.order(qty="10")
        # ERPNext would accept 21 of 20 here; the check after posting refuses it.
        with patch.object(material_posting, "_check_transfer_requirement"):
            self.assert_refused(
                self.transfer(order_name, [row(fx.RM_ITEM, "21")]),
                "transfer_above_requirement",
                order_name,
            )
        self.assertEqual(self.counters(order_name)[fx.RM_ITEM][0], 0)

    def test_expired_lots_are_refused_before_the_erp_and_by_it(self):
        """The companion refuses an expired input lot first; without that check ERPNext v16.61.0
        refuses it too (``BatchExpiredError`` from ``StockController.validate_serialized_batch``)
        on a consumption entry and an output, and the code is the same. A plain Material Transfer
        is not checked by ERPNext: the quarantine move relies on it."""
        self.surplus_allowed()
        order_name, code = self.stocked_order(qty="2", rm="4", lot_qty="2")
        self.expire(code)
        consumption = [row(fx.RM_LOT_ITEM, "1", code)]
        self.assert_refused(self.consume(order_name, consumption), "lot_expired", order_name)
        self.assert_refused(
            self.output(order_name, "1", consumption), "input_lot_expired", order_name
        )
        not_expired = property(lambda planned: False)
        with patch.object(material_posting.Planned, "expired", not_expired):
            self.assert_refused(self.consume(order_name, consumption), "lot_expired", order_name)
            self.assert_refused(
                self.output(order_name, "1", consumption), "input_lot_expired", order_name
            )
        self.assertEqual(self.balance(WIP, code), 2)
        self.assertEqual(self.order_state(order_name).produced_qty, 0)

    def test_consumption_refusals(self):
        self.surplus_allowed()
        order_name, code = self.stocked_order(qty="2", rm="4", lot_qty="2")
        self.assert_refused(
            self.consume(order_name, [row(fx.RM_LOT_ITEM, "2.5", code)]),
            "lot_short_in_wip",
            order_name,
        )
        # ERPNext's operations check: an order with an operation not yet completed for 1 unit.
        with_operation = self.order(qty="2", item=fx.FG_ITEM)
        self.posted(self.transfer(with_operation, [row(fx.RM_ITEM, "1")]))
        self.assert_refused(
            self.consume(with_operation, [row(fx.RM_ITEM, "0.5")]),
            "unsupported_order",
            with_operation,
        )
        for code_, change in (("order_stopped", fx.stop), ("order_closed", fx.close)):
            with self.subTest(code=code_):
                order_, lot_ = self.stocked_order(qty="2", rm="4", lot_qty="2")
                consumption = self.consume(order_, [row(fx.RM_LOT_ITEM, "1", lot_)])
                change(order_)
                frappe.db.commit()
                self.assert_refused(consumption, code_, order_)

    def test_return_refusals(self):
        self.surplus_allowed()
        order_name, code = self.stocked_order(qty="2", rm="4", lot_qty="3")
        self.posted(self.output(order_name, "2", [row(fx.RM_LOT_ITEM, "2", code)]))
        self.assert_refused(
            self.give_back(order_name, [row(fx.RM_LOT_ITEM, "1.5", code)]),
            "lot_short_in_wip",
            order_name,
        )
        self.assert_refused(
            self.give_back(order_name, [row(fx.RM_LOT_ITEM, "1", code)], target_location=STORES),
            "location_mismatch",
            order_name,
        )
        self.committed_setting(SITE_DOCTYPE, "return_warehouse", None, name=fx.SITE_A1)
        self.assert_refused(
            self.give_back(order_name, [row(fx.RM_LOT_ITEM, "1", code)]),
            "location_mismatch",
            order_name,
        )

    def test_a_return_never_lands_in_another_orders_wip(self):
        """A site location that has become another submitted order's WIP is refused as a target,
        as it is as a transfer's source: material moves between orders only by a return and a
        transfer."""
        self.surplus_allowed()
        order_name, code = self.stocked_order(qty="2", rm="4", lot_qty="3")
        self.posted(self.output(order_name, "2", [row(fx.RM_LOT_ITEM, "2", code)]))
        company, plant = fx.SITES[fx.SITE_A1]
        another_wip = fx.ensure_warehouse(company, f"{plant} WIP Line 2", company.warehouse(plant))
        self.order(qty="1", wip_warehouse=another_wip)
        self.committed_setting(SITE_DOCTYPE, "return_warehouse", another_wip, name=fx.SITE_A1)
        lot_row = [row(fx.RM_LOT_ITEM, "1", code)]
        self.assert_refused(
            self.give_back(order_name, lot_row, target_location=another_wip),
            "location_mismatch",
            order_name,
        )
        self.committed_setting(SITE_DOCTYPE, "return_warehouse", RETURNS, name=fx.SITE_A1)
        self.committed_setting(SITE_DOCTYPE, "quarantine_warehouse", another_wip, name=fx.SITE_A1)
        self.expire(code)
        self.assert_refused(
            self.give_back(
                order_name, lot_row, mode="expired_to_quarantine", target_location=another_wip
            ),
            "location_mismatch",
            order_name,
        )
        self.assertEqual((self.balance(WIP, code), self.balance(another_wip, code)), (1, 0))

    def test_a_lot_whose_expiry_moves_while_its_quarantine_waits_stays_in_the_wip(self):
        """ERPNext checks no expiry on the plain transfer to quarantine, so the companion checks
        it before the lock and again after submit with the lot's row locked. Here an ERP user
        moves the lot's expiry into the future while the move is being built."""
        self.surplus_allowed()
        order_name, code = self.stocked_order(qty="2", rm="4", lot_qty="3")
        self.posted(self.output(order_name, "2", [row(fx.RM_LOT_ITEM, "2", code)]))
        self.expire(code)
        before = len(self.entries(order_name))
        move = self.give_back(
            order_name,
            [row(fx.RM_LOT_ITEM, "1", code)],
            mode="expired_to_quarantine",
            target_location=QUARANTINE,
        )
        entered, release = [], threading.Event()
        build = material_posting._build

        def held(*args):
            entered.append(True)
            release.wait(top.GATE_SECONDS)
            return build(*args)

        with patch.object(material_posting, "_build", side_effect=held):
            thread = self.start_post(move)
            deadline_at = time.monotonic() + top.GATE_SECONDS
            while not entered and time.monotonic() < deadline_at:
                time.sleep(0.05)
            self.assertEqual(entered, [True])
            frappe.db.rollback()
            frappe.db.set_value("Batch", code, "expiry_date", add_days(nowdate(), 30))
            frappe.db.commit()
            release.set()
            answer = thread.result()
        receipt = self.rejected(answer, "lot_not_expired")
        self.assertEqual((receipt["result"], receipt["native_refs"]), (None, []))
        self.assertEqual(len(self.entries(order_name)), before)
        self.assertEqual((self.balance(WIP, code), self.balance(QUARANTINE, code)), (1, 0))

    def test_the_sites_material_locations_lie_inside_its_subtree(self):
        for label, values in (
            ("outside", {"return_warehouse": fx.ALPHA.warehouse("Stores")}),
            ("group", {"quarantine_warehouse": fx.ALPHA.warehouse("Plant A1")}),
            ("other company", {"return_warehouse": fx.BETA.warehouse("Stores")}),
            ("other site", {"return_warehouse": fx.site_warehouse(fx.SITE_A2, fx.FG)}),
            ("the same", {"return_warehouse": QUARANTINE}),
            ("missing", {"quarantine_warehouse": "No Such Warehouse - NXA"}),
        ):
            with self.subTest(label):
                site = frappe.get_doc(SITE_DOCTYPE, fx.SITE_A1)
                site.update(values)
                with self.assertRaises(frappe.ValidationError):
                    site.save()
                frappe.db.rollback()
                frappe.clear_messages()

    # Output version 2 refusals and version 1 -------------------------------------------------

    @contextlib.contextmanager
    def settings(self, **values):
        """Manufacturing Settings changed for one block, restored exactly and committed."""
        previous = {
            field: frappe.db.sql(
                "select value from tabSingles where doctype = %s and field = %s",
                ("Manufacturing Settings", field),
            )
            for field in values
        }
        for field, value in values.items():
            frappe.db.set_single_value("Manufacturing Settings", field, value)
        frappe.db.commit()
        try:
            yield
        finally:
            for field, rows in previous.items():
                self._restore_single("Manufacturing Settings", field, rows)

    def test_output_version_2_refusals(self):
        self.surplus_allowed()
        order_name, code = self.stocked_order(qty="10", rm="20", lot_qty="10")
        expired = self.lot("5")
        self.posted(self.transfer(order_name, [row(fx.RM_LOT_ITEM, "1", expired)]))
        self.expire(expired)
        lot_row = row(fx.RM_LOT_ITEM, "1", code)
        zero = "0" * 64
        cases = (
            ("unmeasured_batch_component", {"measured": (), "consumption": ()}),
            ("component_not_required", {"measured": (fx.RM_LOT_ITEM, fx.RM_ITEM_2)}),
            ("component_not_required", {"consumption": [row(fx.RM_ITEM_2, "1")]}),
            ("component_not_measured", {"consumption": [lot_row, row(fx.RM_ITEM, "1")]}),
            ("duplicate_row", {"consumption": [lot_row, lot_row]}),
            ("unit_mismatch", {"consumption": [row(fx.RM_LOT_ITEM, "1", code, uom="Nos")]}),
            ("precision_exceeded", {"consumption": [row(fx.RM_LOT_ITEM, "1.0001", code)]}),
            ("input_lot_policy_mismatch", {"consumption": [row(fx.RM_LOT_ITEM, "1")]}),
            ("input_lot_not_found", {"consumption": [row(fx.RM_LOT_ITEM, "1", "NXR-UNKNOWN")]}),
            ("input_lot_expired", {"consumption": [row(fx.RM_LOT_ITEM, "1", expired)]}),
            ("lot_short_in_wip", {"consumption": [row(fx.RM_LOT_ITEM, "11", code)]}),
            ("required_items_changed", {"required_items_version": f"ri1:{zero}"}),
            (
                "consumption_not_recorded",
                {"measured": (fx.RM_ITEM, fx.RM_LOT_ITEM), "consumption": ()},
            ),
        )
        for code_, members in cases:
            with self.subTest(code=code_, members=members):
                members.setdefault("consumption", [lot_row])
                self.assert_refused(self.output(order_name, "1", **members), code_, order_name)
        for label, values in (
            ("per-BOM check", {"validate_components_quantities_per_bom": 1}),
            (
                "cost from consumption",
                {"material_consumption": 1, "get_rm_cost_from_consumption_entry": 1},
            ),
        ):
            with self.subTest(label), self.settings(**values):
                self.assert_refused(
                    self.output(order_name, "1", [lot_row]),
                    "consumption_settings_unsupported",
                    order_name,
                )
        direct = self.order(qty="2", skip_transfer=True)
        self.assert_refused(
            self.output(direct, "1", [row(fx.RM_LOT_ITEM, "1", code)]), "unsupported_order", direct
        )
        self.assertEqual(self.order_state(order_name).produced_qty, 0)

    def test_version_1_and_the_erps_policy_under_version_2_post_alike(self):
        consumed = []
        for label in ("version 1", "version 2"):
            with self.subTest(label):
                order_name = fx.make_work_order(
                    fx.SITE_A1, qty="10", item=fx.FG_ITEM, bom_index=2, skip_transfer=True
                ).name
                frappe.db.commit()
                if label == "version 1":
                    payload = self.output(order_name, "2", policy="as_configured_in_erp")["payload"]
                    for member in ("required_items_version", "measured_items", "consumption"):
                        payload.pop(member)
                    sent = command(
                        OUTPUT_COMMAND_TYPE, payload, payload_schema=OUTPUT_PAYLOAD_SCHEMA
                    )
                else:
                    sent = self.output(order_name, "2", policy="as_configured_in_erp")
                entry = self.entry(self.posted(sent)["stock_entry"])
                consumed.append({r.item_code: r.transfer_qty for r in entry.items if r.s_warehouse})
        self.assertEqual(consumed, [{fx.RM_ITEM: 4.5, fx.RM_ITEM_2: 0.25}] * 2)

    def test_a_partial_declaration_with_loss_takes_the_bom_share_of_good_plus_loss(self):
        order_name, code = self.stocked_order(qty="10", rm="20", lot_qty="10")
        result = self.posted(
            self.output(order_name, "3", [row(fx.RM_LOT_ITEM, "3.9", code)], loss="1")
        )
        self.assertEqual((result["finished_quantity"], result["process_loss_quantity"]), ("3", "1"))
        ledger = self.ledger(result["stock_entry"])
        self.assertEqual(ledger[(fx.RM_ITEM, WIP, None)], (-8.0, -80.0))
        self.assertEqual(ledger[(fx.RM_LOT_ITEM, WIP, code)], (-3.9, -39.0))
        # The loss's material is carried by the good units: 119 over 3.
        self.assertEqual(ledger[(fx.MATERIAL_FG_ITEM, FG, None)], (3.0, 119.0))
        state = self.order_state(order_name)
        self.assertEqual((state.status, state.produced_qty), ("In Process", 3))

    def thirds_order(self):
        """An order of 3 from a BOM made for 3 units, with one fresh lot and all its material in
        the WIP: a unit's share is 2/3 Kg of the untracked powder and 1/3 of the counted part."""
        order_name = self.order(qty="3", item=fx.THIRDS_FG_ITEM)
        code = self.lot("3")
        self.posted(
            self.transfer(
                order_name,
                [
                    row(fx.RM_ITEM, "2"),
                    row(fx.RM_LOT_ITEM, "3", code),
                    row(fx.RM_WHOLE_ITEM, "1", uom=fx.WHOLE_UOM),
                ],
            )
        )
        return order_name, code

    def shares(self, entry_name):
        """``{item: qty}`` of an output's backflushed (untracked) raw-material rows."""
        return {
            item.item_code: flt(item.qty)
            for item in self.entry(entry_name).items
            if item.s_warehouse and item.item_code in (fx.RM_ITEM, fx.RM_WHOLE_ITEM)
        }

    def unit_output(self, order_name, code):
        return self.output(order_name, "1", [row(fx.RM_LOT_ITEM, "1", code)])

    def test_bom_shares_add_up_over_partial_outputs_without_drift(self):
        """Each output's share is the order's cumulative share less the share before it.
        Rounded on its own, 2/3 Kg would post 0.667 three times (2.001 Kg against the 2 Kg the BOM
        requires) and a third of a whole unit would round to 0 every time, so the part would
        never be consumed."""
        order_name, code = self.thirds_order()
        before = self.balance(WIP, item=fx.RM_WHOLE_ITEM)
        posted = [
            self.shares(self.posted(self.unit_output(order_name, code))["stock_entry"])
            for _ in range(3)
        ]
        self.assertEqual(
            posted,
            [
                {fx.RM_ITEM: 0.667},
                {fx.RM_ITEM: 0.666, fx.RM_WHOLE_ITEM: 1.0},
                {fx.RM_ITEM: 0.667},
            ],
        )
        counters = self.counters(order_name)
        self.assertEqual((counters[fx.RM_ITEM][1], counters[fx.RM_WHOLE_ITEM][1]), (2.0, 1.0))
        self.assertEqual(self.balance(WIP, item=fx.RM_WHOLE_ITEM), before - 1)
        self.assertEqual(self.order_state(order_name).status, "Completed")

    def test_concurrent_outputs_on_one_order_plan_their_shares_under_the_lock(self):
        """The second output plans its shares, then waits on the order's lock while the first
        posts; under the lock it plans them again from the first's quantities, so both commit
        and the shares still add up."""
        order_name, code = self.thirds_order()
        outputs = [self.unit_output(order_name, code) for _ in range(2)]
        entered, release = [], threading.Event()
        build = output_posting._build_entry

        def held(context, order, intent, batch):
            entered.append(order.name)
            if len(entered) == 1:
                release.wait(top.GATE_SECONDS)
            return build(context, order, intent, batch)

        with patch.object(output_posting, "_build_entry", side_effect=held):
            holder = self.start_post(outputs[0])
            deadline_at = time.monotonic() + top.GATE_SECONDS
            while not entered and time.monotonic() < deadline_at:
                time.sleep(0.05)
            self.assertEqual(entered, [order_name])
            waiter = self.start_post(outputs[1])
            time.sleep(1.5)
            self.assertEqual(entered, [order_name])  # the waiter waits on the order's lock
            release.set()
            answers = [holder.result(), waiter.result()]
        posted = [
            self.shares(self.committed(answer)["result"]["stock_entry"]) for answer in answers
        ]
        self.assertEqual(posted, [{fx.RM_ITEM: 0.667}, {fx.RM_ITEM: 0.666, fx.RM_WHOLE_ITEM: 1.0}])

    def test_an_output_whose_order_changes_after_its_shares_are_planned_is_retryable(self):
        """An ERP user's entry takes no companion lock. Here the first output is cancelled in the
        ERP after the second planned its shares under the lock and before it submits: the second
        answers retryable with nothing recorded, and the resend plans from the order as it then
        stands. Both outputs measure the powder, so the cancelled output posted none of the part
        the second plans a share of: only the order's quantities show the change."""
        order_name, code = self.thirds_order()

        def measured_unit():
            return self.output(
                order_name,
                "1",
                [row(fx.RM_ITEM, "0.667"), row(fx.RM_LOT_ITEM, "1", code)],
                measured=(fx.RM_ITEM, fx.RM_LOT_ITEM),
            )

        first = self.posted(measured_unit())["stock_entry"]
        second = measured_unit()
        sites_path = os.path.join(frappe.utils.get_bench_path(), "sites")
        cancelled = {}
        apply = material_posting.ExplicitRows.apply

        def erp_user_cancels():
            frappe.init(site=self.site_name, sites_path=sites_path)
            frappe.connect()
            try:
                frappe.set_user("Administrator")
                frappe.get_doc("Stock Entry", first).cancel()
                frappe.db.commit()
                cancelled["entry"] = first
            except Exception as exc:
                frappe.db.rollback()
                cancelled["error"] = repr(exc)
            finally:
                frappe.destroy()

        def planned_then_cancelled(plan, entry):
            apply(plan, entry)
            if not cancelled:
                worker = threading.Thread(target=erp_user_cancels, daemon=True)
                worker.start()
                worker.join(60)

        with patch.object(material_posting.ExplicitRows, "apply", planned_then_cancelled):
            self.error(self.post(second), 503, "CommandRetryable")
        self.assertEqual(cancelled, {"entry": first})
        frappe.db.rollback()
        self.assertFalse(frappe.db.exists(RECEIPT_DOCTYPE, second["key"]))
        self.assertEqual(self.order_state(order_name).produced_qty, 0)
        resent = self.shares(self.posted(second)["stock_entry"])
        self.assertEqual(resent, {fx.RM_ITEM: 0.667})  # a first unit takes none of the part
        self.assertEqual(self.order_state(order_name).produced_qty, 1)

    def test_bom_shares_stay_exact_after_an_earlier_output_is_cancelled(self):
        """ADR-0011's correction cancels an output in the ERP and declares it again. Planned from
        the order's quantities alone, the re-declared unit would post the part a second time (the
        WIP holds none, so it would be refused) and the powder would end 0.001 Kg short; planned
        net of what the order's live outputs posted, the order still takes its BOM's 2 Kg and one
        part."""
        order_name, code = self.thirds_order()
        first = self.posted(self.unit_output(order_name, code))["stock_entry"]
        second = self.posted(self.unit_output(order_name, code))["stock_entry"]
        self.assertEqual(self.shares(second), {fx.RM_ITEM: 0.666, fx.RM_WHOLE_ITEM: 1.0})
        self.cancel(first)
        posted = [
            self.shares(self.posted(self.unit_output(order_name, code))["stock_entry"])
            for _ in range(2)
        ]
        self.assertEqual(posted, [{fx.RM_ITEM: 0.667}, {fx.RM_ITEM: 0.667}])
        counters = self.counters(order_name)
        self.assertEqual((counters[fx.RM_ITEM][1], counters[fx.RM_WHOLE_ITEM][1]), (2.0, 1.0))
        state = self.order_state(order_name)
        self.assertEqual((state.status, state.produced_qty), ("Completed", 3))

    def test_an_output_whose_postings_change_after_its_shares_are_planned_is_retryable(self):
        """What the order's outputs posted is read again under the order's lock after submit.
        Here the read is made to differ as an ERP user's same-quantity swap of an earlier output
        would leave it (cancelled and posted again with other rows, so the order's quantities are
        unchanged): the output answers retryable and nothing is recorded."""
        order_name, code = self.thirds_order()
        self.posted(self.unit_output(order_name, code))
        second = self.unit_output(order_name, code)
        read = material_posting.posted_by_outputs

        def swapped(order, item_codes, excluded=None):
            posted = read(order, item_codes, excluded)
            if excluded:
                posted[fx.RM_ITEM] -= Decimal("0.001")
            return posted

        with patch.object(material_posting, "posted_by_outputs", side_effect=swapped):
            self.error(self.post(second), 503, "CommandRetryable")
        frappe.db.rollback()
        self.assertFalse(frappe.db.exists(RECEIPT_DOCTYPE, second["key"]))
        self.assertEqual(self.order_state(order_name).produced_qty, 1)
        self.assertEqual(
            self.shares(self.posted(second)["stock_entry"]),
            {fx.RM_ITEM: 0.666, fx.RM_WHOLE_ITEM: 1.0},
        )

    def test_an_output_the_erp_posts_with_another_loss_is_refused_not_retried(self):
        """ERPNext recomputes the process loss in floating point, which at large quantities can
        store a value a few billionths away from the declared one; here the stored loss is made
        to differ so after submit. The posted entry is checked against the intent before the
        shares' base, so the answer is a durable loss_mismatch rather than a retry that can never
        succeed."""
        order_name, code = self.stocked_order(qty="10", rm="20", lot_qty="10")
        recheck = output_posting._recheck_order

        def float_loss(order, intent):
            entry_name = frappe.db.sql(
                "select name from `tabStock Entry` where work_order = %s and docstatus = 1"
                " and purpose = 'Manufacture' order by creation desc limit 1",
                order.name,
            )[0][0]
            for doctype, name in (("Stock Entry", entry_name), ("Work Order", order.name)):
                frappe.db.sql(
                    f"update `tab{doctype}` set process_loss_qty = process_loss_qty - 0.000000004"
                    " where name = %s",
                    name,
                )
            return recheck(order, intent)

        output = self.output(order_name, "3", [row(fx.RM_LOT_ITEM, "3.9", code)], loss="1")
        with patch.object(output_posting, "_recheck_order", side_effect=float_loss):
            self.assert_refused(output, "loss_mismatch", order_name)
        self.assertEqual(self.order_state(order_name).produced_qty, 0)

    def own_wip(self):
        """A WIP warehouse of the site that no other scenario's stock reaches."""
        company, plant = fx.SITES[fx.SITE_A1]
        self.fresh()
        name = fx.ensure_warehouse(
            company, f"{plant} WIP {uuid.uuid4().hex[:6].upper()}", company.warehouse(plant)
        )
        frappe.db.commit()
        return name

    def test_the_erps_negative_stock_refusals_of_version_2_name_the_row(self):
        """With the companion's stock check switched off, ERPNext refuses a short consumption row
        with lot_short_in_wip, as the companion does; a short BOM share stays
        insufficient_material."""
        wip = self.own_wip()
        order_name, code = self.stocked_order(qty="10", rm="20", lot_qty="10", wip_warehouse=wip)
        # The order's transfer covers the outputs (ERPNext's For Quantity check); a consumption
        # entry leaves 1 Kg of the untracked component in the WIP.
        self.posted(self.consume(order_name, [row(fx.RM_ITEM, "19")]))
        with patch.object(material_posting, "_check_stock"):
            for label, members in (
                ("lot", {"consumption": [row(fx.RM_LOT_ITEM, "11", code)]}),
                (
                    "untracked",
                    {
                        "measured": (fx.RM_ITEM, fx.RM_LOT_ITEM),
                        "consumption": [row(fx.RM_ITEM, "2"), row(fx.RM_LOT_ITEM, "1", code)],
                    },
                ),
            ):
                with self.subTest(label):
                    self.assert_refused(
                        self.output(order_name, "1", **members), "lot_short_in_wip", order_name
                    )
        # 2 Kg of the untracked component per unit, and the WIP holds 1.
        self.assert_refused(
            self.output(order_name, "1", [row(fx.RM_LOT_ITEM, "1", code)]),
            "insufficient_material",
            order_name,
        )
        self.assertEqual(self.balance(wip, code), 10)

    def test_an_order_whose_wip_is_the_sites_return_or_quarantine_store_takes_no_material(self):
        wip = self.own_wip()
        order_name = self.order(qty="2", wip_warehouse=wip)
        code = self.lot("2")
        for field in ("quarantine_warehouse", "return_warehouse"):
            with self.subTest(field):
                previous = frappe.db.get_value(SITE_DOCTYPE, fx.SITE_A1, field)
                self.committed_setting(SITE_DOCTYPE, field, wip, name=fx.SITE_A1)
                self.assert_refused(
                    self.transfer(order_name, [row(fx.RM_ITEM, "1")]),
                    "location_mismatch",
                    order_name,
                )
                self.assert_refused(
                    self.output(order_name, "1", [row(fx.RM_LOT_ITEM, "1", code)]),
                    "location_mismatch",
                    order_name,
                )
                self._restore_value(SITE_DOCTYPE, fx.SITE_A1, field, previous)
        self.assertEqual(self.balance(wip, item=fx.RM_ITEM), 0)

    # Reliability ------------------------------------------------------------------------------

    def test_a_lost_response_is_recovered_by_outcome_and_replay(self):
        order_name = self.order()
        transfer = self.transfer(order_name, [row(fx.RM_ITEM, "1")])
        self.start_post(transfer).result()  # the answer is lost
        lookup = self.call("command_outcome", params={"site": fx.SITE_A1, "key": transfer["key"]})
        self.assertEqual(lookup.status, 200, lookup.body)
        self.assert_contract(lookup.message, SCHEMA_COMMAND_OUTCOME)
        self.assertEqual(lookup.message["status"], "committed")
        receipt = lookup.message["receipt"]
        later = self.post(with_generation(transfer, 2))
        self.assertEqual(self.committed(later, replayed=True), receipt)
        changed = copy.deepcopy(transfer)
        changed["payload"]["rows"] = [row(fx.RM_ITEM, "2")]
        self.error(self.post(rehash(changed)), 409, "CommandKeyConflict")
        fence = self.call(
            "fence_command",
            http="POST",
            body={"site": fx.SITE_A1, "key": transfer["key"], "through_generation": 3},
        )
        self.assertEqual(fence.status, 200, fence.body)
        self.assert_contract(fence.message, SCHEMA_FENCE_RESULT)
        self.assertEqual(
            (fence.message["status"], fence.message["receipt"]), ("committed", receipt)
        )
        self.assertEqual(len(self.entries(order_name)), 1)
        self.assertEqual(self.counters(order_name)[fx.RM_ITEM][0], 1.0)

    def test_a_refusal_after_posting_leaves_nothing_in_the_erp(self):
        order_name = self.order(qty="10")
        code = self.lot("5")
        frappe.db.rollback()
        bundles = frappe.db.count("Serial and Batch Entry", {"batch_no": code})
        ledger_rows = frappe.db.count("Stock Ledger Entry", {"item_code": fx.RM_LOT_ITEM})
        calls = []
        check = output_posting._check_deadline

        def late(intent):
            calls.append(intent)
            if len(calls) == 2:  # the deadline passes while the entry is posted
                raise CommandRejected("intent_expired")
            check(intent)

        transfer = self.transfer(order_name, [row(fx.RM_LOT_ITEM, "5", code)])
        with patch.object(output_posting, "_check_deadline", side_effect=late):
            receipt = self.rejected(self.post(transfer), "intent_expired")
        self.assertEqual(len(calls), 2)
        self.assertEqual(receipt["native_refs"], [])
        self.assertEqual(self.entries(order_name), [])
        frappe.db.rollback()
        self.assertEqual(frappe.db.count("Serial and Batch Entry", {"batch_no": code}), bundles)
        self.assertEqual(
            frappe.db.count("Stock Ledger Entry", {"item_code": fx.RM_LOT_ITEM}), ledger_rows
        )
        self.assertEqual((self.balance(STORES, code), self.balance(WIP, code)), (5, 0))
        self.assertEqual(self.counters(order_name)[fx.RM_LOT_ITEM][0], 0)

    def test_a_deadlock_in_the_effect_records_nothing_and_a_resend_posts(self):
        order_name = self.order(qty="10")
        transfer = self.transfer(order_name, [row(fx.RM_ITEM, "1")])

        def deadlock(*args, **kwargs):
            raise frappe.QueryDeadlockError("simulated deadlock victim")

        with patch.object(material_posting, "_recheck_order", side_effect=deadlock):
            self.error(self.post(transfer), 503, "CommandRetryable")
        frappe.db.rollback()
        self.assertFalse(frappe.db.exists(RECEIPT_DOCTYPE, transfer["key"]))
        self.assertEqual(self.entries(order_name), [])
        self.committed(self.post(transfer))
        self.assertEqual(len(self.entries(order_name)), 1)

    # Concurrency ------------------------------------------------------------------------------

    def test_concurrent_transfers_on_one_order_respect_the_requirement(self):
        for basis in BASES:
            with self.subTest(basis=basis):
                self.committed_setting(
                    "Manufacturing Settings", "backflush_raw_materials_based_on", basis
                )
                order_name = self.order(qty="10")
                threads = [
                    self.start_post(self.transfer(order_name, [row(fx.RM_ITEM, "15")]))
                    for _ in range(2)
                ]
                answers = [thread.result() for thread in threads]
                outcomes = sorted(answer.message["outcome"] for answer in answers)
                self.assertEqual(outcomes, ["committed", "rejected"], [a.body for a in answers])
                refused = next(a for a in answers if a.message["outcome"] == "rejected")
                self.assertEqual(
                    refused.message["receipt"]["rejection_code"], "transfer_above_requirement"
                )
                self.assertEqual(self.counters(order_name)[fx.RM_ITEM][0], 15.0)

    def test_material_and_output_postings_on_one_plan_never_deadlock(self):
        _plan, _row, orders = fx.make_plan_orders(
            fx.SITE_A1, planned="20", quantities=("10", "10"), item=fx.MATERIAL_FG_ITEM
        )
        frappe.db.commit()
        first, second = (order.name for order in orders)
        lots = {name: self.lot("10") for name in (first, second)}
        for _run in range(2):
            threads = [
                self.start_post(
                    self.transfer(
                        name, [row(fx.RM_ITEM, "5"), row(fx.RM_LOT_ITEM, "2.5", lots[name])]
                    )
                )
                for name in (first, second)
            ]
            for thread in threads:
                self.committed(thread.result())
        threads = [
            self.start_post(self.output(first, "2", [row(fx.RM_LOT_ITEM, "2.1", lots[first])])),
            self.start_post(self.consume(second, [row(fx.RM_LOT_ITEM, "0.5", lots[second])])),
            self.start_post(self.transfer(second, [row(fx.RM_ITEM, "1")])),
        ]
        for thread in threads:
            self.committed(thread.result())
        self.assertEqual(self.order_state(first).produced_qty, 2)
        self.assertEqual(self.balance(WIP, lots[first]), Decimal("2.9"))
        self.assertEqual(self.balance(WIP, lots[second]), Decimal("4.5"))

    def test_orders_on_different_locks_share_the_wip_without_overdrawing_a_lot(self):
        """Two orders without a plan take different companion locks; one lot sits in their WIP.

        The companion checks what the warehouse holds, not what each order received: the second
        order may consume the first one's lot. Manufacturing refuses that at intake (ADR-0012 M6,
        increment 3). The ERP must still never let the lot go negative.
        """
        self.surplus_allowed()
        receiver, other = self.order(qty="10"), self.order(qty="10")
        code = self.lot("5")
        self.posted(self.transfer(receiver, [row(fx.RM_LOT_ITEM, "5", code)]))
        threads = [
            self.start_post(self.consume(name, [row(fx.RM_LOT_ITEM, "4", code)]))
            for name in (receiver, other)
        ]
        answers = [thread.result() for thread in threads]
        statuses = sorted(
            a.message["outcome"] if a.status == 200 else f"http {a.status}" for a in answers
        )
        self.assertEqual(statuses[0], "committed", [a.body for a in answers])
        self.assertIn(statuses[1], ("rejected", "http 503"), [a.body for a in answers])
        for answer in answers:
            if answer.status == 200 and answer.message["outcome"] == "rejected":
                self.assertEqual(answer.message["receipt"]["rejection_code"], "lot_short_in_wip")
        self.assertEqual(self.balance(WIP, code), 1)
        # The residual Manufacturing closes: an order that never received the lot consumes it.
        self.posted(self.consume(other, [row(fx.RM_LOT_ITEM, "1", code)]))
        self.assertEqual(self.balance(WIP, code), 0)

    # Cancellation and recovery ----------------------------------------------------------------

    def test_cancelled_entries_reverse_exactly_and_a_new_command_recovers(self):
        order_name = self.order(qty="10")
        code = self.lot("5")
        transfer = self.transfer(order_name, [row(fx.RM_LOT_ITEM, "5", code)])
        first = self.posted(transfer)
        self.cancel(first["stock_entry"])
        self.assertEqual((self.balance(STORES, code), self.balance(WIP, code)), (5, 0))
        self.assertEqual(self.counters(order_name)[fx.RM_LOT_ITEM][0], 0)
        page = self.call("stock_entries", params={"site": fx.SITE_A1, "order": order_name})
        (listed,) = page.message["items"]
        self.assertEqual(
            (listed["state"], listed["receipt"]["key"]), ("cancelled", transfer["key"])
        )
        # The receipt stays final: reconciliation, not a resend, sees the reversal.
        self.assertEqual(self.committed(self.post(transfer), replayed=True)["result"], first)
        self.posted(self.transfer(order_name, [row(fx.RM_LOT_ITEM, "5", code)]))
        self.assertEqual(self.balance(WIP, code), 5)

        # An output's measured rows come back with its cancellation and post once on re-declaring.
        output = self.posted(self.output(order_name, "2", [row(fx.RM_LOT_ITEM, "2.2", code)]))
        self.assertEqual(self.balance(WIP, code), Decimal("2.8"))
        self.cancel(output["stock_entry"])
        self.assertEqual(self.balance(WIP, code), 5)
        self.posted(self.output(order_name, "2", [row(fx.RM_LOT_ITEM, "2.2", code)]))
        self.assertEqual(self.balance(WIP, code), Decimal("2.8"))
        self.assertEqual(self.order_state(order_name).produced_qty, 2)

    def test_the_erp_refuses_to_cancel_late_consumption_of_a_completed_order(self):
        self.surplus_allowed()
        order_name, code = self.stocked_order(qty="2", rm="4", lot_qty="3")
        self.posted(self.output(order_name, "2", [row(fx.RM_LOT_ITEM, "2", code)]))
        late = self.posted(self.consume(order_name, [row(fx.RM_LOT_ITEM, "0.5", code)]))
        with self.assertRaises(frappe.ValidationError):
            self.cancel(late["stock_entry"])
        frappe.db.rollback()
        frappe.clear_messages()
        self.assertEqual(frappe.db.get_value("Stock Entry", late["stock_entry"], "docstatus"), 1)

    # Bounds -----------------------------------------------------------------------------------

    def test_oversized_and_overlong_intents_are_refused_before_any_receipt(self):
        order_name = self.order()
        wide = self.transfer(order_name, [row("\u54c1" * 140, "1", None)] * 40)
        self.error(self.post(wide), 417, "InvalidCommand")
        many = self.transfer(order_name, [row(f"NX-{n}", "1") for n in range(51)])
        self.error(self.post(many), 417, "InvalidCommand")
        frappe.db.rollback()
        for sent in (wide, many):
            self.assertFalse(frappe.db.exists(RECEIPT_DOCTYPE, sent["key"]))
        # Fifty rows within the byte bound reach the operation, which refuses them durably.
        fifty = self.transfer(order_name, [row(f"NX-{n}", "1") for n in range(50)])
        self.rejected(self.post(fifty), "component_not_required")
