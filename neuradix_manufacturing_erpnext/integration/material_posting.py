"""Material operations (ADR-0012 increment 2) and output payload version 2's measured rows.

Three command types, each posting one submitted Stock Entry naming a submitted Work Order, in the
integration principal's own session (never as Administrator), or a durable rejection with a
stable code of that type (``MATERIAL_REJECTION_CODES``):

* ``transfer_material_to_wip``: Material Transfer for Manufacture from ``source_location`` to the
  order's WIP warehouse, with the explicit rows and lots and no For Quantity;
* ``return_material_from_wip``: ``order_return`` is ERPNext's order return (the same purpose with
  ``is_return``) from the WIP to the site's return warehouse, only once the order is Completed or
  Closed; ``expired_to_quarantine`` moves expired lots from the WIP to the site's quarantine
  warehouse as a plain Material Transfer naming the order, also only once the order is Completed
  or Closed (the conservative reading of ADR-0012 M7);
* ``record_material_consumption``: Material Consumption for Manufacture from the WIP with a For
  Quantity of 1, which ERPNext requires and which has no output meaning.

Registered only where the site configuration sets both ``allow_tests`` and
``neuradix_enable_material_posting`` (test configurations). Submitting one needs the Poster role;
its rights allow any Stock Entry purpose, so each operation fixes its purpose, header and
warehouses itself and checks the posted entry against them.

Order of work, inside the command layer's READ COMMITTED transaction and effect savepoint:

1. Advisory refusals from plain reads: ``intent_expired``, ``order_not_found`` (scope and the
   principal's read right), the order's status, ``order_changed`` (wo1),
   ``required_items_changed`` (ri1), ``unsupported_order``, then per row
   ``component_not_required``, ``duplicate_row``, ``unit_mismatch``, ``precision_exceeded``,
   ``lot_policy_mismatch``, ``lot_not_found``, the expiry rule of the type, the locations and the
   type's own checks (``transfer_above_requirement``, ``insufficient_material``,
   ``lot_short_in_wip``).
2. The companion's lock row, the same key as an output's (``plan:``/``order:``), before any ERP row.
3. The entry: inserted and submitted; ERPNext's refusals map to the type's codes.
4. Checks after submit under the order's row lock: status, wo1, ri1, the supported flags, a
   transfer's per-component allowance as the order now stands, a quarantine move's lots still
   expired, the posted header and rows exactly as planned, and the deadline.

Per-order, item and lot entitlement in a shared WIP is Manufacturing's (ADR-0012 M6, increment 3):
the companion checks only what the warehouse holds. ERPNext refuses an expired lot on every entry
here except the plain transfer to quarantine, which moves only expired lots: there the companion
alone checks expiry, before the lock and again after submit with the lot's row locked.
"""

from collections import Counter
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

import frappe
from frappe.utils import flt

from neuradix_manufacturing_erpnext.integration import erp_settings, work_orders
from neuradix_manufacturing_erpnext.integration import output_posting as op
from neuradix_manufacturing_erpnext.integration import required_items as ri
from neuradix_manufacturing_erpnext.integration import serialization as ser
from neuradix_manufacturing_erpnext.integration.command_errors import (
    CommandRejected,
    CommandRetryable,
)
from neuradix_manufacturing_erpnext.integration.constants import (
    CONSUMPTION_COMMAND_TYPE,
    MATERIAL_COMMAND_TYPES,
    MATERIAL_PAYLOAD_SCHEMAS,
    MATERIAL_POSTING_CONFIG,
    MATERIAL_REJECTION_CODES,
    OUTPUT_COMMAND_TYPE,
    OUTPUT_PAYLOAD_SCHEMA_V2,
    OUTPUT_V2_REJECTION_CODES,
    RETURN_COMMAND_TYPE,
    TRANSFER_COMMAND_TYPE,
)
from neuradix_manufacturing_erpnext.integration.material_request import (
    duplicate_rows,
    parse_material_payload,
    parse_output_v2,
    remarks_line,
)
from neuradix_manufacturing_erpnext.integration.output_request import fraction_digits

STOCK_ENTRY = op.STOCK_ENTRY
TRANSFER_FOR_MANUFACTURE = "Material Transfer for Manufacture"
PLAIN_TRANSFER = "Material Transfer"
CONSUMPTION = "Material Consumption for Manufacture"
ORDER_RETURN = "order_return"
EXPIRED_TO_QUARANTINE = "expired_to_quarantine"
# Statuses in which ERPNext accepts the order return (validate_work_order_status_for_return).
FINISHED_STATUSES = ("Completed", "Closed")
STOCK_ENTRY_PY = "erpnext/stock/doctype/stock_entry/stock_entry.py"
# ERPNext checks that refuse a material entry with a plain ValidationError.
MATERIAL_REFUSALS = {
    **op.PLAIN_REFUSALS,
    (STOCK_ENTRY_PY, "_validate_no_excess_transfer"): "transfer_above_requirement",
    (STOCK_ENTRY_PY, "validate_work_order_status_for_return"): "order_not_completed",
    # The order return above what the order has left unconsumed, per item.
    (STOCK_ENTRY_PY, "validate_returned_qty_within"): "returned_above_unconsumed",
}


