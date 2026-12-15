"""Real-site, in-process EN-02 checks: Operator identity, receipt immutability, the operation
registry's configuration gate, discarding a rejected effect's queued work, and installation.

Transactional behaviour (commit, rollback, concurrency, fencing) needs separate connections and
is tested over real HTTP in test_commands_http.py.
"""

import uuid
from unittest.mock import patch

import frappe

from neuradix_manufacturing_erpnext.api import v1
from neuradix_manufacturing_erpnext.integration import commands, identity, operations
from neuradix_manufacturing_erpnext.integration.command_errors import UnsupportedCommandType
from neuradix_manufacturing_erpnext.integration.constants import (
    CONTRACT_VERSION,
    INTEGRATION_ROLE,
    OPERATOR_ROLE,
    POSTER_ROLE,
    PRINCIPAL_DOCTYPE,
    RECEIPT_DOCTYPE,
    SCHEMA_CAPABILITIES,
)
from neuradix_manufacturing_erpnext.integration.routes import METHOD_MODULE
from neuradix_manufacturing_erpnext.setup.install import (
    ensure_integration_access,
    remove_integration_access,
)
from neuradix_manufacturing_erpnext.tests import fixtures as fx
from neuradix_manufacturing_erpnext.tests import synthetic_operation as synthetic
from neuradix_manufacturing_erpnext.tests.base import RealSiteTestCase

SYNTHETIC = {"command_type": synthetic.COMMAND_TYPE, "payload_schema": synthetic.PAYLOAD_SCHEMA}
# The output and material types' own flags are off here; test_output_posting and
# test_material_posting cover their listings.
FLAGS_ON = {
    "allow_tests": 1,
    "neuradix_enable_synthetic_commands": 1,
    "neuradix_enable_output_posting": 0,
    "neuradix_enable_material_posting": 0,
}


def new_key():
    return str(uuid.uuid4())


class TestOperatorIdentity(RealSiteTestCase):
    COMMAND_CALLS = (
        (v1.submit_command, {"command": {}}),
        (v1.command_outcome, {"site": fx.SITE_A1, "key": "0190a6f2-7c1e-7b3a-9f00-1d2e3f405162"}),
        (
            v1.fence_command,
            {
                "site": fx.SITE_A1,
                "key": "0190a6f2-7c1e-7b3a-9f00-1d2e3f405162",
                "through_generation": 1,
            },
        ),
    )

    def test_command_methods_refuse_everyone_but_operator_principals(self):
        users = (
            "Guest",
            "Administrator",
            fx.USER_A1,  # Reader-only principal
            fx.USER_PLAIN,
            fx.USER_MFG,
            fx.USER_OP_ONLY,
            fx.USER_OP_DISABLED,
            fx.USER_OP_DISABLED_USER,
            fx.USER_OP_EXTRA,
        )
        for user in users:
            for method, kwargs in self.COMMAND_CALLS:
                with self.subTest(user=user, method=method.__name__):
                    self.assert_denied(user, method, **kwargs)

    def test_operator_role_alone_is_not_a_principal(self):
        self.assertTrue(identity.holds_integration_role(fx.USER_OP_ONLY))
        self.assertTrue(identity.holds_operator_role(fx.USER_OP_ONLY))
        with self.assertRaises(frappe.PermissionError):
            identity.resolve_principal(fx.USER_OP_ONLY)
        self.assert_denied(fx.USER_OP_ONLY, v1.capabilities)
        self.assert_denied(fx.USER_OP_ONLY, v1.work_orders, site=fx.SITE_A1)
        with self.set_user(fx.USER_OP_ONLY):
            self.assertFalse(frappe.has_permission("Work Order", "read"))

    def test_operator_principal_keeps_reads_and_reports_command_access(self):
        operator = self.call_as(fx.USER_OP_A1, v1.capabilities)
        reader = self.call_as(fx.USER_A1, v1.capabilities)
        self.assert_contract(operator, SCHEMA_CAPABILITIES)
        self.assert_contract(reader, SCHEMA_CAPABILITIES)
        self.assertTrue(operator["principal"]["command_access"])
        self.assertFalse(reader["principal"]["command_access"])
        self.assertTrue(operator["operations"]["discover_command_outcome"])
        self.assertEqual([site["site_id"] for site in operator["principal"]["sites"]], [fx.SITE_A1])
        self.call_as(fx.USER_OP_A1, v1.work_orders, site=fx.SITE_A1)
        self.assertIsNone(self.call_as("Administrator", v1.capabilities)["principal"])

    def test_principal_validation_accepts_reader_and_operator_only(self):
        fx.ensure_user(fx.USER_NO_RECORD, [INTEGRATION_ROLE, OPERATOR_ROLE])
        doc = frappe.new_doc(PRINCIPAL_DOCTYPE)
        doc.user = fx.USER_NO_RECORD
        doc.set("sites", [{"site": fx.SITE_A1}])
        doc.insert()
        doc = frappe.new_doc(PRINCIPAL_DOCTYPE)
        doc.user = fx.USER_OP_ONLY
        doc.set("sites", [{"site": fx.SITE_A1}])
        with self.assertRaises(frappe.ValidationError) as rejected:
            doc.insert()
        self.assertIn("must hold the", str(rejected.exception))


