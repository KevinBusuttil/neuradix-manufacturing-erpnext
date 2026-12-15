"""Capability description shared by the endpoint and dependency-free tests."""

from neuradix_manufacturing_erpnext.integration.constants import (
    COMMAND_HASH_ALGORITHM,
    COMMAND_KEY_SCOPE,
    CONTRACT_VERSION,
    PAGE_SIZE_DEFAULT,
    PAGE_SIZE_MAX,
    RECOMMENDED_OVERLAP_SECONDS,
    SCHEMA_CAPABILITIES,
    SCHEMA_COMMAND_OUTCOME,
    SCHEMA_COMMAND_REQUEST,
    SCHEMA_COMMAND_RESULT,
    SCHEMA_FENCE_RESULT,
    SCHEMA_PRODUCTION_OUTPUT,
    SCHEMA_STOCK_ENTRY_PAGE,
    SCHEMA_WIP_STOCK_PAGE,
    SCHEMA_WORK_ORDER_DELETION_PAGE,
    SCHEMA_WORK_ORDER_DETAIL,
    SCHEMA_WORK_ORDER_PAGE,
)


def describe_capabilities(
    principal=None, instance="", erp_time_zone="", command_types=(), erp_settings=None
):
    """Scoped Work Order reads and command outcome discovery. Every posting operation is off.

    ``command_types`` lists the executable ``{command_type, payload_schema}`` pairs; production
    sites have none until EN-03. ``erp_settings`` are the site settings output and material
    recording depend on (``integration.erp_settings.describe``).
    """
    return {
        "schema": SCHEMA_CAPABILITIES,
        "contract_version": CONTRACT_VERSION,
        "maturity": "development",
        "target_erpnext_major": 16,
        "operations": {
            "read_work_orders": True,
            "post_stock": False,
            "post_production": False,
            "maintenance_sync": False,
            "discover_command_outcome": True,
        },
        "read_contracts": {
            "work_order_page": SCHEMA_WORK_ORDER_PAGE,
            "work_order_detail": SCHEMA_WORK_ORDER_DETAIL,
            "work_order_deletion_page": SCHEMA_WORK_ORDER_DELETION_PAGE,
        },
        "commands": {
            "request_schema": SCHEMA_COMMAND_REQUEST,
            "result_schema": SCHEMA_COMMAND_RESULT,
            "outcome_schema": SCHEMA_COMMAND_OUTCOME,
            "fence_schema": SCHEMA_FENCE_RESULT,
            "production_output_schema": SCHEMA_PRODUCTION_OUTPUT,
            # Material reads (ADR-0012), like the posted-output read: Operator principals only.
            "stock_entry_page_schema": SCHEMA_STOCK_ENTRY_PAGE,
            "wip_stock_page_schema": SCHEMA_WIP_STOCK_PAGE,
            "key_scope": COMMAND_KEY_SCOPE,
            "hash": COMMAND_HASH_ALGORITHM,
            "command_types": sorted(
                ({**item} for item in command_types),
                key=lambda item: (item["command_type"], item["payload_schema"]),
            ),
        },
        "limits": {"page_size_default": PAGE_SIZE_DEFAULT, "page_size_max": PAGE_SIZE_MAX},
        "sync": {
            "order": ["modified", "name"],
            "lifecycles": ["submitted", "cancelled"],
            "recommended_overlap_seconds": RECOMMENDED_OVERLAP_SECONDS,
            "full_reconciliation_required": True,
        },
        "principal": principal,
        "erp_settings": erp_settings,
        "source": {"system": "erpnext", "instance": instance, "erp_time_zone": erp_time_zone},
    }
