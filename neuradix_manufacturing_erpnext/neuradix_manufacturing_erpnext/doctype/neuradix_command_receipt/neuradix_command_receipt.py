"""Durable command receipt (EN-02). The document name is the command key.

Receipts are written only by ``integration.commands``, which sets ``flags.neuradix_command_write``;
desk, REST and other server writes are refused. The allowed transitions are:

* insert as ``applying`` (a new key claimed by a submission; only ever visible inside that
  transaction, which ends ``committed``, ``rejected`` or rolls back) or as ``fenced``;
* ``applying`` -> ``committed`` or ``rejected``;
* ``fenced`` -> ``fenced`` with a higher ``fenced_through``, or -> ``committed``/``rejected`` when a
  request with a higher generation applies;
* ``committed`` and ``rejected`` are final. Receipts are never deleted.
"""

import frappe
from frappe import _
from frappe.model.document import Document

from neuradix_manufacturing_erpnext.integration import constants

APPLYING = constants.RECEIPT_APPLYING
COMMITTED = constants.RECEIPT_COMMITTED
REJECTED = constants.RECEIPT_REJECTED
FENCED = constants.RECEIPT_FENCED
FINAL = constants.RECEIPT_FINAL

IDENTITY_FIELDS = ("site_id", "company", "erp_instance", "first_principal")
COMMAND_FIELDS = (
    "command_type",
    "payload_schema",
    "payload_hash",
    "origin_command_id",
    "origin_receipt_id",
    "origin_correlation_id",
    "origin_submitted_by",
    "canonical_request",
)
OUTCOME_FIELDS = ("result", "native_refs", "rejection_code")


class NeuradixCommandReceipt(Document):
    def validate(self):
        if not self.flags.neuradix_command_write:
            refuse(_("Command receipts are written only by the Neuradix command API."))
        if self.is_new():
            if self.status not in (APPLYING, FENCED):
                refuse(_("A receipt is created as applying or fenced."))
        else:
            self.validate_transition(self.get_doc_before_save())
        self.validate_content()

    def validate_transition(self, before):
        if before is None:
            refuse(_("The stored receipt could not be read."))
        for fieldname in IDENTITY_FIELDS:
            if self.get(fieldname) != before.get(fieldname):
                refuse(_("{0} of a command receipt cannot change.").format(fieldname))
        if before.status in FINAL:
            refuse(_("Committed and rejected command receipts are final."))
        if before.status == APPLYING:
            if self.status not in FINAL:
                refuse(_("An applying receipt ends committed or rejected."))
            for fieldname in (*COMMAND_FIELDS, "applied_generation", "fenced_through"):
                if self.get(fieldname) != before.get(fieldname):
                    refuse(_("{0} of a command receipt cannot change.").format(fieldname))
        elif before.status == FENCED:
            if self.status not in (FENCED, *FINAL):
                refuse(_("A fenced receipt stays fenced or ends committed or rejected."))
            if (self.fenced_through or 0) < (before.fenced_through or 0):
                refuse(_("A fence is never lowered."))
            if self.status in FINAL and (self.applied_generation or 0) <= (
                before.fenced_through or 0
            ):
                refuse(_("Only a generation above the fence can apply."))
        else:
            refuse(_("Unknown stored receipt status."))

    def validate_content(self):
        status = self.status
        has_command = all(self.get(fieldname) for fieldname in COMMAND_FIELDS)
        no_command = not any(self.get(fieldname) for fieldname in COMMAND_FIELDS)
        applied = self.applied_generation or 0
        if status == FENCED:
            ok = (
                no_command
                and applied == 0
                and (self.fenced_through or 0) >= 1
                and not any(self.get(fieldname) for fieldname in OUTCOME_FIELDS)
            )
        elif status == APPLYING:
            ok = has_command and applied >= 1 and not any(self.get(f) for f in OUTCOME_FIELDS)
        elif status == COMMITTED:
            ok = (
                has_command
                and applied >= 1
                and bool(self.result)
                and bool(self.native_refs)
                and not self.rejection_code
            )
        elif status == REJECTED:
            ok = (
                has_command
                and applied >= 1
                and bool(self.rejection_code)
                and not self.result
                and not self.native_refs
            )
        else:
            ok = False
        if not ok:
            refuse(_("Command receipt content does not match its status {0}.").format(status))

    def on_trash(self):
        refuse(_("Command receipts are evidence and cannot be deleted."))

    def before_rename(self, old, new, merge=False):
        refuse(_("Command receipts cannot be renamed."))


def refuse(message):
    frappe.throw(message, frappe.ValidationError, title=_("Command receipt"))