class TestReceiptRecord(RealSiteTestCase):
    def make_receipt(self, status="fenced", **values):
        receipt = frappe.new_doc(RECEIPT_DOCTYPE)
        receipt.update(
            {
                "site_id": fx.SITE_A1,
                "company": fx.ALPHA.name,
                "erp_instance": frappe.local.site,
                "first_principal": fx.USER_OP_A1,
                "status": status,
                "applied_generation": 0,
                "fenced_through": 3,
                **values,
            }
        )
        receipt.name = new_key()
        receipt.flags.neuradix_command_write = True
        return receipt

    def command_values(self, generation=1):
        return {
            "command_type": synthetic.COMMAND_TYPE,
            "payload_schema": synthetic.PAYLOAD_SCHEMA,
            "payload_hash": "sha256:" + "a" * 64,
            "canonical_request": "{}",
            "origin_command_id": new_key(),
            "origin_receipt_id": new_key(),
            "origin_correlation_id": new_key(),
            "origin_submitted_by": new_key(),
            "applied_generation": generation,
        }

    def test_writes_outside_the_command_api_are_refused(self):
        receipt = self.make_receipt()
        receipt.flags.neuradix_command_write = False
        with self.assertRaises(frappe.ValidationError):
            receipt.insert(ignore_permissions=True)
        stored = self.make_receipt().insert(ignore_permissions=True)
        loaded = frappe.get_doc(RECEIPT_DOCTYPE, stored.name)
        loaded.fenced_through = 9
        with self.assertRaises(frappe.ValidationError):
            loaded.save(ignore_permissions=True)

    def test_new_receipts_start_applying_or_fenced(self):
        receipt = self.make_receipt(
            "committed", fenced_through=0, result="{}", native_refs="[]", **self.command_values()
        )
        with self.assertRaises(frappe.ValidationError):
            receipt.insert(ignore_permissions=True)
        empty_fence = self.make_receipt(fenced_through=0)
        with self.assertRaises(frappe.ValidationError):
            empty_fence.insert(ignore_permissions=True)

    def test_final_receipts_cannot_change_and_fences_never_lower(self):
        fenced = self.make_receipt().insert(ignore_permissions=True)
        lowered = frappe.get_doc(RECEIPT_DOCTYPE, fenced.name)
        lowered.fenced_through = 2
        lowered.flags.neuradix_command_write = True
        with self.assertRaises(frappe.ValidationError):
            lowered.save(ignore_permissions=True)
        stale = frappe.get_doc(RECEIPT_DOCTYPE, fenced.name)
        stale.update({"status": "committed", "result": "{}", "native_refs": "[]"})
        stale.update(self.command_values(generation=3))
        stale.flags.neuradix_command_write = True
        with self.assertRaises(frappe.ValidationError, msg="generation 3 is not above the fence"):
            stale.save(ignore_permissions=True)

        applying = self.make_receipt("applying", fenced_through=0, **self.command_values()).insert(
            ignore_permissions=True
        )
        applying.update({"status": "committed", "result": '{"a":1}', "native_refs": "[]"})
        applying.flags.neuradix_command_write = True
        applying.save(ignore_permissions=True)
        committed = frappe.get_doc(RECEIPT_DOCTYPE, applying.name)
        changes = {
            "result": '{"a":2}',
            "status": "rejected",
            "site_id": fx.SITE_A2,
            "payload_hash": "sha256:" + "b" * 64,
        }
        for fieldname, value in changes.items():
            with self.subTest(field=fieldname):
                edited = frappe.get_doc(RECEIPT_DOCTYPE, committed.name)
                edited.set(fieldname, value)
                edited.flags.neuradix_command_write = True
                with self.assertRaises(frappe.ValidationError):
                    edited.save(ignore_permissions=True)

    def test_receipts_cannot_be_deleted_or_renamed(self):
        receipt = self.make_receipt().insert(ignore_permissions=True)
        with self.assertRaises(frappe.ValidationError):
            frappe.delete_doc(RECEIPT_DOCTYPE, receipt.name, ignore_permissions=True)
        self.assertTrue(frappe.db.exists(RECEIPT_DOCTYPE, receipt.name))
        with self.assertRaises(frappe.ValidationError):
            frappe.rename_doc(RECEIPT_DOCTYPE, receipt.name, new_key(), force=True)

    def test_only_system_manager_may_read_receipts(self):
        perms = frappe.get_all(
            "DocPerm", filters={"parent": RECEIPT_DOCTYPE}, fields=["role", "read", "write"]
        )
        self.assertEqual(
            [(row.role, row.read, row.write) for row in perms], [("System Manager", 1, 0)]
        )
        self.assertFalse(frappe.get_all("Custom DocPerm", filters={"parent": RECEIPT_DOCTYPE}))
        self.make_receipt().insert(ignore_permissions=True)
        for user in (fx.USER_OP_A1, fx.USER_A1, fx.USER_MFG):
            with self.subTest(user=user), self.set_user(user):
                self.assertFalse(frappe.has_permission(RECEIPT_DOCTYPE, "read"))
                try:
                    rows = frappe.get_list(RECEIPT_DOCTYPE, limit_page_length=10)
                except frappe.PermissionError:
                    rows = []
                self.assertEqual(rows, [])


