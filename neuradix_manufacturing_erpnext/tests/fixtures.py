"""Synthetic, idempotent ERPNext fixtures for real-site EN-01 tests.

Two companies and three Manufacturing sites with distinct scopes. All names are fictitious test
data; nothing here is customer configuration. Base fixtures are committed because HTTP tests run
in a separate request thread and database connection that cannot see uncommitted rows.
"""

from dataclasses import dataclass

import frappe
from frappe.utils import add_to_date, flt, now_datetime

from neuradix_manufacturing_erpnext.integration.constants import (
    INTEGRATION_ROLE,
    OPERATOR_ROLE,
    POSTER_ROLE,
    PRINCIPAL_DOCTYPE,
    SITE_DOCTYPE,
)

UOM = "Kg"
FG_ITEM = "NX-TEST-FG-01"
RM_ITEM = "NX-TEST-RM-01"
RM_ITEM_2 = "NX-TEST-RM-02"
# Output posting (EN-03): a batch-tracked finished item with an expiry derived from shelf life.
LOT_ITEM = "NX-TEST-FG-LOT"
LOT_SHELF_LIFE_DAYS = 30
# Material reads (ADR-0012): a finished item whose BOM has an untracked and a batch component.
MATERIAL_FG_ITEM = "NX-TEST-FG-MAT"
RM_LOT_ITEM = "NX-TEST-RM-LOT"
# Output version 2's BOM shares: a BOM made for 3 units, so a unit's share is a third, with a
# component counted in a whole-number unit.
WHOLE_UOM = "NX Whole Unit"
RM_WHOLE_ITEM = "NX-TEST-RM-WHOLE"
THIRDS_FG_ITEM = "NX-TEST-FG-THIRDS"
OPERATION = "NX Test Blending"
WORKSTATION = "NX Test Blender"


@dataclass(frozen=True)
class CompanyFixture:
    name: str
    abbr: str

    def warehouse(self, label):
        return f"{label} - {self.abbr}"


ALPHA = CompanyFixture("NX Test Alpha Manufacturing Ltd", "NXA")
BETA = CompanyFixture("NX Test Beta Manufacturing Ltd", "NXB")

SITE_A1 = "NXT-A1"
SITE_A2 = "NXT-A2"
SITE_B1 = "NXT-B1"
SITES = {
    SITE_A1: (ALPHA, "Plant A1"),
    SITE_A2: (ALPHA, "Plant A2"),
    SITE_B1: (BETA, "Plant B1"),
}

USER_A1 = "nx-int-a1@example.test"  # principal for NXT-A1 only
USER_MULTI = "nx-int-multi@example.test"  # principal for NXT-A2 and NXT-B1
USER_NO_RECORD = "nx-int-norecord@example.test"  # role but no principal record
USER_DISABLED = "nx-int-disabled@example.test"  # role and a disabled principal
USER_PLAIN = "nx-plain@example.test"  # authenticated, no roles
USER_MFG = "nx-mfg-user@example.test"  # ERPNext Manufacturing User, not an integration principal
# Command (EN-02) principals hold the Reader and Operator roles.
USER_OP_A1 = "nx-op-a1@example.test"  # operator for NXT-A1
USER_OP_A1_ROTATED = "nx-op-a1-rotated@example.test"  # a second (rotated) operator for NXT-A1
USER_OP_B1 = "nx-op-b1@example.test"  # operator for NXT-B1 (other Company)
USER_OP_ONLY = "nx-op-only@example.test"  # Operator role without Reader: not a principal
USER_OP_DISABLED = "nx-op-disabled@example.test"  # operator whose principal record is disabled
USER_OP_DISABLED_USER = "nx-op-disabled-user@example.test"  # operator whose User is disabled
USER_OP_EXTRA = "nx-op-extra@example.test"  # operator principal that later gained Stock User
OPERATOR_ROLES = [INTEGRATION_ROLE, OPERATOR_ROLE]
# Output posting (EN-03) principals hold the Reader, Operator and Poster roles.
USER_POST_A1 = "nx-post-a1@example.test"  # poster for NXT-A1
USER_POST_B1 = "nx-post-b1@example.test"  # poster for NXT-B1 (other Company)
# Reader and Poster without Operator, with a principal record: the role rule alone denies it.
USER_POST_NO_OP = "nx-post-noop@example.test"
POSTER_ROLES = [INTEGRATION_ROLE, OPERATOR_ROLE, POSTER_ROLE]
POSTER_USERS = (USER_POST_A1, USER_POST_B1, USER_POST_NO_OP)
OPERATOR_USERS = (
    USER_OP_A1,
    USER_OP_A1_ROTATED,
    USER_OP_B1,
    USER_OP_ONLY,
    USER_OP_DISABLED,
    USER_OP_DISABLED_USER,
    USER_OP_EXTRA,
)
FIXTURE_USERS = (
    USER_A1,
    USER_MULTI,
    USER_NO_RECORD,
    USER_DISABLED,
    USER_PLAIN,
    USER_MFG,
    *OPERATOR_USERS,
    *POSTER_USERS,
)

