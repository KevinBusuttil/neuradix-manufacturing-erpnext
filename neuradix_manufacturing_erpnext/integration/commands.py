"""Durable command receipts, conflict detection, fencing and outcome discovery (EN-02).

Transaction design (Frappe v16.61.0 on MariaDB; see docs/api-contract.md):

* Frappe opens a request's transaction implicitly at its first query (the API-key lookup), at
  the server's default REPEATABLE READ. MariaDB 11.6+ (``innodb_snapshot_isolation``, on by
  default) then refuses a locking read of a row changed after that snapshot. Each command method
  therefore ends the authentication transaction (nothing has been written) and runs its own
  transaction at READ COMMITTED, with ``innodb_lock_wait_timeout`` set to the contract's key
  wait limit while it claims the key. Both are session settings, restored when the method ends.
* The receipt's primary key (``name`` = command key) is the claim. Inserting it makes a
  concurrent request for the same key wait for this transaction to commit or roll back.
* The operation runs after the claim, under a savepoint. A durable rejection rolls back to the
  savepoint and records a ``rejected`` receipt; any other failure rolls back everything. A
  deadlock, lock wait timeout or snapshot conflict (Frappe maps MariaDB 1213 and 1020 to
  ``QueryDeadlockError`` and 1205 to ``QueryTimeoutError``) before the commit is answered as
  ``CommandRetryable``: the whole transaction, receipt included, is rolled back, so nothing is
  recorded and the same request may be resent (EN-03; InnoDB itself undoes only the statement
  after a lock wait timeout). A failure of the commit itself keeps the unknown-outcome answer.
* The method commits explicitly. Frappe serializes the response before its own end-of-request
  commit, and in v16 a failing end-of-request commit (a ``before_commit`` callback raising) is
  not rolled back, leaving locks held until the connection closes. Committing here, and rolling
  back on any failure of that commit, makes receipt and effect commit or roll back together
  before the answer is built. If an ``after_commit`` callback fails once the data is committed,
  the committed receipt is detected and returned; the failure is logged. If that check itself
  fails, or finds the receipt changed by another transaction since, the answer is
  ``CommandOutcomeUnknown`` (500), never the callback's own error class.
"""

import json
from contextlib import contextmanager
from dataclasses import dataclass

import frappe

from neuradix_manufacturing_erpnext.integration import command_request as cr
from neuradix_manufacturing_erpnext.integration import identity, operations
from neuradix_manufacturing_erpnext.integration import serialization as ser
from neuradix_manufacturing_erpnext.integration.command_errors import (
    CommandKeyBusy,
    CommandKeyConflict,
    CommandOutcomeUnknown,
    CommandRejected,
    CommandRetryable,
)
from neuradix_manufacturing_erpnext.integration.constants import (
    CONTRACT_VERSION,
    FENCE_IN_PROGRESS,
    FENCE_KEY_WAIT_SECONDS,
    OUTCOME_NOT_FOUND,
    RECEIPT_APPLYING,
    RECEIPT_COMMITTED,
    RECEIPT_DOCTYPE,
    RECEIPT_FENCED,
    RECEIPT_FINAL,
    RECEIPT_REJECTED,
    SCHEMA_COMMAND_OUTCOME,
    SCHEMA_COMMAND_RESULT,
    SCHEMA_FENCE_RESULT,
    SUBMIT_KEY_WAIT_SECONDS,
)

EFFECT_SAVEPOINT = "neuradix_command_effect"
ISOLATION_LEVELS = ("READ UNCOMMITTED", "READ COMMITTED", "REPEATABLE READ", "SERIALIZABLE")
KEY_WAIT_ERRORS = (frappe.QueryTimeoutError, frappe.QueryDeadlockError)
RECEIPT_COLUMNS = [
    "name",
    "site_id",
    "status",
    "command_type",
    "payload_schema",
    "payload_hash",
    "origin_command_id",
    "origin_receipt_id",
    "origin_correlation_id",
    "origin_submitted_by",
    "applied_generation",
    "fenced_through",
    "result",
    "rejection_code",
    "native_refs",
    "modified",
]


def logger():
    return frappe.logger("neuradix_manufacturing_erpnext.commands")


# Transaction control ------------------------------------------------------------------------


class CommandTransaction:
    """The method's own READ COMMITTED transaction and its lock wait limit."""

    def __init__(self, previous_lock_wait):
        self.previous_lock_wait = previous_lock_wait

    def lock_wait(self, seconds):
        frappe.db.sql(f"SET SESSION innodb_lock_wait_timeout = {int(seconds)}")

    def relax_lock_wait(self):
        """After the key is claimed the operation waits as long as any other ERP request."""
        self.lock_wait(self.previous_lock_wait)


