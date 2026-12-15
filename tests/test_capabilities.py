"""Fast capability checks. They do not replace the real Frappe site tests."""

import unittest

from neuradix_manufacturing_erpnext.capabilities import describe_capabilities

POSTING_OPERATIONS = ("post_stock", "post_production", "maintenance_sync")


class CapabilityTests(unittest.TestCase):
    def test_reads_and_outcome_discovery_only(self):
        result = describe_capabilities()
        self.assertEqual(result["maturity"], "development")
        self.assertEqual(result["contract_version"], "0.7.0-draft")
        self.assertTrue(result["operations"]["read_work_orders"])
        self.assertTrue(result["operations"]["discover_command_outcome"])
        self.assertEqual(
            set(result["operations"]),
            {"read_work_orders", "discover_command_outcome", *POSTING_OPERATIONS},
        )
        self.assertFalse(any(result["operations"][name] for name in POSTING_OPERATIONS))

    def test_command_contract_and_no_production_command_types(self):
        commands = describe_capabilities()["commands"]
        self.assertEqual(
            commands,
            {
                "request_schema": "neuradix.erpnext.command_request.v1",
                "result_schema": "neuradix.erpnext.command_result.v1",
                "outcome_schema": "neuradix.erpnext.command_outcome.v1",
                "fence_schema": "neuradix.erpnext.fence_result.v1",
                "production_output_schema": "neuradix.erpnext.production_output.v1",
                "stock_entry_page_schema": "neuradix.erpnext.stock_entry_page.v1",
                "wip_stock_page_schema": "neuradix.erpnext.wip_stock_page.v1",
                "key_scope": "erp_instance",
                "hash": "sha256-canonical-v1",
                "command_types": [],
            },
        )

    def test_command_types_are_sorted_copies(self):
        given = [
            {"command_type": "neuradix.z.op", "payload_schema": "neuradix.z.op.v1"},
            {"command_type": "neuradix.a.op", "payload_schema": "neuradix.a.op.v2"},
            {"command_type": "neuradix.a.op", "payload_schema": "neuradix.a.op.v1"},
        ]
        listed = describe_capabilities(command_types=given)["commands"]["command_types"]
        self.assertEqual(
            [(item["command_type"], item["payload_schema"]) for item in listed],
            [
                ("neuradix.a.op", "neuradix.a.op.v1"),
                ("neuradix.a.op", "neuradix.a.op.v2"),
                ("neuradix.z.op", "neuradix.z.op.v1"),
            ],
        )
        listed[0]["command_type"] = "changed"
        self.assertEqual(given[2]["command_type"], "neuradix.a.op")

    def test_result_is_not_shared_mutable_state(self):
        result = describe_capabilities()
        result["operations"]["post_stock"] = True
        result["sync"]["order"].append("creation")
        result["commands"]["command_types"].append({"command_type": "x"})
        fresh = describe_capabilities()
        self.assertFalse(fresh["operations"]["post_stock"])
        self.assertEqual(fresh["sync"]["order"], ["modified", "name"])
        self.assertEqual(fresh["commands"]["command_types"], [])

    def test_erp_settings_are_passed_through(self):
        settings = {
            "overproduction_allowance_percentage": "10",
            "quantity_precision": 3,
            "backflush_basis": "bom",
            "order_created_batches": False,
        }
        self.assertEqual(describe_capabilities(erp_settings=settings)["erp_settings"], settings)

    def test_full_reconciliation_is_always_declared(self):
        sync = describe_capabilities()["sync"]
        self.assertTrue(sync["full_reconciliation_required"])
        self.assertGreaterEqual(sync["recommended_overlap_seconds"], 3600)


if __name__ == "__main__":
    unittest.main()
