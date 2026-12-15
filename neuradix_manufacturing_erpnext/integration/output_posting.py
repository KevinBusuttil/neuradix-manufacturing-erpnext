"""Output posting: ``neuradix.erpnext.record_production_output`` (EN-03 increment 2, ADR-0010).

One accepted output intent becomes one submitted ERPNext Manufacture Stock Entry against a
submitted Work Order, posted in the integration principal's own session (never as Administrator),
or a durable rejection with a stable code. Registered only when the site configuration sets both
``allow_tests`` and ``neuradix_enable_output_posting`` (test configurations; production posting
waits for Kevin's go-ahead and the capability gate). Submitting it needs the Poster role.

Order of work, inside the command layer's READ COMMITTED transaction and effect savepoint:

1. Early refusals from plain reads, in ADR-0010's order: ``intent_expired``, ``order_not_found``,
   ``order_cancelled``/``order_stopped``/``order_closed``, ``order_changed`` (fingerprint ``wo1``),
   ``unsupported_order`` (S1-S3, S6), ``unit_mismatch``, ``precision_exceeded``,
   ``over_tolerance`` (a quantity no DECIMAL(21,9) column holds), ``precision_exceeded`` (a
   quantity ERPNext's float rounding would change), ``location_mismatch``,
   ``lot_policy_mismatch``, ``batch_conflict``, ``lot_date_in_future``, ``lot_expired``. They
   read without locks and are advisory; the checks below decide.
2. The companion's own lock row, keyed by the order's Production Plan or else by the order, taken
   before any ERP row: two companion postings on one plan never meet in ERPNext's row locks, where
   an earlier lock on the order deadlocked in every validation run.
3. The batch (O4 mode 1): created with exactly the lot code, referencing the order, with the lot's
   production date as its manufacturing date (the ERP computes the expiry), with permission checks
   bypassed for that one insert after the principal's Stock Entry create and submit rights are
   checked. An existing batch is accepted only for the same item and exact code when the intent
   continues the lot; its dates stay. Never renamed, merged or substituted.
4. The entry: ERPNext's ``make_stock_entry`` for good plus loss, the declared loss, the batch on
   the finished row and the fixed remarks line (O11); inserted and submitted. The posting date is
   never set (O5). ERPNext's refusals map to stable codes (:func:`refusal_code`).
5. Checks after submit, while the ERP holds the order's row lock: status, fingerprint, the item's
   live flags, the posted quantities (``loss_mismatch``), warehouse and batch, and the deadline.

Any refusal raises ``CommandRejected``; the command layer rolls back to the savepoint and discards
what the effect queued. A deadlock or lock wait timeout propagates (503 ``CommandRetryable``, the
whole transaction rolled back); so does a concurrent modification of a document the ERP saves.

Global search is off during the effect, because Frappe queues entries in Redis at save and no
rollback removes them; after commit the entry and a created batch are queued (the only documents a
posting indexes on ERPNext v16.61.0). A site's own save-time customizations (Server Scripts, other
apps' hooks) are outside this set and are reviewed per site before posting is enabled.
"""

import datetime as dt
import hashlib
from contextlib import contextmanager
from decimal import Decimal

import frappe
from frappe.utils import add_days, getdate, now_datetime, nowdate

from neuradix_manufacturing_erpnext.integration import erp_settings, scope
from neuradix_manufacturing_erpnext.integration import fingerprint as fp
from neuradix_manufacturing_erpnext.integration import serialization as ser
from neuradix_manufacturing_erpnext.integration.command_errors import (
    CommandRejected,
    CommandRetryable,
)
from neuradix_manufacturing_erpnext.integration.constants import (
    OUTPUT_COMMAND_TYPE,
    OUTPUT_PAYLOAD_SCHEMA,
    OUTPUT_POSTING_CONFIG,
    POSTING_LOCK_DOCTYPE,
)
from neuradix_manufacturing_erpnext.integration.output_request import (
    fraction_digits,
    parse_payload,
    remarks_line,
)