@contextmanager
def command_transaction(key_wait_seconds=None):
    if frappe.db.transaction_writes:
        # A programming error, not a request error: refuse rather than discard someone's writes.
        raise RuntimeError("A Neuradix command method must start without uncommitted writes")
    level, lock_wait = _session_settings()
    transaction = CommandTransaction(lock_wait)
    frappe.db.sql("SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED")
    if key_wait_seconds is not None:
        transaction.lock_wait(key_wait_seconds)
    # Ends the authentication transaction; the next one starts at READ COMMITTED.
    frappe.db.rollback()
    try:
        yield transaction
    except BaseException:
        # Release the key and the effect's locks now; Frappe's own rollback follows.
        _rollback_quietly()
        raise
    finally:
        _restore_session(level, lock_wait)


def _session_settings():
    # MariaDB 11.1+ names the isolation variable transaction_isolation (tx_isolation is the
    # deprecated name, the only one before 11.1); SHOW returns whichever exist without failing.
    rows = dict(
        frappe.db.sql(
            "show session variables where Variable_name in "
            "('transaction_isolation', 'tx_isolation', 'innodb_lock_wait_timeout')"
        )
    )
    level = rows.get("transaction_isolation") or rows.get("tx_isolation") or "REPEATABLE-READ"
    return level, int(rows["innodb_lock_wait_timeout"])


def _restore_session(level, lock_wait):
    level = str(level).replace("-", " ").upper()
    try:
        if level in ISOLATION_LEVELS:
            frappe.db.sql(f"SET SESSION TRANSACTION ISOLATION LEVEL {level}")  # fixed values only
        frappe.db.sql(f"SET SESSION innodb_lock_wait_timeout = {int(lock_wait)}")
    except Exception:
        # The connection is unusable (it is closed at the end of the request); keep the original
        # exception, if any, as the answer.
        logger().warning("Could not restore session isolation after a command", exc_info=True)


def _rollback():
    frappe.db.rollback()


def _rollback_quietly():
    try:
        _rollback()
    except Exception:
        logger().warning("Could not roll back a failed command transaction", exc_info=True)


def _state(receipt):
    """A receipt's status and exact stored version, as compared after a failed commit."""
    return receipt.status, ser.erp_version(receipt.modified)


def _commit(receipt, before):
    """Commit receipt and effect together; on failure neither persists (see module docstring).

    ``before`` is the receipt's committed state as this transaction found it, or None for a key
    it inserted. A commit that raised is checked by reading the receipt again: this
    transaction's state means the SQL ``COMMIT`` succeeded and a later callback failed;
    ``before`` means nothing was committed, and the error is the answer. Any other state was
    written by another transaction since (a fenced key applied by a later generation, or a key
    claimed by a concurrent request), so whether this commit took effect cannot be told: the
    error, which could read as "nothing recorded" (a 417 or 403), is not answered.
    """
    expected = _state(receipt)
    try:
        frappe.db.commit()
    except Exception as exc:
        try:
            _rollback()
            row = frappe.db.get_value(RECEIPT_DOCTYPE, receipt.name, ["status", "modified"])
            stored = (row[0], ser.erp_version(row[1])) if row else None
        except Exception:
            # The SQL COMMIT may have succeeded (an after_commit callback can raise a 417 or 403,
            # which reads as "nothing recorded"): with no way to check, the outcome is unknown.
            raise CommandOutcomeUnknown() from exc
        if stored == expected:
            logger().error(
                "An after-commit callback failed after command %s committed",
                receipt.name,
                exc_info=True,
            )
            return
        if stored == before:
            raise
        raise CommandOutcomeUnknown() from exc


# After-commit work queued by a rolled-back effect --------------------------------------------


@dataclass
class QueuedWork:
    callbacks: dict
    realtime: list | None
    webhooks: int


def _callback_managers():
    db = frappe.db
    return {
        "before_commit": db.before_commit,
        "after_commit": db.after_commit,
        "before_rollback": db.before_rollback,
        "after_rollback": db.after_rollback,
    }


ROLLBACK_MANAGERS = ("before_rollback", "after_rollback")


def queued_work():
    """Snapshot of transaction callbacks, realtime events and webhooks queued before an effect."""
    log = getattr(frappe.local, "_realtime_log", None)
    return QueuedWork(
        callbacks={name: len(manager) for name, manager in _callback_managers().items()},
        realtime=None if log is None else list(log),
        webhooks=len(getattr(frappe.local, "_webhook_queue", None) or []),
    )


