"""Synthetic, test-only command operation that proves the EN-02 transaction boundary.

Registered by ``integration.operations`` only when the site configuration sets both
``allow_tests`` and ``neuradix_enable_synthetic_commands`` (disposable test sites). Production
sites set neither, so the command type is unavailable there. The effect inserts one ``ToDo``; it
never touches stock, production or accounts.

Payload ``neuradix.test.synthetic_effect.v1``: ``{"marker": 1-64 characters, "behaviour": ...,
"hold": optional bool, "lock_key": command key, only with lock_conflict}``. Behaviours:

* ``commit``: insert the ToDo and return ``{"todo": name}``;
* ``reject``: insert the ToDo and queue after-commit work, then raise
  ``CommandRejected("synthetic_rejected")`` (the executor must undo both);
* ``fail_before_effect``, ``fail_after_effect``, ``fail_at_commit`` (a ``before_commit`` callback
  raises) and ``fail_after_commit`` (an ``after_commit`` callback raises once the data is
  committed): transient faults. They fail the first attempt for a command key in the serving
  process and apply normally when the same request is sent again;
* ``fail_after_commit_unverifiable``: once the data is committed, an ``after_commit`` callback
  raises a ``ValidationError`` (417 class) and the executor's next read of the receipt fails, so
  the commit cannot be checked (first attempt only; the data stays committed);
* ``lock_conflict``: insert the ToDo, then lock the receipt row of ``lock_key`` with a one-second
  lock wait (EN-03's retryable answer). While another request holds that key the wait times out
  (MariaDB 1205); once it has committed the lock is free and the effect applies.

``hold: true`` pauses the effect, after the ToDo insert and with the transaction open, until the
test releases the gate armed with :func:`arm_hold` for that marker (hard timeout
:data:`HOLD_TIMEOUT_SECONDS`, after which the request fails and rolls back). Gates and fault
memory are module state shared with request threads of the same test process.
"""

import threading
from dataclasses import dataclass, field

import frappe

from neuradix_manufacturing_erpnext.integration import command_request as cr
from neuradix_manufacturing_erpnext.integration.command_errors import (
    CommandRejected,
    InvalidCommand,
)

COMMAND_TYPE = "neuradix.test.synthetic_effect"
PAYLOAD_SCHEMA = "neuradix.test.synthetic_effect.v1"
REJECTION_CODE = "synthetic_rejected"
BEHAVIOURS = frozenset(
    {
        "commit",
        "reject",
        "fail_before_effect",
        "fail_after_effect",
        "fail_at_commit",
        "fail_after_commit",
        "fail_after_commit_unverifiable",
        "lock_conflict",
    }
)
HOLD_TIMEOUT_SECONDS = 30
LOCK_CONFLICT_WAIT_SECONDS = 1

_lock = threading.Lock()
_failed_keys = set()
_gates = {}
# Keys whose after-commit marker callback ran (it must never run for a rejected effect).
after_commit_ran = set()


class SyntheticFailure(Exception):
    """An injected fault: Frappe answers 500 and the request's transaction rolls back."""


@dataclass
class HoldGate:
    reached: threading.Event = field(default_factory=threading.Event)
    release: threading.Event = field(default_factory=threading.Event)


def arm_hold(marker):
    gate = HoldGate()
    with _lock:
        _gates[marker] = gate
    return gate


def description(key, marker):
    return f"Neuradix synthetic command {key} marker {marker}"


def _first_attempt(key):
    """True once per key: the injected fault is transient."""
    with _lock:
        if key in _failed_keys:
            return False
        _failed_keys.add(key)
        return True


class SyntheticEffect:
    command_type = COMMAND_TYPE
    payload_schema = PAYLOAD_SCHEMA

    def validate_payload(self, payload):
        allowed = {"marker", "behaviour", "hold", "lock_key"}
        if not {"marker", "behaviour"} <= set(payload) <= allowed:
            raise InvalidCommand()
        marker = payload["marker"]
        if not isinstance(marker, str) or not 1 <= len(marker) <= 64:
            raise InvalidCommand()
        behaviour = payload["behaviour"]
        # Checked as a string first: a list or object is unhashable, and an uncaught TypeError
        # would answer 500, which a caller must treat as an unknown outcome.
        if not isinstance(behaviour, str) or behaviour not in BEHAVIOURS:
            raise InvalidCommand()
        if not isinstance(payload.get("hold", False), bool):
            raise InvalidCommand()
        if ("lock_key" in payload) != (behaviour == "lock_conflict"):
            raise InvalidCommand()
        if behaviour == "lock_conflict":
            cr.command_key(payload["lock_key"])

    def apply(self, context):
        key, payload = context.key, context.payload
        behaviour, marker = payload["behaviour"], payload["marker"]
        if behaviour == "fail_before_effect" and _first_attempt(key):
            raise SyntheticFailure("injected failure before the effect")

        todo = frappe.get_doc(
            {"doctype": "ToDo", "description": description(key, marker), "status": "Open"}
        ).insert(ignore_permissions=True)
        frappe.db.after_commit.add(lambda: after_commit_ran.add(key))

        if payload.get("hold"):
            with _lock:
                gate = _gates.get(marker)
            if gate is None:
                raise SyntheticFailure("hold requested without an armed gate")
            gate.reached.set()
            if not gate.release.wait(HOLD_TIMEOUT_SECONDS):
                raise SyntheticFailure("hold was not released in time")

        if behaviour == "lock_conflict":
            frappe.db.sql(f"SET SESSION innodb_lock_wait_timeout = {LOCK_CONFLICT_WAIT_SECONDS}")
            frappe.db.sql(
                "select name from `tabNeuradix Command Receipt` where name = %s for update",
                payload["lock_key"],
            )
        if behaviour == "reject":
            raise CommandRejected(REJECTION_CODE)
        if behaviour == "fail_after_effect" and _first_attempt(key):
            raise SyntheticFailure("injected failure after the effect")
        if behaviour == "fail_at_commit" and _first_attempt(key):
            frappe.db.before_commit.add(_fail_at_commit)
        if behaviour == "fail_after_commit" and _first_attempt(key):
            frappe.db.after_commit.add(_fail_after_commit)
        if behaviour == "fail_after_commit_unverifiable" and _first_attempt(key):
            frappe.db.after_commit.add(_fail_after_commit_unverifiable)
        return {"todo": todo.name}, [{"doctype": "ToDo", "name": todo.name}]


def _fail_at_commit():
    raise SyntheticFailure("injected failure at commit")


def _fail_after_commit():
    raise SyntheticFailure("injected failure after commit")


def _fail_after_commit_unverifiable():
    """A 417-class error after the SQL COMMIT, and the next receipt read fails once."""
    db = frappe.db
    read = db.get_value

    def unavailable(*args, **kwargs):
        db.get_value = read
        raise SyntheticFailure("injected: the receipt cannot be read after the commit")

    db.get_value = unavailable
    raise frappe.ValidationError("injected validation error after commit")


OPERATION = SyntheticEffect()
