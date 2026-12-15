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

CONTRACT_VERSION = "0.7.0-draft"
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
# EN-03 (ADR-0010); mirrors integration/constants.py and integration/fingerprint.py.
POSITIVE_DECIMAL = r"^(0\.[0-9]{0,8}[1-9]|[1-9][0-9]{0,11}(\.[0-9]{0,8}[1-9])?)$"
INSTANT = (
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(\.[0-9]{1,9})?(Z|[+-][0-9]{2}:[0-9]{2})$"
)
FINGERPRINT = r"^wo1:[0-9a-f]{64}$"
REQUIRED_ITEMS_VERSION = r"^ri1:[0-9a-f]{64}$"
# A stock balance can be negative where the ERP allows negative stock; never "-0".
SIGNED_DECIMAL = r"^(0|-?[1-9][0-9]{0,11}(\.[0-9]{0,8}[1-9])?|-?0\.[0-9]{0,8}[1-9])$"
# A lot code: 1-140 characters, no control characters (C0, DEL, C1), no '<' or '>' (Frappe refuses
# them in a document name and sanitizes text holding them), no leading or trailing white space.
# White space is ECMAScript's \s spelled out, so every regex dialect reads it alike (Python's and
# Rust's \s differ from it). Identical to integration/output_request.py LOT_CODE_PATTERN.
LOT_WHITE_SPACE = r"\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
LOT_REFUSED = r"\x00-\x1f\x7f-\x9f<>"
LOT_EDGE = f"[^{LOT_WHITE_SPACE}{LOT_REFUSED}]"
LOT_CODE = f"^{LOT_EDGE}([^{LOT_REFUSED}]{{0,138}}{LOT_EDGE})?$"
OUTPUT_COMMAND_TYPE = "neuradix.erpnext.record_production_output"
OUTPUT_PAYLOAD_SCHEMA = OUTPUT_COMMAND_TYPE + ".v1"
OUTPUT_REJECTION_CODES = [
    "batch_conflict",
    "erp_validation",
    "exceeds_transferred",
    "insufficient_material",
    "intent_expired",
    "location_mismatch",
    "loss_mismatch",
    "lot_date_in_future",
    "lot_expired",
    "lot_policy_mismatch",
    "order_cancelled",
    "order_changed",
    "order_closed",
    "order_not_found",
    "order_stopped",
    "over_tolerance",
    "period_closed",
    "precision_exceeded",
    "unit_mismatch",
    "unsupported_order",
]
OUTPUT_PAYLOAD_SCHEMA_V2 = OUTPUT_COMMAND_TYPE + ".v2"
OUTPUT_V2_REJECTION_CODES = sorted(
    [
        *OUTPUT_REJECTION_CODES,
        "component_not_measured",
        "component_not_required",
        "consumption_not_recorded",
        "consumption_settings_unsupported",
        "duplicate_row",
        "input_lot_expired",
        "input_lot_not_found",
        "input_lot_policy_mismatch",
        "lot_short_in_wip",
        "required_items_changed",
        "unmeasured_batch_component",
    ]
)
# Material command types (ADR-0012): executable from increment 2 on test configurations only.
TRANSFER_COMMAND_TYPE = "neuradix.erpnext.transfer_material_to_wip"
RETURN_COMMAND_TYPE = "neuradix.erpnext.return_material_from_wip"
CONSUMPTION_COMMAND_TYPE = "neuradix.erpnext.record_material_consumption"
_ORDER_CODES = [
    "erp_validation",
    "intent_expired",
    "order_cancelled",
    "order_changed",
    "order_not_found",
    "order_stopped",
    "period_closed",
    "precision_exceeded",
    "required_items_changed",
    "unit_mismatch",
    "unsupported_order",
]
_ROW_CODES = ["component_not_required", "duplicate_row", "lot_not_found", "lot_policy_mismatch"]
MATERIAL_REJECTION_CODES = {
    TRANSFER_COMMAND_TYPE: sorted(
        [
            *_ORDER_CODES,
            *_ROW_CODES,
            "insufficient_material",
            "location_mismatch",
            "lot_expired",
            "order_closed",
            "transfer_above_requirement",
        ]
    ),
    RETURN_COMMAND_TYPE: sorted(
        [
            *_ORDER_CODES,
            *_ROW_CODES,
            "location_mismatch",
            "lot_expired",
            "lot_not_expired",
            "lot_short_in_wip",
            "order_not_completed",
        ]
    ),
    CONSUMPTION_COMMAND_TYPE: sorted(
        [*_ORDER_CODES, *_ROW_CODES, "lot_expired", "lot_short_in_wip", "order_closed"]
    ),
}
# Command type -> (payload schema, payload definition, result definition).
MATERIAL_TYPES = {
    TRANSFER_COMMAND_TYPE: (
        TRANSFER_COMMAND_TYPE + ".v1",
        "transfer_material_to_wip_payload",
        "transfer_material_to_wip_result",
    ),
    RETURN_COMMAND_TYPE: (
        RETURN_COMMAND_TYPE + ".v1",
        "return_material_from_wip_payload",
        "return_material_from_wip_result",
    ),
    CONSUMPTION_COMMAND_TYPE: (
        CONSUMPTION_COMMAND_TYPE + ".v1",
        "record_material_consumption_payload",
        "record_material_consumption_result",
    ),
}
MAX_MATERIAL_ROWS = 50
RECEIPT_COMMAND_TYPES = sorted([OUTPUT_COMMAND_TYPE, *MATERIAL_TYPES])
STOCK_ENTRY_KINDS = [
    "consumption",
    "other",
    "output",
    "return_from_wip",
    "transfer",
    "transfer_to_wip",
]
BACKFLUSH_BASES = ["bom", "material_transferred", "unknown"]


