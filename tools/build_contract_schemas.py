"""Generate the published JSON Schemas for the companion contract (reads and commands).

The schemas are committed under ``neuradix_manufacturing_erpnext/contracts`` and copied
verbatim into the Manufacturing repository. Run this script after changing a definition;
``tests/test_contract_schemas.py`` fails when the committed files are stale.

    python tools/build_contract_schemas.py          # rewrite the committed files
    python tools/build_contract_schemas.py --check  # exit 1 if they differ
"""

import argparse
import json
import sys
from pathlib import Path

CONTRACT_VERSION = "0.4.0-draft"
ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "neuradix_manufacturing_erpnext" / "contracts"
BASE_ID = "https://github.com/KevinBusuttil/neuradix-manufacturing-erpnext/contracts/"

# Frappe stores Float fields as DECIMAL(21,9): at most 12 integer and 9 fraction digits.
# Values are serialized exactly, without exponent, sign on zero or trailing fraction zeros.
NON_NEGATIVE_DECIMAL = r"^(0|[1-9][0-9]{0,11})(\.[0-9]{0,8}[1-9])?$"
ERP_TIMESTAMP = (
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}[+-][0-9]{2}:[0-9]{2}$"
)
ERP_DATE = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"
VERSION = r"^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}$"
SITE_ID = r"^[A-Z0-9][A-Z0-9_-]{0,63}$"
# Command contract (EN-02); mirrors integration/command_request.py.
UUID = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
NIL_UUID = "00000000-0000-0000-0000-000000000000"
COMMAND_TYPE_BODY = r"[a-z][a-z0-9_]{0,39}(\.[a-z][a-z0-9_]{0,39}){1,4}"
COMMAND_TYPE = "^" + COMMAND_TYPE_BODY + "$"
PAYLOAD_SCHEMA = "^" + COMMAND_TYPE_BODY + r"\.v[1-9][0-9]{0,3}$"
PAYLOAD_HASH = r"^sha256:[0-9a-f]{64}$"
REJECTION_CODE = r"^[a-z][a-z0-9_]{0,63}$"
MAX_GENERATION = 2**53 - 1


def nullable(schema):
    return {"anyOf": [schema, {"type": "null"}]}


def obj(properties, required=None):
    return {
        "type": "object",
        "additionalProperties": False,
        "required": sorted(required if required is not None else properties),
        "properties": properties,
    }


