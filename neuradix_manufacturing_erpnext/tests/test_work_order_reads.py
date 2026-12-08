"""Real Frappe/ERPNext tests of the Work Order read contract: DTOs, pagination and changes."""

import datetime as dt
from decimal import Decimal
from zoneinfo import ZoneInfo

import frappe
from frappe.utils import get_system_timezone

from neuradix_manufacturing_erpnext.api import v1
from neuradix_manufacturing_erpnext.integration import fingerprint as fp
from neuradix_manufacturing_erpnext.integration.constants import (
    SCHEMA_CAPABILITIES,
    SCHEMA_WORK_ORDER_DELETION_PAGE,
    SCHEMA_WORK_ORDER_DETAIL,
    SCHEMA_WORK_ORDER_PAGE,
)
from neuradix_manufacturing_erpnext.integration.work_orders import (
    ContractDataError,
    reads_share_one_snapshot,
)
from neuradix_manufacturing_erpnext.tests import fixtures as fx
from neuradix_manufacturing_erpnext.tests.base import RealSiteTestCase

FUTURE = dt.datetime(2099, 1, 1, 0, 0, 0)


def erp_instant(naive):
    """RFC 3339 string for a naive ERP wall-clock value in the site's system time zone."""
    return naive.replace(tzinfo=ZoneInfo(get_system_timezone())).isoformat()


def db_decimal(doctype, name, column):
    """Stored DECIMAL text, normalized independently of the serializer under test."""
    text = frappe.db.sql(
        f"select CAST(`{column}` AS CHAR) from `tab{doctype}` where name = %s", name
    )[0][0]
    value = Decimal(text)
    return "0" if value == 0 else format(value.normalize(), "f")


