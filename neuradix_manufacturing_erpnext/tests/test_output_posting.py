"""Real HTTP tests of output posting (EN-03 increment 2, ADR-0010) on ERPNext v16.61.0.

Every request runs in its own thread through Frappe's WSGI application with API-key
authentication, as ``test_commands_http`` describes. The test site enables the test-only posting
configuration (``allow_tests`` and ``neuradix_enable_output_posting``). Orders, batches and stock
are committed because the request threads cannot see uncommitted rows; every order, key and lot
code is fresh, so tests do not depend on each other or on earlier runs.

Set ``NEURADIX_CONTRACT_CAPTURE_DIR`` to also write the observed responses.
"""

import datetime as dt
import json
import os
import threading
import time
import uuid
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.permissions import rights
from frappe.utils import add_days, flt, getdate, now_datetime, nowdate

from neuradix_manufacturing_erpnext.api import v1
from neuradix_manufacturing_erpnext.integration import fingerprint as fp
from neuradix_manufacturing_erpnext.integration import output_posting, output_read
from neuradix_manufacturing_erpnext.integration.constants import (
    CONTRACT_VERSION,
    INTEGRATION_ROLE,
    OUTPUT_COMMAND_TYPE,
    OUTPUT_PAYLOAD_SCHEMA,
    POSTER_ROLE,
    RECEIPT_DOCTYPE,
    SCHEMA_CAPABILITIES,
    SCHEMA_COMMAND_REQUEST,
    SCHEMA_COMMAND_RESULT,
    SCHEMA_PRODUCTION_OUTPUT,
)
from neuradix_manufacturing_erpnext.setup.install import (
    POSTER_RIGHTS,
    ensure_integration_access,
    permission_flags,
)
from neuradix_manufacturing_erpnext.tests import fixtures as fx
from neuradix_manufacturing_erpnext.tests import synthetic_operation as synthetic
from neuradix_manufacturing_erpnext.tests.base import RealSiteTestCase
from neuradix_manufacturing_erpnext.tests.test_commands_http import (
    API,
    RequestThread,
    new_key,
    rehash,
)

USERS = (fx.USER_POST_A1, fx.USER_POST_B1, fx.USER_POST_NO_OP, fx.USER_OP_A1, fx.USER_A1)
GLOBAL_SEARCH_QUEUE = "global_search_queue"
GATE_SECONDS = 20


def deadline(minutes=60):
    moment = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=minutes)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def lot(code=None, continues=False, production_date=None):
    return {
        "code": code or f"NXL-{uuid.uuid4().hex[:10].upper()}",
        "continues_existing": continues,
        "production_date": production_date or nowdate(),
    }


def output_command(payload, key=None, site=fx.SITE_A1, generation=1):
    command = {
        "schema": SCHEMA_COMMAND_REQUEST,
        "contract_version": CONTRACT_VERSION,
        "key": key or new_key(),
        "generation": generation,
        "site": site,
        "command_type": OUTPUT_COMMAND_TYPE,
        "payload_schema": OUTPUT_PAYLOAD_SCHEMA,
        "payload": payload,
        "origin": {
            "command_id": new_key(),
            "receipt_id": new_key(),
            "correlation_id": new_key(),
            "submitted_by": new_key(),
        },
    }
    return rehash(command)


def fingerprint(order_name):
    frappe.db.rollback()
    return fp.of_row(output_posting._order(order_name))