DEFS = {
    "decimal": {
        "type": "string",
        "pattern": NON_NEGATIVE_DECIMAL,
        "description": "Exact non-negative decimal from a DECIMAL(21,9) column, as a string.",
    },
    "erp_timestamp": {
        "type": "string",
        "format": "date-time",
        "pattern": ERP_TIMESTAMP,
        "description": "ERP wall-clock time with the ERP system time zone offset (not site time).",
    },
    "erp_date": {"type": "string", "format": "date", "pattern": ERP_DATE},
    "doc_name": {"type": "string", "minLength": 1, "maxLength": 140},
    "version": {
        "type": "string",
        "pattern": VERSION,
        "description": "Change token: the exact stored ERP modification value. Fixed width, so "
        "string order equals stored order; compare for equality and ordering only.",
    },
    "cursor": {"type": "string", "minLength": 1, "maxLength": 1024},
    "source": obj(
        {
            "system": {"const": "erpnext"},
            "instance": {"type": "string", "minLength": 1, "maxLength": 255},
            "erp_time_zone": {"type": "string", "minLength": 1, "maxLength": 64},
        }
    ),
    "site": obj(
        {
            "site_id": {"type": "string", "pattern": SITE_ID},
            "company": {"$ref": "#/$defs/doc_name"},
            "root_warehouse": {"$ref": "#/$defs/doc_name"},
        }
    ),
    "work_order_quantities": obj(
        {
            key: {"$ref": "#/$defs/decimal"}
            for key in (
                "planned",
                "produced",
                "material_transferred",
                "process_loss",
                "disassembled",
            )
        }
    ),
    "work_order_summary": obj(
        {
            "name": {"$ref": "#/$defs/doc_name"},
            "version": {"$ref": "#/$defs/version"},
            "modified_at": {"$ref": "#/$defs/erp_timestamp"},
            "lifecycle": {"enum": ["submitted", "cancelled"]},
            "status": {
                "enum": [
                    "submitted",
                    "not_started",
                    "in_process",
                    "completed",
                    "stopped",
                    "closed",
                    "cancelled",
                    "unknown",
                ]
            },
            "erp_status": {"type": "string", "maxLength": 140},
            "company": {"$ref": "#/$defs/doc_name"},
            "production_item": obj(
                {
                    "item_code": {"$ref": "#/$defs/doc_name"},
                    "item_name": nullable({"type": "string"}),
                }
            ),
            "bom_no": {"$ref": "#/$defs/doc_name"},
            "stock_uom": nullable({"$ref": "#/$defs/doc_name"}),
            "quantities": {"$ref": "#/$defs/work_order_quantities"},
            "warehouses": obj(
                {
                    "wip": nullable({"$ref": "#/$defs/doc_name"}),
                    "fg": {"$ref": "#/$defs/doc_name"},
                    "source": nullable({"$ref": "#/$defs/doc_name"}),
                    "scrap": nullable({"$ref": "#/$defs/doc_name"}),
                }
            ),
            "planned_start_at": {"$ref": "#/$defs/erp_timestamp"},
            "planned_end_at": nullable({"$ref": "#/$defs/erp_timestamp"}),
            "actual_start_at": nullable({"$ref": "#/$defs/erp_timestamp"}),
            "actual_end_at": nullable({"$ref": "#/$defs/erp_timestamp"}),
            "expected_delivery_date": nullable({"$ref": "#/$defs/erp_date"}),
            "amended_from": nullable({"$ref": "#/$defs/doc_name"}),
            "references": obj(
                {
                    key: nullable({"$ref": "#/$defs/doc_name"})
                    for key in ("sales_order", "production_plan", "material_request", "project")
                }
            ),
        }
    ),
    "work_order_required_item": obj(
        {
            "row": {"type": "integer", "minimum": 1},
            "item_code": {"$ref": "#/$defs/doc_name"},
            "item_name": nullable({"type": "string"}),
            "operation": nullable({"$ref": "#/$defs/doc_name"}),
            "source_warehouse": nullable({"$ref": "#/$defs/doc_name"}),
            "stock_uom": nullable({"$ref": "#/$defs/doc_name"}),
            "include_item_in_manufacturing": {"type": "boolean"},
            "allow_alternative_item": {"type": "boolean"},
            "quantities": obj(
                {
                    key: {"$ref": "#/$defs/decimal"}
                    for key in ("required", "transferred", "consumed", "returned")
                }
            ),
        }
    ),
    "work_order_operation": obj(
        {
            "row": {"type": "integer", "minimum": 1},
            "sequence_id": nullable({"type": "integer"}),
            "operation": {"$ref": "#/$defs/doc_name"},
            "workstation": nullable({"$ref": "#/$defs/doc_name"}),
            "workstation_type": nullable({"$ref": "#/$defs/doc_name"}),
            "bom": nullable({"$ref": "#/$defs/doc_name"}),
            "status": {"enum": ["pending", "work_in_progress", "completed", "unknown"]},
            "erp_status": nullable({"type": "string", "maxLength": 140}),
            "quantities": obj(
                {key: {"$ref": "#/$defs/decimal"} for key in ("completed", "process_loss")}
            ),
            "planned_minutes": {"$ref": "#/$defs/decimal"},
            "planned_start_at": nullable({"$ref": "#/$defs/erp_timestamp"}),
            "planned_end_at": nullable({"$ref": "#/$defs/erp_timestamp"}),
            "actual_start_at": nullable({"$ref": "#/$defs/erp_timestamp"}),
            "actual_end_at": nullable({"$ref": "#/$defs/erp_timestamp"}),
        }
    ),
    "work_order_detail_extension": obj(
        {
            "use_multi_level_bom": {"type": "boolean"},
            "skip_transfer": {"type": "boolean"},
            "transfer_material_against": nullable({"enum": ["work_order", "job_card"]}),
            "has_serial_no": {"type": "boolean"},
            "has_batch_no": {"type": "boolean"},
            "required_items": {
                "type": "array",
                "items": {"$ref": "#/$defs/work_order_required_item"},
            },
            "operations": {"type": "array", "items": {"$ref": "#/$defs/work_order_operation"}},
        }
    ),
    "work_order_deletion": obj(
        {
            "name": {"$ref": "#/$defs/doc_name"},
            "deleted_at": {"$ref": "#/$defs/erp_timestamp"},
            "last_version": {"$ref": "#/$defs/version"},
            "last_lifecycle": {"enum": ["submitted", "cancelled"]},
        }
    ),
    "uuid": {
        "type": "string",
        "pattern": UUID,
        "not": {"const": NIL_UUID},
        "description": "Lowercase hyphenated UUID; the nil UUID is refused.",
    },
    "command_key": {
        "$ref": "#/$defs/uuid",
        "description": "Command key: Manufacturing's outbox message_id. One receipt per key per "
        "ERP instance.",
    },
    "generation": {
        "type": "integer",
        "minimum": 1,
        "maximum": MAX_GENERATION,
        "description": "Manufacturing's delivery lease generation, the fencing token.",
    },
    "command_type": {"type": "string", "pattern": COMMAND_TYPE},
    "payload_schema": {"type": "string", "pattern": PAYLOAD_SCHEMA},
    "payload_hash": {
        "type": "string",
        "pattern": PAYLOAD_HASH,
        "description": "sha256-canonical-v1 of {command_type, origin, payload, payload_schema, "
        "site}; recomputed by the server.",
    },
    "origin": obj(
        {
            "command_id": {"$ref": "#/$defs/uuid"},
            "receipt_id": {"$ref": "#/$defs/uuid"},
            "correlation_id": {"$ref": "#/$defs/uuid"},
            "submitted_by": {"$ref": "#/$defs/uuid"},
        }
    ),
    "native_ref": obj(
        {
            "doctype": {"$ref": "#/$defs/doc_name"},
            "name": {"$ref": "#/$defs/doc_name"},
        }
    ),
}


