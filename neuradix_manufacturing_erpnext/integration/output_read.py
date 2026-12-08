"""Posted output read (EN-03): the Stock Entry a committed output receipt references, as it is now.

The entry is the one with the receipt's name whose remarks begin with the intent's key; a name now
held by another entry (naming series reuse a deleted name) reads as deleted.

Manufacturing reconciles with it: cancellations, amendments and deletions done in the ERP. Only an
Operator principal authorized for the receipt's site reads it, and only for a committed receipt of
``neuradix.erpnext.record_production_output``; anything else answers 404 ``OutputNotFound``. The
entry is read server-side, without a DocType permission check (the Reader and Operator roles have
none on Stock Entry or Batch): only the members below, never a ledger, valuation or account.
"""

import json
from decimal import Decimal

import frappe

from neuradix_manufacturing_erpnext.integration import command_request as cr
from neuradix_manufacturing_erpnext.integration import commands, identity
from neuradix_manufacturing_erpnext.integration import serialization as ser
from neuradix_manufacturing_erpnext.integration.command_errors import OutputNotFound
from neuradix_manufacturing_erpnext.integration.constants import (
    OUTPUT_COMMAND_TYPE,
    RECEIPT_COMMITTED,
    SCHEMA_PRODUCTION_OUTPUT,
)
from neuradix_manufacturing_erpnext.integration.output_posting import posting_datetime
from neuradix_manufacturing_erpnext.integration.output_request import remarks_prefix

STOCK_ENTRY = "Stock Entry"


def production_output(site_id, key):
    principal = identity.require_operator()
    key = cr.command_key(key)
    site = principal.site(site_id)
    with commands.command_transaction():
        stored = commands.read_receipt(key)
        if (
            stored is None
            or stored.site_id != site.site_id
            or stored.status != RECEIPT_COMMITTED
            or stored.command_type != OUTPUT_COMMAND_TYPE
        ):
            raise OutputNotFound()
        entry_name = _entry_reference(stored.native_refs)
        zone, body = commands.envelope(SCHEMA_PRODUCTION_OUTPUT, site, key)
        body["output"] = describe(entry_name, key, zone)
    return body


def _entry_reference(native_refs):
    for ref in json.loads(native_refs or "[]"):
        if ref.get("doctype") == STOCK_ENTRY:
            return ref["name"]
    raise ser.ContractValueError("A committed output receipt names no Stock Entry")


def describe(entry_name, key, zone):
    # One statement, so one read view even at READ COMMITTED: the identity check below covers
    # every member returned. Separate statements could pair this entry's header with the rows,
    # amendment or batch of another entry given its name in between (deleted, then reused).
    rows = frappe.db.sql(
        """
        select entry.name, entry.docstatus, entry.modified, entry.posting_date,
            entry.posting_time, entry.work_order, entry.remarks,
            CAST(entry.process_loss_qty AS CHAR) AS process_loss_qty,
            (
                select amendment.name from `tabStock Entry` amendment
                where amendment.amended_from = entry.name
                order by amendment.creation desc, amendment.name desc limit 1
            ) AS amended_by,
            detail.idx, detail.item_code, CAST(detail.transfer_qty AS CHAR) AS transfer_qty,
            detail.stock_uom, detail.s_warehouse, detail.t_warehouse, detail.is_finished_item,
            detail.batch_no, batch.name AS batch_id, batch.item AS batch_item,
            batch.manufacturing_date, batch.expiry_date, batch.reference_doctype,
            batch.reference_name
        from `tabStock Entry` entry
        left join `tabStock Entry Detail` detail
            on detail.parent = entry.name and detail.parenttype = 'Stock Entry'
            and detail.parentfield = 'items'
        left join `tabBatch` batch
            on batch.name = detail.batch_no and detail.is_finished_item = 1
        where entry.name = %(name)s
        order by detail.idx asc
        """,
        {"name": entry_name},
        as_dict=True,
    )
    if (
        not rows
        or rows[0].name != entry_name
        or not (rows[0].remarks or "").startswith(remarks_prefix(key))
    ):
        # Gone, or the name now belongs to another entry: Frappe reuses the newest name of a
        # naming series once its document is deleted. Remarks are fixed once submitted.
        return _deleted(entry_name)
    header = rows[0]
    items = [row for row in rows if row.idx is not None]
    finished = [row for row in items if row.is_finished_item]
    finished_batch = next((row for row in finished if row.batch_no), None)
    return {
        "stock_entry": entry_name,
        "state": ser.lifecycle(header.docstatus),
        "version": ser.erp_version(header.modified),
        "posted_at": ser.erp_timestamp(
            posting_datetime(header.posting_date, header.posting_time), zone
        ),
        "work_order": header.work_order,
        "amended_by": header.amended_by,
        "finished_quantity": ser.exact_decimal(
            sum((Decimal(row.transfer_qty) for row in finished), Decimal(0))
        ),
        "process_loss_quantity": ser.exact_decimal(header.process_loss_qty),
        "rows": [_row(row) for row in items],
        "batch": _batch(finished_batch) if finished_batch else None,
    }


def _deleted(entry_name):
    return {
        "stock_entry": entry_name,
        "state": "deleted",
        "version": None,
        "posted_at": None,
        "work_order": None,
        "amended_by": None,
        "finished_quantity": None,
        "process_loss_quantity": None,
        "rows": [],
        "batch": None,
    }


def _row(row):
    return {
        "row": row.idx,
        "item_code": row.item_code,
        "quantity": ser.exact_decimal(row.transfer_qty),
        "stock_uom": ser.optional_text(row.stock_uom),
        "source_warehouse": ser.optional_text(row.s_warehouse),
        "target_warehouse": ser.optional_text(row.t_warehouse),
        "finished": ser.flag(row.is_finished_item),
        "batch_no": ser.optional_text(row.batch_no),
    }


def _batch(row):
    if row.batch_id is None:
        return None
    return {
        "batch_id": row.batch_id,
        "item_code": row.batch_item,
        "manufacturing_date": ser.erp_date(row.manufacturing_date),
        "expiry_date": ser.erp_date(row.expiry_date),
        "reference_doctype": ser.optional_text(row.reference_doctype),
        "reference_name": ser.optional_text(row.reference_name),
    }
