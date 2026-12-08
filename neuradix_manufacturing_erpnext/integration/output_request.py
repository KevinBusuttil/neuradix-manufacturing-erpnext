"""Payload of ``neuradix.erpnext.record_production_output.v1`` (EN-03). Dependency-free.

:func:`parse_payload` refuses every JSON value the published schema refuses with
``InvalidCommand`` and returns typed values: exact ``Decimal`` quantities, a ``date`` for the lot's
production date and aware ``datetime`` values for ``occurred_at`` and ``deadline``. The patterns
mirror ``tools/build_contract_schemas.py``; the lot code pattern is the schema's own text, with
ECMAScript's ``\\s`` spelled out so that Python, Rust and ECMAScript engines read it alike.
"""

import datetime as dt
import re
from dataclasses import dataclass
from decimal import Decimal

from neuradix_manufacturing_erpnext.integration.command_errors import InvalidCommand

MATERIAL_POLICY = "as_configured_in_erp"
PAYLOAD_MEMBERS = frozenset(
    {
        "order",
        "order_version",
        "good_quantity",
        "loss_quantity",
        "uom",
        "lot",
        "target_location",
        "material_policy",
        "occurred_at",
        "deadline",
    }
)
LOT_MEMBERS = frozenset({"code", "continues_existing", "production_date"})
MAX_NAME_LENGTH = 140

_POSITIVE_DECIMAL = re.compile(r"(0\.[0-9]{0,8}[1-9]|[1-9][0-9]{0,11}(\.[0-9]{0,8}[1-9])?)")
_NON_NEGATIVE_DECIMAL = re.compile(r"(0|[1-9][0-9]{0,11})(\.[0-9]{0,8}[1-9])?")
_FINGERPRINT = re.compile(r"wo1:[0-9a-f]{64}")
_ERP_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_INSTANT = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})"
    r"(?:\.([0-9]{1,9}))?(Z|([+-])([0-9]{2}):([0-9]{2}))"
)
# The schema's lot code pattern, character for character: no control characters (C0, DEL, C1), no
# '<' or '>' (Frappe refuses them in a document name and sanitizes text holding them) and no
# leading or trailing white space, which is ECMAScript's \s spelled out (Python's \s differs).
_LOT_WHITE_SPACE = r"\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
_LOT_REFUSED = r"\x00-\x1f\x7f-\x9f<>"
_LOT_EDGE = f"[^{_LOT_WHITE_SPACE}{_LOT_REFUSED}]"
LOT_CODE_PATTERN = f"^{_LOT_EDGE}([^{_LOT_REFUSED}]{{0,138}}{_LOT_EDGE})?$"
_LOT_CODE = re.compile(LOT_CODE_PATTERN)


@dataclass(frozen=True)
class Lot:
    code: str
    continues_existing: bool
    production_date: dt.date


@dataclass(frozen=True)
class OutputIntent:
    order: str
    order_version: str
    good_quantity: Decimal
    loss_quantity: Decimal
    uom: str
    lot: Lot | None
    target_location: str | None
    occurred_at: dt.datetime | None
    deadline: dt.datetime

    @property
    def total_quantity(self):
        """The entry's "For Quantity": good plus loss."""
        return self.good_quantity + self.loss_quantity


def _name(value):
    if not isinstance(value, str) or not 1 <= len(value) <= MAX_NAME_LENGTH:
        raise InvalidCommand()
    return value


def _decimal(value, pattern):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise InvalidCommand()
    return Decimal(value)


def _date(value):
    if not isinstance(value, str) or not _ERP_DATE.fullmatch(value):
        raise InvalidCommand()
    try:
        return dt.date.fromisoformat(value)
    except ValueError as exc:
        raise InvalidCommand() from exc


def instant(value):
    """An RFC 3339 instant with an explicit offset as an aware datetime (fraction cut to µs)."""
    match = _INSTANT.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise InvalidCommand()
    year, month, day, hour, minute, second, fraction, zone, sign, zh, zm = match.groups()
    microsecond = int((fraction or "").ljust(6, "0")[:6])
    try:
        if zone == "Z":
            offset = dt.timezone.utc
        else:
            if int(zh) > 23 or int(zm) > 59:
                raise ValueError("offset out of range")
            delta = dt.timedelta(hours=int(zh), minutes=int(zm))
            offset = dt.timezone(-delta if sign == "-" else delta)
        return dt.datetime(
            int(year),
            int(month),
            int(day),
            int(hour),
            int(minute),
            int(second),
            microsecond,
            tzinfo=offset,
        )
    except ValueError as exc:
        raise InvalidCommand() from exc


def _lot(value):
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != LOT_MEMBERS:
        raise InvalidCommand()
    code = value["code"]
    if not isinstance(code, str) or not _LOT_CODE.fullmatch(code):
        raise InvalidCommand()
    if not isinstance(value["continues_existing"], bool):
        raise InvalidCommand()
    return Lot(
        code=code,
        continues_existing=value["continues_existing"],
        production_date=_date(value["production_date"]),
    )


def parse_payload(payload):
    """The typed intent, or ``InvalidCommand`` for anything the payload schema refuses."""
    if not isinstance(payload, dict) or set(payload) != PAYLOAD_MEMBERS:
        raise InvalidCommand()
    order_version = payload["order_version"]
    if not isinstance(order_version, str) or not _FINGERPRINT.fullmatch(order_version):
        raise InvalidCommand()
    if payload["material_policy"] != MATERIAL_POLICY:
        raise InvalidCommand()
    target = payload["target_location"]
    occurred_at = payload["occurred_at"]
    return OutputIntent(
        order=_name(payload["order"]),
        order_version=order_version,
        good_quantity=_decimal(payload["good_quantity"], _POSITIVE_DECIMAL),
        loss_quantity=_decimal(payload["loss_quantity"], _NON_NEGATIVE_DECIMAL),
        uom=_name(payload["uom"]),
        lot=_lot(payload["lot"]),
        target_location=None if target is None else _name(target),
        occurred_at=None if occurred_at is None else instant(occurred_at),
        deadline=instant(payload["deadline"]),
    )


def fraction_digits(quantity):
    """Digits after the decimal point of an exact quantity without trailing zeros."""
    exponent = quantity.normalize().as_tuple().exponent
    return max(0, -exponent)


def remarks_prefix(key):
    """The start of the remarks line: it identifies the entry the intent posted."""
    return f"Neuradix Manufacturing output intent {key};"


def remarks_line(key, intent):
    """The fixed line the Stock Entry's remarks carry for people (ADR-0010 O11)."""
    lot = intent.lot.code if intent.lot else "none"
    occurred = (
        "not given"
        if intent.occurred_at is None
        else intent.occurred_at.astimezone(dt.timezone.utc).isoformat(timespec="microseconds")
    )
    return f"{remarks_prefix(key)} lot {lot}; occurred at {occurred} (UTC)."