def material_posting_enabled():
    return all(frappe.conf.get(name) for name in MATERIAL_POSTING_CONFIG)


def reject(code):
    raise CommandRejected(code)


class MaterialOperation:
    # Submitting a material type needs the Poster role (checked before anything is recorded).
    requires_poster = True

    def __init__(self, command_type):
        self.command_type = command_type
        self.payload_schema = MATERIAL_PAYLOAD_SCHEMAS[command_type]
        self.codes = frozenset(MATERIAL_REJECTION_CODES[command_type])

    def validate_payload(self, payload):
        parse_material_payload(self.command_type, payload)

    def apply(self, context):
        intent = parse_material_payload(self.command_type, context.payload)
        with only_codes(self.codes), op.global_search_off():
            return _post(context, intent)


class OutputPostingV2:
    """``record_production_output`` with payload version 2 (ADR-0012 M3)."""

    command_type = OUTPUT_COMMAND_TYPE
    payload_schema = OUTPUT_PAYLOAD_SCHEMA_V2
    requires_poster = True
    codes = frozenset(OUTPUT_V2_REJECTION_CODES)

    def validate_payload(self, payload):
        parse_output_v2(payload)

    def apply(self, context):
        intent, material = parse_output_v2(context.payload)
        # as_configured_in_erp posts exactly as version 1 does.
        plan = None
        if material.explicit:

            def plan(order, output):
                return ExplicitRows(order, output, material, context.site)

        with only_codes(self.codes), op.global_search_off():
            return op._post(context, intent, plan)


class only_codes:
    """Keep a refusal within the type's published codes (anything else is ``erp_validation``)."""

    def __init__(self, codes):
        self.codes = codes

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if isinstance(exc, CommandRejected) and exc.code not in self.codes:
            raise CommandRejected("erp_validation") from exc
        return False


OPERATIONS = tuple(MaterialOperation(command_type) for command_type in MATERIAL_COMMAND_TYPES)
OUTPUT_V2_OPERATION = OutputPostingV2()


# Reads --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Planned:
    """One accepted row with its batch (None for an untracked item)."""

    row: object  # material_request.MaterialRow
    batch: object

    @property
    def expired(self):
        return self.batch is not None and op._expired(self.batch.expiry_date)


def _required_rows(order):
    """The order's required items as they stand, and their ri1 version."""
    try:
        rows = work_orders._required_item_rows(order.name)
        return rows, ri.of_rows(rows)
    except ser.ContractValueError:
        reject("required_items_changed")


def _components(required):
    """Required rows included in manufacturing, by item code: the order's components."""
    components = {}
    for row in required:
        if ser.flag(row.include_item_in_manufacturing):
            components.setdefault(row.item_code, []).append(row)
    return components


def _warehouse(name):
    if not name:
        return None
    warehouse = frappe.db.get_value(
        "Warehouse", name, ["name", "company", "is_group", "disabled"], as_dict=True
    )
    # Names compare case-insensitively in MariaDB: only the exact stored name is this warehouse.
    return warehouse if warehouse and warehouse.name == name else None


def _usable(site, name):
    """A non-group, enabled warehouse of the site's Company inside its current subtree."""
    warehouse = _warehouse(name)
    return (
        warehouse is not None
        and name in site.warehouses
        and warehouse.company == site.company
        and not warehouse.is_group
        and not warehouse.disabled
    )


def _is_an_order_wip(warehouse):
    return bool(
        frappe.db.sql(
            "select 1 from `tabWork Order` where wip_warehouse = %(warehouse)s and docstatus = 1"
            " limit 1",
            {"warehouse": warehouse},
        )
    )


def balance(item_code, warehouse, lot):
    """The ERP balance of an item, or of one of its lots, in a warehouse (exact)."""
    return _balance(item_code, warehouse, lot, None)