STOCK_ENTRY = "Stock Entry"
# Decimal digits a double holds exactly (DBL_DIG).
FLOAT_DIGITS = 15
BATCH = "Batch"
WORK_ORDER = "Work Order"
MANUFACTURE = "Manufacture"
BATCH_SAVEPOINT = "neuradix_output_batch"
# DECIMAL(21,9): at most 12 integer digits.
QUANTITY_LIMIT = Decimal(10) ** 12
LOCK_KEY_LENGTH = 140

ORDER_COLUMNS = """
    name, docstatus, status, company, production_item, bom_no, stock_uom,
    CAST(qty AS CHAR) AS qty, wip_warehouse, fg_warehouse, source_warehouse, scrap_warehouse,
    use_multi_level_bom, skip_transfer, transfer_material_against, has_serial_no, has_batch_no,
    creation, from_wip_warehouse, track_semi_finished_goods, production_plan,
    subcontracting_inward_order, reserve_stock, allow_alternative_item,
    CAST(produced_qty AS CHAR) AS produced_qty, CAST(process_loss_qty AS CHAR) AS process_loss_qty
"""


def output_posting_enabled():
    return all(frappe.conf.get(name) for name in OUTPUT_POSTING_CONFIG)


class OutputPosting:
    command_type = OUTPUT_COMMAND_TYPE
    payload_schema = OUTPUT_PAYLOAD_SCHEMA
    # Submitting this type needs the Poster role (checked before anything is recorded).
    requires_poster = True

    def validate_payload(self, payload):
        parse_payload(payload)

    def apply(self, context):
        intent = parse_payload(context.payload)
        with global_search_off():
            return _post(context, intent)


OPERATION = OutputPosting()


def reject(code):
    raise CommandRejected(code)


# Global search --------------------------------------------------------------------------------


@contextmanager
def global_search_off():
    """Turn this request's global-search indexing off (``frappe.local.conf`` is per request)."""
    conf = frappe.local.conf
    had, previous = "disable_global_search" in conf, conf.get("disable_global_search")
    conf["disable_global_search"] = 1
    try:
        yield
    finally:
        if had:
            conf["disable_global_search"] = previous
        else:
            conf.pop("disable_global_search", None)


def _index_after_commit(documents):
    def index():
        from frappe.utils.global_search import update_global_search

        for doctype, name in documents:
            if frappe.db.exists(doctype, name):
                update_global_search(frappe.get_doc(doctype, name))

    frappe.db.after_commit.add(index)


# Reads --------------------------------------------------------------------------------------


def _order(name, for_update=False):
    rows = frappe.db.sql(
        f"select {ORDER_COLUMNS} from `tabWork Order` where name = %(name)s"
        + (" for update" if for_update else ""),
        {"name": name},
        as_dict=True,
    )
    # Names compare case-insensitively in MariaDB: only the exact stored name is this order.
    return rows[0] if rows and rows[0].name == name else None


def _item(item_code):
    return frappe.db.get_value(
        "Item",
        item_code,
        ["has_batch_no", "has_serial_no", "has_expiry_date", "shelf_life_in_days"],
        as_dict=True,
    )


def _batch(code):
    return frappe.db.get_value(
        BATCH, code, ["name", "batch_id", "item", "manufacturing_date", "expiry_date"], as_dict=True
    )


def _bom_loss(bom_no):
    rows = frappe.db.sql(
        "select CAST(process_loss_percentage AS CHAR) from `tabBOM` where name = %(bom)s",
        {"bom": bom_no},
    )
    return Decimal(rows[0][0] or "0") if rows else Decimal(0)


def _operation_loss_recorded(order_name):
    return bool(
        frappe.db.sql(
            """
            select 1 from `tabWork Order Operation`
            where parent = %(order)s and parenttype = 'Work Order' and process_loss_qty > 0
            limit 1
            """,
            {"order": order_name},
        )
    )


def _whole_number_unit(uom):
    return bool(uom and frappe.db.get_value("UOM", uom, "must_be_whole_number"))


def _expired(expiry_date):
    """ERPNext refuses a batch whose expiry is before the posting date (today, ERP zone)."""
    return bool(expiry_date) and getdate(nowdate()) > getdate(expiry_date)