def receipt_variant(status, command, applied, fenced, result, rejection, refs):
    """One closed receipt shape; every member is always present."""
    return obj(
        {
            "key": {"$ref": "#/$defs/command_key"},
            "site_id": {"type": "string", "pattern": SITE_ID},
            "status": {"const": status},
            "command_type": command({"$ref": "#/$defs/command_type"}),
            "payload_schema": command({"$ref": "#/$defs/payload_schema"}),
            "payload_hash": command({"$ref": "#/$defs/payload_hash"}),
            "origin": command({"$ref": "#/$defs/origin"}),
            "applied_generation": applied,
            "fenced_through": fenced,
            "recorded_at": {"$ref": "#/$defs/erp_timestamp"},
            "result": result,
            "rejection_code": rejection,
            "native_refs": refs,
        }
    )


NULL = {"type": "null"}
FINAL_OR_FENCED = ("committed", "rejected", "fenced")
NO_REFS = {"type": "array", "maxItems": 0}


def present(schema):
    return schema


def absent(_schema):
    return NULL


DEFS["command_receipt"] = {
    "description": "Durable receipt of one command key. committed and rejected are final. "
    "A fenced receipt that no request applied carries no command members.",
    "oneOf": [
        receipt_variant(
            "committed",
            present,
            {"$ref": "#/$defs/generation"},
            nullable({"$ref": "#/$defs/generation"}),
            {"type": "object", "description": "The operation's result (at most 4 KiB canonical)."},
            NULL,
            {"type": "array", "maxItems": 64, "items": {"$ref": "#/$defs/native_ref"}},
        ),
        receipt_variant(
            "rejected",
            present,
            {"$ref": "#/$defs/generation"},
            nullable({"$ref": "#/$defs/generation"}),
            NULL,
            {"type": "string", "pattern": REJECTION_CODE},
            NO_REFS,
        ),
        receipt_variant(
            "fenced",
            absent,
            NULL,
            {"$ref": "#/$defs/generation"},
            NULL,
            NULL,
            NO_REFS,
        ),
    ],
}


def envelope(schema_id, extra):
    properties = {
        "schema": {"const": schema_id},
        "contract_version": {"const": CONTRACT_VERSION},
        "source": {"$ref": "#/$defs/source"},
        "site": {"$ref": "#/$defs/site"},
        "generated_at": {"$ref": "#/$defs/erp_timestamp"},
        **extra,
    }
    return properties


def page(schema_id, item_ref):
    return envelope(
        schema_id,
        {
            "page_size": {"type": "integer", "minimum": 1, "maximum": 200},
            "items": {"type": "array", "maxItems": 200, "items": {"$ref": item_ref}},
            "next_cursor": nullable({"$ref": "#/$defs/cursor"}),
        },
    )


def detail_object():
    # A detail is the summary plus the extension; unevaluatedProperties closes the union.
    summary = DEFS["work_order_summary"]
    extension = DEFS["work_order_detail_extension"]
    return {
        "type": "object",
        "required": sorted(summary["required"] + extension["required"]),
        "properties": {**summary["properties"], **extension["properties"]},
        "additionalProperties": False,
    }


DEFS["work_order_detail"] = detail_object()


