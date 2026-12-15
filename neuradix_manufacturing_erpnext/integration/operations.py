"""Registry of command operations available on this ERP instance (EN-02, EN-03).

No operation is certified for production use yet. These are registered on test configurations
only, each when the site configuration sets ``allow_tests`` and its own flag:

* the synthetic ``neuradix.test.synthetic_effect``: ``neuradix_enable_synthetic_commands``;
* output posting (``neuradix.erpnext.record_production_output`` with payload version 1,
  ``integration.output_posting``): ``neuradix_enable_output_posting``;
* the material types (transfer, return, consumption; ``integration.material_posting``):
  ``neuradix_enable_material_posting``;
* output payload version 2 (ADR-0012's measured rows): both of the last two flags.

Production posting waits for Kevin's go-ahead and the capability gate.

An operation is an object with ``command_type``, ``payload_schema``, ``validate_payload(payload)``
and ``apply(context)``, and optionally ``requires_poster`` (submitting it needs the Poster role).
``validate_payload`` refuses every JSON value it does not accept with ``InvalidCommand`` (check
types before using a value: any other exception answers 500, which a caller must treat as an
unknown outcome). ``apply`` runs inside the request's transaction under a
savepoint, as the integration user, and returns ``(result, native_refs)``. It never commits, rolls
back or runs DDL (an implicit commit would persist the claim without the effect's outcome). It
signals a durable rejection by raising ``CommandRejected(code)``; the command layer, not the
operation, then rolls back to the savepoint, which removes its database work, drops the commit work
it queued (callbacks, realtime events, webhooks) and runs the rollback watchers it registered, such
as Frappe's document cache invalidation (``commands.discard_work_since``). A transient conflict
that must record nothing is signalled with ``CommandRetryable``. It raises before doing
anything that this cannot undo: files, external calls, immediately enqueued jobs, and Redis other
than what the watchers clear. Saving a document with global-search fields queues its entry in Redis
at once, which no rollback removes: an operation that can refuse after such a save keeps global
search off during the effect and queues the entries after commit
(docs/validation/adr-0010-erpnext-2026-12-08.md).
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
    """Operations certified for production use. None until the capability gate is met."""
    return ()


def available_operations():
    """``{(command_type, payload_schema): operation}`` for this ERP instance, read per request."""
    from neuradix_manufacturing_erpnext.integration import material_posting, output_posting

    operations = list(production_operations())
    output = output_posting.output_posting_enabled()
    material = material_posting.material_posting_enabled()
    if output:
        operations.append(output_posting.OPERATION)
    if material:
        operations.extend(material_posting.OPERATIONS)
    if output and material:
        operations.append(material_posting.OUTPUT_V2_OPERATION)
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
