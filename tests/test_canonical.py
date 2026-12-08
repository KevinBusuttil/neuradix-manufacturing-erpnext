"""Fast checks of canonical JSON, the command hash vectors and command envelope validation."""

import copy
import json
import unittest
from pathlib import Path

from neuradix_manufacturing_erpnext.integration import canonical
from neuradix_manufacturing_erpnext.integration import command_request as cr
from neuradix_manufacturing_erpnext.integration.command_errors import (
    InvalidCommand,
    PayloadHashMismatch,
)

ROOT = Path(__file__).resolve().parents[1]
VECTORS = ROOT / "neuradix_manufacturing_erpnext" / "contracts" / "examples"
VECTORS = VECTORS / "command_hash_vectors.json"


def load_vectors():
    return json.loads(VECTORS.read_text(encoding="utf-8"))


class CanonicalJsonTests(unittest.TestCase):
    def test_published_vectors(self):
        document = load_vectors()
        self.assertEqual(document["schema"], "neuradix.erpnext.command_hash_vectors.v1")
        self.assertEqual(document["contract_version"], "0.5.0-draft")
        self.assertEqual(document["algorithm"], "sha256-canonical-v1")
        self.assertGreaterEqual(len(document["vectors"]), 6)
        for vector in document["vectors"]:
            with self.subTest(vector=vector["name"]):
                self.assertEqual(set(vector["input"]), set(canonical.HASHED_MEMBERS))
                text = canonical.canonical_json(vector["input"])
                self.assertEqual(text, vector["canonical"])
                self.assertEqual(canonical.sha256_tag(text), vector["payload_hash"])
                self.assertEqual(
                    canonical.command_hash(vector["input"]), (text, vector["payload_hash"])
                )
                # The canonical text is valid JSON denoting the same value.
                self.assertEqual(json.loads(text), vector["input"])

    def test_published_invalid_inputs_are_refused(self):
        document = load_vectors()
        reasons = {item["reason"] for item in document["invalid"]}
        self.assertTrue(
            {"non_integer_number", "integer_out_of_range", "invalid_unicode"} <= reasons
        )
        for item in document["invalid"]:
            with self.subTest(vector=item["name"]):
                with self.assertRaises(canonical.CanonicalError) as refused:
                    canonical.canonical_json(json.loads(item["input_json"]))
                self.assertEqual(refused.exception.reason, item["reason"])

    def test_vectors_cover_the_required_cases(self):
        texts = " ".join(vector["canonical"] for vector in load_vectors()["vectors"])
        self.assertIn("9007199254740991", texts)
        self.assertIn("-9007199254740991", texts)
        self.assertIn("\\u0000", texts)
        self.assertIn("\\u001f", texts)
        self.assertIn("Été", texts)
        self.assertIn('{"deepest":', texts)

    def test_matches_manufacturing_rust_vectors(self):
        """Vectors 3, 4 and 6 of Manufacturing's backend/crates/commands/src/canonical.rs."""
        cases = [
            (
                {"work_order": "MFG-WO-2026-00001"},
                '{"work_order":"MFG-WO-2026-00001"}',
                "sha256:fff59155fd5ffe54486095ca06fc9859e718c37aad2538e9357af7212957c75c",
            ),
            (
                {"b": 'é\n"\\\x1f', "a": [1, -2, 0, 9007199254740991]},
                '{"a":[1,-2,0,9007199254740991],"b":"é\\n\\"\\\\\\u001f"}',
                "sha256:d79e3af6bf8c1ba23f2a21f53a417057a8fdf303206d8ef6e9c6bdb8f76ac743",
            ),
            (
                {"": 1, "\U00010000": 2},
                '{"\U00010000":2,"":1}',
                "sha256:9d4cdc71dda603c42f9b21d88d0c2ffc31a76cd1bd461d7359406cf169845f1e",
            ),
        ]
        for value, text, tag in cases:
            with self.subTest(text=text):
                self.assertEqual(canonical.canonical_json(value), text)
                self.assertEqual(canonical.sha256_tag(text), tag)

    def test_control_characters_use_short_or_lowercase_escapes(self):
        text = "".join(chr(code) for code in range(0x20)) + "\x7fΩ"
        self.assertEqual(
            canonical.canonical_json(text),
            '"\\u0000\\u0001\\u0002\\u0003\\u0004\\u0005\\u0006\\u0007\\b\\t\\n\\u000b\\f\\r'
            "\\u000e\\u000f\\u0010\\u0011\\u0012\\u0013\\u0014\\u0015\\u0016\\u0017\\u0018"
            '\\u0019\\u001a\\u001b\\u001c\\u001d\\u001e\\u001f\x7fΩ"',
        )

    def test_scalars(self):
        self.assertEqual(
            canonical.canonical_json([True, False, None, 0, -1]), "[true,false,null,0,-1]"
        )
        self.assertEqual(canonical.canonical_json({"a": True}), '{"a":true}')
        self.assertEqual(canonical.canonical_json("/"), '"/"')

    def test_refusals(self):
        cases = {
            "float": (1.5, "non_integer_number"),
            "integral float": (2.0, "non_integer_number"),
            "big": (2**53, "integer_out_of_range"),
            "negative big": (-(2**53), "integer_out_of_range"),
            "lone surrogate": ("\ud800", "invalid_unicode"),
            "non-string key": ({1: "a"}, "non_string_key"),
            "set": ({1, 2}, "unsupported_type"),
        }
        for label, (value, reason) in cases.items():
            with self.subTest(case=label), self.assertRaises(canonical.CanonicalError) as refused:
                canonical.canonical_json(value)
            self.assertEqual(refused.exception.reason, reason)

    def test_nesting_limit(self):
        def nested(depth):
            value = 0
            for _ in range(depth):
                value = [value]
            return value

        canonical.canonical_json(nested(canonical.MAX_DEPTH))
        with self.assertRaises(canonical.CanonicalError) as refused:
            canonical.canonical_json(nested(canonical.MAX_DEPTH + 1))
        self.assertEqual(refused.exception.reason, "nesting_too_deep")