class TestWorkOrderDtos(RealSiteTestCase):
    def test_list_page_matches_contract_and_scope(self):
        before = frappe.utils.now_datetime() - dt.timedelta(seconds=1)
        a1 = fx.make_work_order(fx.SITE_A1)
        skip = fx.make_work_order(fx.SITE_A1, skip_transfer=True)
        a2 = fx.make_work_order(fx.SITE_A2)
        with self.set_user(fx.USER_A1):
            page = v1.work_orders(site=fx.SITE_A1, modified_since=erp_instant(before))
        self.assert_contract(page, SCHEMA_WORK_ORDER_PAGE)
        names = [item["name"] for item in page["items"]]
        self.assertIn(a1.name, names)
        self.assertIn(skip.name, names, "an empty WIP warehouse stays in scope")
        self.assertNotIn(a2.name, names)
        self.assertEqual(page["site"]["site_id"], fx.SITE_A1)
        self.assertEqual(page["site"]["company"], fx.ALPHA.name)
        self.assertEqual(page["source"]["erp_time_zone"], get_system_timezone())
        self.assertEqual(page["source"]["instance"], frappe.local.site)
        item = next(item for item in page["items"] if item["name"] == skip.name)
        self.assertIsNone(item["warehouses"]["wip"])

    def test_detail_values_are_exact_and_labelled_as_erp_time(self):
        order = fx.make_work_order(fx.SITE_A1, qty="12.5")
        with self.set_user(fx.USER_A1):
            payload = v1.work_order(site=fx.SITE_A1, name=order.name)
        self.assert_contract(payload, SCHEMA_WORK_ORDER_DETAIL)
        wo = payload["work_order"]
        order.reload()
        self.assertEqual(wo["lifecycle"], "submitted")
        self.assertEqual(wo["status"], "not_started")
        self.assertEqual(wo["erp_status"], "Not Started")
        self.assertEqual(wo["quantities"]["planned"], "12.5")
        self.assertEqual(wo["quantities"]["produced"], "0")
        self.assertEqual(wo["stock_uom"], fx.UOM)
        self.assertEqual(wo["bom_no"], order.bom_no)
        self.assertEqual(wo["production_item"]["item_code"], fx.FG_ITEM)
        self.assertEqual(wo["warehouses"]["source"], fx.ALPHA.warehouse("Stores"))
        self.assertEqual(wo["version"], order.modified.strftime("%Y-%m-%d %H:%M:%S.%f"))
        zone = ZoneInfo(get_system_timezone())
        expected_start = order.planned_start_date.replace(tzinfo=zone)
        self.assertEqual(dt.datetime.fromisoformat(wo["planned_start_at"]), expected_start)
        self.assertEqual(wo["planned_start_at"][-6:], expected_start.isoformat()[-6:])
        [material] = wo["required_items"]
        self.assertEqual(material["item_code"], fx.RM_ITEM)
        self.assertEqual(material["quantities"]["required"], "28.125")
        stored = db_decimal("Work Order Item", order.required_items[0].name, "required_qty")
        self.assertEqual(material["quantities"]["required"], stored)
        [operation] = wo["operations"]
        self.assertEqual(operation["operation"], fx.OPERATION)
        self.assertEqual(operation["status"], "pending")
        stored = db_decimal("Work Order Operation", order.operations[0].name, "time_in_mins")
        self.assertEqual(operation["planned_minutes"], stored)

    def test_decimal_values_keep_every_stored_digit(self):
        order = fx.make_work_order(fx.SITE_A1, qty="12.5")
        frappe.db.sql(
            "update `tabWork Order` set qty = %s where name = %s",
            ("123456789012.123456789", order.name),
        )
        with self.set_user(fx.USER_A1):
            wo = v1.work_order(site=fx.SITE_A1, name=order.name)["work_order"]
        # A float round-trip would print 123456789012.12346.
        self.assertEqual(wo["quantities"]["planned"], "123456789012.123456789")

    def test_stored_values_outside_the_contract_fail_the_request(self):
        order = fx.make_work_order(fx.SITE_A1)
        frappe.db.sql("update `tabWork Order` set qty = -1 where name = %s", order.name)
        with self.set_user(fx.USER_A1):
            with self.assertRaises(ContractDataError) as failed:
                v1.work_order(site=fx.SITE_A1, name=order.name)
            self.assertIn(order.name, str(failed.exception))
            with self.assertRaises(ContractDataError):
                self.list_names(fx.USER_A1, fx.SITE_A1)

    def test_amendment_source_outside_the_site_is_not_disclosed(self):
        original = fx.make_work_order(fx.SITE_A2)
        original.cancel()
        amended = frappe.copy_doc(original)
        amended.docstatus = 0
        amended.amended_from = original.name
        amended.wip_warehouse = fx.site_warehouse(fx.SITE_A1, fx.WIP)
        amended.fg_warehouse = fx.site_warehouse(fx.SITE_A1, fx.FG)
        amended.insert()
        amended.submit()
        with self.set_user(fx.USER_A1):
            detail = v1.work_order(site=fx.SITE_A1, name=amended.name)["work_order"]
        self.assertIsNone(detail["amended_from"])
        with self.set_user(fx.USER_MULTI):
            source = v1.work_order(site=fx.SITE_A2, name=original.name)["work_order"]
        self.assertEqual(source["lifecycle"], "cancelled")

    def test_bom_change_through_amendment_is_visible(self):
        original = fx.make_work_order(fx.SITE_A1)
        original.cancel()
        amended = frappe.copy_doc(original)
        amended.docstatus = 0
        amended.amended_from = original.name
        amended.bom_no = fx.boms(fx.ALPHA)[1]
        amended.get_items_and_operations_from_bom()
        for row in amended.required_items:
            row.source_warehouse = fx.ALPHA.warehouse("Stores")
        amended.insert()
        amended.submit()
        with self.set_user(fx.USER_A1):
            old = v1.work_order(site=fx.SITE_A1, name=original.name)["work_order"]
            new = v1.work_order(site=fx.SITE_A1, name=amended.name)["work_order"]
        self.assertEqual(old["lifecycle"], "cancelled")
        self.assertEqual(old["status"], "cancelled")
        self.assertEqual(new["amended_from"], original.name)
        self.assertNotEqual(new["bom_no"], old["bom_no"])
        self.assertEqual(
            {row["item_code"] for row in new["required_items"]}, {fx.RM_ITEM, fx.RM_ITEM_2}
        )


