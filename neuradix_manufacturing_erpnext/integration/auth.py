"""Limit integration principals to the certified methods over HTTP (Frappe ``auth_hooks``).

Frappe runs ``auth_hooks`` after it authenticates a request (API key, session or OAuth) and before
routing. For a user holding an integration role (Reader, Operator or Poster), every request other
than a plain GET to one of this app's v1 read methods, or, for Operator holders, the command
methods and the posted-output read with their own HTTP method, is refused with 403. That closes
generic routes which would otherwise act as existence or count oracles for a role that holds a
Work Order DocPerm, or let the Poster role create and submit any Stock Entry, such as
``/api/resource``, ``frappe.client.validate_link``, ``frappe.client.get(filters=...)``,
``frappe.client.insert``, child-table lists, report view, search, desk pages and private files.
Other users are unaffected. The methods re-check the principal and its roles themselves.
"""

import frappe

from neuradix_manufacturing_erpnext.integration import identity
from neuradix_manufacturing_erpnext.integration.constants import NOT_PERMITTED_MESSAGE
from neuradix_manufacturing_erpnext.integration.routes import is_allowed_request


def restrict_integration_principals():
    request = getattr(frappe.local, "request", None)
    user = frappe.session.user
    if request is None or not identity.holds_integration_role(user):
        return
    operator = identity.holds_operator_role(user)
    if not is_allowed_request(request.method, request.path, frappe.local.form_dict, operator):
        raise frappe.PermissionError(NOT_PERMITTED_MESSAGE)
