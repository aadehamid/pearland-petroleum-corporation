#!/usr/bin/env python3
"""J17 (#138): Trace Scenario A event EVT-DERATE-K201 across 7 of 8 stage records (stage0 + stages 1–3, 5–7; stage 4 checks V11 isolation).

Composes Scenario A, J06/PR 122, J09, J12, J13, J14, and J16 interfaces without
modifying any frozen kernel, proof, or archived evidence files.

Event ID & revision honesty:
- `TRACE_EVENT_ID = "EVT-DERATE-K201"` is carried by Stage 0 (`run_scenario_a_walkthrough`),
  Stage 1, Stage 2 (on the evaluated `PublicationRecord.payload` copy), Stage 3
  (`HCU_COMPRESSOR_DERATE`), Stage 5, Stage 6, and Stage 7 (source event
  `EVT-DERATE-K201`; applied setpoint event `EVT-DERATE-K201-APPLY`).
- `TRACE_REVISION = "rev-42"` is the J17 trace-level correlation label used in Stage 1
  D02, Stage 2's attached payload metadata, and Stage 7 `PolicyGateService` checks. It
  does NOT enter `run_scenario_a_walkthrough` (which hardcodes `source_revision=1` /
  `rev1` / `rev-1`), `RefineryWorldKernel` (Stage 3), `evaluate_hcu_independent_bounds`
  (Stage 5), or J08 (`assay_revision=1`, Stage 6).
- Stage 0 calls `evaluations/scenario_a_slice.py::run_scenario_a_walkthrough` in-process,
  reads back `delta/hcu_events` and `delta/kpi_facts` via DuckDB, and verifies
  `EVT-DERATE-K201` (`refinery_sqlite:scn-a-baseline:unit:4B:rev1`) is persisted in Delta.
- Stage 2 copies PR 122 `SCN-A-P1` (`unit:4B:derate`) `PublicationRecord` to attach
  `event_id` and `event_revision` inside the evaluated payload (verified via
  `select_reader_as_of`; `decision_view` returns its fixed 3-key projection).
- Stage 3 runs the `SCN-A-T125` kernel (`scn-a-baseline`, `root_seed=42`) and passes
  `baseline_0910_ulsd_bbl` (`663.0 bbl` derived ULSD from `1,500.0 bbl` VGO feed at
  `0.442` assumed yield) to Stage 6 and its live `scn-a-baseline` kernel instance to Stage 7.
- Stage 6 posts the paired `LINE-ULSD-DISP` (`TK-301 -> TERM-01`, `SG=0.840`) movement from
  Stage 3's derived ULSD barrels and passes `cumulative_accepted_mass_kg` into Stage 1 D02;
  unrelated synthetic delay/diversion/rollback checks live under `stage6["negative_controls"]`.
- Stage 5 passes `effective_cap_bpd` into Stage 7 (`branch_id="scn-a-baseline"`); when
  authorized and in-cap, Stage 7 applies `HCU_FEED_SETPOINT` inside `[approved_at, expires_at)`
  onto a continuation restored from Stage 3's `09:10Z` checkpoint using distinct
  `applied_event_id = "EVT-DERATE-K201-APPLY"` (because `RefineryWorldKernel.schedule_event`
  deduplicates `applied_events` by `event_id` and `EVT-DERATE-K201` already records the
  `08:10Z` derate), while checking the live parent kernel stays byte-identical.
- Stage 4 runs a separate `TK-101` kernel (`baseline`, `root_seed=17`) to verify V11
  parent isolation independently.
- Every trace records `checked_revision`, `checked_revision_dirty`, `first_failing_example`,
  `passing_control`, and `checks_not_run` inside the SHA-256-digested body.

NOTE: Requires J13 (`generators/paired_transfer.py`), J14
(`generators/time_grid_integrator.py`), and J16
(`intelligence/optimization/resource_constraints.py`) to be present at runtime.

Top-level imports stay strictly pure Python stdlib so CrossHair symbolic checks
import and check the pure contract helpers with zero numpy/sqlite3/pyomo overhead.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any, Mapping


TRACE_EVENT_ID = "EVT-DERATE-K201"
APPLIED_EVENT_ID = f"{TRACE_EVENT_ID}-APPLY"
TRACE_REVISION = "rev-42"
_APPLIED_EVENT_ID_NOTE = (
    "RefineryWorldKernel.schedule_event deduplicates applied_events by event_id; "
    "EVT-DERATE-K201 already records the 08:10Z HCU_COMPRESSOR_DERATE, so the "
    "authorized 09:10Z HCU_FEED_SETPOINT action uses EVT-DERATE-K201-APPLY."
)
# Matches LINE-ULSD-DISP in fixtures/golden/refinery_a_design_basis.yaml (J08-approved ULSD -> TERM-01).
TRACE_FEED_SOURCE = "TK-301"
TRACE_FEED_DESTINATION = "TERM-01"
TRACE_ULSD_SG = 0.840


D02_REQUIRED_STRING_KEYS = (
    "event_id",
    "unit_id",
    "revision",
    "receipt_id",
    "quality",
    "cap_reason",
    "destination",
    "work_order_id",
    "work_order_revision",
    "work_order_at_utc",
    "handover_ack_id",
    "handover_ack_at_utc",
)

D02_REQUIRED_NUMERIC_KEYS = (
    "rate_before_bpd",
    "rate_after_bpd",
    "setpoint_bpd",
    "observed_value",
    "sample_age_s",
    "cumulative_accepted_mass_kg",
)

D02_ALL_KEYS = frozenset(
    D02_REQUIRED_STRING_KEYS + D02_REQUIRED_NUMERIC_KEYS + ("calibrated_range",)
)

# Pre-pinned SHA-256 digest of the synthetic J17 mini CFG-0 fixture topology
# (includes LINE-ULSD-DISP edge TK-301 -> TERM-01 plus negative-control edges).
_J17_PINNED_CFG0_DIGEST = "0311aee9207619ba64ca869b23aa387e6b8a368c3e0584cf456e0d7720e0695b"

_STRICT_UTC_ISO_RE = re.compile(
    r"^([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(?:\.([0-9]{1,6}))?(Z|\+00:00)$",
    re.ASCII,
)


# ---------------------------------------------------------------------------
# Pure stdlib contract helpers (all CrossHair-checked)
# ---------------------------------------------------------------------------

def _is_finite_real(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return abs(value) <= (1 << 53)
    if isinstance(value, float):
        return math.isfinite(value)
    return False


def _is_strict_int(value: Any) -> bool:
    return type(value) is int


def _is_nonblank_str(value: Any) -> bool:
    return type(value) is str and len(value) > 0 and value == value.strip()


def _is_strict_utc_iso(value: Any) -> bool:
    """Return True iff value is an unambiguous UTC ISO-8601 string (<= 6 fractional digits)."""
    if type(value) is not str:
        return False
    m = _STRICT_UTC_ISO_RE.fullmatch(value)
    if m is None:
        return False
    year, month, day, hour, minute, second = (int(m.group(i)) for i in range(1, 7))
    try:
        datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)
    except ValueError:
        return False
    return True


def is_execution_window_open(auth_at_us: int, now_us: int, expiry_us: int) -> bool:
    """Return True iff all inputs are strict ints, auth < expiry, and auth <= now < expiry."""
    if not (
        _is_strict_int(auth_at_us)
        and _is_strict_int(now_us)
        and _is_strict_int(expiry_us)
    ):
        return False
    if auth_at_us >= expiry_us:
        return False
    return auth_at_us <= now_us < expiry_us


# Named Stage 1 ceiling constants (bbl/day) for speed-independence verification.
_STAGE1_MECH_CAP_BPD = 40000.0
_STAGE1_H2_CAP_BPD = 43241.8
# Matches REFA.HCU.K201.SI_4110.PV eu_range in fixtures/golden/refinery_a_ot_tags.yaml.
_K201_SPEED_EU_RANGE = (0.0, 110.0)


def effective_cap_at_execution(
    observed_speed_pct: float,
    assumed_cap_bpd: float,
    mechanical_cap_bpd: float,
    h2_cap_bpd: float,
) -> float:
    """Compute effective cap while keeping observed speed separate from assumed cap fraction.

    Validates `0.0 <= observed_speed_pct <= 110.0` (matching `REFA.HCU.K201.SI_4110.PV`
    `eu_range` in `fixtures/golden/refinery_a_ot_tags.yaml`) independently without multiplying
    speed into `assumed_cap_bpd`, and returns `min(assumed_cap_bpd, mechanical_cap_bpd, h2_cap_bpd)`.
    """
    for label, val in (
        ("observed_speed_pct", observed_speed_pct),
        ("assumed_cap_bpd", assumed_cap_bpd),
        ("mechanical_cap_bpd", mechanical_cap_bpd),
        ("h2_cap_bpd", h2_cap_bpd),
    ):
        if not _is_finite_real(val):
            raise ValueError(f"{label} must be a non-bool finite real number")
    speed = float(observed_speed_pct)
    if not (_K201_SPEED_EU_RANGE[0] <= speed <= _K201_SPEED_EU_RANGE[1]):
        raise ValueError("observed_speed_pct must be in [0.0, 110.0]")
    assumed = float(assumed_cap_bpd)
    mech = float(mechanical_cap_bpd)
    h2 = float(h2_cap_bpd)
    if assumed < 0.0 or mech < 0.0 or h2 < 0.0:
        raise ValueError("Capacity limits must be non-negative")
    cap = assumed if assumed < mech else mech
    if h2 < cap:
        cap = h2
    return cap


def is_feed_within_cap(requested_bpd: float, effective_cap_bpd: float) -> bool:
    """Return True iff both values are non-bool finite reals with 0 <= requested <= cap."""
    if not _is_finite_real(requested_bpd) or not _is_finite_real(effective_cap_bpd):
        return False
    req = float(requested_bpd)
    cap = float(effective_cap_bpd)
    if cap < 0.0 or req < 0.0:
        return False
    return req <= cap


def pair_mass_residual_ok(
    debit_kg: float,
    credit_kg: float,
    transit_delta_kg: float,
    loss_kg: float,
) -> bool:
    """Check nonnegative flows and `|debit - (credit + transit_delta + loss)| <= 1e-9 * max(1.0, throughput)`.

    Uses exact stdlib `Fraction` arithmetic (zero rounding, zero intermediate overflow).
    `transit_delta_kg` may be negative when transit inventory drains; `debit_kg`,
    `credit_kg`, and `loss_kg` must be non-negative so negative loss cannot fabricate mass.
    """
    if not (
        _is_finite_real(debit_kg)
        and _is_finite_real(credit_kg)
        and _is_finite_real(transit_delta_kg)
        and _is_finite_real(loss_kg)
    ):
        return False
    d = float(debit_kg)
    c = float(credit_kg)
    td = float(transit_delta_kg)
    ls = float(loss_kg)
    if d < 0.0 or c < 0.0 or ls < 0.0:
        return False
    df, cf, tdf, lsf = Fraction(d), Fraction(c), Fraction(td), Fraction(ls)
    residual = abs(df - (cf + tdf + lsf))
    throughput = df + cf + abs(tdf) + lsf
    bound = Fraction(1, 1_000_000_000) * (throughput if throughput > 1 else Fraction(1))
    return residual <= bound


def d02_record_is_complete(record: Mapping[str, Any]) -> bool:
    """Validate that a linked D02 record has every required non-blank, finite, strict-UTC field."""
    if not isinstance(record, Mapping):
        return False
    if set(record.keys()) != D02_ALL_KEYS:
        return False
    for key in D02_REQUIRED_STRING_KEYS:
        if not _is_nonblank_str(record[key]):
            return False
    if not _is_strict_utc_iso(record["work_order_at_utc"]):
        return False
    if not _is_strict_utc_iso(record["handover_ack_at_utc"]):
        return False
    for key in D02_REQUIRED_NUMERIC_KEYS:
        val = record[key]
        if not _is_finite_real(val) or float(val) < 0.0:
            return False
    cal = record["calibrated_range"]
    if not isinstance(cal, (list, tuple)) or len(cal) != 2:
        return False
    if not _is_finite_real(cal[0]) or not _is_finite_real(cal[1]):
        return False
    return float(cal[0]) < float(cal[1])


def compare_cutoff_views_byte_identical(before_bytes: bytes, after_bytes: bytes) -> bool:
    """Return True iff both arguments are strict bytes objects with identical contents."""
    return type(before_bytes) is bytes and type(after_bytes) is bytes and before_bytes == after_bytes


def _canonical_json_bytes(obj: Any) -> bytes:
    return json.dumps(
        obj,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _dt_to_us(dt: datetime) -> int:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    if dt.astimezone(timezone.utc).astimezone(dt.tzinfo).replace(tzinfo=None) != dt.replace(tzinfo=None):
        raise ValueError("nonexistent DST datetime (spring-forward gap) is rejected")
    if dt.fold != 0:
        raise ValueError("ambiguous DST datetime (fold != 0) is rejected")
    if dt.replace(fold=0).utcoffset() != dt.replace(fold=1).utcoffset():
        raise ValueError("ambiguous DST datetime (fall-back overlap) is rejected")
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    delta = dt.astimezone(timezone.utc) - epoch
    return (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds


# ---------------------------------------------------------------------------
# Lazy-import runtime helpers composing J06, J09, J12, J13, J14, and J16
# ---------------------------------------------------------------------------

def _default_line_params() -> dict[str, float]:
    return {
        "diameter_m": 0.25,
        "length_m": 100.0,
        "roughness_m": 4.5e-5,
        "k_fittings": 2.0,
        "delta_z_m": 1.0,
        "delta_p_pa": 10000.0,
        "viscosity_pa_s": 0.002,
        "pump_h0_m": 50.0,
        "pump_cp_s2_m5": 100.0,
    }


def _build_j08_kwargs(
    *,
    lot_id: str,
    disposition_id: str,
    route: str,
    grade: str,
    branch_id: str,
    quantity_bbl: float,
) -> dict[str, Any]:
    treatment = "CRUDE_ASSAY_VERIFIED" if grade == "CRUDE_FEEDSTOCK" else "DHT_HYDROTREATED"
    return {
        "lot_id": lot_id,
        "sample_lot_id": lot_id,
        "sample_id": "SMP-J17-1",
        "assay_revision": 1,
        "disposition_lot_id": lot_id,
        "disposition_sample_id": "SMP-J17-1",
        "disposition_assay_revision": 1,
        "disposition_id": disposition_id,
        "disposition_status": "RELEASE",
        "branch_id": branch_id,
        "disposition_branch_id": branch_id,
        "route": route,
        "disposition_route": route,
        "treatment": treatment,
        "disposition_treatment": treatment,
        "grade": grade,
        "required_methods": ["ASTM_D5453"],
        "observed_methods": ["ASTM_D5453"],
        "quantity_bbl": quantity_bbl,
        "basis_denominator": 1000.0,
        "quantity_basis": "NET_STD_BBL_60F",
        "assay_passed": True,
        "spec_gate_passed": True,
        "assay_time_utc": "2026-06-15T07:00:00Z",
        "disposition_time_utc": "2026-06-15T07:30:00Z",
        "release_time_utc": "2026-06-15T08:00:00Z",
        "as_of_utc": "2026-06-15T08:15:00Z",
        "is_retest_failed": False,
        "is_superseded": False,
        "is_disputed": False,
        "certificate_stale": False,
    }


def _resolve_checked_revision(
    override: str | None = None,
    *,
    dirty_override: bool | None = None,
) -> tuple[str, bool | None]:
    """Resolve 40-hex commit SHA and dirty flag (mirrors evaluations/j26_june_ledger.py)."""
    repo = Path(__file__).resolve().parents[1]
    if dirty_override is not None and not isinstance(dirty_override, bool):
        raise ValueError(f"checked_revision_dirty must be bool or None, got {dirty_override!r}")
    if override is None and dirty_override is not None:
        raise ValueError("checked_revision_dirty requires an explicit checked_revision SHA")
    if override is not None:
        if not _is_nonblank_str(override) or not re.fullmatch(r"[0-9a-f]{40}", override):
            raise ValueError(f"checked_revision must be a 40-hex commit SHA, got {override!r}")
        return override, dirty_override
    try:
        sha = subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise RuntimeError(f"Unexpected git rev-parse HEAD output: {sha!r}")
        status_out = subprocess.check_output(
            ["git", "-C", str(repo), "status", "--porcelain"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
        return sha, bool(status_out.strip())
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"Failed to resolve checked_revision from git: {exc}") from exc


def _adopt_j17_fixture_cfg0(reg: Any, tmp_dir: Path, *, world_id: str, branch_id: str) -> None:
    """Adopt the synthetic J17 mini CFG-0 fixture using a pre-pinned static digest."""
    from integration.edi_adoption import canonical_cfg0_digest

    edges = sorted([("TK-301", "TERM-01"), ("TK-SRC", "TERM-01"), ("TERM-01", "TK-DIV"), ("TK-SRC", "TERM-02")])
    nodes = sorted({n for edge in edges for n in edge})
    topo = {
        "configuration_id": "CFG-0",
        "site_id": "SITE-REF-A",
        "equipment": [{"tag": n, "class": "StorageTank"} for n in nodes],
        "piping_connections": [
            {"id": f"L-{idx}", "from": s, "to": d, "pumps": []}
            for idx, (s, d) in enumerate(edges, start=1)
        ],
    }
    if canonical_cfg0_digest(topo) != _J17_PINNED_CFG0_DIGEST:
        raise ValueError("J17 fixture CFG-0 digest drifted from static pin")
    cfg_path = tmp_dir / f"cfg0_{branch_id}.json"
    cfg_path.write_text(json.dumps(topo, sort_keys=True), encoding="utf-8")
    res = reg.adopt_cfg0_topology(
        cfg_path,
        request_id=f"REQ-J17-{branch_id}",
        world_id=world_id,
        branch_id=branch_id,
        authorized_actor="usr-ops",
        expected_cfg0_digest=_J17_PINNED_CFG0_DIGEST,
        effective_at_utc="2026-06-15T00:00:00Z",
        known_at_utc="2026-06-15T00:00:00Z",
        pin_source="pinned_manifest",
    )
    if res.get("outcome") != "ADOPTED":
        raise RuntimeError(f"EDI CFG-0 adoption failed: {res!r}")


def _run_stage1_source_and_d02(
    *,
    cap_before_cutoff_bpd: float,
    proposed_feed_bpd: float,
    cumulative_accepted_mass_kg: float,
) -> dict[str, Any]:
    from evaluations.j09_lot44_timeline import is_document_visible_as_of

    cutoff_utc = "2026-06-15T08:16:00Z"
    # Canonical PPC-018 catalog timing: ART-SCNA-01-HANDOVER at 08:14:00Z with 60 s ingest lag (08:15:00Z)
    handover_doc = {
        "doc_id": "ART-SCNA-01-HANDOVER",
        "effective_at_utc": "2026-06-15T08:14:00Z",
        "recorded_at_utc": "2026-06-15T08:14:00Z",
        "published_at_utc": "2026-06-15T08:14:00Z",
        "delivered_at_utc": "2026-06-15T08:14:00Z",
        "indexed_at_utc": "2026-06-15T08:15:00Z",
    }
    work_order_doc = {
        "doc_id": "ART-SCNA-05-MAINT",
        "effective_at_utc": "2026-06-15T08:25:00Z",
        "recorded_at_utc": "2026-06-15T08:25:00Z",
        "published_at_utc": "2026-06-15T08:25:00Z",
        "delivered_at_utc": "2026-06-15T08:25:00Z",
        "indexed_at_utc": "2026-06-15T08:26:00Z",
    }
    d02 = {
        "event_id": TRACE_EVENT_ID,
        "unit_id": "4B",
        "revision": TRACE_REVISION,
        "receipt_id": "RCP-SCNA-001",
        "rate_before_bpd": 36000.0,
        "rate_after_bpd": 30000.0,
        "setpoint_bpd": proposed_feed_bpd,
        "observed_value": 75.0,
        "quality": "Good",
        "sample_age_s": 15.0,
        "calibrated_range": list(_K201_SPEED_EU_RANGE),
        "cap_reason": "K201_COMPRESSOR_CIRC_DERATE",
        "destination": TRACE_FEED_DESTINATION,
        "cumulative_accepted_mass_kg": cumulative_accepted_mass_kg,
        "work_order_id": "ART-SCNA-05-MAINT",
        "work_order_revision": "WO-1",
        "work_order_at_utc": "2026-06-15T08:25:00Z",
        "handover_ack_id": "ART-SCNA-01-HANDOVER",
        "handover_ack_at_utc": "2026-06-15T08:14:00Z",
    }
    if not d02_record_is_complete(d02):
        raise ValueError("D02 record failed completeness validation")

    # Dynamically verify observed speed does not scale assumed_cap_bpd
    cap_at_75 = effective_cap_at_execution(75.0, cap_before_cutoff_bpd, _STAGE1_MECH_CAP_BPD, _STAGE1_H2_CAP_BPD)
    cap_at_10 = effective_cap_at_execution(10.0, cap_before_cutoff_bpd, _STAGE1_MECH_CAP_BPD, _STAGE1_H2_CAP_BPD)
    expected_cap = min(cap_before_cutoff_bpd, _STAGE1_MECH_CAP_BPD, _STAGE1_H2_CAP_BPD)
    speed_independent = cap_at_75 == cap_at_10 == expected_cap

    handover_visible = is_document_visible_as_of(
        handover_doc, cutoff_utc, require_indexed=True, has_receipt=True, authorized=True
    )
    wo_visible = is_document_visible_as_of(
        work_order_doc, cutoff_utc, require_indexed=True, has_receipt=True, authorized=True
    )
    return {
        "event_id": TRACE_EVENT_ID,
        "revision": TRACE_REVISION,
        "provenance_class": "SCENARIO_ASSUMPTION",
        "decision_cutoff_utc": cutoff_utc,
        "observed_speed_pct": 75.0,
        "assumed_capacity_fraction": 0.75,
        "speed_separate_from_capacity_fraction": speed_independent,
        "cap_before_cutoff_bpd": cap_before_cutoff_bpd,
        "d02_record": d02,
        "d02_complete": True,
        "post_cutoff_context_fields": ["work_order_id", "work_order_revision", "work_order_at_utc"],
        "handover_visible_at_0816": handover_visible,
        "work_order_0825_visible_at_0816": wo_visible,
    }


def _run_stage0_scenario_a_slice(work_dir: Path) -> dict[str, Any]:
    """Run `evaluations/scenario_a_slice.py::run_scenario_a_walkthrough` and read back Delta."""
    from evaluations.scenario_a_slice import run_scenario_a_walkthrough
    from lakehouse.delta.publisher import query_delta_readonly_duckdb

    slice_dir = work_dir / "scenario_a_slice"
    slice_result = run_scenario_a_walkthrough(work_dir=slice_dir)
    hcu_events_rows = sorted(
        query_delta_readonly_duckdb(slice_dir / "delta" / "hcu_events"),
        key=lambda r: (str(r["branch_id"]), str(r["event_id"]), str(r["delivery_key"])),
    )
    kpi_rows = sorted(
        query_delta_readonly_duckdb(slice_dir / "delta" / "kpi_facts"),
        key=lambda r: (str(r["release_id"]), str(r["kpi_name"])),
    )
    event_ids = sorted({str(r["event_id"]) for r in hcu_events_rows})
    delivery_keys = sorted({str(r["delivery_key"]) for r in hcu_events_rows})
    if TRACE_EVENT_ID not in event_ids:
        raise RuntimeError(
            f"Expected {TRACE_EVENT_ID} in Delta hcu_events readback, got {event_ids!r}"
        )
    ot_info = slice_result["ot_and_integration"]
    lh_info = slice_result["lakehouse_and_reader"]
    wasm_info = slice_result["relate_wasm_explorer"]
    return {
        "event_id": TRACE_EVENT_ID,
        "source_revision": 1,
        "delivery_revision": "rev1",
        "revision_note": (
            "run_scenario_a_walkthrough hardcodes source_revision=1 (rev1/rev-1); "
            "J17 trace correlation revision rev-42 is separate."
        ),
        "branch_id": slice_result["branch_id"],
        "provenance_class": "DERIVED",
        "execution_mode": slice_result["execution_mode"],
        "delta_hcu_event_ids": event_ids,
        "delta_hcu_delivery_keys": delivery_keys,
        "delta_hcu_events_rows": hcu_events_rows,
        "delta_kpi_rows": kpi_rows,
        "ot_tag_id": ot_info["ot_tag_id"],
        "ot_birth_event_count": ot_info["birth_event_count"],
        "ot_visible_at_0815_count": ot_info["ot_visible_at_0815_count"],
        "ot_visible_at_0816_count": ot_info["ot_visible_at_0816_count"],
        "inbox_first": ot_info["inbox_first"],
        "inbox_duplicate": ot_info["inbox_duplicate"],
        "delta_publish": ot_info["delta_publish"],
        "release_manifest_sha256": lh_info["release_manifest_sha256"],
        "reader_0815_status": lh_info["reader_0815_status"],
        "reader_0816_status": lh_info["reader_0816_status"],
        "reader_0816_publication_id": lh_info["reader_0816_publication_id"],
        "planner_package_sha256": wasm_info["planner_package_sha256"],
        "slice_evidence_sha256": slice_result["evidence_sha256"],
        "shift_log_persistence_note": (
            "run_scenario_a_walkthrough has no separate shift-log table; "
            "handover acknowledgment metadata is carried in Stage 1 d02_record."
        ),
    }


def _run_stage2_cutoff_views(
    *,
    cap_before_cutoff_bpd: float,
    cap_after_cutoff_bpd: float,
) -> dict[str, Any]:
    from dataclasses import replace
    from types import MappingProxyType
    from lakehouse.delta.reader_as_of import (
        DeliveryReceipt,
        PublicationRecord,
        ReleaseEvent,
        select_reader_as_of,
    )
    from lakehouse.delta.scenario_a_decision import (
        BRANCH,
        DECISION,
        DecisionEvidence,
        SOURCE_ID,
        SUBJECT,
        decision_view,
        scenario_a_fixture,
    )

    def _attach_event_metadata(ev: DecisionEvidence) -> DecisionEvidence:
        updated_pubs = tuple(
            replace(
                pub,
                payload=MappingProxyType({
                    **dict(pub.payload),
                    "event_id": TRACE_EVENT_ID,
                    "event_revision": TRACE_REVISION,
                }),
            )
            if pub.publication_id == SOURCE_ID
            else pub
            for pub in ev.publications
        )
        return DecisionEvidence(
            publications=updated_pubs,
            release_events=ev.release_events,
            receipts=ev.receipts,
            grants=ev.grants,
        )

    ev_baseline = _attach_event_metadata(scenario_a_fixture(cap=30000.0))
    ev_pre_changed = _attach_event_metadata(scenario_a_fixture(cap=cap_before_cutoff_bpd))
    view_base = decision_view(ev_baseline, branch_id=BRANCH, reader_role="Planner", cutoff_utc=DECISION)
    view_pre = decision_view(ev_pre_changed, branch_id=BRANCH, reader_role="Planner", cutoff_utc=DECISION)
    # decision_view emits a fixed 3-key projection; read back the full PublicationRecord.payload
    # via select_reader_as_of to verify attached event_id / event_revision directly.
    raw_reader_pre = select_reader_as_of(
        subject_key=SUBJECT,
        branch_id=BRANCH,
        reader_role="Planner",
        reader_cutoff_utc=DECISION,
        event_time_utc=DECISION,
        publications=ev_pre_changed.publications,
        release_events=ev_pre_changed.release_events,
        receipts=ev_pre_changed.receipts,
        grants=ev_pre_changed.grants,
        channel="workspace",
        purpose="operations",
    )

    # Actually inject a post-cutoff publication, release, and receipt into DecisionEvidence
    post_pub_time = "2026-06-15T08:40:00Z"
    post_pub = PublicationRecord(
        publication_id="SCN-A-P2-POST",
        release_id="SCN-A-REL-2-POST",
        subject_key=SUBJECT,
        branch_id=BRANCH,
        allowed_roles=("Planner",),
        supersession_ordinal=2,
        supersedes_publication_id=SOURCE_ID,
        effective_at_utc=post_pub_time,
        recorded_at_utc=post_pub_time,
        published_at_utc=post_pub_time,
        provenance_class="SCENARIO_ASSUMPTION",
        payload=MappingProxyType({
            "unit": "4B",
            "max_feed_bbl_per_day": cap_after_cutoff_bpd,
            "binding_constraint": "post_cutoff_revision",
            "event_id": TRACE_EVENT_ID,
            "event_revision": "rev-43-post",
        }),
    )
    ev_with_post_outcome = DecisionEvidence(
        publications=(*ev_pre_changed.publications, post_pub),
        release_events=(
            *ev_pre_changed.release_events,
            ReleaseEvent("SCN-A-REL-2-POST", "PUBLISHED", post_pub_time, post_pub_time, post_pub_time),
        ),
        receipts=(
            *ev_pre_changed.receipts,
            DeliveryReceipt("SCN-A-P2-POST", "Planner", "workspace", post_pub_time),
        ),
        grants=ev_pre_changed.grants,
    )
    view_after = decision_view(ev_with_post_outcome, branch_id=BRANCH, reader_role="Planner", cutoff_utc=DECISION)
    raw_reader_post = select_reader_as_of(
        subject_key=SUBJECT,
        branch_id=BRANCH,
        reader_role="Planner",
        reader_cutoff_utc=DECISION,
        event_time_utc=DECISION,
        publications=ev_with_post_outcome.publications,
        release_events=ev_with_post_outcome.release_events,
        receipts=ev_with_post_outcome.receipts,
        grants=ev_with_post_outcome.grants,
        channel="workspace",
        purpose="operations",
    )

    view_base_bytes = _canonical_json_bytes(view_base)
    view_pre_bytes = _canonical_json_bytes(view_pre)
    view_after_bytes = _canonical_json_bytes(view_after)
    identical_on_post_change = compare_cutoff_views_byte_identical(view_pre_bytes, view_after_bytes)
    raw_pre_bytes = _canonical_json_bytes(raw_reader_pre)
    raw_post_bytes = _canonical_json_bytes(raw_reader_post)
    raw_post_identical = compare_cutoff_views_byte_identical(raw_pre_bytes, raw_post_bytes)
    raw_payload = raw_reader_pre.get("payload") or {}
    pre_resolved = view_pre["status"] == "RESOLVED"

    return {
        "event_id": TRACE_EVENT_ID,
        "revision": TRACE_REVISION,
        "provenance_class": "DERIVED",
        "cutoff_utc": DECISION,
        "publication_id": SOURCE_ID,
        "subject_key": SUBJECT,
        "raw_reader_pre_status": raw_reader_pre["status"],
        "raw_reader_pre_event_id": raw_payload.get("event_id"),
        "raw_reader_pre_event_revision": raw_payload.get("event_revision"),
        "raw_reader_post_payload_byte_identical": raw_post_identical,
        "post_cutoff_event_revision_injected": "rev-43-post",
        "post_cutoff_view_non_vacuous": pre_resolved,
        "publication_event_id": raw_payload.get("event_id") if pre_resolved else None,
        "publication_event_revision": raw_payload.get("event_revision") if pre_resolved else None,
        "payload_event_metadata_note": (
            "scenario_a_fixture supplies PR 122 SCN-A-P1 / unit:4B:derate records; "
            "J17 copies the source PublicationRecord to attach event_id and event_revision "
            "onto the evaluated payload (verified via select_reader_as_of because decision_view "
            "returns a fixed 3-key projection)."
        ),
        "baseline_view_status": view_base["status"],
        "pre_cutoff_view_status": view_pre["status"],
        "pre_cutoff_cap_in_view": (view_pre["payload"] or {}).get("max_feed_bbl_per_day"),
        "baseline_view_sha256": _sha256_hex(view_base_bytes),
        "pre_cutoff_view_sha256": _sha256_hex(view_pre_bytes),
        "post_cutoff_recheck_view_sha256": _sha256_hex(view_after_bytes),
        "pre_cutoff_changed_view": view_base_bytes != view_pre_bytes,
        "post_cutoff_view_byte_identical": identical_on_post_change,
        "post_cutoff_publication_injected": post_pub.publication_id,
    }


def _run_stage3_historical_totals() -> tuple[dict[str, Any], Any]:
    from generators.world_checkpoint import WorldEvent, WorldState
    from generators.world_kernel import RefineryWorldKernel

    oracle_path = Path(__file__).resolve().parents[1] / "fixtures" / "golden" / "scn_a_t125_oracle.json"
    oracle = json.loads(oracle_path.read_text(encoding="utf-8"))
    scn = oracle["scenarios"]["SCN-A-T125"]

    t0 = datetime(2026, 6, 15, 8, 0, tzinfo=timezone.utc)
    t_derate = datetime(2026, 6, 15, 8, 10, tzinfo=timezone.utc)
    t_fork = datetime(2026, 6, 15, 8, 40, tzinfo=timezone.utc)
    t_end = datetime(2026, 6, 15, 9, 10, tzinfo=timezone.utc)

    base = RefineryWorldKernel(WorldState("world-v1.0.0", "scn-a-baseline", 42, t0), step_seconds=60, fixture_mode=True)
    base.schedule_event(
        WorldEvent(
            TRACE_EVENT_ID,
            t_derate,
            "HCU_COMPRESSOR_DERATE",
            {"compressor_circ_fraction": float(scn["compressor_circ_fraction"])},
        )
    )
    base.advance_to(t_fork)
    ckpt = base.checkpoint()
    child = RefineryWorldKernel.from_checkpoint(ckpt, branch_id="scn-a-child-24k")
    child.schedule_event(WorldEvent("EVT-SET-24K", t_fork, "HCU_FEED_SETPOINT", {"requested_feed_bbl_per_day": 24000.0}))
    base.advance_to(t_end)
    child.advance_to(t_end)
    base_ckpt_bytes = base.checkpoint_bytes()

    base_bbl = float(base.state.hcu_cumulative_processed_bbl)
    child_bbl = float(child.state.hcu_cumulative_processed_bbl)
    feed_delta_bbl = base_bbl - child_bbl
    yield_ulsd = 0.442
    base_ulsd_bbl = base_bbl * yield_ulsd
    tank_delta_bbl = feed_delta_bbl * yield_ulsd

    return {
        "event_id": TRACE_EVENT_ID,
        "revision": TRACE_REVISION,
        "underlying_revision": None,
        "revision_note": "RefineryWorldKernel does not accept trace correlation revision rev-42.",
        "branch_id": "scn-a-baseline",
        "provenance_class": "DERIVED",
        "oracle_id": oracle["oracle_id"],
        "oracle_provenance_class": oracle.get("provenance_class", "SYNTHETIC"),
        "baseline_0910_feed_bbl": base_bbl,
        "baseline_0910_ulsd_bbl": base_ulsd_bbl,
        "child_0910_feed_bbl": child_bbl,
        "feed_delta_bbl": feed_delta_bbl,
        "oracle_baseline_bbl": float(scn["shift_70min_baseline_processed_bbl"]),
        "oracle_child_bbl": float(scn["shift_70min_child_24k_processed_bbl"]),
        "oracle_delta_bbl": float(scn["shift_70min_branch_delta_bbl"]),
        "tank_delta_bbl": tank_delta_bbl,
        "yield_ulsd_assumed": yield_ulsd,
        "yield_ulsd_provenance_class": "SCENARIO_ASSUMPTION",
        "baseline_0910_state_sha256": _sha256_hex(base_ckpt_bytes),
    }, base


def _run_stage4_v11_parent_isolation() -> dict[str, Any]:
    from generators.world_checkpoint import TankState, WorldEvent, WorldState
    from generators.world_kernel import RefineryWorldKernel

    t0 = datetime(2026, 6, 15, 8, 16, 0, tzinfo=timezone.utc)
    minute = timedelta(minutes=1)
    ws = WorldState(
        world_version="v1",
        branch_id="baseline",
        root_seed=17,
        current_time_utc=t0,
        tanks={"TK-101": TankState(tank_id="TK-101", min_bbl=0.0, max_bbl=10000.0, sg_60_60=0.84, mass_kg=5000.0)},
    )
    parent = RefineryWorldKernel(ws, step_seconds=60, fixture_mode=True)
    control = RefineryWorldKernel.from_checkpoint_bytes(parent.checkpoint_bytes())
    for k in (parent, control):
        k.draw_uniform("weather")
    saved = parent.checkpoint()
    parent_cp_before = parent.checkpoint_bytes()

    # Two children forked via dict `from_checkpoint` with mutated events, draw order, and IDs
    child_a = RefineryWorldKernel.from_checkpoint(saved, branch_id="scn-a-child-a")
    child_b = RefineryWorldKernel.from_checkpoint(saved, branch_id="scn-a-child-b")
    child_a.schedule_event(WorldEvent("EVT-CA", t0 + 2 * minute, "HCU_FEED_SETPOINT", {"requested_feed_bbl_per_day": 24000.0}))
    child_b.schedule_event(WorldEvent("EVT-CB", t0 + 2 * minute, "HCU_FEED_SETPOINT", {"requested_feed_bbl_per_day": 26000.0}))
    child_a.draw_uniform("maintenance")
    child_b.draw_uniform("turnaround")
    child_a.advance_to(t0 + minute)
    child_b.advance_to(t0 + minute)
    child_a_cp = child_a.checkpoint_bytes()
    child_b_cp = child_b.checkpoint_bytes()

    # Grandchild forked from child_a bytes
    grandchild = RefineryWorldKernel.from_checkpoint_bytes(child_a_cp, branch_id="scn-a-grandchild-a1")
    grandchild.schedule_event(WorldEvent("EVT-GC", t0 + 3 * minute, "HCU_FEED_SETPOINT", {"requested_feed_bbl_per_day": 25000.0}))
    grandchild.draw_uniform("weather")
    grandchild.state.tanks["TK-101"].mass_kg += 50.0
    grandchild.advance_to(t0 + 2 * minute)
    grandchild_cp = grandchild.checkpoint_bytes()

    # Advance parent and control identically after child/grandchild mutations
    parent.advance_to(t0 + minute)
    control.advance_to(t0 + minute)
    parent_draw = parent.draw_uniform("weather")
    control_draw = control.draw_uniform("weather")
    parent_cp_after = parent.checkpoint_bytes()
    control_cp_after = control.checkpoint_bytes()

    # Corrupt payload/identity must raise ValueError specifically
    tampered = bytearray(parent_cp_before)
    tampered[-2] = ord("0") if tampered[-2] != ord("0") else ord("1")
    corrupt_rejected = False
    try:
        RefineryWorldKernel.from_checkpoint_bytes(bytes(tampered))
    except ValueError:
        corrupt_rejected = True

    return {
        "provenance_class": "DERIVED",
        "parent_unchanged_during_forks": parent_draw == control_draw and parent_cp_after == control_cp_after,
        "child_a_unchanged_after_grandchild": child_a.checkpoint_bytes() == child_a_cp,
        "child_b_unchanged_after_grandchild": child_b.checkpoint_bytes() == child_b_cp,
        "child_a_distinct": child_a_cp != parent_cp_before,
        "child_b_distinct": child_b_cp != parent_cp_before,
        "grandchild_distinct": grandchild_cp != child_a_cp,
        "corrupt_checkpoint_rejected": corrupt_rejected,
        "parent_checkpoint_sha256": _sha256_hex(parent_cp_after),
    }


def _run_stage5_cap_bounds_j16(
    *,
    cap_after_cutoff_bpd: float,
    proposed_feed_bpd: float,
    probe_feed_bpd: float,
) -> dict[str, Any]:
    from generators import equations as eq
    from intelligence.optimization.resource_constraints import evaluate_hcu_independent_bounds

    feed_sg = 0.910
    base_bounds = evaluate_hcu_independent_bounds(
        requested_feed_bbl_per_day=proposed_feed_bpd,
        feed_sg_60_60=feed_sg,
        compressor_circ_fraction=0.75,
        h2_allocable_t_per_day=125.0,
        fixture_mode=True,
    )
    probe_bounds = evaluate_hcu_independent_bounds(
        requested_feed_bbl_per_day=probe_feed_bpd,
        feed_sg_60_60=feed_sg,
        compressor_circ_fraction=0.75,
        h2_allocable_t_per_day=125.0,
        fixture_mode=True,
    )
    tightened_bounds = evaluate_hcu_independent_bounds(
        requested_feed_bbl_per_day=proposed_feed_bpd,
        feed_sg_60_60=feed_sg,
        compressor_circ_fraction=0.75,
        h2_allocable_t_per_day=125.0,
        extra_bounds_t_per_day={"downstream_quench": 2500.0},
        fixture_mode=True,
    )
    # Derive mechanical, H2, and overall J16 binding cap (includes compressor_circulation_cap) directly
    bt = base_bounds["bounds_t_per_day"]
    mech_bpd = eq.mass_kg_to_volume_bbl(float(bt["mechanical_cap"]) * 1000.0, feed_sg)
    h2_bpd = eq.mass_kg_to_volume_bbl(float(bt["shared_h2_cap"]) * 1000.0, feed_sg)
    base_max_t = float(base_bounds["max_feed_t_per_day"])
    j16_max_bpd = eq.mass_kg_to_volume_bbl(base_max_t * 1000.0, feed_sg)
    # Absorb floating-point round-trip dust near an exact integer bbl/day cap:
    # tolerance is 1e-12 * max(1.0, nearest_bpd) bbl/day, capped by base_max_t + 1e-9 t/day
    # (at 30,000 bbl/day, maps 29999.999999999996 -> 30000.0; the tolerance band spans ~1,902 ULPs).
    if math.isfinite(j16_max_bpd) and j16_max_bpd > 0.0:
        nearest_bpd = float(round(j16_max_bpd))
        if (
            0.0 < (nearest_bpd - j16_max_bpd) <= 1e-12 * max(1.0, nearest_bpd)
            and eq.volume_bbl_to_mass_kg(nearest_bpd, feed_sg) / 1000.0 <= base_max_t + 1e-9
        ):
            j16_max_bpd = nearest_bpd
    # Validate cap_after_cutoff_bpd, j16_max_bpd, mech_bpd, and h2_bpd BEFORE any min()
    j16_cap_checked = effective_cap_at_execution(75.0, j16_max_bpd, mech_bpd, h2_bpd)
    eff_cap_bpd = effective_cap_at_execution(75.0, cap_after_cutoff_bpd, j16_cap_checked, h2_bpd)

    tight_max_t = float(tightened_bounds["max_feed_t_per_day"])
    return {
        "event_id": TRACE_EVENT_ID,
        "revision": TRACE_REVISION,
        "underlying_revision": None,
        "revision_note": "evaluate_hcu_independent_bounds does not accept trace correlation revision rev-42.",
        "provenance_class": "DERIVED",
        "proposed_feed_bpd": proposed_feed_bpd,
        "effective_cap_bpd": eff_cap_bpd,
        "probe_feed_bpd": probe_feed_bpd,
        "proposed_within_cap": is_feed_within_cap(proposed_feed_bpd, eff_cap_bpd),
        "probe_within_cap": is_feed_within_cap(probe_feed_bpd, eff_cap_bpd),
        "j16_base_feasible": bool(base_bounds["feasible"]),
        "j16_probe_feasible": bool(probe_bounds["feasible"]),
        "j16_max_feed_t_per_day": base_max_t,
        "j16_max_feed_bpd": j16_max_bpd,
        "j16_tightened_max_feed_t_per_day": tight_max_t,
        "j16_strictly_tightened": 0.0 < tight_max_t < base_max_t,
        "j16_mech_cap_bpd": mech_bpd,
        "j16_h2_cap_bpd": h2_bpd,
    }


def _run_stage6_v05_paired_transfers(
    work_dir: Path,
    *,
    stage3_ulsd_bbl: float,
) -> dict[str, Any]:
    from generators import equations as eq
    from generators.paired_transfer import (
        PairedTransferState,
        RouteSpec,
        TransferLeg,
        apply_transfer_batch,
        reconcile_route,
    )
    from generators.time_grid_integrator import constant_rate_parity_snapshot
    from generators.world_checkpoint import TankState, WorldState
    from generators.world_kernel import RefineryWorldKernel
    from integration.edi_adoption import EDIAdoptionRegistry

    world_id = "WORLD-PPC-V1"
    reg = EDIAdoptionRegistry(db_path=work_dir / "j17_edi.sqlite")
    try:
        _adopt_j17_fixture_cfg0(reg, work_dir, world_id=world_id, branch_id="scn-a-baseline")
        _adopt_j17_fixture_cfg0(reg, work_dir, world_id=world_id, branch_id="baseline")

        # Primary EVT-DERATE-K201 movement: LINE-ULSD-DISP (TK-301 -> TERM-01, SG=0.840)
        # driven by Stage 3's derived ULSD barrels (1500.0 bbl VGO * 0.442 yield = 663.0 bbl).
        ulsd_mass_kg = eq.volume_bbl_to_mass_kg(stage3_ulsd_bbl, TRACE_ULSD_SG)
        t_hcu = datetime(2026, 6, 15, 9, 10, 0, tzinfo=timezone.utc)
        disp_duration_s = 70.0 * 60.0
        ws_hcu = WorldState(
            world_version="world-v1.0.0",
            branch_id="scn-a-baseline",
            root_seed=42,
            current_time_utc=t_hcu,
            tanks={
                TRACE_FEED_SOURCE: TankState(
                    tank_id=TRACE_FEED_SOURCE, min_bbl=0.0, max_bbl=200000.0,
                    sg_60_60=TRACE_ULSD_SG, mass_kg=eq.volume_bbl_to_mass_kg(120000.0, TRACE_ULSD_SG),
                ),
                TRACE_FEED_DESTINATION: TankState(
                    tank_id=TRACE_FEED_DESTINATION, min_bbl=0.0, max_bbl=180000.0,
                    sg_60_60=TRACE_ULSD_SG, mass_kg=0.0,
                ),
            },
        )
        state_hcu = PairedTransferState(
            RefineryWorldKernel(ws_hcu),
            element_balances={TRACE_FEED_SOURCE: 500000.0, TRACE_FEED_DESTINATION: 0.0},
        )
        r_hcu = RouteSpec(
            "R-HCU-ULSD-DISP", TRACE_FEED_SOURCE, TRACE_FEED_DESTINATION,
            loss_fraction=0.0, allowed_grade="ULSD", line_params=_default_line_params(),
        )
        hcu_leg = TransferLeg(
            f"M-{TRACE_EVENT_ID}-ULSD", "R-HCU-ULSD-DISP", ulsd_mass_kg / disp_duration_s, disp_duration_s,
            0.005, TRACE_ULSD_SG, crossing_rule="block", certification_passed=True,
            certification_kwargs=_build_j08_kwargs(
                lot_id=f"LOT-{TRACE_EVENT_ID}", disposition_id=f"DISP-{TRACE_EVENT_ID}",
                route=f"{TRACE_FEED_SOURCE}->{TRACE_FEED_DESTINATION}", grade="ULSD",
                branch_id="scn-a-baseline", quantity_bbl=stage3_ulsd_bbl,
            ),
        )
        res_hcu = apply_transfer_batch(
            state_hcu, [hcu_leg], routes={"R-HCU-ULSD-DISP": r_hcu},
            edi_registry=reg, world_id=world_id, branch_id="scn-a-baseline",
        )
        if res_hcu["status"] != "COMMITTED":
            raise RuntimeError(f"J17 HCU ULSD dispatch paired transfer failed: {res_hcu!r}")
        rec_hcu = reconcile_route(state_hcu, "R-HCU-ULSD-DISP")
        hcu_accepted_mass_kg = float(state_hcu.route_ledgers["R-HCU-ULSD-DISP"]["destination"].receipts.mass_kg)
        hcu_mass_ok = pair_mass_residual_ok(
            state_hcu.route_ledgers["R-HCU-ULSD-DISP"]["source"].issues.mass_kg,
            hcu_accepted_mass_kg,
            state_hcu.route_ledgers["R-HCU-ULSD-DISP"]["transit"].closing.mass_kg
            - state_hcu.route_ledgers["R-HCU-ULSD-DISP"]["transit"].opening.mass_kg,
            state_hcu.route_ledgers["R-HCU-ULSD-DISP"]["loss"].closing.mass_kg,
        )

        # Separate synthetic negative-control transfers (delay, diversion, failed-leg rollback, J14 parity)
        # kept isolated under `negative_controls` so they never contaminate D02's accepted mass.
        sg = 0.840
        t0 = datetime(2026, 6, 15, 8, 40, 0, tzinfo=timezone.utc)
        max_term = eq.volume_bbl_to_mass_kg(100.0, sg)
        ws = WorldState(
            world_version="v1",
            branch_id="baseline",
            root_seed=42,
            current_time_utc=t0,
            tanks={
                "TK-SRC": TankState(tank_id="TK-SRC", min_bbl=0.0, max_bbl=500.0, sg_60_60=sg, mass_kg=10000.0),
                "TERM-01": TankState(tank_id="TERM-01", min_bbl=0.0, max_bbl=100.0, sg_60_60=sg, mass_kg=max_term - 500.0),
                "TERM-02": TankState(tank_id="TERM-02", min_bbl=0.0, max_bbl=100.0, sg_60_60=sg, mass_kg=0.0),
                "TK-DIV": TankState(tank_id="TK-DIV", min_bbl=0.0, max_bbl=200.0, sg_60_60=sg, mass_kg=0.0),
            },
        )
        state = PairedTransferState(
            RefineryWorldKernel(ws),
            element_balances={"TK-SRC": 200.0, "TERM-01": 0.0, "TERM-02": 0.0, "TK-DIV": 0.0},
        )
        lp = _default_line_params()
        r1 = RouteSpec("R-NORM", "TK-SRC", "TERM-01", loss_fraction=0.01, diversion_sink_id="TK-DIV", allowed_grade="ULSD", line_params=lp)
        r2 = RouteSpec("R-DELAY", "TK-SRC", "TERM-02", transit_delay_s=120.0, allowed_grade="ULSD", line_params=lp)
        routes = {"R-NORM": r1, "R-DELAY": r2}
        leg_norm = TransferLeg(
            "M-J17-1", "R-NORM", 5.0, 60.0, 0.005, sg,
            crossing_rule="divert", certification_passed=True,
            certification_kwargs=_build_j08_kwargs(
                lot_id="LOT-J17-1", disposition_id="DISP-J17-1",
                route="TK-SRC->TERM-01", grade="ULSD", branch_id="baseline", quantity_bbl=50.0,
            ),
        )
        leg_div = TransferLeg(
            "M-J17-2", "R-NORM", 10.0, 60.0, 0.015, sg,
            crossing_rule="divert", certification_passed=True,
            certification_kwargs=_build_j08_kwargs(
                lot_id="LOT-J17-2", disposition_id="DISP-J17-2",
                route="TK-SRC->TERM-01", grade="ULSD", branch_id="baseline", quantity_bbl=50.0,
            ),
        )
        leg_del = TransferLeg(
            "M-J17-3", "R-DELAY", 2.0, 60.0, 0.01, sg,
            crossing_rule="block", certification_passed=True,
            certification_kwargs=_build_j08_kwargs(
                lot_id="LOT-J17-3", disposition_id="DISP-J17-3",
                route="TK-SRC->TERM-02", grade="ULSD", branch_id="baseline", quantity_bbl=50.0,
            ),
        )
        res_ok = apply_transfer_batch(
            state, [leg_norm, leg_div, leg_del], routes=routes,
            edi_registry=reg, world_id=world_id, branch_id="baseline",
        )
        if res_ok["status"] != "COMMITTED":
            raise RuntimeError(f"J17 negative-control paired transfer failed: {res_ok!r}")

        res_settle = apply_transfer_batch(
            state, [], routes=routes,
            edi_registry=reg, world_id=world_id, branch_id="baseline",
            advance_clock_s=180.0,
        )
        if res_settle["status"] != "COMMITTED":
            raise RuntimeError(f"J17 arrival settle failed: {res_settle!r}")

        rec_norm = reconcile_route(state, "R-NORM")
        rec_delay = reconcile_route(state, "R-DELAY")
        r_norm_mass_ok = pair_mass_residual_ok(
            state.route_ledgers["R-NORM"]["source"].issues.mass_kg,
            state.route_ledgers["R-NORM"]["destination"].receipts.mass_kg
            + state.route_ledgers["R-NORM"]["diversion"].receipts.mass_kg,
            state.route_ledgers["R-NORM"]["transit"].closing.mass_kg
            - state.route_ledgers["R-NORM"]["transit"].opening.mass_kg,
            state.route_ledgers["R-NORM"]["loss"].closing.mass_kg,
        )
        r_delay_mass_ok = pair_mass_residual_ok(
            state.route_ledgers["R-DELAY"]["source"].issues.mass_kg,
            state.route_ledgers["R-DELAY"]["destination"].receipts.mass_kg
            + state.route_ledgers["R-DELAY"]["diversion"].receipts.mass_kg,
            state.route_ledgers["R-DELAY"]["transit"].closing.mass_kg
            - state.route_ledgers["R-DELAY"]["transit"].opening.mass_kg,
            state.route_ledgers["R-DELAY"]["loss"].closing.mass_kg,
        )

        # Failing second leg inside a batch rolls back byte-identically
        pre_fail_cp = state.to_checkpoint_bytes()
        leg_ok_then_fail = [
            TransferLeg(
                "M-J17-A1", "R-DELAY", 1.0, 60.0, 0.01, sg,
                crossing_rule="block", certification_passed=True,
                certification_kwargs=_build_j08_kwargs(
                    lot_id="LOT-J17-A1", disposition_id="DISP-J17-A1",
                    route="TK-SRC->TERM-02", grade="ULSD", branch_id="baseline", quantity_bbl=50.0,
                ),
            ),
            TransferLeg(
                "M-J17-A2", "R-NORM", 10.0, 60.0, 0.01, sg,
                crossing_rule="block", certification_passed=True,
                certification_kwargs=_build_j08_kwargs(
                    lot_id="LOT-J17-A2", disposition_id="DISP-J17-A2",
                    route="TK-SRC->TERM-01", grade="ULSD", branch_id="baseline", quantity_bbl=50.0,
                ),
            ),
        ]
        res_fail = apply_transfer_batch(
            state, leg_ok_then_fail, routes=routes,
            edi_registry=reg, world_id=world_id, branch_id="baseline",
        )
        rollback_ok = (
            res_fail["status"] == "REJECTED"
            and state.to_checkpoint_bytes() == pre_fail_cp
        )

        parity = constant_rate_parity_snapshot(900.0, 0.0, 1000.0, 5.0, 1.0, 0.2, 60.0, "divert")
        j14_cl = float(parity["j14"]["closing_kg"])
        j13_cl = float(parity["j13"]["closing_kg"])
        eq02_cl = float(parity["eq02"].closing_mass_kg)
        parity_ok = abs(j14_cl - j13_cl) <= 1e-9 and abs(j14_cl - eq02_cl) <= 1e-9
        return {
            "event_id": TRACE_EVENT_ID,
            "revision": TRACE_REVISION,
            "underlying_revision": "assay_revision=1",
            "revision_note": "J08 certification kwargs use assay_revision=1; trace correlation rev-42 is separate.",
            "provenance_class": "DERIVED",
            "branch_id": "scn-a-baseline",
            "route_id": "R-HCU-ULSD-DISP",
            "source": TRACE_FEED_SOURCE,
            "destination": TRACE_FEED_DESTINATION,
            "ulsd_sg_60_60": TRACE_ULSD_SG,
            "stage3_ulsd_bbl": stage3_ulsd_bbl,
            "cumulative_accepted_mass_kg": hcu_accepted_mass_kg,
            "hcu_dispatch_reconciled": bool(rec_hcu["ok"]),
            "hcu_dispatch_pair_mass_ok": hcu_mass_ok,
            "negative_controls": {
                "r_norm_reconciled": bool(rec_norm["ok"]),
                "r_delay_reconciled": bool(rec_delay["ok"]),
                "r_norm_pair_mass_ok": r_norm_mass_ok,
                "r_delay_pair_mass_ok": r_delay_mass_ok,
                "second_leg_failure_reason": res_fail["reason"],
                "second_leg_atomic_rollback": rollback_ok,
                "j14_constant_rate_parity_ok": parity_ok,
                "nc_accepted_mass_kg": (
                    float(state.route_ledgers["R-NORM"]["destination"].receipts.mass_kg)
                    + float(state.route_ledgers["R-DELAY"]["destination"].receipts.mass_kg)
                ),
                "nc_diverted_mass_kg": (
                    float(state.route_ledgers["R-NORM"]["diversion"].receipts.mass_kg)
                    + float(state.route_ledgers["R-DELAY"]["diversion"].receipts.mass_kg)
                ),
            },
        }
    finally:
        reg.close()


def execute_with_cap_recheck(
    gate: Any,
    *,
    idempotency_key: str,
    proposal_id: str,
    auth_id: str | None,
    branch_id: str,
    payload: Mapping[str, Any],
    auth_at_utc: datetime,
    now_utc: datetime,
    expiry_utc: datetime,
    current_source_revision: str | None,
    effective_cap_bpd: float,
) -> dict[str, Any]:
    """Enforce half-open window and physical cap recheck BEFORE calling PolicyGateService."""
    if not is_execution_window_open(_dt_to_us(auth_at_utc), _dt_to_us(now_utc), _dt_to_us(expiry_utc)):
        if _dt_to_us(now_utc) < _dt_to_us(auth_at_utc):
            return {"status": "DENIED", "reason": "AUTHORIZATION_NOT_YET_VALID"}
        return {"status": "DENIED", "reason": "AUTHORIZATION_EXPIRED"}
    req_feed = payload.get("feed_bbl_per_day")
    if not is_feed_within_cap(req_feed, effective_cap_bpd):
        return {"status": "DENIED", "reason": "PHYSICAL_CAP_EXCEEDED"}
    return gate.execute_authorized_action(
        idempotency_key=idempotency_key,
        proposal_id=proposal_id,
        auth_id=auth_id,
        branch_id=branch_id,
        payload=payload,
        now_utc=now_utc,
        current_source_revision=current_source_revision,
    )


def _run_stage7_v04_authorized_effects(
    work_dir: Path,
    *,
    proposed_feed_bpd: float,
    effective_cap_bpd: float,
    stage3_parent_kernel: Any,
) -> dict[str, Any]:
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing
    from threading import Barrier
    from generators.world_checkpoint import WorldEvent
    from generators.world_kernel import RefineryWorldKernel
    from lakehouse.delta.reader_as_of import parse_utc_timestamp
    from policy.engine import PolicyGateService

    branch_id = "scn-a-baseline"
    stage3_base_ckpt_bytes = stage3_parent_kernel.checkpoint_bytes()
    pre_apply_digest = _sha256_hex(stage3_base_ckpt_bytes)
    created = datetime(2026, 6, 15, 9, 9, tzinfo=timezone.utc)
    approved = datetime(2026, 6, 15, 9, 10, tzinfo=timezone.utc)
    tick = timedelta(microseconds=1)

    # Zero effective cap skips PolicyGateService (which raises ValueError for
    # baseline_feed_bbl_per_day <= 0.0) without fabricating gate denial or race outputs.
    if effective_cap_bpd == 0.0:
        expires = created + timedelta(minutes=30)
        cap_req = 1.0
        cap_exceeded_denied = execute_with_cap_recheck(
            None, idempotency_key="K-J17-OVER", proposal_id="PROP-J17-01", auth_id="AUTH-J17-01",
            branch_id=branch_id, payload={"feed_bbl_per_day": cap_req}, auth_at_utc=approved,
            now_utc=approved, expiry_utc=expires, current_source_revision=TRACE_REVISION,
            effective_cap_bpd=effective_cap_bpd,
        )
        return {
            "event_id": TRACE_EVENT_ID,
            "revision": TRACE_REVISION,
            "branch_id": branch_id,
            "provenance_class": "DERIVED",
            "policy_gate_skipped_zero_cap": True,
            "authority_class": None,
            "policy_tier": None,
            "required_approver_role": None,
            "expires_at_utc": None,
            "denial_reason": "ZERO_CAP_NO_FEED_ALLOWED",
            "early_reason": None,
            "late_reason": None,
            "revision_reason": None,
            "branch_reason": None,
            "quantity_reason": None,
            "cap_exceeded_requested_feed_bpd": cap_req,
            "cap_exceeded_status": cap_exceeded_denied.get("status"),
            "cap_exceeded_reason": cap_exceeded_denied.get("reason"),
            "cap_exceeded_effects_after": 0,
            "early_no_receipt_leak": None,
            "late_no_receipt_leak": None,
            "zero_effects_before_valid_exec": True,
            "race_statuses": None,
            "effects_after_race": 0,
            "receipts_after_race": 0,
            "db_proposal_branch_ids": [],
            "db_receipt_branch_ids": [],
            "replay_at_expiry_minus_1us": None,
            "execution_cap_recheck_passed": is_feed_within_cap(proposed_feed_bpd, effective_cap_bpd),
            "applied_to_stage3_branch": False,
            "applied_branch_id": branch_id,
            "applied_event_id": None,
            "source_derate_event_present_in_applied_kernel": False,
            "applied_event_id_present_in_applied_kernel": False,
            "applied_event_id_note": _APPLIED_EVENT_ID_NOTE,
            "applied_feed_bpd": None,
            "apply_window_open": False,
            "pre_apply_state_digest": pre_apply_digest,
            "applied_state_digest": pre_apply_digest,
            "stage3_parent_unchanged": _sha256_hex(stage3_parent_kernel.checkpoint_bytes()) == pre_apply_digest,
        }

    thresholds = Path(__file__).resolve().parents[1] / "schemas" / "policy_thresholds.yaml"
    db_path = work_dir / "j17_policy.db"
    delta_bpd = abs(effective_cap_bpd - proposed_feed_bpd)
    # Guard both 100.0 * delta_bpd and the quotient so large values like 1e307 fail
    # with ValueError before entering PolicyGateService._effective_metrics.
    scaled_delta = 100.0 * delta_bpd
    if not math.isfinite(scaled_delta):
        raise ValueError("100.0 * rate_change_bbl_per_day overflowed to non-finite value")
    pct_raw = scaled_delta / effective_cap_bpd
    if not math.isfinite(pct_raw):
        raise ValueError("rate_change_pct overflowed to non-finite value")
    payload = {
        "unit": "4B",
        "units": "bbl/day",
        "event_id": TRACE_EVENT_ID,
        "baseline_feed_bbl_per_day": effective_cap_bpd,
        "feed_bbl_per_day": proposed_feed_bpd,
        "rate_change_bbl_per_day": delta_bpd,
        "rate_change_pct": round(pct_raw, 4),
    }

    def _submit(
        gate: Any,
        *,
        proposal_id: str,
        prop_payload: Mapping[str, Any],
    ) -> dict[str, Any]:
        return gate.submit_proposal(
            proposal_id=proposal_id,
            branch_id=branch_id,
            action_type="feed_rate_change_inside_envelope",
            proposer_id="agent-scna",
            proposer_is_agent=True,
            payload=prop_payload,
            metrics={
                "margin_effect_usd": 185000.0,
                "rate_change_bbl_per_day": prop_payload["rate_change_bbl_per_day"],
                "rate_change_pct": prop_payload["rate_change_pct"],
            },
            now_utc=created,
            expected_source_revision=TRACE_REVISION,
        )

    def _authorize(
        gate: Any,
        *,
        prop: Mapping[str, Any],
        auth_id: str,
    ) -> datetime:
        required_role = prop["required_approver_role"]
        if not required_role:
            raise RuntimeError(f"J17 proposal missing required_approver_role: {prop!r}")
        if prop["expires_at_utc"] is None:
            raise RuntimeError(f"J17 proposal missing expires_at_utc: {prop!r}")
        approver_id = str(required_role).lower().replace(" ", "-")
        auth = gate.authorize_proposal(
            proposal_id=prop["proposal_id"],
            branch_id=branch_id,
            auth_id=auth_id,
            approver_id=approver_id,
            approver_role=required_role,
            approver_is_agent=False,
            payload_digest=prop["payload_digest"],
            now_utc=approved,
        )
        if auth["status"] != "AUTHORIZED":
            raise RuntimeError(f"J17 authorization failed: {auth!r}")
        return parse_utc_timestamp(prop["expires_at_utc"])

    with closing(PolicyGateService(thresholds, db_path)) as gate:
        prop = _submit(gate, proposal_id="PROP-J17-01", prop_payload=payload)
        if prop["authority_class"] == "ESCALATE":
            # Actually call PolicyGateService so authorize/execute outcomes and reasons
            # come straight from the gate rather than fabricated placeholders.
            required_role = str(prop["required_approver_role"] or "VP Supply and Operations")
            approver_id = required_role.lower().replace(" ", "-")
            esc_expires = parse_utc_timestamp(prop["expires_at_utc"])
            auth_res = gate.authorize_proposal(
                proposal_id="PROP-J17-01",
                branch_id=branch_id,
                auth_id="AUTH-J17-01",
                approver_id=approver_id,
                approver_role=required_role,
                approver_is_agent=False,
                payload_digest=prop["payload_digest"],
                now_utc=approved,
            )
            exec_res = gate.execute_authorized_action(
                idempotency_key="K-J17", proposal_id="PROP-J17-01", auth_id="AUTH-J17-01",
                branch_id=branch_id, payload=payload, now_utc=approved,
                current_source_revision=TRACE_REVISION,
            )
            cap_recheck_res = execute_with_cap_recheck(
                gate, idempotency_key="K-J17", proposal_id="PROP-J17-01", auth_id="AUTH-J17-01",
                branch_id=branch_id, payload=payload, auth_at_utc=approved, now_utc=approved,
                expiry_utc=esc_expires, current_source_revision=TRACE_REVISION,
                effective_cap_bpd=effective_cap_bpd,
            )
            effects_after = gate.conn.execute("SELECT COUNT(*) FROM action_effects").fetchone()[0]
            receipts_after = len(gate.list_receipts())
            db_prop_branches = [
                str(r[0]) for r in gate.conn.execute("SELECT branch_id FROM action_proposals ORDER BY proposal_id").fetchall()
            ]
            db_rcpt_branches = [
                str(r[0]) for r in gate.conn.execute("SELECT branch_id FROM action_receipts ORDER BY proposal_id").fetchall()
            ]
            return {
                "event_id": TRACE_EVENT_ID,
                "revision": TRACE_REVISION,
                "branch_id": branch_id,
                "provenance_class": "DERIVED",
                "policy_gate_skipped_zero_cap": False,
                "authority_class": prop["authority_class"],
                "policy_tier": prop["tier"],
                "required_approver_role": prop["required_approver_role"],
                "expires_at_utc": prop["expires_at_utc"],
                "authorize_status": auth_res.get("status"),
                "authorize_reason": auth_res.get("reason"),
                "denial_reason": exec_res.get("reason"),
                "early_reason": None,
                "late_reason": None,
                "revision_reason": None,
                "branch_reason": None,
                "quantity_reason": None,
                "cap_exceeded_requested_feed_bpd": proposed_feed_bpd,
                "cap_exceeded_status": cap_recheck_res.get("status"),
                "cap_exceeded_reason": cap_recheck_res.get("reason"),
                "cap_exceeded_effects_after": effects_after,
                "early_no_receipt_leak": None,
                "late_no_receipt_leak": None,
                "zero_effects_before_valid_exec": effects_after == 0 and receipts_after == 0,
                "race_statuses": None,
                "effects_after_race": effects_after,
                "receipts_after_race": receipts_after,
                "db_proposal_branch_ids": db_prop_branches,
                "db_receipt_branch_ids": db_rcpt_branches,
                "replay_at_expiry_minus_1us": None,
                "execution_cap_recheck_passed": is_feed_within_cap(proposed_feed_bpd, effective_cap_bpd),
                "applied_to_stage3_branch": False,
                "applied_branch_id": branch_id,
                "applied_event_id": None,
                "source_derate_event_present_in_applied_kernel": False,
                "applied_event_id_present_in_applied_kernel": False,
                "applied_event_id_note": _APPLIED_EVENT_ID_NOTE,
                "applied_feed_bpd": None,
                "apply_window_open": False,
                "pre_apply_state_digest": pre_apply_digest,
                "applied_state_digest": pre_apply_digest,
                "stage3_parent_unchanged": _sha256_hex(stage3_parent_kernel.checkpoint_bytes()) == pre_apply_digest,
            }
        expires = _authorize(gate, prop=prop, auth_id="AUTH-J17-01")
        # When proposed_feed_bpd exceeds effective_cap_bpd, use a separate in-cap negative-control
        # proposal so execute_with_cap_recheck reaches PolicyGateService for stale-revision,
        # cross-branch, and mutated-quantity denials instead of masking them with PHYSICAL_CAP_EXCEEDED.
        if is_feed_within_cap(proposed_feed_bpd, effective_cap_bpd):
            nc_prop_id = "PROP-J17-01"
            nc_auth_id = "AUTH-J17-01"
            nc_payload = payload
            nc_expires = expires
            base_qty = proposed_feed_bpd
        else:
            nc_prop_id = "PROP-J17-NC"
            nc_auth_id = "AUTH-J17-NC"
            base_qty = min(proposed_feed_bpd, effective_cap_bpd)
            nc_delta = abs(effective_cap_bpd - base_qty)
            nc_scaled = 100.0 * nc_delta
            if not math.isfinite(nc_scaled):
                raise ValueError("100.0 * nc rate_change_bbl_per_day overflowed to non-finite value")
            nc_pct_raw = nc_scaled / effective_cap_bpd
            if not math.isfinite(nc_pct_raw):
                raise ValueError("nc rate_change_pct overflowed to non-finite value")
            nc_payload = {
                **payload,
                "feed_bbl_per_day": base_qty,
                "rate_change_bbl_per_day": nc_delta,
                "rate_change_pct": round(nc_pct_raw, 4),
            }
            nc_prop = _submit(gate, proposal_id=nc_prop_id, prop_payload=nc_payload)
            nc_expires = _authorize(gate, prop=nc_prop, auth_id=nc_auth_id)

        # Exercise PolicyGateService's own half-open window and non-leak behavior directly,
        # testing at the tier's exact expires_at_utc boundary.
        early_denied = gate.execute_authorized_action(
            idempotency_key="K-J17", proposal_id="PROP-J17-01", auth_id="AUTH-J17-01",
            branch_id=branch_id, payload=payload, now_utc=approved - tick,
            current_source_revision=TRACE_REVISION,
        )
        late_denied = gate.execute_authorized_action(
            idempotency_key="K-J17", proposal_id="PROP-J17-01", auth_id="AUTH-J17-01",
            branch_id=branch_id, payload=payload, now_utc=expires,
            current_source_revision=TRACE_REVISION,
        )
        rev_denied = execute_with_cap_recheck(
            gate, idempotency_key="K-J17", proposal_id=nc_prop_id, auth_id=nc_auth_id,
            branch_id=branch_id, payload=nc_payload, auth_at_utc=approved, now_utc=approved,
            expiry_utc=nc_expires, current_source_revision="rev-99", effective_cap_bpd=effective_cap_bpd,
        )
        branch_denied = execute_with_cap_recheck(
            gate, idempotency_key="K-J17", proposal_id=nc_prop_id, auth_id=nc_auth_id,
            branch_id="scn-a-other", payload=nc_payload, auth_at_utc=approved, now_utc=approved,
            expiry_utc=nc_expires, current_source_revision=TRACE_REVISION, effective_cap_bpd=effective_cap_bpd,
        )
        # Guaranteed distinct in-cap mutated quantity for any effective_cap_bpd > 0
        step = min(100.0, effective_cap_bpd * 0.5)
        alt_qty = (base_qty - step) if base_qty >= step else (base_qty + step)
        if alt_qty > effective_cap_bpd:
            alt_qty = max(0.0, effective_cap_bpd - step)
        mutated_qty = {**nc_payload, "feed_bbl_per_day": alt_qty}
        qty_denied = execute_with_cap_recheck(
            gate, idempotency_key="K-J17", proposal_id=nc_prop_id, auth_id=nc_auth_id,
            branch_id=branch_id, payload=mutated_qty, auth_at_utc=approved, now_utc=approved,
            expiry_utc=nc_expires, current_source_revision=TRACE_REVISION, effective_cap_bpd=effective_cap_bpd,
        )
        cap_req = effective_cap_bpd + 1.0
        cap_exceeded_payload = {**payload, "feed_bbl_per_day": cap_req}
        cap_exceeded_denied = execute_with_cap_recheck(
            gate, idempotency_key="K-J17-OVER", proposal_id="PROP-J17-01", auth_id="AUTH-J17-01",
            branch_id=branch_id, payload=cap_exceeded_payload, auth_at_utc=approved, now_utc=approved,
            expiry_utc=expires, current_source_revision=TRACE_REVISION, effective_cap_bpd=effective_cap_bpd,
        )
        cap_exceeded_effects_after = gate.conn.execute("SELECT COUNT(*) FROM action_effects").fetchone()[0]
        effects_before = cap_exceeded_effects_after
        receipts_before = len(gate.list_receipts())

        # Concurrent 2-writer race with separate SQLite connections (cap checked BEFORE commit)
        barrier = Barrier(2)

        def _race_worker(_: int) -> str:
            with closing(PolicyGateService(thresholds, db_path)) as worker_gate:
                barrier.wait(timeout=5.0)
                r = execute_with_cap_recheck(
                    worker_gate, idempotency_key="K-J17", proposal_id="PROP-J17-01", auth_id="AUTH-J17-01",
                    branch_id=branch_id, payload=payload, auth_at_utc=approved, now_utc=approved,
                    expiry_utc=expires, current_source_revision=TRACE_REVISION, effective_cap_bpd=effective_cap_bpd,
                )
                return str(r["status"])

        with ThreadPoolExecutor(max_workers=2) as pool:
            race_statuses = sorted(pool.map(_race_worker, (0, 1)))

        replay_at_edge = execute_with_cap_recheck(
            gate, idempotency_key="K-J17", proposal_id="PROP-J17-01", auth_id="AUTH-J17-01",
            branch_id=branch_id, payload=payload, auth_at_utc=approved, now_utc=expires - tick,
            expiry_utc=expires, current_source_revision=TRACE_REVISION, effective_cap_bpd=effective_cap_bpd,
        )
        # Re-check window denials AFTER a receipt exists to prove committed receipts do not leak
        post_early_denied = gate.execute_authorized_action(
            idempotency_key="K-J17", proposal_id="PROP-J17-01", auth_id="AUTH-J17-01",
            branch_id=branch_id, payload=payload, now_utc=approved - tick,
            current_source_revision=TRACE_REVISION,
        )
        post_late_denied = gate.execute_authorized_action(
            idempotency_key="K-J17", proposal_id="PROP-J17-01", auth_id="AUTH-J17-01",
            branch_id=branch_id, payload=payload, now_utc=expires,
            current_source_revision=TRACE_REVISION,
        )
        effects_after = gate.conn.execute("SELECT COUNT(*) FROM action_effects").fetchone()[0]
        receipts_after = len(gate.list_receipts())
        db_prop_branches = [
            str(r[0]) for r in gate.conn.execute("SELECT branch_id FROM action_proposals ORDER BY proposal_id").fetchall()
        ]
        db_rcpt_branches = [
            str(r[0]) for r in gate.conn.execute("SELECT branch_id FROM action_receipts ORDER BY proposal_id").fetchall()
        ]

    # Apply the authorized feed setpoint onto a post-auth continuation of Stage 3's
    # scn-a-baseline branch strictly inside [approved, expires), verifying the live
    # parent kernel stays byte-identical.
    applied_to_stage3 = False
    applied_feed_bpd: float | None = None
    applied_state_digest = pre_apply_digest
    apply_window_open = False
    source_derate_present = False
    applied_event_present = False
    if race_statuses == ["EXECUTED", "IDEMPOTENT_REPLAY"] and effects_after == 1:
        applied_kernel = RefineryWorldKernel.from_checkpoint_bytes(stage3_base_ckpt_bytes)
        t_apply = applied_kernel.state.current_time_utc
        apply_window_open = is_execution_window_open(
            _dt_to_us(approved), _dt_to_us(t_apply), _dt_to_us(expires)
        )
        if not apply_window_open:
            raise RuntimeError(
                f"Stage 3 apply time {t_apply.isoformat()} outside [{approved.isoformat()}, {expires.isoformat()})"
            )
        applied_kernel.schedule_event(
            WorldEvent(
                APPLIED_EVENT_ID,
                t_apply,
                "HCU_FEED_SETPOINT",
                {"requested_feed_bbl_per_day": proposed_feed_bpd},
            )
        )
        applied_kernel.advance_to(t_apply + timedelta(minutes=1))
        if applied_kernel.state.rejected_events:
            raise RuntimeError(
                f"Authorized setpoint rejected by Stage 3 kernel: {applied_kernel.state.rejected_events!r}"
            )
        source_derate_present = TRACE_EVENT_ID in applied_kernel.state.applied_events
        applied_event_present = APPLIED_EVENT_ID in applied_kernel.state.applied_events
        applied_to_stage3 = True
        applied_feed_bpd = float(applied_kernel.state.hcu_planned_feed_bbl_per_day)
        applied_state_digest = _sha256_hex(applied_kernel.checkpoint_bytes())

    parent_unchanged = _sha256_hex(stage3_parent_kernel.checkpoint_bytes()) == pre_apply_digest
    return {
        "event_id": TRACE_EVENT_ID,
        "revision": TRACE_REVISION,
        "branch_id": branch_id,
        "provenance_class": "DERIVED",
        "policy_gate_skipped_zero_cap": False,
        "authority_class": prop["authority_class"],
        "policy_tier": prop["tier"],
        "required_approver_role": prop["required_approver_role"],
        "expires_at_utc": prop["expires_at_utc"],
        "early_reason": early_denied.get("reason"),
        "late_reason": late_denied.get("reason"),
        "revision_reason": rev_denied.get("reason"),
        "branch_reason": branch_denied.get("reason"),
        "quantity_reason": qty_denied.get("reason"),
        "cap_exceeded_requested_feed_bpd": cap_req,
        "cap_exceeded_status": cap_exceeded_denied.get("status"),
        "cap_exceeded_reason": cap_exceeded_denied.get("reason"),
        "cap_exceeded_effects_after": cap_exceeded_effects_after,
        "early_no_receipt_leak": post_early_denied == early_denied == {"status": "DENIED", "reason": "AUTHORIZATION_NOT_YET_VALID"},
        "late_no_receipt_leak": post_late_denied == late_denied == {"status": "DENIED", "reason": "AUTHORIZATION_EXPIRED"},
        "zero_effects_before_valid_exec": effects_before == 0 and receipts_before == 0,
        "race_statuses": race_statuses,
        "effects_after_race": effects_after,
        "receipts_after_race": receipts_after,
        "db_proposal_branch_ids": db_prop_branches,
        "db_receipt_branch_ids": db_rcpt_branches,
        "replay_at_expiry_minus_1us": replay_at_edge["status"],
        "execution_cap_recheck_passed": is_feed_within_cap(proposed_feed_bpd, effective_cap_bpd),
        "applied_to_stage3_branch": applied_to_stage3,
        "applied_branch_id": branch_id,
        "applied_event_id": APPLIED_EVENT_ID if applied_to_stage3 else None,
        "source_derate_event_present_in_applied_kernel": source_derate_present,
        "applied_event_id_present_in_applied_kernel": applied_event_present,
        "applied_event_id_note": _APPLIED_EVENT_ID_NOTE,
        "applied_feed_bpd": applied_feed_bpd,
        "apply_window_open": apply_window_open,
        "pre_apply_state_digest": pre_apply_digest,
        "applied_state_digest": applied_state_digest,
        "stage3_parent_unchanged": parent_unchanged,
    }


def run_j17_scenario_a_trace(
    *,
    cap_before_cutoff_bpd: float = 29750.0,
    cap_after_cutoff_bpd: float = 30000.0,
    proposed_feed_bpd: float = 28500.0,
    probe_feed_bpd: float = 30001.0,
    work_dir: Path | None = None,
    checked_revision: str | None = None,
    checked_revision_dirty: bool | None = None,
    _include_controls: bool = True,
) -> dict[str, Any]:
    """Run the unified EVT-DERATE-K201 Scenario A trace and return a SHA-256-digested dict."""
    rev_sha, rev_dirty = _resolve_checked_revision(
        checked_revision, dirty_override=checked_revision_dirty
    )

    def _exec(wd: Path) -> dict[str, Any]:
        s0 = _run_stage0_scenario_a_slice(wd)
        s3, stage3_parent_kernel = _run_stage3_historical_totals()
        s6 = _run_stage6_v05_paired_transfers(
            wd,
            stage3_ulsd_bbl=float(s3["baseline_0910_ulsd_bbl"]),
        )
        s1 = _run_stage1_source_and_d02(
            cap_before_cutoff_bpd=cap_before_cutoff_bpd,
            proposed_feed_bpd=proposed_feed_bpd,
            cumulative_accepted_mass_kg=float(s6["cumulative_accepted_mass_kg"]),
        )
        s2 = _run_stage2_cutoff_views(
            cap_before_cutoff_bpd=cap_before_cutoff_bpd,
            cap_after_cutoff_bpd=cap_after_cutoff_bpd,
        )
        s4 = _run_stage4_v11_parent_isolation()
        s5 = _run_stage5_cap_bounds_j16(
            cap_after_cutoff_bpd=cap_after_cutoff_bpd,
            proposed_feed_bpd=proposed_feed_bpd,
            probe_feed_bpd=probe_feed_bpd,
        )
        s7 = _run_stage7_v04_authorized_effects(
            wd,
            proposed_feed_bpd=proposed_feed_bpd,
            effective_cap_bpd=float(s5["effective_cap_bpd"]),
            stage3_parent_kernel=stage3_parent_kernel,
        )
        first_failing_example = {
            "event_id": TRACE_EVENT_ID,
            "revision": TRACE_REVISION,
            "branch_id": str(s7["branch_id"]),
            "requested_feed_bpd": s7["cap_exceeded_requested_feed_bpd"],
            "effective_cap_bpd": float(s5["effective_cap_bpd"]),
            "status": s7["cap_exceeded_status"],
            "reason": s7["cap_exceeded_reason"],
            "effects_after": s7["cap_exceeded_effects_after"],
            "applied_to_stage3_branch": False,
        }
        if s7.get("applied_to_stage3_branch"):
            passing_control: dict[str, Any] = {
                "event_id": TRACE_EVENT_ID,
                "applied_event_id": s7["applied_event_id"],
                "revision": TRACE_REVISION,
                "branch_id": "scn-a-baseline",
                "proposed_feed_bpd": proposed_feed_bpd,
                "effective_cap_bpd": float(s5["effective_cap_bpd"]),
                "cumulative_accepted_mass_kg": float(s6["cumulative_accepted_mass_kg"]),
                "applied_to_stage3_branch": True,
                "applied_state_digest": s7["applied_state_digest"],
                "effects_after": s7["effects_after_race"],
                "receipts_after": s7["receipts_after_race"],
            }
        elif _include_controls:
            with tempfile.TemporaryDirectory() as ctrl_tmp:
                ctrl = run_j17_scenario_a_trace(
                    work_dir=Path(ctrl_tmp),
                    checked_revision=rev_sha,
                    checked_revision_dirty=rev_dirty,
                    _include_controls=False,
                )
            passing_control = ctrl["passing_control"]
        else:
            passing_control = {}
        checks_not_run = [
            "approved_real_refinery_dataset_inputs_are_synthetic_and_scenario_assumption",
            "live_plc_scada_historian_stream_and_physical_sensor_calibration",
            "live_postgresql_fastapi_workspace_http_session_and_rbac",
            "live_r2_object_store_publication_and_ece_replay",
            "separate_check_sh_suites_crosshair_quint_z3_and_living_docs",
            "separate_shift_log_table_persistence_not_in_scenario_a_slice",
            "unbounded_formal_proofs_for_all_crosshair_checks_6_bounded_interval_searches_and_5_finite_cases",
            "wm2_casadi_dreal4_continuous_dynamics_and_jacobian_checks",
        ]
        body = {
            "schema": "ppc-j17-scenario-a-trace/1",
            "event_id": TRACE_EVENT_ID,
            "unit_id": "4B",
            "revision": TRACE_REVISION,
            "receipt_id": "RCP-SCNA-001",
            "checked_revision": rev_sha,
            "checked_revision_dirty": rev_dirty,
            "checks_not_run": checks_not_run,
            "provenance_class": "DERIVED",
            "stages": {
                "stage0_scenario_a_slice": s0,
                "stage1_source_and_d02": s1,
                "stage2_cutoff_views": s2,
                "stage3_historical_totals": s3,
                "stage4_v11_parent_isolation": s4,
                "stage5_cap_bounds_j16": s5,
                "stage6_v05_paired_transfers": s6,
                "stage7_v04_authorized_effects": s7,
            },
            "first_failing_example": first_failing_example,
            "passing_control": passing_control,
        }
        digest = _sha256_hex(_canonical_json_bytes(body))
        return {**body, "trace_digest": digest}

    if work_dir is not None:
        return _exec(Path(work_dir))
    with tempfile.TemporaryDirectory() as tmp:
        return _exec(Path(tmp))
