"""Posting lock rows (EN-03). Written only by ``integration.output_posting`` with plain SQL."""

import frappe
from frappe import _
from frappe.model.document import Document


class NeuradixPostingLock(Document):
    def validate(self):
        frappe.throw(
            _("Posting locks are written only by the Neuradix posting operation."),
            frappe.PermissionError,
        )

    def on_trash(self):
        frappe.throw(_("Posting locks cannot be deleted."), frappe.PermissionError)