WIP = "WIP"
FG = "FG"
# Material operations (ADR-0012 increment 2): synthetic warehouses inside NXT-A1's subtree. The
# return and quarantine warehouses are the site's configured locations; none is a customer's.
STORES = "Stores"
RETURNS = "Returns"
QUARANTINE = "Quarantine"


def site_warehouse(site_id, kind):
    company, plant = SITES[site_id]
    return company.warehouse(f"{plant} {kind}")


def ensure_base_fixtures():
    """Create (or reuse) every shared fixture and commit. Safe to call from any test class."""
    ensure_uom(UOM)
    # Committed HTTP-test orders keep open Job Cards; without this, ERPNext capacity planning
    # eventually refuses new orders on a reused disposable site (CapacityError).
    frappe.db.set_single_value("Manufacturing Settings", "disable_capacity_planning", 1)
    for company in (ALPHA, BETA):
        ensure_company(company)
    for site_id, (company, plant) in SITES.items():
        root = ensure_warehouse(company, plant, company.warehouse("All Warehouses"), is_group=1)
        ensure_warehouse(company, f"{plant} {WIP}", root)
        ensure_warehouse(company, f"{plant} {FG}", root)
        ensure_site(site_id, company, root)
    ensure_item(FG_ITEM, "NX Test Finished Blend")
    ensure_item(RM_ITEM, "NX Test Base Powder")
    ensure_item(RM_ITEM_2, "NX Test Additive")
    ensure_operation()
    ensure_bom(ALPHA, [(RM_ITEM, "2.25")], with_operation=True)
    ensure_bom(ALPHA, [(RM_ITEM, "2.25"), (RM_ITEM_2, "0.125")], index=2, default=False)
    ensure_bom(BETA, [(RM_ITEM, "3")])
    ensure_user(USER_A1, [INTEGRATION_ROLE])
    ensure_user(USER_MULTI, [INTEGRATION_ROLE])
    ensure_user(USER_NO_RECORD, [INTEGRATION_ROLE])
    ensure_user(USER_DISABLED, [INTEGRATION_ROLE])
    ensure_user(USER_PLAIN, [])
    ensure_user(USER_MFG, ["Manufacturing User"])
    ensure_principal(USER_A1, [SITE_A1])
    ensure_principal(USER_MULTI, [SITE_A2, SITE_B1])
    ensure_principal(USER_DISABLED, [SITE_A1], enabled=0)
    ensure_operator_fixtures()
    frappe.db.commit()
    for user in FIXTURE_USERS:
        frappe.clear_cache(user=user)