def _balance(item_code, warehouse, lot, excluded):
    if excluded is not None:
        # Without the ledger rows of ``excluded``: a refused submit leaves its own rows in the
        # transaction until the effect rolls back.
        return _ledger_balance(item_code, warehouse, lot, excluded)
    if lot is None:
        rows = frappe.db.sql(
            "select CAST(actual_qty AS CHAR) from `tabBin`"
            " where item_code = %(item)s and warehouse = %(warehouse)s",
            {"item": item_code, "warehouse": warehouse},
        )
        return Decimal(rows[0][0]) if rows and rows[0][0] is not None else Decimal(0)
    rows = frappe.db.sql(
        """
        select CAST(coalesce(sum(moved.qty), 0) AS CHAR) from (
            select lot.qty from `tabStock Ledger Entry` ledger
            join `tabSerial and Batch Entry` lot on lot.parent = ledger.serial_and_batch_bundle
            where ledger.item_code = %(item)s and ledger.warehouse = %(warehouse)s
                and ledger.is_cancelled = 0 and lot.batch_no = %(lot)s
            union all
            select ledger.actual_qty from `tabStock Ledger Entry` ledger
            where ledger.item_code = %(item)s and ledger.warehouse = %(warehouse)s
                and ledger.is_cancelled = 0 and ledger.batch_no = %(lot)s
                and ifnull(ledger.serial_and_batch_bundle, '') = ''
        ) moved
        """,
        {"item": item_code, "warehouse": warehouse, "lot": lot},
    )
    return Decimal(rows[0][0])


def _ledger_balance(item_code, warehouse, lot, excluded):
    values = {"item": item_code, "warehouse": warehouse, "lot": lot, "excluded": excluded}
    if lot is None:
        rows = frappe.db.sql(
            """
            select CAST(coalesce(sum(actual_qty), 0) AS CHAR) from `tabStock Ledger Entry`
            where item_code = %(item)s and warehouse = %(warehouse)s and is_cancelled = 0
                and voucher_no != %(excluded)s
            """,
            values,
        )
        return Decimal(rows[0][0])
    rows = frappe.db.sql(
        """
        select CAST(coalesce(sum(moved.qty), 0) AS CHAR) from (
            select lot.qty from `tabStock Ledger Entry` ledger
            join `tabSerial and Batch Entry` lot on lot.parent = ledger.serial_and_batch_bundle
            where ledger.item_code = %(item)s and ledger.warehouse = %(warehouse)s
                and ledger.is_cancelled = 0 and lot.batch_no = %(lot)s
                and ledger.voucher_no != %(excluded)s
            union all
            select ledger.actual_qty from `tabStock Ledger Entry` ledger
            where ledger.item_code = %(item)s and ledger.warehouse = %(warehouse)s
                and ledger.is_cancelled = 0 and ledger.batch_no = %(lot)s
                and ifnull(ledger.serial_and_batch_bundle, '') = ''
                and ledger.voucher_no != %(excluded)s
        ) moved
        """,
        values,
    )
    return Decimal(rows[0][0])


# Checks -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RowCodes:
    policy: str
    not_found: str
    expired: str


MATERIAL_ROW_CODES = RowCodes("lot_policy_mismatch", "lot_not_found", "lot_expired")
INPUT_ROW_CODES = RowCodes("input_lot_policy_mismatch", "input_lot_not_found", "input_lot_expired")


def _check_status(order, intent):
    if order.docstatus == 2:
        reject("order_cancelled")
    if order.status == "Stopped":
        reject("order_stopped")
    if intent.command_type == RETURN_COMMAND_TYPE:
        if order.status not in FINISHED_STATUSES:
            reject("order_not_completed")
    elif order.status == "Closed":
        reject("order_closed")


def _check_required_items(order, version):
    rows, current = _required_rows(order)
    if current != version:
        reject("required_items_changed")
    return rows


def _check_order_supported(order):
    """Orders whose material moves through the WIP by Work Order (not Job Card or reservation).

    Orders that allow alternative items are refused too: ERPNext splits a backflush over the
    alternatives transferred against the order, which no material row names (ADR-0012 excludes
    substitutions).
    """
    if (
        order.track_semi_finished_goods
        or order.subcontracting_inward_order
        or order.skip_transfer
        or not order.wip_warehouse
        or order.transfer_material_against == "Job Card"
        or order.reserve_stock
        or order.allow_alternative_item
    ):
        reject("unsupported_order")


def _check_order_wip(site, order):
    """An order whose WIP is the site's return or quarantine warehouse takes no material.

    Production would otherwise draw from (and transfers fill) the stores that returns and expired
    lots go to.
    """
    if order.wip_warehouse in {
        name for name in (site.return_warehouse, site.quarantine_warehouse) if name
    }:
        reject("location_mismatch")


def _quantity_limit():
    """Below it a DECIMAL(21,9) column holds the quantity and ERPNext's float rounding keeps it."""
    return min(
        op.QUANTITY_LIMIT,
        Decimal(10) ** (op.FLOAT_DIGITS - erp_settings.rounding_precision()),
    )


