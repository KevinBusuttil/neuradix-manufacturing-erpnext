"""Material reads (ADR-0012 M11, M12; contract 0.7.0-draft) for one authorized site.

``stock_entries`` lists the submitted and cancelled Stock Entries that name one order, with
their rows; ``wip_stock`` lists the stock of one of the site's WIP warehouses by item and lot.
Manufacturing reconciles material with them: entries made directly in the ERP that name the
order, cancellations and amendments (B1), and movements in a shared WIP that name no order.

Only an Operator principal reads them, as for the posted-output read: the Reader role keeps the
Work Order disclosure alone. The order (or the warehouse's orders) must pass the same scope and
permission checks as the detail read; anything else answers 404. The documents are then read
server-side without a DocType permission check (the integration roles hold none on Stock Entry,
Bin or the stock ledger): only the members below, never a price, valuation, account or remarks
text. A row's warehouse outside the site's subtree is withheld (null, ``in_site`` false): raw
rows can name shared stores. Each page is one statement, so one read view covers every member
it returns, even at READ COMMITTED; nothing here takes a lock.
"""

import json
import re
from decimal import Decimal

import frappe

from neuradix_manufacturing_erpnext.integration import identity
from neuradix_manufacturing_erpnext.integration import serialization as ser
from neuradix_manufacturing_erpnext.integration import work_orders as reads
from neuradix_manufacturing_erpnext.integration.constants import (
    CONSUMPTION_COMMAND_TYPE,
    CONTRACT_VERSION,
    OUTPUT_COMMAND_TYPE,
    RECEIPT_COMMITTED,
    RECEIPT_DOCTYPE,
    REMARKS_PREFIXES,
    RETURN_COMMAND_TYPE,
    SCHEMA_STOCK_ENTRY_PAGE,
    SCHEMA_WIP_STOCK_PAGE,
    TRANSFER_COMMAND_TYPE,
)
from neuradix_manufacturing_erpnext.integration.output_posting import posting_datetime

CURSOR_STOCK_ENTRIES = "stock_entries"
CURSOR_WIP_STOCK = "wip_stock"
STOCK_ENTRY = "Stock Entry"
WAREHOUSE_NOT_FOUND_MESSAGE = "WIP warehouse not found in the authorized Manufacturing site"
MATERIAL_TRANSFER_FOR_MANUFACTURE = "Material Transfer for Manufacture"
# ERPNext purpose -> neutral kind; a transfer for manufacture is a return when is_return is set
# (ERPNext's make_stock_return_entry for a Work Order).
KINDS = {
    "Material Consumption for Manufacture": "consumption",
    "Manufacture": "output",
    "Material Transfer": "transfer",
}
# The kinds of entry each command type posts: a return posts the order's return, or a plain
# transfer of expired lots to quarantine. A receipt is reported only on an entry of these kinds.
POSTED_KINDS = {
    OUTPUT_COMMAND_TYPE: frozenset({"output"}),
    TRANSFER_COMMAND_TYPE: frozenset({"transfer_to_wip"}),
    RETURN_COMMAND_TYPE: frozenset({"return_from_wip", "transfer"}),
    CONSUMPTION_COMMAND_TYPE: frozenset({"consumption"}),
}
_KEY = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_PREFIX_TYPES = {prefix: command_type for command_type, prefix in REMARKS_PREFIXES.items()}
REMARKS_KEY = re.compile(
    "(" + "|".join(re.escape(prefix) for prefix in sorted(_PREFIX_TYPES)) + f") ({_KEY});"
)


def kind(purpose, is_return):
    if purpose == MATERIAL_TRANSFER_FOR_MANUFACTURE:
        return "return_from_wip" if ser.flag(is_return) else "transfer_to_wip"
    return KINDS.get(purpose or "", "other")


def _invalid(exc):
    raise frappe.ValidationError(str(exc)) from exc


def _serialize(label, build):
    try:
        return build()
    except ser.ContractValueError as exc:
        raise reads.ContractDataError(f"{label}: {exc}") from exc