def ensure_operator_fixtures():
    for user in (USER_OP_A1, USER_OP_A1_ROTATED, USER_OP_DISABLED, USER_OP_DISABLED_USER):
        ensure_user(user, OPERATOR_ROLES)
        ensure_principal(user, [SITE_A1], enabled=int(user != USER_OP_DISABLED))
    ensure_user(USER_OP_B1, OPERATOR_ROLES)
    ensure_principal(USER_OP_B1, [SITE_B1])
    ensure_user(USER_OP_ONLY, [OPERATOR_ROLE])
    # A principal saved while valid, whose user then gained another role.
    ensure_user(USER_OP_EXTRA, OPERATOR_ROLES)
    ensure_principal(USER_OP_EXTRA, [SITE_A1])
    ensure_user(USER_OP_EXTRA, [*OPERATOR_ROLES, "Stock User"])
    for user in OPERATOR_USERS:
        frappe.db.set_value("User", user, "enabled", int(user != USER_OP_DISABLED_USER))


def ensure_posting_fixtures(stock="100000"):
    """Batch item, its BOM, poster principals and raw material in each company's Stores; commits."""
    ensure_base_fixtures()
    ensure_item(LOT_ITEM, "NX Test Lot Blend", batch=True)
    ensure_bom(ALPHA, [(RM_ITEM, "2")], item=LOT_ITEM)
    ensure_user(USER_POST_A1, POSTER_ROLES)
    ensure_principal(USER_POST_A1, [SITE_A1])
    ensure_user(USER_POST_B1, POSTER_ROLES)
    ensure_principal(USER_POST_B1, [SITE_B1])
    ensure_user(USER_POST_NO_OP, [INTEGRATION_ROLE, POSTER_ROLE])
    ensure_principal(USER_POST_NO_OP, [SITE_A1])
    for company in (ALPHA, BETA):
        for item_code in (RM_ITEM, RM_ITEM_2):
            ensure_stock(company, item_code, stock)
    frappe.db.commit()
    for user in POSTER_USERS:
        frappe.clear_cache(user=user)


def ensure_material_fixtures():
    """The posting fixtures plus a batch- and expiry-tracked component and its BOM; commits."""
    ensure_posting_fixtures()
    ensure_item(RM_LOT_ITEM, "NX Test Batch Powder", batch=True)
    ensure_item(MATERIAL_FG_ITEM, "NX Test Measured Blend")
    ensure_bom(ALPHA, [(RM_ITEM, "2"), (RM_LOT_ITEM, "1")], item=MATERIAL_FG_ITEM)
    ensure_uom(WHOLE_UOM, whole=True)
    ensure_item(RM_WHOLE_ITEM, "NX Test Counted Part", uom=WHOLE_UOM)
    ensure_item(THIRDS_FG_ITEM, "NX Test Thirds Blend")
    ensure_bom(
        ALPHA,
        [(RM_ITEM, "2"), (RM_LOT_ITEM, "3"), (RM_WHOLE_ITEM, "1", WHOLE_UOM)],
        item=THIRDS_FG_ITEM,
        quantity=3,
    )
    frappe.db.commit()


def ensure_material_posting_fixtures(stock="100000"):
    """The material fixtures plus NXT-A1's store, return and quarantine warehouses; commits.

    The site's return and quarantine locations are configured on the site record (Kevin's
    increment 2 decision 2: per site, synthetic for tests). Untracked raw material is kept in the
    site's store, which lies inside the site's subtree as a transfer source must.
    """
    ensure_material_fixtures()
    company, plant = SITES[SITE_A1]
    root = company.warehouse(plant)
    for kind in (STORES, RETURNS, QUARANTINE):
        ensure_warehouse(company, f"{plant} {kind}", root)
    ensure_site_locations(
        SITE_A1, site_warehouse(SITE_A1, RETURNS), site_warehouse(SITE_A1, QUARANTINE)
    )
    for item_code in (RM_ITEM, RM_ITEM_2, RM_WHOLE_ITEM):
        ensure_stock(company, item_code, stock, warehouse=site_warehouse(SITE_A1, STORES))
    frappe.db.commit()


def ensure_site_locations(site_id, return_warehouse, quarantine_warehouse):
    site = frappe.get_doc(SITE_DOCTYPE, site_id)
    if (site.return_warehouse, site.quarantine_warehouse) != (
        return_warehouse,
        quarantine_warehouse,
    ):
        site.return_warehouse = return_warehouse
        site.quarantine_warehouse = quarantine_warehouse
        site.save()