def _check_rows(components, rows, codes, measured=None):
    """Each row against the order's components and its lot; returns the planned rows."""
    if any(row.item_code not in components for row in rows):
        reject("component_not_required")
    if measured is not None and any(row.item_code not in measured for row in rows):
        reject("component_not_measured")
    if duplicate_rows(rows):
        reject("duplicate_row")
    digits = erp_settings.quantity_precision()
    limit = _quantity_limit()
    for row in rows:
        if {required.stock_uom for required in components[row.item_code]} != {row.uom}:
            reject("unit_mismatch")
        digits_of_row = fraction_digits(row.quantity)
        if (
            digits_of_row > digits
            or row.quantity >= limit
            or (digits_of_row and op._whole_number_unit(row.uom))
        ):
            reject("precision_exceeded")
    planned = []
    for row in rows:
        item = op._item(row.item_code)
        if item is None:
            reject("required_items_changed")
        if item.has_serial_no:
            reject("unsupported_order")
        if bool(item.has_batch_no) != (row.lot is not None):
            reject(codes.policy)
        batch = None
        if row.lot is not None:
            batch = op._batch(row.lot)
            if (
                batch is None
                or batch.name != row.lot
                or batch.batch_id != row.lot
                or batch.item != row.item_code
            ):
                reject(codes.not_found)
        planned.append(Planned(row, batch))
    return planned


def _check_expiry(intent, planned):
    if intent.mode == EXPIRED_TO_QUARANTINE:
        # Only expired lots go to quarantine; an untracked row has no lot to have expired.
        if not all(entry.expired for entry in planned):
            reject("lot_not_expired")
    elif any(entry.expired for entry in planned):
        reject("lot_expired")


def _locations(site, order, intent):
    """(source, target) warehouses of the entry; ``location_mismatch`` for anything else."""
    wip = order.wip_warehouse
    if intent.command_type == TRANSFER_COMMAND_TYPE:
        source = intent.source_location
        if (
            not _usable(site, source)
            or source == wip
            or source == site.quarantine_warehouse
            # Another order's WIP: moving material between orders is a return and a transfer.
            or _is_an_order_wip(source)
        ):
            reject("location_mismatch")
        return source, wip
    if intent.command_type == RETURN_COMMAND_TYPE:
        configured = (
            site.return_warehouse if intent.mode == ORDER_RETURN else site.quarantine_warehouse
        )
        if (
            configured is None
            or intent.target_location != configured
            or site.return_warehouse == site.quarantine_warehouse
            or configured == wip
            or not _usable(site, configured)
            # Another order's WIP would hand this order's material to that order.
            or _is_an_order_wip(configured)
        ):
            reject("location_mismatch")
        return wip, configured
    return wip, None


def _extra_transfer_percentage():
    return flt(erp_settings.single("transfer_extra_materials_percentage"))


def _transfer_precision():
    return frappe.get_precision("Stock Entry Detail", "transfer_qty")


def _allowed(required, item_code):
    """The component's transferable total, as ERPNext's get_allowed_transfer_qty sums it."""
    extra = _extra_transfer_percentage()
    return sum(
        flt(row.required_qty) + flt(row.required_qty) * extra / 100
        for row in required
        if row.item_code == item_code
    )


def _transferred(required, item_code):
    return sum(flt(row.transferred_qty) for row in required if row.item_code == item_code)


def _requested_by_item(planned):
    totals = {}
    for entry in planned:
        totals[entry.row.item_code] = totals.get(entry.row.item_code, 0.0) + float(
            entry.row.quantity
        )
    return totals


def _check_transfer_requirement(required, planned):
    """At most required × (1 + extra %) − already transferred per component, under both bases.

    Computed in floats as ERPNext's ``_validate_no_excess_transfer`` computes it, so both decide
    alike at the bound; ERPNext checks it only under the BOM basis.
    """
    precision = _transfer_precision()
    for item_code, requested in _requested_by_item(planned).items():
        pending = _allowed(required, item_code) - _transferred(required, item_code)
        if flt(requested, precision) > max(0.0, flt(pending, precision)):
            reject("transfer_above_requirement")


def _recheck_transfer_requirement(required, planned):
    """After submit: what the order has received stays within the allowance."""
    precision = _transfer_precision()
    for item_code in _requested_by_item(planned):
        if flt(_transferred(required, item_code), precision) > flt(
            _allowed(required, item_code), precision
        ):
            reject("transfer_above_requirement")


def _check_stock(planned, warehouse, code):
    for entry in planned:
        if balance(entry.row.item_code, warehouse, entry.row.lot) < entry.row.quantity:
            reject(code)


# Entry --------------------------------------------------------------------------------------


def _sorted(planned):
    """Rows in item and lot order, so concurrent entries meet ERP rows in one order."""
    return sorted(planned, key=lambda entry: (entry.row.item_code, entry.row.lot or ""))