# Checks -------------------------------------------------------------------------------------


def _check_deadline(intent):
    if dt.datetime.now(dt.timezone.utc) > intent.deadline:
        reject("intent_expired")


def _check_status(order):
    if order.docstatus == 2:
        reject("order_cancelled")
    if order.status == "Stopped":
        reject("order_stopped")
    if order.status == "Closed":
        reject("order_closed")


def _check_fingerprint(order, intent):
    if fp.of_row(order) != intent.order_version:
        reject("order_changed")


def _check_scope(site, intent):
    order = _order(intent.order)
    if order is None or not scope.contains(site, order):
        reject("order_not_found")
    if not frappe.has_permission(WORK_ORDER, "read", doc=order.name, ignore_share_permissions=True):
        reject("order_not_found")
    return order


def _check_supported(order, item):
    if (
        order.has_serial_no
        or item.has_serial_no
        or order.track_semi_finished_goods
        or order.subcontracting_inward_order
        or _bom_loss(order.bom_no) > 0
        or _operation_loss_recorded(order.name)
    ):
        reject("unsupported_order")


def _check_quantities(order, intent):
    if intent.uom != order.stock_uom:
        reject("unit_mismatch")
    digits = erp_settings.quantity_precision()
    quantities = (intent.good_quantity, intent.loss_quantity)
    if any(fraction_digits(quantity) > digits for quantity in quantities):
        reject("precision_exceeded")
    if _whole_number_unit(order.stock_uom) and any(fraction_digits(q) for q in quantities):
        reject("precision_exceeded")
    if intent.total_quantity >= QUANTITY_LIMIT:
        reject("over_tolerance")
    # ERPNext rounds each quantity in floats at its field's precision, scaled by 10^precision.
    # Below 10^(15 - precision) good, loss, their sum and good = sum - loss all stay exact; at
    # precision 3 that is the limit above, so it binds only on sites keeping more digits.
    if intent.total_quantity >= Decimal(10) ** (FLOAT_DIGITS - erp_settings.rounding_precision()):
        reject("precision_exceeded")


def _check_location(order, intent):
    if intent.target_location is not None and intent.target_location != order.fg_warehouse:
        reject("location_mismatch")


def _check_lot_policy(order, item, intent):
    if bool(item.has_batch_no) != bool(order.has_batch_no):
        reject("lot_policy_mismatch")
    if not item.has_batch_no:
        return  # an untracked item's code stays a reference in the remarks only
    if intent.lot is None or ser.flag(erp_settings.single("make_serial_no_batch_from_work_order")):
        reject("lot_policy_mismatch")
    if item.has_expiry_date and not item.shelf_life_in_days:
        reject("lot_policy_mismatch")


def _check_existing_batch(batch, order, intent):
    if (
        not intent.lot.continues_existing
        or batch.item != order.production_item
        or batch.name != intent.lot.code
        or batch.batch_id != intent.lot.code
    ):
        reject("batch_conflict")
    if _expired(batch.expiry_date):
        reject("lot_expired")


def _new_batch_expiry(item, intent):
    if not item.has_expiry_date:
        return None
    return add_days(intent.lot.production_date, item.shelf_life_in_days)


def _check_batch(order, item, intent):
    """The existing batch to continue, or None when one is to be created."""
    if not item.has_batch_no:
        return None
    batch = _batch(intent.lot.code)
    if batch is not None:
        _check_existing_batch(batch, order, intent)
        return batch
    if intent.lot.production_date > getdate(nowdate()):
        # O4 bounds the date by Manufacturing's receipt time, so it is never after the ERP's
        # today; a later one would lengthen the new batch's shelf life.
        reject("lot_date_in_future")
    if _expired(_new_batch_expiry(item, intent)):
        reject("lot_expired")
    return None


# Lock and batch -----------------------------------------------------------------------------


def lock_key(order):
    """``plan:<Production Plan>`` or ``order:<Work Order>``; hashed past the name length."""
    key = f"plan:{order.production_plan}" if order.production_plan else f"order:{order.name}"
    if len(key) > LOCK_KEY_LENGTH:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        key = f"{key.split(':', 1)[0]}#sha256:{digest}"
    return key