def capabilities():
    return {
        "schema": {"const": "neuradix.erpnext.capabilities.v1"},
        "contract_version": {"const": CONTRACT_VERSION},
        "maturity": {"enum": ["development"]},
        "target_erpnext_major": {"const": 16},
        "operations": obj(
            {
                "read_work_orders": {"const": True},
                "post_stock": {"const": False},
                "post_production": {"const": False},
                "maintenance_sync": {"const": False},
                "discover_command_outcome": {"const": True},
            }
        ),
        "read_contracts": obj(
            {
                "work_order_page": {"const": "neuradix.erpnext.work_order_page.v1"},
                "work_order_detail": {"const": "neuradix.erpnext.work_order_detail.v1"},
                "work_order_deletion_page": {
                    "const": "neuradix.erpnext.work_order_deletion_page.v1"
                },
            }
        ),
        "commands": obj(
            {
                "request_schema": {"const": "neuradix.erpnext.command_request.v1"},
                "result_schema": {"const": "neuradix.erpnext.command_result.v1"},
                "outcome_schema": {"const": "neuradix.erpnext.command_outcome.v1"},
                "fence_schema": {"const": "neuradix.erpnext.fence_result.v1"},
                "key_scope": {"const": "erp_instance"},
                "hash": {"const": "sha256-canonical-v1"},
                "command_types": {
                    "type": "array",
                    "description": "Executable (command_type, payload_schema) pairs, each "
                    "once, sorted by command_type then payload_schema; empty in production "
                    "until EN-03.",
                    "items": obj(
                        {
                            "command_type": {"$ref": "#/$defs/command_type"},
                            "payload_schema": {"$ref": "#/$defs/payload_schema"},
                        }
                    ),
                },
            }
        ),
        "limits": obj(
            {
                "page_size_default": {"const": 50},
                "page_size_max": {"const": 200},
            }
        ),
        "sync": obj(
            {
                "order": {"const": ["modified", "name"]},
                "lifecycles": {"const": ["submitted", "cancelled"]},
                "recommended_overlap_seconds": {"type": "integer", "minimum": 0},
                "full_reconciliation_required": {"const": True},
            }
        ),
        "principal": nullable(
            obj(
                {
                    "user": {"type": "string", "minLength": 1},
                    "sites": {"type": "array", "items": {"$ref": "#/$defs/site"}},
                    "command_access": {
                        "type": "boolean",
                        "description": "The principal holds the Operator role.",
                    },
                }
            )
        ),
        "source": {"$ref": "#/$defs/source"},
    }


def command_request():
    return {
        "schema": {"const": "neuradix.erpnext.command_request.v1"},
        "contract_version": {"const": CONTRACT_VERSION},
        "key": {"$ref": "#/$defs/command_key"},
        "generation": {"$ref": "#/$defs/generation"},
        "site": {"type": "string", "pattern": SITE_ID},
        "command_type": {"$ref": "#/$defs/command_type"},
        "payload_schema": {"$ref": "#/$defs/payload_schema"},
        "payload": {
            "type": "object",
            "description": "Canonical subset only: integers within 2^53-1 (no fractions or "
            "exponents), nesting at most 128 levels, at most 16 KiB canonical.",
        },
        "origin": {"$ref": "#/$defs/origin"},
        "payload_hash": {"$ref": "#/$defs/payload_hash"},
    }


def command_answer(schema_id, extra):
    properties = {
        "schema": {"const": schema_id},
        "contract_version": {"const": CONTRACT_VERSION},
        "generated_at": {"$ref": "#/$defs/erp_timestamp"},
        "source": {"$ref": "#/$defs/source"},
        "site": {"$ref": "#/$defs/site"},
        "key": {"$ref": "#/$defs/command_key"},
        **extra,
    }
    return properties


def used_defs(root):
    """Return only the $defs reachable from ``root`` so each file stays self-contained."""
    seen = set()

    def walk(node):
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/$defs/"):
                key = ref.rsplit("/", 1)[1]
                if key not in seen:
                    seen.add(key)
                    walk(DEFS[key])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(root)
    return {key: DEFS[key] for key in sorted(seen)}


def status_binding(member, statuses, null_status=None):
    """Tie an answer's ``member`` to its receipt: the same status, null only for ``null_status``."""
    rules = [
        {
            "if": {"properties": {member: {"const": status}}, "required": [member]},
            "then": {
                "properties": {
                    "receipt": {
                        "type": "object",
                        "required": ["status"],
                        "properties": {"status": {"const": status}},
                    }
                }
            },
        }
        for status in statuses
    ]
    if null_status:
        rules.append(
            {
                "if": {"properties": {member: {"const": null_status}}, "required": [member]},
                "then": {"properties": {"receipt": NULL}},
            }
        )
    return {"allOf": rules}


