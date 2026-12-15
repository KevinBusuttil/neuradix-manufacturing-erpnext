"""Real tests of the material reads (ADR-0012 M11, M12; contract 0.7.0-draft) on ERPNext v16.61.0.

The journey test commits an order, a received lot, transfers, an output posted by the companion
(the test-only posting configuration) and the order's return, and reads them over HTTP as an
Operator principal, as ``test_output_posting`` describes. The other tests build their entries in
the test's own transaction and read them in-process, so nothing they create is kept.

Set ``NEURADIX_CONTRACT_CAPTURE_DIR`` to also write the observed responses.
"""

import json
import os
import uuid
from decimal import Decimal
from pathlib import Path

import frappe
from erpnext.manufacturing.doctype.work_order.work_order import make_stock_return_entry
from erpnext.stock.doctype.batch.batch import get_batch_qty
from frappe.utils import now_datetime

from neuradix_manufacturing_erpnext.api import v1
from neuradix_manufacturing_erpnext.integration import required_items as ri
from neuradix_manufacturing_erpnext.integration import stock_reads
from neuradix_manufacturing_erpnext.integration import work_orders as reads
from neuradix_manufacturing_erpnext.integration.constants import (
    CONTRACT_VERSION,
    OUTPUT_COMMAND_TYPE,
    RECEIPT_DOCTYPE,
    REMARKS_PREFIXES,
    RETURN_COMMAND_TYPE,
    SCHEMA_STOCK_ENTRY_PAGE,
    SCHEMA_WIP_STOCK_PAGE,
    SCHEMA_WORK_ORDER_DETAIL,
    TRANSFER_COMMAND_TYPE,
)
from neuradix_manufacturing_erpnext.tests import fixtures as fx
from neuradix_manufacturing_erpnext.tests.base import RealSiteTestCase
from neuradix_manufacturing_erpnext.tests.test_commands_http import API, RequestThread, new_key
from neuradix_manufacturing_erpnext.tests.test_output_posting import (
    deadline,
    fingerprint,
    output_command,
)

USERS = (fx.USER_OP_A1, fx.USER_POST_A1, fx.USER_A1, fx.USER_OP_B1)
WIP_A1 = fx.site_warehouse(fx.SITE_A1, fx.WIP)
FG_A1 = fx.site_warehouse(fx.SITE_A1, fx.FG)
WIP_A2 = fx.site_warehouse(fx.SITE_A2, fx.WIP)
STORES = fx.ALPHA.warehouse("Stores")
SETTINGS = "Manufacturing Settings"


def empty_wip_of(item_code):
    """Return any lot of ``item_code`` an interrupted earlier run left in A1's WIP; commits."""
    held = get_batch_qty(warehouse=WIP_A1, item_code=item_code) or []
    rows = [
        (item_code, row["qty"], WIP_A1, STORES, row["batch_no"]) for row in held if row["qty"] > 0
    ]
    if rows:
        fx.stock_entry(fx.ALPHA, "Material Transfer", rows)
    frappe.db.commit()


def lot_code():
    return f"NXM-{uuid.uuid4().hex[:10].upper()}"


def by_name(page):
    return {item["stock_entry"]: item for item in page["items"]}


def lots_total(row):
    return sum((Decimal(lot["quantity"]) for lot in row["lots"] or []), Decimal(0))


