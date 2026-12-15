"""Payloads of the material command types and of output payload version 2 (ADR-0012).

Dependency-free. :func:`parse_material_payload` and :func:`parse_output_v2` refuse every JSON
value the published schemas refuse with ``InvalidCommand`` and return typed values: exact
``Decimal`` quantities and aware ``datetime`` values. The patterns mirror
``tools/build_contract_schemas.py``.

Bounds (Kevin's increment 2 decision 1): at most 50 rows per array, checked here, and at most
16 KiB of canonical UTF-8 payload, checked by ``command_request.parse_command`` before this runs.
Each bound refuses on its own, before any receipt exists; nothing is truncated or split.

A repeated item and lot is not a schema refusal: the operation refuses it durably
(``duplicate_row``). Repeated measured items are (the schema's ``uniqueItems``).
"""

import datetime as dt
import re
from dataclasses import dataclass

from neuradix_manufacturing_erpnext.integration.command_errors import InvalidCommand
from neuradix_manufacturing_erpnext.integration.constants import (
    CONSUMPTION_COMMAND_TYPE,
    MAX_MATERIAL_ROWS,
    REMARKS_PREFIXES,
    RETURN_COMMAND_TYPE,
    RETURN_MODES,
    TRANSFER_COMMAND_TYPE,
)
from neuradix_manufacturing_erpnext.integration.output_request import (
    _FINGERPRINT,
    _LOT_CODE,
    _POSITIVE_DECIMAL,
    MATERIAL_POLICY,
    PAYLOAD_MEMBERS,
    _decimal,
    _name,
    instant,
    parse_payload,
)

COMMON_MEMBERS = frozenset(
    {"order", "order_version", "required_items_version", "rows", "occurred_at", "deadline"}
)
TYPE_MEMBERS = {
    TRANSFER_COMMAND_TYPE: frozenset({"source_location"}),
    RETURN_COMMAND_TYPE: frozenset({"mode", "target_location"}),
    CONSUMPTION_COMMAND_TYPE: frozenset(),
}
ROW_MEMBERS = frozenset({"item_code", "quantity", "uom", "lot"})
EXPLICIT_ROWS = "explicit_rows"
MATERIAL_POLICIES = (MATERIAL_POLICY, EXPLICIT_ROWS)
PAYLOAD_MEMBERS_V2 = PAYLOAD_MEMBERS | {"required_items_version", "measured_items", "consumption"}
_REQUIRED_ITEMS_VERSION = re.compile(r"ri1:[0-9a-f]{64}")


@dataclass(frozen=True)
class MaterialRow:
    item_code: str
    quantity: object  # Decimal
    uom: str
    lot: str | None


@dataclass(frozen=True)
class MaterialIntent:
    command_type: str
    order: str
    order_version: str
    required_items_version: str
    rows: tuple
    occurred_at: object  # aware datetime or None
    deadline: object  # aware datetime
    source_location: str | None = None
    mode: str | None = None
    target_location: str | None = None


@dataclass(frozen=True)
class OutputMaterial:
    """Output payload version 2's material members."""

    policy: str
    required_items_version: str | None
    measured_items: tuple
    consumption: tuple

    @property
    def explicit(self):
        return self.policy == EXPLICIT_ROWS


def _required_items_version(value):
    if not isinstance(value, str) or not _REQUIRED_ITEMS_VERSION.fullmatch(value):
        raise InvalidCommand()
    return value


def _lot(value):
    if value is None:
        return None
    if not isinstance(value, str) or not _LOT_CODE.fullmatch(value):
        raise InvalidCommand()
    return value


def _row(value):
    if not isinstance(value, dict) or set(value) != ROW_MEMBERS:
        raise InvalidCommand()
    return MaterialRow(
        item_code=_name(value["item_code"]),
        quantity=_decimal(value["quantity"], _POSITIVE_DECIMAL),
        uom=_name(value["uom"]),
        lot=_lot(value["lot"]),
    )


def _rows(value, minimum):
    """1 (material) or 0 (output consumption) to :data:`MAX_MATERIAL_ROWS` rows."""
    if not isinstance(value, list) or not minimum <= len(value) <= MAX_MATERIAL_ROWS:
        raise InvalidCommand()
    return tuple(_row(row) for row in value)


def parse_material_payload(command_type, payload):
    """The typed intent of a transfer, return or consumption payload, or ``InvalidCommand``."""
    members = COMMON_MEMBERS | TYPE_MEMBERS[command_type]
    if not isinstance(payload, dict) or set(payload) != members:
        raise InvalidCommand()
    order_version = payload["order_version"]
    if not isinstance(order_version, str) or not _FINGERPRINT.fullmatch(order_version):
        raise InvalidCommand()
    occurred_at = payload["occurred_at"]
    extra = {}
    if command_type == TRANSFER_COMMAND_TYPE:
        extra["source_location"] = _name(payload["source_location"])
    elif command_type == RETURN_COMMAND_TYPE:
        if payload["mode"] not in RETURN_MODES:
            raise InvalidCommand()
        extra["mode"] = payload["mode"]
        extra["target_location"] = _name(payload["target_location"])
    return MaterialIntent(
        command_type=command_type,
        order=_name(payload["order"]),
        order_version=order_version,
        required_items_version=_required_items_version(payload["required_items_version"]),
        rows=_rows(payload["rows"], 1),
        occurred_at=None if occurred_at is None else instant(occurred_at),
        deadline=instant(payload["deadline"]),
        **extra,
    )


def parse_output_v2(payload):
    """``(OutputIntent, OutputMaterial)`` of a version 2 output payload, or ``InvalidCommand``."""
    if not isinstance(payload, dict) or set(payload) != PAYLOAD_MEMBERS_V2:
        raise InvalidCommand()
    policy = payload["material_policy"]
    if not isinstance(policy, str) or policy not in MATERIAL_POLICIES:
        raise InvalidCommand()
    # Every version 1 member keeps its version 1 rules.
    base = {member: payload[member] for member in PAYLOAD_MEMBERS}
    base["material_policy"] = MATERIAL_POLICY
    intent = parse_payload(base)
    measured = payload["measured_items"]
    if not isinstance(measured, list) or len(measured) > MAX_MATERIAL_ROWS:
        raise InvalidCommand()
    measured_items = tuple(_name(item) for item in measured)
    if len(set(measured_items)) != len(measured_items):
        raise InvalidCommand()
    consumption = _rows(payload["consumption"], 0)
    version = payload["required_items_version"]
    if policy == MATERIAL_POLICY:
        if version is not None or measured_items or consumption:
            raise InvalidCommand()
    else:
        version = _required_items_version(version)
    return intent, OutputMaterial(
        policy=policy,
        required_items_version=version,
        measured_items=measured_items,
        consumption=consumption,
    )


def duplicate_rows(rows):
    """True when an item and lot appear more than once (``duplicate_row``)."""
    pairs = [(row.item_code, row.lot) for row in rows]
    return len(set(pairs)) != len(pairs)


def remarks_line(key, intent):
    """The fixed remarks line of a material entry: prefix, key, the return's mode, occurrence."""
    occurred = (
        "not given"
        if intent.occurred_at is None
        else intent.occurred_at.astimezone(dt.timezone.utc).isoformat(timespec="microseconds")
    )
    mode = f" mode {intent.mode};" if intent.mode else ""
    return f"{REMARKS_PREFIXES[intent.command_type]} {key};{mode} occurred at {occurred} (UTC)."
