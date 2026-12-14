"""Dependency-free value encoding for the read contract.

Kept free of Frappe imports so the exact-decimal, time and cursor rules have fast unit tests.
Callers translate ``ContractValueError`` into the appropriate Frappe exception.
"""

import base64
import binascii
import datetime as dt
import hashlib
import json
import re
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from neuradix_manufacturing_erpnext.integration.constants import PAGE_SIZE_DEFAULT, PAGE_SIZE_MAX


class ContractValueError(ValueError):
    """A request parameter or stored value cannot be represented by the contract."""


_DECIMAL_SOURCE = re.compile(r"-?[0-9]{1,12}(\.[0-9]{1,9})?")
_PAGE_SIZE = re.compile(r"[0-9]{1,4}")
_ERP_DATETIME = "%Y-%m-%d %H:%M:%S.%f"
CURSOR_VERSION = 1
MAX_CURSOR_LENGTH = 1024
MAX_NAME_LENGTH = 140

WORK_ORDER_STATUS = {
    "Submitted": "submitted",
    "Not Started": "not_started",
    "In Process": "in_process",
    "Completed": "completed",
    "Stopped": "stopped",
    "Closed": "closed",
    "Cancelled": "cancelled",
}
OPERATION_STATUS = {
    "Pending": "pending",
    "Work in Progress": "work_in_progress",
    "Completed": "completed",
}
TRANSFER_AGAINST = {"Work Order": "work_order", "Job Card": "job_card"}
LIFECYCLE = {1: "submitted", 2: "cancelled"}
BACKFLUSH_BASIS = {
    "": "bom",
    "BOM": "bom",
    "Material Transferred for Manufacture": "material_transferred",
}


def exact_decimal(value):
    """Canonical exact decimal string for a DECIMAL(21,9) value read as text.

    Accepts the ``CAST(column AS CHAR)`` text or a ``Decimal``. Floats are rejected because
    Frappe's driver conversion already lost exactness by then.
    """
    if isinstance(value, bool) or value is None or isinstance(value, float):
        raise ContractValueError("Quantity must be read as exact decimal text")
    text = str(value)
    if not _DECIMAL_SOURCE.fullmatch(text):
        raise ContractValueError(f"Unsupported decimal value: {text!r}")
    number = Decimal(text)
    if number < 0:
        raise ContractValueError("Negative quantities are not part of the read contract")
    if number == 0:
        return "0"
    rendered = format(number.normalize(), "f")
    return rendered


def signed_decimal(value):
    """Canonical exact decimal that may be negative: a stock balance (the ERP can allow negative
    stock). Same form as :func:`exact_decimal`, with a leading ``-`` below zero and never ``-0``.
    """
    if isinstance(value, bool) or value is None or isinstance(value, float):
        raise ContractValueError("Quantity must be read as exact decimal text")
    text = str(value)
    if not _DECIMAL_SOURCE.fullmatch(text):
        raise ContractValueError(f"Unsupported decimal value: {text!r}")
    number = Decimal(text)
    if number == 0:
        return "0"
    return format(number.normalize(), "f")


def allowance_decimal(value):
    """The over-production allowance as reported, or None when the contract cannot express it.

    Frappe stores a single DocType's value as given, so a script can store ``100/3`` as
    ``33.333333333333336``; ERPNext then computes with that value's float. The report keeps at most
    9 fraction digits, truncated toward zero, so it never exceeds the stored value; a limit derived
    from it stays advisory against the ERP's float. A negative value (the ERP form allows one), one
    of 10^12 or more, or one that is not a finite number is reported as None: the ERP applies an
    allowance the contract cannot express. A single odd setting therefore never stops
    ``capabilities``.
    """
    if value in (None, ""):
        return "0"
    if isinstance(value, bool | float):
        raise ContractValueError("Setting must be read as stored text")
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    if not number.is_finite() or number < 0 or number >= Decimal(10) ** 12:
        return None
    number = number.quantize(Decimal(1).scaleb(-9), rounding=ROUND_DOWN)
    if number == 0:
        return "0"
    return format(number.normalize(), "f")