class TestStockReads(RealSiteTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        fx.ensure_material_fixtures()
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

    # Requests ---------------------------------------------------------------------------------

    def call(self, method, user=fx.USER_OP_A1, http="GET", **params):
        api_key, api_secret = self.tokens[user]
        thread = RequestThread(
            self.site_name,
            API + method,
            http=http,
            auth=f"token {api_key}:{api_secret}",
            params=params,
        )
        thread.start()
        return thread.result()

    def ok(self, answer, schema_id):
        self.assertEqual(answer.status, 200, answer.body)
        self.assert_contract(answer.message, schema_id)
        return answer.message

    def capture(self, name, answer):
        self.captured[name] = {"status": answer.status, "body": answer.body}

    def entries(self, order_name, **params):
        """Every item of the order's read, page by page."""
        items, cursor, pages = [], None, 0
        while True:
            query = dict(site=fx.SITE_A1, order=order_name, **params)
            if cursor:
                query["cursor"] = cursor
            page = self.ok(self.call("stock_entries", **query), SCHEMA_STOCK_ENTRY_PAGE)
            items.extend(page["items"])
            cursor = page["next_cursor"]
            pages += 1
            if not cursor:
                return items
            self.assertLess(pages, 100, "pagination did not terminate")

    def read_in_process(self, order_name, user=fx.USER_OP_A1, **params):
        with self.set_user(user):
            page = v1.stock_entries(site=fx.SITE_A1, order=order_name, **params)
        self.assert_contract(page, SCHEMA_STOCK_ENTRY_PAGE)
        return page

    def committed_single(self, field, value):
        previous = frappe.db.sql(
            "select value from tabSingles where doctype = %s and field = %s", (SETTINGS, field)
        )
        frappe.db.set_single_value(SETTINGS, field, value)
        frappe.db.commit()
        self.addCleanup(self._restore_single, field, previous)

    def _restore_single(self, field, previous):
        frappe.db.rollback()
        frappe.db.sql("delete from tabSingles where doctype = %s and field = %s", (SETTINGS, field))
        if previous:
            frappe.db.sql(
                "insert into tabSingles (doctype, field, value) values (%s, %s, %s)",
                (SETTINGS, field, previous[0][0]),
            )
        frappe.db.commit()
        frappe.clear_cache(doctype=SETTINGS)

    def material_order(self, qty="10", site=fx.SITE_A1, submit=True):
        return fx.make_work_order(site, qty=qty, item=fx.MATERIAL_FG_ITEM, submit=submit)

    # The journey ------------------------------------------------------------------------------

    def test_the_order_entries_and_wip_stock_follow_transfer_output_and_return(self):
        self.committed_single("backflush_raw_materials_based_on", "BOM")
        self.committed_single("transfer_extra_materials_percentage", "50")
        empty_wip_of(fx.RM_LOT_ITEM)
        code = lot_code()
        order = self.material_order(qty="10")
        fx.receive_lot(fx.ALPHA, fx.RM_LOT_ITEM, "12", code)
        frappe.db.commit()

        detail = self.ok(
            self.call("work_order", site=fx.SITE_A1, name=order.name), SCHEMA_WORK_ORDER_DETAIL
        )["work_order"]
        tracking = {row["item_code"]: row["tracking"] for row in detail["required_items"]}
        self.assertEqual(
            tracking,
            {
                fx.RM_ITEM: {
                    "has_batch_no": False,
                    "has_expiry_date": False,
                    "has_serial_no": False,
                },
                fx.RM_LOT_ITEM: {
                    "has_batch_no": True,
                    "has_expiry_date": True,
                    "has_serial_no": False,
                },
            },
        )
        self.assertRegex(detail["required_items_version"], ri.PATTERN)

        transfer = fx.stock_entry(
            fx.ALPHA,
            "Material Transfer for Manufacture",
            [
                (fx.RM_ITEM, "20", STORES, WIP_A1, None),
                (fx.RM_LOT_ITEM, "12", STORES, WIP_A1, code),
            ],
            work_order=order.name,
        )
        plain = fx.stock_entry(
            fx.ALPHA, "Material Transfer", [(fx.RM_ITEM, "1", STORES, WIP_A1, None)], order.name
        )
        plain.cancel()
        amendment = frappe.copy_doc(plain)
        amendment.amended_from = plain.name
        amendment.docstatus = 0
        amendment.insert()
        amendment.submit()
        frappe.db.commit()
        # Transfers change counters, not what the order requires.
        after = self.ok(
            self.call("work_order", site=fx.SITE_A1, name=order.name), SCHEMA_WORK_ORDER_DETAIL
        )["work_order"]
        self.assertEqual(after["required_items_version"], detail["required_items_version"])

        key = new_key()
        payload = {
            "order": order.name,
            "order_version": fingerprint(order.name),
            "good_quantity": "10",
            "loss_quantity": "0",
            "uom": fx.UOM,
            "lot": None,
            "target_location": None,
            "material_policy": "as_configured_in_erp",
            "occurred_at": None,
            "deadline": deadline(),
        }
        api_key, api_secret = self.tokens[fx.USER_POST_A1]
        thread = RequestThread(
            self.site_name,
            API + "submit_command",
            http="POST",
            auth=f"token {api_key}:{api_secret}",
            body={"command": output_command(payload, key=key)},
        )
        thread.start()
        answer = thread.result()
        self.assertEqual(answer.status, 200, answer.body)
        self.assertEqual(answer.message["outcome"], "committed", answer.body)
        output_name = answer.message["receipt"]["result"]["stock_entry"]

        stock = self.call("wip_stock", site=fx.SITE_A1, warehouse=WIP_A1)
        page = self.ok(stock, SCHEMA_WIP_STOCK_PAGE)
        self.capture("wip_stock_page", stock)
        self.assertEqual(page["warehouse"], WIP_A1)
        held = {item["item_code"]: item for item in page["items"]}
        self.assertIn({"code": code, "quantity": "2"}, held[fx.RM_LOT_ITEM]["lots"])
        self.assertIsNone(held[fx.RM_ITEM]["lots"])
        codes = [item["item_code"] for item in page["items"]]
        self.assertEqual(codes, sorted(codes, key=str.casefold))
        # One item per page, bound to the warehouse.
        first = self.ok(
            self.call("wip_stock", site=fx.SITE_A1, warehouse=WIP_A1, page_size=1),
            SCHEMA_WIP_STOCK_PAGE,
        )
        self.assertEqual([item["item_code"] for item in first["items"]], codes[:1])
        if len(codes) > 1:
            second = self.ok(
                self.call(
                    "wip_stock",
                    site=fx.SITE_A1,
                    warehouse=WIP_A1,
                    page_size=1,
                    cursor=first["next_cursor"],
                ),
                SCHEMA_WIP_STOCK_PAGE,
            )
            self.assertEqual([item["item_code"] for item in second["items"]], codes[1:2])

        frappe.db.rollback()
        self.assertEqual(frappe.db.get_value("Work Order", order.name, "status"), "Completed")
        returned = make_stock_return_entry(order.name)
        returned.items = []
        returned.append(
            "items",
            {
                "item_code": fx.RM_LOT_ITEM,
                "qty": 2,
                "s_warehouse": WIP_A1,
                "t_warehouse": STORES,
                "uom": fx.UOM,
                "conversion_factor": 1,
                "use_serial_batch_fields": 1,
                "batch_no": code,
            },
        )
        returned.insert()
        returned.submit()
        frappe.db.commit()

        listed = self.call("stock_entries", site=fx.SITE_A1, order=order.name)
        page = self.ok(listed, SCHEMA_STOCK_ENTRY_PAGE)
        self.capture("stock_entry_page", listed)
        self.assertEqual((page["work_order"], page["next_cursor"]), (order.name, None))
        items = by_name(page)
        self.assertEqual(
            set(items), {transfer.name, plain.name, amendment.name, output_name, returned.name}
        )
        keys = [(item["version"], item["stock_entry"]) for item in page["items"]]
        self.assertEqual(keys, sorted(keys))

        moved = items[transfer.name]
        self.assertEqual(
            (moved["kind"], moved["erp_purpose"], moved["state"], moved["for_quantity"]),
            ("transfer_to_wip", "Material Transfer for Manufacture", "submitted", "0"),
        )
        self.assertIsNone(moved["finished_quantity"])
        self.assertIsNone(moved["receipt"])
        lot_row = next(row for row in moved["rows"] if row["item_code"] == fx.RM_LOT_ITEM)
        self.assertEqual(
            lot_row,
            {
                "row": 2,
                "item_code": fx.RM_LOT_ITEM,
                "quantity": "12",
                "stock_uom": fx.UOM,
                "role": "material",
                # Stores lies outside the site's subtree: withheld.
                "source": {"warehouse": None, "in_site": False},
                "target": {"warehouse": WIP_A1, "in_site": True},
                "lots": [{"code": code, "quantity": "12"}],
            },
        )
        untracked = next(row for row in moved["rows"] if row["item_code"] == fx.RM_ITEM)
        self.assertIsNone(untracked["lots"])

        self.assertEqual(
            (items[plain.name]["kind"], items[plain.name]["state"]), ("transfer", "cancelled")
        )
        self.assertEqual(items[plain.name]["amended_by"], amendment.name)
        self.assertEqual(items[amendment.name]["amended_from"], plain.name)
        self.assertEqual(items[amendment.name]["state"], "submitted")

        made = items[output_name]
        self.assertEqual(
            (made["kind"], made["finished_quantity"], made["process_loss_quantity"]),
            ("output", "10", "0"),
        )
        self.assertEqual(made["receipt"], {"key": key, "command_type": OUTPUT_COMMAND_TYPE})
        roles = {row["item_code"]: row for row in made["rows"]}
        self.assertEqual(roles[fx.MATERIAL_FG_ITEM]["role"], "finished")
        self.assertEqual(
            roles[fx.MATERIAL_FG_ITEM]["target"], {"warehouse": FG_A1, "in_site": True}
        )
        consumed = roles[fx.RM_LOT_ITEM]
        self.assertEqual((consumed["role"], consumed["quantity"]), ("material", "10"))
        self.assertEqual(consumed["source"], {"warehouse": WIP_A1, "in_site": True})
        self.assertEqual(lots_total(consumed), Decimal(10))

        back = items[returned.name]
        self.assertEqual(back["kind"], "return_from_wip")
        self.assertEqual(back["rows"][0]["lots"], [{"code": code, "quantity": "2"}])
        self.assertEqual(back["rows"][0]["target"], {"warehouse": None, "in_site": False})

        # The same entries one per page, in the same order, each once.
        paged = self.entries(order.name, page_size=1)
        self.assertEqual(
            [item["stock_entry"] for item in paged], [item["stock_entry"] for item in page["items"]]
        )
        # The lot left the WIP with the return.
        after_return = self.ok(
            self.call("wip_stock", site=fx.SITE_A1, warehouse=WIP_A1), SCHEMA_WIP_STOCK_PAGE
        )
        lots = [
            lot["code"]
            for item in after_return["items"]
            if item["item_code"] == fx.RM_LOT_ITEM
            for lot in item["lots"]
        ]
        self.assertNotIn(code, lots)

        # Cancelling the order's return still reports the lot it moved: ERPNext unlinks the row's
        # bundle and clears its batch, and the read finds the cancelled bundle on the row's leg.
        returned.reload()
        returned.cancel()
        row = frappe.get_doc("Stock Entry", returned.name).items[0]
        self.assertFalse(row.serial_and_batch_bundle or row.batch_no)
        cancelled = by_name(self.read_in_process(order.name))[returned.name]
        self.assertEqual((cancelled["kind"], cancelled["state"]), ("return_from_wip", "cancelled"))
        self.assertEqual(cancelled["rows"][0]["lots"], [{"code": code, "quantity": "2"}])

    def test_a_cancelled_entry_reports_the_lots_its_rows_moved(self):
        """ERPNext unlinks a row's bundle on cancel; the read still names the row's own leg."""
        order = self.material_order()
        code = lot_code()
        fx.receive_lot(fx.ALPHA, fx.RM_LOT_ITEM, "5", code)
        transfer = fx.stock_entry(
            fx.ALPHA,
            "Material Transfer for Manufacture",
            [(fx.RM_LOT_ITEM, "5", STORES, WIP_A1, code)],
            work_order=order.name,
        )
        back = fx.stock_entry(
            fx.ALPHA, "Material Transfer", [(fx.RM_LOT_ITEM, "2", WIP_A1, STORES, code)], order.name
        )
        submitted = by_name(self.read_in_process(order.name))
        back.cancel()
        transfer.cancel()
        for entry in (transfer, back):
            row = frappe.get_doc("Stock Entry", entry.name).items[0]
            self.assertFalse(row.serial_and_batch_bundle or row.batch_no)

        cancelled = by_name(self.read_in_process(order.name))
        for entry, quantity in ((transfer, "5"), (back, "2")):
            with self.subTest(entry=entry.name):
                lots = [{"code": code, "quantity": quantity}]
                self.assertEqual(submitted[entry.name]["state"], "submitted")
                self.assertEqual(submitted[entry.name]["rows"][0]["lots"], lots)
                self.assertEqual(cancelled[entry.name]["state"], "cancelled")
                self.assertEqual(cancelled[entry.name]["rows"][0]["lots"], lots)

        # A second bundle on the row's leg is refused, never summed or chosen.
        bundle = frappe.get_doc(
            "Serial and Batch Bundle",
            frappe.db.get_value(
                "Serial and Batch Bundle",
                {"voucher_no": transfer.name, "type_of_transaction": "Outward"},
                "name",
            ),
        )
        copy = frappe.copy_doc(bundle)
        copy.voucher_no = transfer.name
        copy.voucher_detail_no = bundle.voucher_detail_no
        copy.docstatus = 2
        copy.db_insert()
        with self.assertRaises(reads.ContractDataError):
            self.read_in_process(order.name)

    def test_two_rows_with_one_number_are_refused_not_merged(self):
        """Frappe keeps an explicit idx: two rows of one number would lose one row if grouped."""
        order = self.material_order()
        entry = frappe.get_doc(
            {
                "doctype": "Stock Entry",
                "stock_entry_type": "Material Transfer",
                "purpose": "Material Transfer",
                "company": fx.ALPHA.name,
                "work_order": order.name,
                "items": [
                    {
                        "idx": 1,
                        "item_code": item_code,
                        "qty": 1,
                        "s_warehouse": STORES,
                        "t_warehouse": WIP_A1,
                        "uom": fx.UOM,
                        "conversion_factor": 1,
                    }
                    for item_code in (fx.RM_ITEM, fx.RM_ITEM)
                ],
            }
        )
        entry.insert()
        entry.submit()
        self.assertEqual([row.idx for row in entry.reload().items], [1, 1])
        with self.assertRaises(reads.ContractDataError):
            self.read_in_process(order.name)

    # Access -----------------------------------------------------------------------------------

    def test_the_reads_answer_only_operators_of_the_site_and_its_orders(self):
        order = self.material_order()
        draft = self.material_order(submit=False)
        other = fx.make_work_order(fx.SITE_A2, item=fx.MATERIAL_FG_ITEM)
        frappe.db.commit()
        for method, params in (
            ("stock_entries", {"site": fx.SITE_A1, "order": order.name}),
            ("wip_stock", {"site": fx.SITE_A1, "warehouse": WIP_A1}),
        ):
            with self.subTest(method=method):
                self.assertEqual(self.call(method, **params).status, 200)
                # The Reader role alone, and an operator of another site.
                self.assertEqual(self.call(method, user=fx.USER_A1, **params).status, 403)
                self.assertEqual(self.call(method, user=fx.USER_OP_B1, **params).status, 403)
                self.assertEqual(self.call(method, http="POST", **params).status, 403)
                smuggled = self.call(method, **params, cmd="frappe.client.get_list")
                self.assertEqual(smuggled.status, 403)
        for name in ("", "NX-NO-SUCH-ORDER", draft.name, other.name, order.name.lower(), "A\x00"):
            with self.subTest(order=name):
                answer = self.call("stock_entries", site=fx.SITE_A1, order=name)
                self.assertEqual((answer.status, answer.exc_type), (404, "DoesNotExistError"))
        for warehouse in (STORES, FG_A1, WIP_A2, WIP_A1.lower(), "", "NX no such warehouse"):
            with self.subTest(warehouse=warehouse):
                answer = self.call("wip_stock", site=fx.SITE_A1, warehouse=warehouse)
                self.assertEqual((answer.status, answer.exc_type), (404, "DoesNotExistError"))
        another = self.material_order()
        frappe.db.commit()
        foreign = stock_reads.ser.encode_scoped_cursor(
            "stock_entries", fx.SITE_A1, another.name, "X", "2026-01-01 00:00:00.000000"
        )
        for cursor in ("!!!", foreign):
            with self.subTest(cursor=cursor):
                answer = self.call(
                    "stock_entries", site=fx.SITE_A1, order=order.name, cursor=cursor
                )
                self.assertEqual((answer.status, answer.exc_type), (417, "ValidationError"))
        answer = self.call("wip_stock", site=fx.SITE_A1, warehouse=WIP_A1, cursor=foreign)
        self.assertEqual((answer.status, answer.exc_type), (417, "ValidationError"))
        answer = self.call("stock_entries", site=fx.SITE_A1, order=order.name, page_size=201)
        self.assertEqual((answer.status, answer.exc_type), (417, "ValidationError"))

    # Rules, read in-process -------------------------------------------------------------------

    def test_neutral_kinds(self):
        cases = {
            ("Material Transfer for Manufacture", 0): "transfer_to_wip",
            ("Material Transfer for Manufacture", 1): "return_from_wip",
            ("Material Consumption for Manufacture", 0): "consumption",
            ("Manufacture", 0): "output",
            ("Material Transfer", 0): "transfer",
            ("Material Issue", 0): "other",
            ("Disassemble", 0): "other",
            (None, 0): "other",
        }
        for (purpose, is_return), expected in cases.items():
            with self.subTest(purpose=purpose, is_return=is_return):
                self.assertEqual(stock_reads.kind(purpose, is_return), expected)

    def test_rows_outside_the_site_and_amendments_of_other_orders_are_withheld(self):
        first, second = self.material_order(), self.material_order()
        # A plain transfer naming the order between two warehouses outside the site: another
        # site's WIP of the same Company, and the Company's Stores.
        outside = fx.stock_entry(
            fx.ALPHA, "Material Transfer", [(fx.RM_ITEM, "1", STORES, WIP_A2, None)], first.name
        )
        outside.cancel()
        # An amendment that names the other order: neither side discloses the link.
        moved = fx.stock_entry(
            fx.ALPHA, "Material Transfer", [(fx.RM_ITEM, "1", STORES, WIP_A1, None)], second.name
        )
        frappe.db.set_value("Stock Entry", moved.name, "amended_from", outside.name)
        items = by_name(self.read_in_process(first.name))
        row = items[outside.name]["rows"][0]
        self.assertEqual(row["source"], {"warehouse": None, "in_site": False})
        self.assertEqual(row["target"], {"warehouse": None, "in_site": False})
        self.assertIsNone(items[outside.name]["amended_by"])
        self.assertEqual(items[outside.name]["state"], "cancelled")
        other = by_name(self.read_in_process(second.name))
        self.assertIsNone(other[moved.name]["amended_from"])
        self.assertNotIn(outside.name, other)
        # Drafts are never listed.
        draft = frappe.get_doc(
            {
                "doctype": "Stock Entry",
                "stock_entry_type": "Material Transfer",
                "company": fx.ALPHA.name,
                "work_order": first.name,
                "items": [
                    {
                        "item_code": fx.RM_ITEM,
                        "qty": 1,
                        "s_warehouse": STORES,
                        "t_warehouse": WIP_A1,
                    }
                ],
            }
        ).insert()
        self.assertNotIn(draft.name, by_name(self.read_in_process(first.name)))

    def test_a_receipt_is_reported_only_when_a_committed_receipt_of_the_site_names_the_entry(self):
        order = self.material_order()

        def entry(purpose):
            return fx.stock_entry(
                fx.ALPHA,
                purpose,
                [(fx.RM_ITEM, "1", STORES, WIP_A1, None)],
                order.name,
                remarks="placeholder",
            ).name

        def receipt(site_id, status, command_type, names):
            key = new_key()
            refs = json.dumps([{"doctype": "Stock Entry", "name": name} for name in names])
            frappe.db.sql(
                f"""
                insert into `tab{RECEIPT_DOCTYPE}`
                    (name, site_id, status, command_type, native_refs, creation, modified)
                values (%s, %s, %s, %s, %s, %s, %s)
                """,
                (key, site_id, status, command_type, refs, now_datetime(), now_datetime()),
            )
            return key

        to_wip, plain = "Material Transfer for Manufacture", "Material Transfer"
        transfer, back = TRANSFER_COMMAND_TYPE, RETURN_COMMAND_TYPE
        cases = (
            # purpose, site, status, command type, names the entry, remarks, reported
            (to_wip, fx.SITE_A1, "committed", transfer, True, transfer, True),
            (plain, fx.SITE_A1, "committed", back, True, back, True),  # expired to quarantine
            (to_wip, fx.SITE_B1, "committed", transfer, True, transfer, False),  # other site
            (to_wip, fx.SITE_A1, "rejected", transfer, True, transfer, False),  # not committed
            (to_wip, fx.SITE_A1, "committed", OUTPUT_COMMAND_TYPE, True, transfer, False),  # type
            (to_wip, fx.SITE_A1, "committed", transfer, False, transfer, False),  # names another
            (to_wip, fx.SITE_A1, "committed", transfer, True, None, False),  # no prefix
            (plain, fx.SITE_A1, "committed", transfer, True, transfer, False),  # kind not posted
        )
        # The entries' names are known only after insert: insert first, then the receipts.
        names = [entry(case[0]) for case in cases]
        expected = {}
        for name, (_, site_id, status, command_type, refs, prefix, reported) in zip(
            names, cases, strict=True
        ):
            key = receipt(site_id, status, command_type, [name] if refs else [names[0]])
            words = REMARKS_PREFIXES[prefix] if prefix else "Remarks for"
            frappe.db.set_value("Stock Entry", name, "remarks", f"{words} {key}; posted.")
            expected[name] = {"key": key, "command_type": command_type} if reported else None
        items = by_name(self.read_in_process(order.name))
        for name in names:
            with self.subTest(entry=name, kind=items[name]["kind"]):
                self.assertEqual(items[name]["receipt"], expected[name])
        # Remarks text is never part of the read.
        self.assertNotIn("remarks", json.dumps(items))

    def test_the_required_items_version_follows_required_quantities_and_item_tracking(self):
        order = self.material_order()

        def version():
            with self.set_user(fx.USER_OP_A1):
                detail = v1.work_order(site=fx.SITE_A1, name=order.name)
            self.assert_contract(detail, SCHEMA_WORK_ORDER_DETAIL)
            return detail["work_order"]["required_items_version"]

        base = version()
        row = next(item for item in order.required_items if item.item_code == fx.RM_ITEM)
        frappe.db.set_value("Work Order Item", row.name, "transferred_qty", 3)
        self.assertEqual(version(), base)
        frappe.db.set_value("Work Order Item", row.name, "required_qty", 21)
        edited = version()
        self.assertNotEqual(edited, base)
        frappe.db.set_value("Item", fx.RM_ITEM, "has_expiry_date", 1)
        tracked = version()
        self.assertNotEqual(tracked, edited)
        # The read's version is ri1 over the stored rows, as published.
        self.assertEqual(ri.of_rows(reads._required_item_rows(order.name)), tracked)

    def test_the_settings_facts_material_recording_needs(self):
        with self.set_user(fx.USER_OP_A1):
            settings = v1.capabilities()["erp_settings"]
        for member in ("per_bom_component_check", "continuous_consumption"):
            self.assertIsInstance(settings[member], bool)
        frappe.db.set_single_value(SETTINGS, "transfer_extra_materials_percentage", "12.5")
        frappe.db.set_single_value(SETTINGS, "validate_components_quantities_per_bom", 1)
        frappe.db.set_single_value(SETTINGS, "material_consumption", 1)
        frappe.db.set_single_value(SETTINGS, "get_rm_cost_from_consumption_entry", 1)
        with self.set_user(fx.USER_OP_A1):
            settings = v1.capabilities()["erp_settings"]
        self.assertEqual(
            {
                member: settings[member]
                for member in (
                    "extra_transfer_percentage",
                    "per_bom_component_check",
                    "continuous_consumption",
                    "cost_from_consumption_entries",
                )
            },
            {
                "extra_transfer_percentage": "12.5",
                "per_bom_component_check": True,
                "continuous_consumption": True,
                "cost_from_consumption_entries": True,
            },
        )
        self.assertEqual(CONTRACT_VERSION, "0.7.0-draft")