class TestOperationRegistry(RealSiteTestCase):
    def test_synthetic_operation_requires_both_configuration_flags(self):
        cases = {
            "both": (FLAGS_ON, [SYNTHETIC]),
            "allow_tests only": (dict(FLAGS_ON, neuradix_enable_synthetic_commands=0), []),
            "flag only": (dict(FLAGS_ON, allow_tests=0), []),
            "neither": (dict(FLAGS_ON, allow_tests=0, neuradix_enable_synthetic_commands=0), []),
        }
        for label, (conf, expected) in cases.items():
            with self.subTest(case=label), patch.dict(frappe.local.conf, conf):
                self.assertEqual(operations.command_types(), expected)
                caps = self.call_as(fx.USER_OP_A1, v1.capabilities)
                self.assertEqual(caps["commands"]["command_types"], expected)
                if not expected:
                    with self.assertRaises(UnsupportedCommandType):
                        operations.resolve(synthetic.COMMAND_TYPE, synthetic.PAYLOAD_SCHEMA)

    def test_unavailable_operation_is_refused_before_anything_is_recorded(self):
        from neuradix_manufacturing_erpnext.integration import canonical

        key = new_key()
        command = {
            "schema": "neuradix.erpnext.command_request.v1",
            "contract_version": CONTRACT_VERSION,
            "key": key,
            "generation": 1,
            "site": fx.SITE_A1,
            "command_type": synthetic.COMMAND_TYPE,
            "payload_schema": synthetic.PAYLOAD_SCHEMA,
            "payload": {"behaviour": "commit", "marker": key},
            "origin": {
                "command_id": new_key(),
                "receipt_id": new_key(),
                "correlation_id": new_key(),
                "submitted_by": new_key(),
            },
        }
        command["payload_hash"] = canonical.command_hash(command)[1]
        with patch.dict(frappe.local.conf, {"neuradix_enable_synthetic_commands": 0}):
            with self.set_user(fx.USER_OP_A1), self.assertRaises(UnsupportedCommandType):
                v1.submit_command(command=command)
        self.assertFalse(frappe.db.exists(RECEIPT_DOCTYPE, key))
        self.assertEqual(0, frappe.db.count("ToDo", {"description": ["like", f"%{key}%"]}))


