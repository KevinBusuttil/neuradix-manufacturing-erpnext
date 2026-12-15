"""A physical Manufacturing site mapped to one Company and one warehouse subtree."""

import re

import frappe
from frappe import _
from frappe.model.document import Document

from neuradix_manufacturing_erpnext.integration.scope import nested

SITE_ID_PATTERN = re.compile(r"[A-Z0-9][A-Z0-9_-]{0,63}")


class NeuradixManufacturingSite(Document):
    def validate(self):
        if not SITE_ID_PATTERN.fullmatch(self.site_id or ""):
            frappe.throw(
                _("Site ID must be 1-64 uppercase letters, digits, hyphens or underscores."),
                frappe.ValidationError,
            )
        root = frappe.db.get_value(
            "Warehouse", self.root_warehouse, ["company", "lft", "rgt"], as_dict=True
        )
        if not root:
            frappe.throw(_("Root Warehouse {0} does not exist.").format(self.root_warehouse))
        if root.company != self.company:
            frappe.throw(
                _("Root Warehouse {0} belongs to {1}, not {2}.").format(
                    self.root_warehouse, root.company, self.company
                )
            )
        self.validate_no_overlap(root)
        self.validate_material_locations(root)

    def validate_material_locations(self, root):
        """The return and quarantine warehouses (ADR-0012): optional, distinct, in the subtree.

        Each must be a non-group warehouse of the site's Company inside the root's subtree. The
        material operations check them again at posting, since warehouses can be re-parented.
        """
        fields = (
            ("return_warehouse", _("Return Warehouse")),
            ("quarantine_warehouse", _("Quarantine Warehouse")),
        )
        for field, label in fields:
            name = self.get(field)
            if not name:
                continue
            warehouse = frappe.db.get_value(
                "Warehouse", name, ["name", "company", "is_group", "lft", "rgt"], as_dict=True
            )
            if (
                not warehouse
                or warehouse.name != name
                or warehouse.company != self.company
                or warehouse.is_group
                or not (root.lft <= warehouse.lft and warehouse.rgt <= root.rgt)
            ):
                frappe.throw(
                    _("{0} must be a non-group warehouse inside {1}.").format(
                        label, self.root_warehouse
                    )
                )
        if self.return_warehouse and self.return_warehouse == self.quarantine_warehouse:
            frappe.throw(_("Return Warehouse and Quarantine Warehouse must differ."))

    def validate_no_overlap(self, root):
        """Two sites of one Company may not share warehouses, so membership stays unambiguous."""
        others = frappe.get_all(
            "Neuradix Manufacturing Site",
            filters={"company": self.company, "name": ["!=", self.name or ""]},
            fields=["name", "root_warehouse"],
        )
        for other in others:
            bounds = frappe.db.get_value(
                "Warehouse", other.root_warehouse, ["lft", "rgt"], as_dict=True
            )
            if not bounds:
                continue
            if nested(root, bounds):
                frappe.throw(
                    _("Warehouse subtree overlaps Manufacturing Site {0}.").format(other.name)
                )