def stock_entries(site_id, order, cursor=None, page_size=None):
    principal = identity.require_operator()
    site = principal.site(site_id)
    reads.visible_order(site, order)
    try:
        size = ser.page_size(page_size)
        zone, envelope = reads.read_context(site)
        position = after = None
        if cursor:
            position, after = ser.decode_scoped_cursor(
                cursor, CURSOR_STOCK_ENTRIES, site.site_id, order, positioned=True
            )
    except ser.ContractValueError as exc:
        _invalid(exc)

    entries = _entry_rows(order, position, after, size + 1)
    names = list(entries)
    page = names[:size]
    next_cursor = None
    if len(names) > size:
        last = entries[page[-1]][0]
        next_cursor = ser.encode_scoped_cursor(
            CURSOR_STOCK_ENTRIES, site.site_id, order, last.name, ser.erp_version(last.modified)
        )
    receipts = _receipts(site, {name: entries[name][0] for name in page})
    items = [
        _serialize(
            f"Stock Entry {name}",
            lambda name=name: _entry(site, entries[name], receipts.get(name), zone),
        )
        for name in page
    ]
    return {
        "schema": SCHEMA_STOCK_ENTRY_PAGE,
        "contract_version": CONTRACT_VERSION,
        **envelope,
        "work_order": order,
        "page_size": size,
        "items": items,
        "next_cursor": next_cursor,
    }


def _entry_rows(order, position, after, limit):
    """The page's entries with their rows and lots, from one statement, grouped by entry."""
    params = {"order": order, "limit": limit}
    condition = ""
    if position is not None:
        params.update(position=position, after=after)
        condition = (
            "and (modified > %(position)s or (modified = %(position)s and name > %(after)s))"
        )
    rows = frappe.db.sql(
        f"""
        select entry.name, entry.modified, entry.docstatus, entry.purpose, entry.is_return,
            entry.posting_date, entry.posting_time, entry.remarks,
            CAST(entry.fg_completed_qty AS CHAR) AS fg_completed_qty,
            CAST(entry.process_loss_qty AS CHAR) AS process_loss_qty,
            (
                select source.name from `tabStock Entry` source
                where source.name = entry.amended_from and source.work_order = entry.work_order
                    and source.docstatus in (1, 2)
            ) AS amended_from,
            (
                select amendment.name from `tabStock Entry` amendment
                where amendment.work_order = entry.work_order
                    and amendment.amended_from = entry.name and amendment.docstatus in (1, 2)
                order by amendment.creation desc, amendment.name desc limit 1
            ) AS amended_by,
            detail.name AS detail_name, detail.idx, detail.item_code,
            CAST(detail.transfer_qty AS CHAR) AS transfer_qty,
            detail.stock_uom, detail.s_warehouse, detail.t_warehouse, detail.is_finished_item,
            detail.secondary_item_type, detail.batch_no,
            bundle.name AS bundle_name, lot.batch_no AS lot_batch,
            CAST(lot.qty AS CHAR) AS lot_qty
        from (
            select name from `tabStock Entry`
            where work_order = %(order)s and docstatus in (1, 2) {condition}
            order by modified asc, name asc
            limit %(limit)s
        ) page
        join `tabStock Entry` entry on entry.name = page.name
        left join `tabStock Entry Detail` detail
            on detail.parent = entry.name and detail.parenttype = 'Stock Entry'
            and detail.parentfield = 'items'
        left join `tabSerial and Batch Bundle` bundle
            on bundle.voucher_type = 'Stock Entry' and bundle.voucher_no = entry.name
            and bundle.voucher_detail_no = detail.name
            and (
                (entry.docstatus = 1 and bundle.name = detail.serial_and_batch_bundle)
                or (
                    entry.docstatus = 2 and bundle.docstatus in (1, 2)
                    and bundle.type_of_transaction
                        = if(ifnull(detail.s_warehouse, '') != '', 'Outward', 'Inward')
                )
            )
        left join `tabSerial and Batch Entry` lot
            on lot.parent = bundle.name and lot.parenttype = 'Serial and Batch Bundle'
            and ifnull(lot.batch_no, '') != ''
        order by entry.modified asc, entry.name asc, detail.idx asc, detail.name asc, lot.idx asc
        """,
        params,
        as_dict=True,
    )
    entries = {}
    for row in rows:
        entries.setdefault(row.name, []).append(row)
    return entries


def _entry(site, rows, receipt, zone):
    header = rows[0]
    # One detail row per row name: Frappe keeps an explicit idx, so two rows can share a number.
    details = {}
    for row in rows:
        if row.detail_name is not None:
            details.setdefault(row.detail_name, []).append(row)
    numbers = sorted(int(parts[0].idx) for parts in details.values())
    if len(set(numbers)) != len(numbers):
        raise ser.ContractValueError("two rows share a row number")
    entry_kind = kind(header.purpose, header.is_return)
    output = entry_kind == "output"
    described = [
        _row(site, parts) for parts in sorted(details.values(), key=lambda p: int(p[0].idx))
    ]
    finished = sum(
        (Decimal(row["quantity"]) for row in described if row["role"] == "finished"), Decimal(0)
    )
    return {
        "stock_entry": header.name,
        "kind": entry_kind,
        "erp_purpose": header.purpose,
        "state": ser.lifecycle(header.docstatus),
        "version": ser.erp_version(header.modified),
        "posted_at": ser.erp_timestamp(
            posting_datetime(header.posting_date, header.posting_time), zone
        ),
        "amended_from": ser.optional_text(header.amended_from),
        "amended_by": ser.optional_text(header.amended_by),
        "for_quantity": ser.exact_decimal(header.fg_completed_qty),
        "finished_quantity": ser.exact_decimal(format(finished, "f")) if output else None,
        "process_loss_quantity": ser.exact_decimal(header.process_loss_qty) if output else None,
        "rows": described,
        "receipt": receipt,
    }