def take_posting_lock(order):
    """Insert or touch the lock row: an exclusive row lock held until the transaction ends."""
    now = now_datetime()
    frappe.db.sql(
        f"""
        insert into `tab{POSTING_LOCK_DOCTYPE}`
            (name, creation, modified, modified_by, owner, docstatus, idx, last_posting_at)
        values (%(name)s, %(now)s, %(now)s, %(user)s, %(user)s, 0, 0, %(now)s)
        on duplicate key update last_posting_at = values(last_posting_at)
        """,
        {"name": lock_key(order), "now": now, "user": frappe.session.user},
    )


def _require_posting_rights():
    for ptype in ("create", "submit"):
        if not frappe.has_permission(STOCK_ENTRY, ptype):
            raise frappe.PermissionError()


def _create_batch(order, item, intent):
    """Insert the lot's batch, or continue one committed meanwhile. Returns (batch, created)."""
    frappe.db.savepoint(BATCH_SAVEPOINT)
    try:
        batch = frappe.get_doc(
            {
                "doctype": BATCH,
                "batch_id": intent.lot.code,
                "item": order.production_item,
                "manufacturing_date": intent.lot.production_date.isoformat(),
                "reference_doctype": WORK_ORDER,
                "reference_name": order.name,
            }
        )
        # The one permission bypass (O4): like ERPNext's own automatic batch creation.
        batch.insert(ignore_permissions=True)
    except frappe.DuplicateEntryError:
        # Another transaction committed this code while the insert waited on its key.
        frappe.db.rollback(save_point=BATCH_SAVEPOINT)
        frappe.clear_messages()
        existing = _batch(intent.lot.code)
        if existing is None:
            reject("batch_conflict")
        _check_existing_batch(existing, order, intent)
        return existing, False
    except frappe.UniqueValidationError:
        # Another batch, named otherwise, already carries the code as its batch_id.
        reject("batch_conflict")
    except (frappe.ValidationError, frappe.NameError):
        # Batch validation refused it: the item's batch or expiry settings changed meanwhile.
        reject("erp_validation")
    frappe.db.release_savepoint(BATCH_SAVEPOINT)
    created = _batch(intent.lot.code)
    if created is None or created.name != intent.lot.code or created.batch_id != intent.lot.code:
        # The site names batches its own way (a Document Naming Rule on Batch, for example).
        reject("lot_policy_mismatch")
    return created, True


# Entry --------------------------------------------------------------------------------------


def _build_entry(context, order, intent, batch):
    from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry

    entry = frappe.get_doc(make_stock_entry(order.name, MANUFACTURE, float(intent.total_quantity)))
    if intent.loss_quantity:
        # Rebuild the items as make_stock_entry does, with the declared loss: the finished row
        # becomes good = For Quantity - loss; consumption follows For Quantity (good plus loss).
        entry.process_loss_qty = float(intent.loss_quantity)
        entry.process_loss_percentage = None
        entry.get_items()
        entry.set_secondary_items_from_job_card()
        entry.set_serial_no_batch_for_finished_good()
    finished = [row for row in entry.items if row.is_finished_item]
    # ERPNext derives the finished row as a float (For Quantity - loss); it stores it rounded to
    # the field precision, and so does this comparison. The row then carries the exact value.
    precision = frappe.get_precision("Stock Entry Detail", "qty")
    if len(finished) != 1 or (
        Decimal(str(frappe.utils.flt(finished[0].qty, precision))) != intent.good_quantity
    ):
        reject("loss_mismatch")
    finished[0].qty = float(intent.good_quantity)
    if batch is not None:
        finished[0].batch_no = batch.name
        finished[0].use_serial_batch_fields = 1
    entry.remarks = remarks_line(context.key, intent)
    return entry


