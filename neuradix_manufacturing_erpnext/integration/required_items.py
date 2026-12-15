"""Required-items version form ``ri1`` (ADR-0012 M12). Dependency-free for fast tests.

The order fingerprint (``wo1``) leaves the order's required items out, and the ERP lets some of
them be edited on a submitted order. A material intent therefore carries this version as well,
and a posting refuses it once it no longer matches (``required_items_changed``). It changes when
any member below changes for any row, when a row is added or removed, and when a component's
live batch, expiry or serial tracking changes: which components must be measured depends on it
(ADR-0012 M2). Counters (transferred, consumed, returned) are not members.

Form ``ri1``:

- an object ``{"items": [...]}`` with one object per required-item row in row order, each with
  exactly the members of :data:`ITEM_MEMBERS`: ``row`` (the row number, an integer),
  ``item_code``, ``operation`` and ``stock_uom`` as stored text (empty as ``null``),
  ``required_qty`` as the contract's exact decimal, and the booleans
  ``include_item_in_manufacturing``, ``has_batch_no``, ``has_expiry_date`` and ``has_serial_no``
  (the last three are the component item's live flags);
- serialized with the companion's canonical JSON form v1;
- ``ri1:`` followed by the lowercase hex SHA-256 of that text's UTF-8 bytes.

``contracts/examples/required_items_version_vectors.json`` publishes test vectors; changing the
form needs a new form identifier, because Manufacturing stores versions it has read.
"""

import hashlib
import re

from neuradix_manufacturing_erpnext.integration import serialization as ser
from neuradix_manufacturing_erpnext.integration.canonical import canonical_json
from neuradix_manufacturing_erpnext.integration.constants import REQUIRED_ITEMS_FORM

TEXT_MEMBERS = ("item_code", "operation", "stock_uom")
FLAG_MEMBERS = (
    "include_item_in_manufacturing",
    "has_batch_no",
    "has_expiry_date",
    "has_serial_no",
)
ITEM_MEMBERS = tuple(sorted((*TEXT_MEMBERS, *FLAG_MEMBERS, "row", "required_qty")))
PATTERN = re.compile(rf"{REQUIRED_ITEMS_FORM}:[0-9a-f]{{64}}")


def values_from_row(row):
    """The ``ri1`` member values of one required-item row joined with its item's flags.

    ``row`` is a mapping read with ``CAST(required_qty AS CHAR)``.
    """
    values = {member: ser.optional_text(row.get(member)) for member in TEXT_MEMBERS}
    values.update({member: ser.flag(row.get(member)) for member in FLAG_MEMBERS})
    values["row"] = ser.non_negative_int(int(row.get("idx")))
    values["required_qty"] = ser.exact_decimal(row.get("required_qty"))
    return values


def canonical_text(items):
    """Canonical text of the ``ri1`` object for a complete list of member objects."""
    if not isinstance(items, list):
        raise ValueError("An ri1 version needs a list of rows")
    rows = []
    for item in items:
        if not isinstance(item, dict) or set(item) != set(ITEM_MEMBERS):
            raise ValueError("An ri1 row needs exactly its members")
        if item["item_code"] is None:
            raise ValueError("item_code must be text")
        for member in TEXT_MEMBERS:
            if item[member] is not None and not isinstance(item[member], str):
                raise ValueError(f"{member} must be text or null")
        for member in FLAG_MEMBERS:
            if not isinstance(item[member], bool):
                raise ValueError(f"{member} must be a boolean")
        if isinstance(item["row"], bool) or not isinstance(item["row"], int) or item["row"] < 1:
            raise ValueError("row must be a positive integer")
        if not isinstance(item["required_qty"], str):
            raise ValueError("required_qty must be text")
        rows.append(item)
    if [item["row"] for item in rows] != sorted({item["row"] for item in rows}):
        raise ValueError("Rows must be in ascending row order, each once")
    return canonical_json({"items": rows})


def version(items):
    digest = hashlib.sha256(canonical_text(items).encode("utf-8")).hexdigest()
    return f"{REQUIRED_ITEMS_FORM}:{digest}"


def of_rows(rows):
    """The version of stored rows; anything the form cannot express is a contract value error."""
    try:
        return version([values_from_row(row) for row in rows])
    except ser.ContractValueError:
        raise
    except (TypeError, ValueError) as exc:
        raise ser.ContractValueError(f"Required items cannot be versioned: {exc}") from exc