def _row(site, parts):
    row = parts[0]
    if ser.flag(row.is_finished_item):
        role = "finished"
    elif row.secondary_item_type:
        role = "secondary"
    else:
        role = "material"
    return {
        "row": int(row.idx),
        "item_code": row.item_code,
        "quantity": ser.exact_decimal(row.transfer_qty),
        "stock_uom": ser.optional_text(row.stock_uom),
        "role": role,
        "source": _location(site, row.s_warehouse),
        "target": _location(site, row.t_warehouse),
        "lots": _lots(row, parts),
    }


def _location(site, warehouse):
    if not warehouse:
        return None
    inside = warehouse in site.warehouses
    return {"warehouse": warehouse if inside else None, "in_site": inside}


def _lots(row, parts):
    """The row's lots: its own bundle's batches, else its batch field; null when it has none.

    A submitted row's bundle is the one it links: one leg, outward when the row has a source
    warehouse (a transfer's inward copy carries the same voucher row but is not linked). ERPNext
    unlinks the bundle and clears the batch field when it cancels the entry, keeping the bundle
    as cancelled, so a cancelled row's bundle is found by its voucher row and the same leg. More
    than one such bundle is refused rather than guessed. Quantities are magnitudes in the stock
    unit; one batch on several bundle rows is summed.
    """
    bundles = {part.bundle_name for part in parts if part.bundle_name}
    if len(bundles) > 1:
        raise ser.ContractValueError(f"row {row.idx} has more than one batch bundle for its leg")
    if row.bundle_name:
        totals = {}
        for part in parts:
            if part.lot_batch:
                quantity = abs(Decimal(ser.signed_decimal(part.lot_qty)))
                totals[part.lot_batch] = totals.get(part.lot_batch, Decimal(0)) + quantity
        if totals:
            return [
                {"code": code, "quantity": ser.exact_decimal(format(quantity, "f"))}
                for code, quantity in totals.items()
            ]
        return None
    if row.batch_no:
        return [{"code": row.batch_no, "quantity": ser.exact_decimal(row.transfer_qty)}]
    return None


def _receipts(site, headers):
    """Entry name -> ``{key, command_type}`` for entries a committed receipt of the site names.

    The remarks prefix only proposes a key. The receipt decides: committed, of this site, of the
    command type the prefix belongs to, naming exactly this Stock Entry, which is of a kind that
    command type posts. Committed receipts are final, so this separate read cannot contradict the
    page's.
    """
    candidates = {}
    for name, header in headers.items():
        match = REMARKS_KEY.match(header.remarks or "")
        command_type = _PREFIX_TYPES[match.group(1)] if match else None
        if match and kind(header.purpose, header.is_return) in POSTED_KINDS[command_type]:
            candidates[name] = (match.group(2), command_type)
    if not candidates:
        return {}
    keys = tuple(sorted({key for key, _ in candidates.values()}))
    stored = {
        row.name: row
        for row in frappe.db.sql(
            f"""
            select name, site_id, status, command_type, native_refs
            from `tab{RECEIPT_DOCTYPE}` where name in %(keys)s
            """,
            {"keys": keys},
            as_dict=True,
        )
    }
    found = {}
    for name, (key, command_type) in candidates.items():
        receipt = stored.get(key)
        if (
            receipt is not None
            and receipt.name == key
            and receipt.site_id == site.site_id
            and receipt.status == RECEIPT_COMMITTED
            and receipt.command_type == command_type
            and _names_entry(receipt.native_refs, name)
        ):
            found[name] = {"key": key, "command_type": command_type}
    return found


def _names_entry(native_refs, name):
    try:
        refs = json.loads(native_refs or "[]")
    except ValueError:
        return False
    return any(
        isinstance(ref, dict) and ref.get("doctype") == STOCK_ENTRY and ref.get("name") == name
        for ref in refs
    )