def valid_command(**changes):
    command = {
        "schema": "neuradix.erpnext.command_request.v1",
        "contract_version": "0.5.0-draft",
        "key": "0190a6f2-7c1e-7b3a-9f00-1d2e3f4051aa",
        "generation": 1,
        "site": "NXT-A1",
        "command_type": "neuradix.test.synthetic_effect",
        "payload_schema": "neuradix.test.synthetic_effect.v1",
        "payload": {"behaviour": "commit", "marker": "m"},
        "origin": {
            "command_id": "0190a6f2-7c1e-7b3a-9f00-1d2e3f405162",
            "receipt_id": "0190a6f2-7c1e-7b3a-9f00-1d2e3f405163",
            "correlation_id": "6f1c2b9e-3a4d-4e5f-8a6b-7c8d9e0f1a2b",
            "submitted_by": "8d7c6b5a-4f3e-4d2c-9b1a-0f9e8d7c6b5a",
        },
    }
    command.update(changes)
    if "payload_hash" not in changes:
        try:
            command["payload_hash"] = canonical.command_hash(command)[1]
        except (canonical.CanonicalError, KeyError, TypeError):
            command["payload_hash"] = "sha256:" + "0" * 64
    return command


class CommandEnvelopeTests(unittest.TestCase):
    def test_valid_command(self):
        command = valid_command()
        request = cr.parse_command(command)
        self.assertEqual(request.key, command["key"])
        self.assertEqual(request.generation, 1)
        self.assertEqual(request.payload_hash, command["payload_hash"])
        self.assertEqual(request.canonical_text, canonical.command_hash(command)[0])
        top = cr.parse_command(valid_command(generation=2**53 - 1))
        self.assertEqual(top.generation, 2**53 - 1)

    def test_hash_excludes_delivery_members(self):
        first = valid_command()
        second = valid_command(key="0190a6f2-7c1e-7b3a-9f00-1d2e3f4051ab", generation=7)
        self.assertEqual(first["payload_hash"], second["payload_hash"])
        moved = valid_command(site="NXT-B1")
        self.assertNotEqual(first["payload_hash"], moved["payload_hash"])

    def test_malformed_envelopes_are_invalid(self):
        good = valid_command()
        cases = {
            "not an object": "command",
            "unknown member": dict(good, extra=1),
            "missing member": {k: v for k, v in good.items() if k != "origin"},
            "schema": valid_command(schema="neuradix.erpnext.command_request.v2"),
            "version": valid_command(contract_version="0.3.0-draft"),
            "uppercase key": valid_command(key=good["key"].upper()),
            "nil key": valid_command(key="00000000-0000-0000-0000-000000000000"),
            "unhyphenated key": valid_command(key=good["key"].replace("-", "")),
            "generation zero": valid_command(generation=0),
            "generation too big": valid_command(generation=2**53),
            "generation text": valid_command(generation="1"),
            "generation bool": valid_command(generation=True),
            "generation float": valid_command(generation=1.0),
            "site": valid_command(site="nxt-a1"),
            "command type": valid_command(command_type="Neuradix.Test"),
            "single segment type": valid_command(command_type="synthetic"),
            "payload schema version": valid_command(payload_schema="neuradix.test.x.v0"),
            "payload not object": valid_command(payload=["a"]),
            "payload float": valid_command(payload={"q": 1.5}),
            "payload too large": valid_command(payload={"m": "x" * (16 * 1024)}),
            "origin extra": valid_command(origin=dict(good["origin"], other=good["key"])),
            "origin not uuid": valid_command(origin=dict(good["origin"], command_id="x")),
            "hash format": dict(good, payload_hash="sha256:" + "A" * 64),
            "hash missing prefix": dict(good, payload_hash=good["payload_hash"][7:]),
        }
        for label, command in cases.items():
            with self.subTest(case=label), self.assertRaises(InvalidCommand):
                cr.parse_command(command)

    def test_recomputed_hash_must_match(self):
        command = valid_command()
        tampered = copy.deepcopy(command)
        tampered["payload"]["marker"] = "other"
        with self.assertRaises(PayloadHashMismatch):
            cr.parse_command(tampered)
        with self.assertRaises(PayloadHashMismatch):
            cr.parse_command(dict(command, payload_hash="sha256:" + "0" * 64))

    def test_largest_payload_is_accepted(self):
        overhead = len(canonical.canonical_json({"m": ""}).encode())
        payload = {"m": "x" * (16 * 1024 - overhead)}
        cr.parse_command(valid_command(payload=payload))

    def test_operation_results_are_bounded(self):
        self.assertEqual(cr.operation_result_text({"todo": "abc"}), '{"todo":"abc"}')
        for bad in ([], {"x": 1.5}, {"x": "y" * 4096}):
            with self.subTest(result=bad), self.assertRaises(cr.InvalidOperationResult):
                cr.operation_result_text(bad)
        refs = [{"doctype": "ToDo", "name": "abc"}]
        self.assertEqual(cr.native_refs_text(refs), '[{"doctype":"ToDo","name":"abc"}]')
        self.assertEqual(cr.native_refs_text([]), "[]")
        for bad in ([{"doctype": "ToDo"}], [{"doctype": "", "name": "a"}], "x", [refs[0]] * 65):
            with self.subTest(refs=bad), self.assertRaises(cr.InvalidOperationResult):
                cr.native_refs_text(bad)
        self.assertEqual(cr.rejection_code("synthetic_rejected"), "synthetic_rejected")
        for bad in ("Synthetic", "", "a" * 65, None):
            with self.subTest(code=bad), self.assertRaises(cr.InvalidOperationResult):
                cr.rejection_code(bad)


if __name__ == "__main__":
    unittest.main()