def _row_values(row, source, target):
    values = {
        "item_code": row.item_code,
        "qty": float(row.quantity),
        "uom": row.uom,
        "stock_uom": row.uom,
        "conversion_factor": 1,
        "s_warehouse": source,
        "t_warehouse": target,
    }
    if row.lot is not None:
        values.update({"use_serial_batch_fields": 1, "batch_no": row.lot})
    return values


def _new_entry(order, purpose, **header):
    entry = frappe.new_doc(STOCK_ENTRY)
    entry.purpose = purpose
    entry.company = order.company
    entry.work_order = order.name
    entry.update(header)
    entry.set_stock_entry_type()
    return entry


def _header(intent):
    """(purpose, is_return, For Quantity) of the entry a material intent posts."""
    if intent.command_type == TRANSFER_COMMAND_TYPE:
        return TRANSFER_FOR_MANUFACTURE, 0, Decimal(0)
    if intent.command_type == RETURN_COMMAND_TYPE:
        if intent.mode == ORDER_RETURN:
            return TRANSFER_FOR_MANUFACTURE, 1, Decimal(0)
        return PLAIN_TRANSFER, 0, Decimal(0)
    return CONSUMPTION, 0, Decimal(1)


def _build(context, order, intent, planned, source, target):
    purpose, is_return, _ = _header(intent)
    if intent.command_type == CONSUMPTION_COMMAND_TYPE:
        from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry

        # ERPNext's own consumption header (For Quantity 1); its proposed rows are replaced.
        entry = frappe.get_doc(make_stock_entry(order.name, CONSUMPTION, 1))
        entry.set("items", [])
    elif is_return:
        # make_stock_return_entry's header, with the explicit rows instead of its proposal.
        entry = _new_entry(
            order, purpose, is_return=1, from_bom=1, bom_no=order.bom_no, fg_completed_qty=0
        )
    elif purpose == TRANSFER_FOR_MANUFACTURE:
        entry = _new_entry(order, purpose, fg_completed_qty=0)
    else:
        entry = _new_entry(order, purpose)
    for entry_row in _sorted(planned):
        entry.append("items", _row_values(entry_row.row, source, target))
    entry.remarks = remarks_line(context.key, intent)
    return entry


def posted_rows(entry_name):
    """Each row of a submitted entry as (item, source, target, lot, stock quantity)."""
    rows = frappe.db.sql(
        """
        select detail.item_code, detail.s_warehouse, detail.t_warehouse, detail.is_finished_item,
            CAST(detail.transfer_qty AS CHAR) AS transfer_qty, detail.batch_no,
            detail.serial_and_batch_bundle
        from `tabStock Entry Detail` detail
        where detail.parent = %(name)s and detail.parenttype = 'Stock Entry'
        order by detail.idx asc
        """,
        {"name": entry_name},
        as_dict=True,
    )
    posted = []
    for row in rows:
        quantity = Decimal(row.transfer_qty)
        lot = row.batch_no or None
        if row.serial_and_batch_bundle:
            lots = frappe.db.sql(
                """
                select batch_no, CAST(sum(abs(qty)) AS CHAR) AS qty
                from `tabSerial and Batch Entry` where parent = %(bundle)s
                group by batch_no
                """,
                {"bundle": row.serial_and_batch_bundle},
                as_dict=True,
            )
            # One lot carrying the whole row; anything else is not the row that was planned.
            if len(lots) != 1 or not lots[0].batch_no or Decimal(lots[0].qty) != quantity:
                lot = ("unexpected bundle", row.serial_and_batch_bundle)
            else:
                lot = lots[0].batch_no
        posted.append(
            (
                bool(row.is_finished_item),
                row.item_code,
                row.s_warehouse or None,
                row.t_warehouse or None,
                lot,
                quantity,
            )
        )
    return posted


def _planned_rows(planned, source, target):
    return Counter(
        (False, entry.row.item_code, source, target, entry.row.lot, entry.row.quantity)
        for entry in planned
    )


def _check_posted(entry_name, order, intent, planned, source, target):
    header = frappe.db.sql(
        """
        select name, docstatus, purpose, is_return, work_order, posting_date, posting_time,
            CAST(fg_completed_qty AS CHAR) AS fg_completed_qty
        from `tabStock Entry` where name = %(name)s
        """,
        {"name": entry_name},
        as_dict=True,
    )[0]
    purpose, is_return, for_quantity = _header(intent)
    if (
        header.docstatus != 1
        or header.purpose != purpose
        or int(header.is_return or 0) != is_return
        or header.work_order != order.name
        or Decimal(header.fg_completed_qty or "0") != for_quantity
        or Counter(posted_rows(entry_name)) != _planned_rows(planned, source, target)
    ):
        reject("erp_validation")
    return header