def _posted(entry_name):
    header = frappe.db.sql(
        """
        select name, docstatus, purpose, work_order, posting_date, posting_time,
            CAST(fg_completed_qty AS CHAR) AS fg_completed_qty,
            CAST(process_loss_qty AS CHAR) AS process_loss_qty
        from `tabStock Entry` where name = %(name)s
        """,
        {"name": entry_name},
        as_dict=True,
    )[0]
    finished = frappe.db.sql(
        """
        select item_code, t_warehouse, batch_no, CAST(transfer_qty AS CHAR) AS transfer_qty
        from `tabStock Entry Detail`
        where parent = %(name)s and parenttype = 'Stock Entry' and is_finished_item = 1
        """,
        {"name": entry_name},
        as_dict=True,
    )
    return header, finished


def _check_posted(entry_name, order, intent, batch):
    header, finished = _posted(entry_name)
    if (
        header.docstatus != 1
        or header.purpose != MANUFACTURE
        or header.work_order != order.name
        or len(finished) != 1
        or finished[0].item_code != order.production_item
    ):
        reject("erp_validation")
    row = finished[0]
    if (
        Decimal(header.fg_completed_qty) != intent.total_quantity
        or Decimal(header.process_loss_qty) != intent.loss_quantity
        or Decimal(row.transfer_qty) != intent.good_quantity
    ):
        reject("loss_mismatch")
    if row.t_warehouse != order.fg_warehouse:
        reject("location_mismatch")
    if (batch.name if batch else None) != (row.batch_no or None):
        # The ERP replaced the batch (order-created batches) or set one on an untracked item.
        reject("lot_policy_mismatch")
    return header


def _recheck_order(order, intent):
    """After submit, under the order's row lock: the order and item as they now stand."""
    current = _order(order.name, for_update=True)
    if current is None:
        reject("order_not_found")
    _check_status(current)
    _check_fingerprint(current, intent)
    item = _item(current.production_item)
    if item is None:
        reject("order_changed")
    _check_supported(current, item)
    if bool(item.has_batch_no) != bool(current.has_batch_no):
        reject("lot_policy_mismatch")
    return current


# ERPNext refusals ---------------------------------------------------------------------------


def _typed_refusals():
    from erpnext.accounts.doctype.accounting_period.accounting_period import (
        ClosedAccountingPeriod,
    )
    from erpnext.manufacturing.doctype.work_order.work_order import (
        OverProductionError,
        StockOverProductionError,
    )
    from erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle import (
        BatchNegativeStockError,
    )
    from erpnext.stock.doctype.stock_entry.stock_entry import OperationsNotCompleteError
    from erpnext.stock.doctype.stock_ledger_entry.stock_ledger_entry import (
        BackDatedStockTransaction,
        StockFreezeError,
    )
    from erpnext.stock.stock_ledger import NegativeStockError
    from erpnext.utilities.transaction_base import UOMMustBeIntegerError

    return (
        (StockOverProductionError, "over_tolerance"),
        (OverProductionError, "over_tolerance"),
        (OperationsNotCompleteError, "unsupported_order"),
        (NegativeStockError, "insufficient_material"),
        (BatchNegativeStockError, "insufficient_material"),
        (StockFreezeError, "period_closed"),
        (ClosedAccountingPeriod, "period_closed"),
        (BackDatedStockTransaction, "period_closed"),
        (UOMMustBeIntegerError, "precision_exceeded"),
    )


# Frappe's helpers that raise for the function calling frappe.throw or frappe.msgprint.
FRAPPE_RAISERS = frozenset({"throw", "msgprint", "_raise_exception"})
# ERPNext checks that refuse with a plain ValidationError, by the module and function raising it.
PLAIN_REFUSALS = {
    ("erpnext/stock/doctype/stock_entry/stock_entry.py", "validate_qty_against_transferred_qty"): (
        "exceeds_transferred"
    ),
    ("erpnext/accounts/general_ledger.py", "check_freezing_date"): "period_closed",
    ("erpnext/stock/stock_ledger.py", "validate_stock_frozen_by_closing_entry"): "period_closed",
    ("erpnext/stock/valuation_adjustment.py", "validate_no_later_adjustment_entry"): (
        "period_closed"
    ),
    ("erpnext/stock/doctype/stock_entry/stock_entry.py", "validate_finished_goods"): (
        "finished_goods"
    ),
    ("erpnext/stock/doctype/stock_entry/stock_entry.py", "_validate_work_order"): "order_status",
    # The ledger entry's own validate_batch skips Stock Entry vouchers.
    ("erpnext/stock/doctype/stock_entry/stock_entry.py", "validate_batch"): "batch_state",
}


