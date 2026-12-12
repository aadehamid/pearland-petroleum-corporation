"""Historical receipts and authority are independent of publication and authentication."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from generators.unit5a_observable_query import (
    ObservableAccessError, Unit5AObservableReader, issue_principal_session_token,
)
from generators.unit5a_v2_domain_bundle import build_unit5a_v2_bundle, verify_unit5a_v2_bundle

AT = "2028-03-15T00:00:00Z"
LATER = "2028-03-16T00:00:00Z"
PRINCIPAL = "principal-tar-planner"


class TestDatedAccess(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        td = tempfile.TemporaryDirectory()
        cls.addClassCleanup(td.cleanup)
        cls.bundle = Path(td.name)
        build_unit5a_v2_bundle(cls.bundle)
        cls.verified = verify_unit5a_v2_bundle(cls.bundle)

    def read(self, dataset="schedule", *, when=AT, principal=PRINCIPAL, access=None, **kw):
        # Only the PPC issuer can change the history in the verified snapshot.
        data = self.verified if access is None else {**self.verified, "access_history": access}
        with patch("generators.unit5a_observable_query.verify_unit5a_v2_bundle", return_value=data):
            reader = Unit5AObservableReader(self.bundle, session_secret=self.id(), **kw)
        return reader.query(
            session_token=issue_principal_session_token(principal, secret=self.id()), requested_role="Planner",
            unit_id="5A", schema="historian" if dataset == "ot" else "evidence", dataset=dataset, as_of_utc=when,
        )

    def test_static_or_missing_permissions_do_not_backdate_a_role(self):
        for grants in ({}, {"future-planner": frozenset({"Planner"})}, {"future-planner": []}):
            with self.assertRaises(ObservableAccessError):
                self.read(principal="future-planner", principal_grants=grants)

    def test_grants_must_be_known_and_effective_and_denial_wins(self):
        base, = self.verified["access_history"]["grants"][PRINCIPAL]
        original = self.read()
        self.assertIn("header", {r["_section"] for r in original})
        for patch_row in ({"recorded_at_utc": LATER}, {"start_utc": LATER}):
            grants = {PRINCIPAL: [{**base, **patch_row}]}
            with self.assertRaises(ObservableAccessError):
                self.read(principal_grants=grants)
            self.assertEqual(original, self.read(when=LATER, principal_grants=grants))
        self.assertEqual(original, self.read(principal_grants={PRINCIPAL: [{**base, "end_utc": LATER}]}))
        denied = {**base, "effect": "deny", "start_utc": AT, "end_utc": LATER}
        for history in ([denied, base], [base, denied], [{**base, "end_utc": AT}], [{"role": "Planner"}]):
            with self.assertRaises(ObservableAccessError):
                self.read(principal_grants={PRINCIPAL: history})
        self.assertEqual(original, self.read(when=LATER, principal_grants={PRINCIPAL: [denied, base]}))
        future_denial = {**denied, "recorded_at_utc": LATER}
        self.assertEqual(original, self.read(principal_grants={PRINCIPAL: [base, future_denial]}))

    def test_context_and_instant_are_part_of_the_authorization(self):
        for field in ("release", "scope", "channel", "purpose", "label", "branch"):
            access = deepcopy(self.verified["access_history"])
            access["context"][field] = "elsewhere"
            with self.assertRaises(ObservableAccessError):
                self.read(access=access)
        for cutoff in ("bad", "2028-03-16T00:00:00", ""):
            with self.assertRaises(ObservableAccessError):
                self.read(when=cutoff)
        self.assertEqual(self.read(), self.read(when="2028-03-14T19:00:00-05:00"))

    def test_each_recipient_needs_delivery_even_when_others_already_have_it(self):
        for dataset in ("ot", "erp", "schedule", "people"):
            access = deepcopy(self.verified["access_history"])
            for issue in access["deliveries"][dataset].values():
                issue["receipts"].pop("Planner", None)
            self.assertTrue(self.read(dataset, when="2028-04-01T00:00:00Z"))
            self.assertEqual([], self.read(dataset, access=access, when="2028-04-01T00:00:00Z"))
        access = deepcopy(self.verified["access_history"])
        issue = access["deliveries"]["schedule"][AT]
        receipt = issue["receipts"]["Planner"]
        for invalid in ({"available_at_utc": "2028-03-14T23:59:59Z"}, {"receipt_id": ""},
                        {"available_at_utc": LATER}, {"available_at_utc": "bad"}):
            issue["receipts"]["Planner"] = {**receipt, **invalid}
            self.assertEqual(["economics"], [r["_section"] for r in self.read(access=access)])
        issue["receipts"]["Planner"] = {**receipt, "available_at_utc": LATER}
        self.assertEqual(self.read(), self.read(when=LATER, access=access))

    def test_manifest_cannot_be_resigned_with_a_new_role_or_receipt(self):
        from shutil import copytree

        with tempfile.TemporaryDirectory() as tmp:
            target = copytree(self.bundle, Path(tmp) / "changed")
            path = target / "bundle_manifest.json"
            obj = json.loads(path.read_bytes())
            obj["access_history"]["grants"]["future-planner"] = obj["access_history"]["grants"][PRINCIPAL]
            path.write_text(json.dumps(obj))
            with self.assertRaises(ValueError):
                verify_unit5a_v2_bundle(target)
