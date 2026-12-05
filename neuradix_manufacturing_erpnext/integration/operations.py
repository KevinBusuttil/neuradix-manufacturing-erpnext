"""Registry of command operations available on this ERP instance (EN-02).

No production operation exists yet: stock and production posting arrive with EN-03. The only
operation is the synthetic, test-only ``neuradix.test.synthetic_effect``, registered solely when
the site configuration sets both ``allow_tests`` and ``neuradix_enable_synthetic_commands``.

An operation is an object with ``command_type``, ``payload_schema``, ``validate_payload(payload)``
and ``apply(context)``. ``validate_payload`` refuses every JSON value it does not accept with
``InvalidCommand`` (check types before using a value: any other exception answers 500, which a
caller must treat as an unknown outcome). ``apply`` runs inside the request's transaction under a
savepoint, as the integration user, and returns ``(result, native_refs)``. It never commits, rolls
back or runs DDL (an implicit commit would persist the claim without the effect's outcome). It
signals a durable rejection by raising ``CommandRejected(code)`` *before* doing anything that a
database rollback cannot undo (files, Redis, external calls, immediately enqueued jobs): rolling
back to the savepoint removes its database work and drops the commit callbacks it queued without
running them (it does not run rollback watchers or trim Frappe's webhook queue; the first EN-03
operation must account for both).
"""

from dataclasses import dataclass

import frappe

from neuradix_manufacturing_erpnext.integration.command_errors import UnsupportedCommandType
from neuradix_manufacturing_erpnext.integration.constants import SYNTHETIC_COMMANDS_CONFIG


@dataclass(frozen=True)
class CommandContext:
    """What an operation may rely on. Scope was already enforced for the principal."""

    key: str
    generation: int
    site: object  # integration.scope.Site
    user: str
    payload: dict
    origin: dict


def synthetic_commands_enabled():
    return all(frappe.conf.get(name) for name in SYNTHETIC_COMMANDS_CONFIG)


def production_operations():
    """Operations certified for production use. None until EN-03."""
    return ()


def available_operations():
    """``{(command_type, payload_schema): operation}`` for this ERP instance, read per request."""
    operations = list(production_operations())
    if synthetic_commands_enabled():
        from neuradix_manufacturing_erpnext.tests.synthetic_operation import OPERATION

        operations.append(OPERATION)
    return {(op.command_type, op.payload_schema): op for op in operations}


def resolve(command_type, payload_schema):
    operation = available_operations().get((command_type, payload_schema))
    if operation is None:
        raise UnsupportedCommandType()
    return operation


def command_types():
    """The capability listing: ``[{command_type, payload_schema}]`` sorted by the pair."""
    return [
        {"command_type": command_type, "payload_schema": payload_schema}
        for command_type, payload_schema in sorted(available_operations())
    ]