def _recheck_order(order, intent, planned):
    """After submit, under the order's row lock: the order as it now stands."""
    current = op._order(order.name, for_update=True)
    if current is None:
        reject("order_not_found")
    _check_status(current, intent)
    op._check_fingerprint(current, intent)
    _check_order_supported(current)
    required = _check_required_items(current, intent.required_items_version)
    if intent.command_type == TRANSFER_COMMAND_TYPE:
        _recheck_transfer_requirement(required, planned)
    if intent.mode == EXPIRED_TO_QUARANTINE:
        _recheck_quarantined_lots(planned)
    return current


def _recheck_quarantined_lots(planned):
    """Each moved lot is still expired, read with its row locked.

    ERPNext checks no expiry on a plain transfer, so a lot whose expiry was moved later while this
    command waited would otherwise reach quarantine. The locking read returns the committed expiry
    and holds the row until commit, so a later change waits for this transaction.
    """
    for entry in planned:
        current = frappe.db.get_value(
            "Batch", entry.batch.name, ["name", "expiry_date"], as_dict=True, for_update=True
        )
        if (
            current is None
            or current.name != entry.batch.name
            or not op._expired(current.expiry_date)
        ):
            reject("lot_not_expired")


# ERPNext refusals ---------------------------------------------------------------------------


def _status_code(order):
    current = op._order(order.name)
    if current is None:
        return "order_not_found"
    if current.docstatus == 2:
        return "order_cancelled"
    if current.status == "Stopped":
        return "order_stopped"
    if current.status == "Closed":
        return "order_closed"
    return "erp_validation"


def _any_expired_now(planned):
    for entry in planned:
        if entry.batch is not None:
            current = op._batch(entry.batch.name)
            if current is not None and op._expired(current.expiry_date):
                return True
    return False


def _batch_refused(exc):
    """ERPNext refused a batch row's state.

    ``StockController.validate_serialized_batch`` raises ``BatchExpiredError`` for an expired
    batch on every Stock Entry except a Material Issue or a plain Material Transfer: a consumption
    entry and the order return are refused, a quarantine move is not. ``StockEntry.validate_batch``
    also refuses expired or disabled batches with a plain throw on Material Transfer for
    Manufacture and Manufacture entries.
    """
    from erpnext.exceptions import BatchExpiredError

    return isinstance(exc, BatchExpiredError) or op.raising_check(exc) == "batch_state"


def refusal_code(exc, order, intent, planned):
    """The stable code for an ERPNext ``ValidationError`` raised while posting a material entry."""
    if _batch_refused(exc):
        return "lot_expired" if _any_expired_now(planned) else "erp_validation"
    for error_class, code in op._typed_refusals():
        if isinstance(exc, error_class):
            if code == "insufficient_material" and intent.command_type != TRANSFER_COMMAND_TYPE:
                return "lot_short_in_wip"
            return code
    label = op.raising_check(exc, MATERIAL_REFUSALS)
    if label == "order_status":
        return _status_code(order)
    if label == "returned_above_unconsumed":
        return "lot_short_in_wip"
    if label is None or label == "finished_goods":
        return "erp_validation"
    return label


# The effect ---------------------------------------------------------------------------------


def _post(context, intent):
    op._check_deadline(intent)
    order = op._check_scope(context.site, intent)
    _check_status(order, intent)
    op._check_fingerprint(order, intent)
    required = _check_required_items(order, intent.required_items_version)
    _check_order_supported(order)
    planned = _check_rows(_components(required), intent.rows, MATERIAL_ROW_CODES)
    _check_expiry(intent, planned)
    _check_order_wip(context.site, order)
    source, target = _locations(context.site, order, intent)
    if intent.command_type == TRANSFER_COMMAND_TYPE:
        _check_transfer_requirement(required, planned)
        _check_stock(planned, source, "insufficient_material")
    else:
        _check_stock(planned, source, "lot_short_in_wip")

    op._require_posting_rights()
    op.take_posting_lock(order)
    entry = None
    try:
        entry = _build(context, order, intent, planned, source, target)
        entry.insert()
        entry.submit()
    except frappe.TimestampMismatchError as exc:
        raise CommandRetryable() from exc
    except frappe.ValidationError as exc:
        if op._backdated_by_a_concurrent_entry(exc, entry):
            raise CommandRetryable() from exc
        reject(refusal_code(exc, order, intent, planned))

    _recheck_order(order, intent, planned)
    header = _check_posted(entry.name, order, intent, planned, source, target)
    op._check_deadline(intent)
    op._index_after_commit([(STOCK_ENTRY, entry.name)])
    return _result(entry.name, header, intent, source, target), [
        {"doctype": STOCK_ENTRY, "name": entry.name}
    ]


