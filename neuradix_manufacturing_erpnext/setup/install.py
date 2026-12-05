"""Install-time configuration for the least-privilege integration roles.

Frappe cannot add a standard DocPerm to ERPNext's Work Order from another app, so the Reader
role's read right is a Custom DocPerm. Adding the first Custom DocPerm copies Work Order's standard
permissions into Custom DocPerm (Frappe's normal Role Permission Manager behaviour); later
standard permission changes from ERPNext upgrades then need review on this site.

The Operator role (EN-02) holds no DocType permission at all: the command methods check it
themselves and write receipts with explicit server-side authorization.
"""

import frappe
import frappe.permissions
from frappe.permissions import add_permission, rights

from neuradix_manufacturing_erpnext.integration.constants import INTEGRATION_ROLE, OPERATOR_ROLE

WORK_ORDER = "Work Order"
GRANTED_RIGHTS = frozenset({"read"})
ROLE_DESCRIPTIONS = {
    INTEGRATION_ROLE: "Neuradix Manufacturing read-only integration principal. "
    "Grants Work Order read only; scope is limited by Neuradix Integration Principal.",
    OPERATOR_ROLE: "Neuradix Manufacturing command operator, held together with the Reader role. "
    "Allows submitting, fencing and looking up command receipts; grants no DocType permission.",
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
    ensure_work_order_read()
    ensure_operator_has_no_permissions()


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
    rows = frappe.get_all(
        "Custom DocPerm",
        filters={"parent": WORK_ORDER, "role": INTEGRATION_ROLE},
        pluck="name",
    )
    if not rows:
        add_permission(WORK_ORDER, INTEGRATION_ROLE, 0)
        rows = frappe.get_all(
            "Custom DocPerm",
            filters={"parent": WORK_ORDER, "role": INTEGRATION_ROLE},
            pluck="name",
        )
    keep, extra = rows[0], rows[1:]
    for name in extra:
        frappe.delete_doc("Custom DocPerm", name, ignore_permissions=True, force=True)
    values = {right: int(right in GRANTED_RIGHTS) for right in rights}
    values.update(permlevel=0, if_owner=0)
    frappe.db.set_value("Custom DocPerm", keep, values)
    frappe.clear_cache(doctype=WORK_ORDER)


def remove_integration_access():
    for name in frappe.get_all(
        "Custom DocPerm", filters={"parent": WORK_ORDER, "role": INTEGRATION_ROLE}, pluck="name"
    ):
        frappe.delete_doc("Custom DocPerm", name, ignore_permissions=True, force=True)
    if only_standard_copies_remain():
        # Installing copied Work Order's standard rows into Custom DocPerm; nobody changed them
        # since, so return the doctype to its standard permissions.
        frappe.permissions.reset_perms(WORK_ORDER)
    for role_name in (INTEGRATION_ROLE, OPERATOR_ROLE):
        if frappe.db.exists("Role", role_name):
            # Keep the role record for audit history and existing assignments, but make it inert.
            frappe.db.set_value("Role", role_name, "disabled", 1)
    frappe.clear_cache(doctype=WORK_ORDER)


def _permission_rows(doctype_table):
    fields = ["role", "permlevel", "if_owner", *rights]
    rows = frappe.get_all(doctype_table, filters={"parent": WORK_ORDER}, fields=fields)
    return sorted(tuple(int(row[f]) if f != "role" else row[f] for f in fields) for row in rows)


def only_standard_copies_remain():
    custom = _permission_rows("Custom DocPerm")
    return bool(custom) and custom == _permission_rows("DocPerm")