class TestRejectedEffectWork(RealSiteTestCase):
    def counts(self):
        return {name: len(m) for name, m in commands._callback_managers().items()}

    def test_work_queued_by_a_rejected_effect_is_discarded(self):
        db = frappe.db
        db.rollback()
        frappe.publish_realtime("neuradix_before", {"n": 1}, after_commit=True)
        earlier_log = list(frappe.local._realtime_log)
        snapshot = commands.queued_work()
        self.assertEqual(snapshot.callbacks, self.counts())
        ran = []
        db.after_commit.add(lambda: ran.append("after commit"))
        db.before_commit.add(lambda: ran.append("before commit"))
        db.before_rollback.add(lambda: ran.append("before rollback"))
        db.after_rollback.add(lambda: ran.append("after rollback"))
        frappe.publish_realtime("neuradix_effect", {"n": 2}, after_commit=True)
        self.assertNotEqual(frappe.local._realtime_log, earlier_log)
        commands.discard_work_since(snapshot)
        self.assertEqual(frappe.local._realtime_log, earlier_log)
        self.assertEqual(self.counts(), snapshot.callbacks)
        # Commit work is dropped; rollback watchers compensate the effect, once, in order.
        self.assertEqual(ran, ["before rollback", "after rollback"])
        db.rollback()
        self.assertEqual(ran, ["before rollback", "after rollback"])

    def test_every_rollback_watcher_runs_when_one_fails(self):
        db = frappe.db
        db.rollback()
        snapshot = commands.queued_work()
        self.addCleanup(self.drop_work_since, snapshot)
        ran = []

        def failing(message):
            def watcher():
                ran.append(message)
                raise RuntimeError(message)

            return watcher

        db.before_rollback.add(failing("first failure"))
        db.after_rollback.add(failing("second failure"))
        db.after_rollback.add(lambda: ran.append("cache cleared"))
        with self.assertRaisesRegex(RuntimeError, "first failure"):
            commands.discard_work_since(snapshot)
        self.assertEqual(ran, ["first failure", "second failure", "cache cleared"])
        self.assertEqual(self.counts(), snapshot.callbacks)

    def test_realtime_log_created_by_the_effect_is_removed(self):
        frappe.db.rollback()
        self.assertFalse(hasattr(frappe.local, "_realtime_log"))
        snapshot = commands.queued_work()
        frappe.publish_realtime("neuradix_effect", {"n": 3}, after_commit=True)
        self.assertTrue(hasattr(frappe.local, "_realtime_log"))
        commands.discard_work_since(snapshot)
        self.assertFalse(hasattr(frappe.local, "_realtime_log"))
        self.assertEqual(self.counts(), snapshot.callbacks)

    def test_a_rejected_effect_leaves_no_uncommitted_document_in_the_cache(self):
        # A posting reads documents it has just changed through Frappe's Redis document cache;
        # the savepoint rollback cannot remove that copy, only Frappe's rollback watcher can.
        todo = frappe.get_doc({"doctype": "ToDo", "description": "neuradix committed"})
        todo.insert(ignore_permissions=True)
        frappe.db.commit()
        self.addCleanup(self.delete_committed, "ToDo", todo.name)
        frappe.get_cached_doc("ToDo", todo.name)
        frappe.db.savepoint(commands.EFFECT_SAVEPOINT)
        snapshot = commands.queued_work()
        todo.description = "neuradix uncommitted"
        todo.save(ignore_permissions=True)
        cached = frappe.get_cached_doc("ToDo", todo.name)
        self.assertEqual("neuradix uncommitted", cached.description)  # the hazard is real
        frappe.db.rollback(save_point=commands.EFFECT_SAVEPOINT)
        commands.discard_work_since(snapshot)
        frappe.db.commit()
        self.assertEqual("neuradix committed", frappe.get_cached_doc("ToDo", todo.name).description)

    def test_webhooks_queued_by_a_rejected_effect_are_dropped(self):
        from frappe.integrations.doctype.webhook import _add_webhook_to_queue

        frappe.db.rollback()
        self.assertFalse(getattr(frappe.local, "_webhook_queue", None))
        self.addCleanup(self.forget_webhook_queue)
        snapshot = commands.queued_work()
        _add_webhook_to_queue(frappe._dict(name="effect hook"), frappe._dict(name="effect doc"))
        self.assertEqual(self.counts()["after_commit"], snapshot.callbacks["after_commit"] + 1)
        commands.discard_work_since(snapshot)
        self.assertFalse(hasattr(frappe.local, "_webhook_queue"))
        self.assertEqual(self.counts(), snapshot.callbacks)
        # A later webhook in the same request queues its flush again.
        _add_webhook_to_queue(frappe._dict(name="later hook"), frappe._dict(name="later doc"))
        self.assertEqual(self.counts()["after_commit"], snapshot.callbacks["after_commit"] + 1)

    def test_webhooks_queued_before_the_effect_are_kept(self):
        from frappe.integrations.doctype.webhook import _add_webhook_to_queue

        frappe.db.rollback()
        self.addCleanup(self.forget_webhook_queue)
        _add_webhook_to_queue(frappe._dict(name="earlier hook"), frappe._dict(name="earlier doc"))
        snapshot = commands.queued_work()
        _add_webhook_to_queue(frappe._dict(name="effect hook"), frappe._dict(name="effect doc"))
        commands.discard_work_since(snapshot)
        self.assertEqual(
            ["earlier hook"], [entry.webhook.name for entry in frappe.local._webhook_queue]
        )
        self.assertEqual(self.counts(), snapshot.callbacks)  # the earlier flush stays queued

    @staticmethod
    def drop_work_since(snapshot):
        # Without this, a regression that left the failing watchers queued would also fail tearDown.
        for name, manager in commands._callback_managers().items():
            manager.truncate(snapshot.callbacks[name])

    @staticmethod
    def forget_webhook_queue():
        if hasattr(frappe.local, "_webhook_queue"):
            del frappe.local._webhook_queue
        frappe.db.rollback()

    @staticmethod
    def delete_committed(doctype, name):
        frappe.db.rollback()
        frappe.delete_doc(doctype, name, ignore_permissions=True, force=True)
        frappe.db.commit()