def _result(entry_name, header, intent, source, target):
    zone = ser.system_zone(frappe.utils.get_system_timezone())
    result = {
        "stock_entry": entry_name,
        "posted_at": ser.erp_timestamp(
            op.posting_datetime(header.posting_date, header.posting_time), zone
        ),
        "source_warehouse": source,
    }
    if intent.command_type == RETURN_COMMAND_TYPE:
        result["mode"] = intent.mode
    if intent.command_type != CONSUMPTION_COMMAND_TYPE:
        result["target_warehouse"] = target
    return result


# Output payload version 2: explicit rows ----------------------------------------------------


def consumption_settings_supported():
    """Option A needs the per-BOM check off, and cost from consumption entries off while
    continuous consumption is on (ADR-0012 M3)."""
    if ser.flag(erp_settings.single("validate_components_quantities_per_bom")):
        return False
    return not (
        ser.flag(erp_settings.single("material_consumption"))
        and ser.flag(erp_settings.single("get_rm_cost_from_consumption_entry"))
    )


def bom_share(required_rows, produced, posted, order_qty, digits):
    """A component's share of one output (exact).

    Σ required × ``produced`` ÷ the order quantity, rounded half up to ``digits``, less ``posted``,
    and never below zero: ``produced`` is the good and lost quantity of the order's submitted
    outputs with this one, and ``posted`` what those outputs already posted of the component.
    Rounding each output's share on its own would drift over partial outputs (in whole units a
    share of 0.5 rounds to 1 every time, 0.4 to 0), and so would a share planned from the order's
    quantities alone once an earlier output is cancelled or posted by version 1 or in the ERP: the
    order's outputs then add up to the rounded share of its total whatever came before.
    """
    required = sum((Decimal(row.required_qty) for row in required_rows), Decimal(0))
    step = Decimal(1).scaleb(-digits)
    target = (required * produced / Decimal(order_qty)).quantize(step, rounding=ROUND_HALF_UP)
    return max((target - posted).quantize(step, rounding=ROUND_HALF_UP), Decimal(0))


def produced_so_far(order):
    """The good and lost quantity of the order's submitted Manufacture entries (exact)."""
    return Decimal(order.produced_qty or "0") + Decimal(order.process_loss_qty or "0")


def posted_by_outputs(order_name, item_codes, excluded=None):
    """What the order's submitted Manufacture entries posted of each component (exact).

    Their raw-material rows, as ERPNext's ``get_consumed_qty_by_item`` sums them for a Manufacture
    entry; consumption-only entries are measured records of their own and do not count.
    """
    rows = frappe.db.sql(
        """
        select coalesce(nullif(detail.original_item, ''), detail.item_code) as item_code,
            CAST(sum(detail.transfer_qty) AS CHAR) as quantity
        from `tabStock Entry` entry
        join `tabStock Entry Detail` detail
            on detail.parent = entry.name and detail.parenttype = 'Stock Entry'
        where entry.work_order = %(order)s and entry.purpose = 'Manufacture'
            and entry.docstatus = 1 and entry.name != %(excluded)s
            and ifnull(detail.s_warehouse, '') != '' and detail.is_finished_item = 0
        group by 1
        """,
        {"order": order_name, "excluded": excluded or ""},
        as_dict=True,
    )
    posted = {row.item_code: Decimal(row.quantity) for row in rows}
    return {item_code: posted.get(item_code, Decimal(0)) for item_code in item_codes}


