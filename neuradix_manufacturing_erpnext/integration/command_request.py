"""Validation of command requests, keys and operation results. Dependency-free for fast tests.

Every check here runs before the companion reads or writes a receipt, so a failure records
nothing. The server recomputes the canonical hash and never trusts the client's value.
"""

import re
from dataclasses import dataclass

from neuradix_manufacturing_erpnext.integration import canonical
from neuradix_manufacturing_erpnext.integration.command_errors import (
    InvalidCommand,
    PayloadHashMismatch,
)
from neuradix_manufacturing_erpnext.integration.constants import (
    CONTRACT_VERSION,
    MAX_GENERATION,
    MAX_NATIVE_REFS,
    MAX_PAYLOAD_BYTES,
    MAX_RESULT_BYTES,
    SCHEMA_COMMAND_REQUEST,
)

UUID_PATTERN = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
NIL_UUID = "00000000-0000-0000-0000-000000000000"
COMMAND_TYPE_PATTERN = r"[a-z][a-z0-9_]{0,39}(\.[a-z][a-z0-9_]{0,39}){1,4}"
PAYLOAD_SCHEMA_PATTERN = COMMAND_TYPE_PATTERN + r"\.v[1-9][0-9]{0,3}"
PAYLOAD_HASH_PATTERN = r"sha256:[0-9a-f]{64}"
SITE_ID_PATTERN = r"[A-Z0-9][A-Z0-9_-]{0,63}"
REJECTION_CODE_PATTERN = r"[a-z][a-z0-9_]{0,63}"
MAX_DOC_NAME_LENGTH = 140

ORIGIN_MEMBERS = ("command_id", "receipt_id", "correlation_id", "submitted_by")
REQUEST_MEMBERS = frozenset(
    {
        "schema",
        "contract_version",
        "key",
        "generation",
        "site",
        "command_type",
        "payload_schema",
        "payload",
        "origin",
        "payload_hash",
    }
)

_UUID = re.compile(UUID_PATTERN)
_COMMAND_TYPE = re.compile(COMMAND_TYPE_PATTERN)
_PAYLOAD_SCHEMA = re.compile(PAYLOAD_SCHEMA_PATTERN)
_PAYLOAD_HASH = re.compile(PAYLOAD_HASH_PATTERN)
_SITE_ID = re.compile(SITE_ID_PATTERN)
_REJECTION_CODE = re.compile(REJECTION_CODE_PATTERN)


@dataclass(frozen=True)
class CommandRequest:
    key: str
    generation: int
    site: str
    command_type: str
    payload_schema: str
    payload: dict
    origin: dict
    payload_hash: str
    canonical_text: str


def is_uuid(value):
    """Lowercase hyphenated UUID text, not the nil UUID."""
    return isinstance(value, str) and bool(_UUID.fullmatch(value)) and value != NIL_UUID


def command_key(value):
    if not is_uuid(value):
        raise InvalidCommand()
    return value


def generation(value):
    # bool is an int subclass; strings are refused so a JSON body's integer is the only form.
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidCommand()
    if not 1 <= value <= MAX_GENERATION:
        raise InvalidCommand()
    return value


def site_id(value):
    if not isinstance(value, str) or not _SITE_ID.fullmatch(value):
        raise InvalidCommand()
    return value


def parse_command(command):
    """Validate a ``command`` object and its hash; return a :class:`CommandRequest`."""
    if not isinstance(command, dict) or set(command) != REQUEST_MEMBERS:
        raise InvalidCommand()
    if command["schema"] != SCHEMA_COMMAND_REQUEST:
        raise InvalidCommand()
    if command["contract_version"] != CONTRACT_VERSION:
        raise InvalidCommand()
    key = command_key(command["key"])
    gen = generation(command["generation"])
    site = site_id(command["site"])
    command_type = command["command_type"]
    if not isinstance(command_type, str) or not _COMMAND_TYPE.fullmatch(command_type):
        raise InvalidCommand()
    payload_schema = command["payload_schema"]
    if not isinstance(payload_schema, str) or not _PAYLOAD_SCHEMA.fullmatch(payload_schema):
        raise InvalidCommand()
    origin = command["origin"]
    if not isinstance(origin, dict) or set(origin) != set(ORIGIN_MEMBERS):
        raise InvalidCommand()
    if not all(is_uuid(origin[member]) for member in ORIGIN_MEMBERS):
        raise InvalidCommand()
    payload = command["payload"]
    if not isinstance(payload, dict):
        raise InvalidCommand()
    try:
        payload_text = canonical.canonical_json(payload)
        text, recomputed = canonical.command_hash(command)
    except canonical.CanonicalError as exc:
        raise InvalidCommand() from exc
    if len(payload_text.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise InvalidCommand()
    claimed = command["payload_hash"]
    if not isinstance(claimed, str) or not _PAYLOAD_HASH.fullmatch(claimed):
        raise InvalidCommand()
    if claimed != recomputed:
        raise PayloadHashMismatch()
    return CommandRequest(
        key=key,
        generation=gen,
        site=site,
        command_type=command_type,
        payload_schema=payload_schema,
        payload=payload,
        origin={member: origin[member] for member in ORIGIN_MEMBERS},
        payload_hash=recomputed,
        canonical_text=text,
    )


class InvalidOperationResult(ValueError):
    """An operation returned a result outside the contract (a programming error, HTTP 500)."""


def operation_result_text(result):
    """Canonical text of an operation's result object (at most 4 KiB)."""
    if not isinstance(result, dict):
        raise InvalidOperationResult("result must be an object")
    try:
        text = canonical.canonical_json(result)
    except canonical.CanonicalError as exc:
        raise InvalidOperationResult(f"result is not canonical JSON: {exc.reason}") from exc
    if len(text.encode("utf-8")) > MAX_RESULT_BYTES:
        raise InvalidOperationResult("result exceeds 4 KiB")
    return text


def native_refs_text(refs):
    """Canonical text of ``[{doctype, name}]`` references, kept in the operation's order."""
    if not isinstance(refs, list | tuple) or len(refs) > MAX_NATIVE_REFS:
        raise InvalidOperationResult("native_refs must be a list of at most 64 references")
    cleaned = []
    for ref in refs:
        if not isinstance(ref, dict) or set(ref) != {"doctype", "name"}:
            raise InvalidOperationResult("each native ref is {doctype, name}")
        for member in ("doctype", "name"):
            value = ref[member]
            if not isinstance(value, str) or not 1 <= len(value) <= MAX_DOC_NAME_LENGTH:
                raise InvalidOperationResult("native ref values are 1-140 character strings")
        cleaned.append({"doctype": ref["doctype"], "name": ref["name"]})
    try:
        return canonical.canonical_json(cleaned)
    except canonical.CanonicalError as exc:
        raise InvalidOperationResult(f"native_refs are not canonical JSON: {exc.reason}") from exc


def rejection_code(code):
    if not isinstance(code, str) or not _REJECTION_CODE.fullmatch(code):
        raise InvalidOperationResult("rejection code must match " + REJECTION_CODE_PATTERN)
    return code