class TestCommandTransaction(RealSiteTestCase):
    def test_session_isolation_and_lock_wait_are_restored(self):
        frappe.db.rollback()
        before = commands._session_settings()
        with commands.command_transaction(2) as transaction:
            level, lock_wait = commands._session_settings()
            self.assertEqual((level.upper(), lock_wait), ("READ-COMMITTED", 2))
            transaction.relax_lock_wait()
            self.assertEqual(commands._session_settings()[1], before[1])
        self.assertEqual(commands._session_settings(), before)
        with self.assertRaises(ZeroDivisionError), commands.command_transaction(2):
            frappe.get_doc({"doctype": "ToDo", "description": "neuradix rollback probe"}).insert()
            1 / 0  # noqa: B018
        self.assertEqual(commands._session_settings(), before)
        self.assertFalse(frappe.db.exists("ToDo", {"description": "neuradix rollback probe"}))

    def test_refuses_to_discard_uncommitted_writes(self):
        frappe.db.rollback()
        frappe.get_doc({"doctype": "ToDo", "description": "neuradix pending write"}).insert()
        with self.assertRaises(RuntimeError), commands.command_transaction():
            pass
        self.assertTrue(frappe.db.exists("ToDo", {"description": "neuradix pending write"}))


class TestOperatorRoutes(RealSiteTestCase):
    def run_hook(self, user, path, method="GET", form=None):
        from werkzeug.test import EnvironBuilder
        from werkzeug.wrappers import Request

        from neuradix_manufacturing_erpnext.integration.auth import restrict_integration_principals

        request = Request(EnvironBuilder(path=path, method=method).get_environ())
        try:
            with self.set_user(user):
                # After set_user, which resets form_dict (Frappe's API-key login preserves it).
                frappe.local.request = request
                frappe.local.form_dict = frappe._dict(form or {})
                restrict_integration_principals()
        finally:
            del frappe.local.request
            frappe.local.form_dict = frappe._dict()

    def test_command_routes_need_the_operator_role(self):
        base = "/api/method/" + METHOD_MODULE
        for method, http in (
            ("submit_command", "POST"),
            ("fence_command", "POST"),
            ("command_outcome", "GET"),
            ("production_output", "GET"),
            ("stock_entries", "GET"),
            ("wip_stock", "GET"),
        ):
            with self.subTest(method=method):
                self.run_hook(fx.USER_OP_A1, base + method, http)
                for user in (fx.USER_A1, fx.USER_MULTI):
                    with self.assertRaises(frappe.PermissionError):
                        self.run_hook(user, base + method, http)
                wrong = "GET" if http == "POST" else "POST"
                with self.assertRaises(frappe.PermissionError):
                    self.run_hook(fx.USER_OP_A1, base + method, wrong)
                with self.assertRaises(frappe.PermissionError):
                    self.run_hook(fx.USER_OP_A1, base + method, http, {"cmd": "frappe.ping"})
        for path in ("/app/neuradix-command-receipt", "/api/resource/Neuradix Command Receipt"):
            with self.subTest(path=path), self.assertRaises(frappe.PermissionError):
                self.run_hook(fx.USER_OP_A1, path)
        # The Operator role alone still puts a user under the route restriction.
        with self.assertRaises(frappe.PermissionError):
            self.run_hook(fx.USER_OP_ONLY, "/api/resource/ToDo")


