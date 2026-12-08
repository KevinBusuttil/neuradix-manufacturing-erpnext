"""Command errors with their HTTP statuses. Dependency-free.

Frappe answers an exception with its ``http_status_code`` attribute and reports the class name as
``exc_type``; integration principals (Website Users) receive only ``exc_type``, so these classes
are raised without a message that would need translating or could disclose details.
"""


class CommandError(Exception):
    http_status_code = 417


class InvalidCommand(CommandError):
    """Malformed envelope, version, unknown member, generation, key or payload."""

    http_status_code = 417


class PayloadHashMismatch(CommandError):
    """The recomputed canonical hash differs from the request's ``payload_hash``."""

    http_status_code = 417


class UnsupportedCommandType(CommandError):
    """The command type and payload schema are not available on this ERP instance."""

    http_status_code = 417


class CommandKeyConflict(CommandError):
    """The key has a receipt with another hash, or belongs to another Manufacturing site."""

    http_status_code = 409


class CommandKeyBusy(CommandError):
    """Another transaction held the key beyond the submission wait limit; nothing recorded."""

    http_status_code = 503


class CommandRetryable(CommandError):
    """The effect met a deadlock, lock wait timeout or snapshot conflict before commit.

    The whole transaction, receipt included, was rolled back: nothing is recorded for the key, so
    the same request may be sent again. Distinct from a 500, whose outcome is unknown.
    """

    http_status_code = 503


class CommandOutcomeUnknown(CommandError):
    """The commit failed and whether it took effect could not be checked.

    Raised instead of the commit's own error, whose class could otherwise read as "nothing was
    recorded" (a 417 or 403 from a Frappe callback that ran after the SQL ``COMMIT``). The caller
    resolves the key by outcome lookup or fence, as for any other 500.
    """

    http_status_code = 500


class OutputNotFound(CommandError):
    """No committed output receipt for the key is visible in the caller's authorized site.

    Answered for a missing key, a receipt of another site or command type, and one that is
    fenced or rejected alike, so the answer discloses nothing about other sites' keys.
    """

    http_status_code = 404


class CommandRejected(Exception):
    """Raised by an operation to record a durable rejection with a stable ``code``.

    The operation's partial work is rolled back to the effect savepoint and the receipt is recorded
    as ``rejected``. It is a signal to the command executor, never an HTTP answer.
    """

    def __init__(self, code):
        super().__init__(code)
        self.code = code