def raising_check(exc, refusals=None):
    """The label in ``refusals`` (``PLAIN_REFUSALS``) of the ERPNext function that raised ``exc``.

    That is the innermost frame once Frappe's message helpers (``frappe.throw``, ``msgprint``) are
    left out: the function that called ``frappe.throw`` or raised itself. A mapped function whose
    callee raised (``lock_plan_row`` inside ``validate_qty_against_transferred_qty``) gets none, and
    so does any other function (None).
    """
    frames = []
    tb = exc.__traceback__
    while tb is not None:
        frames.append(tb.tb_frame.f_code)
        tb = tb.tb_next
    while frames and _frappe_message_helper(frames[-1]):
        frames.pop()
    if not frames:
        return None
    raiser = frames[-1]
    path = raiser.co_filename.replace("\\", "/")
    for (suffix, function), label in (PLAIN_REFUSALS if refusals is None else refusals).items():
        if raiser.co_name == function and path.endswith(suffix):
            return label
    return None


def _frappe_message_helper(code):
    return code.co_name in FRAPPE_RAISERS and code.co_filename.replace("\\", "/").endswith(
        "frappe/utils/messages.py"
    )


def _beyond_allowance(order, intent):
    """Good plus loss above the order's quantity and over-production allowance.

    Computed as ``validate_finished_goods`` computes it, in floats, so that both decide alike at
    the bound (1.36 of 1 at 36 % is above ERPNext's 1.3599999999999999).
    """
    allowance = frappe.utils.flt(
        frappe.db.get_single_value(
            "Manufacturing Settings", "overproduction_percentage_for_work_order"
        )
    )
    ordered = frappe.utils.flt(order.qty)
    return float(intent.total_quantity) > ordered + (allowance / 100) * ordered


def _backdated_by_a_concurrent_entry(exc, entry):
    """ERPNext's back-dating refusal caused by a race, not by a ledger row dated in the future.

    With ``role_allowed_to_create_edit_back_dated_transactions`` set, ERPNext refuses an entry dated
    before the latest ledger row of one of its items and warehouses. The posting is dated when it
    is validated; a row another transaction commits before the posting writes its own makes it
    look back-dated, and a resend posts after it. A row dated after now is no race (period_closed).
    """
    from erpnext.stock.doctype.stock_ledger_entry.stock_ledger_entry import (
        BackDatedStockTransaction,
    )

    if not isinstance(exc, BackDatedStockTransaction) or entry is None:
        return False
    pairs = sorted(
        {
            (row.item_code, warehouse)
            for row in entry.items
            for warehouse in (row.s_warehouse, row.t_warehouse)
            if warehouse
        }
    )
    if not pairs:
        return False
    matches = " or ".join(["(item_code = %s and warehouse = %s)"] * len(pairs))
    later = frappe.db.sql(
        f"""
        select 1 from `tabStock Ledger Entry`
        where docstatus = 1 and is_cancelled = 0
            and timestamp(posting_date, posting_time) > %s and ({matches})
        limit 1
        """,
        (now_datetime(), *(value for pair in pairs for value in pair)),
    )
    return not later


def refusal_code(exc, order, intent, batch):
    """The stable code for an ERPNext ``ValidationError`` raised while building or posting."""
    for error_class, code in _typed_refusals():
        if isinstance(exc, error_class):
            return code
    label = raising_check(exc)
    if label == "finished_goods":
        # validate_finished_goods refuses an over-allowance For Quantity with a plain throw; its
        # other plain throw (a finished item other than the order's) cannot follow from this build.
        return "over_tolerance" if _beyond_allowance(order, intent) else "erp_validation"
    if label == "order_status":
        current = _order(order.name)
        if current is None:
            return "order_not_found"
        if current.docstatus == 2:
            return "order_cancelled"
        if current.status == "Stopped":
            return "order_stopped"
        if current.status == "Closed":
            return "order_closed"
        return "erp_validation"
    if label == "batch_state":
        current = _batch(batch.name) if batch is not None else None
        return "lot_expired" if current and _expired(current.expiry_date) else "erp_validation"
    return label or "erp_validation"


