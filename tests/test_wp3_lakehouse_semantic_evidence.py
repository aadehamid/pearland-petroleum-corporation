#!/usr/bin/env python3
"""Independent verification tests for WP-3 Delta Lake, Tall KPI Store, Neo4j RDF Projection, and INFO-001 Reader-as-of."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from graph.neo4j.projection_loader import validate_and_project_rdf_to_cypher
from lakehouse.delta.publisher import (
    KPIFactRow,
    build_release_manifest,
    query_delta_readonly_duckdb,
    write_delta_table_idempotent,
)
from lakehouse.delta.reader_as_of import (
    AccessGrant,
    DeliveryReceipt,
    PublicationRecord,
    ReleaseEvent,
    select_reader_as_of,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestWP3LakehouseSemanticEvidence(unittest.TestCase):
    def test_delta_rs_idempotent_write_duckdb_readonly_and_t100_release_manifest(self):
        with tempfile.TemporaryDirectory(prefix="ppc-wp3-delta-") as tmp:
            tbl = Path(tmp) / "kpi_store_facts"
            rows = [
                KPIFactRow(
                    release_id="REL-20260615-01",
                    branch_id="baseline",
                    kpi_name="ULSD Netback CPG",
                    measure_class="KPI",
                    epm_artifact="ontology/kpi_ontology_class_hierarchy.md",
                    value=214.5,
                    unit="cents/gal",
                    parent_kpi=None,
                    effective_at_utc="2026-06-15T08:00:00Z",
                    published_at_utc="2026-06-15T08:15:00Z",
                ).to_dict(),
                KPIFactRow(
                    release_id="REL-20260615-01",
                    branch_id="baseline",
                    kpi_name="Hydrocracker Throughput",
                    measure_class="OPERATIONAL_METRIC",
                    epm_artifact="ontology/kpi_ontology_class_hierarchy.md",
                    value=30000.0,
                    unit="bbl/day",
                    parent_kpi="ULSD Netback CPG",
                    effective_at_utc="2026-06-15T08:00:00Z",
                    published_at_utc="2026-06-15T08:15:00Z",
                ).to_dict(),
            ]
            r1 = write_delta_table_idempotent(tbl, rows, txn_app_id="ppc_kpi_pub", txn_version=1)
            self.assertEqual(r1["status"], "COMMITTED")
            self.assertEqual(r1["row_count"], 2)

            # Re-running the identical (txnAppId, txnVersion) MUST skip cleanly without duplicating rows
            r2 = write_delta_table_idempotent(tbl, rows, txn_app_id="ppc_kpi_pub", txn_version=1)
            self.assertEqual(r2["status"], "IDEMPOTENT_SKIPPED")

            # Read-only DuckDB query over Delta table returns exact 2 rows (zero duplication)
            queried = query_delta_readonly_duckdb(tbl, "branch_id = 'baseline'")
            self.assertEqual(len(queried), 2)
            by_name = {q["kpi_name"]: q for q in queried}
            self.assertEqual(by_name["Hydrocracker Throughput"]["parent_kpi"], "ULSD Netback CPG")

            # Deterministic SHA-256 digest-verified ReleaseManifest + RETRACTED validation
            man = build_release_manifest(
                release_id="REL-20260615-01",
                branch_id="baseline",
                status="PUBLISHED",
                published_at_utc="2026-06-15T08:15:00Z",
                cutoff_utc="2026-06-15T08:15:00Z",
                delta_tables={"kpi_store_facts": r1["delta_version"]},
                kpi_rows=rows,
            )
            man_replay = build_release_manifest(
                release_id="REL-20260615-01",
                branch_id="baseline",
                status="PUBLISHED",
                published_at_utc="2026-06-15T08:15:00Z",
                cutoff_utc="2026-06-15T08:15:00Z",
                delta_tables={"kpi_store_facts": r1["delta_version"]},
                kpi_rows=rows,
            )
            self.assertEqual(man["kpi_row_count"], 2)
            self.assertEqual(len(man["manifest_sha256"]), 64)
            self.assertEqual(man["manifest_sha256"], man_replay["manifest_sha256"])
            with self.assertRaises(ValueError):
                build_release_manifest(
                    release_id="REL-20260615-01",
                    branch_id="baseline",
                    status="RETRACTED",
                    published_at_utc="2026-06-15T11:00:00Z",
                    cutoff_utc="2026-06-15T11:00:00Z",
                    delta_tables={"kpi_store_facts": r1["delta_version"]},
                    kpi_rows=rows,
                    retraction_reason=None,
                )

    def test_info001_reader_as_of_receipts_grants_ordinals_offsets_and_l1_x1_retraction_cutoff(self):
        pubs = [
            PublicationRecord(
                publication_id="S2-P1",
                subject_key="LOT:CRUDE-2026-009",
                branch_id="baseline",
                release_id="S2-L1",
                supersession_ordinal=1,
                effective_at_utc="2026-06-15T08:00:00Z",
                recorded_at_utc="2026-06-15T09:00:00Z",
                published_at_utc="2026-06-15T09:30:00Z",
                allowed_roles=("PLANNER", "OPERATOR"),
                supersedes_publication_id=None,
                payload={"sulfur_wt_pct": 1.60},
            ),
            PublicationRecord(
                publication_id="S2-P2",
                subject_key="LOT:CRUDE-2026-009",
                branch_id="baseline",
                release_id="S2-L2",
                supersession_ordinal=2,
                effective_at_utc="2026-06-15T08:00:00Z",
                recorded_at_utc="2026-06-15T11:20:00Z",
                published_at_utc="2026-06-15T11:30:00Z",
                allowed_roles=("PLANNER",),
                supersedes_publication_id="S2-P1",
                payload={"sulfur_wt_pct": 2.45},
            ),
            # Backdated publication (recorded 15:00 > published 09:30): MUST be ineligible at 10:00
            PublicationRecord(
                publication_id="BACKDATED-1",
                subject_key="LOT:BACKDATED",
                branch_id="baseline",
                release_id="S2-L1",
                supersession_ordinal=1,
                effective_at_utc="2026-06-15T08:00:00Z",
                recorded_at_utc="2026-06-15T15:00:00Z",
                published_at_utc="2026-06-15T09:30:00Z",
                allowed_roles=("PLANNER",),
                supersedes_publication_id=None,
                payload={"sulfur_wt_pct": 9.99},
            ),
        ]
        release_events = [
            ReleaseEvent(
                release_id="S2-L1",
                status="PUBLISHED",
                published_at_utc="2026-06-15T09:30:00Z",
                delivered_at_utc="2026-06-15T09:30:00Z",
                authorized_at_utc="2026-06-15T09:30:00Z",
            ),
            # Retraction X1 effective only once published (11:00), authorized (11:05), AND delivered (11:15)
            ReleaseEvent(
                release_id="S2-L1",
                status="RETRACTED",
                published_at_utc="2026-06-15T11:00:00Z",
                authorized_at_utc="2026-06-15T11:05:00Z",
                delivered_at_utc="2026-06-15T11:15:00Z",
            ),
            ReleaseEvent(
                release_id="S2-L2",
                status="PUBLISHED",
                published_at_utc="2026-06-15T11:30:00Z",
                delivered_at_utc="2026-06-15T11:30:00Z",
                authorized_at_utc="2026-06-15T11:30:00Z",
            ),
        ]
        receipts = [
            DeliveryReceipt("S2-P1", "PLANNER", "portal", "2026-06-15T09:31:00Z"),
            DeliveryReceipt("S2-P1", "OPERATOR", "portal", "2026-06-15T09:31:00Z"),
            DeliveryReceipt("S2-P2", "PLANNER", "portal", "2026-06-15T11:31:00Z"),
            DeliveryReceipt("BACKDATED-1", "PLANNER", "portal", "2026-06-15T09:31:00Z"),
        ]
        grants = [
            AccessGrant("PLANNER", "portal", "operations", "2026-06-15T00:00:00Z", None, "ALLOW", recorded_at_utc="2026-06-15T00:00:00Z"),
            AccessGrant("OPERATOR", "portal", "operations", "2026-06-15T00:00:00Z", None, "ALLOW", recorded_at_utc="2026-06-15T00:00:00Z"),
        ]

        # 1. Unknown subject -> opaque UNRESOLVED (never leaks existence vs ineligible records, PO-08)
        unk = select_reader_as_of(
            subject_key="LOT:NONEXISTENT",
            branch_id="baseline",
            reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T10:00:00Z",
            publications=pubs,
            release_events=release_events,
            receipts=receipts,
            grants=grants,
        )
        self.assertEqual(unk["status"], "UNRESOLVED")
        self.assertIsNone(unk["payload"])

        # 2. DATA-001 §2 L1/X1 cutoff-scoped retraction:
        # At 10:00 AND at 11:14 (before retraction delivery at 11:15), replay RETAINS S2-P1!
        for cutoff in ("2026-06-15T10:00:00Z", "2026-06-15T11:14:00Z"):
            retained = select_reader_as_of(
                subject_key="LOT:CRUDE-2026-009",
                branch_id="baseline",
                reader_role="PLANNER",
                reader_cutoff_utc=cutoff,
                publications=pubs,
                release_events=release_events,
                receipts=receipts,
                grants=grants,
            )
            self.assertEqual(retained["status"], "RESOLVED")
            self.assertEqual(retained["publication_id"], "S2-P1")

        # At 11:15 (retraction published, authorized, AND delivered; S2-P2 not yet published), returns UNRESOLVED
        retracted = select_reader_as_of(
            subject_key="LOT:CRUDE-2026-009",
            branch_id="baseline",
            reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T11:15:00Z",
            publications=pubs,
            release_events=release_events,
            receipts=receipts,
            grants=grants,
        )
        self.assertEqual(retracted["status"], "UNRESOLVED")
        self.assertIsNone(retracted["payload"])

        # At 12:00 (and using timezone-offset ISO string 07:00-05:00 == 12:00Z), PLANNER sees S2-P2
        restated = select_reader_as_of(
            subject_key="LOT:CRUDE-2026-009",
            branch_id="baseline",
            reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T07:00:00-05:00",
            publications=pubs,
            release_events=release_events,
            receipts=receipts,
            grants=grants,
        )
        self.assertEqual(restated["status"], "RESOLVED")
        self.assertEqual(restated["publication_id"], "S2-P2")
        self.assertEqual(restated["payload"]["sulfur_wt_pct"], 2.45)

        # 3. Backdated publication (recorded_at 15:00 > cutoff 10:00) MUST return UNRESOLVED
        backdated = select_reader_as_of(
            subject_key="LOT:BACKDATED",
            branch_id="baseline",
            reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T10:00:00Z",
            publications=pubs,
            release_events=release_events,
            receipts=receipts,
            grants=grants,
        )
        self.assertEqual(backdated["status"], "UNRESOLVED")

        # 4. Missing receipt OR DENY grant OR wrong purpose OR unmapped release MUST fail closed (UNRESOLVED)
        no_rcpt = select_reader_as_of(
            subject_key="LOT:CRUDE-2026-009",
            branch_id="baseline",
            reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T10:00:00Z",
            publications=pubs,
            release_events=release_events,
            receipts=[],
            grants=grants,
        )
        self.assertEqual(no_rcpt["status"], "UNRESOLVED")

        denied = select_reader_as_of(
            subject_key="LOT:CRUDE-2026-009",
            branch_id="baseline",
            reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T10:00:00Z",
            publications=pubs,
            release_events=release_events,
            receipts=receipts,
            grants=grants + [AccessGrant("PLANNER", "portal", "operations", "2026-06-15T00:00:00Z", None, "DENY", recorded_at_utc="2026-06-15T00:00:00Z")],
        )
        self.assertEqual(denied["status"], "UNRESOLVED")

        # Omitted grant recorded_at_utc MUST fail closed (never infer historical permission)
        unrecorded_grant = select_reader_as_of(
            subject_key="LOT:CRUDE-2026-009",
            branch_id="baseline",
            reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T10:00:00Z",
            publications=pubs,
            release_events=release_events,
            receipts=receipts,
            grants=[AccessGrant("PLANNER", "portal", "operations", "2026-06-15T00:00:00Z", None, "ALLOW")],
        )
        self.assertEqual(unrecorded_grant["status"], "UNRESOLVED")

        unmapped_rel = select_reader_as_of(
            subject_key="LOT:CRUDE-2026-009",
            branch_id="baseline",
            reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T10:00:00Z",
            publications=pubs,
            release_events=[],
            receipts=receipts,
            grants=grants,
        )
        self.assertEqual(unmapped_rel["status"], "UNRESOLVED")

        # 5. Forked successor: future fork MUST NOT interfere at 10:00 or leak to unauthorized readers (PO-08),
        # while at 12:00 with receipts for both forked successors it MUST reject with FORKED_SUCCESSOR!
        forked_pubs = [
            pubs[0],
            pubs[1],
            PublicationRecord(
                publication_id="S2-P2-FORK",
                subject_key="LOT:CRUDE-2026-009",
                branch_id="baseline",
                release_id="S2-L2",
                supersession_ordinal=2,
                effective_at_utc="2026-06-15T08:00:00Z",
                recorded_at_utc="2026-06-15T11:25:00Z",
                published_at_utc="2026-06-15T11:35:00Z",
                allowed_roles=("PLANNER",),
                supersedes_publication_id="S2-P1",
                payload={"sulfur_wt_pct": 2.99},
            ),
        ]
        forked_receipts = receipts + [DeliveryReceipt("S2-P2-FORK", "PLANNER", "portal", "2026-06-15T11:36:00Z")]
        # Earlier cutoff (10:00) resolves S2-P1 cleanly (future fork cannot interfere!)
        before_fork = select_reader_as_of(
            subject_key="LOT:CRUDE-2026-009",
            branch_id="baseline",
            reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T10:00:00Z",
            publications=forked_pubs,
            release_events=release_events,
            receipts=forked_receipts,
            grants=grants,
        )
        self.assertEqual(before_fork["status"], "RESOLVED")
        self.assertEqual(before_fork["publication_id"], "S2-P1")
        # Unauthorized reader (grants=[]) gets opaque UNRESOLVED (never leaks FORKED_SUCCESSOR!)
        unauth_fork = select_reader_as_of(
            subject_key="LOT:CRUDE-2026-009",
            branch_id="baseline",
            reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T12:00:00Z",
            publications=forked_pubs,
            release_events=release_events,
            receipts=forked_receipts,
            grants=[],
        )
        self.assertEqual(unauth_fork["status"], "UNRESOLVED")
        # Authorized reader at 12:00 with receipts for both eligible successors rejects the fork
        forked = select_reader_as_of(
            subject_key="LOT:CRUDE-2026-009",
            branch_id="baseline",
            reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T12:00:00Z",
            publications=forked_pubs,
            release_events=release_events,
            receipts=forked_receipts,
            grants=grants,
        )
        self.assertEqual(forked["status"], "REJECTED_CHAIN")
        self.assertEqual(forked["reason"], "FORKED_SUCCESSOR")

        # 6. Malformed AccessGrant.effect MUST raise ValueError (never fail open)
        with self.assertRaises(ValueError):
            AccessGrant("PLANNER", "portal", "operations", "2026-06-15T00:00:00Z", None, "deny")

        # 7. Post-cutoff recorded grant MUST be ineligible at earlier cutoff (PO-08)
        late_grant = select_reader_as_of(
            subject_key="LOT:CRUDE-2026-009",
            branch_id="baseline",
            reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T10:00:00Z",
            publications=pubs,
            release_events=release_events,
            receipts=receipts,
            grants=[AccessGrant("PLANNER", "portal", "operations", "2026-06-15T00:00:00Z", None, "ALLOW", recorded_at_utc="2026-06-15T12:00:00Z")],
        )
        self.assertEqual(late_grant["status"], "UNRESOLVED")

        # 8. 0-based ordinal + multi-row snapshot + event_time_utc matching INFO-001 §3 (09:59 -> A, 10:00/10:30 -> B)
        et_pubs = [
            PublicationRecord(
                publication_id="P0",
                subject_key="SLOT:S",
                branch_id="baseline",
                release_id="S2-L1",
                supersession_ordinal=0,
                effective_at_utc="2026-06-15T08:00:00Z",
                effective_end_utc=None,
                recorded_at_utc="2026-06-15T08:05:00Z",
                published_at_utc="2026-06-15T08:10:00Z",
                allowed_roles=("PLANNER",),
                supersedes_publication_id=None,
                payload={"occupant": "A"},
            ),
            PublicationRecord(
                publication_id="P1",
                subject_key="SLOT:S",
                branch_id="baseline",
                release_id="S2-L2",
                supersession_ordinal=1,
                effective_at_utc="2026-06-15T08:00:00Z",
                effective_end_utc="2026-06-15T10:00:00Z",
                recorded_at_utc="2026-06-15T10:05:00Z",
                published_at_utc="2026-06-15T11:30:00Z",
                allowed_roles=("PLANNER",),
                supersedes_publication_id="P0",
                payload={"occupant": "A"},
            ),
            PublicationRecord(
                publication_id="P1",
                subject_key="SLOT:S",
                branch_id="baseline",
                release_id="S2-L2",
                supersession_ordinal=1,
                effective_at_utc="2026-06-15T10:00:00Z",
                effective_end_utc=None,
                recorded_at_utc="2026-06-15T10:05:00Z",
                published_at_utc="2026-06-15T11:30:00Z",
                allowed_roles=("PLANNER",),
                supersedes_publication_id="P0",
                payload={"occupant": "B"},
            ),
        ]
        et_rels = [
            ReleaseEvent("S2-L1", "PUBLISHED", "2026-06-15T08:10:00Z", "2026-06-15T08:10:00Z", "2026-06-15T08:10:00Z"),
            ReleaseEvent("S2-L2", "PUBLISHED", "2026-06-15T11:30:00Z", "2026-06-15T11:30:00Z", "2026-06-15T11:30:00Z"),
        ]
        et_rcpts = [
            DeliveryReceipt("P0", "PLANNER", "portal", "2026-06-15T08:11:00Z"),
            DeliveryReceipt("P1", "PLANNER", "portal", "2026-06-15T11:31:00Z"),
        ]
        res_a = select_reader_as_of(
            subject_key="SLOT:S",
            branch_id="baseline",
            reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T13:00:00Z",
            event_time_utc="2026-06-15T09:59:00Z",
            publications=et_pubs,
            release_events=et_rels,
            receipts=et_rcpts,
            grants=grants,
        )
        res_at_swap = select_reader_as_of(
            subject_key="SLOT:S",
            branch_id="baseline",
            reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T13:00:00Z",
            event_time_utc="2026-06-15T10:00:00Z",
            publications=et_pubs,
            release_events=et_rels,
            receipts=et_rcpts,
            grants=grants,
        )
        res_b = select_reader_as_of(
            subject_key="SLOT:S",
            branch_id="baseline",
            reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T13:00:00Z",
            event_time_utc="2026-06-15T10:30:00Z",
            publications=et_pubs,
            release_events=et_rels,
            receipts=et_rcpts,
            grants=grants,
        )
        self.assertEqual(res_a["publication_id"], "P1")
        self.assertEqual(res_a["payload"]["occupant"], "A")
        self.assertEqual(res_at_swap["publication_id"], "P1")
        self.assertEqual(res_at_swap["payload"]["occupant"], "B")
        self.assertEqual(res_b["payload"]["occupant"], "B")

    def test_j07_cutoff_non_interference_arrival_order_gaps_overlaps_and_submicrosecond(self):
        import json

        grants = [
            AccessGrant(
                "PLANNER", "portal", "operations",
                "2026-06-15T00:00:00Z", None, "ALLOW",
                recorded_at_utc="2026-06-15T00:00:00Z",
            )
        ]
        rels = [
            ReleaseEvent("R1", "PUBLISHED", "2026-06-15T08:00:00Z", "2026-06-15T08:00:00Z", "2026-06-15T08:00:00Z"),
            ReleaseEvent("R2", "PUBLISHED", "2026-06-15T09:00:00Z", "2026-06-15T09:00:00Z", "2026-06-15T09:00:00Z"),
        ]
        rcpts_in_order = [
            DeliveryReceipt("P1", "PLANNER", "portal", "2026-06-15T08:01:00Z"),
            DeliveryReceipt("P2", "PLANNER", "portal", "2026-06-15T09:01:00Z"),
        ]
        # Reversed delivery order: P1 arrives after P2, both before cutoff 10:30.
        rcpts_reversed = [
            DeliveryReceipt("P2", "PLANNER", "portal", "2026-06-15T09:00:00Z"),
            DeliveryReceipt("P1", "PLANNER", "portal", "2026-06-15T09:05:00Z"),
        ]
        p1 = PublicationRecord(
            "P1", "SLOT:J07", "baseline", "R1", 1,
            "2026-06-15T08:00:00Z", "2026-06-15T08:00:00Z", "2026-06-15T08:00:00Z",
            ("PLANNER",), None, {"occ": "A"}, effective_end_utc="2026-06-15T12:00:00Z",
        )
        p2 = PublicationRecord(
            "P2", "SLOT:J07", "baseline", "R2", 2,
            "2026-06-15T08:00:00Z", "2026-06-15T09:00:00Z", "2026-06-15T09:00:00Z",
            ("PLANNER",), "P1", {"occ": "B"}, effective_end_utc="2026-06-15T12:00:00Z",
        )

        # 1. Reversed publication AND receipt arrival order yield byte-identical responses.
        def _dump(res: dict) -> bytes:
            return json.dumps(res, sort_keys=True, separators=(",", ":")).encode("utf-8")

        r_fwd = select_reader_as_of(
            subject_key="SLOT:J07", branch_id="baseline", reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T10:30:00Z", event_time_utc="2026-06-15T09:30:00Z",
            publications=[p1, p2], release_events=rels, receipts=rcpts_in_order, grants=grants,
        )
        r_rev = select_reader_as_of(
            subject_key="SLOT:J07", branch_id="baseline", reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T10:30:00Z", event_time_utc="2026-06-15T09:30:00Z",
            publications=[p2, p1], release_events=list(reversed(rels)), receipts=rcpts_reversed, grants=grants,
        )
        self.assertEqual(r_fwd["publication_id"], "P2")
        self.assertEqual(_dump(r_fwd), _dump(r_rev))

        # 2. Exact 1-second boundary around P2 receipt delivery (09:01:00Z).
        r_before = select_reader_as_of(
            subject_key="SLOT:J07", branch_id="baseline", reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T09:00:59Z", event_time_utc="2026-06-15T09:30:00Z",
            publications=[p1, p2], release_events=rels, receipts=rcpts_in_order, grants=grants,
        )
        r_at = select_reader_as_of(
            subject_key="SLOT:J07", branch_id="baseline", reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T09:01:00Z", event_time_utc="2026-06-15T09:30:00Z",
            publications=[p1, p2], release_events=rels, receipts=rcpts_in_order, grants=grants,
        )
        r_after = select_reader_as_of(
            subject_key="SLOT:J07", branch_id="baseline", reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T09:01:01Z", event_time_utc="2026-06-15T09:30:00Z",
            publications=[p1, p2], release_events=rels, receipts=rcpts_in_order, grants=grants,
        )
        self.assertEqual(r_before["publication_id"], "P1")
        self.assertEqual(r_at["publication_id"], "P2")
        self.assertEqual(r_after["publication_id"], "P2")

        # 3. Future ineligible mutation alters zero public bytes; eligible change alters bytes (positive control).
        p2_mut = PublicationRecord(
            "P2", "SLOT:J07", "baseline", "R2", 2,
            "2026-06-15T08:00:00Z", "2026-06-15T09:00:00Z", "2026-06-15T09:00:00Z",
            ("PLANNER",), "P1", {"occ": "FUTURE_SECRET"}, effective_end_utc="2026-06-15T12:00:00Z",
        )
        r_before_mut = select_reader_as_of(
            subject_key="SLOT:J07", branch_id="baseline", reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T09:00:59Z", event_time_utc="2026-06-15T09:30:00Z",
            publications=[p1, p2_mut], release_events=rels, receipts=rcpts_in_order, grants=grants,
        )
        self.assertEqual(_dump(r_before), _dump(r_before_mut))
        p1_ctrl = PublicationRecord(
            "P1", "SLOT:J07", "baseline", "R1", 1,
            "2026-06-15T08:00:00Z", "2026-06-15T08:00:00Z", "2026-06-15T08:00:00Z",
            ("PLANNER",), None, {"occ": "A_CHANGED"}, effective_end_utc="2026-06-15T12:00:00Z",
        )
        r_ctrl = select_reader_as_of(
            subject_key="SLOT:J07", branch_id="baseline", reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T09:00:59Z", event_time_utc="2026-06-15T09:30:00Z",
            publications=[p1_ctrl, p2_mut], release_events=rels, receipts=rcpts_in_order, grants=grants,
        )
        self.assertNotEqual(_dump(r_before), _dump(r_ctrl))

        # 4. Eligible newer P2 with an interval gap preserves the gap (never revives stale P1).
        p2_gap = PublicationRecord(
            "P2", "SLOT:J07", "baseline", "R2", 2,
            "2026-06-15T10:00:00Z", "2026-06-15T09:00:00Z", "2026-06-15T09:00:00Z",
            ("PLANNER",), "P1", {"occ": "B"}, effective_end_utc="2026-06-15T12:00:00Z",
        )
        r_gap = select_reader_as_of(
            subject_key="SLOT:J07", branch_id="baseline", reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T10:30:00Z", event_time_utc="2026-06-15T09:30:00Z",
            publications=[p1, p2_gap], release_events=rels, receipts=rcpts_in_order, grants=grants,
        )
        self.assertEqual(r_gap["status"], "UNRESOLVED")
        self.assertIsNone(r_gap["publication_id"])

        # 5. Restricted row inside multi-row P2 withholds all of P2 (falls back to eligible P1).
        p2_row1 = PublicationRecord(
            "P2", "SLOT:J07", "baseline", "R2", 2,
            "2026-06-15T08:00:00Z", "2026-06-15T09:00:00Z", "2026-06-15T09:00:00Z",
            ("PLANNER",), "P1", {"occ": "B1"}, effective_end_utc="2026-06-15T10:00:00Z",
        )
        p2_row2_restricted = PublicationRecord(
            "P2", "SLOT:J07", "baseline", "R2", 2,
            "2026-06-15T10:00:00Z", "2026-06-15T09:00:00Z", "2026-06-15T09:00:00Z",
            ("AUDITOR",), "P1", {"occ": "B2_SECRET"}, effective_end_utc="2026-06-15T12:00:00Z",
        )
        r_partial = select_reader_as_of(
            subject_key="SLOT:J07", branch_id="baseline", reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T10:30:00Z", event_time_utc="2026-06-15T09:30:00Z",
            publications=[p1, p2_row1, p2_row2_restricted], release_events=rels, receipts=rcpts_in_order, grants=grants,
        )
        self.assertEqual(r_partial["status"], "RESOLVED")
        self.assertEqual(r_partial["publication_id"], "P1")

        # 6. Overlapping rows and invalid inverted intervals inside winning P2 are rejected.
        p2_overlap = PublicationRecord(
            "P2", "SLOT:J07", "baseline", "R2", 2,
            "2026-06-15T09:30:00Z", "2026-06-15T09:00:00Z", "2026-06-15T09:00:00Z",
            ("PLANNER",), "P1", {"occ": "B2"}, effective_end_utc="2026-06-15T12:00:00Z",
        )
        r_ov = select_reader_as_of(
            subject_key="SLOT:J07", branch_id="baseline", reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T10:30:00Z", event_time_utc="2026-06-15T08:30:00Z",
            publications=[p1, p2_row1, p2_overlap], release_events=rels, receipts=rcpts_in_order, grants=grants,
        )
        self.assertEqual(r_ov["status"], "NON_UNIQUE")
        self.assertEqual(r_ov["reason"], "OVERLAPPING_INTERVAL")

        p2_inv = PublicationRecord(
            "P2", "SLOT:J07", "baseline", "R2", 2,
            "2026-06-15T10:00:00Z", "2026-06-15T09:00:00Z", "2026-06-15T09:00:00Z",
            ("PLANNER",), "P1", {"occ": "B_BAD"}, effective_end_utc="2026-06-15T10:00:00Z",
        )
        r_inv = select_reader_as_of(
            subject_key="SLOT:J07", branch_id="baseline", reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T10:30:00Z", event_time_utc="2026-06-15T10:00:00Z",
            publications=[p2_inv], release_events=rels, receipts=rcpts_in_order, grants=grants,
        )
        self.assertEqual(r_inv["status"], "REJECTED_CHAIN")
        self.assertEqual(r_inv["reason"], "INVALID_INTERVAL")

        # 7. Duplicate lower ordinal and inconsistent snapshot metadata both fail closed.
        p1_tie = PublicationRecord(
            "P1B", "SLOT:J07", "baseline", "R1", 1,
            "2026-06-15T08:00:00Z", "2026-06-15T08:00:00Z", "2026-06-15T08:00:00Z",
            ("PLANNER",), None, {"occ": "A2"}, effective_end_utc="2026-06-15T12:00:00Z",
        )
        r_tie = select_reader_as_of(
            subject_key="SLOT:J07", branch_id="baseline", reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T10:30:00Z",
            publications=[p1, p1_tie, p2], release_events=rels,
            receipts=rcpts_in_order + [DeliveryReceipt("P1B", "PLANNER", "portal", "2026-06-15T08:01:00Z")],
            grants=grants,
        )
        self.assertEqual(r_tie["status"], "NON_UNIQUE")

        p2_bad_meta = PublicationRecord(
            "P2", "SLOT:J07", "baseline", "R1", 2,
            "2026-06-15T10:00:00Z", "2026-06-15T09:00:00Z", "2026-06-15T09:00:00Z",
            ("PLANNER",), "P1", {"occ": "B2"}, effective_end_utc="2026-06-15T12:00:00Z",
        )
        r_bad_meta = select_reader_as_of(
            subject_key="SLOT:J07", branch_id="baseline", reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T10:30:00Z", event_time_utc="2026-06-15T09:30:00Z",
            publications=[p2_row1, p2_bad_meta], release_events=rels, receipts=rcpts_in_order, grants=grants,
        )
        self.assertEqual(r_bad_meta["status"], "REJECTED_CHAIN")
        self.assertEqual(r_bad_meta["reason"], "INCOMPLETE_PUBLICATION")

        # 8. Both unauthorized AND authorized readers get identical opaque UNRESOLVED for missing vs ineligible subjects.
        u_missing = select_reader_as_of(
            subject_key="SLOT:J07", branch_id="baseline", reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T10:30:00Z",
            publications=[], release_events=rels, receipts=rcpts_in_order, grants=[],
        )
        u_present = select_reader_as_of(
            subject_key="SLOT:J07", branch_id="baseline", reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T10:30:00Z",
            publications=[p1, p2], release_events=rels, receipts=rcpts_in_order, grants=[],
        )
        self.assertEqual(u_missing["status"], "UNRESOLVED")
        self.assertEqual(_dump(u_missing), _dump(u_present))

        a_missing = select_reader_as_of(
            subject_key="SLOT:J07", branch_id="baseline", reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T07:59:59Z",
            publications=[], release_events=rels, receipts=rcpts_in_order, grants=grants,
        )
        a_future_only = select_reader_as_of(
            subject_key="SLOT:J07", branch_id="baseline", reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T07:59:59Z",
            publications=[p1, p2], release_events=rels, receipts=rcpts_in_order, grants=grants,
        )
        a_restricted_only = select_reader_as_of(
            subject_key="SLOT:J07", branch_id="baseline", reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T10:30:00Z",
            publications=[p2_row2_restricted], release_events=rels, receipts=rcpts_in_order, grants=grants,
        )
        a_restricted_empty = select_reader_as_of(
            subject_key="SLOT:J07", branch_id="baseline", reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T10:30:00Z",
            publications=[], release_events=rels, receipts=rcpts_in_order, grants=grants,
        )
        self.assertEqual(a_missing["status"], "UNRESOLVED")
        self.assertEqual(_dump(a_missing), _dump(a_future_only))
        self.assertEqual(_dump(a_restricted_empty), _dump(a_restricted_only))

        # 8b. Inverted supersession ordinal along supersedes_publication_id fails closed.
        p1_high = PublicationRecord(
            "P1", "SLOT:J07", "baseline", "R1", 2,
            "2026-06-15T08:00:00Z", "2026-06-15T08:00:00Z", "2026-06-15T08:00:00Z",
            ("PLANNER",), None, {"occ": "A"}, effective_end_utc="2026-06-15T12:00:00Z",
        )
        p2_low = PublicationRecord(
            "P2", "SLOT:J07", "baseline", "R2", 1,
            "2026-06-15T08:00:00Z", "2026-06-15T09:00:00Z", "2026-06-15T09:00:00Z",
            ("PLANNER",), "P1", {"occ": "B"}, effective_end_utc="2026-06-15T12:00:00Z",
        )
        r_inv_ord = select_reader_as_of(
            subject_key="SLOT:J07", branch_id="baseline", reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T10:30:00Z",
            publications=[p1_high, p2_low], release_events=rels, receipts=rcpts_in_order, grants=grants,
        )
        self.assertEqual(r_inv_ord["status"], "REJECTED_CHAIN")
        self.assertEqual(r_inv_ord["reason"], "INVALID_ORDINAL_ORDER")

        p2_eq = PublicationRecord(
            "P2", "SLOT:J07", "baseline", "R2", 2,
            "2026-06-15T08:00:00Z", "2026-06-15T09:00:00Z", "2026-06-15T09:00:00Z",
            ("PLANNER",), "P1", {"occ": "B"}, effective_end_utc="2026-06-15T12:00:00Z",
        )
        r_eq_ord = select_reader_as_of(
            subject_key="SLOT:J07", branch_id="baseline", reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T10:30:00Z",
            publications=[p1_high, p2_eq], release_events=rels, receipts=rcpts_in_order, grants=grants,
        )
        self.assertEqual(r_eq_ord["status"], "REJECTED_CHAIN")
        self.assertEqual(r_eq_ord["reason"], "INVALID_ORDINAL_ORDER")

        # 9. Backdated publication (recorded > published) remains ineligible even past recorded_at_utc.
        p_backdated = PublicationRecord(
            "P_BACK", "SLOT:J07", "baseline", "R1", 1,
            "2026-06-15T08:00:00Z", "2026-06-15T15:00:00Z", "2026-06-15T09:00:00Z",
            ("PLANNER",), None, {"occ": "BAD"},
        )
        r_backdated = select_reader_as_of(
            subject_key="SLOT:J07", branch_id="baseline", reader_role="PLANNER",
            reader_cutoff_utc="2026-06-15T16:00:00Z",
            publications=[p_backdated], release_events=rels,
            receipts=[DeliveryReceipt("P_BACK", "PLANNER", "portal", "2026-06-15T09:01:00Z")],
            grants=grants,
        )
        self.assertEqual(r_backdated["status"], "UNRESOLVED")

        # 10. Sub-microsecond timestamp raises ValueError (no silent truncation collision).
        with self.assertRaises(ValueError):
            select_reader_as_of(
                subject_key="SLOT:J07", branch_id="baseline", reader_role="PLANNER",
                reader_cutoff_utc="2026-06-15T10:30:00.1234567Z",
                publications=[p1], release_events=rels, receipts=rcpts_in_order, grants=grants,
            )

    def test_rdf_pyshacl_to_neo4j_cypher_projection_and_loss_report(self):
        ttl = REPO_ROOT / "semantic" / "ontology" / "ppc_core.ttl"
        shacl = REPO_ROOT / "semantic" / "shapes" / "ppc_core.shacl.ttl"
        self.assertTrue(ttl.is_file(), f"Missing ontology {ttl}")
        self.assertTrue(shacl.is_file(), f"Missing SHACL shapes {shacl}")

        res1 = validate_and_project_rdf_to_cypher(
            ttl,
            branch_id="baseline",
            snapshot_id="SNAP-20260615-01",
            shacl_path=shacl,
        )
        res2 = validate_and_project_rdf_to_cypher(
            ttl,
            branch_id="baseline",
            snapshot_id="SNAP-20260615-01",
            shacl_path=shacl,
        )
        self.assertTrue(res1["conforms"])
        self.assertGreater(res1["rdf_triple_count"], 20)
        self.assertGreater(res1["lpg_node_count"], 5)
        self.assertEqual(res1["cypher_sha256"], res2["cypher_sha256"])
        self.assertIn("MERGE (snap:GraphSnapshot", res1["cypher_statements"][0])
        # Verify OpenCypher map keys use backtick identifiers (not JSON double-quoted keys!)
        set_stmts = [s for s in res1["cypher_statements"] if "SET n +=" in s]
        self.assertGreater(len(set_stmts), 0)
        self.assertIn("SET n += {`branch_id`:", set_stmts[0])
        self.assertNotIn('SET n += {"', set_stmts[0])

        # Missing shacl_path MUST raise FileNotFoundError (never silently skip validation)
        with self.assertRaises(FileNotFoundError):
            validate_and_project_rdf_to_cypher(
                ttl,
                branch_id="baseline",
                snapshot_id="SNAP-BAD",
                shacl_path=REPO_ROOT / "semantic" / "shapes" / "does_not_exist.ttl",
            )

        # Non-conforming Turtle ontology MUST fail SHACL validation loudly
        with tempfile.TemporaryDirectory(prefix="ppc-wp3-shacl-") as tmp:
            bad_ttl = Path(tmp) / "bad.ttl"
            bad_ttl.write_text(
                "@prefix ppc: <https://ppc.local/ontology/core#> .\n"
                "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
                "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .\n"
                "ppc:BadSite a ppc:Site ;\n"
                "    ppc:siteId \"SITE-BAD\"^^xsd:string ;\n"
                "    rdfs:label \"Bad Site\" ;\n"
                "    ppc:provenanceClass \"NOT_A_VALID_CLASS\"^^xsd:string .\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                validate_and_project_rdf_to_cypher(
                    bad_ttl,
                    branch_id="baseline",
                    snapshot_id="SNAP-BAD",
                    shacl_path=shacl,
                )


if __name__ == "__main__":
    unittest.main()
