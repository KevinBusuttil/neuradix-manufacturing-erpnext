"""Canonical JSON form v1 and the command payload hash. Dependency-free for fast tests.

This is Manufacturing's canonical form v1, an explicit subset of RFC 8785 (JCS), implemented
independently so the companion never trusts a client's hash:

- object members are sorted by key in UTF-16 code-unit order, with no whitespace;
- strings escape ``"`` and ``\\``, use ``\\b \\t \\n \\f \\r`` for those controls and ``\\u00xx``
  (lowercase hex) for the other controls below U+0020; everything else is raw UTF-8 without
  Unicode normalization; a string that is not valid Unicode (a lone surrogate) is refused;
- numbers are integers within 2^53-1 in magnitude, in minimal decimal form; fractions, exponents
  (which JSON parsers return as floats) and larger integers are refused. Quantities are decimal
  strings, never JSON numbers;
- ``true``, ``false`` and ``null`` as usual. Nesting deeper than :data:`MAX_DEPTH` is refused.

``sha256-canonical-v1`` is ``sha256:`` followed by the lowercase hex SHA-256 of the canonical
text's UTF-8 bytes.
"""

import hashlib

MAX_SAFE_INTEGER = 2**53 - 1
# Deeper nesting is refused rather than recursed into. Manufacturing's JSON parser (serde_json)
# refuses more than 128 nested levels too, so no valid request needs it.
MAX_DEPTH = 128
HASH_PREFIX = "sha256:"
# The members of a command request that its payload hash covers.
HASHED_MEMBERS = ("command_type", "origin", "payload", "payload_schema", "site")

_SHORT_ESCAPES = {
    '"': '\\"',
    "\\": "\\\\",
    "\b": "\\b",
    "\t": "\\t",
    "\n": "\\n",
    "\f": "\\f",
    "\r": "\\r",
}


class CanonicalError(ValueError):
    """The value is outside the canonical subset. ``reason`` is a stable code."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def canonical_json(value):
    """Return the canonical text of ``value`` (dict, list, str, int, bool or None)."""
    out = []
    _write(out, value, 0)
    return "".join(out)


def _write(out, value, depth):
    if depth > MAX_DEPTH:
        raise CanonicalError("nesting_too_deep")
    if value is None:
        out.append("null")
    elif value is True:
        out.append("true")
    elif value is False:
        out.append("false")
    elif isinstance(value, int):
        if not -MAX_SAFE_INTEGER <= value <= MAX_SAFE_INTEGER:
            raise CanonicalError("integer_out_of_range")
        out.append(str(int(value)))
    elif isinstance(value, float):
        raise CanonicalError("non_integer_number")
    elif isinstance(value, str):
        _write_string(out, value)
    elif isinstance(value, list | tuple):
        out.append("[")
        for index, item in enumerate(value):
            if index:
                out.append(",")
            _write(out, item, depth + 1)
        out.append("]")
    elif isinstance(value, dict):
        for key in value:
            if not isinstance(key, str):
                raise CanonicalError("non_string_key")
        out.append("{")
        for index, key in enumerate(sorted(value, key=_utf16_order)):
            if index:
                out.append(",")
            _write_string(out, key)
            out.append(":")
            _write(out, value[key], depth + 1)
        out.append("}")
    else:
        raise CanonicalError("unsupported_type")


def _utf16_order(key):
    # Big-endian UTF-16 bytes compare exactly like UTF-16 code units.
    return key.encode("utf-16-be", "surrogatepass")


def _write_string(out, text):
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise CanonicalError("invalid_unicode") from exc
    out.append('"')
    for character in text:
        escaped = _SHORT_ESCAPES.get(character)
        if escaped is not None:
            out.append(escaped)
        elif character < "\x20":
            out.append(f"\\u{ord(character):04x}")
        else:
            out.append(character)
    out.append('"')


def sha256_tag(canonical_text):
    """``sha256:`` and the lowercase hex SHA-256 of the canonical text's UTF-8 bytes."""
    return HASH_PREFIX + hashlib.sha256(canonical_text.encode("utf-8")).hexdigest()


def hash_input(command):
    """The object a command's payload hash covers (key, generation and versions excluded)."""
    return {member: command[member] for member in HASHED_MEMBERS}


def command_hash(command):
    """Return ``(canonical_text, payload_hash)`` for a command request mapping."""
    text = canonical_json(hash_input(command))
    return text, sha256_tag(text)
