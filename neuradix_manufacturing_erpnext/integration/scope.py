"""Manufacturing site scope for Work Orders.

A Manufacturing site is one physical production location served by a Neuradix Manufacturing
deployment. It is not a Frappe site (the ERP instance/database). In this contract version a
site maps to exactly one ERPNext Company and one warehouse subtree rooted at ``root_warehouse``.

A Work Order belongs to a site when all of these hold:

* its ``company`` is the site's Company;
* it is submitted or cancelled (drafts are never exposed);
* its Target Warehouse (``fg_warehouse``) is in the site's subtree; and
* its Work-In-Progress Warehouse is empty or also in the subtree.

Default source and scrap warehouses may be shared stores and do not decide membership. An order
whose warehouses span two sites belongs to neither (fail closed).
"""

from dataclasses import dataclass

import frappe

from neuradix_manufacturing_erpnext.integration.constants import EXPOSED_DOCSTATUS


@dataclass(frozen=True)
class Site:
    site_id: str
    company: str
    root_warehouse: str
    warehouses: frozenset
    # ADR-0012 increment 2: where the order return and expired lots go (per site, optional).
    return_warehouse: str | None = None
    quarantine_warehouse: str | None = None

    def as_contract(self):
        return {
            "site_id": self.site_id,
            "company": self.company,
            "root_warehouse": self.root_warehouse,
        }


def load_site(site_id):
    """Return the enabled site with its current warehouse subtree, or None.

    Non-overlap is validated when a site is saved, but warehouses can be re-parented later.
    A site whose subtree now nests in or contains another site's subtree of the same Company is
    treated as unavailable (fail closed) until the mapping is repaired.
    """
    row = frappe.db.get_value(
        "Neuradix Manufacturing Site",
        site_id,
        [
            "name",
            "site_id",
            "company",
            "root_warehouse",
            "enabled",
            "return_warehouse",
            "quarantine_warehouse",
        ],
        as_dict=True,
    )
    if not row or not row.enabled or overlaps_another_site(row):
        return None
    return Site(
        site_id=row.site_id,
        company=row.company,
        root_warehouse=row.root_warehouse,
        warehouses=frozenset(warehouse_subtree(row.root_warehouse, row.company)),
        return_warehouse=row.return_warehouse or None,
        quarantine_warehouse=row.quarantine_warehouse or None,
    )


def overlaps_another_site(row):
    bounds = frappe.db.get_value("Warehouse", row.root_warehouse, ["lft", "rgt"], as_dict=True)
    if not bounds:
        return True
    others = frappe.get_all(
        "Neuradix Manufacturing Site",
        filters={"company": row.company, "name": ["!=", row.name]},
        pluck="root_warehouse",
    )
    for other in others:
        other_bounds = frappe.db.get_value("Warehouse", other, ["lft", "rgt"], as_dict=True)
        if other_bounds and nested(bounds, other_bounds):
            return True
    return False


def nested(a, b):
    """True when one nested-set interval contains the other."""
    return (a.lft <= b.lft and b.rgt <= a.rgt) or (b.lft <= a.lft and a.rgt <= b.rgt)


def warehouse_subtree(root_warehouse, company):
    bounds = frappe.db.get_value(
        "Warehouse", root_warehouse, ["lft", "rgt", "company"], as_dict=True
    )
    if not bounds or bounds.company != company:
        return []
    return frappe.get_all(
        "Warehouse",
        filters={"lft": [">=", bounds.lft], "rgt": ["<=", bounds.rgt], "company": company},
        pluck="name",
    )


def _field(work_order, name):
    if isinstance(work_order, dict):
        return work_order.get(name)
    return getattr(work_order, name, None)


def located_in(site, work_order):
    """The location half of membership (Company and warehouses), whatever the document status.

    Used to decide whether a draft or submitted order that shares something with an exposed order
    (a Production Plan row) lies inside the caller's site.
    """
    wip = _field(work_order, "wip_warehouse")
    return (
        bool(site.warehouses)
        and _field(work_order, "company") == site.company
        and _field(work_order, "fg_warehouse") in site.warehouses
        and (not wip or wip in site.warehouses)
    )


def contains(site, work_order):
    """Membership test on a Work Order document or row (attribute or key access)."""
    try:
        docstatus = int(_field(work_order, "docstatus") or 0)
    except (TypeError, ValueError):
        return False
    return docstatus in EXPOSED_DOCSTATUS and located_in(site, work_order)


def list_filters(site):
    """Frappe filters equivalent to :func:`contains`; ``''`` lets Frappe coalesce empty WIP."""
    warehouses = sorted(site.warehouses)
    return [
        ["company", "=", site.company],
        ["docstatus", "in", list(EXPOSED_DOCSTATUS)],
        ["fg_warehouse", "in", warehouses],
        ["wip_warehouse", "in", [*warehouses, ""]],
    ]


FAIL_CLOSED = "(1 = 0)"


def query_condition(sites):
    """Permission-query condition on `tabWork Order` for the given sites (fail closed).

    Frappe v16 applies ``permission_query_conditions`` in its query-builder engine and binds
    every query's values as parameters, so a raw SQL condition would have its ``%`` characters
    read as placeholders. A query-builder term carries company and warehouse names as bound
    values instead; only the constant :data:`FAIL_CLOSED` is returned as SQL.
    """
    from frappe.query_builder import Criterion
    from frappe.query_builder.functions import IfNull

    work_order = frappe.qb.DocType("Work Order")
    clauses = []
    for site in sorted(sites, key=lambda item: item.site_id):
        if not site.warehouses:
            continue
        warehouses = sorted(site.warehouses)
        clauses.append(
            (work_order.company == site.company)
            & work_order.docstatus.isin(list(EXPOSED_DOCSTATUS))
            & work_order.fg_warehouse.isin(warehouses)
            & (
                (IfNull(work_order.wip_warehouse, "") == "")
                | work_order.wip_warehouse.isin(warehouses)
            )
        )
    if not clauses:
        return FAIL_CLOSED
    return Criterion.any(clauses)