def wip_stock(site_id, warehouse, cursor=None, page_size=None):
    principal = identity.require_operator()
    site = principal.site(site_id)
    _require_wip(site, warehouse)
    try:
        size = ser.page_size(page_size)
        zone, envelope = reads.read_context(site)
        after = None
        if cursor:
            _, after = ser.decode_scoped_cursor(
                cursor, CURSOR_WIP_STOCK, site.site_id, warehouse, positioned=False
            )
    except ser.ContractValueError as exc:
        _invalid(exc)

    stock = _stock_rows(warehouse, after, size + 1)
    codes = list(stock)
    page = codes[:size]
    next_cursor = None
    if len(codes) > size:
        next_cursor = ser.encode_scoped_cursor(CURSOR_WIP_STOCK, site.site_id, warehouse, page[-1])
    items = [
        _serialize(f"Item {code} in {warehouse}", lambda code=code: _stock_item(stock[code]))
        for code in page
    ]
    return {
        "schema": SCHEMA_WIP_STOCK_PAGE,
        "contract_version": CONTRACT_VERSION,
        **envelope,
        "warehouse": warehouse,
        "page_size": size,
        "items": items,
        "next_cursor": next_cursor,
    }


def _require_wip(site, warehouse):
    """The warehouse is in the site's subtree and the WIP of an order the principal may read."""
    reads.require_role_read()
    if (
        not isinstance(warehouse, str)
        or not warehouse
        or len(warehouse) > ser.MAX_NAME_LENGTH
        or warehouse not in site.warehouses
    ):
        raise frappe.DoesNotExistError(WAREHOUSE_NOT_FOUND_MESSAGE)
    orders = reads.select_orders(site, [["wip_warehouse", "=", warehouse]], limit=1)
    if not orders or orders[0].wip_warehouse != warehouse:
        raise frappe.DoesNotExistError(WAREHOUSE_NOT_FOUND_MESSAGE)


def _stock_rows(warehouse, after, limit):
    """The page's items (non-zero ERP balance) with their lot balances, from one statement."""
    params = {"warehouse": warehouse, "limit": limit}
    condition = ""
    if after is not None:
        params["after"] = after
        condition = "and bin.item_code > %(after)s"
    rows = frappe.db.sql(
        f"""
        with page as (
            select bin.item_code, bin.stock_uom, bin.actual_qty, item.has_batch_no
            from `tabBin` bin
            join `tabItem` item on item.name = bin.item_code
            where bin.warehouse = %(warehouse)s and bin.actual_qty != 0 {condition}
            order by bin.item_code asc
            limit %(limit)s
        ),
        lots as (
            select ledger.item_code, lot.batch_no, sum(lot.qty) AS qty
            from page
            join `tabStock Ledger Entry` ledger on ledger.item_code = page.item_code
            join `tabSerial and Batch Entry` lot on lot.parent = ledger.serial_and_batch_bundle
            where ledger.warehouse = %(warehouse)s and ledger.is_cancelled = 0
                and ifnull(lot.batch_no, '') != ''
            group by ledger.item_code, lot.batch_no
            union all
            select ledger.item_code, ledger.batch_no, sum(ledger.actual_qty) AS qty
            from page
            join `tabStock Ledger Entry` ledger on ledger.item_code = page.item_code
            where ledger.warehouse = %(warehouse)s and ledger.is_cancelled = 0
                and ifnull(ledger.batch_no, '') != ''
                and ifnull(ledger.serial_and_batch_bundle, '') = ''
            group by ledger.item_code, ledger.batch_no
        )
        select page.item_code, page.stock_uom, page.has_batch_no,
            CAST(page.actual_qty AS CHAR) AS actual_qty,
            lots.batch_no, CAST(lots.qty AS CHAR) AS lot_qty
        from page
        left join lots on lots.item_code = page.item_code
        order by page.item_code asc, lots.batch_no asc
        """,
        params,
        as_dict=True,
    )
    stock = {}
    for row in rows:
        stock.setdefault(row.item_code, []).append(row)
    return stock


def _stock_item(rows):
    item = rows[0]
    lots = None
    if ser.flag(item.has_batch_no):
        totals = {}
        for row in rows:
            if row.batch_no:
                quantity = Decimal(ser.signed_decimal(row.lot_qty))
                totals[row.batch_no] = totals.get(row.batch_no, Decimal(0)) + quantity
        lots = [
            {"code": code, "quantity": ser.signed_decimal(format(quantity, "f"))}
            for code, quantity in sorted(totals.items())
            if quantity != 0
        ]
    return {
        "item_code": item.item_code,
        "stock_uom": ser.optional_text(item.stock_uom),
        "quantity": ser.signed_decimal(item.actual_qty),
        "lots": lots,
    }