def discard_work_since(snapshot):
    """Undo what an effect queued after ``snapshot`` outside the rolled-back savepoint.

    Rolling back to a savepoint undoes the effect's database writes only. Work Frappe queued for
    after the commit (realtime updates, ``enqueue_after_commit`` jobs, webhooks, flow triggers)
    would otherwise still run when the rejection receipt commits: it is dropped. Rollback watchers
    the effect registered compensate work a savepoint cannot undo, such as the document cache
    Frappe fills from uncommitted rows (``clear_document_cache``): they run now, as a full rollback
    would run them (Frappe's own ``discard_side_effects_since`` does the same).
    """
    managers = _callback_managers()
    compensations = []
    for name, manager in managers.items():
        detached = manager.cut(snapshot.callbacks[name])
        if name in ROLLBACK_MANAGERS:
            compensations.extend(detached)
    if snapshot.realtime is None:
        if hasattr(frappe.local, "_realtime_log"):
            del frappe.local._realtime_log
    else:
        frappe.local._realtime_log = list(snapshot.realtime)
    if not snapshot.webhooks:
        # The effect's first webhook registered the queue's flush, dropped above; removing the
        # queue lets a later webhook in this request register it again.
        if hasattr(frappe.local, "_webhook_queue"):
            del frappe.local._webhook_queue
    elif getattr(frappe.local, "_webhook_queue", None):
        frappe.local._webhook_queue = frappe.local._webhook_queue[: snapshot.webhooks]
    # Each runs even if one before it fails, so one failing watcher cannot leave another's cache
    # stale; the first failure then fails the command (unknown outcome, transaction rolled back).
    failure = None
    for compensation in compensations:
        try:
            compensation()
        except Exception as error:
            failure = failure or error
    if failure is not None:
        raise failure


# Receipts -----------------------------------------------------------------------------------


def read_receipt(key):
    """The latest committed receipt (READ COMMITTED, non-locking) or None."""
    return frappe.db.get_value(RECEIPT_DOCTYPE, key, RECEIPT_COLUMNS, as_dict=True)


def _lock_receipt(key):
    """The receipt with an exclusive row lock; waits up to the key wait limit."""
    return frappe.get_doc(RECEIPT_DOCTYPE, key, for_update=True)


def _new_receipt(key, site, principal, **values):
    receipt = frappe.new_doc(RECEIPT_DOCTYPE)
    receipt.update(
        {
            "site_id": site.site_id,
            "company": site.company,
            "erp_instance": frappe.local.site,
            "first_principal": principal.user,
            "applied_generation": 0,
            "fenced_through": 0,
            **values,
        }
    )
    receipt.name = key
    receipt.flags.neuradix_command_write = True
    return receipt


def _command_values(request):
    return {
        "command_type": request.command_type,
        "payload_schema": request.payload_schema,
        "payload_hash": request.payload_hash,
        "canonical_request": request.canonical_text,
        "origin_command_id": request.origin["command_id"],
        "origin_receipt_id": request.origin["receipt_id"],
        "origin_correlation_id": request.origin["correlation_id"],
        "origin_submitted_by": request.origin["submitted_by"],
        "applied_generation": request.generation,
    }


def receipt_contract(receipt, zone):
    """Wire form of a stored receipt (a database row or a document); every member present."""
    status = receipt.get("status")
    applied = int(receipt.get("applied_generation") or 0)
    fenced = int(receipt.get("fenced_through") or 0)
    has_command = bool(receipt.get("payload_hash"))
    return {
        "key": receipt.get("name"),
        "site_id": receipt.get("site_id"),
        "status": status,
        "command_type": receipt.get("command_type") if has_command else None,
        "payload_schema": receipt.get("payload_schema") if has_command else None,
        "payload_hash": receipt.get("payload_hash") if has_command else None,
        "origin": {member: receipt.get(f"origin_{member}") for member in cr.ORIGIN_MEMBERS}
        if has_command
        else None,
        "applied_generation": applied or None,
        "fenced_through": fenced or None,
        "recorded_at": ser.erp_timestamp(receipt.get("modified"), zone),
        "result": json.loads(receipt.get("result")) if status == RECEIPT_COMMITTED else None,
        "rejection_code": receipt.get("rejection_code") if status == RECEIPT_REJECTED else None,
        "native_refs": json.loads(receipt.get("native_refs"))
        if status == RECEIPT_COMMITTED
        else [],
    }


