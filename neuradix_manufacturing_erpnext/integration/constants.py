"""Contract identifiers and fixed limits shared by the endpoints and dependency-free tests."""

CONTRACT_VERSION = "0.7.0-draft"

INTEGRATION_ROLE = "Neuradix Integration Reader"
# Optional second role of a principal: submit, fence and look up command receipts (EN-02).
# It grants no DocType permission and never makes a user a principal on its own.
OPERATOR_ROLE = "Neuradix Integration Operator"
# Optional third role (EN-03): post output. Held only together with the Reader and Operator roles;
# its DocType rights are exactly those a Manufacture posting needs (setup.install).
POSTER_ROLE = "Neuradix Integration Poster"
INTEGRATION_ROLES = frozenset({INTEGRATION_ROLE, OPERATOR_ROLE, POSTER_ROLE})
# Roles Frappe assigns implicitly to a Website User. A principal may hold these plus the
# integration roles, nothing else; "Desk User" (added for System Users) is deliberately excluded.
IMPLICIT_ROLES = frozenset({"All", "Guest"})
BOOTSTRAP_ROLE = "System Manager"

SITE_DOCTYPE = "Neuradix Manufacturing Site"
PRINCIPAL_DOCTYPE = "Neuradix Integration Principal"
PRINCIPAL_SITE_DOCTYPE = "Neuradix Integration Principal Site"
RECEIPT_DOCTYPE = "Neuradix Command Receipt"
# One row per Production Plan (or order without one): the companion's own posting lock (EN-03).
POSTING_LOCK_DOCTYPE = "Neuradix Posting Lock"

SCHEMA_CAPABILITIES = "neuradix.erpnext.capabilities.v1"
SCHEMA_WORK_ORDER_PAGE = "neuradix.erpnext.work_order_page.v1"
SCHEMA_WORK_ORDER_DETAIL = "neuradix.erpnext.work_order_detail.v1"
SCHEMA_WORK_ORDER_DELETION_PAGE = "neuradix.erpnext.work_order_deletion_page.v1"
SCHEMA_COMMAND_REQUEST = "neuradix.erpnext.command_request.v1"
SCHEMA_COMMAND_RESULT = "neuradix.erpnext.command_result.v1"
SCHEMA_COMMAND_OUTCOME = "neuradix.erpnext.command_outcome.v1"
SCHEMA_FENCE_RESULT = "neuradix.erpnext.fence_result.v1"
SCHEMA_PRODUCTION_OUTPUT = "neuradix.erpnext.production_output.v1"
# Material reads (ADR-0012 M11, M12; contract 0.7.0-draft): Operator principals only.
SCHEMA_STOCK_ENTRY_PAGE = "neuradix.erpnext.stock_entry_page.v1"
SCHEMA_WIP_STOCK_PAGE = "neuradix.erpnext.wip_stock_page.v1"

