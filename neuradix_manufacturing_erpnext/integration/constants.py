"""Contract identifiers and fixed limits shared by the endpoints and dependency-free tests."""

CONTRACT_VERSION = "0.6.0-draft"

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
# Work Order fingerprint (ADR-0010 O6): form identifier, the prefix of every fingerprint.
FINGERPRINT_FORM = "wo1"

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
