"""Work Order fingerprint form ``wo1`` (ADR-0010 O6). Dependency-free for fast tests.

A fingerprint names the identity of a submitted Work Order and the fields an output posting
relies on, so Manufacturing can send back the order version it showed the operator without
interpreting it. It changes when any of these stored values change; dates, counters and status
are left out because posting changes or checks them separately.

Form ``wo1``:

- the object of :data:`MEMBERS` built by :func:`values_from_row`: names and selects as stored
  text, empty text as ``null``; ``creation`` as the exact stored value
  (``YYYY-MM-DD HH:MM:SS.ffffff``); ``qty`` as the contract's exact decimal (no trailing fraction
  zeros, independent of display precision); checks as booleans;
- serialized with the companion's canonical JSON form v1 (members sorted, compact);
- ``wo1:`` followed by the lowercase hex SHA-256 of that text's UTF-8 bytes.

``contracts/examples/order_fingerprint_vectors.json`` publishes test vectors; changing the form
needs a new form identifier, because Manufacturing stores fingerprints it has read.
"""

import hashlib
import re

from neuradix_manufacturing_erpnext.integration import serialization as ser
from neuradix_manufacturing_erpnext.integration.canonical import canonical_json
from neuradix_manufacturing_erpnext.integration.constants import FINGERPRINT_FORM

TEXT_MEMBERS = (
    "name",
    "company",
    "production_item",
    "bom_no",
    "stock_uom",
    "source_warehouse",
    "wip_warehouse",
    "fg_warehouse",
    "scrap_warehouse",
    "transfer_material_against",
)
FLAG_MEMBERS = (
    "use_multi_level_bom",
    "from_wip_warehouse",
    "skip_transfer",
    "track_semi_finished_goods",
    "has_batch_no",
    "has_serial_no",
)
MEMBERS = tuple(sorted((*TEXT_MEMBERS, *FLAG_MEMBERS, "creation", "qty")))
PATTERN = re.compile(rf"{FINGERPRINT_FORM}:[0-9a-f]{{64}}")


def values_from_row(row):
    """The ``wo1`` member values of a Work Order row (a mapping read with ``CAST(qty AS CHAR)``)."""
    values = {member: ser.optional_text(row.get(member)) for member in TEXT_MEMBERS}
    values.update({member: ser.flag(row.get(member)) for member in FLAG_MEMBERS})
    values["creation"] = ser.erp_version(row.get("creation"))
    values["qty"] = ser.exact_decimal(row.get("qty"))
    return values


def canonical_text(values):
    """Canonical text of a complete ``wo1`` member object."""
    if set(values) != set(MEMBERS):
        raise ValueError("A wo1 fingerprint needs exactly its members")
    for member in TEXT_MEMBERS:
        if values[member] is not None and not isinstance(values[member], str):
            raise ValueError(f"{member} must be text or null")
    for member in FLAG_MEMBERS:
        if not isinstance(values[member], bool):
            raise ValueError(f"{member} must be a boolean")
    for member in ("creation", "qty"):
        if not isinstance(values[member], str):
            raise ValueError(f"{member} must be text")
    return canonical_json(values)


def fingerprint(values):
    digest = hashlib.sha256(canonical_text(values).encode("utf-8")).hexdigest()
    return f"{FINGERPRINT_FORM}:{digest}"


def of_row(row):
    return fingerprint(values_from_row(row))