# EN-03: record finished output against a released Work Order (ADR-0010). The command type is
# part of the contract from 0.5.0-draft and executable from 0.6.0-draft, on test configurations
# only (OUTPUT_POSTING_CONFIG).
OUTPUT_COMMAND_TYPE = "neuradix.erpnext.record_production_output"
OUTPUT_PAYLOAD_SCHEMA = "neuradix.erpnext.record_production_output.v1"
# Stable rejection codes of the output command (ADR-0010 O1-O9, S1-S7).
OUTPUT_REJECTION_CODES = (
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
)
# The output command's second payload version (ADR-0012 M3, contract 0.7.0-draft): the
# measured-rows material policy. Executable from increment 2 on test configurations only, where
# both OUTPUT_POSTING_CONFIG and MATERIAL_POSTING_CONFIG hold. Version 1 stays as it is.
OUTPUT_PAYLOAD_SCHEMA_V2 = "neuradix.erpnext.record_production_output.v2"
OUTPUT_V2_REJECTION_CODES = tuple(
    sorted(
        (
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
        )
    )
)
# Material command types (ADR-0012 M5, M7, M4; contract 0.7.0-draft). Executable from increment 2
# on test configurations only (MATERIAL_POSTING_CONFIG).
TRANSFER_COMMAND_TYPE = "neuradix.erpnext.transfer_material_to_wip"
RETURN_COMMAND_TYPE = "neuradix.erpnext.return_material_from_wip"
CONSUMPTION_COMMAND_TYPE = "neuradix.erpnext.record_material_consumption"
MATERIAL_COMMAND_TYPES = (CONSUMPTION_COMMAND_TYPE, RETURN_COMMAND_TYPE, TRANSFER_COMMAND_TYPE)
MATERIAL_PAYLOAD_SCHEMAS = {
    command_type: command_type + ".v1" for command_type in MATERIAL_COMMAND_TYPES
}
_ORDER_CODES = (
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
)
_ROW_CODES = (
    "component_not_required",
    "duplicate_row",
    "lot_not_found",
    "lot_policy_mismatch",
)
MATERIAL_REJECTION_CODES = {
    TRANSFER_COMMAND_TYPE: tuple(
        sorted(
            (
                *_ORDER_CODES,
                *_ROW_CODES,
                "insufficient_material",
                "location_mismatch",
                "lot_expired",
                "order_closed",
                "transfer_above_requirement",
            )
        )
    ),
    RETURN_COMMAND_TYPE: tuple(
        sorted(
            (
                *_ORDER_CODES,
                *_ROW_CODES,
                "location_mismatch",
                "lot_expired",
                "lot_not_expired",
                "lot_short_in_wip",
                "order_not_completed",
            )
        )
    ),
    CONSUMPTION_COMMAND_TYPE: tuple(
        sorted((*_ORDER_CODES, *_ROW_CODES, "lot_expired", "lot_short_in_wip", "order_closed"))
    ),
}
RETURN_MODES = ("expired_to_quarantine", "order_return")
# Rows of one material command, and measured components and consumption rows of one output
# intent (ADR-0012 M3). The 16 KiB payload bound counts UTF-8 bytes: 50 rows fit with ASCII names of
# about 40 characters, not at the 140-character limit nor with 40 characters of a 3-byte script.
MAX_MATERIAL_ROWS = 50
# The start of the remarks line of the Stock Entry each command type posts, before its key. The
# stock-entry read uses it only to find a candidate receipt, never as proof.
REMARKS_PREFIXES = {
    OUTPUT_COMMAND_TYPE: "Neuradix Manufacturing output intent",
    TRANSFER_COMMAND_TYPE: "Neuradix Manufacturing material transfer",
    RETURN_COMMAND_TYPE: "Neuradix Manufacturing material return",
    CONSUMPTION_COMMAND_TYPE: "Neuradix Manufacturing material consumption",
}
# Work Order fingerprint (ADR-0010 O6): form identifier, the prefix of every fingerprint.
FINGERPRINT_FORM = "wo1"
# Required-items version (ADR-0012 M12): form identifier, the prefix of every version.
REQUIRED_ITEMS_FORM = "ri1"

# Command receipts (EN-02). One receipt per command key per ERP instance (Frappe site).
COMMAND_KEY_SCOPE = "erp_instance"
COMMAND_HASH_ALGORITHM = "sha256-canonical-v1"
# Seconds a submission waits for another transaction holding the same key (then CommandKeyBusy),
# and a fence (then in_progress).
SUBMIT_KEY_WAIT_SECONDS = 5
FENCE_KEY_WAIT_SECONDS = 2
MAX_GENERATION = 2**53 - 1
MAX_PAYLOAD_BYTES = 16 * 1024
MAX_RESULT_BYTES = 4 * 1024
MAX_NATIVE_REFS = 64
# Stored receipt states. ``applying`` exists only inside the transaction that records a new key.
RECEIPT_APPLYING = "applying"
RECEIPT_COMMITTED = "committed"
RECEIPT_REJECTED = "rejected"
RECEIPT_FENCED = "fenced"
RECEIPT_FINAL = (RECEIPT_COMMITTED, RECEIPT_REJECTED)
# Answer-only states: no receipt is visible (lookup) or the key was held too long (fence).
OUTCOME_NOT_FOUND = "not_found"
FENCE_IN_PROGRESS = "in_progress"
# Site configuration keys that must both be truthy before the synthetic test operation exists.
SYNTHETIC_COMMANDS_CONFIG = ("allow_tests", "neuradix_enable_synthetic_commands")
# Site configuration keys that must both be truthy before the output posting operation exists
# (EN-03 increment 2: test configurations only; production posting waits for Kevin's go-ahead and
# the capability gate, and ``operations.post_production`` stays false).
OUTPUT_POSTING_CONFIG = ("allow_tests", "neuradix_enable_output_posting")
# The same for the material operations (ADR-0012 increment 2: test configurations only). Output
# payload version 2 needs this and OUTPUT_POSTING_CONFIG.
MATERIAL_POSTING_CONFIG = ("allow_tests", "neuradix_enable_material_posting")

PAGE_SIZE_DEFAULT = 50
PAGE_SIZE_MAX = 200

# Re-read window for incremental passes. It covers long-running ERP transactions that commit an
# older `modified` value late, and the repeated local hour when the ERP time zone leaves DST,
# because Frappe stores naive wall-clock timestamps.
RECOMMENDED_OVERLAP_SECONDS = 3900

# Submitted (docstatus 1) and cancelled (docstatus 2) orders only. Drafts are not released
# production intent and are never exposed to an integration principal.
EXPOSED_DOCSTATUS = (1, 2)

NOT_PERMITTED_MESSAGE = "Not permitted for Neuradix integration reads"
NOT_FOUND_MESSAGE = "Work Order not found in the authorized Manufacturing site"