def envelope(schema_id, site, key):
    zone_name = frappe.utils.get_system_timezone()
    zone = ser.system_zone(zone_name)
    return zone, {
        "schema": schema_id,
        "contract_version": CONTRACT_VERSION,
        "generated_at": ser.erp_timestamp(frappe.utils.now_datetime(), zone),
        "source": {"system": "erpnext", "instance": frappe.local.site, "erp_time_zone": zone_name},
        "site": site.as_contract(),
        "key": key,
    }


def _answer(schema_id, site, key, receipt, **members):
    zone, body = envelope(schema_id, site, key)
    body.update(members)
    body["receipt"] = None if receipt is None else receipt_contract(receipt, zone)
    return body


# Submission ---------------------------------------------------------------------------------


def submit(command):
    """Record and apply one command, or return the outcome already recorded for its key."""
    principal = identity.require_operator()
    request = cr.parse_command(command)
    site = principal.site(request.site)
    operation = operations.resolve(request.command_type, request.payload_schema)
    if getattr(operation, "requires_poster", False):
        identity.require_poster(principal)
    operation.validate_payload(request.payload)
    with command_transaction(SUBMIT_KEY_WAIT_SECONDS) as transaction:
        outcome, replayed, receipt = _submit(request, site, principal, operation, transaction)
        # Release the key's row locks of an answer that wrote nothing (after a commit: no-op).
        _rollback()
    return _answer(
        SCHEMA_COMMAND_RESULT, site, request.key, receipt, outcome=outcome, replayed=replayed
    )


def _submit(request, site, principal, operation, transaction):
    receipt = _new_receipt(
        request.key, site, principal, status=RECEIPT_APPLYING, **_command_values(request)
    )
    try:
        receipt.insert(ignore_permissions=True)
    except frappe.DuplicateEntryError:
        frappe.clear_messages()  # Frappe's "already exists" message is not part of the answer
        return _submit_existing(request, site, principal, operation, transaction)
    except KEY_WAIT_ERRORS as exc:
        raise CommandKeyBusy() from exc
    transaction.relax_lock_wait()
    return _apply(receipt, request, site, principal, operation, None)


def _submit_existing(request, site, principal, operation, transaction):
    # The insert waited for any transaction holding the key, so this sees its committed outcome.
    stored = read_receipt(request.key)
    if stored is None or stored.status == RECEIPT_APPLYING:
        raise CommandKeyBusy()  # not reachable: receipts are never deleted or left applying
    decided = _decide_existing(stored, request, site)
    if decided is not None:
        return decided
    # Fenced below this generation: take the row lock, then decide again on the locked row.
    try:
        receipt = _lock_receipt(request.key)
    except KEY_WAIT_ERRORS as exc:
        raise CommandKeyBusy() from exc
    decided = _decide_existing(receipt, request, site)
    if decided is not None:
        return decided
    transaction.relax_lock_wait()
    before = _state(receipt)
    receipt.update(_command_values(request))
    return _apply(receipt, request, site, principal, operation, before)


def _decide_existing(receipt, request, site):
    """The answer for an existing receipt, or None when the request may apply on it."""
    if receipt.get("site_id") != site.site_id:
        raise CommandKeyConflict()
    status = receipt.get("status")
    if status in RECEIPT_FINAL:
        if receipt.get("payload_hash") != request.payload_hash:
            raise CommandKeyConflict()
        return status, True, receipt
    if status == RECEIPT_FENCED and request.generation <= int(receipt.get("fenced_through") or 0):
        return RECEIPT_FENCED, False, receipt
    if status == RECEIPT_FENCED:
        return None
    raise CommandKeyBusy()


def _apply(receipt, request, site, principal, operation, before):
    context = operations.CommandContext(
        key=request.key,
        generation=request.generation,
        site=site,
        user=principal.user,
        payload=request.payload,
        origin=dict(request.origin),
    )
    claimed_as = receipt.status
    try:
        _record(receipt, operation, context, claimed_as)
    except (*KEY_WAIT_ERRORS, CommandRetryable) as exc:
        # command_transaction rolls the whole transaction back, receipt claim included. The
        # effect's messages are not part of the answer.
        frappe.clear_messages()
        if isinstance(exc, CommandRetryable):
            raise
        raise CommandRetryable() from exc
    _commit(receipt, before)
    return receipt.status, False, receipt