class TestOutputRecordingFacts(RealSiteTestCase):
    """Detail members EN-03 needs (ADR-0010): fingerprint, loss, basis, item and plan row."""

    def detail(self, order):
        with self.set_user(fx.USER_A1):
            payload = v1.work_order(site=fx.SITE_A1, name=order)
        self.assert_contract(payload, SCHEMA_WORK_ORDER_DETAIL)
        return payload["work_order"]

    def set_manufacturing_setting(self, field, value):
        frappe.db.set_single_value("Manufacturing Settings", field, value)
        self.addCleanup(frappe.clear_document_cache, "Manufacturing Settings")

    def test_fingerprint_and_facts_of_a_plain_order(self):
        order = fx.make_work_order(fx.SITE_A1, qty="12.5")
        order.reload()
        wo = self.detail(order.name)
        expected = fp.fingerprint(
            {
                "name": order.name,
                "creation": order.creation.strftime("%Y-%m-%d %H:%M:%S.%f"),
                "company": order.company,
                "production_item": order.production_item,
                "bom_no": order.bom_no,
                "use_multi_level_bom": bool(order.use_multi_level_bom),
                "qty": "12.5",
                "stock_uom": order.stock_uom,
                "source_warehouse": order.source_warehouse,
                "wip_warehouse": order.wip_warehouse,
                "fg_warehouse": order.fg_warehouse,
                "scrap_warehouse": order.scrap_warehouse or None,
                "from_wip_warehouse": False,
                "skip_transfer": False,
                "transfer_material_against": "Work Order",
                "track_semi_finished_goods": False,
                "has_batch_no": False,
                "has_serial_no": False,
            }
        )
        self.assertEqual(wo["fingerprint"], expected)
        self.assertEqual(wo["created_at"], erp_instant(order.creation))
        self.assertFalse(wo["from_wip_warehouse"])
        self.assertFalse(wo["track_semi_finished_goods"])
        self.assertEqual(wo["backflush_basis"], "bom")
        self.assertEqual(wo["bom_process_loss_percentage"], "0")
        self.assertFalse(wo["stock_uom_whole_number"])
        self.assertEqual(
            wo["item_settings"],
            {
                "has_batch_no": False,
                "has_serial_no": False,
                "create_new_batch": False,
                "has_expiry_date": False,
                "shelf_life_in_days": 0,
            },
        )
        self.assertIsNone(wo["plan_row"])

    def test_fingerprint_ignores_counters_and_status_but_not_identity(self):
        order = fx.make_work_order(fx.SITE_A1)
        before = self.detail(order.name)
        frappe.db.sql(
            "update `tabWork Order` set produced_qty = 3, process_loss_qty = 1 where name = %s",
            order.name,
        )
        fx.stop(order.name)
        after = self.detail(order.name)
        self.assertNotEqual(after["version"], before["version"])
        self.assertEqual(after["status"], "stopped")
        self.assertEqual(after["fingerprint"], before["fingerprint"])
        for column, value in (
            ("creation", "2001-01-01 00:00:00.000001"),  # a reused name: another creation
            ("fg_warehouse", fx.site_warehouse(fx.SITE_A1, fx.WIP)),
            ("qty", "12.500000001"),
            ("skip_transfer", 1),
        ):
            with self.subTest(column=column):
                original = frappe.db.get_value("Work Order", order.name, column)
                frappe.db.sql(
                    f"update `tabWork Order` set `{column}` = %s where name = %s",
                    (value, order.name),
                )
                self.assertNotEqual(self.detail(order.name)["fingerprint"], before["fingerprint"])
                frappe.db.sql(
                    f"update `tabWork Order` set `{column}` = %s where name = %s",
                    (original, order.name),
                )
                self.assertEqual(self.detail(order.name)["fingerprint"], after["fingerprint"])

    def test_bom_loss_and_backflush_basis_follow_the_bom_then_the_site(self):
        order = fx.make_work_order(fx.SITE_A1)
        self.set_manufacturing_setting(
            "backflush_raw_materials_based_on", "Material Transferred for Manufacture"
        )
        self.assertEqual(self.detail(order.name)["backflush_basis"], "material_transferred")
        frappe.db.sql(
            "update `tabBOM` set backflush_based_on = 'BOM', process_loss_percentage = 2.5 "
            "where name = %s",
            order.bom_no,
        )
        wo = self.detail(order.name)
        self.assertEqual(wo["backflush_basis"], "bom")
        self.assertEqual(wo["bom_process_loss_percentage"], "2.5")

    def test_item_settings_are_read_live_beside_the_orders_own_flags(self):
        order = fx.make_work_order(fx.SITE_A1)
        frappe.db.sql(
            "update `tabItem` set has_batch_no = 1, create_new_batch = 1, has_expiry_date = 1, "
            "shelf_life_in_days = 30 where name = %s",
            fx.FG_ITEM,
        )
        frappe.db.sql("update `tabUOM` set must_be_whole_number = 1 where name = %s", fx.UOM)
        wo = self.detail(order.name)
        self.assertFalse(wo["has_batch_no"], "the order keeps the flag it was made with")
        self.assertEqual(
            wo["item_settings"],
            {
                "has_batch_no": True,
                "has_serial_no": False,
                "create_new_batch": True,
                "has_expiry_date": True,
                "shelf_life_in_days": 30,
            },
        )
        self.assertTrue(wo["stock_uom_whole_number"])

    def test_plan_row_headroom_counts_the_rows_other_orders(self):
        _plan, row, (first, second) = fx.make_plan_orders(fx.SITE_A1, "10", ("6", "4"))
        wo = self.detail(first.name)
        self.assertEqual(
            wo["plan_row"],
            {
                "row_type": "production_plan_item",
                "row": row,
                "planned": "10",
                "process_loss_percentage": "0",
                "maximum_for_order": "6",
                "remaining": "6",
            },
        )
        self.assertEqual(self.detail(second.name)["plan_row"]["maximum_for_order"], "4")
        self.set_manufacturing_setting("overproduction_percentage_for_work_order", 10)
        frappe.db.sql("update `tabWork Order` set produced_qty = 2 where name = %s", first.name)
        plan_row = self.detail(first.name)["plan_row"]
        self.assertEqual((plan_row["maximum_for_order"], plan_row["remaining"]), ("7", "5"))
        frappe.db.sql(
            "update `tabWork Order` set production_plan_item = NULL where name = %s", first.name
        )
        self.assertEqual(
            self.detail(first.name)["plan_row"],
            {
                "row_type": None,
                "row": None,
                "planned": None,
                "process_loss_percentage": None,
                "maximum_for_order": "0",
                "remaining": "0",
            },
        )

    def withheld(self, row, row_type="production_plan_item"):
        return {
            "row_type": row_type,
            "row": row,
            "planned": None,
            "process_loss_percentage": None,
            "maximum_for_order": None,
            "remaining": None,
        }

    def test_plan_row_quantities_are_withheld_while_another_site_shares_the_row(self):
        # ERPNext counts every order on the row, whatever its Company or warehouses: the row's
        # quantities would disclose the other site's order.
        plan, row, (first,) = fx.make_plan_orders(fx.SITE_A1, "10", ("6",))
        self.assertEqual(self.detail(first.name)["plan_row"]["maximum_for_order"], "10")
        other = fx.make_work_order(
            fx.SITE_A2, qty="4", submit=False, production_plan=plan.name, production_plan_item=row
        )
        self.assertEqual(self.detail(first.name)["plan_row"], self.withheld(row), "draft")
        other.submit()
        self.assertEqual(self.detail(first.name)["plan_row"], self.withheld(row), "submitted")
        other.cancel()
        plan_row = self.detail(first.name)["plan_row"]
        self.assertEqual((plan_row["maximum_for_order"], plan_row["remaining"]), ("10", "10"))
        # An order spanning two sites belongs to neither: it is outside this one too.
        spanning = fx.make_work_order(
            fx.SITE_A1, qty="2", submit=False, production_plan=plan.name, production_plan_item=row
        )
        frappe.db.sql(
            "update `tabWork Order` set wip_warehouse = %s where name = %s",
            (fx.site_warehouse(fx.SITE_A2, fx.WIP), spanning.name),
        )
        self.assertEqual(self.detail(first.name)["plan_row"], self.withheld(row), "spanning")

    def test_plan_row_quantities_are_withheld_for_another_companys_plan(self):
        # Only a script or the API can point an order at another Company's plan.
        plan, row, _orders = fx.make_plan_orders(fx.SITE_B1, "10", ())
        order = fx.make_work_order(fx.SITE_A1, qty="5")
        frappe.db.sql(
            "update `tabWork Order` set production_plan = %s, production_plan_item = %s "
            "where name = %s",
            (plan.name, row, order.name),
        )
        # Only the plan's Company differs: the row names this site's warehouse.
        frappe.db.sql(
            "update `tabProduction Plan Item` set warehouse = %s where name = %s",
            (fx.site_warehouse(fx.SITE_A1, fx.FG), row),
        )
        self.assertEqual(self.detail(order.name)["plan_row"], self.withheld(row))

    def test_plan_row_quantities_are_withheld_when_the_row_names_another_sites_warehouse(self):
        # A plan row for another site's warehouse discloses that site's planned quantity.
        _plan, row, (order,) = fx.make_plan_orders(fx.SITE_A1, "10", ("6",))
        for warehouse, known in ((fx.site_warehouse(fx.SITE_A2, fx.FG), False), (None, True)):
            with self.subTest(warehouse=warehouse):
                frappe.db.sql(
                    "update `tabProduction Plan Item` set warehouse = %s where name = %s",
                    (warehouse, row),
                )
                plan_row = self.detail(order.name)["plan_row"]
                if known:
                    self.assertEqual(plan_row["planned"], "10")  # a row without one names no site
                else:
                    self.assertEqual(plan_row, self.withheld(row))

    def test_sub_assembly_row_quantities_are_withheld_while_another_site_shares_the_row(self):
        company, _plant = fx.SITES[fx.SITE_A1]
        plan = frappe.get_doc(
            {
                "doctype": "Production Plan",
                "company": company.name,
                "get_items_from": "",
                "posting_date": frappe.utils.nowdate(),
            }
        )
        warehouse = fx.site_warehouse(fx.SITE_A1, fx.FG)
        bom = fx.boms(company)[0]
        plan.append(
            "po_items",
            {
                "item_code": fx.FG_ITEM,
                "bom_no": bom,
                "planned_qty": 10,
                "warehouse": warehouse,
                "stock_uom": fx.UOM,
            },
        )
        plan.append(
            "sub_assembly_items",
            {
                "production_item": fx.FG_ITEM,
                "bom_no": bom,
                "qty": 10,
                "fg_warehouse": warehouse,
                "stock_uom": fx.UOM,
                "schedule_date": frappe.utils.nowdate(),
            },
        )
        plan.insert()
        row = plan.sub_assembly_items[0].name
        point = (
            "update `tabWork Order` set production_plan = %s, "
            "production_plan_sub_assembly_item = %s where name = %s"
        )
        order = fx.make_work_order(fx.SITE_A1, qty="4")
        frappe.db.sql(point, (plan.name, row, order.name))
        plan_row = self.detail(order.name)["plan_row"]
        self.assertEqual(
            (plan_row["row_type"], plan_row["row"], plan_row["planned"]),
            ("sub_assembly_item", row, "10"),
        )
        other = fx.make_work_order(fx.SITE_A2, qty="3", submit=False)
        frappe.db.sql(point, (plan.name, row, other.name))
        self.assertEqual(
            self.detail(order.name)["plan_row"], self.withheld(row, "sub_assembly_item")
        )

    def test_plan_row_quantities_need_one_read_snapshot(self):
        _plan, row, (order,) = fx.make_plan_orders(fx.SITE_A1, "10", ("6",))
        self.assertEqual(self.detail(order.name)["plan_row"]["planned"], "10")
        frappe.db.sql("SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED")
        try:
            self.assertEqual(self.detail(order.name)["plan_row"], self.withheld(row))
        finally:
            frappe.db.sql("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        self.assertEqual(self.detail(order.name)["plan_row"]["planned"], "10")
        for settings, one in (
            ({"autocommit": "OFF", "tx_isolation": "REPEATABLE-READ"}, True),
            ({"autocommit": "OFF", "transaction_isolation": "SERIALIZABLE"}, True),
            ({"autocommit": "ON", "tx_isolation": "REPEATABLE-READ"}, False),
            ({"autocommit": "OFF", "tx_isolation": "READ-COMMITTED"}, False),
            ({"autocommit": "OFF", "tx_isolation": "READ-UNCOMMITTED"}, False),
            ({"autocommit": "OFF"}, False),
            ({"tx_isolation": "REPEATABLE-READ"}, False),
        ):
            with self.subTest(settings=settings):
                self.assertIs(reads_share_one_snapshot(settings), one)

    def test_capabilities_report_an_odd_allowance_without_failing(self):
        def allowance():
            with self.set_user(fx.USER_A1):
                payload = v1.capabilities()
            self.assert_contract(payload, SCHEMA_CAPABILITIES)
            return payload["erp_settings"]["overproduction_allowance_percentage"]

        for stored, reported in (
            (100 / 3, "33.333333333"),  # stored as given: 33.333333333333336
            (12.5, "12.5"),
            (-5, None),  # the ERP form accepts a negative percentage
            (10**12, None),
            (0, "0"),
        ):
            with self.subTest(stored=stored):
                self.set_manufacturing_setting("overproduction_percentage_for_work_order", stored)
                self.assertEqual(allowance(), reported)


class TestPagination(RealSiteTestCase):
    def make_tied_orders(self):
        orders = [fx.make_work_order(fx.SITE_A1, qty=str(index + 1)) for index in range(5)]
        names = [order.name for order in orders]
        tie = FUTURE
        later = FUTURE + dt.timedelta(microseconds=1)
        fx.set_modified(names[:3], tie)
        fx.set_modified(names[3:], later)
        expected = sorted(names[:3]) + sorted(names[3:])
        return expected

    def test_keyset_pages_are_ordered_bounded_and_gapless_across_ties(self):
        expected = self.make_tied_orders()
        since = erp_instant(FUTURE - dt.timedelta(seconds=1))
        seen, cursor, sizes = [], None, []
        while True:
            params = {"site": fx.SITE_A1, "page_size": "2"}
            params.update({"cursor": cursor} if cursor else {"modified_since": since})
            with self.set_user(fx.USER_A1):
                page = v1.work_orders(**params)
            self.assert_contract(page, "neuradix.erpnext.work_order_page.v1")
            sizes.append(len(page["items"]))
            seen.extend(item["name"] for item in page["items"])
            cursor = page["next_cursor"]
            if not cursor:
                break
        self.assertEqual(seen, expected)
        self.assertEqual(sizes, [2, 2, 1])

    def test_page_size_default_and_bounds(self):
        with self.set_user(fx.USER_A1):
            self.assertEqual(v1.work_orders(site=fx.SITE_A1)["page_size"], 50)
            self.assertEqual(v1.work_orders(site=fx.SITE_A1, page_size="200")["page_size"], 200)
            for bad in (0, "0", 201, "201", "-1", "abc", "1.5", True, 1.5, "٣"):
                with self.subTest(page_size=bad), self.assertRaises(frappe.ValidationError):
                    v1.work_orders(site=fx.SITE_A1, page_size=bad)

    def test_cursor_and_since_validation(self):
        self.make_tied_orders()
        since = erp_instant(FUTURE - dt.timedelta(seconds=1))
        with self.set_user(fx.USER_A1):
            cursor = v1.work_orders(site=fx.SITE_A1, page_size=1, modified_since=since)[
                "next_cursor"
            ]
            deletion_cursor = cursor  # same token shape, but bound to a different method below
        self.assertTrue(cursor)
        invalid = {
            "garbage": {"cursor": "not-a-cursor"},
            "cursor plus since": {"cursor": cursor, "modified_since": since},
            "naive since": {"modified_since": "2099-01-01T00:00:00"},
            "date only": {"modified_since": "2099-01-01"},
        }
        for label, params in invalid.items():
            with self.subTest(case=label), self.set_user(fx.USER_A1):
                with self.assertRaises(frappe.ValidationError):
                    v1.work_orders(site=fx.SITE_A1, **params)
        with self.set_user(fx.USER_A1), self.assertRaises(frappe.ValidationError):
            v1.work_order_deletions(site=fx.SITE_A1, cursor=deletion_cursor)

    def test_cursor_is_bound_to_its_site(self):
        fx.make_work_order(fx.SITE_A2)
        fx.make_work_order(fx.SITE_A2)
        with self.set_user(fx.USER_MULTI):
            cursor = v1.work_orders(site=fx.SITE_A2, page_size=1)["next_cursor"]
            self.assertTrue(cursor)
            with self.assertRaises(frappe.ValidationError):
                v1.work_orders(site=fx.SITE_B1, cursor=cursor)


class TestChangesAndLifecycle(RealSiteTestCase):
    def pass_items(self, since):
        with self.set_user(fx.USER_A1):
            page = v1.work_orders(site=fx.SITE_A1, modified_since=since, page_size=200)
        self.assertIsNone(page["next_cursor"])
        return {item["name"]: item for item in page["items"]}

    def test_stopped_order_reappears_with_a_new_version(self):
        before = erp_instant(frappe.utils.now_datetime() - dt.timedelta(seconds=1))
        order = fx.make_work_order(fx.SITE_A1)
        unchanged = fx.make_work_order(fx.SITE_A1)
        first = self.pass_items(before)
        watermark = max(item["modified_at"] for item in first.values())
        fx.set_modified([unchanged.name], FUTURE - dt.timedelta(days=36500))
        fx.stop(order.name)
        second = self.pass_items(watermark)
        self.assertIn(order.name, second)
        self.assertNotIn(unchanged.name, second)
        self.assertEqual(second[order.name]["status"], "stopped")
        self.assertEqual(second[order.name]["lifecycle"], "submitted")
        self.assertNotEqual(second[order.name]["version"], first[order.name]["version"])

    def test_closed_and_cancelled_orders_are_listed(self):
        before = erp_instant(frappe.utils.now_datetime() - dt.timedelta(seconds=1))
        closed = fx.make_work_order(fx.SITE_A1)
        cancelled = fx.make_work_order(fx.SITE_A1)
        fx.close(closed.name)
        frappe.get_doc("Work Order", cancelled.name).cancel()
        items = self.pass_items(before)
        self.assertEqual(items[closed.name]["status"], "closed")
        self.assertEqual(items[closed.name]["lifecycle"], "submitted")
        self.assertEqual(items[cancelled.name]["status"], "cancelled")
        self.assertEqual(items[cancelled.name]["lifecycle"], "cancelled")

    def test_deletion_markers_are_site_scoped(self):
        before = erp_instant(frappe.utils.now_datetime() - dt.timedelta(seconds=1))
        a1 = fx.make_work_order(fx.SITE_A1)
        b1 = fx.make_work_order(fx.SITE_B1)
        draft = fx.make_work_order(fx.SITE_A1, submit=False)
        versions = {}
        for order in (a1, b1):
            doc = frappe.get_doc("Work Order", order.name)
            doc.cancel()
            versions[order.name] = frappe.db.get_value("Work Order", order.name, "modified")
            fx.delete_work_order(order.name)
        fx.delete_work_order(draft.name)
        with self.set_user(fx.USER_A1):
            page = v1.work_order_deletions(site=fx.SITE_A1, deleted_since=before)
        self.assert_contract(page, SCHEMA_WORK_ORDER_DELETION_PAGE)
        names = {item["name"]: item for item in page["items"]}
        self.assertIn(a1.name, names)
        self.assertNotIn(b1.name, names)
        self.assertNotIn(draft.name, names)
        self.assertEqual(names[a1.name]["last_lifecycle"], "cancelled")
        self.assertEqual(
            names[a1.name]["last_version"], versions[a1.name].strftime("%Y-%m-%d %H:%M:%S.%f")
        )
        with self.set_user(fx.USER_MULTI):
            beta = v1.work_order_deletions(site=fx.SITE_B1, deleted_since=before)
        self.assertEqual([item["name"] for item in beta["items"]], [b1.name])

    def test_restored_and_reused_names_keep_markers_version_safe(self):
        from frappe.core.doctype.deleted_document.deleted_document import restore

        before = erp_instant(frappe.utils.now_datetime() - dt.timedelta(seconds=1))
        reused = fx.make_work_order(fx.SITE_A1)
        reused.cancel()
        deleted_version = frappe.db.get_value("Work Order", reused.name, "modified")
        fx.delete_work_order(reused.name)
        replacement = fx.make_work_order(fx.SITE_A1)
        self.assertEqual(replacement.name, reused.name, "naming series reverted and reused")

        restored = fx.make_work_order(fx.SITE_A1)
        restored.cancel()
        fx.delete_work_order(restored.name)
        restore(
            frappe.db.get_value("Deleted Document", {"deleted_name": restored.name}), alert=False
        )
        # Frappe restores a cancelled order as a draft, which the API no longer exposes.
        self.assertEqual(frappe.db.get_value("Work Order", restored.name, "docstatus"), 0)

        with self.set_user(fx.USER_A1):
            markers = {
                item["name"]: item
                for item in v1.work_order_deletions(site=fx.SITE_A1, deleted_since=before)["items"]
            }
            live = v1.work_order(site=fx.SITE_A1, name=replacement.name)["work_order"]
        self.assertIn(restored.name, markers)
        marker = markers[reused.name]
        self.assertEqual(marker["last_version"], deleted_version.strftime("%Y-%m-%d %H:%M:%S.%f"))
        # A consumer applies a marker only to a stored version not newer than last_version.
        self.assertGreater(live["version"], marker["last_version"])

    def test_deletion_cursor_never_scans_other_scopes(self):
        before = erp_instant(frappe.utils.now_datetime() - dt.timedelta(seconds=1))
        a1 = fx.make_work_order(fx.SITE_A1)
        others = [fx.make_work_order(site) for site in (fx.SITE_B1, fx.SITE_A2, fx.SITE_B1)]
        for order in (a1, *others):
            frappe.get_doc("Work Order", order.name).cancel()
            fx.delete_work_order(order.name)
        with self.set_user(fx.USER_A1):
            page = v1.work_order_deletions(site=fx.SITE_A1, deleted_since=before, page_size=1)
        self.assertEqual([item["name"] for item in page["items"]], [a1.name])
        self.assertIsNone(page["next_cursor"], "later out-of-scope deletions must not be scanned")
