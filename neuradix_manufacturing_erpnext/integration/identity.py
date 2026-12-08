"""Resolve the authenticated integration principal and its Manufacturing site scope.

Scope comes only from server-side records bound to ``frappe.session.user``. Request parameters
can select one of the principal's sites but can never add a site, Company or warehouse.

Role checks deliberately avoid ``frappe.only_for``: in Frappe v16 it still returns early for
Administrator, so it cannot express "only integration principals".
"""

from dataclasses import dataclass, field

import frappe

from neuradix_manufacturing_erpnext.integration import scope
from neuradix_manufacturing_erpnext.integration.constants import (
    BOOTSTRAP_ROLE,
    IMPLICIT_ROLES,
    INTEGRATION_ROLE,
    INTEGRATION_ROLES,
    NOT_PERMITTED_MESSAGE,
    OPERATOR_ROLE,
    POSTER_ROLE,
    PRINCIPAL_DOCTYPE,
    PRINCIPAL_SITE_DOCTYPE,
)


@dataclass(frozen=True)
class Principal:
    user: str
    sites: dict = field(default_factory=dict)
    # Holds the Operator role: may submit, fence and look up command receipts (EN-02).
    operator: bool = False
    # Holds the Poster role too: may submit output postings (EN-03).
    poster: bool = False

    def site(self, site_id):
        """Return an authorized site. Unknown, disabled and unauthorized sites look identical."""
        if not isinstance(site_id, str) or site_id not in self.sites:
            deny()
        return self.sites[site_id]

    def as_contract(self):
        return {
            "user": self.user,
            "sites": [self.sites[key].as_contract() for key in sorted(self.sites)],
            "command_access": self.operator,
            "posting_access": self.poster,
        }


def deny():
    # Raised without frappe.throw so no message is queued when a permission hook catches it.
    raise frappe.PermissionError(NOT_PERMITTED_MESSAGE)


def holds_integration_role(user):
    """True for a user holding the Reader, Operator or Poster role (route restriction applies)."""
    if user in (None, "", "Guest", "Administrator"):
        return False
    return bool(INTEGRATION_ROLES & set(frappe.get_roles(user)))


def holds_operator_role(user):
    if user in (None, "", "Guest", "Administrator"):
        return False
    return OPERATOR_ROLE in frappe.get_roles(user)


def disallowed_roles(user):
    """Roles beyond the integration roles; any of them disqualifies a principal."""
    return sorted(set(frappe.get_roles(user)) - IMPLICIT_ROLES - INTEGRATION_ROLES)


def is_bootstrap_administrator(user):
    return user == "Administrator" or (user != "Guest" and BOOTSTRAP_ROLE in frappe.get_roles(user))


def resolve_principal(user=None):
    """Return the active principal for ``user`` or raise ``frappe.PermissionError``.

    A principal holds the Reader role, optionally the Operator role, optionally (with the
    Operator role) the Poster role, and no other role. Neither the Operator nor the Poster role
    makes a user a principal on its own, and the Poster role without the Operator role
    disqualifies it.
    """
    user = user or frappe.session.user
    if user in (None, "", "Guest", "Administrator"):
        deny()
    roles = set(frappe.get_roles(user))
    if INTEGRATION_ROLE not in roles:
        deny()
    if disallowed_roles(user):
        deny()
    if POSTER_ROLE in roles and OPERATOR_ROLE not in roles:
        deny()
    if not frappe.db.get_value("User", user, "enabled"):
        deny()
    record = frappe.db.get_value(
        PRINCIPAL_DOCTYPE, {"user": user}, ["name", "enabled"], as_dict=True
    )
    if not record or not record.enabled:
        deny()
    site_ids = frappe.get_all(
        PRINCIPAL_SITE_DOCTYPE,
        filters={"parent": record.name, "parenttype": PRINCIPAL_DOCTYPE, "parentfield": "sites"},
        pluck="site",
        order_by="idx asc",
    )
    sites = {}
    for site_id in site_ids:
        site = scope.load_site(site_id)
        if site is not None:
            sites[site.site_id] = site
    return Principal(
        user=user, sites=sites, operator=OPERATOR_ROLE in roles, poster=POSTER_ROLE in roles
    )


def require_principal():
    if frappe.session.user == "Guest":
        deny()
    return resolve_principal(frappe.session.user)


def require_operator(user=None):
    """Return the active principal if it also holds the Operator role; otherwise deny."""
    principal = resolve_principal(user or frappe.session.user)
    if not principal.operator:
        deny()
    return principal


def require_poster(principal):
    """Deny a principal without the Poster role (checked before anything is recorded)."""
    if not principal.poster:
        deny()