# The effect ---------------------------------------------------------------------------------


def _post(context, intent, explicit_rows=None):
    """Post one output intent; ``explicit_rows(order, intent)`` plans version 2's measured rows."""
    _check_deadline(intent)
    order = _check_scope(context.site, intent)
    _check_status(order)
    _check_fingerprint(order, intent)
    item = _item(order.production_item)
    if item is None:
        reject("order_changed")
    _check_supported(order, item)
    _check_quantities(order, intent)
    _check_location(order, intent)
    _check_lot_policy(order, item, intent)
    batch = _check_batch(order, item, intent)
    # Version 2 under explicit_rows: its own checks, from plain reads like those above.
    plan = explicit_rows(order, intent) if explicit_rows is not None else None

    _require_posting_rights()
    take_posting_lock(order)
    created = False
    if item.has_batch_no and batch is None:
        batch, created = _create_batch(order, item, intent)

    entry = None
    try:
        # make_stock_entry itself refuses too (operations not completed, for example).
        entry = _build_entry(context, order, intent, batch)
        if plan is not None:
            plan.apply(entry)
        entry.insert()
        entry.submit()
    except frappe.TimestampMismatchError as exc:
        # A document the ERP saves changed concurrently: nothing durable, safe to send again.
        raise CommandRetryable() from exc
    except frappe.ValidationError as exc:
        if _backdated_by_a_concurrent_entry(exc, entry):
            raise CommandRetryable() from exc
        code = plan.refusal(exc) if plan is not None else None
        reject(code or refusal_code(exc, order, intent, batch))

    current = _recheck_order(order, intent)
    header = _check_posted(entry.name, order, intent, batch)
    if plan is not None:
        plan.check_posted(entry.name)
        # After the posted quantities are checked: an entry that differs from the intent is a
        # durable refusal, and only a change in what the shares were planned from is retryable.
        plan.recheck(current, entry.name)
    _check_deadline(intent)

    indexed = [(STOCK_ENTRY, entry.name)]
    if created:
        indexed.append((BATCH, batch.name))
    _index_after_commit(indexed)
    return _result(entry.name, header, order, intent, batch, created), [
        {"doctype": STOCK_ENTRY, "name": entry.name}
    ]


def _result(entry_name, header, order, intent, batch, created):
    zone = ser.system_zone(frappe.utils.get_system_timezone())
    return {
        "stock_entry": entry_name,
        "posted_at": ser.erp_timestamp(
            posting_datetime(header.posting_date, header.posting_time), zone
        ),
        "finished_quantity": ser.exact_decimal(intent.good_quantity),
        "process_loss_quantity": ser.exact_decimal(intent.loss_quantity),
        "target_warehouse": order.fg_warehouse,
        "batch": None
        if batch is None
        else {
            "batch_id": batch.name,
            "created": created,
            "manufacturing_date": ser.erp_date(batch.manufacturing_date),
            "expiry_date": ser.erp_date(batch.expiry_date),
        },
    }


def posting_datetime(posting_date, posting_time):
    """A Stock Entry's naive posting time (``posting_time`` as read: timedelta, time or text)."""
    return dt.datetime.combine(getdate(posting_date), dt.time()) + _as_delta(posting_time)


def _as_delta(value):
    if isinstance(value, dt.timedelta):
        return value
    if isinstance(value, dt.time):
        return dt.timedelta(
            hours=value.hour,
            minutes=value.minute,
            seconds=value.second,
            microseconds=value.microsecond,
        )
    hours, minutes, seconds = str(value).split(":")
    whole, _, fraction = seconds.partition(".")
    return dt.timedelta(
        hours=int(hours),
        minutes=int(minutes),
        seconds=int(whole),
        microseconds=int(fraction.ljust(6, "0")[:6]) if fraction else 0,
    )