def document(schema_id, title, properties, description, constraints=None):
    body = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": BASE_ID + schema_id + ".schema.json",
        "title": title,
        "description": description,
        "type": "object",
        "additionalProperties": False,
        "required": sorted(properties),
        "properties": properties,
    }
    body.update(constraints or {})
    body["$defs"] = used_defs(body)
    return body


def build():
    page_id = "neuradix.erpnext.work_order_page.v1"
    detail_id = "neuradix.erpnext.work_order_detail.v1"
    deletion_id = "neuradix.erpnext.work_order_deletion_page.v1"
    detail_props = envelope(detail_id, {"work_order": {"$ref": "#/$defs/work_order_detail"}})
    documents = {
        page_id: document(
            page_id,
            "Scoped ERPNext Work Order page",
            page(page_id, "#/$defs/work_order_summary"),
            "Submitted and cancelled Work Orders of one Manufacturing site, ordered by "
            "(modified, name). Returned inside Frappe's `message` wrapper.",
        ),
        detail_id: document(
            detail_id,
            "Scoped ERPNext Work Order detail",
            detail_props,
            "One Work Order with its own required-item and operation rows. Linked BOM, Item "
            "and Warehouse records are referenced by name only.",
        ),
        deletion_id: document(
            deletion_id,
            "Scoped ERPNext Work Order deletion markers",
            page(deletion_id, "#/$defs/work_order_deletion"),
            "Best-effort deletion markers from Frappe's Deleted Document log. Periodic full "
            "reconciliation remains required.",
        ),
        "neuradix.erpnext.command_request.v1": document(
            "neuradix.erpnext.command_request.v1",
            "Companion command request",
            command_request(),
            "The `command` member of a submit_command JSON body. Unknown members are refused.",
        ),
        "neuradix.erpnext.command_result.v1": document(
            "neuradix.erpnext.command_result.v1",
            "Companion command result",
            command_answer(
                "neuradix.erpnext.command_result.v1",
                {
                    "outcome": {"enum": ["committed", "rejected", "fenced"]},
                    "replayed": {"type": "boolean"},
                    "receipt": {"$ref": "#/$defs/command_receipt"},
                },
            ),
            "Recorded outcome of submit_command; replayed is true when the receipt already "
            "existed with the same hash. Returned inside Frappe's `message` wrapper.",
            status_binding("outcome", FINAL_OR_FENCED),
        ),
        "neuradix.erpnext.command_outcome.v1": document(
            "neuradix.erpnext.command_outcome.v1",
            "Companion command outcome lookup",
            command_answer(
                "neuradix.erpnext.command_outcome.v1",
                {
                    "status": {"enum": ["committed", "rejected", "fenced", "not_found"]},
                    "receipt": nullable({"$ref": "#/$defs/command_receipt"}),
                },
            ),
            "Result of command_outcome. not_found (receipt null) proves only that no receipt "
            "was visible to that read in the caller's scope.",
            status_binding("status", FINAL_OR_FENCED, "not_found"),
        ),
        "neuradix.erpnext.fence_result.v1": document(
            "neuradix.erpnext.fence_result.v1",
            "Companion command fence result",
            command_answer(
                "neuradix.erpnext.fence_result.v1",
                {
                    "status": {"enum": ["committed", "rejected", "fenced", "in_progress"]},
                    "receipt": nullable({"$ref": "#/$defs/command_receipt"}),
                },
            ),
            "Result of fence_command. fenced is authoritative: no request with the key and a "
            "generation at or below fenced_through will apply. in_progress (receipt null) "
            "recorded nothing.",
            status_binding("status", FINAL_OR_FENCED, "in_progress"),
        ),
        "neuradix.erpnext.capabilities.v1": document(
            "neuradix.erpnext.capabilities.v1",
            "Companion capability profile",
            capabilities(),
            "Declared companion operations, read-contract identifiers and command contract.",
        ),
    }
    return {f"{key}.schema.json": value for key, value in documents.items()}


def render(value):
    return json.dumps(value, indent=2, sort_keys=False) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    stale = []
    for filename, value in build().items():
        path = OUT / filename
        text = render(value)
        if args.check:
            if not path.exists() or path.read_text() != text:
                stale.append(filename)
        else:
            path.write_text(text)
    if stale:
        print("Stale contract schemas: " + ", ".join(stale), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