class ExplicitRows:
    """The Manufacture entry's raw-material rows under ``explicit_rows`` (ADR-0012 M3).

    Measured components post exactly the consumption rows, from the WIP; every other included
    component posts its BOM share of good plus loss (:func:`bom_share`, cumulative over the order's
    outputs, net of what they already posted), under both backflush bases. Checked from plain
    reads before the lock; the shares are computed again under the lock from the order as it then
    stands, applied to the entry before insert, and checked again after submit: if another output
    changed the order's quantities or postings in between (an entry made directly in the ERP takes
    no companion lock), the command answers retryable and nothing is recorded.
    """

    def __init__(self, order, intent, material, site):
        self.order = order
        self.intent = intent
        self.material = material
        self.entry = None
        if not consumption_settings_supported():
            reject("consumption_settings_unsupported")
        _check_order_supported(order)
        _check_order_wip(site, order)
        required = _check_required_items(order, material.required_items_version)
        components = _components(required)
        measured = set(material.measured_items)
        if any(item_code not in components for item_code in measured):
            reject("component_not_required")
        self.planned = _check_rows(
            components, material.consumption, INPUT_ROW_CODES, measured=measured
        )
        for rows in components.values():
            if any(ser.flag(row.has_serial_no) for row in rows):
                reject("unsupported_order")
        for item_code, rows in components.items():
            if item_code not in measured and any(ser.flag(row.has_batch_no) for row in rows):
                reject("unmeasured_batch_component")
        if any(entry.expired for entry in self.planned):
            reject("input_lot_expired")
        _check_stock(self.planned, order.wip_warehouse, "lot_short_in_wip")
        self.components = components
        self.measured = measured
        self.unmeasured = sorted(set(components) - measured)
        self._plan_shares(produced_so_far(order), self._posted())

    def _posted(self, excluded=None):
        return posted_by_outputs(self.order.name, self.unmeasured, excluded)

    def _plan_shares(self, before, posted):
        self.before = before
        self.posted = posted
        self.shares = self._shares(before + self.intent.total_quantity, posted)
        if not self.planned and not self.shares:
            reject("consumption_not_recorded")

    def _shares(self, produced, posted):
        precision = frappe.get_precision("Stock Entry Detail", "qty")
        limit = _quantity_limit()
        shares = []
        for item_code in self.unmeasured:
            rows = self.components[item_code]
            uom = rows[0].stock_uom
            digits = 0 if op._whole_number_unit(uom) else precision
            share = bom_share(rows, produced, posted[item_code], self.order.qty, digits)
            if share >= limit:
                reject("precision_exceeded")
            if share > 0:
                shares.append((item_code, uom, share))
        return shares

    def rows(self):
        wip = self.order.wip_warehouse
        rows = [_row_values(entry.row, wip, None) for entry in _sorted(self.planned)]
        for item_code, uom, share in self.shares:
            rows.append(
                {
                    "item_code": item_code,
                    "qty": float(share),
                    "uom": uom,
                    "stock_uom": uom,
                    "conversion_factor": 1,
                    "s_warehouse": wip,
                }
            )
        return rows

    def apply(self, entry):
        """Replace ERPNext's raw-material rows; finished and secondary rows stay as built.

        Called under the companion's lock: the command's READ COMMITTED reads now see every
        output that committed while this one waited, so the shares are planned from them.
        """
        self.entry = entry
        current = op._order(self.order.name)
        if current is None:
            reject("order_not_found")
        before = produced_so_far(current)
        posted = self._posted()
        if before != self.before or posted != self.posted:
            self._plan_shares(before, posted)
        for row in [row for row in entry.items if row.s_warehouse and not row.is_finished_item]:
            entry.remove(row)
        kept = list(entry.items)
        entry.set("items", [])
        for values in self.rows():
            entry.append("items", values)
        for row in kept:
            entry.append("items", row)
        for index, row in enumerate(entry.items, 1):
            row.idx = index

    def planned_rows(self):
        wip = self.order.wip_warehouse
        expected = Counter(
            (False, entry.row.item_code, wip, None, entry.row.lot, entry.row.quantity)
            for entry in self.planned
        )
        expected.update(
            (False, item_code, wip, None, None, share) for item_code, _, share in self.shares
        )
        return expected

    def refusal(self, exc):
        """A code for ERPNext's refusal of a measured row, or None for version 1's mapping."""
        if _batch_refused(exc) and _any_expired_now(self.planned):
            return "input_lot_expired"
        if self._short_measured_row(exc):
            return "lot_short_in_wip"
        return None

    def _short_measured_row(self, exc):
        """ERPNext refused negative stock and a consumption row is short in the WIP.

        Read without the refused entry's own ledger rows. A short BOM share stays version 1's
        ``insufficient_material``; every batch component is measured.
        """
        from erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle import (
            BatchNegativeStockError,
        )
        from erpnext.stock.stock_ledger import NegativeStockError

        if not isinstance(exc, (NegativeStockError, BatchNegativeStockError)):
            return False
        excluded = self.entry.name if self.entry is not None and self.entry.name else ""
        wip = self.order.wip_warehouse
        return any(
            _balance(entry.row.item_code, wip, entry.row.lot, excluded) < entry.row.quantity
            for entry in self.planned
        )

    def recheck(self, current, entry_name):
        if not consumption_settings_supported():
            reject("consumption_settings_unsupported")
        _check_order_supported(current)
        _check_required_items(current, self.material.required_items_version)
        # Under the order's row lock, with this entry submitted: what the shares were planned
        # from must be the order's own, less this output (every Manufacture submit and cancel
        # updates the order's row, so none can change them until this transaction ends).
        if (
            produced_so_far(current) - self.intent.total_quantity != self.before
            or self._posted(excluded=entry_name) != self.posted
        ):
            raise CommandRetryable()

    def check_posted(self, entry_name):
        raw = Counter(row for row in posted_rows(entry_name) if not row[0] and row[2] is not None)
        if raw != self.planned_rows():
            reject("erp_validation")