NULL = {"type": "null"}


def nullable(schema):
    return {"anyOf": [schema, NULL]}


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
    "signed_decimal": {
        "type": "string",
        "pattern": SIGNED_DECIMAL,
        "description": "Exact decimal that may be negative (a stock balance), as a string; same "
        "form as decimal, with a leading - below zero, never -0.",
    },
    "required_items_version": {
        "type": "string",
        "pattern": REQUIRED_ITEMS_VERSION,
        "description": "Version of the order's required items, form ri1 (ADR-0012 M12): opaque "
        "to consumers, sent back unchanged as required_items_version.",
    },
    "positive_decimal": {
        "type": "string",
        "pattern": POSITIVE_DECIMAL,
        "description": "Exact decimal above zero, as a string; at most 12 integer and 9 fraction "
        "digits, no trailing fraction zeros.",
    },
    "instant": {
        "type": "string",
        "format": "date-time",
        "pattern": INSTANT,
        "description": "RFC 3339 time with an explicit offset (Z or +hh:mm).",
    },
    "order_fingerprint": {
        "type": "string",
        "pattern": FINGERPRINT,
        "description": "Work Order fingerprint, form wo1 (ADR-0010 O6): opaque to consumers, "
        "sent back unchanged as order_version.",
    },
    "backflush_basis": {
        "enum": BACKFLUSH_BASES,
        "description": "How a Manufacture entry consumes material: bom (the BOM's share) or "
        "material_transferred (what was transferred for manufacture); unknown for a value the "
        "contract does not know.",
    },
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
            "tracking": obj(
                {
                    key: {"type": "boolean"}
                    for key in ("has_batch_no", "has_expiry_date", "has_serial_no")
                },
            )
            | {"description": "The component item's live tracking flags (ADR-0012 M8)."},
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
    "work_order_plan_row": {
        "description": "The order's Production Plan row and its advisory headroom, computed "
        "without locks; the ERP's check at posting is authoritative. Exactly one shape: no single "
        "row (the order names no single row of its plan, so the ERP refuses posting: zero "
        "headroom); withheld (the plan belongs to another Company, or another draft or submitted "
        "order on the row lies outside the caller's site, so the row's quantities are not "
        "reported and no advisory check is possible); or known.",
        "oneOf": [
            obj(
                {
                    "row_type": NULL,
                    "row": NULL,
                    "planned": NULL,
                    "process_loss_percentage": NULL,
                    "maximum_for_order": {"const": "0"},
                    "remaining": {"const": "0"},
                }
            ),
            obj(
                {
                    "row_type": {"$ref": "#/$defs/plan_row_type"},
                    "row": {"$ref": "#/$defs/doc_name"},
                    "planned": NULL,
                    "process_loss_percentage": NULL,
                    "maximum_for_order": NULL,
                    "remaining": NULL,
                }
            ),
            obj(
                {
                    "row_type": {"$ref": "#/$defs/plan_row_type"},
                    "row": {"$ref": "#/$defs/doc_name"},
                    "planned": {"$ref": "#/$defs/decimal"},
                    "process_loss_percentage": {"$ref": "#/$defs/decimal"},
                    "maximum_for_order": {"$ref": "#/$defs/decimal"},
                    "remaining": {
                        "$ref": "#/$defs/decimal",
                        "description": "maximum_for_order less produced, at least 0.",
                    },
                }
            ),
        ],
    },
    "plan_row_type": {"enum": ["production_plan_item", "sub_assembly_item"]},
    "work_order_item_settings": obj(
        {
            "has_batch_no": {"type": "boolean"},
            "has_serial_no": {"type": "boolean"},
            "create_new_batch": {"type": "boolean"},
            "has_expiry_date": {"type": "boolean"},
            "shelf_life_in_days": nullable({"type": "integer", "minimum": 0}),
        }
    ),
    "work_order_detail_extension": obj(
        {
            "fingerprint": {"$ref": "#/$defs/order_fingerprint"},
            "created_at": {"$ref": "#/$defs/erp_timestamp"},
            "from_wip_warehouse": {"type": "boolean"},
            "track_semi_finished_goods": {"type": "boolean"},
            "backflush_basis": {"$ref": "#/$defs/backflush_basis"},
            "bom_process_loss_percentage": {"$ref": "#/$defs/decimal"},
            "stock_uom_whole_number": {"type": "boolean"},
            "item_settings": {
                "$ref": "#/$defs/work_order_item_settings",
                "description": "The production item's live settings, read when the order is.",
            },
            "plan_row": nullable({"$ref": "#/$defs/work_order_plan_row"}),
            "use_multi_level_bom": {"type": "boolean"},
            "skip_transfer": {"type": "boolean"},
            "transfer_material_against": nullable({"enum": ["work_order", "job_card"]}),
            "has_serial_no": {"type": "boolean"},
            "has_batch_no": {"type": "boolean"},
            "required_items": {
                "type": "array",
                "items": {"$ref": "#/$defs/work_order_required_item"},
            },
            "required_items_version": {"$ref": "#/$defs/required_items_version"},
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
    "record_production_output_payload": obj(
        {
            "order": {"$ref": "#/$defs/doc_name"},
            "order_version": {"$ref": "#/$defs/order_fingerprint"},
            "good_quantity": {"$ref": "#/$defs/positive_decimal"},
            "loss_quantity": {"$ref": "#/$defs/decimal"},
            "uom": {"$ref": "#/$defs/doc_name"},
            "lot": nullable(
                obj(
                    {
                        "code": {"type": "string", "pattern": LOT_CODE},
                        "continues_existing": {"type": "boolean"},
                        "production_date": {"$ref": "#/$defs/erp_date"},
                    }
                )
            ),
            "target_location": nullable({"$ref": "#/$defs/doc_name"}),
            "material_policy": {"const": "as_configured_in_erp"},
            "occurred_at": nullable({"$ref": "#/$defs/instant"}),
            "deadline": {"$ref": "#/$defs/instant"},
        }
    ),
    "record_production_output_result": obj(
        {
            "stock_entry": {"$ref": "#/$defs/doc_name"},
            "posted_at": {"$ref": "#/$defs/erp_timestamp"},
            "finished_quantity": {"$ref": "#/$defs/positive_decimal"},
            "process_loss_quantity": {"$ref": "#/$defs/decimal"},
            "target_warehouse": {"$ref": "#/$defs/doc_name"},
            "batch": nullable(
                obj(
                    {
                        "batch_id": {"$ref": "#/$defs/doc_name"},
                        "created": {"type": "boolean"},
                        "manufacturing_date": nullable({"$ref": "#/$defs/erp_date"}),
                        "expiry_date": nullable({"$ref": "#/$defs/erp_date"}),
                    }
                )
            ),
        }
    ),
    "production_output_row": obj(
        {
            "row": {"type": "integer", "minimum": 1},
            "item_code": {"$ref": "#/$defs/doc_name"},
            "quantity": {"$ref": "#/$defs/decimal"},
            "stock_uom": nullable({"$ref": "#/$defs/doc_name"}),
            "source_warehouse": nullable({"$ref": "#/$defs/doc_name"}),
            "target_warehouse": nullable({"$ref": "#/$defs/doc_name"}),
            "finished": {"type": "boolean"},
            "batch_no": nullable({"$ref": "#/$defs/doc_name"}),
        }
    ),
}


def location():
    """A row's warehouse: named when it is in the site's subtree, withheld (null) otherwise."""
    schema = obj(
        {
            "warehouse": nullable({"$ref": "#/$defs/doc_name"}),
            "in_site": {"type": "boolean"},
        }
    )
    schema["allOf"] = [
        {
            "if": {"properties": {"in_site": {"const": True}}, "required": ["in_site"]},
            "then": {"properties": {"warehouse": {"$ref": "#/$defs/doc_name"}}},
            "else": {"properties": {"warehouse": NULL}},
        }
    ]
    return schema


def material_row():
    return obj(
        {
            "item_code": {"$ref": "#/$defs/doc_name"},
            "quantity": {"$ref": "#/$defs/positive_decimal"},
            "uom": {"$ref": "#/$defs/doc_name"},
            "lot": nullable({"type": "string", "pattern": LOT_CODE}),
        }
    )


def material_rows(minimum):
    return {
        "type": "array",
        "minItems": minimum,
        "maxItems": MAX_MATERIAL_ROWS,
        "items": {"$ref": "#/$defs/material_row"},
        "description": "At most 50 rows; an item and lot appear once (duplicate_row). The "
        "payload's 16 KiB bound applies too.",
    }


def material_payload(extra):
    return obj(
        {
            "order": {"$ref": "#/$defs/doc_name"},
            "order_version": {"$ref": "#/$defs/order_fingerprint"},
            "required_items_version": {"$ref": "#/$defs/required_items_version"},
            **extra,
            "rows": material_rows(1),
            "occurred_at": nullable({"$ref": "#/$defs/instant"}),
            "deadline": {"$ref": "#/$defs/instant"},
        }
    )


def stock_entry():
    entry = obj(
        {
            "stock_entry": {"$ref": "#/$defs/doc_name"},
            "kind": {
                "enum": STOCK_ENTRY_KINDS,
                "description": "transfer_to_wip and return_from_wip (Material Transfer for "
                "Manufacture without and with is_return), consumption (Material Consumption for "
                "Manufacture), output (Manufacture), transfer (a plain Material Transfer), other.",
            },
            "erp_purpose": {"type": "string", "minLength": 1, "maxLength": 140},
            "state": {"enum": ["submitted", "cancelled"]},
            "version": {"$ref": "#/$defs/version"},
            "posted_at": {"$ref": "#/$defs/erp_timestamp"},
            "amended_from": nullable({"$ref": "#/$defs/doc_name"}),
            "amended_by": nullable({"$ref": "#/$defs/doc_name"}),
            "for_quantity": {"$ref": "#/$defs/decimal"},
            "finished_quantity": nullable({"$ref": "#/$defs/decimal"}),
            "process_loss_quantity": nullable({"$ref": "#/$defs/decimal"}),
            "rows": {"type": "array", "items": {"$ref": "#/$defs/stock_entry_row"}},
            "receipt": nullable(
                obj(
                    {
                        "key": {"$ref": "#/$defs/command_key"},
                        "command_type": {"enum": RECEIPT_COMMAND_TYPES},
                    }
                )
            ),
        }
    )
    entry["allOf"] = [
        {
            "if": {"properties": {"kind": {"const": "output"}}, "required": ["kind"]},
            "then": {
                "properties": {
                    "finished_quantity": {"not": NULL},
                    "process_loss_quantity": {"not": NULL},
                }
            },
            "else": {"properties": {"finished_quantity": NULL, "process_loss_quantity": NULL}},
        }
    ]
    return entry


DEFS.update(
    {
        "stock_location": location(),
        "lot_quantity": obj(
            {"code": {"$ref": "#/$defs/doc_name"}, "quantity": {"$ref": "#/$defs/decimal"}}
        ),
        "stock_entry_row": obj(
            {
                "row": {"type": "integer", "minimum": 1},
                "item_code": {"$ref": "#/$defs/doc_name"},
                "quantity": {"$ref": "#/$defs/decimal"},
                "stock_uom": nullable({"$ref": "#/$defs/doc_name"}),
                "role": {"enum": ["finished", "material", "secondary"]},
                "source": nullable({"$ref": "#/$defs/stock_location"}),
                "target": nullable({"$ref": "#/$defs/stock_location"}),
                "lots": nullable(
                    {
                        "type": "array",
                        "minItems": 1,
                        "items": {"$ref": "#/$defs/lot_quantity"},
                    }
                ),
            }
        ),
        "stock_entry": stock_entry(),
        "wip_stock_item": obj(
            {
                "item_code": {"$ref": "#/$defs/doc_name"},
                "stock_uom": nullable({"$ref": "#/$defs/doc_name"}),
                "quantity": {"$ref": "#/$defs/signed_decimal"},
                "lots": nullable(
                    {
                        "type": "array",
                        "items": obj(
                            {
                                "code": {"$ref": "#/$defs/doc_name"},
                                "quantity": {"$ref": "#/$defs/signed_decimal"},
                            }
                        ),
                        "description": "Null for an item without batches; otherwise its lots "
                        "with a non-zero balance.",
                    }
                ),
            }
        ),
        "material_row": material_row(),
        "transfer_material_to_wip_payload": material_payload(
            {"source_location": {"$ref": "#/$defs/doc_name"}}
        ),
        "return_material_from_wip_payload": material_payload(
            {
                "mode": {"enum": ["expired_to_quarantine", "order_return"]},
                "target_location": {"$ref": "#/$defs/doc_name"},
            }
        ),
        "record_material_consumption_payload": material_payload({}),
        "transfer_material_to_wip_result": obj(
            {
                "stock_entry": {"$ref": "#/$defs/doc_name"},
                "posted_at": {"$ref": "#/$defs/erp_timestamp"},
                "source_warehouse": {"$ref": "#/$defs/doc_name"},
                "target_warehouse": {"$ref": "#/$defs/doc_name"},
            }
        ),
        "return_material_from_wip_result": obj(
            {
                "stock_entry": {"$ref": "#/$defs/doc_name"},
                "posted_at": {"$ref": "#/$defs/erp_timestamp"},
                "mode": {"enum": ["expired_to_quarantine", "order_return"]},
                "source_warehouse": {"$ref": "#/$defs/doc_name"},
                "target_warehouse": {"$ref": "#/$defs/doc_name"},
            }
        ),
        "record_material_consumption_result": obj(
            {
                "stock_entry": {"$ref": "#/$defs/doc_name"},
                "posted_at": {"$ref": "#/$defs/erp_timestamp"},
                "source_warehouse": {"$ref": "#/$defs/doc_name"},
            }
        ),
    }
)


def output_payload_v2():
    """Version 1's members with the measured-rows material policy (ADR-0012 M3)."""
    v1 = DEFS["record_production_output_payload"]["properties"]
    payload = obj(
        {
            **v1,
            "material_policy": {"enum": ["as_configured_in_erp", "explicit_rows"]},
            "required_items_version": nullable({"$ref": "#/$defs/required_items_version"}),
            "measured_items": {
                "type": "array",
                "maxItems": MAX_MATERIAL_ROWS,
                "uniqueItems": True,
                "items": {"$ref": "#/$defs/doc_name"},
                "description": "The components the site's policy measures for this order; the "
                "companion writes every other included component at the BOM share.",
            },
            "consumption": material_rows(0)
            | {
                "description": "Measured consumption from the order's WIP warehouse, at most "
                "50 rows, each of a measured component; an item and lot appear once."
            },
        }
    )
    payload["allOf"] = [
        {
            "if": {
                "properties": {"material_policy": {"const": "as_configured_in_erp"}},
                "required": ["material_policy"],
            },
            "then": {
                "properties": {
                    "required_items_version": NULL,
                    "measured_items": {"maxItems": 0},
                    "consumption": {"maxItems": 0},
                }
            },
            "else": {"properties": {"required_items_version": {"not": NULL}}},
        }
    ]
    return payload


DEFS["record_production_output_payload_v2"] = output_payload_v2()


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


FINAL_OR_FENCED = ("committed", "rejected", "fenced")
NO_REFS = {"type": "array", "maxItems": 0}


def present(schema):
    return schema


def absent(_schema):
    return NULL


def receipt_binding(status, command_type, then, payload_schema=None):
    properties = {"status": {"const": status}, "command_type": {"const": command_type}}
    required = ["status", "command_type"]
    if payload_schema:
        properties["payload_schema"] = {"const": payload_schema}
        required.append("payload_schema")
    return {"if": {"properties": properties, "required": required}, "then": {"properties": then}}


def receipt_bindings():
    """Each known command type's typed result and refusal codes (both output versions share
    the result)."""
    rules = [
        receipt_binding(
            "committed",
            OUTPUT_COMMAND_TYPE,
            {"result": {"$ref": "#/$defs/record_production_output_result"}},
        ),
        receipt_binding(
            "rejected",
            OUTPUT_COMMAND_TYPE,
            {"rejection_code": {"enum": OUTPUT_REJECTION_CODES}},
            OUTPUT_PAYLOAD_SCHEMA,
        ),
        receipt_binding(
            "rejected",
            OUTPUT_COMMAND_TYPE,
            {"rejection_code": {"enum": OUTPUT_V2_REJECTION_CODES}},
            OUTPUT_PAYLOAD_SCHEMA_V2,
        ),
    ]
    for command_type, (_, _, result) in MATERIAL_TYPES.items():
        rules.append(
            receipt_binding("committed", command_type, {"result": {"$ref": "#/$defs/" + result}})
        )
        rules.append(
            receipt_binding(
                "rejected",
                command_type,
                {"rejection_code": {"enum": MATERIAL_REJECTION_CODES[command_type]}},
            )
        )
    return rules


DEFS["command_receipt"] = {
    "description": "Durable receipt of one command key. committed and rejected are final. "
    "A fenced receipt that no request applied carries no command members.",
    "allOf": receipt_bindings(),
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
                "production_output_schema": {"const": "neuradix.erpnext.production_output.v1"},
                "stock_entry_page_schema": {
                    "const": "neuradix.erpnext.stock_entry_page.v1",
                    "description": "The order's Stock Entries (ADR-0012 M11); Operator only.",
                },
                "wip_stock_page_schema": {
                    "const": "neuradix.erpnext.wip_stock_page.v1",
                    "description": "Stock of one WIP warehouse by item and lot; Operator only.",
                },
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
                    "posting_access": {
                        "type": "boolean",
                        "description": "The principal holds the Poster role (EN-03): it may "
                        "submit neuradix.erpnext.record_production_output and the material command "
                        "types (ADR-0012) where they are listed.",
                    },
                }
            )
        ),
        "erp_settings": obj(
            {
                "overproduction_allowance_percentage": nullable(
                    {
                        "$ref": "#/$defs/decimal",
                        "description": "Manufacturing Settings overproduction_percentage_for_"
                        "work_order (empty is 0), truncated toward zero to 9 fraction digits so "
                        "it is never more permissive than the ERP's value. Null when the stored "
                        "value cannot be expressed (negative, 10^12 or more, or not a number): "
                        "make no advisory check from it; the ERP's check at posting decides.",
                    }
                ),
                "quantity_precision": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 9,
                    "description": "Fewest fraction digits kept by the Stock Entry quantities an "
                    "output posting writes (ADR-0010 O1).",
                },
                "backflush_basis": {
                    "$ref": "#/$defs/backflush_basis",
                    "description": "The site default; a BOM can override it (see the order "
                    "detail's backflush_basis).",
                },
                "order_created_batches": {
                    "type": "boolean",
                    "description": "make_serial_no_batch_from_work_order (ADR-0010 O4 route 2).",
                },
                "extra_transfer_percentage": nullable(
                    {
                        "$ref": "#/$defs/decimal",
                        "description": "Manufacturing Settings transfer_extra_materials_"
                        "percentage (empty is 0), reported as the allowance is: truncated, or "
                        "null when it cannot be expressed (ADR-0012 M5).",
                    }
                ),
                "per_bom_component_check": {
                    "type": "boolean",
                    "description": "validate_components_quantities_per_bom; the measured-rows "
                    "policy needs it off (ADR-0012 M3).",
                },
                "continuous_consumption": {
                    "type": "boolean",
                    "description": "material_consumption (ADR-0012 E7).",
                },
                "cost_from_consumption_entries": {
                    "type": "boolean",
                    "description": "get_rm_cost_from_consumption_entry; the measured-rows policy "
                    "needs it off while continuous_consumption is on (ADR-0012 M3).",
                },
            }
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


