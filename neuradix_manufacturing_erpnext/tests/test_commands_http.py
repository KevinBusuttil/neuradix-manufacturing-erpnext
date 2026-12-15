"""Real HTTP tests of EN-02 command receipts: replay, conflicts, concurrency, failures, fencing,
lookup and access.

Every request runs in its own thread through Frappe's WSGI application with API-key
authentication, on its own database connection, and commits or rolls back exactly as a deployed
request does. The response is closed inside that thread, which runs Frappe's after-response work
and closes the connection there. Tests use fresh UUID keys and markers (so they do not depend on
each other or on earlier runs), roll the test connection back before reading what requests
committed, and never hold locks on the test connection while a request runs.

Holding: the synthetic operation's ``hold`` flag parks a request inside its transaction, after the
receipt insert and the effect, until the test releases the gate armed for its marker.

Set ``NEURADIX_CONTRACT_CAPTURE_DIR`` to also write the observed responses (see
``contracts/examples/README.md``).
"""

import copy
import json
import os
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.app import application
from werkzeug.test import Client

from neuradix_manufacturing_erpnext.integration import (
    canonical,
    commands,
    material_posting,
    operations,
    output_posting,
)
from neuradix_manufacturing_erpnext.integration.constants import (
    CONSUMPTION_COMMAND_TYPE,
    CONTRACT_VERSION,
    FENCE_KEY_WAIT_SECONDS,
    MATERIAL_PAYLOAD_SCHEMAS,
    OUTPUT_COMMAND_TYPE,
    OUTPUT_PAYLOAD_SCHEMA,
    OUTPUT_PAYLOAD_SCHEMA_V2,
    RECEIPT_DOCTYPE,
    RETURN_COMMAND_TYPE,
    SCHEMA_CAPABILITIES,
    SCHEMA_COMMAND_OUTCOME,
    SCHEMA_COMMAND_REQUEST,
    SCHEMA_COMMAND_RESULT,
    SCHEMA_FENCE_RESULT,
    SCHEMA_WORK_ORDER_DETAIL,
    SUBMIT_KEY_WAIT_SECONDS,
    TRANSFER_COMMAND_TYPE,
)
from neuradix_manufacturing_erpnext.tests import fixtures as fx
from neuradix_manufacturing_erpnext.tests import synthetic_operation as synthetic
from neuradix_manufacturing_erpnext.tests.base import RealSiteTestCase

API = "/api/method/neuradix_manufacturing_erpnext.api.v1."
REQUEST_TIMEOUT = 60
GATE_TIMEOUT = 20
COMMAND_USERS = (
    fx.USER_OP_A1,
    fx.USER_OP_A1_ROTATED,
    fx.USER_OP_B1,
    fx.USER_OP_ONLY,
    fx.USER_OP_DISABLED,
    fx.USER_OP_DISABLED_USER,
    fx.USER_OP_EXTRA,
    fx.USER_A1,
)


def new_key():
    return str(uuid.uuid4())


def make_command(
    behaviour="commit", key=None, generation=1, site=fx.SITE_A1, hold=False, lock_key=None
):
    payload = {"behaviour": behaviour, "marker": uuid.uuid4().hex}
    if hold:
        payload["hold"] = True
    if lock_key:
        payload["lock_key"] = lock_key
    command = {
        "schema": SCHEMA_COMMAND_REQUEST,
        "contract_version": CONTRACT_VERSION,
        "key": key or new_key(),
        "generation": generation,
        "site": site,
        "command_type": synthetic.COMMAND_TYPE,
        "payload_schema": synthetic.PAYLOAD_SCHEMA,
        "payload": payload,
        "origin": {
            "command_id": new_key(),
            "receipt_id": new_key(),
            "correlation_id": new_key(),
            "submitted_by": new_key(),
        },
    }
    return rehash(command)


def rehash(command):
    command["payload_hash"] = canonical.command_hash(command)[1]
    return command


def with_generation(command, generation):
    """The same command (same hash) delivered under another lease generation."""
    return dict(copy.deepcopy(command), generation=generation)


@dataclass
class Answer:
    status: int
    body: dict

    @property
    def message(self):
        return self.body.get("message")

    @property
    def exc_type(self):
        return self.body.get("exc_type")


def send(site, path, http="GET", params=None, body=None, form=None, auth=None):
    """One request through Frappe's WSGI application. Must run in its own thread."""
    headers = {"X-Frappe-Site-Name": site}
    if auth:
        headers["Authorization"] = auth
    client = Client(application, use_cookies=False)
    if http == "GET":
        response = client.get(path, query_string=params or {}, headers=headers)
    elif body is not None:
        response = client.post(path, json=body, headers=headers)
    else:
        response = client.post(path, query_string=params or {}, data=form or {}, headers=headers)
    try:
        status, text = response.status_code, response.get_data(as_text=True)
    finally:
        # Runs Frappe's after-response callbacks and frappe.destroy() (closing this thread's
        # database connection) in the request's own thread.
        response.close()
    try:
        data = json.loads(text) if text else {}
    except ValueError:
        data = {"text": text[:200]}
    return Answer(status, data if isinstance(data, dict) else {"value": data})