class TestOutputPosting(RealSiteTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        fx.ensure_posting_fixtures()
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

    def start(self, method, http, user=fx.USER_POST_A1, path=None, **kwargs):
        api_key, api_secret = self.tokens[user]
        return RequestThread(
            self.site_name,
            path or API + method,
            http=http,
            auth=f"token {api_key}:{api_secret}",
            **kwargs,
        )

    def call(self, method, http="GET", user=fx.USER_POST_A1, **kwargs):
        thread = self.start(method, http, user, **kwargs)
        thread.start()
        return thread.result()

    def start_post(self, command, user=fx.USER_POST_A1):
        thread = self.start("submit_command", "POST", user, body={"command": command})
        thread.start()
        return thread

    def post(self, command, user=fx.USER_POST_A1):
        return self.start_post(command, user).result()

    def read_output(self, key, site=fx.SITE_A1, user=fx.USER_POST_A1):
        return self.call("production_output", user=user, params={"site": site, "key": key})

    def capture(self, name, answer):
        self.captured[name] = {"status": answer.status, "body": answer.body}

    # Fixtures ---------------------------------------------------------------------------------

    def order(self, qty="10", item=fx.FG_ITEM, site=fx.SITE_A1, submit=True, **extra):
        # ALPHA's first FG_ITEM BOM has an operation; its second has none.
        bom_index = 2 if item == fx.FG_ITEM and fx.SITES[site][0] == fx.ALPHA else 1
        extra.setdefault("skip_transfer", True)
        wo = fx.make_work_order(
            site, qty=qty, item=item, bom_index=bom_index, submit=submit, **extra
        )
        frappe.db.commit()
        return wo.name

    def payload(self, order_name, good="2", loss="0", **members):
        payload = {
            "order": order_name,
            "order_version": members.pop("order_version", None) or fingerprint(order_name),
            "good_quantity": good,
            "loss_quantity": loss,
            "uom": fx.UOM,
            "lot": None,
            "target_location": None,
            "material_policy": "as_configured_in_erp",
            "occurred_at": "2026-12-08T09:30:00.123456+01:00",
            "deadline": deadline(),
        }
        payload.update(members)
        return payload

    def committed_setting(self, doctype, field, value, name=None):
        """Change a stored setting for the requests; restored exactly and committed afterwards."""
        if name is None:
            # The raw Singles row: writing None back would store a value ERPNext misreads.
            previous = frappe.db.sql(
                "select value from tabSingles where doctype = %s and field = %s", (doctype, field)
            )
            frappe.db.set_single_value(doctype, field, value)
            self.addCleanup(self._restore_single, doctype, field, previous)
        else:
            previous = frappe.db.get_value(doctype, name, field)
            frappe.db.set_value(doctype, name, field, value)
            self.addCleanup(self._restore_value, doctype, name, field, previous)
        frappe.db.commit()
        frappe.clear_cache(doctype=doctype)

    def _restore_single(self, doctype, field, previous):
        frappe.db.rollback()
        frappe.db.sql("delete from tabSingles where doctype = %s and field = %s", (doctype, field))
        if previous:
            frappe.db.sql(
                "insert into tabSingles (doctype, field, value) values (%s, %s, %s)",
                (doctype, field, previous[0][0]),
            )
        frappe.db.commit()
        frappe.clear_cache(doctype=doctype)

    def _restore_value(self, doctype, name, field, value):
        frappe.db.rollback()
        frappe.db.set_value(doctype, name, field, value)
        frappe.db.commit()
        frappe.clear_cache(doctype=doctype)

    # Assertions -------------------------------------------------------------------------------

    def committed(self, answer, replayed=False):
        self.assertEqual(answer.status, 200, answer.body)
        message = answer.message
        self.assert_contract(message, SCHEMA_COMMAND_RESULT)
        self.assertEqual((message["outcome"], message["replayed"]), ("committed", replayed))
        return message["receipt"]

    def rejected(self, answer, code):
        self.assertEqual(answer.status, 200, answer.body)
        message = answer.message
        self.assert_contract(message, SCHEMA_COMMAND_RESULT)
        self.assertEqual(
            (message["outcome"], message["receipt"]["rejection_code"]), ("rejected", code)
        )
        return message["receipt"]

    def error(self, answer, http_status, exc_type):
        self.assertEqual((answer.status, answer.exc_type), (http_status, exc_type), answer.body)

    def entries(self, order_name):
        frappe.db.rollback()
        return frappe.get_all(
            "Stock Entry",
            filters={"work_order": order_name, "purpose": "Manufacture"},
            fields=["name", "docstatus"],
        )

    def produced(self, order_name):
        frappe.db.rollback()
        return flt(frappe.db.get_value("Work Order", order_name, "produced_qty"))

    # Posting ----------------------------------------------------------------------------------

    def test_untracked_output_posts_in_the_principals_session_and_reads_back(self):
        order_name = self.order(qty="10")
        detail = self.call("work_order", params={"site": fx.SITE_A1, "name": order_name})
        self.assertEqual(detail.status, 200, detail.body)
        payload = self.payload(
            order_name, good="2", order_version=detail.message["work_order"]["fingerprint"]
        )
        command = output_command(payload)
        answer = self.post(command)
        receipt = self.committed(answer)
        self.capture("command_result_output_committed", answer)
        result = receipt["result"]
        entry_name = result["stock_entry"]
        self.assertEqual(receipt["native_refs"], [{"doctype": "Stock Entry", "name": entry_name}])
        self.assertEqual(
            (result["finished_quantity"], result["process_loss_quantity"], result["batch"]),
            ("2", "0", None),
        )
        self.assertEqual(result["target_warehouse"], fx.site_warehouse(fx.SITE_A1, fx.FG))
        frappe.db.rollback()
        entry = frappe.get_doc("Stock Entry", entry_name)
        self.assertEqual(
            (entry.docstatus, entry.purpose, entry.work_order, entry.owner),
            (1, "Manufacture", order_name, fx.USER_POST_A1),
        )
        self.assertFalse(entry.set_posting_time)
        self.assertEqual(getdate(entry.posting_date), getdate(nowdate()))
        self.assertIn(command["key"], entry.remarks)
        self.assertIn("2026-12-08T08:30:00.123456+00:00", entry.remarks)
        self.assertEqual(self.produced(order_name), 2)
        # Consumption follows the order's BOM (BOM 2: 2.25 and 0.125 per unit).
        consumed = {row.item_code: row.transfer_qty for row in entry.items if row.s_warehouse}
        self.assertEqual(consumed, {fx.RM_ITEM: 4.5, fx.RM_ITEM_2: 0.25})

        replay = self.post(command)
        self.assertEqual(self.committed(replay, replayed=True)["result"], result)
        self.assertEqual(len(self.entries(order_name)), 1)

        output = self.read_output(command["key"])
        self.assertEqual(output.status, 200, output.body)
        self.assert_contract(output.message, SCHEMA_PRODUCTION_OUTPUT)
        self.capture("production_output_submitted", output)
        state = output.message["output"]
        self.assertEqual(
            (state["state"], state["work_order"], state["finished_quantity"]),
            ("submitted", order_name, "2"),
        )
        self.assertEqual(state["posted_at"], result["posted_at"])

    def test_declared_loss_is_posted_exactly_and_consumption_covers_good_plus_loss(self):
        order_name = self.order(qty="10")
        answer = self.post(output_command(self.payload(order_name, good="3.5", loss="0.5")))
        result = self.committed(answer)["result"]
        self.assertEqual(
            (result["finished_quantity"], result["process_loss_quantity"]), ("3.5", "0.5")
        )
        frappe.db.rollback()
        entry = frappe.get_doc("Stock Entry", result["stock_entry"])
        self.assertEqual((entry.fg_completed_qty, entry.process_loss_qty), (4.0, 0.5))
        finished = [row for row in entry.items if row.is_finished_item]
        self.assertEqual([row.transfer_qty for row in finished], [3.5])
        consumed = {row.item_code: row.transfer_qty for row in entry.items if row.s_warehouse}
        self.assertEqual(consumed, {fx.RM_ITEM: 9.0, fx.RM_ITEM_2: 0.5})
        frappe.db.rollback()
        self.assertEqual(
            frappe.db.get_value("Work Order", order_name, ["produced_qty", "process_loss_qty"]),
            (3.5, 0.5),
        )

    def test_a_delayed_lot_keeps_its_physical_production_date(self):
        order_name = self.order(item=fx.LOT_ITEM)
        produced_on = add_days(nowdate(), -3)
        payload = self.payload(order_name, lot=lot(production_date=str(produced_on)))
        answer = self.post(output_command(payload))
        result = self.committed(answer)["result"]
        self.capture("command_result_output_lot", answer)
        code = payload["lot"]["code"]
        expiry = add_days(produced_on, fx.LOT_SHELF_LIFE_DAYS)
        self.assertEqual(
            result["batch"],
            {
                "batch_id": code,
                "created": True,
                "manufacturing_date": str(produced_on),
                "expiry_date": str(expiry),
            },
        )
        frappe.db.rollback()
        batch = frappe.get_doc("Batch", code)
        self.assertEqual(
            (batch.item, batch.reference_doctype, batch.reference_name),
            (fx.LOT_ITEM, "Work Order", order_name),
        )
        self.assertEqual(
            (str(batch.manufacturing_date), str(batch.expiry_date)), (str(produced_on), str(expiry))
        )
        rows = frappe.get_all(
            "Stock Entry Detail",
            filters={"parent": result["stock_entry"], "is_finished_item": 1},
            pluck="batch_no",
        )
        self.assertEqual(rows, [code])

    def test_a_new_lot_dated_after_the_erps_today_is_refused(self):
        for produced_on in (str(add_days(nowdate(), 1)), "9999-12-31"):
            with self.subTest(produced_on=produced_on):
                order_name = self.order(item=fx.LOT_ITEM)
                value = lot(production_date=produced_on)
                answer = self.post(output_command(self.payload(order_name, lot=value)))
                self.rejected(answer, "lot_date_in_future")
                frappe.db.rollback()
                self.assertFalse(frappe.db.exists("Batch", value["code"]))
                self.assertEqual(self.entries(order_name), [])
        # A continuation keeps its batch's dates, so its own date is not used.
        opening, continuation = self.order(item=fx.LOT_ITEM), self.order(item=fx.LOT_ITEM)
        value = lot()
        self.committed(self.post(output_command(self.payload(opening, lot=value))))
        later = dict(value, continues_existing=True, production_date=str(add_days(nowdate(), 1)))
        result = self.committed(self.post(output_command(self.payload(continuation, lot=later))))
        self.assertEqual(result["result"]["batch"]["manufacturing_date"], value["production_date"])

    def test_a_continued_lot_reuses_its_batch_and_dates_and_an_opening_one_conflicts(self):
        first, second, third = (self.order(item=fx.LOT_ITEM) for _ in range(3))
        opening = lot(production_date=str(add_days(nowdate(), -2)))
        self.committed(self.post(output_command(self.payload(first, lot=opening))))
        continued = dict(opening, continues_existing=True, production_date=nowdate())
        result = self.committed(self.post(output_command(self.payload(second, lot=continued))))[
            "result"
        ]
        self.assertEqual(
            (result["batch"]["created"], result["batch"]["manufacturing_date"]),
            (False, opening["production_date"]),
        )
        self.rejected(self.post(output_command(self.payload(third, lot=opening))), "batch_conflict")
        self.assertEqual(self.entries(third), [])

    def test_a_lot_code_of_another_item_or_case_is_a_batch_conflict(self):
        other_item = "NX-TEST-FG-LOT-OTHER"
        fx.ensure_item(other_item, "NX Test Other Lot Blend", batch=True)
        code = f"NXC-{uuid.uuid4().hex[:8]}"
        frappe.get_doc({"doctype": "Batch", "batch_id": code, "item": other_item}).insert()
        # A lowercase prefix: the posted code (`mine.upper()`) then differs in case whatever the
        # random digits are (an all-digit suffix once made the two codes equal).
        mine = f"nxd-{uuid.uuid4().hex[:8]}"
        frappe.get_doc({"doctype": "Batch", "batch_id": mine, "item": fx.LOT_ITEM}).insert()
        frappe.db.commit()
        cases = {
            "other item": lot(code, continues=True),
            "other case": lot(mine.upper(), continues=True),
        }
        for label, value in cases.items():
            with self.subTest(label):
                order_name = self.order(item=fx.LOT_ITEM)
                answer = self.post(output_command(self.payload(order_name, lot=value)))
                self.rejected(answer, "batch_conflict")
                self.assertEqual(self.entries(order_name), [])

    def test_lot_codes_the_erp_cannot_hold_as_named_are_refused(self):
        order_name = self.order(item=fx.LOT_ITEM)
        # Frappe refuses '<' and '>' in a name: the contract refuses them before anything runs.
        answer = self.post(output_command(self.payload(order_name, lot=lot("NXA<1>"))))
        self.error(answer, 417, "InvalidCommand")
        # Names Frappe refuses for any document of the DocType: a durable rejection, not a 409.
        for code in ("Batch", f"New Batch {uuid.uuid4().hex[:6]}"):
            with self.subTest(code=code):
                command = output_command(self.payload(order_name, lot=lot(code)))
                self.rejected(self.post(command), "erp_validation")
                self.assertTrue(self.post(command).message["replayed"])
        # A batch named otherwise already carries the code as its batch_id.
        code = f"NXU-{uuid.uuid4().hex[:8]}"
        held = frappe.get_doc({"doctype": "Batch", "batch_id": code, "item": fx.LOT_ITEM}).insert()
        frappe.db.sql("update tabBatch set name = %s where name = %s", (f"{code}-X", held.name))
        frappe.db.commit()
        self.rejected(
            self.post(output_command(self.payload(order_name, lot=lot(code)))), "batch_conflict"
        )
        # The site names batches its own way.
        rule = frappe.get_doc(
            {"doctype": "Document Naming Rule", "document_type": "Batch", "prefix": "NXRULE-.####"}
        ).insert(ignore_permissions=True)
        frappe.db.commit()
        self.addCleanup(self._delete_committed, "Document Naming Rule", rule.name)
        renamed = lot()
        self.rejected(
            self.post(output_command(self.payload(order_name, lot=renamed))),
            "lot_policy_mismatch",
        )
        frappe.db.rollback()
        self.assertFalse(frappe.get_all("Batch", filters={"batch_id": renamed["code"]}))
        self.assertEqual(self.entries(order_name), [])

    def _delete_committed(self, doctype, name):
        frappe.db.rollback()
        frappe.delete_doc(doctype, name, ignore_permissions=True, force=True)
        frappe.db.commit()

    def test_a_lot_past_its_expiry_is_refused_and_one_expiring_today_posts(self):
        days = fx.LOT_SHELF_LIFE_DAYS
        expired = self.order(item=fx.LOT_ITEM)
        value = lot(production_date=str(add_days(nowdate(), -days - 1)))
        self.rejected(self.post(output_command(self.payload(expired, lot=value))), "lot_expired")
        frappe.db.rollback()
        self.assertFalse(frappe.db.exists("Batch", value["code"]))
        last_day = self.order(item=fx.LOT_ITEM)
        value = lot(production_date=str(add_days(nowdate(), -days)))
        result = self.committed(self.post(output_command(self.payload(last_day, lot=value))))
        self.assertEqual(result["result"]["batch"]["expiry_date"], nowdate())
        # Continuing a batch that has since expired is refused too.
        frappe.db.rollback()
        frappe.db.set_value("Batch", value["code"], "expiry_date", add_days(nowdate(), -1))
        frappe.db.commit()
        again = self.order(item=fx.LOT_ITEM)
        continued = dict(value, continues_existing=True)
        self.rejected(self.post(output_command(self.payload(again, lot=continued))), "lot_expired")

    # Refusals ---------------------------------------------------------------------------------

    def test_early_refusals_record_a_rejection_and_post_nothing(self):
        def stopped():
            name = self.order()
            fx.stop(name)
            frappe.db.commit()
            return name

        def closed():
            name = self.order()
            fx.close(name)
            frappe.db.commit()
            return name

        def cancelled():
            name = self.order()
            frappe.get_doc("Work Order", name).cancel()
            frappe.db.commit()
            return name

        other_site = self.order(site=fx.SITE_A2)
        draft = self.order(submit=False)
        plain = self.order()
        cases = [
            ("intent_expired", plain, {"deadline": deadline(-1)}),
            ("order_not_found", "MFG-WO-NONE-0001", {"order_version": fingerprint(plain)}),
            ("order_not_found", other_site, {}),
            ("order_not_found", draft, {}),
            ("order_not_found", plain.lower(), {"order_version": fingerprint(plain)}),
            ("order_cancelled", cancelled(), {}),
            ("order_stopped", stopped(), {}),
            ("order_closed", closed(), {}),
            ("order_changed", plain, {"order_version": fingerprint(other_site)}),
            ("unit_mismatch", plain, {"uom": "Nos"}),
            ("precision_exceeded", plain, {"good_quantity": "1.0001"}),
            ("location_mismatch", plain, {"target_location": fx.ALPHA.warehouse("Stores")}),
            ("lot_policy_mismatch", self.order(item=fx.LOT_ITEM), {"lot": None}),
            # Good plus loss beyond what a DECIMAL(21,9) column holds.
            ("over_tolerance", plain, {"good_quantity": "999999999999.5", "loss_quantity": "0.5"}),
        ]
        for code, order_name, members in cases:
            with self.subTest(code=code, order=order_name):
                answer = self.post(output_command(self.payload(order_name, **members)))
                self.rejected(answer, code)
                self.assertEqual(self.entries(order_name), [])

    def test_unsupported_orders_are_refused(self):
        with_operation = fx.make_work_order(fx.SITE_A1, qty="10", skip_transfer=True).name
        semi_finished = self.order()
        frappe.db.set_value("Work Order", semi_finished, "track_semi_finished_goods", 1)
        frappe.db.commit()
        for order_name in (with_operation, semi_finished):
            with self.subTest(order=order_name):
                answer = self.post(output_command(self.payload(order_name)))
                self.rejected(answer, "unsupported_order")
                self.assertEqual(self.entries(order_name), [])
        bom = fx.boms(fx.ALPHA)[1]
        lossy = self.order()
        self.committed_setting("BOM", "process_loss_percentage", 5, name=bom)
        self.rejected(self.post(output_command(self.payload(lossy))), "unsupported_order")

    def test_lot_policy_settings_are_checked_at_posting(self):
        order_name = self.order(item=fx.LOT_ITEM)
        self.committed_setting("Manufacturing Settings", "make_serial_no_batch_from_work_order", 1)
        answer = self.post(output_command(self.payload(order_name, lot=lot())))
        self.rejected(answer, "lot_policy_mismatch")
        self.doCleanups()
        self.committed_setting("Item", "shelf_life_in_days", 0, name=fx.LOT_ITEM)
        answer = self.post(output_command(self.payload(order_name, lot=lot())))
        self.rejected(answer, "lot_policy_mismatch")

    def test_a_whole_number_unit_refuses_a_fraction(self):
        order_name = self.order()
        self.committed_setting("UOM", "must_be_whole_number", 1, name=fx.UOM)
        answer = self.post(output_command(self.payload(order_name, good="1.5")))
        self.rejected(answer, "precision_exceeded")

    def test_quantities_the_erp_would_round_are_a_precision_refusal(self):
        # At precision 9 ERPNext's float rounding keeps quantities below 10^6 only: under the
        # default rounding flt(7128174073, 9) is 7128174072.999999.
        self.site_float_precision(9)
        order_name = self.order()
        for good, loss in (("1000000", "0"), ("999999.5", "0.5"), ("7128174073", "0")):
            with self.subTest(good=good, loss=loss):
                payload = self.payload(order_name, good=good, loss=loss)
                self.rejected(self.post(output_command(payload)), "precision_exceeded")
        self.assertEqual(self.entries(order_name), [])
        # Below the bound a nine-digit fraction posts exactly.
        payload = self.payload(order_name, good="1.123456789")
        result = self.committed(self.post(output_command(payload)))["result"]
        self.assertEqual(result["finished_quantity"], "1.123456789")

    def site_float_precision(self, digits):
        previous = frappe.db.get_default("float_precision")
        self.assertIsNotNone(previous)
        frappe.db.set_default("float_precision", str(digits))
        frappe.db.commit()
        self.addCleanup(self._restore_default, "float_precision", previous)

    def _restore_default(self, key, value):
        frappe.db.rollback()
        frappe.db.set_default(key, value)
        frappe.db.commit()

    def test_the_allowance_bound_is_decided_as_erpnext_decides_it(self):
        # ERPNext's float bound for 1 at 36 % is 1.3599999999999999: 1.36 is above it.
        self.committed_setting(
            "Manufacturing Settings", "overproduction_percentage_for_work_order", 36
        )
        at_bound = self.order(qty="1")
        answer = self.post(output_command(self.payload(at_bound, good="1.36")))
        self.rejected(answer, "over_tolerance")
        self.assertEqual(self.entries(at_bound), [])
        within = self.order(qty="1")
        self.committed(self.post(output_command(self.payload(within, good="1.359"))))

    def test_erpnext_refusals_map_to_stable_codes(self):
        over_plan = self.order(qty="2")
        self.rejected(
            self.post(output_command(self.payload(over_plan, good="2", loss="0.5"))),
            "over_tolerance",
        )
        transferred = self.order(qty="10", skip_transfer=False)
        from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry

        transfer = frappe.get_doc(
            make_stock_entry(transferred, "Material Transfer for Manufacture", 2)
        )
        transfer.insert()
        transfer.submit()
        frappe.db.commit()
        self.rejected(
            self.post(output_command(self.payload(transferred, good="3"))),
            "exceeds_transferred",
        )
        # Materials drawn from the finished-goods warehouse, which never holds raw material.
        empty_source = self.order()
        finished_goods = fx.site_warehouse(fx.SITE_A1, fx.FG)
        frappe.db.sql(
            "update `tabWork Order Item` set source_warehouse = %s where parent = %s",
            (finished_goods, empty_source),
        )
        frappe.db.set_value("Work Order", empty_source, "source_warehouse", finished_goods)
        frappe.db.commit()
        self.rejected(
            self.post(output_command(self.payload(empty_source))), "insufficient_material"
        )
        for name in (over_plan, transferred, empty_source):
            self.assertEqual(self.entries(name), [])

    def test_frozen_stock_and_frozen_accounts_refuse_as_period_closed(self):
        order_name = self.order()
        self.committed_setting("Stock Settings", "stock_frozen_upto", nowdate())
        self.rejected(self.post(output_command(self.payload(order_name))), "period_closed")
        self.doCleanups()
        self.committed_setting(
            "Company", "accounts_frozen_till_date", nowdate(), name=fx.ALPHA.name
        )
        # Both warehouses share one stock account here, so the entry makes no GL entry and
        # ERPNext's accounts freeze does not apply to it.
        self.committed(self.post(output_command(self.payload(order_name))))
        # With the finished goods valued in their own account it does.
        self.separate_finished_goods_account()
        self.rejected(self.post(output_command(self.payload(order_name))), "period_closed")
        self.assertEqual(len(self.entries(order_name)), 1)

    def test_a_ledger_row_committed_meanwhile_is_retryable_and_a_future_one_is_period_closed(self):
        # Only users holding this role may post before an item and warehouse's latest ledger row.
        self.committed_setting(
            "Stock Settings",
            "role_allowed_to_create_edit_back_dated_transactions",
            "System Manager",
        )
        finished_goods = fx.site_warehouse(fx.SITE_A1, fx.FG)

        def receipt(moment):
            # A fresh transaction: from 11.6 MariaDB refuses a locking read (here the naming
            # series) of a row another connection committed after this transaction's snapshot.
            frappe.db.rollback()
            entry = frappe.get_doc(
                {
                    "doctype": "Stock Entry",
                    "purpose": "Material Receipt",
                    "stock_entry_type": "Material Receipt",
                    "company": fx.ALPHA.name,
                    "set_posting_time": 1,
                    "posting_date": moment.date(),
                    "posting_time": moment.time(),
                    "items": [
                        {
                            "item_code": fx.FG_ITEM,
                            "t_warehouse": finished_goods,
                            "qty": 1,
                            "basic_rate": 1,
                        }
                    ],
                }
            )
            entry.insert()
            entry.submit()
            frappe.db.commit()
            return entry.name

        # The race, made deterministic: the posting is dated as if validated 10 s ago, and another
        # receipt of the finished item, dated 5 s ago, committed meanwhile. A resend posts.
        order_name = self.order()
        command = output_command(self.payload(order_name))
        receipt(now_datetime() - dt.timedelta(seconds=5))
        earlier = now_datetime() - dt.timedelta(seconds=10)
        with patch("erpnext.utilities.transaction_base.now_datetime", return_value=earlier):
            self.error(self.post(command), 503, "CommandRetryable")
        self.assertEqual(self.entries(order_name), [])
        self.assertIsNone(frappe.db.get_value(RECEIPT_DOCTYPE, command["key"]))
        self.committed(self.post(command))

        # A row dated in the future blocks posting at now until then: not a race.
        future = receipt(now_datetime() + dt.timedelta(hours=1))
        self.addCleanup(self._cancel_committed, "Stock Entry", future)
        later_order = self.order()
        answer = self.post(output_command(self.payload(later_order)))
        self.rejected(answer, "period_closed")
        self.assertEqual(self.entries(later_order), [])

    def _cancel_committed(self, doctype, name):
        frappe.db.rollback()
        frappe.get_doc(doctype, name).cancel()
        frappe.db.commit()

    def test_a_plain_refusal_is_attributed_to_the_function_that_raised_it(self):
        namespace = {"ValidationError": frappe.ValidationError}
        sources = {
            "/apps/frappe/frappe/utils/messages.py": "def throw(message):\n"
            "    raise ValidationError(message)\n",
            "/apps/erpnext/erpnext/manufacturing/doctype/production_plan/"
            "work_order_quantities.py": "def lock_plan_row():\n    throw('no plan row')\n",
            "/apps/erpnext/erpnext/stock/doctype/stock_entry/stock_entry.py": (
                "def validate_qty_against_transferred_qty(inner):\n"
                "    if inner:\n"
                "        lock_plan_row()\n"
                "    throw('more than transferred')\n"
                "def validate_finished_goods():\n"
                "    raise ValidationError('above the allowance')\n"
            ),
        }
        for path, source in sources.items():
            exec(compile(source, path, "exec"), namespace)
        cases = {
            "the mapped check throws": (
                lambda: namespace["validate_qty_against_transferred_qty"](False),
                "exceeds_transferred",
            ),
            "a callee of the mapped check throws": (
                lambda: namespace["validate_qty_against_transferred_qty"](True),
                None,
            ),
            "the mapped check raises itself": (
                namespace["validate_finished_goods"],
                "finished_goods",
            ),
        }
        for label, (run, expected) in cases.items():
            with self.subTest(label):
                # Caught here: assertRaises keeps the exception without its traceback.
                try:
                    run()
                except frappe.ValidationError as exc:
                    self.assertIsNotNone(exc.__traceback__)
                    self.assertEqual(output_posting.raising_check(exc), expected)
                else:
                    self.fail("nothing was raised")

    def separate_finished_goods_account(self):
        account = f"NX Test FG Stock - {fx.ALPHA.abbr}"
        if not frappe.db.exists("Account", account):
            parent = frappe.db.get_value(
                "Account",
                {"company": fx.ALPHA.name, "account_type": "Stock", "is_group": 0},
                "parent_account",
            )
            frappe.get_doc(
                {
                    "doctype": "Account",
                    "account_name": "NX Test FG Stock",
                    "parent_account": parent,
                    "company": fx.ALPHA.name,
                    "account_type": "Stock",
                }
            ).insert()
        warehouse = fx.site_warehouse(fx.SITE_A1, fx.FG)
        self.committed_setting("Warehouse", "account", account, name=warehouse)

    def test_a_refused_posting_leaves_nothing_behind_and_a_committed_one_is_indexed(self):
        order_name = self.order(qty="1", item=fx.LOT_ITEM)
        frappe.get_cached_doc("Work Order", order_name)  # the cache holds the order
        queued_before = frappe.cache.lrange(GLOBAL_SEARCH_QUEUE, 0, -1)
        value = lot()
        payload = self.payload(order_name, good="1", loss="0.5", lot=value)
        answer = self.post(output_command(payload))
        self.rejected(answer, "over_tolerance")
        frappe.db.rollback()
        self.assertFalse(frappe.db.exists("Batch", value["code"]))
        self.assertEqual(self.entries(order_name), [])
        self.assertFalse(frappe.db.exists("Stock Ledger Entry", {"batch_no": value["code"]}))
        self.assertEqual(flt(frappe.get_cached_doc("Work Order", order_name).produced_qty), 0)
        queued = frappe.cache.lrange(GLOBAL_SEARCH_QUEUE, 0, -1)
        self.assertEqual(queued[: len(queued) - len(queued_before)], [])

        value = lot()
        answer = self.post(output_command(self.payload(order_name, good="1", lot=value)))
        entry_name = self.committed(answer)["result"]["stock_entry"]
        queued = frappe.cache.lrange(GLOBAL_SEARCH_QUEUE, 0, -1)
        new = [json.loads(item) for item in queued[: len(queued) - len(queued_before)]]
        self.assertEqual(
            sorted((item["doctype"], item["name"]) for item in new),
            [("Batch", value["code"]), ("Stock Entry", entry_name)],
        )
        for item in queued[: len(queued) - len(queued_before)]:
            frappe.cache.lrem(GLOBAL_SEARCH_QUEUE, 1, item)

    # Access -----------------------------------------------------------------------------------

    def test_posting_needs_the_poster_role_and_an_operator_principal(self):
        order_name = self.order()
        for user in (
            fx.USER_OP_A1,
            fx.USER_POST_NO_OP,
            fx.USER_POST_B1,  # not authorized for NXT-A1
        ):
            with self.subTest(user=user):
                command = output_command(self.payload(order_name))
                # Denied before the effect runs (the ERP's own rights would deny it later).
                with patch.object(
                    output_posting.OutputPosting, "apply", side_effect=AssertionError
                ):
                    answer = self.post(command, user=user)
                self.error(answer, 403, "PermissionError")
                frappe.db.rollback()
                self.assertFalse(frappe.db.exists(RECEIPT_DOCTYPE, command["key"]))
        self.assertEqual(self.entries(order_name), [])
        # The Poster role without the Operator role disqualifies the user from every method,
        # although it has an enabled principal record for the site.
        for method, params in (
            ("capabilities", {}),
            ("work_orders", {"site": fx.SITE_A1}),
            ("work_order", {"site": fx.SITE_A1, "name": order_name}),
        ):
            with self.subTest(method=method):
                answer = self.call(method, user=fx.USER_POST_NO_OP, params=params)
                self.error(answer, 403, "PermissionError")

    def test_without_stock_entry_rights_nothing_runs_past_the_rights_check(self):
        rows = frappe.get_all(
            "Custom DocPerm", filters={"parent": "Stock Entry", "role": POSTER_ROLE}, pluck="name"
        )
        frappe.db.set_value("Custom DocPerm", rows[0], "create", 0)
        frappe.db.commit()
        frappe.clear_cache(doctype="Stock Entry")
        self.addCleanup(self._restore_poster_rights)
        order_name = self.order(item=fx.LOT_ITEM)
        command = output_command(self.payload(order_name, lot=lot()))
        # The batch insert bypasses permission checks: it must not be reached.
        with patch.object(output_posting, "_create_batch", side_effect=AssertionError):
            answer = self.post(command)
        self.error(answer, 403, "PermissionError")
        frappe.db.rollback()
        self.assertFalse(frappe.db.exists(RECEIPT_DOCTYPE, command["key"]))
        self.assertFalse(frappe.db.exists("Batch", command["payload"]["lot"]["code"]))

    def _restore_poster_rights(self):
        frappe.db.rollback()
        ensure_integration_access()
        frappe.db.commit()
        frappe.clear_cache(doctype="Stock Entry")

    def test_generic_routes_refuse_a_material_receipt_from_the_poster(self):
        doc = {
            "doctype": "Stock Entry",
            "stock_entry_type": "Material Receipt",
            "purpose": "Material Receipt",
            "company": fx.ALPHA.name,
            "items": [
                {
                    "item_code": fx.RM_ITEM,
                    "qty": 1,
                    "t_warehouse": fx.ALPHA.warehouse("Stores"),
                    "basic_rate": 10,
                }
            ],
        }
        requests = [
            ("POST", "/api/resource/Stock Entry", {"body": doc}),
            ("POST", "/api/method/frappe.client.insert", {"body": {"doc": doc}}),
            ("POST", "/api/method/frappe.client.submit", {"body": {"doc": doc}}),
            ("POST", "/api/method/run_doc_method", {"body": {"docs": doc, "method": "submit"}}),
            ("GET", "/api/resource/Stock Entry", {}),
            ("GET", "/api/resource/Batch", {}),
        ]
        before = frappe.db.count("Stock Entry", {"purpose": "Material Receipt"})
        for http, path, kwargs in requests:
            with self.subTest(path=path, http=http):
                thread = self.start(None, http, path=path, **kwargs)
                thread.start()
                self.error(thread.result(), 403, "PermissionError")
        frappe.db.rollback()
        self.assertEqual(frappe.db.count("Stock Entry", {"purpose": "Material Receipt"}), before)

    def test_poster_role_holds_exactly_the_posting_rights_after_migrate(self):
        frappe.permissions.add_permission("ToDo", POSTER_ROLE, 0)
        stock_entry = frappe.get_all(
            "Custom DocPerm", filters={"parent": "Stock Entry", "role": POSTER_ROLE}, pluck="name"
        )[0]
        frappe.db.set_value(
            "Custom DocPerm", stock_entry, {"cancel": 1, "amend": 1, "delete": 1, "mask": 1}
        )
        reader_row = frappe.get_all(
            "Custom DocPerm",
            filters={"parent": "Work Order", "role": INTEGRATION_ROLE},
            pluck="name",
        )[0]
        frappe.db.set_value("Custom DocPerm", reader_row, {"mask": 1, "if_owner": 1})
        self.addCleanup(frappe.clear_cache, doctype="ToDo")
        ensure_integration_access()
        flags = permission_flags()
        # mask is a Check field outside frappe.permissions.rights; every flag is reset.
        self.assertIn("mask", set(flags) - set(rights))
        rows = frappe.get_all(
            "Custom DocPerm",
            filters={"role": ["in", [POSTER_ROLE, INTEGRATION_ROLE]]},
            fields=["parent", "role", "permlevel", *flags],
        )
        granted = {
            (row.role, row.parent): frozenset(flag for flag in flags if row[flag]) for row in rows
        }
        expected = {(POSTER_ROLE, doctype): rights for doctype, rights in POSTER_RIGHTS.items()}
        expected[(INTEGRATION_ROLE, "Work Order")] = frozenset({"read"})
        self.assertEqual(granted, expected)
        self.assertEqual({row.permlevel for row in rows}, {0})
        self.assertFalse(frappe.get_all("DocPerm", filters={"role": POSTER_ROLE}))
        self.assertEqual(frappe.db.get_value("Role", POSTER_ROLE, "desk_access"), 0)

    def test_capabilities_list_the_output_type_only_when_enabled(self):
        answer = self.call("capabilities")
        self.assertEqual(answer.status, 200, answer.body)
        self.assert_contract(answer.message, SCHEMA_CAPABILITIES)
        self.capture("capabilities_poster", answer)
        message = answer.message
        self.assertTrue(message["principal"]["posting_access"])
        self.assertFalse(message["operations"]["post_production"])
        self.assertIn(
            {"command_type": OUTPUT_COMMAND_TYPE, "payload_schema": OUTPUT_PAYLOAD_SCHEMA},
            message["commands"]["command_types"],
        )
        operator = self.call("capabilities", user=fx.USER_OP_A1).message
        self.assertFalse(operator["principal"]["posting_access"])
        order_name = self.order()
        with patch.object(output_posting, "output_posting_enabled", return_value=False):
            listed = self.call("capabilities").message["commands"]["command_types"]
            refused = self.post(output_command(self.payload(order_name)))
        self.assertNotIn(OUTPUT_COMMAND_TYPE, [entry["command_type"] for entry in listed])
        self.error(refused, 417, "UnsupportedCommandType")

    # Posted output read -----------------------------------------------------------------------

    def test_the_output_read_follows_cancellation_and_deletion_in_the_erp(self):
        order_name = self.order(item=fx.LOT_ITEM)
        command = output_command(self.payload(order_name, lot=lot()))
        entry_name = self.committed(self.post(command))["result"]["stock_entry"]
        # An Operator without the Poster role may read it (reconciliation); a Reader may not.
        submitted = self.read_output(command["key"], user=fx.USER_OP_A1)
        self.assertEqual(submitted.status, 200, submitted.body)
        self.error(self.read_output(command["key"], user=fx.USER_A1), 403, "PermissionError")
        # The method refuses a Reader itself, not only the route allowlist.
        self.assert_denied(fx.USER_A1, v1.production_output, site=fx.SITE_A1, key=command["key"])
        self.assertEqual(submitted.message["output"]["batch"]["reference_name"], order_name)

        frappe.db.rollback()
        frappe.get_doc("Stock Entry", entry_name).cancel()
        frappe.db.commit()
        cancelled = self.read_output(command["key"])
        self.assert_contract(cancelled.message, SCHEMA_PRODUCTION_OUTPUT)
        self.capture("production_output_cancelled", cancelled)
        state = cancelled.message["output"]
        self.assertEqual(state["state"], "cancelled")
        self.assertNotEqual(state["version"], submitted.message["output"]["version"])

        frappe.db.rollback()
        # ERPNext keeps a cancelled entry's ledger rows; a company's transaction deletion removes
        # the entry regardless of them, as force does here.
        frappe.delete_doc("Stock Entry", entry_name, force=True)
        frappe.db.commit()
        deleted = self.read_output(command["key"])
        self.assert_contract(deleted.message, SCHEMA_PRODUCTION_OUTPUT)
        self.capture("production_output_deleted", deleted)
        self.assertEqual(
            (deleted.message["output"]["state"], deleted.message["output"]["rows"]),
            ("deleted", []),
        )
        # Frappe gives the deleted name to the next entry of the series: the read still answers
        # deleted for this key, and the new entry belongs to the new key only.
        other_order = self.order()
        other = output_command(self.payload(other_order))
        other_entry = self.committed(self.post(other))["result"]["stock_entry"]
        self.assertEqual(other_entry, entry_name)
        self.assertEqual(self.read_output(command["key"]).message["output"]["state"], "deleted")
        reused = self.read_output(other["key"]).message["output"]
        self.assertEqual((reused["state"], reused["work_order"]), ("submitted", other_order))

    def test_the_output_read_never_pairs_the_entry_with_another_entrys_rows(self):
        # The read runs at READ COMMITTED. Between its statements an ERP user deletes the
        # cancelled entry and another site's posting takes its name; nothing of that entry may
        # appear under this key.
        order_name = self.order(item=fx.LOT_ITEM)
        command = output_command(self.payload(order_name, lot=lot()))
        entry_name = self.committed(self.post(command))["result"]["stock_entry"]
        frappe.db.rollback()
        frappe.get_doc("Stock Entry", entry_name).cancel()
        frappe.db.commit()
        before = self.read_output(command["key"]).message["output"]
        self.assertEqual(before["state"], "cancelled")
        other = output_command(self.payload(self.order(site=fx.SITE_B1)), site=fx.SITE_B1)
        sites_path = os.path.join(frappe.utils.get_bench_path(), "sites")
        reused = []

        def erp_user_deletes():
            frappe.init(site=self.site_name, sites_path=sites_path)
            frappe.connect()
            try:
                frappe.set_user("Administrator")
                frappe.delete_doc("Stock Entry", entry_name, force=True)
                frappe.db.commit()
            finally:
                frappe.destroy()

        db = frappe.local.db
        original = db.sql

        def sql(query, *args, **kwargs):
            result = original(query, *args, **kwargs)
            if not reused and "`tabStock Entry`" in str(query):
                worker = threading.Thread(target=erp_user_deletes, daemon=True)
                worker.start()
                worker.join(60)
                posted = self.committed(self.post(other, user=fx.USER_POST_B1))
                reused.append(posted["result"]["stock_entry"])
            return result

        with self.set_user(fx.USER_OP_A1), patch.object(db, "sql", sql):
            body = output_read.production_output(fx.SITE_A1, command["key"])
        self.assertEqual(reused, [entry_name])
        self.assertEqual(body["output"], before)

    def test_the_output_read_answers_only_committed_output_receipts_of_the_site(self):
        order_name = self.order()
        rejected = output_command(self.payload(order_name, deadline=deadline(-1)))
        self.rejected(self.post(rejected), "intent_expired")
        synthetic_command = rehash(
            dict(
                output_command({}),
                command_type=synthetic.COMMAND_TYPE,
                payload_schema=synthetic.PAYLOAD_SCHEMA,
                payload={"behaviour": "commit", "marker": uuid.uuid4().hex},
            )
        )
        self.committed(self.post(synthetic_command))
        other_order = self.order(site=fx.SITE_B1)
        other = output_command(self.payload(other_order), site=fx.SITE_B1)
        self.committed(self.post(other, user=fx.USER_POST_B1))
        for label, key, site, status, exc_type in (
            ("unknown", new_key(), fx.SITE_A1, 404, "OutputNotFound"),
            ("rejected", rejected["key"], fx.SITE_A1, 404, "OutputNotFound"),
            ("synthetic", synthetic_command["key"], fx.SITE_A1, 404, "OutputNotFound"),
            ("other site's key", other["key"], fx.SITE_A1, 404, "OutputNotFound"),
            ("unauthorized site", other["key"], fx.SITE_B1, 403, "PermissionError"),
            ("malformed key", "not-a-key", fx.SITE_A1, 417, "InvalidCommand"),
        ):
            with self.subTest(label):
                answer = self.read_output(key, site=site)
                self.error(answer, status, exc_type)
                if label == "unknown":
                    self.capture("error_output_not_found", answer)

    # Concurrency ------------------------------------------------------------------------------

    def test_concurrent_postings_on_one_order_respect_the_allowance(self):
        order_name = self.order(qty="10")
        threads = [
            self.start_post(output_command(self.payload(order_name, good="6"))) for _ in range(2)
        ]
        answers = [thread.result() for thread in threads]
        outcomes = sorted(answer.message["outcome"] for answer in answers)
        self.assertEqual(outcomes, ["committed", "rejected"], [a.body for a in answers])
        rejected = next(a for a in answers if a.message["outcome"] == "rejected")
        self.assertEqual(rejected.message["receipt"]["rejection_code"], "over_tolerance")
        self.assertEqual(self.produced(order_name), 6)

    def test_concurrent_postings_on_one_plan_never_deadlock(self):
        for label, rows in (("one row", 1), ("two rows", 2)):
            with self.subTest(label):
                orders = self.plan_orders(rows)
                for _run in range(2):
                    threads = [
                        self.start_post(output_command(self.payload(name, good="1")))
                        for name in orders
                    ]
                    answers = [thread.result() for thread in threads]
                    for answer in answers:
                        self.committed(answer)
                for name in orders:
                    self.assertEqual(self.produced(name), 2)

    def test_postings_on_one_plan_wait_on_the_companion_lock(self):
        first, second = self.plan_orders(2)  # orders on two rows of one plan
        entered, release = [], threading.Event()
        build = output_posting._build_entry

        def held(context, order, intent, batch):
            entered.append(order.name)
            if len(entered) == 1:
                release.wait(GATE_SECONDS)
            return build(context, order, intent, batch)

        with patch.object(output_posting, "_build_entry", side_effect=held):
            holder = self.start_post(output_command(self.payload(first, good="1")))
            deadline_at = time.monotonic() + GATE_SECONDS
            while not entered and time.monotonic() < deadline_at:
                time.sleep(0.05)
            self.assertEqual(entered, [first])
            waiter = self.start_post(output_command(self.payload(second, good="1")))
            time.sleep(1.5)
            # The second posting waits on the plan's lock row, before any ERP row.
            self.assertEqual(entered, [first])
            release.set()
            answers = [holder.result(), waiter.result()]
        for answer in answers:
            self.committed(answer)
        self.assertEqual(entered, [first, second])

    def plan_orders(self, rows):
        company = fx.ALPHA
        plan = frappe.get_doc(
            {
                "doctype": "Production Plan",
                "company": company.name,
                "get_items_from": "",
                "posting_date": nowdate(),
            }
        )
        for _ in range(rows):
            plan.append(
                "po_items",
                {
                    "item_code": fx.FG_ITEM,
                    "bom_no": fx.boms(company)[1],
                    "planned_qty": 20,
                    "warehouse": fx.site_warehouse(fx.SITE_A1, fx.FG),
                    "planned_start_date": frappe.utils.now_datetime(),
                    "stock_uom": fx.UOM,
                },
            )
        plan.insert()
        plan.submit()
        orders = []
        for index in range(2):
            row = plan.po_items[index % rows].name
            orders.append(
                fx.make_work_order(
                    fx.SITE_A1,
                    qty="5",
                    bom_index=2,
                    skip_transfer=True,
                    production_plan=plan.name,
                    production_plan_item=row,
                ).name
            )
        frappe.db.commit()
        return orders

    def test_a_posting_beside_an_erp_users_posting_commits_or_is_retryable(self):
        order_name = self.order(qty="10")
        erp_result = {}
        ready = threading.Barrier(2, timeout=20)
        sites_path = os.path.join(frappe.utils.get_bench_path(), "sites")

        def erp_user_posts():
            frappe.init(site=self.site_name, sites_path=sites_path)
            frappe.connect()
            try:
                frappe.set_user("Administrator")
                from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry

                entry = frappe.get_doc(make_stock_entry(order_name, "Manufacture", 1))
                ready.wait()
                entry.insert()
                entry.submit()
                frappe.db.commit()
                erp_result["entry"] = entry.name
            except Exception as exc:
                frappe.db.rollback()
                erp_result["error"] = type(exc).__name__
            finally:
                frappe.destroy()

        worker = threading.Thread(target=erp_user_posts, daemon=True)
        command = output_command(self.payload(order_name, good="1"))
        worker.start()
        ready.wait()
        answer = self.post(command)
        worker.join(60)
        if answer.status == 503:
            self.error(answer, 503, "CommandRetryable")
            answer = self.post(command)
        self.committed(answer)
        expected = 2 if "entry" in erp_result else 1
        self.assertEqual(self.produced(order_name), expected, erp_result)

    # Retention --------------------------------------------------------------------------------

    def test_company_transaction_deletion_keeps_command_receipts(self):
        record = frappe.get_doc(
            {"doctype": "Transaction Deletion Record", "company": fx.ALPHA.name}
        )
        record.insert()
        record.generate_to_delete_list()
        ignored = {row.doctype_name for row in record.doctypes_to_be_ignored}
        to_delete = {row.doctype_name for row in record.doctypes_to_delete}
        self.assertIn(RECEIPT_DOCTYPE, ignored)
        self.assertNotIn(RECEIPT_DOCTYPE, to_delete)
        self.assertIn("Stock Entry", to_delete)  # the list is real
