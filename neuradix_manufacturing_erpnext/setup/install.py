"""Install-time configuration for the least-privilege integration roles.

Frappe cannot add a standard DocPerm to ERPNext's Work Order from another app, so the Reader
role's read right is a Custom DocPerm. Adding the first Custom DocPerm copies Work Order's standard
permissions into Custom DocPerm (Frappe's normal Role Permission Manager behaviour); later
standard permission changes from ERPNext upgrades then need review on this site.

The Operator role (EN-02) holds no DocType permission at all: the command methods check it
themselves and write receipts with explicit server-side authorization.

The Poster role (EN-03) holds exactly the rights a Manufacture posting needs, as validated on
ERPNext v16.61.0 (ADR-0010): Work Order and BOM read; Stock Entry and Serial and Batch Bundle
create, write and submit; never cancel, amend or delete. Install and every migrate set exactly
these rows and delete any other Custom DocPerm granted to the role. As for Work Order, the first
Custom DocPerm on BOM, Stock Entry and Serial and Batch Bundle copies their standard rows into
Custom DocPerm.
The rights would allow any Stock Entry purpose; the route allowlist (``integration.auth``) and the
posting operation's fixed purpose are the control.
"""

import frappe
import frappe.permissions
from frappe.permissions import add_permission

from neuradix_manufacturing_erpnext.integration.constants import (
    INTEGRATION_ROLE,
    OPERATOR_ROLE,
    POSTER_ROLE,
)

WORK_ORDER = "Work Order"
GRANTED_RIGHTS = frozenset({"read"})
POSTING_RIGHTS = frozenset({"create", "write", "submit"})
# DocType -> the exact rights of the Poster role (permlevel 0, not if_owner).
POSTER_RIGHTS = {
    WORK_ORDER: GRANTED_RIGHTS,
    "BOM": GRANTED_RIGHTS,
    "Stock Entry": POSTING_RIGHTS,
    "Serial and Batch Bundle": POSTING_RIGHTS,
}
ROLE_DESCRIPTIONS = {
    INTEGRATION_ROLE: "Neuradix Manufacturing read-only integration principal. "
    "Grants Work Order read only; scope is limited by Neuradix Integration Principal.",
    OPERATOR_ROLE: "Neuradix Manufacturing command operator, held together with the Reader role. "
    "Allows submitting, fencing and looking up command receipts; grants no DocType permission.",
    POSTER_ROLE: "Neuradix Manufacturing output posting, held together with the Reader and "
    "Operator roles. Grants only Work Order and BOM read and Stock Entry and Serial and Batch "
    "Bundle create, write and submit; reachable only through the companion's command API.",
}


def after_install():
    ensure_integration_access()


def after_migrate():
    ensure_integration_access()


def before_uninstall():
    remove_integration_access()


def ensure_integration_access():
    ensure_role(INTEGRATION_ROLE)
    ensure_role(OPERATOR_ROLE)
    ensure_role(POSTER_ROLE)
    ensure_work_order_read()
    ensure_operator_has_no_permissions()
    ensure_poster_permissions()


def ensure_role(role_name=INTEGRATION_ROLE):
    if frappe.db.exists("Role", role_name):
        role = frappe.get_doc("Role", role_name)
        changed = False
        for fieldname, value in (("desk_access", 0), ("disabled", 0)):
            if role.get(fieldname) != value:
                role.set(fieldname, value)
                changed = True
        if changed:
            role.save(ignore_permissions=True)
        return
    frappe.get_doc(
        {
            "doctype": "Role",
            "role_name": role_name,
            "desk_access": 0,
            "description": ROLE_DESCRIPTIONS[role_name],
        }
    ).insert(ignore_permissions=True)


def ensure_operator_has_no_permissions():
    """Remove any Custom DocPerm granted to the Operator role (it must grant nothing)."""
    for name, parent in frappe.get_all(
        "Custom DocPerm", filters={"role": OPERATOR_ROLE}, fields=["name", "parent"], as_list=True
    ):
        frappe.delete_doc("Custom DocPerm", name, ignore_permissions=True, force=True)
        frappe.clear_cache(doctype=parent)


def ensure_work_order_read():
    """Exactly one Custom DocPerm row at permlevel 0 granting read and nothing else."""
    ensure_exact_permission(WORK_ORDER, INTEGRATION_ROLE, GRANTED_RIGHTS)


def permission_flags():
    """Every Check field of Custom DocPerm: the rights, ``mask`` and ``if_owner``."""
    meta = frappe.get_meta("Custom DocPerm")
    return [df.fieldname for df in meta.fields if df.fieldtype == "Check"]


def ensure_exact_permission(doctype, role, granted):
    """Exactly one Custom DocPerm row of ``role`` on ``doctype``: permlevel 0, ``granted`` only.

    Every other Check field is cleared, including ``mask``, which ``frappe.permissions.rights``
    does not list.
    """
    filters = {"parent": doctype, "role": role}
    rows = frappe.get_all("Custom DocPerm", filters=filters, pluck="name", order_by="name asc")
    if not rows:
        add_permission(doctype, role, 0)
        rows = frappe.get_all("Custom DocPerm", filters=filters, pluck="name", order_by="name asc")
    keep, extra = rows[0], rows[1:]
    for name in extra:
        frappe.delete_doc("Custom DocPerm", name, ignore_permissions=True, force=True)
    values = {flag: int(flag in granted) for flag in permission_flags()}
    values.update(permlevel=0, if_owner=0)
    frappe.db.set_value("Custom DocPerm", keep, values)
    frappe.clear_cache(doctype=doctype)


def ensure_poster_permissions():
    """The Poster role's exact rows; any Custom DocPerm on another DocType is deleted."""
    for name, parent in frappe.get_all(
        "Custom DocPerm",
        filters={"role": POSTER_ROLE, "parent": ["not in", sorted(POSTER_RIGHTS)]},
        fields=["name", "parent"],
        as_list=True,
    ):
        frappe.delete_doc("Custom DocPerm", name, ignore_permissions=True, force=True)
        frappe.clear_cache(doctype=parent)
    for doctype, granted in POSTER_RIGHTS.items():
        ensure_exact_permission(doctype, POSTER_ROLE, granted)


def remove_integration_access():
    roles = (INTEGRATION_ROLE, OPERATOR_ROLE, POSTER_ROLE)
    for name in frappe.get_all("Custom DocPerm", filters={"role": ["in", roles]}, pluck="name"):
        frappe.delete_doc("Custom DocPerm", name, ignore_permissions=True, force=True)
    for doctype in POSTER_RIGHTS:
        if only_standard_copies_remain(doctype):
            # Installing copied the DocType's standard rows into Custom DocPerm; nobody changed
            # them since, so return the DocType to its standard permissions.
            frappe.permissions.reset_perms(doctype)
        frappe.clear_cache(doctype=doctype)
    for role_name in roles:
        if frappe.db.exists("Role", role_name):
            # Keep the role record for audit history and existing assignments, but make it inert.
            frappe.db.set_value("Role", role_name, "disabled", 1)


def _permission_rows(doctype_table, doctype):
    fields = ["role", "permlevel", *permission_flags()]
    rows = frappe.get_all(doctype_table, filters={"parent": doctype}, fields=fields)
    return sorted(tuple(int(row[f]) if f != "role" else row[f] for f in fields) for row in rows)


def only_standard_copies_remain(doctype=WORK_ORDER):
    custom = _permission_rows("Custom DocPerm", doctype)
    return bool(custom) and custom == _permission_rows("DocPerm", doctype)