class TestOperatorInstall(RealSiteTestCase):
    def test_operator_role_grants_nothing(self):
        role = frappe.get_doc("Role", OPERATOR_ROLE)
        self.assertEqual((role.desk_access, role.disabled), (0, 0))
        self.assertFalse(frappe.get_all("DocPerm", filters={"role": OPERATOR_ROLE}))
        self.assertFalse(frappe.get_all("Custom DocPerm", filters={"role": OPERATOR_ROLE}))

    def test_migrate_removes_permissions_granted_to_the_operator_role(self):
        # Runs after tearDown's rollback: the cached ToDo permissions must not outlive the test.
        self.addCleanup(frappe.clear_cache, doctype="ToDo")
        frappe.permissions.add_permission("ToDo", OPERATOR_ROLE, 0)
        self.assertTrue(frappe.get_all("Custom DocPerm", filters={"role": OPERATOR_ROLE}))
        ensure_integration_access()
        self.assertFalse(frappe.get_all("Custom DocPerm", filters={"role": OPERATOR_ROLE}))

    def test_uninstall_disables_the_roles_and_returns_posting_doctypes_to_standard(self):
        remove_integration_access()
        for role in (INTEGRATION_ROLE, OPERATOR_ROLE, POSTER_ROLE):
            with self.subTest(role=role):
                self.assertEqual(frappe.db.get_value("Role", role, "disabled"), 1)
        self.assertFalse(frappe.get_all("Custom DocPerm", filters={"role": POSTER_ROLE}))
        for doctype in ("Stock Entry", "Serial and Batch Bundle", "BOM"):
            with self.subTest(doctype=doctype):
                # Only the standard rows installing copied were left: back to standard.
                self.assertFalse(frappe.get_all("Custom DocPerm", filters={"parent": doctype}))