def _record(receipt, operation, context, claimed_as):
    """Run the effect under its savepoint and save the receipt's final state (not committed)."""
    frappe.db.savepoint(EFFECT_SAVEPOINT)
    snapshot = queued_work()
    try:
        result, native_refs = operation.apply(context)
    except CommandRejected as rejection:
        code = cr.rejection_code(rejection.code)
        frappe.db.rollback(save_point=EFFECT_SAVEPOINT)
        discard_work_since(snapshot)
        frappe.clear_messages()
        receipt.update({"status": RECEIPT_REJECTED, "rejection_code": code})
        receipt.update({"result": None, "native_refs": None})
    else:
        result_text = cr.operation_result_text(result)
        refs_text = cr.native_refs_text(native_refs)
        frappe.db.release_savepoint(EFFECT_SAVEPOINT)
        receipt.update(
            {
                "status": RECEIPT_COMMITTED,
                "result": result_text,
                "native_refs": refs_text,
                "rejection_code": None,
            }
        )
    receipt.flags.neuradix_command_write = True
    # applying -> final happens inside one transaction; only committed transitions get a Version.
    receipt.save(ignore_permissions=True, ignore_version=claimed_as == RECEIPT_APPLYING)


# Fencing ------------------------------------------------------------------------------------


def fence(site_id, key, through_generation):
    """Guarantee that no request with ``key`` and a generation <= ``through_generation`` applies."""
    principal = identity.require_operator()
    key = cr.command_key(key)
    generation = cr.generation(through_generation)
    site = principal.site(site_id)
    with command_transaction(FENCE_KEY_WAIT_SECONDS):
        status, receipt = _fence(key, generation, site, principal)
        _rollback()  # as in submit
    return _answer(SCHEMA_FENCE_RESULT, site, key, receipt, status=status)


def _fence(key, generation, site, principal):
    now = frappe.utils.now_datetime()
    receipt = _new_receipt(
        key,
        site,
        principal,
        status=RECEIPT_FENCED,
        fenced_through=generation,
        fenced_by=principal.user,
        fenced_at=now,
    )
    try:
        receipt.insert(ignore_permissions=True)
    except frappe.DuplicateEntryError:
        frappe.clear_messages()
    except KEY_WAIT_ERRORS:
        _rollback()
        return FENCE_IN_PROGRESS, None
    else:
        _commit(receipt, None)
        return RECEIPT_FENCED, receipt

    stored = read_receipt(key)
    if stored is None or stored.status == RECEIPT_APPLYING:
        _rollback()
        return FENCE_IN_PROGRESS, None
    decided = _decide_fence(stored, generation, site)
    if decided is not None:
        return decided
    try:
        receipt = _lock_receipt(key)
    except KEY_WAIT_ERRORS:
        _rollback()
        return FENCE_IN_PROGRESS, None
    decided = _decide_fence(receipt, generation, site)
    if decided is not None:
        return decided
    before = _state(receipt)
    receipt.update({"fenced_through": generation, "fenced_by": principal.user, "fenced_at": now})
    receipt.flags.neuradix_command_write = True
    receipt.save(ignore_permissions=True, ignore_version=False)
    _commit(receipt, before)
    return RECEIPT_FENCED, receipt


def _decide_fence(receipt, generation, site):
    """The answer for an existing receipt, or None when the fence must be raised."""
    if receipt.get("site_id") != site.site_id:
        raise CommandKeyConflict()
    status = receipt.get("status")
    if status in RECEIPT_FINAL:
        return status, receipt  # final: returned unchanged
    if status == RECEIPT_FENCED:
        if generation <= int(receipt.get("fenced_through") or 0):
            return RECEIPT_FENCED, receipt  # a fence is never lowered; nothing to record
        return None
    _rollback()
    return FENCE_IN_PROGRESS, None


# Lookup -------------------------------------------------------------------------------------


def outcome(site_id, key):
    """The receipt for ``key`` in the caller's authorized site, as of a fresh committed read.

    ``not_found`` proves only that no receipt was visible to this read in this scope; an in-flight
    or later request with the key can still commit. ``fence`` is the authoritative answer.
    """
    principal = identity.require_operator()
    key = cr.command_key(key)
    site = principal.site(site_id)
    with command_transaction():
        stored = read_receipt(key)
    visible = (
        stored is not None
        and stored.site_id == site.site_id
        and stored.status in (*RECEIPT_FINAL, RECEIPT_FENCED)
    )
    if not visible:
        return _answer(SCHEMA_COMMAND_OUTCOME, site, key, None, status=OUTCOME_NOT_FOUND)
    return _answer(SCHEMA_COMMAND_OUTCOME, site, key, stored, status=stored.status)
