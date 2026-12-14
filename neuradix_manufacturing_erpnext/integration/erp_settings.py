"""Site-wide ERPNext settings that output and material recording depend on (EN-03, ADR-0010,
ADR-0012).

They are read server-side as facts about the ERP site, without a DocType permission check (the
integration roles have no right on Manufacturing Settings): only the values below, no ledger
data. ``Manufacturing Settings`` is a single DocType, so its values are read as the exact text
stored in ``tabSingles`` and never through Frappe's per-request float cache.
"""

import frappe

from neuradix_manufacturing_erpnext.integration import serialization as ser

MANUFACTURING_SETTINGS = "Manufacturing Settings"
# Fields an output posting writes; the reported precision is the fewest digits any of them keeps.
POSTED_QUANTITY_FIELDS = (
    ("Stock Entry", "fg_completed_qty"),
    ("Stock Entry", "process_loss_qty"),
    ("Stock Entry Detail", "qty"),
    ("Stock Entry Detail", "transfer_qty"),
)


def single(field):
    rows = frappe.db.sql(
        "select value from `tabSingles` where doctype = %s and field = %s",
        (MANUFACTURING_SETTINGS, field),
    )
    return rows[0][0] if rows else None


def quantity_precision():
    return min(frappe.get_precision(doctype, field) for doctype, field in POSTED_QUANTITY_FIELDS)


def rounding_precision():
    """The most fraction digits any posted field keeps: ERPNext rounds each at its own."""
    return max(frappe.get_precision(doctype, field) for doctype, field in POSTED_QUANTITY_FIELDS)


def global_backflush_basis():
    return ser.backflush_basis(single("backflush_raw_materials_based_on"))


def describe():
    """The capability document's ``erp_settings`` member."""
    return {
        "overproduction_allowance_percentage": ser.allowance_decimal(
            single("overproduction_percentage_for_work_order")
        ),
        "quantity_precision": ser.precision(quantity_precision()),
        "backflush_basis": global_backflush_basis(),
        "order_created_batches": ser.flag(single("make_serial_no_batch_from_work_order")),
        # ADR-0012 M3 and M5: the facts the measured-rows policy needs.
        "extra_transfer_percentage": ser.allowance_decimal(
            single("transfer_extra_materials_percentage")
        ),
        "per_bom_component_check": ser.flag(single("validate_components_quantities_per_bom")),
        "continuous_consumption": ser.flag(single("material_consumption")),
        "cost_from_consumption_entries": ser.flag(single("get_rm_cost_from_consumption_entry")),
    }