def receive_lot(company, item_code, qty, code, warehouse=None, expiry_date=None):
    """A new batch ``code`` of ``item_code`` made today, received into ``warehouse`` (default:
    the company's Stores)."""
    frappe.get_doc(
        {
            "doctype": "Batch",
            "batch_id": code,
            "item": item_code,
            "manufacturing_date": now_datetime().date(),
            **({"expiry_date": expiry_date} if expiry_date else {}),
        }
    ).insert()
    entry = frappe.get_doc(
        {
            "doctype": "Stock Entry",
            "stock_entry_type": "Material Receipt",
            "purpose": "Material Receipt",
            "company": company.name,
            "items": [
                {
                    "item_code": item_code,
                    "qty": flt(qty),
                    "t_warehouse": warehouse or company.warehouse("Stores"),
                    "basic_rate": 10,
                    "uom": UOM,
                    "conversion_factor": 1,
                    "use_serial_batch_fields": 1,
                    "batch_no": code,
                }
            ],
        }
    )
    entry.insert()
    entry.submit()
    return entry


def stock_entry(company, purpose, rows, work_order=None, **header):
    """A submitted Stock Entry with explicit rows ``(item, qty, source, target, batch)``."""
    entry = frappe.get_doc(
        {
            "doctype": "Stock Entry",
            "stock_entry_type": purpose,
            "purpose": purpose,
            "company": company.name,
            "work_order": work_order,
            "fg_completed_qty": 0,
            "items": [
                {
                    "item_code": item_code,
                    "qty": flt(qty),
                    "s_warehouse": source,
                    "t_warehouse": target,
                    "uom": UOM,
                    "conversion_factor": 1,
                    "use_serial_batch_fields": int(bool(batch)),
                    "batch_no": batch,
                }
                for item_code, qty, source, target, batch in rows
            ],
            **header,
        }
    )
    entry.insert()
    entry.submit()
    return entry


def ensure_stock(company, item_code, minimum, warehouse=None):
    """At least ``minimum`` of ``item_code`` in ``warehouse`` (default: the company's Stores)."""
    warehouse = warehouse or company.warehouse("Stores")
    current = flt(
        frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": warehouse}, "actual_qty")
    )
    if current >= flt(minimum):
        return
    entry = frappe.get_doc(
        {
            "doctype": "Stock Entry",
            "stock_entry_type": "Material Receipt",
            "purpose": "Material Receipt",
            "company": company.name,
            "items": [
                {
                    "item_code": item_code,
                    "qty": flt(minimum) - current,
                    "t_warehouse": warehouse,
                    "basic_rate": 10,
                    "uom": frappe.db.get_value("Item", item_code, "stock_uom") or UOM,
                    "conversion_factor": 1,
                }
            ],
        }
    )
    entry.insert()
    entry.submit()


def ensure_uom(name, whole=False):
    if not frappe.db.exists("UOM", name):
        frappe.get_doc(
            {"doctype": "UOM", "uom_name": name, "must_be_whole_number": int(whole)}
        ).insert()
    else:
        frappe.db.set_value("UOM", name, "must_be_whole_number", int(whole))


def ensure_company(company):
    if frappe.db.exists("Company", company.name):
        return
    frappe.get_doc(
        {
            "doctype": "Company",
            "company_name": company.name,
            "abbr": company.abbr,
            "default_currency": "USD",
            "country": "United States",
            "create_chart_of_accounts_based_on": "Standard Template",
            "chart_of_accounts": "Standard",
        }
    ).insert()


def ensure_warehouse(company, label, parent, is_group=0):
    name = company.warehouse(label)
    if not frappe.db.exists("Warehouse", name):
        frappe.get_doc(
            {
                "doctype": "Warehouse",
                "warehouse_name": label,
                "company": company.name,
                "parent_warehouse": parent,
                "is_group": is_group,
            }
        ).insert()
    return name