def request_bindings():
    """Each known command type admits only its payload schemas, and each payload schema its
    command type and payload definition."""
    payloads = {
        OUTPUT_COMMAND_TYPE: [
            (OUTPUT_PAYLOAD_SCHEMA, "record_production_output_payload"),
            (OUTPUT_PAYLOAD_SCHEMA_V2, "record_production_output_payload_v2"),
        ],
        **{
            command_type: [(schema, payload)]
            for command_type, (schema, payload, _) in MATERIAL_TYPES.items()
        },
    }
    rules = []
    for command_type, versions in payloads.items():
        schemas = [schema for schema, _ in versions]
        rules.append(
            {
                "if": {
                    "properties": {"command_type": {"const": command_type}},
                    "required": ["command_type"],
                },
                "then": {
                    "properties": {
                        "payload_schema": {"const": schemas[0]}
                        if len(schemas) == 1
                        else {"enum": schemas}
                    }
                },
            }
        )
        for schema, payload in versions:
            rules.append(
                {
                    "if": {
                        "properties": {"payload_schema": {"const": schema}},
                        "required": ["payload_schema"],
                    },
                    "then": {
                        "properties": {
                            "command_type": {"const": command_type},
                            "payload": {"$ref": "#/$defs/" + payload},
                        }
                    },
                }
            )
    return rules