class RequestThread(threading.Thread):
    def __init__(self, site, path, **kwargs):
        super().__init__(daemon=True)
        self.request = (site, path, kwargs)
        self.answer = None
        self.error = None
        self.elapsed = None

    def run(self):
        site, path, kwargs = self.request
        started = time.monotonic()
        try:
            self.answer = send(site, path, **kwargs)
        except BaseException as exc:  # reported by result()
            self.error = exc
        finally:
            self.elapsed = time.monotonic() - started

    def result(self, timeout=REQUEST_TIMEOUT):
        self.join(timeout)
        if self.is_alive():
            raise AssertionError(f"request {self.request[1]} did not finish in {timeout} s")
        if self.error is not None:
            raise self.error
        return self.answer


class TestCommandHttp(RealSiteTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.site_name = frappe.local.site
        cls.tokens = {}
        for user in COMMAND_USERS:
            api_key, api_secret = fx.issue_api_keys(user)
            cls.tokens[user] = (api_key, api_secret)
        cls.captured = {}

    @classmethod
    def tearDownClass(cls):
        target = os.environ.get("NEURADIX_CONTRACT_CAPTURE_DIR")
        if target and cls.captured:
            path = Path(target)
            path.mkdir(parents=True, exist_ok=True)
            for name, body in cls.captured.items():
                (path / f"{name}.json").write_text(
                    json.dumps(body, indent=2, sort_keys=True) + "\n"
                )
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        # Nothing on the test connection may hold a lock or an old snapshot while requests run.
        frappe.db.rollback()

    # Requests ---------------------------------------------------------------------------------

    def auth(self, user, secret=None):
        if user is None:
            return None
        api_key, api_secret = self.tokens[user]
        return f"token {api_key}:{secret or api_secret}"

    def start(self, method, http, user=fx.USER_OP_A1, path=None, secret=None, **kwargs):
        thread = RequestThread(
            self.site_name, path or API + method, http=http, auth=self.auth(user, secret), **kwargs
        )
        thread.start()
        return thread

    def start_submit(self, command, user=fx.USER_OP_A1):
        return self.start("submit_command", "POST", user, body={"command": command})

    def submit(self, command, user=fx.USER_OP_A1):
        return self.start_submit(command, user).result()

    def outcome(self, key, site=fx.SITE_A1, user=fx.USER_OP_A1):
        params = {"site": site, "key": key}
        return self.start("command_outcome", "GET", user, params=params).result()

    def start_fence(self, key, through, site=fx.SITE_A1, user=fx.USER_OP_A1):
        body = {"site": site, "key": key, "through_generation": through}
        return self.start("fence_command", "POST", user, body=body)

    def fence(self, key, through, site=fx.SITE_A1, user=fx.USER_OP_A1):
        return self.start_fence(key, through, site, user).result()

    def capture(self, name, answer):
        self.captured[name] = {"status": answer.status, "body": answer.body}

    # Assertions ---------------------------------------------------------------------------------

    def assert_result(self, answer, outcome, replayed):
        self.assertEqual(answer.status, 200, answer.body)
        message = answer.message
        self.assert_contract(message, SCHEMA_COMMAND_RESULT)
        self.assertEqual((message["outcome"], message["replayed"]), (outcome, replayed))
        self.assertEqual(message["receipt"]["status"], outcome)
        return message["receipt"]

    def assert_status(self, answer, schema_id, status):
        self.assertEqual(answer.status, 200, answer.body)
        message = answer.message
        self.assert_contract(message, schema_id)
        self.assertEqual(message["status"], status)
        return message["receipt"]

    def assert_error(self, answer, http_status, exc_type):
        self.assertEqual((answer.status, answer.exc_type), (http_status, exc_type), answer.body)

    def todos(self, command):
        frappe.db.rollback()
        return frappe.db.count("ToDo", {"description": ["like", f"%{command['key']}%"]})

    def stored(self, key):
        frappe.db.rollback()
        return frappe.db.get_value(RECEIPT_DOCTYPE, key, "*", as_dict=True)

    def wait_for_statement_on(self, key, timeout=10):
        """Until another connection runs a statement naming ``key`` (blocked on the key's lock).

        The site's database user sees its own connections in PROCESSLIST without extra privileges.
        The holder sleeps between statements, so a running statement with the key is the waiter.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            rows = frappe.db.sql(
                """select ID from information_schema.PROCESSLIST
                where COMMAND = 'Query' and ID <> CONNECTION_ID() and INFO like %s""",
                (f"%{key}%",),
            )
            frappe.db.rollback()
            if rows:
                return
            time.sleep(0.05)
        self.fail(f"no request waited on key {key} within {timeout} s")

    def hold(self, command):
        """Start ``command`` (which has ``hold``) and wait until it is parked in its transaction."""
        gate = synthetic.arm_hold(command["payload"]["marker"])
        self.addCleanup(gate.release.set)  # never leave a request parked
        holder = self.start_submit(command)
        if not gate.reached.wait(GATE_TIMEOUT):
            gate.release.set()
            holder.result()
            self.fail("the held request did not reach its gate")
        return gate, holder

    # Replay and conflict ------------------------------------------------------------------------

    def test_commit_then_replay_returns_the_stored_outcome(self):
        command = make_command()
        key = command["key"]
        first = self.submit(command)
        receipt = self.assert_result(first, "committed", False)
        message = first.message
        self.assertEqual(message["key"], key)
        self.assertEqual(message["site"]["site_id"], fx.SITE_A1)
        self.assertEqual(message["source"]["instance"], self.site_name)
        todo = receipt["result"]["todo"]
        self.assertEqual(
            {k: receipt[k] for k in receipt if k not in ("recorded_at", "result")},
            {
                "key": key,
                "site_id": fx.SITE_A1,
                "status": "committed",
                "command_type": command["command_type"],
                "payload_schema": command["payload_schema"],
                "payload_hash": command["payload_hash"],
                "origin": command["origin"],
                "applied_generation": 1,
                "fenced_through": None,
                "rejection_code": None,
                "native_refs": [{"doctype": "ToDo", "name": todo}],
            },
        )
        self.assertEqual(self.todos(command), 1)
        self.assertIn(key, synthetic.after_commit_ran)
        self.capture("command_result_committed", first)

        replay = self.submit(command)
        self.assertEqual(self.assert_result(replay, "committed", True), receipt)
        self.capture("command_result_replayed", replay)
        # The same delivery under a later lease generation is the same command.
        later = self.submit(with_generation(command, 7))
        self.assertEqual(self.assert_result(later, "committed", True), receipt)
        lookup = self.outcome(key)
        self.assertEqual(self.assert_status(lookup, SCHEMA_COMMAND_OUTCOME, "committed"), receipt)
        self.capture("command_outcome_committed", lookup)
        self.assertEqual(self.todos(command), 1)

        stored = self.stored(key)
        self.assertEqual(stored.first_principal, fx.USER_OP_A1)
        self.assertEqual(stored.erp_instance, self.site_name)
        self.assertEqual(stored.company, fx.ALPHA.name)
        self.assertEqual(stored.canonical_request, canonical.command_hash(command)[0])

    def test_same_key_with_another_payload_conflicts_and_changes_nothing(self):
        command = make_command()
        receipt = self.assert_result(self.submit(command), "committed", False)
        before = self.stored(command["key"])
        other_payload = make_command(key=command["key"])
        conflict = self.submit(other_payload)
        self.assert_error(conflict, 409, "CommandKeyConflict")
        self.capture("error_command_key_conflict", conflict)
        other_origin = rehash(dict(copy.deepcopy(command), origin=make_command()["origin"]))
        self.assert_error(self.submit(other_origin), 409, "CommandKeyConflict")
        self.assertEqual(self.stored(command["key"]), before)
        self.assertEqual(self.assert_result(self.submit(command), "committed", True), receipt)
        self.assertEqual(self.todos(command), 1)

    def test_durable_rejection_is_recorded_and_replayed(self):
        command = make_command("reject")
        first = self.submit(command)
        receipt = self.assert_result(first, "rejected", False)
        self.assertEqual(receipt["rejection_code"], synthetic.REJECTION_CODE)
        self.assertEqual((receipt["result"], receipt["native_refs"]), (None, []))
        self.assertEqual(receipt["applied_generation"], 1)
        self.capture("command_result_rejected", first)
        # The effect's ToDo and its after-commit work were discarded with the savepoint.
        self.assertEqual(self.todos(command), 0)
        self.assertNotIn(command["key"], synthetic.after_commit_ran)
        self.assertEqual(self.assert_result(self.submit(command), "rejected", True), receipt)
        lookup = self.outcome(command["key"])
        self.assertEqual(self.assert_status(lookup, SCHEMA_COMMAND_OUTCOME, "rejected"), receipt)
        self.capture("command_outcome_rejected", lookup)
        self.assertEqual(self.todos(command), 0)

    def test_a_failing_rollback_watcher_fails_the_rejection_and_records_nothing(self):
        # A rejected effect's watchers undo what the savepoint cannot (Frappe's document cache);
        # if one fails, the outcome is unknown: nothing is recorded and the request can be resent.
        command = make_command("reject")
        ran = []
        reject = synthetic.SyntheticEffect.apply

        def apply_with_watchers(effect, context):
            def failing():
                ran.append("failing")
                raise RuntimeError("rollback watcher failed")

            frappe.db.before_rollback.add(failing)
            frappe.db.after_rollback.add(lambda: ran.append("cache cleared"))
            return reject(effect, context)

        with patch.object(synthetic.SyntheticEffect, "apply", apply_with_watchers):
            failed = self.submit(command)
        self.assertEqual(failed.status, 500, failed.body)
        self.assertEqual(ran, ["failing", "cache cleared"])  # each ran once, the later one too
        self.assertIsNone(self.stored(command["key"]))
        self.assertEqual(self.todos(command), 0)
        self.assert_status(self.outcome(command["key"]), SCHEMA_COMMAND_OUTCOME, "not_found")
        receipt = self.assert_result(self.submit(command), "rejected", False)
        self.assertEqual(receipt["rejection_code"], synthetic.REJECTION_CODE)

    # Failures -----------------------------------------------------------------------------------

    def test_failures_persist_nothing_and_the_same_request_can_be_resent(self):
        for behaviour in ("fail_before_effect", "fail_after_effect", "fail_at_commit"):
            with self.subTest(behaviour=behaviour):
                command = make_command(behaviour)
                failed = self.submit(command)
                self.assertEqual(failed.status, 500, failed.body)
                # Nothing was committed, so the failure itself is the answer, not "unknown".
                self.assertNotEqual(failed.exc_type, "CommandOutcomeUnknown", failed.body)
                self.assertIsNone(self.stored(command["key"]))
                self.assertEqual(self.todos(command), 0)
                self.assertNotIn(command["key"], synthetic.after_commit_ran)
                self.assert_status(
                    self.outcome(command["key"]), SCHEMA_COMMAND_OUTCOME, "not_found"
                )
                self.assert_result(self.submit(command), "committed", False)
                self.assertEqual(self.todos(command), 1)

    def test_failure_after_the_commit_still_answers_committed(self):
        command = make_command("fail_after_commit")
        receipt = self.assert_result(self.submit(command), "committed", False)
        self.assertEqual(self.todos(command), 1)
        self.assertIn(command["key"], synthetic.after_commit_ran)
        self.assertEqual(self.assert_result(self.submit(command), "committed", True), receipt)

    def test_an_unverifiable_commit_answers_unknown_never_nothing_recorded(self):
        # The SQL COMMIT succeeded, then an after_commit callback raised a 417-class error and the
        # check read failed. A 417 or 403 would read as "nothing recorded" to Manufacturing.
        command = make_command("fail_after_commit_unverifiable")
        answer = self.submit(command)
        self.assert_error(answer, 500, "CommandOutcomeUnknown")
        self.capture("error_command_outcome_unknown", answer)
        lookup = self.assert_status(
            self.outcome(command["key"]), SCHEMA_COMMAND_OUTCOME, "committed"
        )
        self.assertEqual(self.assert_result(self.submit(command), "committed", True), lookup)
        self.assertEqual(self.todos(command), 1)

    def test_a_failed_commit_on_a_fenced_key_leaves_the_fence(self):
        # The receipt read back is the fence as the transaction found it: nothing was committed.
        command = make_command("fail_at_commit", generation=2)
        fenced = self.assert_status(self.fence(command["key"], 1), SCHEMA_FENCE_RESULT, "fenced")
        failed = self.submit(command)
        self.assertEqual(failed.status, 500, failed.body)
        self.assertNotEqual(failed.exc_type, "CommandOutcomeUnknown", failed.body)
        lookup = self.outcome(command["key"])
        self.assertEqual(self.assert_status(lookup, SCHEMA_COMMAND_OUTCOME, "fenced"), fenced)
        self.assertEqual(self.todos(command), 0)
        receipt = self.assert_result(self.submit(command), "committed", False)
        self.assertEqual((receipt["applied_generation"], receipt["fenced_through"]), (2, 1))

    def test_a_commit_superseded_before_its_check_answers_unknown(self):
        # A fence's SQL COMMIT succeeds, then an after_commit callback raises a 417-class error.
        # Before the fence reads its receipt back, a later generation applies the key. The row is
        # neither the fence's nor as the fence found it: "nothing recorded" would be false.
        command = make_command()
        key = command["key"]
        state = {"armed": True}
        new_receipt, rollback = commands._new_receipt, commands._rollback

        def fail_after_commit():
            state["failed"] = True
            raise frappe.ValidationError("injected validation error after commit")

        def arming_new_receipt(*args, **kwargs):
            if state.pop("armed", False):
                frappe.db.after_commit.add(fail_after_commit)
            return new_receipt(*args, **kwargs)

        def racing_rollback():
            rollback()
            if state.pop("failed", False):
                state["later"] = self.submit(with_generation(command, 2))

        with (
            patch.object(commands, "_new_receipt", arming_new_receipt),
            patch.object(commands, "_rollback", racing_rollback),
        ):
            answer = self.fence(key, 1)
        self.assert_error(answer, 500, "CommandOutcomeUnknown")
        receipt = self.assert_result(state["later"], "committed", False)
        self.assertEqual((receipt["applied_generation"], receipt["fenced_through"]), (2, 1))
        lookup = self.outcome(key)
        self.assertEqual(self.assert_status(lookup, SCHEMA_COMMAND_OUTCOME, "committed"), receipt)
        self.assertEqual(self.todos(command), 1)

    def test_lost_response_is_recovered_by_lookup_and_resend(self):
        command = make_command()
        self.start_submit(command).result()  # the caller never sees this answer
        lookup = self.assert_status(
            self.outcome(command["key"]), SCHEMA_COMMAND_OUTCOME, "committed"
        )
        self.assertEqual(self.assert_result(self.submit(command), "committed", True), lookup)
        self.assertEqual(self.todos(command), 1)

    # Concurrency --------------------------------------------------------------------------------

    def test_concurrent_duplicates_apply_exactly_once(self):
        command = make_command()
        threads = [self.start_submit(command) for _ in range(6)]
        answers = [thread.result() for thread in threads]
        applied, receipts = [], []
        for answer in answers:
            if answer.status == 503:
                self.assert_error(answer, 503, "CommandKeyBusy")
                continue
            self.assertEqual(answer.status, 200, answer.body)
            self.assert_contract(answer.message, SCHEMA_COMMAND_RESULT)
            self.assertEqual(answer.message["outcome"], "committed")
            receipts.append(answer.message["receipt"])
            if not answer.message["replayed"]:
                applied.append(answer)
        self.assertEqual(len(applied), 1, [a.body for a in answers])
        self.assertTrue(all(receipt == receipts[0] for receipt in receipts))
        self.assertEqual(self.todos(command), 1)

    def test_duplicate_waits_for_the_holder_and_replays_its_outcome(self):
        command = make_command(hold=True)
        gate, holder = self.hold(command)
        waiter = self.start_submit(command)
        self.wait_for_statement_on(command["key"])
        # A lookup never waits for the holder: the uncommitted receipt is not visible.
        started = time.monotonic()
        lookup = self.outcome(command["key"])
        self.assertLess(time.monotonic() - started, SUBMIT_KEY_WAIT_SECONDS)
        self.assertIsNone(self.assert_status(lookup, SCHEMA_COMMAND_OUTCOME, "not_found"))
        self.capture("command_outcome_not_found", lookup)
        gate.release.set()
        receipt = self.assert_result(holder.result(), "committed", False)
        self.assertEqual(self.assert_result(waiter.result(), "committed", True), receipt)
        self.assertEqual(self.todos(command), 1)

    def test_duplicate_beyond_the_key_wait_limit_is_busy(self):
        command = make_command(hold=True)
        gate, holder = self.hold(command)
        busy = self.start_submit(command)
        answer = busy.result()
        self.assert_error(answer, 503, "CommandKeyBusy")
        self.assertGreaterEqual(busy.elapsed, SUBMIT_KEY_WAIT_SECONDS - 0.5)
        self.capture("error_command_key_busy", answer)
        gate.release.set()
        receipt = self.assert_result(holder.result(), "committed", False)
        self.assertEqual(self.assert_result(self.submit(command), "committed", True), receipt)
        self.assertEqual(self.todos(command), 1)

    def test_a_lock_wait_timeout_in_the_effect_is_retryable_and_records_nothing(self):
        command = make_command(hold=True)
        gate, holder = self.hold(command)
        blocked = make_command("lock_conflict", lock_key=command["key"])
        answer = self.submit(blocked)
        self.assert_error(answer, 503, "CommandRetryable")
        self.capture("error_command_retryable", answer)
        # The whole transaction rolled back: no receipt, no effect, nothing for a lookup.
        self.assertIsNone(self.stored(blocked["key"]))
        self.assertEqual(self.todos(blocked), 0)
        self.assert_status(self.outcome(blocked["key"]), SCHEMA_COMMAND_OUTCOME, "not_found")
        gate.release.set()
        self.assert_result(holder.result(), "committed", False)
        # The same request, sent again once the lock is free, applies exactly once.
        self.assert_result(self.submit(blocked), "committed", False)
        self.assert_result(self.submit(blocked), "committed", True)
        self.assertEqual(self.todos(blocked), 1)

    def test_a_deadlock_or_snapshot_conflict_in_the_effect_is_retryable(self):
        # Frappe raises QueryDeadlockError for MariaDB 1213 (deadlock) and 1020 (snapshot
        # conflict); raised here after the effect's insert, as the victim's statement would.
        command = make_command()
        commit = synthetic.SyntheticEffect.apply

        def apply_then_deadlock(effect, context):
            commit(effect, context)
            raise frappe.QueryDeadlockError("simulated deadlock victim")

        with patch.object(synthetic.SyntheticEffect, "apply", apply_then_deadlock):
            answer = self.submit(command)
        self.assert_error(answer, 503, "CommandRetryable")
        self.assertIsNone(self.stored(command["key"]))
        self.assertEqual(self.todos(command), 0)
        self.assertNotIn(command["key"], synthetic.after_commit_ran)
        self.assert_result(self.submit(command), "committed", False)
        self.assertEqual(self.todos(command), 1)

    def test_the_order_detail_takes_no_lock_a_posting_holds(self):
        # A posting holds the plan row, its order and the plan's other orders (ADR-0010); the
        # detail read computes the row's headroom from them without waiting for those locks.
        _plan, row, orders = fx.make_plan_orders(fx.SITE_A1, "10", ("6", "4"))
        frappe.db.commit()
        frappe.db.sql("select name from `tabProduction Plan Item` where name = %s for update", row)
        for order in orders:
            frappe.db.sql("select name from `tabWork Order` where name = %s for update", order.name)
        self.addCleanup(frappe.db.rollback)
        params = {"site": fx.SITE_A1, "name": orders[0].name}
        reader = self.start("work_order", "GET", params=params)
        answer = reader.result()
        self.assertEqual(answer.status, 200, answer.body)
        self.assert_contract(answer.message, SCHEMA_WORK_ORDER_DETAIL)
        self.assertEqual(answer.message["work_order"]["plan_row"]["maximum_for_order"], "6")
        self.assertLess(reader.elapsed, SUBMIT_KEY_WAIT_SECONDS)

    # Fencing ------------------------------------------------------------------------------------

    def test_fence_racing_a_holder_beyond_its_wait_is_in_progress(self):
        command = make_command(hold=True)
        gate, holder = self.hold(command)
        fence = self.start_fence(command["key"], 1)
        answer = fence.result()
        self.assertIsNone(self.assert_status(answer, SCHEMA_FENCE_RESULT, "in_progress"))
        self.assertGreaterEqual(fence.elapsed, FENCE_KEY_WAIT_SECONDS - 0.5)
        self.capture("fence_result_in_progress", answer)
        gate.release.set()
        receipt = self.assert_result(holder.result(), "committed", False)
        again = self.fence(command["key"], 1)
        self.assertEqual(self.assert_status(again, SCHEMA_FENCE_RESULT, "committed"), receipt)
        self.capture("fence_result_committed", again)
        self.assertEqual(self.todos(command), 1)

    def test_fence_waiting_for_a_holder_returns_its_committed_outcome(self):
        command = make_command(hold=True)
        gate, holder = self.hold(command)
        fence = self.start_fence(command["key"], 1)
        self.wait_for_statement_on(command["key"])
        gate.release.set()
        receipt = self.assert_result(holder.result(), "committed", False)
        self.assertEqual(
            self.assert_status(fence.result(), SCHEMA_FENCE_RESULT, "committed"), receipt
        )
        self.assertIsNone(receipt["fenced_through"])

    def test_fence_waiting_for_a_failing_holder_fences_the_key(self):
        command = make_command("fail_after_effect", hold=True)
        gate, holder = self.hold(command)
        fence = self.start_fence(command["key"], 1)
        self.wait_for_statement_on(command["key"])
        gate.release.set()
        self.assertEqual(holder.result().status, 500)
        fenced = self.assert_status(fence.result(), SCHEMA_FENCE_RESULT, "fenced")
        self.assertEqual(fenced["fenced_through"], 1)
        # The failed request arriving again at the fenced generation never applies.
        late = self.submit(command)
        self.assertEqual(self.assert_result(late, "fenced", False), fenced)
        self.assertEqual(self.todos(command), 0)

    def test_fence_then_late_request_is_fenced_and_a_higher_generation_applies(self):
        command = make_command()
        key = command["key"]
        answer = self.fence(key, 1)
        fenced = self.assert_status(answer, SCHEMA_FENCE_RESULT, "fenced")
        self.assertEqual(
            {k: fenced[k] for k in fenced if k != "recorded_at"},
            {
                "key": key,
                "site_id": fx.SITE_A1,
                "status": "fenced",
                "command_type": None,
                "payload_schema": None,
                "payload_hash": None,
                "origin": None,
                "applied_generation": None,
                "fenced_through": 1,
                "result": None,
                "rejection_code": None,
                "native_refs": [],
            },
        )
        self.capture("fence_result_fenced", answer)
        lookup = self.outcome(key)
        self.assertEqual(self.assert_status(lookup, SCHEMA_COMMAND_OUTCOME, "fenced"), fenced)
        self.capture("command_outcome_fenced", lookup)

        late = self.submit(command)
        self.assertEqual(self.assert_result(late, "fenced", False), fenced)
        self.capture("command_result_fenced", late)
        self.assertEqual(self.todos(command), 0)

        retried = self.submit(with_generation(command, 2))
        receipt = self.assert_result(retried, "committed", False)
        self.assertEqual((receipt["applied_generation"], receipt["fenced_through"]), (2, 1))
        self.assertEqual(receipt["origin"], command["origin"])
        self.assertEqual(self.todos(command), 1)
        # A delayed copy of generation 1 now replays the final outcome; it does not apply.
        self.assertEqual(self.assert_result(self.submit(command), "committed", True), receipt)
        # Fencing a final receipt returns it unchanged.
        after = self.fence(key, 5)
        self.assertEqual(self.assert_status(after, SCHEMA_FENCE_RESULT, "committed"), receipt)
        self.assertEqual(self.todos(command), 1)

    def test_a_fence_is_never_lowered(self):
        command = make_command()
        key = command["key"]
        high = self.assert_status(self.fence(key, 5), SCHEMA_FENCE_RESULT, "fenced")
        self.assertEqual(high["fenced_through"], 5)
        lower = self.assert_status(self.fence(key, 3), SCHEMA_FENCE_RESULT, "fenced")
        self.assertEqual(lower, high)
        higher = self.assert_status(self.fence(key, 6), SCHEMA_FENCE_RESULT, "fenced")
        self.assertEqual(higher["fenced_through"], 6)
        for generation in (1, 6):
            late = self.submit(with_generation(command, generation))
            self.assertEqual(self.assert_result(late, "fenced", False), higher)
        receipt = self.assert_result(self.submit(with_generation(command, 7)), "committed", False)
        self.assertEqual((receipt["applied_generation"], receipt["fenced_through"]), (7, 6))
        self.assertEqual(self.todos(command), 1)

    def test_rejection_after_a_fence_keeps_the_fence(self):
        command = make_command("reject", generation=3)
        self.assert_status(self.fence(command["key"], 2), SCHEMA_FENCE_RESULT, "fenced")
        receipt = self.assert_result(self.submit(command), "rejected", False)
        self.assertEqual((receipt["applied_generation"], receipt["fenced_through"]), (3, 2))
        self.assertEqual(self.todos(command), 0)

    # Scope and identity -------------------------------------------------------------------------

    def test_receipts_are_scoped_to_their_site_and_company(self):
        command = make_command()
        key = command["key"]
        receipt = self.assert_result(self.submit(command), "committed", False)
        # An operator of another site and Company cannot see, reuse or fence the key.
        moved = make_command(key=key, site=fx.SITE_B1)
        self.assert_error(self.submit(moved, user=fx.USER_OP_B1), 409, "CommandKeyConflict")
        lookup = self.outcome(key, site=fx.SITE_B1, user=fx.USER_OP_B1)
        self.assertIsNone(self.assert_status(lookup, SCHEMA_COMMAND_OUTCOME, "not_found"))
        fence = self.fence(key, 9, site=fx.SITE_B1, user=fx.USER_OP_B1)
        self.assert_error(fence, 409, "CommandKeyConflict")
        # A key first fenced in the other site belongs to it.
        other = make_command()
        self.assert_status(
            self.fence(other["key"], 1, site=fx.SITE_B1, user=fx.USER_OP_B1),
            SCHEMA_FENCE_RESULT,
            "fenced",
        )
        self.assert_error(self.submit(with_generation(other, 2)), 409, "CommandKeyConflict")
        # An operator cannot name a site it is not authorized for.
        forbidden = self.submit(make_command(site=fx.SITE_B1))
        self.assert_error(forbidden, 403, "PermissionError")
        self.assert_error(self.outcome(key, site=fx.SITE_B1), 403, "PermissionError")
        self.assert_error(self.fence(new_key(), 1, site=fx.SITE_B1), 403, "PermissionError")
        self.assertEqual(self.assert_result(self.submit(command), "committed", True), receipt)
        self.assertEqual(self.todos(command), 1)
        self.assertEqual(self.todos(moved), 1)  # the same key: still only the A1 effect

    def test_rotated_principal_discovers_outcomes_of_its_predecessor(self):
        command = make_command()
        receipt = self.assert_result(self.submit(command), "committed", False)
        rotated = fx.USER_OP_A1_ROTATED
        lookup = self.outcome(command["key"], user=rotated)
        self.assertEqual(self.assert_status(lookup, SCHEMA_COMMAND_OUTCOME, "committed"), receipt)
        resend = self.submit(command, user=rotated)
        self.assertEqual(self.assert_result(resend, "committed", True), receipt)
        fence = self.fence(command["key"], 1, user=rotated)
        self.assertEqual(self.assert_status(fence, SCHEMA_FENCE_RESULT, "committed"), receipt)
        self.assertEqual(self.stored(command["key"]).first_principal, fx.USER_OP_A1)
        self.assertEqual(self.todos(command), 1)

    def test_only_enabled_operator_principals_may_call_command_methods(self):
        command = make_command()
        key = command["key"]
        cases = (
            (None, 403, "PermissionError"),  # Guest
            (fx.USER_A1, 403, "PermissionError"),  # Reader-only principal
            (fx.USER_OP_ONLY, 403, "PermissionError"),  # Operator role without Reader
            (fx.USER_OP_DISABLED, 403, "PermissionError"),  # disabled principal record
            (fx.USER_OP_EXTRA, 403, "PermissionError"),  # principal that gained another role
            (fx.USER_OP_DISABLED_USER, 401, "AuthenticationError"),  # disabled User
        )
        for user, status, exc_type in cases:
            with self.subTest(user=user):
                submitted = self.submit(command, user=user)
                self.assert_error(submitted, status, exc_type)
                self.assert_error(self.outcome(key, user=user), status, exc_type)
                self.assert_error(self.fence(key, 1, user=user), status, exc_type)
                if user == fx.USER_A1:
                    self.capture("error_command_forbidden", submitted)
        bad = self.start(
            "submit_command",
            "POST",
            fx.USER_OP_A1,
            secret="not-the-secret",
            body={"command": command},
        ).result()
        self.assert_error(bad, 401, "AuthenticationError")
        self.assertIsNone(self.stored(key))
        # The Reader-only principal keeps its reads and learns it has no command access.
        caps = self.start("capabilities", "GET", fx.USER_A1).result()
        self.assertEqual(caps.status, 200, caps.body)
        self.assertFalse(caps.message["principal"]["command_access"])

    # Validation ---------------------------------------------------------------------------------

    def test_invalid_requests_are_refused_before_anything_is_recorded(self):
        command = make_command()
        key = command["key"]
        invalid = self.submit(dict(command, unexpected=1))
        self.assert_error(invalid, 417, "InvalidCommand")
        self.capture("error_invalid_command", invalid)
        tampered = copy.deepcopy(command)
        tampered["payload"]["marker"] = "tampered"
        mismatch = self.submit(tampered)
        self.assert_error(mismatch, 417, "PayloadHashMismatch")
        self.capture("error_payload_hash_mismatch", mismatch)
        cases = {
            "generation zero": with_generation(command, 0),
            "generation float": with_generation(command, 1.5),
            "older contract": dict(command, contract_version="0.3.0-draft"),
            "uppercase key": dict(command, key=key.upper()),
            # Not canonical, so it is refused before the hash is compared.
            "fractional payload number": dict(
                command, payload=dict(command["payload"], quantity=1.5)
            ),
            "unknown payload member": rehash(
                dict(copy.deepcopy(command), payload=dict(command["payload"], extra="x"))
            ),
        }
        for label, body in cases.items():
            with self.subTest(case=label):
                answer = self.submit(body)
                self.assertEqual(answer.status, 417, answer.body)
                self.assertIn(answer.exc_type, ("InvalidCommand", "PayloadHashMismatch"))
        # Correctly hashed, but refused by the synthetic operation's own payload rules.
        payload_rules = {
            "list behaviour": {"behaviour": []},
            "object behaviour": {"behaviour": {}},
            "listed behaviour": {"behaviour": ["commit"]},
            "numeric behaviour": {"behaviour": 1},
            "null behaviour": {"behaviour": None},
            "unknown behaviour": {"behaviour": "explode"},
            "listed marker": {"marker": ["m"]},
            "empty marker": {"marker": ""},
            "string hold": {"hold": "yes"},
        }
        for label, members in payload_rules.items():
            with self.subTest(case=label):
                body = rehash(
                    dict(copy.deepcopy(command), payload=dict(command["payload"], **members))
                )
                self.assert_error(self.submit(body), 417, "InvalidCommand")
        self.assert_error(self.fence(key, 0), 417, "InvalidCommand")
        self.assert_error(self.fence(key, "1"), 417, "InvalidCommand")
        self.assert_error(self.outcome(key.upper()), 417, "InvalidCommand")
        self.assert_error(self.outcome("not-a-key"), 417, "InvalidCommand")
        self.assertIsNone(self.stored(key))
        self.assertEqual(self.todos(command), 0)

    def test_synthetic_operation_is_unavailable_without_its_configuration(self):
        command = make_command()
        with (
            patch.object(operations, "synthetic_commands_enabled", return_value=False),
            patch.object(output_posting, "output_posting_enabled", return_value=False),
            patch.object(material_posting, "material_posting_enabled", return_value=False),
        ):
            refused = self.submit(command)
            caps = self.start("capabilities", "GET").result()
        self.assert_error(refused, 417, "UnsupportedCommandType")
        self.capture("error_unsupported_command_type", refused)
        self.assertEqual(caps.status, 200, caps.body)
        self.assert_contract(caps.message, SCHEMA_CAPABILITIES)
        self.assertEqual(caps.message["commands"]["command_types"], [])
        self.assertIsNone(self.stored(command["key"]))
        self.assertEqual(self.todos(command), 0)

    def test_operator_capabilities(self):
        caps = self.start("capabilities", "GET").result()
        self.assertEqual(caps.status, 200, caps.body)
        message = caps.message
        self.assert_contract(message, SCHEMA_CAPABILITIES)
        self.assertTrue(message["principal"]["command_access"])
        self.assertTrue(message["operations"]["discover_command_outcome"])
        # The test site enables every test-only type; an Operator without the Poster role sees
        # the posting types listed but may not submit them (posting_access false).
        posting = [
            (CONSUMPTION_COMMAND_TYPE, MATERIAL_PAYLOAD_SCHEMAS[CONSUMPTION_COMMAND_TYPE]),
            (OUTPUT_COMMAND_TYPE, OUTPUT_PAYLOAD_SCHEMA),
            (OUTPUT_COMMAND_TYPE, OUTPUT_PAYLOAD_SCHEMA_V2),
            (RETURN_COMMAND_TYPE, MATERIAL_PAYLOAD_SCHEMAS[RETURN_COMMAND_TYPE]),
            (TRANSFER_COMMAND_TYPE, MATERIAL_PAYLOAD_SCHEMAS[TRANSFER_COMMAND_TYPE]),
            (synthetic.COMMAND_TYPE, synthetic.PAYLOAD_SCHEMA),
        ]
        self.assertEqual(
            message["commands"]["command_types"],
            [{"command_type": kind, "payload_schema": schema} for kind, schema in posting],
        )
        self.assertFalse(message["principal"]["posting_access"])
        self.capture("capabilities_operator", caps)

    # Routes -------------------------------------------------------------------------------------

    def test_command_methods_accept_only_their_http_method_and_no_cmd(self):
        command = make_command()
        key = command["key"]
        wrong = (
            ("submit_command", "GET", {"command": json.dumps(command)}),
            ("fence_command", "GET", {"site": fx.SITE_A1, "key": key, "through_generation": 1}),
            ("command_outcome", "POST", {"site": fx.SITE_A1, "key": key}),
        )
        for method, http, params in wrong:
            with self.subTest(method=method, http=http):
                answer = self.start(method, http, params=params).result()
                self.assert_error(answer, 403, "PermissionError")
                if method == "submit_command":
                    self.capture("error_command_method_not_allowed", answer)
        smuggled = (
            (
                "submit_command",
                "POST",
                {"cmd": "frappe.client.get_list", "doctype": RECEIPT_DOCTYPE},
            ),
            ("command_outcome", "GET", {"cmd": "frappe.client.get_count", "site": fx.SITE_A1}),
        )
        for method, http, params in smuggled:
            with self.subTest(method=method, smuggled=params["cmd"]):
                kwargs = {"form": params} if http == "POST" else {"params": params}
                answer = self.start(method, http, **kwargs).result()
                self.assert_error(answer, 403, "PermissionError")
        self.assertIsNone(self.stored(key))

    def test_generic_routes_to_receipts_are_closed(self):
        # Desk pages (/app/...) are refused by the same hook (test_commands.TestOperatorRoutes);
        # over HTTP their HTML error page needs built assets, which test benches may lack.
        command = make_command()
        self.assert_result(self.submit(command), "committed", False)
        doctype = RECEIPT_DOCTYPE
        key = command["key"]
        routes = (
            ("GET", f"/api/resource/{doctype}", {}),
            ("GET", f"/api/resource/{doctype}/{key}", {}),
            ("GET", f"/api/v2/document/{doctype}/{key}", {}),
            ("GET", "/api/method/frappe.client.get_list", {"doctype": doctype}),
            ("GET", "/api/method/frappe.client.get_count", {"doctype": doctype}),
            ("GET", "/api/method/frappe.client.get", {"doctype": doctype, "name": key}),
            ("GET", "/api/method/frappe.desk.reportview.get_count", {"doctype": doctype}),
            ("POST", f"/api/resource/{doctype}", {}),
        )
        for user in (fx.USER_A1, fx.USER_OP_A1):
            for http, path, params in routes:
                with self.subTest(user=user, path=path, http=http):
                    answer = self.start(None, http, user, path=path, params=params).result()
                    self.assertEqual(answer.status, 403, answer.body)
        self.assertEqual(self.stored(key).status, "committed")