def ensure_site(site_id, company, root):
    if frappe.db.exists(SITE_DOCTYPE, site_id):
        return
    frappe.get_doc(
        {
            "doctype": SITE_DOCTYPE,
            "site_id": site_id,
            "site_name": f"Synthetic {site_id}",
            "company": company.name,
            "root_warehouse": root,
        }
    ).insert()


def ensure_item(code, item_name, batch=False, uom=UOM):
    if frappe.db.exists("Item", code):
        return
    group = "Products" if frappe.db.exists("Item Group", "Products") else "All Item Groups"
    item = {
        "doctype": "Item",
        "item_code": code,
        "item_name": item_name,
        "item_group": group,
        "stock_uom": uom,
        "is_stock_item": 1,
        "include_item_in_manufacturing": 1,
        "valuation_rate": 10,
    }
    if batch:
        item.update(
            has_batch_no=1,
            create_new_batch=0,
            has_expiry_date=1,
            shelf_life_in_days=LOT_SHELF_LIFE_DAYS,
        )
    frappe.get_doc(item).insert()


def ensure_operation():
    if not frappe.db.exists("Workstation", WORKSTATION):
        frappe.get_doc(
            {"doctype": "Workstation", "workstation_name": WORKSTATION, "production_capacity": 1}
        ).insert()
    if not frappe.db.exists("Operation", OPERATION):
        frappe.get_doc(
            {"doctype": "Operation", "name": OPERATION, "workstation": WORKSTATION}
        ).insert()


def boms(company, item=FG_ITEM):
    return frappe.get_all(
        "BOM",
        filters={"item": item, "company": company.name, "docstatus": 1},
        pluck="name",
        order_by="creation asc",
    )


def ensure_bom(
    company, materials, index=1, default=True, with_operation=False, item=FG_ITEM, quantity=1
):
    """A submitted BOM of ``quantity`` units; ``materials`` are (item, qty) or (item, qty, uom)."""
    existing = boms(company, item)
    if len(existing) >= index:
        return existing[index - 1]
    bom = frappe.get_doc(
        {
            "doctype": "BOM",
            "item": item,
            "company": company.name,
            "currency": "USD",
            "quantity": quantity,
            "is_active": 1,
            "is_default": int(default),
            "with_operations": int(with_operation),
            "rm_cost_as_per": "Valuation Rate",
        }
    )
    for item_code, qty, *uom in materials:
        bom.append(
            "items",
            {"item_code": item_code, "qty": flt(qty), "uom": uom[0] if uom else UOM, "rate": 10},
        )
    if with_operation:
        bom.append(
            "operations",
            {"operation": OPERATION, "workstation": WORKSTATION, "time_in_mins": 37.5},
        )
    bom.insert()
    bom.submit()
    return bom.name


def ensure_user(email, roles):
    if not frappe.db.exists("User", email):
        frappe.get_doc(
            {
                "doctype": "User",
                "email": email,
                "first_name": email.split("@", 1)[0],
                "send_welcome_email": 0,
                "enabled": 1,
            }
        ).insert(ignore_permissions=True)
    user = frappe.get_doc("User", email)
    wanted = set(roles)
    current = {row.role for row in user.roles}
    if current != wanted:
        user.set("roles", [])
        for role in sorted(wanted):
            user.append("roles", {"role": role})
        user.save(ignore_permissions=True)
    frappe.clear_cache(user=email)
    return user


def ensure_principal(user, sites, enabled=1):
    if frappe.db.exists(PRINCIPAL_DOCTYPE, user):
        doc = frappe.get_doc(PRINCIPAL_DOCTYPE, user)
    else:
        doc = frappe.new_doc(PRINCIPAL_DOCTYPE)
        doc.user = user
    doc.enabled = enabled
    doc.set("sites", [{"site": site} for site in sites])
    doc.save()
    return doc