def production_output():
    """The output's Stock Entry as it stands now; deleted keeps only the receipt's reference."""
    output = obj(
        {
            "stock_entry": {"$ref": "#/$defs/doc_name"},
            "state": {"enum": ["submitted", "cancelled", "deleted"]},
            "version": nullable({"$ref": "#/$defs/version"}),
            "posted_at": nullable({"$ref": "#/$defs/erp_timestamp"}),
            "work_order": nullable({"$ref": "#/$defs/doc_name"}),
            "amended_by": nullable({"$ref": "#/$defs/doc_name"}),
            "finished_quantity": nullable({"$ref": "#/$defs/decimal"}),
            "process_loss_quantity": nullable({"$ref": "#/$defs/decimal"}),
            "rows": {"type": "array", "items": {"$ref": "#/$defs/production_output_row"}},
            "batch": nullable(
                obj(
                    {
                        "batch_id": {"$ref": "#/$defs/doc_name"},
                        "item_code": {"$ref": "#/$defs/doc_name"},
                        "manufacturing_date": nullable({"$ref": "#/$defs/erp_date"}),
                        "expiry_date": nullable({"$ref": "#/$defs/erp_date"}),
                        "reference_doctype": nullable({"$ref": "#/$defs/doc_name"}),
                        "reference_name": nullable({"$ref": "#/$defs/doc_name"}),
                    }
                )
            ),
        }
    )
    present_members = ("version", "posted_at", "work_order", "finished_quantity")
    output["allOf"] = [
        {
            "if": {"properties": {"state": {"const": "deleted"}}, "required": ["state"]},
            "then": {
                "properties": {
                    **{member: NULL for member in (*present_members, "process_loss_quantity")},
                    "amended_by": NULL,
                    "rows": {"maxItems": 0},
                    "batch": NULL,
                }
            },
            "else": {
                "properties": {
                    member: {"not": NULL} for member in (*present_members, "process_loss_quantity")
                }
            },
        }
    ]
    return output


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
            {"allOf": request_bindings()},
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
        "neuradix.erpnext.production_output.v1": document(
            "neuradix.erpnext.production_output.v1",
            "Companion production output state",
            command_answer(
                "neuradix.erpnext.production_output.v1", {"output": production_output()}
            ),
            "Current ERP state of the Stock Entry that a committed "
            "neuradix.erpnext.record_production_output receipt references (EN-03, for "
            "reconciliation). Returned inside Frappe's `message` wrapper.",
        ),
        "neuradix.erpnext.stock_entry_page.v1": document(
            "neuradix.erpnext.stock_entry_page.v1",
            "Scoped ERPNext Stock Entries of one Work Order",
            {
                **page("neuradix.erpnext.stock_entry_page.v1", "#/$defs/stock_entry"),
                "work_order": {"$ref": "#/$defs/doc_name"},
            },
            "Submitted and cancelled Stock Entries that name one Work Order of the site, ordered "
            "by (modified, name), with their rows (ADR-0012 M11). Warehouses outside the site are "
            "withheld; no price or valuation. Operator principals only. Returned inside Frappe's "
            "`message` wrapper.",
        ),
        "neuradix.erpnext.wip_stock_page.v1": document(
            "neuradix.erpnext.wip_stock_page.v1",
            "Scoped ERPNext WIP stock",
            {
                **page("neuradix.erpnext.wip_stock_page.v1", "#/$defs/wip_stock_item"),
                "warehouse": {"$ref": "#/$defs/doc_name"},
            },
            "The ERP's stock in one WIP warehouse of the site, by item and lot, ordered by item "
            "code; items with a zero balance are left out (ADR-0012 M6, M12). Operator principals "
            "only. Returned inside Frappe's `message` wrapper.",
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
