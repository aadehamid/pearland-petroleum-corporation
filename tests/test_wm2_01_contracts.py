"""World Model v2 clocks, closed-key schemas, consumer views and R2 prefixes (issue 264).

Properties ``WM2-CAL-01`` and ``WM2-SCH-01``. The references are a hand-worked Chicago
transition table, golden valid and invalid records, and the key sets of the frozen J29 module.
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import unittest
from zoneinfo import ZoneInfo

from hypothesis import given, settings, strategies as st
import yaml

from evaluations import j29_customer_delivery as j29
from evaluations import v2_r2_prefix_map as prefixes
from integration.v2 import clocks, contracts

ROOT = Path(__file__).resolve().parents[1]
DST = json.loads((ROOT / "fixtures/golden/wm2_chicago_dst_transitions.json").read_text(encoding="utf-8"))
VECTORS = json.loads((ROOT / "fixtures/golden/wm2_schema_vectors.json").read_text(encoding="utf-8"))
CHICAGO = ZoneInfo("America/Chicago")
MICRO = timedelta(microseconds=1)
INSTANTS = st.datetimes(min_value=datetime(2007, 1, 1), max_value=datetime(2099, 12, 31))

FROZEN_SHA256 = {
    "docs/adr/0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md":
        "6b3cfd488e60e003d10206594a576c7c234a994a2a9e6590b7ce0d0ef382f3e4",
    "schemas/action_authorization.schema.json": "3c43a4106ca382e33c451aedbcbc6e377eff0538ddf9e98ececdb3cc54882e71",
    "schemas/action_proposal.schema.json": "1449a5503b9bba7bd23c96f0599c72f98d07de2af959161dbafadc56ec79bf7e",
    "schemas/action_receipt.schema.json": "93e14a0662440c6c641421e762b4bfeeda8d7410a11f5081c639328a1c51873e",
    "schemas/inbox_receipt.schema.json": "d3506caf37f8807ed9a8a26e6e4fe1fca05f6d88340c9b67b7f85e7db682fcb6",
    "schemas/model_run.schema.json": "a861f049d0180781d4080c89e286e46c4a0afe74096af0b74f60a17a9e647117",
    "schemas/outbox_entry.schema.json": "c76a06fbaf052bda0f2f334434d1793ebbc91cf456cc5604f930622c541cf23a",
    "schemas/policy_thresholds.yaml": "04e60f0da96265248d7aad8cc9de53969bfb659d77d1a00cdb5fb9860dac4f62",
    "schemas/provisional_adapter_manifest.schema.json": "3c8ab49ab413d9892f02209aeb6d4b515174dd5e7f92a8134031561180119071",
    "schemas/release_manifest.schema.json": "12a125085ab27870bf8e1154a42e6d6b7946b06ae21cca55e57d4ab24e812129",
    "schemas/runtime_freeze.yaml": "50567912068400a4667557ad0163a8a89c0828b89f6b557708c6a014356d872e",
    "schemas/scenario_case.schema.json": "d80280bce8c4ae07f84052111686c4430f50a369daf846514208c5361b56de34",
    "schemas/source_event.schema.json": "1f1dc548bab0b9ad99e33935010348efc001267ebd2cf18086f695c7f71120a6",
    "schemas/tool_request.schema.json": "b918595243c3cb13abd86e059d8b1cfd42eb0b51f806a579989ec1c7fcbeccec",
    "schemas/tool_response.schema.json": "502c56b93ec707fcda6fc6dd2b7a32d81b7eaf88854eeb84d8939e2fa4270c0f",
    "schemas/world_export_bundle.schema.json": "4eb3b82af79d1f694c94535f5561d8b1d0e4b22836932aed61a4858a01dc6c57",
    "evaluations/j29_customer_delivery.py": "ab51135e0965ff199f95b4c99437ac60b224b9a7367f071008e6a21afa14c5c0",
}
BACKCASTING_SCOPE_KEYS = frozenset({
    "contract", "classification", "world", "site", "branch", "period", "order", "purpose", "commodity",
    "terminal", "customer", "basis", "currency", "producer_commit", "evidence_commit",
})
BACKCASTING_CONTRACT_KEYS = frozenset({
    "id", "at", "recorded", "delivered", "due", "bbl", "agreed_cents_bbl", "cost_cents_bbl",
    "planned_freight_cents", "title", "seller",
})


def edited(case: dict) -> dict:
    record = copy.deepcopy(VECTORS["valid"][case["schema"]])
    for operation, path, *value in case["edits"]:
        target = record
        for key in path[:-1]:
            target = target[key]
        if operation == "set":
            target[path[-1]] = value[0]
        else:
            del target[path[-1]]
    return record


def string_leaves(node, path=()):
    """Yield the path and value of every string in a record."""
    if isinstance(node, dict):
        for key, child in node.items():
            yield from string_leaves(child, path + (key,))
    elif isinstance(node, list):
        for index, child in enumerate(node):
            yield from string_leaves(child, path + (index,))
    elif isinstance(node, str):
        yield path, node


def with_value(record: dict, path: tuple, value) -> dict:
    changed = copy.deepcopy(record)
    target = changed
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return changed


def object_schemas(node, path="#"):
    """Yield every subschema that describes a JSON object, with named properties or as a map."""
    if isinstance(node, dict):
        if node.get("type") == "object":
            yield path, node
        for key, child in node.items():
            if key != "x-ppc-projections":
                yield from object_schemas(child, f"{path}/{key}")
    elif isinstance(node, list):
        for index, child in enumerate(node):
            yield from object_schemas(child, f"{path}/{index}")


class FrozenArtifacts(unittest.TestCase):
    def test_v1_schemas_and_adr_0069_are_byte_identical(self):
        for name, expected in FROZEN_SHA256.items():
            with self.subTest(file=name):
                self.assertEqual(hashlib.sha256((ROOT / name).read_bytes()).hexdigest(), expected)
        tracked = {
            path.relative_to(ROOT).as_posix() for path in (ROOT / "schemas").iterdir()
            if path.is_file() and path.name != ".gitkeep"
        }
        self.assertEqual(tracked, {name for name in FROZEN_SHA256 if name.startswith("schemas/")})


class ChicagoCalendar(unittest.TestCase):
    def test_hand_table_instants_project_and_round_trip(self):
        for row in DST["instants"]:
            with self.subTest(utc=row["utc"]):
                shown = clocks.project_chicago(row["utc"])
                self.assertEqual((shown.local, shown.fold), (row["local"], row["fold"]))
                self.assertEqual(clocks.parse_chicago(row["local"]), (row["utc"], row["fold"]))

    def test_repeated_hour_carries_fold_one_and_the_standard_offset(self):
        repeated = [row for row in DST["instants"] if row["fold"] == 1]
        self.assertEqual(len(repeated), 4)
        for row in repeated:
            self.assertTrue(row["local"].endswith("-06:00"))
            self.assertEqual(clocks.project_chicago(row["utc"]).fold, 1)
            first = clocks.format_utc_z(clocks.parse_utc_z(row["utc"]) - timedelta(hours=1))
            earlier = clocks.project_chicago(first)
            self.assertEqual((earlier.local[:26], earlier.fold, earlier.utc_offset),
                             (row["local"][:26], 0, "-05:00"))

    def test_transition_days_last_23_or_25_hours(self):
        self.assertEqual([row["local_date"] for row in DST["transitions"]],
                         ["2025-11-02", "2026-03-08", "2026-11-01", "2027-03-14", "2027-11-07", "2028-03-12"])
        for row in DST["transitions"]:
            with self.subTest(day=row["local_date"]):
                year, month, day = (int(part) for part in row["local_date"].split("-"))
                start, end = clocks.chicago_dst_window_utc(year)
                kind = "spring_forward" if row["kind"] == "spring_forward" else "fall_back"
                self.assertEqual(clocks.format_utc_z(start if kind == "spring_forward" else end),
                                 row["transition_utc"])
                opening = "-06:00" if kind == "spring_forward" else "-05:00"
                closing = "-05:00" if kind == "spring_forward" else "-06:00"
                next_day = datetime(year, month, day) + timedelta(days=1)
                first, _ = clocks.parse_chicago(f"{row['local_date']}T00:00:00.000000{opening}")
                last, _ = clocks.parse_chicago(f"{next_day:%Y-%m-%d}T00:00:00.000000{closing}")
                length = clocks.utc_z_to_micros(last) - clocks.utc_z_to_micros(first)
                self.assertEqual(length, row["day_length_hours"] * 3_600_000_000)

    def test_local_values_with_an_offset_not_in_force_are_rejected(self):
        for row in DST["local_values_not_in_force"]:
            with self.subTest(local=row["local"]), self.assertRaises(ValueError):
                clocks.parse_chicago(row["local"])

    def test_every_hour_from_2025_to_2028_agrees_with_the_zone_database(self):
        instant = datetime(2025, 10, 1, tzinfo=timezone.utc)
        end = datetime(2028, 4, 1, tzinfo=timezone.utc)
        while instant < end:
            for probe in (instant - MICRO, instant):
                shown = clocks.project_chicago(clocks.format_utc_z(probe))
                local = probe.astimezone(CHICAGO)
                self.assertEqual(shown.local, local.isoformat(timespec="microseconds"))
                self.assertEqual(shown.fold, local.fold)
            instant += timedelta(hours=1)

    @settings(max_examples=300, deadline=None)
    @given(INSTANTS)
    def test_any_instant_agrees_with_the_zone_database_and_round_trips(self, instant):
        instant = instant.replace(tzinfo=timezone.utc)
        text = clocks.format_utc_z(instant)
        shown = clocks.project_chicago(text)
        local = instant.astimezone(CHICAGO)
        self.assertEqual((shown.local, shown.fold), (local.isoformat(timespec="microseconds"), local.fold))
        self.assertEqual(clocks.parse_chicago(shown.local), (text, shown.fold))

    def test_only_utc_z_with_microseconds_is_a_timestamp(self):
        self.assertEqual(clocks.format_utc_z(clocks.parse_utc_z("2026-06-15T12:00:00.000001Z")),
                         "2026-06-15T12:00:00.000001Z")
        for text in ("2026-06-15T12:00:00Z", "2026-06-15T12:00:00.000000", "2026-06-15T12:00:00.000000+00:00",
                     "2026-06-15T07:00:00.000000-05:00", "2026-06-15 12:00:00.000000Z",
                     "2026-06-15T24:00:00.000000Z", "2026-02-30T12:00:00.000000Z",
                     "2026-06-15T12:00:00.000000Z\n", "2026-06-15T12:00:60.000000Z", "", None, 0):
            with self.subTest(text=text), self.assertRaises(ValueError):
                clocks.parse_utc_z(text)


class CutoffRule(unittest.TestCase):
    DELIVERED = "2026-06-15T12:00:30.000000Z"
    INGESTED = "2026-06-15T12:01:30.000000Z"

    def test_a_record_ingested_exactly_at_the_cutoff_is_visible(self):
        self.assertTrue(clocks.visible_at_cutoff_micros(100, 100))
        self.assertFalse(clocks.visible_at_cutoff_micros(101, 100))
        self.assertEqual(clocks.classify_visibility(self.DELIVERED, self.INGESTED, self.INGESTED), clocks.VISIBLE)

    def test_the_sixty_seconds_between_delivery_and_ingest_are_excluded(self):
        for cutoff, expected in (
            ("2026-06-15T12:00:29.999999Z", clocks.NOT_DELIVERED),
            ("2026-06-15T12:00:30.000000Z", clocks.DELIVERED_NOT_INGESTED),
            ("2026-06-15T12:01:00.000000Z", clocks.DELIVERED_NOT_INGESTED),
            ("2026-06-15T12:01:29.999999Z", clocks.DELIVERED_NOT_INGESTED),
            ("2026-06-15T12:01:30.000000Z", clocks.VISIBLE),
            ("2026-06-15T12:01:30.000001Z", clocks.VISIBLE),
        ):
            with self.subTest(cutoff=cutoff):
                self.assertEqual(clocks.classify_visibility(self.DELIVERED, self.INGESTED, cutoff), expected)

    def test_a_stage_that_has_not_happened_hides_the_record(self):
        late = "2026-06-16T00:00:00.000000Z"
        self.assertEqual(clocks.classify_visibility(None, None, late), clocks.NOT_DELIVERED)
        self.assertEqual(clocks.classify_visibility(self.DELIVERED, None, late), clocks.DELIVERED_NOT_INGESTED)

    def test_an_impossible_stage_order_is_refused(self):
        with self.assertRaises(ValueError):
            clocks.classify_visibility_micros(10, 9, 10)
        with self.assertRaises(ValueError):
            clocks.classify_visibility(None, self.INGESTED, self.INGESTED)

    def test_the_audit_window_is_sixty_seconds_inclusive(self):
        self.assertTrue(clocks.ingest_lag_within_audit_micros(0, 60_000_000))
        self.assertFalse(clocks.ingest_lag_within_audit_micros(0, 60_000_001))
        self.assertFalse(clocks.ingest_lag_within_audit_micros(1, 0))

    @given(st.integers(), st.integers(min_value=0), st.integers())
    def test_exactly_one_class_holds_and_visibility_follows_ingest(self, delivered, lag, cutoff):
        ingested = delivered + lag
        result = clocks.classify_visibility_micros(delivered, ingested, cutoff)
        self.assertEqual(result == clocks.VISIBLE, ingested <= cutoff)
        self.assertEqual(result == clocks.DELIVERED_NOT_INGESTED, delivered <= cutoff < ingested)
        self.assertEqual(result == clocks.NOT_DELIVERED, cutoff < delivered)


class ClosedKeySchemas(unittest.TestCase):
    def test_every_golden_valid_record_is_accepted(self):
        self.assertEqual(set(VECTORS["valid"]), set(contracts.SCHEMA_NAMES))
        for name, record in VECTORS["valid"].items():
            with self.subTest(schema=name):
                self.assertEqual(contracts.problems(name, record), [])

    def test_a_current_revision_may_leave_its_end_of_validity_open(self):
        record = copy.deepcopy(VECTORS["valid"]["canonical_superset"])
        record["artifact"].update(revision_status="CURRENT", effective_to_utc=None)
        self.assertEqual(contracts.problems("canonical_superset", record), [])
        for optional in ("contract", "artifact", "authority", "site_projection"):
            del record[optional]
        self.assertEqual(contracts.problems("canonical_superset", record), [])

    def test_every_golden_invalid_record_is_rejected_for_the_stated_reason(self):
        self.assertGreaterEqual(len(VECTORS["invalid"]), 50)
        self.assertEqual({case["schema"] for case in VECTORS["invalid"]}, set(contracts.SCHEMA_NAMES))
        self.assertEqual(len({case["id"] for case in VECTORS["invalid"]}), len(VECTORS["invalid"]))
        for case in VECTORS["invalid"]:
            with self.subTest(case=case["id"]):
                found = contracts.problems(case["schema"], edited(case))
                self.assertTrue(any(case["expect"] in text for text in found), found)

    def test_every_object_is_closed_and_every_record_clock_ends_in_utc(self):
        """An object lists its keys, or it is a map whose keys follow a closed rule.

        The only timestamps that are not UTC are the derived Chicago values, and they live only
        in the ``local`` field under ``site_projection``.
        """
        utc = "common.schema.json#/$defs/utc_z_timestamp"
        chicago = "common.schema.json#/$defs/chicago_timestamp"
        maps = []
        for name in contracts.SCHEMA_NAMES:
            objects = list(object_schemas(contracts.load_schema(name)))
            self.assertTrue(objects)
            for path, schema in objects:
                with self.subTest(schema=name, path=path):
                    if "properties" in schema:
                        self.assertIs(schema.get("additionalProperties"), False)
                    else:
                        maps.append(f"{name}{path}")
                        self.assertIsInstance(schema.get("additionalProperties"), dict)
                        self.assertTrue({"pattern", "$ref"} & set(schema.get("propertyNames", {})), "open map keys")
                    for key, child in schema.get("properties", {}).items():
                        text = json.dumps(child)
                        self.assertEqual(utc in text, key.endswith("_utc"), key)
                        if chicago in text:
                            self.assertIn(key, ("local", "clocks"), key)
        self.assertEqual(maps, ["canonical_superset#/$defs/site_projection/properties/clocks",
                                "action_proposal#/properties/expected_source_revisions",
                                "action_receipt#/properties/source_revisions"])

    def test_a_map_accepts_only_registered_keys(self):
        for name, path, key in (
            ("action_proposal", ("expected_source_revisions",), "sap"),
            ("action_proposal", ("expected_source_revisions",), "executed_at"),
            ("action_receipt", ("source_revisions",), "sap"),
            ("canonical_superset", ("site_projection", "clocks"), "event.effective_at"),
            ("canonical_superset", ("site_projection", "clocks"), "unknown.effective_at_chicago"),
        ):
            with self.subTest(schema=name, key=key):
                record = copy.deepcopy(VECTORS["valid"][name])
                target = record
                for part in path:
                    target = target[part]
                target[key] = copy.deepcopy(next(iter(target.values())))
                self.assertTrue(contracts.problems(name, record), f"unregistered map key {key!r} accepted")

    def test_no_text_field_accepts_a_newline_or_an_outer_space(self):
        """In Python ``$`` also matches before a final newline, so each pattern ends with a lookahead."""
        checked = 0
        for name, valid in VECTORS["valid"].items():
            for path, value in string_leaves(valid):
                for spelled in (value + "\n", value + " ", " " + value, value + "\r\n"):
                    with self.subTest(schema=name, path=path, spelled=spelled):
                        found = contracts.problems(name, with_value(valid, path, spelled))
                        self.assertTrue(found, f"padded text accepted at {path}")
                        checked += 1
        self.assertGreater(checked, 300)

    def test_the_schema_alone_rejects_what_is_not_a_utc_z_timestamp(self):
        from jsonschema import Draft202012Validator

        stamp = Draft202012Validator(contracts.load_schema("common")["$defs"]["utc_z_timestamp"])
        self.assertTrue(stamp.is_valid("2026-06-15T12:00:00.000000Z"))
        for text in ("2026-06-15T12:00:00.000000", "2026-06-15T12:00:00.000000+00:00",
                     "2026-06-15T07:00:00.000000-05:00", "2026-06-15T12:00:00Z", "2026-06-15T12:00:00.000000Z\n"):
            with self.subTest(text=text):
                self.assertFalse(stamp.is_valid(text), f"the schema alone accepted {text!r}")

    def test_an_instant_the_chicago_rule_does_not_cover_is_rejected(self):
        """Such an instant cannot be shown in site time, so no derived value could be checked."""
        valid = VECTORS["valid"]["canonical_superset"]
        for stamp in ("2006-06-15T12:00:00.000000Z", "9999-06-15T12:00:00.000000Z", "0001-01-01T00:00:00.000000Z"):
            with self.subTest(stamp=stamp):
                record = with_value(valid, ("event", "effective_at_utc"), stamp)
                record["site_projection"]["clocks"]["event.effective_at_chicago"] = {
                    "local": "2026-02-30T07:00:00.000000-05:00", "fold": 1}
                found = contracts.problems("canonical_superset", record)
                self.assertTrue(any(text.startswith("event.effective_at_utc: ") for text in found),
                                f"uncovered instant {stamp} accepted: {found}")
                with self.assertRaises(ValueError):
                    contracts.project("j29_contract", with_value(valid, ("contract", "recorded_at_utc"), stamp))
                proposal = with_value(VECTORS["valid"]["action_proposal"], ("knowledge_cutoff_utc",), stamp)
                self.assertTrue(contracts.problems("action_proposal", proposal))

    def test_a_caller_cannot_change_the_schema_the_validator_uses(self):
        schema = contracts.load_schema("canonical_superset")
        schema["x-ppc-projections"].clear()
        schema["$defs"]["scope"]["additionalProperties"] = True
        self.assertEqual(len(contracts.projection_names()), 4)
        record = with_value(VECTORS["valid"]["canonical_superset"], ("scope", "unreviewed_key"), "x")
        self.assertTrue(contracts.problems("canonical_superset", record))

    def test_clocks_of_one_record_are_in_order(self):
        proposal = VECTORS["valid"]["action_proposal"]
        for expires in (proposal["knowledge_cutoff_utc"], "2026-01-01T00:00:00.000000Z"):
            with self.subTest(expires=expires):
                found = contracts.problems("action_proposal", {**proposal, "expires_at_utc": expires})
                self.assertTrue(any(text.startswith("expires_at_utc: ") for text in found), found)
        outbox = VECTORS["valid"]["outbox_entry"]
        early = {**outbox, "published_at_utc": "2026-01-01T00:00:00.000000Z"}
        self.assertIn("published_at_utc: earlier than created_at_utc", contracts.problems("outbox_entry", early))
        same_instant = {**outbox, "published_at_utc": outbox["created_at_utc"]}
        self.assertEqual(contracts.problems("outbox_entry", same_instant), [])

    def test_unknown_schema_names_and_non_objects_are_refused(self):
        with self.assertRaises(ValueError):
            contracts.problems("source_event", {})
        for record in (None, [], "text", 3):
            self.assertTrue(contracts.problems("outbox_entry", record))

    @settings(max_examples=120, deadline=None)
    @given(st.sampled_from(sorted(contracts.SCHEMA_NAMES)), st.data(),
           st.text(alphabet="abcdefghijklmnopqrstuvwxyz_", min_size=1, max_size=12))
    def test_an_unknown_key_anywhere_in_a_closed_object_is_rejected(self, name, data, key):
        record = copy.deepcopy(VECTORS["valid"][name])
        closed = [record]
        if name == "canonical_superset":
            closed += [record[part] for part in ("scope", "contract", "event", "artifact", "authority",
                                                 "site_projection")]
        elif name == "action_authorization":
            closed.append(record["audit_evidence"])
        target = data.draw(st.sampled_from(closed))
        if key in target:
            return
        target[key] = "x"
        self.assertTrue(contracts.problems(name, record))

    def test_authorization_binds_to_its_proposal(self):
        proposal, authorization = VECTORS["valid"]["action_proposal"], VECTORS["valid"]["action_authorization"]
        self.assertEqual(contracts.authorization_binding_problems(proposal, authorization), [])
        for key, value, expected in (
            ("proposal_payload_digest", "e" * 64, "proposal_payload_digest"),
            ("branch_id", "other", "branch_id"),
            ("proposer_actor_id", "ACTOR-EXAMPLE-OTHER", "proposer_actor_id"),
            ("approver_role", "TAR Manager", "approver_role"),
            ("approver_actor_id", "ACTOR-EXAMPLE-PROPOSER", "the approver is the proposer"),
        ):
            with self.subTest(key=key):
                changed = {**authorization, key: value}
                found = contracts.authorization_binding_problems(proposal, changed)
                self.assertTrue(any(expected in text for text in found), found)
        late = {**authorization, "authorized_at_utc": proposal["expires_at_utc"],
                "authorization_expiry_utc": "2026-06-15T19:00:00.000000Z"}
        self.assertIn("authorization.authorized_at_utc: the proposal had expired",
                      contracts.authorization_binding_problems(proposal, late))
        early = {**authorization, "authorized_at_utc": "2026-06-15T00:00:00.000000Z"}
        self.assertIn("authorization.authorized_at_utc: earlier than proposal.knowledge_cutoff_utc",
                      contracts.authorization_binding_problems(proposal, early))
        # The approver may act for another assignment than the proposer does (ADR-0093).
        delegated = {**authorization, "acting_for_assignment_id": "ASSIGNMENT-EXAMPLE-2"}
        self.assertEqual(contracts.authorization_binding_problems(proposal, delegated), [])

    def test_an_approver_cannot_pass_as_someone_else_by_spelling(self):
        proposal, authorization = VECTORS["valid"]["action_proposal"], VECTORS["valid"]["action_authorization"]
        proposer = proposal["proposer_actor_id"]
        self.assertNotEqual(proposer, proposer.lower())
        for spelled in (proposer, proposer.lower(), proposer.swapcase()):
            with self.subTest(spelled=spelled):
                changed = {**authorization, "approver_actor_id": spelled}
                self.assertIn("approver_actor_id: the approver is the proposer",
                              contracts.problems("action_authorization", changed), f"self-approval as {spelled!r}")
                self.assertTrue(contracts.authorization_binding_problems(proposal, changed))
        for spelled in (proposer + " ", " " + proposer, proposer + "\n", " ", "\t"):
            with self.subTest(spelled=spelled):
                changed = {**authorization, "approver_actor_id": spelled}
                self.assertTrue(contracts.problems("action_authorization", changed), f"padded actor {spelled!r}")
                self.assertTrue(contracts.authorization_binding_problems(proposal, changed))
        # An authorization that names another proposer cannot hide a self-approval from the binding check.
        disguised = {**authorization, "proposer_actor_id": "ACTOR-EXAMPLE-OTHER", "approver_actor_id": proposer}
        self.assertEqual(contracts.problems("action_authorization", disguised), [])
        self.assertIn("authorization.approver_actor_id: the approver is the proposer of the proposal",
                      contracts.authorization_binding_problems(proposal, disguised))
        self.assertTrue(contracts.same_actor("PER-001", " per-001"))
        self.assertFalse(contracts.same_actor("PER-001", "PER-002"))

    def test_only_an_approval_of_an_approvable_proposal_binds(self):
        proposal, authorization = VECTORS["valid"]["action_proposal"], VECTORS["valid"]["action_authorization"]
        denied = {**authorization, "decision": "DENIED", "denial_reason": "The credit limit is exceeded"}
        self.assertEqual(contracts.problems("action_authorization", denied), [])
        self.assertIn("authorization.decision: a denial approves nothing",
                      contracts.authorization_binding_problems(proposal, denied))
        for changes in ({"authority_class": "PROHIBITED", "status": "POLICY_CHECKED"},
                        {"authority_class": "ESCALATE", "status": "POLICY_CHECKED"},
                        {"status": "DENIED"}, {"status": "EXPIRED"}, {"status": "ESCALATED"}):
            with self.subTest(changes=changes):
                changed = {**proposal, **changes}
                self.assertEqual(contracts.problems("action_proposal", changed), [])
                found = contracts.authorization_binding_problems(changed, authorization)
                self.assertTrue(any(text.endswith("cannot be approved") for text in found), found)

    def test_a_denial_states_its_reason_and_an_approval_has_none(self):
        authorization = VECTORS["valid"]["action_authorization"]
        for changes in ({"decision": "DENIED", "denial_reason": None}, {"decision": "DENIED", "denial_reason": ""},
                        {"decision": "DENIED", "denial_reason": " "},
                        {"decision": "APPROVED", "denial_reason": "The credit limit is exceeded"}):
            with self.subTest(changes=changes):
                self.assertTrue(contracts.problems("action_authorization", {**authorization, **changes}),
                                f"accepted {changes}")
        without = {key: value for key, value in authorization.items() if key != "denial_reason"}
        for decision in ("DENIED", "APPROVED"):
            with self.subTest(omitted=decision):
                self.assertTrue(contracts.problems("action_authorization", {**without, "decision": decision}),
                                f"accepted {decision} without the denial_reason key")


class ConsumerViews(unittest.TestCase):
    RECORD = VECTORS["valid"]["canonical_superset"]

    def test_key_sets_are_derived_and_match_the_consumers(self):
        self.assertEqual(contracts.projection_names(),
                         ("backcasting_contract", "backcasting_scope", "j29_contract", "j29_scope"))
        self.assertEqual(contracts.expected_keys("j29_scope"), j29._SCOPE_KEYS)
        self.assertEqual(contracts.expected_keys("j29_contract"), j29._CONTRACT_KEYS)
        self.assertEqual(contracts.expected_keys("backcasting_scope"), BACKCASTING_SCOPE_KEYS)
        self.assertEqual(contracts.expected_keys("backcasting_contract"), BACKCASTING_CONTRACT_KEYS)
        scope = contracts.load_schema("canonical_superset")["$defs"]["scope"]
        self.assertEqual(set(scope["required"]), set(scope["properties"]))
        self.assertEqual(set(scope["properties"]), BACKCASTING_SCOPE_KEYS)

    def test_views_are_read_only_and_closed(self):
        for name in contracts.projection_names():
            with self.subTest(view=name):
                view = contracts.project(name, self.RECORD)
                self.assertEqual(set(view), contracts.expected_keys(name))
                with self.assertRaises(TypeError):
                    view["extra"] = 1
                with self.assertRaises(TypeError):
                    del view[next(iter(view))]

    def test_contract_times_are_chicago_wall_times_the_frozen_j29_parser_accepts(self):
        view = contracts.project("j29_contract", self.RECORD)
        self.assertEqual(view["at"], "2026-06-01T09:00:00-05:00")
        self.assertEqual(view["due"], "2026-06-20T17:00:00-05:00")
        for key in ("at", "recorded", "delivered", "due"):
            parsed = datetime.fromisoformat(view[key])
            self.assertEqual(parsed.astimezone(CHICAGO).isoformat(), view[key])
            source = self.RECORD["contract"][
                {"at": "effective_at_utc", "recorded": "recorded_at_utc", "delivered": "delivered_at_utc",
                 "due": "due_at_utc"}[key]]
            self.assertEqual(parsed.astimezone(timezone.utc), clocks.parse_utc_z(source))

    def test_a_view_refuses_an_invalid_record_a_missing_section_and_lost_precision(self):
        broken = copy.deepcopy(self.RECORD)
        broken["scope"]["region"] = "gulf"
        with self.assertRaises(ValueError):
            contracts.project("j29_scope", broken)
        without = {key: value for key, value in self.RECORD.items() if key != "contract"}
        with self.assertRaises(ValueError):
            contracts.project("j29_contract", without)
        precise = copy.deepcopy(self.RECORD)
        precise["contract"]["due_at_utc"] = "2026-06-20T22:00:00.000001Z"
        with self.assertRaises(ValueError):
            contracts.project("backcasting_contract", precise)
        with self.assertRaises(ValueError):
            contracts.expected_keys("unknown")


class R2Prefixes(unittest.TestCase):
    MAP = yaml.safe_load((ROOT / "infra/r2/r2_prefix_map.yaml").read_text(encoding="utf-8"))

    def test_the_committed_map_matches_adr_0096_and_keeps_v1(self):
        self.assertEqual(prefixes.prefix_map_problems(self.MAP), [])
        hidden = self.MAP["buckets"]["hidden_truth"]["prefixes"]
        v2 = {key: value for key, value in hidden.items() if key.startswith("v2_")}
        self.assertEqual(len(v2), 5)
        for value in v2.values():
            self.assertTrue(value.startswith("evaluation/hidden/v2/"))
        self.assertEqual(self.MAP["buckets"]["hidden_truth"]["bucket_name"], "pearland-petroleum-hidden")

    def test_a_hidden_v2_prefix_outside_its_root_is_reported(self):
        for prefix, expected in (
            ("evaluation/hidden/v2/priors/", True), ("evaluation/hidden/v2/cache/kimi_v2/", True),
            ("evaluation/hidden/priors/", False), ("evaluation/hidden/v2", False),
            ("evaluation/hidden/v2/../priors/", False), ("evaluation/hidden/v2x/priors/", False),
            ("cache/kimi_v2/", False), ("/evaluation/hidden/v2/priors/", False), (None, False),
        ):
            with self.subTest(prefix=prefix):
                self.assertEqual(prefixes.hidden_v2_prefix_ok(prefix), expected)
        for key, value in (("v2_priors", "evaluation/hidden/priors/"), ("v2_scoring_keys", "scoring_keys/"),
                           ("v2_kimi_cache", "evaluation/hidden/v2/../cache/")):
            changed = copy.deepcopy(self.MAP)
            changed["buckets"]["hidden_truth"]["prefixes"][key] = value
            with self.subTest(key=key):
                self.assertTrue(any(f"hidden_truth.{key}" in text for text in prefixes.prefix_map_problems(changed)))

    def test_changed_v1_prefixes_new_prefixes_and_leaks_are_reported(self):
        for bucket, key, value, expected in (
            ("operational", "raw_documents", "raw/docs/", "v1 prefix changed"),
            ("hidden_truth", "probe", "evaluation/hidden/probe/", "v1 prefix changed"),
            ("operational", "v2_scratch", "scratch/v2/", "not a reviewed prefix"),
            ("operational", "v2_kimi_cache", "evaluation/hidden/v2/cache/kimi_v2/", "points into the hidden area"),
            ("hidden_truth", "v2_extra", "evaluation/hidden/v2/extra/", "not a reviewed prefix"),
        ):
            changed = copy.deepcopy(self.MAP)
            changed["buckets"][bucket]["prefixes"][key] = value
            with self.subTest(key=key):
                self.assertTrue(any(expected in text for text in prefixes.prefix_map_problems(changed)))
        missing = copy.deepcopy(self.MAP)
        del missing["buckets"]["hidden_truth"]["prefixes"]["v2_priors"]
        self.assertIn("hidden_truth.v2_priors: missing", prefixes.prefix_map_problems(missing))
        self.assertTrue(prefixes.prefix_map_problems({}))

    def test_no_v2_hidden_truth_is_tracked_and_git_ignores_its_folder(self):
        tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT, text=True).split("\0")
        self.assertEqual(prefixes.tracked_hidden_v2_paths(tracked), [])
        self.assertEqual(prefixes.tracked_hidden_v2_paths(["evaluation/hidden/v2/priors/a.json", "docs/a.md"]),
                         ["evaluation/hidden/v2/priors/a.json"])
        self.assertIn("evaluation/hidden/v2/", (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines())

    def test_no_pipeline_file_names_the_hidden_v2_area(self):
        """Every tracked file of the pipeline folders, whatever its type. Only the prefix map may name the area."""
        folders = ("api", "apps", "automation", "generators", "graph", "infra", "integration", "intelligence",
                   "lakehouse", "ot", "policy", "semantic", "source-systems")
        for folder in folders:
            self.assertTrue((ROOT / folder).is_dir(), folder)
        tracked = subprocess.check_output(["git", "ls-files", "-z", "--", *folders], cwd=ROOT, text=True).split("\0")
        scanned = 0
        for name in filter(None, tracked):
            path = ROOT / name
            if name == "infra/r2/r2_prefix_map.yaml" or not path.is_file():
                continue
            scanned += 1
            self.assertNotIn(b"evaluation/hidden/v2", path.read_bytes(), name)
        self.assertGreater(scanned, 100)


if __name__ == "__main__":
    unittest.main()