def make_work_order(
    site_id, qty="12.5", bom_index=1, submit=True, skip_transfer=False, item=FG_ITEM, **extra
):
    """Create an order whose WIP and Target warehouses lie inside ``site_id``'s subtree."""
    company, _plant = SITES[site_id]
    wo = frappe.new_doc("Work Order")
    wo.update(
        {
            "production_item": item,
            "bom_no": boms(company, item)[bom_index - 1],
            "company": company.name,
            "qty": flt(qty),
            # ERPNext's own test helper sets this too; the desk client normally fetches it.
            "stock_uom": frappe.db.get_value("Item", item, "stock_uom"),
            "fg_warehouse": site_warehouse(site_id, FG),
            "wip_warehouse": None if skip_transfer else site_warehouse(site_id, WIP),
            "skip_transfer": int(skip_transfer),
            "source_warehouse": company.warehouse("Stores"),
            "planned_start_date": now_datetime(),
            "planned_end_date": add_to_date(now_datetime(), hours=6),
            "transfer_material_against": "Work Order",
        }
    )
    wo.update(extra)
    wo.get_items_and_operations_from_bom()
    for row in wo.required_items:
        row.source_warehouse = company.warehouse("Stores")
    wo.insert()
    if submit:
        wo.submit()
    return wo


def make_plan_orders(
    site_id, planned="10", quantities=("6", "4"), bom_index=1, item=FG_ITEM, **order_extra
):
    """A submitted Production Plan with one row for ``item`` and submitted orders on it."""
    company, _plant = SITES[site_id]
    plan = frappe.get_doc(
        {
            "doctype": "Production Plan",
            "company": company.name,
            "get_items_from": "",
            "posting_date": now_datetime().date(),
        }
    )
    plan.append(
        "po_items",
        {
            "item_code": item,
            "bom_no": boms(company, item)[bom_index - 1],
            "planned_qty": flt(planned),
            "warehouse": site_warehouse(site_id, FG),
            "planned_start_date": now_datetime(),
            "stock_uom": UOM,
        },
    )
    plan.insert()
    plan.submit()
    row = plan.po_items[0].name
    orders = [
        make_work_order(
            site_id,
            qty=qty,
            bom_index=bom_index,
            item=item,
            production_plan=plan.name,
            production_plan_item=row,
            **order_extra,
        )
        for qty in quantities
    ]
    return plan, row, orders


def make_work_order_ref(site_id, qty="12.5", **extra):
    """``bench execute`` entry point (Manufacturing's live tests): create an order, return its name.

    ``bench execute`` serializes the return value after the site context is closed. On ERPNext v16
    a Work Order document has computed child-table properties that query the database, so the
    document itself can no longer be returned there.
    """
    return {"name": make_work_order(site_id, qty=qty, **extra).name}


def delete_work_order(name):
    """Delete a Work Order as an administrator must on ERPNext v16.

    ERPNext v15 deleted an order's Job Cards when the order was cancelled; v16 only discards its
    draft Job Cards and keeps them linked, which blocks deleting the order (``LinkExistsError``).
    """
    for job_card in frappe.get_all("Job Card", filters={"work_order": name}, pluck="name"):
        frappe.delete_doc("Job Card", job_card)
    frappe.delete_doc("Work Order", name)


def stop(work_order_name):
    from erpnext.manufacturing.doctype.work_order.work_order import stop_unstop

    stop_unstop(work_order_name, "Stopped")


def close(work_order_name):
    from erpnext.manufacturing.doctype.work_order.work_order import close_work_order

    close_work_order(work_order_name, "Closed")


def set_modified(names, value):
    """Force identical or ordered modification stamps to exercise keyset ties."""
    frappe.db.sql(
        "update `tabWork Order` set modified = %(value)s where name in %(names)s",
        {"value": value, "names": tuple(names)},
    )


def issue_api_keys(user):
    """Return (api_key, api_secret) for token authentication; commits for HTTP tests."""
    doc = frappe.get_doc("User", user)
    doc.api_key = doc.api_key or frappe.generate_hash(length=15)
    secret = frappe.generate_hash(length=15)
    doc.api_secret = secret
    doc.save(ignore_permissions=True)
    frappe.db.commit()
    return doc.api_key, secret