def non_negative_int(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ContractValueError(f"Expected a non-negative integer: {value!r}")
    return value


def precision(value):
    """A field precision as reported: an integer from 0 to 9."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 9:
        raise ContractValueError(f"Unsupported field precision: {value!r}")
    return value


def backflush_basis(raw):
    """Contract name of a backflush setting. Empty behaves as BOM in ERPNext v16."""
    return BACKFLUSH_BASIS.get(raw or "", "unknown")


def system_zone(name):
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ContractValueError(f"Unknown ERP time zone: {name!r}") from exc


def erp_timestamp(value, zone):
    """Label a naive ERP wall-clock value with the ERP system zone offset.

    Frappe stores naive local timestamps. During a DST fall-back the local hour repeats and the
    first occurrence (fold=0) is chosen; consumers use ``version`` rather than this value for
    change detection.
    """
    if value is None:
        return None
    if isinstance(value, str):
        value = parse_erp_datetime(value)
    if not isinstance(value, dt.datetime):
        raise ContractValueError("Expected an ERP datetime")
    if value.tzinfo is not None:
        raise ContractValueError("ERP datetimes are stored without a zone")
    return value.replace(tzinfo=zone).isoformat(timespec="microseconds")


def erp_date(value):
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        raise ContractValueError("Date-only field unexpectedly contains a time")
    if isinstance(value, str):
        value = dt.date.fromisoformat(value)
    return value.isoformat()


def erp_version(value):
    """Exact stored modification value, used as an opaque change token and cursor key."""
    if isinstance(value, str):
        value = parse_erp_datetime(value)
    if not isinstance(value, dt.datetime) or value.tzinfo is not None:
        raise ContractValueError("Expected a naive ERP datetime")
    return value.strftime(_ERP_DATETIME)


def parse_erp_datetime(text):
    if not isinstance(text, str):
        raise ContractValueError("Expected an ERP datetime string")
    for pattern in (_ERP_DATETIME, "%Y-%m-%d %H:%M:%S"):
        try:
            return dt.datetime.strptime(text, pattern)
        except ValueError:
            continue
    raise ContractValueError(f"Invalid ERP datetime: {text!r}")


def parse_since(value, zone):
    """Convert an RFC 3339 instant with an explicit offset to naive ERP wall-clock time."""
    if value is None or value == "":
        return None
    if not isinstance(value, str) or len(value) > 64:
        raise ContractValueError("Timestamp must be an RFC 3339 string")
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    if "T" not in text and "t" not in text:
        raise ContractValueError("Timestamp must include a date and time")
    try:
        instant = dt.datetime.fromisoformat(text)
    except ValueError as exc:
        raise ContractValueError("Timestamp must be an RFC 3339 string") from exc
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ContractValueError("Timestamp must include a UTC offset")
    return instant.astimezone(zone).replace(tzinfo=None)


def page_size(value):
    if value is None or value == "":
        return PAGE_SIZE_DEFAULT
    if isinstance(value, bool):
        raise ContractValueError("page_size must be an integer")
    if isinstance(value, int):
        size = value
    elif isinstance(value, str) and _PAGE_SIZE.fullmatch(value):
        size = int(value)
    else:
        raise ContractValueError("page_size must be an integer")
    if not 1 <= size <= PAGE_SIZE_MAX:
        raise ContractValueError(f"page_size must be between 1 and {PAGE_SIZE_MAX}")
    return size


def _token(payload):
    """Names stay UTF-8 (``ensure_ascii`` would spend six characters on each non-ASCII one), so a
    cursor holding a 140-character name of any script fits ``MAX_CURSOR_LENGTH``."""
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _scope_tag(scope):
    """The record a scoped cursor pages within, as a fixed-length digest rather than its name."""
    return hashlib.sha256(scope.encode()).hexdigest()[:32]


def encode_cursor(kind, site_id, position, name):
    """Opaque continuation token. It carries position only; scope is re-checked on every call."""
    return _token({"v": CURSOR_VERSION, "k": kind, "s": site_id, "m": position, "n": name})


def decode_cursor(token, kind, site_id):
    payload = _cursor_payload(token, kind, site_id, {"v", "k", "s", "m", "n"})
    return parse_erp_datetime(payload["m"]), payload["n"]


def encode_scoped_cursor(kind, site_id, scope, name, position=None):
    """A cursor that also binds the record it pages within (an order or a warehouse).

    ``position`` is an ERP datetime for a (modified, name) keyset, or None for a name keyset.
    """
    payload = {"v": CURSOR_VERSION, "k": kind, "s": site_id, "o": _scope_tag(scope), "n": name}
    if position is not None:
        payload["m"] = position
    return _token(payload)


def decode_scoped_cursor(token, kind, site_id, scope, positioned):
    """``(position, name)`` of a scoped cursor; position is None for a name keyset."""
    members = {"v", "k", "s", "o", "n"} | ({"m"} if positioned else set())
    payload = _cursor_payload(token, kind, site_id, members)
    if not isinstance(scope, str) or payload["o"] != _scope_tag(scope):
        raise ContractValueError("Cursor does not belong to this record")
    position = parse_erp_datetime(payload["m"]) if positioned else None
    return position, payload["n"]


def _cursor_payload(token, kind, site_id, members):
    if not isinstance(token, str) or not token or len(token) > MAX_CURSOR_LENGTH:
        raise ContractValueError("Invalid cursor")
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        payload = json.loads(raw)
    except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
        raise ContractValueError("Invalid cursor") from exc
    if not isinstance(payload, dict) or set(payload) != members:
        raise ContractValueError("Invalid cursor")
    if payload["v"] != CURSOR_VERSION or payload["k"] != kind:
        raise ContractValueError("Cursor does not belong to this method or contract version")
    if payload["s"] != site_id:
        raise ContractValueError("Cursor does not belong to this site")
    name = payload["n"]
    if not isinstance(name, str) or not name or len(name) > MAX_NAME_LENGTH:
        raise ContractValueError("Invalid cursor")
    return payload


def work_order_status(raw):
    return WORK_ORDER_STATUS.get(raw or "", "unknown")


def operation_status(raw):
    return OPERATION_STATUS.get(raw or "", "unknown")


def transfer_against(raw):
    if raw in (None, ""):
        return None
    try:
        return TRANSFER_AGAINST[raw]
    except KeyError as exc:
        raise ContractValueError(f"Unsupported transfer_material_against: {raw!r}") from exc


def lifecycle(docstatus):
    try:
        return LIFECYCLE[int(docstatus)]
    except (KeyError, TypeError, ValueError) as exc:
        raise ContractValueError("Draft or unknown document status is not exposed") from exc


def optional_text(value):
    return value if value not in (None, "") else None


def flag(value):
    try:
        return bool(int(value or 0))
    except (TypeError, ValueError, InvalidOperation) as exc:
        raise ContractValueError("Invalid check value") from exc
