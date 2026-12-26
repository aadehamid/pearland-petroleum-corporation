"""Executable witness replay harness linking the registered Quint specs to Python (J34 / #152).

Top-level imports stay strictly stdlib-only so CrossHair and lightweight checks can import
the pure helpers without installing numpy, scipy, pyyaml, or deltalake. Runtime modules are
imported lazily inside the replay functions.

Governing authorities: ADR-0050, ADR-0071, ADR-0072 (Conditions 14.2 and 15.1), ADR-0087,
ADR-0090.
"""
from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import tempfile
from typing import Any, Callable, Mapping, Sequence
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
QUINT_DIR = REPO_ROOT / "verification" / "quint"
OT_TAGS_V2_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_ot_tags_v2.yaml"
POLICY_THRESHOLDS_PATH = REPO_ROOT / "schemas" / "policy_thresholds.yaml"

EXPECTED_MODEL_DEPTHS: dict[str, tuple[str, int]] = {
    "po01_tank_bounds": ("safety_all", 8),
    "po03_idempotency": ("safety_all", 10),
    "po08_noninterference": ("non_interference", 8),
    "po09_branch_isolation": ("safety_all", 10),
    "po10_policy_authorization": ("safety_all", 8),
    "po14_sis_safety": ("safety_all", 10),
    "po15_sparkplug_lifecycle": ("safety_all", 10),
    "po19_tank_cert_and_crude_switch": ("safety_all", 12),
    "j29_delivery_isolation": ("safety_all", 10),
    "wm2_authority": ("safety_all", 10),
    "wm2_runtime": ("safety_all", 8),
}

ORIGINAL_SIX_MUTANTS: frozenset[str] = frozenset({
    "po14_mutant_1oo3",
    "po14_mutant_nolatch",
    "po15_mutant_nowrap",
    "po19_mutant_close_before_open",
    "po19_mutant_uncertified_feed",
    "po19_mutant_double_switch",
})

ALL_REGISTERED_MUTANTS: dict[str, str] = {
    "po03_mutant_order": "po03_idempotency",
    "po03_mutant_bytes": "po03_idempotency",
    "po09_mutant_parent": "po09_branch_isolation",
    "po09_mutant_checkpoint": "po09_branch_isolation",
    "po09_mutant_stream": "po09_branch_isolation",
    "po09_mutant_origin": "po09_branch_isolation",
    "po10_mutant_expiry": "po10_policy_authorization",
    "po10_mutant_replay": "po10_policy_authorization",
    "po10_mutant_duplicate": "po10_policy_authorization",
    "po14_mutant_1oo3": "po14_sis_safety",
    "po14_mutant_nolatch": "po14_sis_safety",
    "po15_mutant_nowrap": "po15_sparkplug_lifecycle",
    "po19_mutant_close_before_open": "po19_tank_cert_and_crude_switch",
    "po19_mutant_uncertified_feed": "po19_tank_cert_and_crude_switch",
    "po19_mutant_double_switch": "po19_tank_cert_and_crude_switch",
    "j29_mutant_global_key": "j29_delivery_isolation",
    "j29_mutant_early_load2": "j29_delivery_isolation",
    "j29_mutant_late_leak": "j29_delivery_isolation",
    "wm2_mutant_allow_over_deny": "wm2_authority",
    "wm2_mutant_expired_grant": "wm2_authority",
    "wm2_mutant_backdated_grant": "wm2_authority",
    "wm2_mutant_revoked_grant": "wm2_authority",
    "wm2_mutant_retroactive_revocation": "wm2_authority",
    "wm2_mutant_session_cutoff": "wm2_authority",
    "wm2_mutant_permit_as_release": "wm2_authority",
    "wm2_mutant_access_as_permit": "wm2_authority",
    "wm2_mutant_release_by_requester": "wm2_authority",
    "wm2_mutant_self_approval": "wm2_authority",
    "wm2_mutant_level_two_write": "wm2_authority",
    "wm2rt_mutant_close_forgets_unknown_costs": "wm2_runtime",
    "wm2rt_mutant_one_cent_imbalance": "wm2_runtime",
    "wm2rt_mutant_tier_jump": "wm2_runtime",
    "wm2rt_mutant_ledger_moves_at_handoff": "wm2_runtime",
    "wm2rt_mutant_dropped_restore_tail": "wm2_runtime",
    "wm2rt_mutant_non_writer": "wm2_runtime",
    "wm2rt_mutant_stray_write_kept": "wm2_runtime",
    "wm2rt_mutant_duplicate_applies_again": "wm2_runtime",
    "wm2rt_mutant_other_content_replaces_the_first": "wm2_runtime",
    "wm2rt_mutant_entry_without_its_row": "wm2_runtime",
    "wm2rt_mutant_cost_entry_without_its_row": "wm2_runtime",
    "wm2rt_mutant_outbox_out_of_order": "wm2_runtime",
    "wm2rt_mutant_dead_letter_overtakes": "wm2_runtime",
    "wm2rt_mutant_dead_letter_dropped": "wm2_runtime",
    "wm2rt_mutant_partial_fork": "wm2_runtime",
    "wm2rt_mutant_gap_reported_as_restored_later": "wm2_runtime",
}

CONDITION_14_2_NOTE = (
    "ADR-0072 Condition 14.2: ot/sis_safety.py stays isolated from the world kernel "
    "and WM-2 FCC model; this harness imports neither together with SIS."
)

CONDITION_15_1_OPEN_NOTE = (
    "ADR-0072 Condition 15.1 (OPEN): 'restart with buffer' appears in the PO-15 "
    "valid-domain cell but is not modeled in po15_sparkplug_lifecycle.qnt. No claim "
    "expansion beyond the registered Quint specification is made here."
)

OPEN_PREREQUISITE_ISSUES: dict[str, str] = {
    "J05": "#126 (CLOSED)",
    "J14": "#135 (CLOSED)",
    "J17": "#138 (OPEN)",
    "J19": "#139 (CLOSED)",
    "J20": "#140 (CLOSED)",
    "J23": "#143 (OPEN)",
}

PO19_ACTION_LABELS: tuple[str, ...] = (
    "t2_finish_receive",
    "t2_take_sample",
    "t2_assay_result(true)",
    "t2_assay_result(false)",
    "t2_start_receive",
    "t1_start_receive",
    "t1_finish_receive",
    "t1_take_sample",
    "t1_assay_result(true)",
    "t1_assay_result(false)",
    "toggle_t1_dispatch(true)",
    "toggle_t1_dispatch(false)",
    "toggle_t2_dispatch(true)",
    "toggle_t2_dispatch(false)",
    "line_up_switch_1_to_2",
    "line_up_switch_2_to_1",
    "switch_equalize_hold",
    "open_incoming_overlap",
    "complete_switch",
    "abort_switch",
)


@dataclass(frozen=True)
class ModelRegistryEntry:
    model: str
    qnt_path: str
    invariant: str
    min_depth: int
    mutants: tuple[str, ...]
    original_mutants: tuple[str, ...]
    runtime_entry_points: tuple[str, ...]
    uncovered_or_abstracted_labels: tuple[str, ...]


MODEL_REGISTRY: dict[str, ModelRegistryEntry] = {
    "po01_tank_bounds": ModelRegistryEntry(
        model="po01_tank_bounds",
        qnt_path="verification/quint/po01_tank_bounds.qnt",
        invariant="safety_all",
        min_depth=8,
        mutants=(),
        original_mutants=(),
        runtime_entry_points=("generators.equations.step_tank_with_exact_crossing",),
        uncovered_or_abstracted_labels=(
            "integer_bbl_vs_continuous_kg_units",
            "rule_block_not_separate_in_qnt",
            "loss_rate_kg_s_abstracted_in_qnt",
            "step_tank_non_finite_input_not_explicitly_guarded_in_python",
            "negative_outflow_refusal_modeled_in_qnt_not_replayed",
            "cumulative_multistep_conservation_modeled_in_qnt_not_replayed",
        ),
    ),
    "po03_idempotency": ModelRegistryEntry(
        model="po03_idempotency",
        qnt_path="verification/quint/po03_idempotency.qnt",
        invariant="safety_all",
        min_depth=10,
        mutants=("po03_mutant_order", "po03_mutant_bytes"),
        original_mutants=(),
        runtime_entry_points=(
            "integration.outbox_inbox_service.AtomicStagingInboxService",
            "lakehouse.delta.publisher.write_delta_table_idempotent",
        ),
        uncovered_or_abstracted_labels=(
            "partition_revision_and_sequence_monotonicity_abstracted_in_qnt",
            "finance_outbox_adapter_outside_po03_qnt",
            "external_nats_broker_transport_substituted_with_in_process_calls",
            "tampered_sink_bytes_modeled_in_qnt_not_replayed",
            "out_of_order_txn2_before_txn1_modeled_in_qnt_not_replayed",
        ),
    ),
    "po08_noninterference": ModelRegistryEntry(
        model="po08_noninterference",
        qnt_path="verification/quint/po08_noninterference.qnt",
        invariant="non_interference",
        min_depth=8,
        mutants=(),
        original_mutants=(),
        runtime_entry_points=(
            "lakehouse.delta.reader_as_of.select_reader_as_of",
            "lakehouse.delta.reader_as_of.grant_allows",
        ),
        uncovered_or_abstracted_labels=(
            "supersession_chain_cycles_and_forks_abstracted_in_qnt",
            "multi_row_effective_interval_windows_abstracted_in_qnt",
            "channel_and_purpose_grant_dimensions_collapsed_to_bool_in_qnt",
            "post_cutoff_retraction_retention_modeled_in_qnt_not_replayed",
        ),
    ),
    "po09_branch_isolation": ModelRegistryEntry(
        model="po09_branch_isolation",
        qnt_path="verification/quint/po09_branch_isolation.qnt",
        invariant="safety_all",
        min_depth=10,
        mutants=(
            "po09_mutant_parent",
            "po09_mutant_checkpoint",
            "po09_mutant_stream",
            "po09_mutant_origin",
        ),
        original_mutants=(),
        runtime_entry_points=("generators.world_kernel.RefineryWorldKernel",),
        uncovered_or_abstracted_labels=(
            "non_hcu_unit_events_abstracted_in_qnt",
            "checkpoint_tamper_rejection_outside_qnt",
            "fixed_72_minute_tick_in_qnt_vs_arbitrary_advance_to_in_python",
        ),
    ),
    "po10_policy_authorization": ModelRegistryEntry(
        model="po10_policy_authorization",
        qnt_path="verification/quint/po10_policy_authorization.qnt",
        invariant="safety_all",
        min_depth=8,
        mutants=("po10_mutant_expiry", "po10_mutant_replay", "po10_mutant_duplicate"),
        original_mutants=(),
        runtime_entry_points=("policy.engine.PolicyGateService",),
        uncovered_or_abstracted_labels=(
            "auto_execute_rate_limit_abstracted_in_qnt",
            "escalate_tier_3_abstracted_in_qnt",
            "wrong_actor_execution_modeled_in_qnt_not_replayed",
            "revoked_role_execution_modeled_in_qnt_not_replayed",
            "wrong_auth_id_execution_modeled_in_qnt_not_replayed",
            "prohibited_action_execution_modeled_in_qnt_not_replayed",
            "payload_digest_mismatch_auth_modeled_in_qnt_not_replayed",
            "unapproved_proposal_execution_modeled_in_qnt_not_replayed",
            "session_refresh_race_and_http_auth_outside_qnt",
            "discrete_ticks_0_to_3_in_qnt_vs_microsecond_utc_in_python",
        ),
    ),
    "po14_sis_safety": ModelRegistryEntry(
        model="po14_sis_safety",
        qnt_path="verification/quint/po14_sis_safety.qnt",
        invariant="safety_all",
        min_depth=10,
        mutants=("po14_mutant_1oo3", "po14_mutant_nolatch"),
        original_mutants=("po14_mutant_1oo3", "po14_mutant_nolatch"),
        runtime_entry_points=(
            "ot.sis_safety.evaluate_2oo3_vote",
            "ot.sis_safety.CauseAndEffectMatrix",
            "ot.sis_safety.IsolatedSafetyInstrumentedSystem",
        ),
        uncovered_or_abstracted_labels=(
            "single_sif_in_qnt_vs_4_sif_matrix_in_python",
            "analog_trip_setpoint_and_non_finite_bad_conversion_outside_qnt",
            "caller_declared_bpcs_isolation_per_adr0072_14_4",
            "isolated_from_kernel_and_wm2_per_adr0072_14_2",
            "authorized_restart_refusal_modeled_in_qnt_not_replayed",
        ),
    ),
    "po15_sparkplug_lifecycle": ModelRegistryEntry(
        model="po15_sparkplug_lifecycle",
        qnt_path="verification/quint/po15_sparkplug_lifecycle.qnt",
        invariant="safety_all",
        min_depth=10,
        mutants=("po15_mutant_nowrap",),
        original_mutants=("po15_mutant_nowrap",),
        runtime_entry_points=(
            "ot.opcua_sparkplug_v2.SparkplugBOutagePublisherV2",
            "ot.opcua_sparkplug_v2.verify_sparkplug_trace",
        ),
        uncovered_or_abstracted_labels=(
            "restart_with_buffer_not_modeled_in_qnt_adr0072_15_1",
            "ddeath_message_not_modeled_in_qnt",
            "two_tag_abstraction_vs_22_tag_v2_contract",
            "uncertain_quality_collapsed_with_bad_in_qnt",
            "connect_noop_while_online_modeled_in_qnt_not_replayed",
            "disconnect_noop_while_offline_modeled_in_qnt_not_replayed",
        ),
    ),
    "po19_tank_cert_and_crude_switch": ModelRegistryEntry(
        model="po19_tank_cert_and_crude_switch",
        qnt_path="verification/quint/po19_tank_cert_and_crude_switch.qnt",
        invariant="safety_all",
        min_depth=12,
        mutants=(
            "po19_mutant_close_before_open",
            "po19_mutant_uncertified_feed",
            "po19_mutant_double_switch",
        ),
        original_mutants=(
            "po19_mutant_close_before_open",
            "po19_mutant_uncertified_feed",
            "po19_mutant_double_switch",
        ),
        runtime_entry_points=("generators.wm3_plantwide_aging.PO19TankCertAndCrudeSwitchSM",),
        uncovered_or_abstracted_labels=(
            "physical_blend_composition_conservation_tracked_in_j23_not_qnt",
            "tank_level_hydraulics_outside_discrete_sm",
        ),
    ),
    "j29_delivery_isolation": ModelRegistryEntry(
        model="j29_delivery_isolation",
        qnt_path="verification/quint/j29_delivery_isolation.qnt",
        invariant="safety_all",
        min_depth=10,
        mutants=(
            "j29_mutant_global_key",
            "j29_mutant_early_load2",
            "j29_mutant_late_leak",
        ),
        original_mutants=(),
        runtime_entry_points=(
            "evaluations.j29_customer_delivery.parse_j29_source",
            "evaluations.j29_customer_delivery.check_decision_view_immutability",
            "evaluations.j29_harness._make_recovery_event",
        ),
        uncovered_or_abstracted_labels=(
            "microsecond_utc_formatting_checked_in_hypothesis_not_qnt",
            "sqlite_delta_crash_subprocess_checked_in_r11_t30_not_qnt",
        ),
    ),
    "wm2_authority": ModelRegistryEntry(
        model="wm2_authority",
        qnt_path="verification/quint/wm2_authority.qnt",
        invariant="safety_all",
        min_depth=10,
        mutants=(
            "wm2_mutant_allow_over_deny",
            "wm2_mutant_expired_grant",
            "wm2_mutant_backdated_grant",
            "wm2_mutant_revoked_grant",
            "wm2_mutant_retroactive_revocation",
            "wm2_mutant_session_cutoff",
            "wm2_mutant_permit_as_release",
            "wm2_mutant_access_as_permit",
            "wm2_mutant_release_by_requester",
            "wm2_mutant_self_approval",
            "wm2_mutant_level_two_write",
        ),
        original_mutants=(),
        runtime_entry_points=(
            "integration.v2.authority.access_decision",
            "integration.v2.authority.authority_decision",
            "integration.v2.authority.lot_release_in_force",
            "integration.v2.authority.maker_checker_problems",
            "integration.v2.authority.ot_write_decision",
        ),
        uncovered_or_abstracted_labels=(
            "integer_ticks_in_qnt_vs_utc_z_microseconds_in_python",
            "one_grant_one_resource_in_qnt_vs_grant_lists_in_python",
            "identity_resolution_and_delegation_checked_in_unit_tests_not_qnt",
            "permit_type_equipment_area_work_order_and_status_checked_in_unit_tests_not_qnt",
            "release_and_permit_expiry_revocation_and_disposition_checked_in_unit_tests_not_qnt",
            "session_expiry_checked_in_unit_tests_and_crosshair_not_qnt",
            "deny_has_no_end_or_revocation_in_qnt_vs_full_deny_records_in_python",
            "dispatch_and_work_read_the_latest_access_decision_in_qnt_vs_one_decision_per_request_in_python",
            "approval_expiry_and_escalation_checked_in_unit_tests_and_crosshair_not_qnt",
            "r22_decision_history_checked_in_unit_tests_not_qnt",
        ),
    ),
    "wm2_runtime": ModelRegistryEntry(
        model="wm2_runtime",
        qnt_path="verification/quint/wm2_runtime.qnt",
        invariant="safety_all",
        min_depth=8,
        mutants=(
            "wm2rt_mutant_close_forgets_unknown_costs",
            "wm2rt_mutant_one_cent_imbalance",
            "wm2rt_mutant_tier_jump",
            "wm2rt_mutant_ledger_moves_at_handoff",
            "wm2rt_mutant_dropped_restore_tail",
            "wm2rt_mutant_non_writer",
            "wm2rt_mutant_stray_write_kept",
            "wm2rt_mutant_duplicate_applies_again",
            "wm2rt_mutant_other_content_replaces_the_first",
            "wm2rt_mutant_entry_without_its_row",
            "wm2rt_mutant_cost_entry_without_its_row",
            "wm2rt_mutant_outbox_out_of_order",
            "wm2rt_mutant_dead_letter_overtakes",
            "wm2rt_mutant_dead_letter_dropped",
            "wm2rt_mutant_partial_fork",
            "wm2rt_mutant_gap_reported_as_restored_later",
        ),
        original_mutants=(),
        runtime_entry_points=(
            "integration.v2.state_authority.CommandBus.dispatch",
            "integration.v2.finance_outbox.FinanceOutbox.deliver",
            "integration.v2.finance_outbox.recovered",
            "integration.v2.subledger.close_decision",
            "generators.v2.branch_runtime.BranchRuntime.finance",
            "generators.v2.branch_runtime.BranchRuntime.advance_to",
            "generators.v2.branch_runtime.BranchRuntime.checkpoint",
            "generators.v2.branch_runtime.BranchRuntime.restore",
            "generators.v2.branch_runtime.BranchRuntime.fork",
            "integration.v2.fidelity_tiers.handoff_record",
        ),
        uncovered_or_abstracted_labels=(
            "two_command_kinds_in_qnt_vs_nine_command_types_in_python",
            "counters_in_qnt_vs_journal_entries_pools_and_lots_in_python",
            "mass_jump_in_units_of_the_tolerance_in_qnt_vs_relative_floats_in_python",
            "element_sulfur_and_energy_totals_checked_in_unit_tests_and_crosshair_not_qnt",
            "one_period_in_qnt_vs_period_order_checked_in_crosshair_and_z3",
            "imbalance_is_set_by_a_fault_in_qnt_and_given_to_close_decision_in_the_replay_because_the_subledger_refuses_an_unbalanced_entry",
            "one_own_entry_of_finance_in_qnt_vs_any_number_in_python",
            "restore_ends_the_run_in_qnt_vs_replay_after_restore_in_python",
            "resource_queue_checked_in_unit_tests_hypothesis_and_crosshair_not_qnt",
            "gated_commands_checked_in_wm2_authority_and_unit_tests_not_in_this_model",
            "sqlite_wal_files_checked_in_unit_tests_not_qnt",
            "fork_child_takes_no_steps_in_qnt_vs_parent_isolation_checked_in_unit_tests_and_po09",
        ),
    ),
}


@dataclass(frozen=True)
class StepRecord:
    step_index: int
    initial_state: dict[str, Any]
    action_label: str
    inputs: dict[str, Any]
    guard_result: str  # "ENABLED" | "REFUSED"
    side_effects: dict[str, Any]
    final_state: dict[str, Any]


@dataclass(frozen=True)
class ModelReplayResult:
    model: str
    invariant: str
    min_depth: int
    runtime_entry_points: tuple[str, ...]
    expected_trace: list[dict[str, Any]]
    actual_trace: list[dict[str, Any]]
    first_divergence: dict[str, Any] | None
    uncovered_or_abstracted_labels: tuple[str, ...]
    extra: dict[str, Any]

    @property
    def passed(self) -> bool:
        return self.first_divergence is None


# ---------------------------------------------------------------------------
# Pure-Python helpers suitable for CrossHair symbolic checking (ADR-0090)
# ---------------------------------------------------------------------------


def sis_2oo3_vote_matches_spec(mask: int) -> bool:
    """Return True iff ot.sis_safety.evaluate_2oo3_vote matches PO-14 Quint for bitmask 0..63.

    Bits 0..2 encode (v1, v2, v3) violations; bits 3..5 encode (b1, b2, b3) bad flags.
    """
    if isinstance(mask, bool) or not isinstance(mask, int) or mask < 0 or mask > 63:
        raise ValueError(f"mask must be an int in 0..63, got {mask!r}")
    from ot.sis_safety import evaluate_2oo3_vote

    v1 = bool(mask & 1)
    v2 = bool(mask & 2)
    v3 = bool(mask & 4)
    b1 = bool(mask & 8)
    b2 = bool(mask & 16)
    b3 = bool(mask & 32)
    bad_cnt = int(b1) + int(b2) + int(b3)
    healthy_viol = (
        int((not b1) and v1) + int((not b2) and v2) + int((not b3) and v3)
    )
    spec_trip = (
        bad_cnt >= 2
        or (bad_cnt == 1 and healthy_viol >= 1)
        or (bad_cnt == 0 and healthy_viol >= 2)
    )
    impl_trip, _mode = evaluate_2oo3_vote((v1, v2, v3), (b1, b2, b3))
    return impl_trip == spec_trip


def seq_wrap_mod256(seq: int) -> int:
    """Increment an unsigned byte sequence number modulo 256 (PO-15 inc_u8)."""
    if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0 or seq > 255:
        raise ValueError(f"seq must be an int in 0..255, got {seq!r}")
    return 0 if seq >= 255 else seq + 1


def po19_switch_is_active(state_name: str) -> bool:
    """Return True iff PO-19 switch state is active (LINED_UP or OVERLAP_OPEN)."""
    if not isinstance(state_name, str):
        raise ValueError(f"state_name must be a str, got {state_name!r}")
    return state_name in ("LINED_UP", "OVERLAP_OPEN")


def _values_equal(a: Any, b: Any) -> bool:
    """Compare values with strict type equality (True != 1) and explicit NaN handling."""
    if type(a) is not type(b):
        return False
    if isinstance(a, float):
        if math.isnan(a) or math.isnan(b):
            return math.isnan(a) and math.isnan(b)
        return a == b
    if isinstance(a, list):
        return len(a) == len(b) and all(_values_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, tuple):
        return len(a) == len(b) and all(_values_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        if len(a) != len(b):
            return False
        b_items = list(b.items())
        used = [False] * len(b_items)
        for ak, av in a.items():
            found = False
            for j, (bk, bv) in enumerate(b_items):
                if not used[j] and _values_equal(ak, bk) and _values_equal(av, bv):
                    used[j] = True
                    found = True
                    break
            if not found:
                return False
        return True
    return a == b


def first_divergent_step(
    expected_trace: Sequence[Any],
    actual_trace: Sequence[Any],
) -> int | None:
    """Return the lowest index where expected_trace and actual_trace differ, or None."""
    shared = len(expected_trace) if len(expected_trace) < len(actual_trace) else len(actual_trace)
    for idx in range(shared):
        if not _values_equal(expected_trace[idx], actual_trace[idx]):
            return idx
    if len(expected_trace) != len(actual_trace):
        return shared
    return None


def _build_divergence(
    expected_trace: Sequence[dict[str, Any]],
    actual_trace: Sequence[dict[str, Any]],
) -> dict[str, Any] | None:
    idx = first_divergent_step(expected_trace, actual_trace)
    if idx is None:
        return None
    exp_item = expected_trace[idx] if idx < len(expected_trace) else None
    act_item = actual_trace[idx] if idx < len(actual_trace) else None
    action_label = None
    if isinstance(exp_item, Mapping):
        action_label = exp_item.get("action_label")
    if action_label is None and isinstance(act_item, Mapping):
        action_label = act_item.get("action_label")
    return {
        "step_index": idx,
        "action_label": action_label,
        "expected": exp_item,
        "actual": act_item,
    }


def _pack_result(
    model: str,
    expected: list[StepRecord],
    actual: list[StepRecord],
    extra: dict[str, Any] | None = None,
) -> ModelReplayResult:
    entry = MODEL_REGISTRY[model]
    exp_dicts = [asdict(r) for r in expected]
    act_dicts = [asdict(r) for r in actual]
    return ModelReplayResult(
        model=entry.model,
        invariant=entry.invariant,
        min_depth=entry.min_depth,
        runtime_entry_points=entry.runtime_entry_points,
        expected_trace=exp_dicts,
        actual_trace=act_dicts,
        first_divergence=_build_divergence(exp_dicts, act_dicts),
        uncovered_or_abstracted_labels=entry.uncovered_or_abstracted_labels,
        extra=extra or {},
    )


def _normalize_float(val: float) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"Expected int or float (not bool), got {val!r}")
    if isinstance(val, int) and abs(val) > (1 << 53):
        raise ValueError(f"Integer magnitude exceeds IEEE-754 exact range: {val!r}")
    fval = float(val)
    return round(fval, 9) if math.isfinite(fval) else fval


# ---------------------------------------------------------------------------
# 1. PO-01 Tank bounds & exact intra-step crossing
# ---------------------------------------------------------------------------


def replay_po01_tank_bounds() -> ModelReplayResult:
    from generators.equations import OutOfEnvelopeError, step_tank_with_exact_crossing

    cases = [
        ("enabled_in_bounds", 10000.0, 1000.0, 12000.0, 500.0, 200.0, 2.0, "throttle"),
        ("exact_crossing_max_divert", 11500.0, 1000.0, 12000.0, 1000.0, 0.0, 1.0, "divert"),
        ("exact_crossing_min_throttle", 1500.0, 1000.0, 12000.0, 0.0, 1000.0, 1.0, "throttle"),
        ("exact_crossing_max_block", 11500.0, 1000.0, 12000.0, 1000.0, 100.0, 1.0, "block"),
        ("refuse_negative_inflow", 10000.0, 1000.0, 12000.0, -50.0, 0.0, 1.0, "throttle"),
        ("refuse_nonpositive_dt", 10000.0, 1000.0, 12000.0, 100.0, 0.0, 0.0, "throttle"),
        ("refuse_opening_out_of_bounds", 13000.0, 1000.0, 12000.0, 0.0, 0.0, 1.0, "throttle"),
    ]
    expected = [
        StepRecord(
            0, {"opening_mass_kg": 10000.0}, "enabled_in_bounds",
            {"in_rate": 500.0, "out_rate": 200.0, "dt_s": 2.0, "rule": "throttle"},
            "ENABLED",
            {
                "crossing": False,
                "diverted_kg": 0.0,
                "bound": None,
                "accepted_inflow_kg": 1000.0,
                "accepted_outflow_kg": 400.0,
                "crossing_time_s": None,
                "mass_residual_kg": 0.0,
            },
            {"closing_mass_kg": 10600.0},
        ),
        StepRecord(
            1, {"opening_mass_kg": 11500.0}, "exact_crossing_max_divert",
            {"in_rate": 1000.0, "out_rate": 0.0, "dt_s": 1.0, "rule": "divert"},
            "ENABLED",
            {
                "crossing": True,
                "diverted_kg": 500.0,
                "bound": "MAX",
                "accepted_inflow_kg": 500.0,
                "accepted_outflow_kg": 0.0,
                "crossing_time_s": 0.5,
                "mass_residual_kg": 0.0,
            },
            {"closing_mass_kg": 12000.0},
        ),
        StepRecord(
            2, {"opening_mass_kg": 1500.0}, "exact_crossing_min_throttle",
            {"in_rate": 0.0, "out_rate": 1000.0, "dt_s": 1.0, "rule": "throttle"},
            "ENABLED",
            {
                "crossing": True,
                "diverted_kg": 500.0,
                "bound": "MIN",
                "accepted_inflow_kg": 0.0,
                "accepted_outflow_kg": 500.0,
                "crossing_time_s": 0.5,
                "mass_residual_kg": 0.0,
            },
            {"closing_mass_kg": 1000.0},
        ),
        StepRecord(
            3, {"opening_mass_kg": 11500.0}, "exact_crossing_max_block",
            {"in_rate": 1000.0, "out_rate": 100.0, "dt_s": 1.0, "rule": "block"},
            "ENABLED",
            {
                "crossing": True,
                "diverted_kg": 444.444444444,
                "bound": "MAX",
                "accepted_inflow_kg": 555.555555556,
                "accepted_outflow_kg": 100.0,
                "crossing_time_s": 0.555555556,
                "mass_residual_kg": 0.0,
            },
            {"closing_mass_kg": 11955.555555556},
        ),
        StepRecord(
            4, {"opening_mass_kg": 10000.0}, "refuse_negative_inflow",
            {"in_rate": -50.0, "out_rate": 0.0, "dt_s": 1.0, "rule": "throttle"},
            "REFUSED", {"error_type": "ValueError"},
            {"closing_mass_kg": 10000.0},
        ),
        StepRecord(
            5, {"opening_mass_kg": 10000.0}, "refuse_nonpositive_dt",
            {"in_rate": 100.0, "out_rate": 0.0, "dt_s": 0.0, "rule": "throttle"},
            "REFUSED", {"error_type": "ValueError"},
            {"closing_mass_kg": 10000.0},
        ),
        StepRecord(
            6, {"opening_mass_kg": 13000.0}, "refuse_opening_out_of_bounds",
            {"in_rate": 0.0, "out_rate": 0.0, "dt_s": 1.0, "rule": "throttle"},
            "REFUSED", {"error_type": "OutOfEnvelopeError"},
            {"closing_mass_kg": 13000.0},
        ),
    ]
    actual: list[StepRecord] = []
    for idx, (label, opening, min_m, max_m, in_r, out_r, dt_s, rule) in enumerate(cases):
        inputs = {"in_rate": in_r, "out_rate": out_r, "dt_s": dt_s, "rule": rule}
        try:
            res = step_tank_with_exact_crossing(
                opening, min_m, max_m, in_r, out_r, dt_s, rule=rule
            )
            actual.append(
                StepRecord(
                    idx,
                    {"opening_mass_kg": opening},
                    label,
                    inputs,
                    "ENABLED",
                    {
                        "crossing": res.crossing_occurred,
                        "diverted_kg": _normalize_float(res.diverted_or_blocked_kg),
                        "bound": res.crossing_bound,
                        "accepted_inflow_kg": _normalize_float(res.accepted_inflow_kg),
                        "accepted_outflow_kg": _normalize_float(res.accepted_outflow_kg),
                        "crossing_time_s": _normalize_float(res.crossing_time_s) if res.crossing_time_s is not None else None,
                        "mass_residual_kg": _normalize_float(res.mass_residual_kg),
                    },
                    {"closing_mass_kg": _normalize_float(res.closing_mass_kg)},
                )
            )
        except (ValueError, OutOfEnvelopeError) as exc:
            actual.append(
                StepRecord(
                    idx,
                    {"opening_mass_kg": opening},
                    label,
                    inputs,
                    "REFUSED",
                    {"error_type": type(exc).__name__},
                    {"closing_mass_kg": opening},
                )
            )
    # Observe non-finite input behavior honestly without altering equations.py
    nan_behavior: str
    try:
        nan_res = step_tank_with_exact_crossing(
            10000.0, 1000.0, 12000.0, math.nan, 0.0, 1.0, rule="throttle"
        )
        nan_behavior = (
            "accepted_nan_closing"
            if math.isnan(nan_res.closing_mass_kg)
            else f"accepted_{nan_res.closing_mass_kg}"
        )
    except ValueError:
        nan_behavior = "rejected_value_error"
    return _pack_result("po01_tank_bounds", expected, actual, {"nan_inflow_observed": nan_behavior})


# ---------------------------------------------------------------------------
# 2. PO-03 Idempotency across Crash Point 1 and Crash Point 2
# ---------------------------------------------------------------------------


def _sha256_str(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _po03_event(
    dkey: str,
    event_id: str,
    seq: int,
    rev: int,
    payload: dict[str, Any],
    *,
    override_digest: str | None = None,
) -> dict[str, Any]:
    payload_json = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return {
        "delivery_key": dkey,
        "event_id": event_id,
        "source_system": "refinery_sqlite",
        "branch_id": "baseline",
        "partition_key": "unit:4B",
        "source_sequence": seq,
        "source_revision": rev,
        "event_type": "HCU_DERATE_EVENT",
        "effective_at_utc": "2026-06-15T08:15:00Z",
        "recorded_at_utc": "2026-06-15T08:15:00Z",
        "published_at_utc": "2026-06-15T08:15:30Z",
        "payload_digest": override_digest if override_digest is not None else _sha256_str(payload_json),
        "payload_json": payload_json,
    }


def replay_po03_idempotency() -> ModelReplayResult:
    from integration.outbox_inbox_service import AtomicStagingInboxService
    from lakehouse.delta.publisher import write_delta_table_idempotent

    expected = [
        StepRecord(
            0, {"staging": 0, "quarantine": 0}, "deliver_event_cp1_crash",
            {"delivery_key": "DK1", "crash_before_ack": True},
            "ENABLED", {"raised": "RuntimeError"}, {"staging": 1, "quarantine": 0},
        ),
        StepRecord(
            1, {"staging": 1, "quarantine": 0}, "deliver_event_duplicate_retry",
            {"delivery_key": "DK1"},
            "ENABLED", {"status": "IDEMPOTENT_DUPLICATE"}, {"staging": 1, "quarantine": 0},
        ),
        StepRecord(
            2, {"staging": 1, "quarantine": 0}, "deliver_event_tampered_conflict",
            {"delivery_key": "DK1", "tampered": True},
            "ENABLED", {"status": "CONFLICT_QUARANTINED"}, {"staging": 1, "quarantine": 1},
        ),
        StepRecord(
            3, {"staging": 1, "quarantine": 1}, "refuse_blank_delivery_key",
            {"delivery_key": "   "},
            "REFUSED", {"error_type": "ValueError"}, {"staging": 1, "quarantine": 1},
        ),
        StepRecord(
            4, {"staging": 1, "quarantine": 1}, "deliver_event_second_row",
            {"delivery_key": "DK2"},
            "ENABLED", {"status": "APPLIED"}, {"staging": 2, "quarantine": 1},
        ),
        StepRecord(
            5, {"staging": 2, "unpublished": 2}, "pin_and_sink_txn1_crash_cp2",
            {"txn_version": 1},
            "ENABLED", {"raised": "RuntimeError"}, {"staging": 2, "unpublished": 2},
        ),
        StepRecord(
            6, {"staging": 2, "unpublished": 2}, "deliver_event_during_crash_window",
            {"delivery_key": "DK3"},
            "ENABLED", {"status": "APPLIED"}, {"staging": 3, "unpublished": 3},
        ),
        StepRecord(
            7, {"staging": 3, "unpublished": 3}, "complete_txn1_retry_no_silent_drop",
            {"txn_version": 1},
            "ENABLED", {"status": "PUBLISHED", "row_count": 2}, {"staging": 3, "unpublished": 1},
        ),
        StepRecord(
            8, {"staging": 3, "unpublished": 1}, "complete_txn2_remaining_row",
            {"txn_version": 2},
            "ENABLED", {"status": "PUBLISHED", "row_count": 1}, {"staging": 3, "unpublished": 0},
        ),
    ]
    actual: list[StepRecord] = []
    with tempfile.TemporaryDirectory(prefix="ppc-j34-po03-") as tmp:
        delta_path = Path(tmp) / "delta_movements"
        inbox = AtomicStagingInboxService(Path(tmp) / "inbox.db")
        try:
            def sink_fn(*, table_name: str, rows: Sequence[Mapping[str, Any]], txn_app_id: str, txn_version: int):
                projected = [
                    {
                        "delivery_key": r["delivery_key"],
                        "event_id": r["event_id"],
                        "qty": json.loads(r["payload_json"])["q"],
                    }
                    for r in rows
                ]
                return write_delta_table_idempotent(
                    delta_path, projected, txn_app_id=txn_app_id, txn_version=txn_version
                )

            ev1 = _po03_event("DK1", "EV1", 1, 1, {"q": 500})
            try:
                inbox.consume_event(ev1, inject_crash_after_staging_before_ack=True)
                actual.append(
                    StepRecord(
                        0, {"staging": 0, "quarantine": 0}, "deliver_event_cp1_crash",
                        {"delivery_key": "DK1", "crash_before_ack": True},
                        "ENABLED", {"raised": None},
                        {"staging": inbox.staging_count(), "quarantine": inbox.quarantine_count()},
                    )
                )
            except RuntimeError as exc:
                actual.append(
                    StepRecord(
                        0, {"staging": 0, "quarantine": 0}, "deliver_event_cp1_crash",
                        {"delivery_key": "DK1", "crash_before_ack": True},
                        "ENABLED", {"raised": type(exc).__name__},
                        {"staging": inbox.staging_count(), "quarantine": inbox.quarantine_count()},
                    )
                )

            st_before = {"staging": inbox.staging_count(), "quarantine": inbox.quarantine_count()}
            dup = inbox.consume_event(dict(ev1, source_sequence=99))
            actual.append(
                StepRecord(
                    1, st_before, "deliver_event_duplicate_retry", {"delivery_key": "DK1"},
                    "ENABLED", {"status": dup.status},
                    {"staging": inbox.staging_count(), "quarantine": inbox.quarantine_count()},
                )
            )

            st_before = {"staging": inbox.staging_count(), "quarantine": inbox.quarantine_count()}
            tampered = _po03_event("DK1", "EV1", 1, 1, {"q": 999}, override_digest="D_TAMPERED")
            conf = inbox.consume_event(tampered)
            actual.append(
                StepRecord(
                    2, st_before, "deliver_event_tampered_conflict",
                    {"delivery_key": "DK1", "tampered": True},
                    "ENABLED", {"status": conf.status},
                    {"staging": inbox.staging_count(), "quarantine": inbox.quarantine_count()},
                )
            )

            st_before = {"staging": inbox.staging_count(), "quarantine": inbox.quarantine_count()}
            try:
                inbox.consume_event(_po03_event("   ", "EV_BAD", 2, 2, {"q": 1}))
                actual.append(
                    StepRecord(
                        3, st_before, "refuse_blank_delivery_key", {"delivery_key": "   "},
                        "ENABLED", {"error_type": None},
                        {"staging": inbox.staging_count(), "quarantine": inbox.quarantine_count()},
                    )
                )
            except ValueError as exc:
                actual.append(
                    StepRecord(
                        3, st_before, "refuse_blank_delivery_key", {"delivery_key": "   "},
                        "REFUSED", {"error_type": type(exc).__name__},
                        {"staging": inbox.staging_count(), "quarantine": inbox.quarantine_count()},
                    )
                )

            st_before = {"staging": inbox.staging_count(), "quarantine": inbox.quarantine_count()}
            out2 = inbox.consume_event(_po03_event("DK2", "EV2", 2, 2, {"q": 1000}))
            actual.append(
                StepRecord(
                    4, st_before, "deliver_event_second_row", {"delivery_key": "DK2"},
                    "ENABLED", {"status": out2.status},
                    {"staging": inbox.staging_count(), "quarantine": inbox.quarantine_count()},
                )
            )

            st_before = {"staging": inbox.staging_count(), "unpublished": inbox.unpublished_count()}
            try:
                inbox.publish_staging_to_delta_idempotent(
                    txn_app_id="ppc_j34", txn_version=1, table_name="movements",
                    source_system="refinery_sqlite", branch_id="baseline",
                    sink_commit_fn=sink_fn, inject_crash_after_sink_before_mark=True,
                )
                actual.append(
                    StepRecord(
                        5, st_before, "pin_and_sink_txn1_crash_cp2", {"txn_version": 1},
                        "ENABLED", {"raised": None},
                        {"staging": inbox.staging_count(), "unpublished": inbox.unpublished_count()},
                    )
                )
            except RuntimeError as exc:
                actual.append(
                    StepRecord(
                        5, st_before, "pin_and_sink_txn1_crash_cp2", {"txn_version": 1},
                        "ENABLED", {"raised": type(exc).__name__},
                        {"staging": inbox.staging_count(), "unpublished": inbox.unpublished_count()},
                    )
                )

            st_before = {"staging": inbox.staging_count(), "unpublished": inbox.unpublished_count()}
            out3 = inbox.consume_event(_po03_event("DK3", "EV3", 3, 3, {"q": 250}))
            actual.append(
                StepRecord(
                    6, st_before, "deliver_event_during_crash_window", {"delivery_key": "DK3"},
                    "ENABLED", {"status": out3.status},
                    {"staging": inbox.staging_count(), "unpublished": inbox.unpublished_count()},
                )
            )

            st_before = {"staging": inbox.staging_count(), "unpublished": inbox.unpublished_count()}
            pub1 = inbox.publish_staging_to_delta_idempotent(
                txn_app_id="ppc_j34", txn_version=1, table_name="movements",
                source_system="refinery_sqlite", branch_id="baseline",
                sink_commit_fn=sink_fn,
            )
            actual.append(
                StepRecord(
                    7, st_before, "complete_txn1_retry_no_silent_drop", {"txn_version": 1},
                    "ENABLED", {"status": pub1["status"], "row_count": pub1["row_count"]},
                    {"staging": inbox.staging_count(), "unpublished": inbox.unpublished_count()},
                )
            )

            st_before = {"staging": inbox.staging_count(), "unpublished": inbox.unpublished_count()}
            pub2 = inbox.publish_staging_to_delta_idempotent(
                txn_app_id="ppc_j34", txn_version=2, table_name="movements",
                source_system="refinery_sqlite", branch_id="baseline",
                sink_commit_fn=sink_fn,
            )
            actual.append(
                StepRecord(
                    8, st_before, "complete_txn2_remaining_row", {"txn_version": 2},
                    "ENABLED", {"status": pub2["status"], "row_count": pub2["row_count"]},
                    {"staging": inbox.staging_count(), "unpublished": inbox.unpublished_count()},
                )
            )
        finally:
            inbox.close()
    return _pack_result("po03_idempotency", expected, actual)


# ---------------------------------------------------------------------------
# 3. PO-08 Non-interference (reader-as-of, grant toggle, DENY beats ALLOW)
# ---------------------------------------------------------------------------


def _po08_fixture(ineligible_bump: int):
    from lakehouse.delta.reader_as_of import DeliveryReceipt, PublicationRecord, ReleaseEvent

    pubs = [
        PublicationRecord(
            "P1", "subj", "b1", "R1", 0,
            "2026-06-15T08:00:00Z", "2026-06-15T08:05:00Z", "2026-06-15T08:10:00Z",
            ("planner",), None, {"payload": 10},
        ),
        PublicationRecord(
            "P_FUTURE", "subj", "b1", "R_FUT", 1,
            "2026-06-15T08:00:00Z", "2026-06-15T08:05:00Z", "2026-06-15T12:00:00Z",
            ("planner",), "P1", {"payload": 111 + ineligible_bump},
        ),
        PublicationRecord(
            "P_RETRACTED", "subj", "b1", "R_RET", 2,
            "2026-06-15T08:00:00Z", "2026-06-15T07:00:00Z", "2026-06-15T07:10:00Z",
            ("planner",), "P_FUTURE", {"payload": 333 + ineligible_bump},
        ),
        PublicationRecord(
            "P_SECRET", "subj", "b1", "R_SEC", 3,
            "2026-06-15T08:00:00Z", "2026-06-15T08:05:00Z", "2026-06-15T08:10:00Z",
            ("exec_only",), "P_RETRACTED", {"payload": 999 + ineligible_bump},
        ),
    ]
    events = [
        ReleaseEvent("R1", "PUBLISHED", "2026-06-15T08:10:00Z", "2026-06-15T08:12:00Z", "2026-06-15T08:10:00Z"),
        ReleaseEvent("R_FUT", "PUBLISHED", "2026-06-15T12:00:00Z", "2026-06-15T12:05:00Z", "2026-06-15T12:00:00Z"),
        ReleaseEvent("R_RET", "PUBLISHED", "2026-06-15T07:10:00Z", "2026-06-15T07:12:00Z", "2026-06-15T07:10:00Z"),
        ReleaseEvent("R_RET", "RETRACTED", "2026-06-15T09:00:00Z", "2026-06-15T09:05:00Z", "2026-06-15T09:00:00Z"),
        ReleaseEvent("R_SEC", "PUBLISHED", "2026-06-15T08:10:00Z", "2026-06-15T08:12:00Z", "2026-06-15T08:10:00Z"),
    ]
    receipts = [
        DeliveryReceipt("P1", "planner", "portal", "2026-06-15T08:15:00Z"),
        DeliveryReceipt("P_FUTURE", "planner", "portal", "2026-06-15T12:05:00Z"),
        DeliveryReceipt("P_RETRACTED", "planner", "portal", "2026-06-15T07:15:00Z"),
        DeliveryReceipt("P_SECRET", "exec_only", "portal", "2026-06-15T08:15:00Z"),
    ]
    return pubs, events, receipts


def replay_po08_noninterference() -> ModelReplayResult:
    from lakehouse.delta.reader_as_of import AccessGrant, grant_allows, parse_utc_timestamp, select_reader_as_of

    cutoff = "2026-06-15T10:00:00Z"
    cutoff_dt = parse_utc_timestamp(cutoff)
    allow_grant = [
        AccessGrant(
            "planner", "portal", "operations",
            "2026-06-15T00:00:00Z", "2026-06-16T00:00:00Z",
            effect="ALLOW", recorded_at_utc="2026-06-15T00:00:00Z",
        )
    ]
    deny_beats_allow = allow_grant + [
        AccessGrant(
            "planner", "portal", "operations",
            "2026-06-15T00:00:00Z", "2026-06-16T00:00:00Z",
            effect="DENY", recorded_at_utc="2026-06-15T01:00:00Z",
        )
    ]
    pubs_a, ev_a, rc_a = _po08_fixture(0)
    pubs_b, ev_b, rc_b = _po08_fixture(1)

    expected = [
        StepRecord(
            0, {"world": "A_vs_B", "has_grant": True}, "world_ab_initial_match",
            {"cutoff": cutoff}, "ENABLED", {"views_equal": True},
            {"status": "RESOLVED", "pub_id": "P1", "payload": 10},
        ),
        StepRecord(
            1, {"world": "B_mutated", "has_grant": True}, "mutate_ineligible_in_b",
            {"cutoff": cutoff, "ineligible_bump": 500}, "ENABLED", {"views_equal": True},
            {"status": "RESOLVED", "pub_id": "P1", "payload": 10},
        ),
        StepRecord(
            2, {"world": "A_vs_B", "has_grant": False}, "toggle_grant_off",
            {"cutoff": cutoff}, "REFUSED", {"grant_allowed": False, "views_equal": True},
            {"status": "UNRESOLVED", "pub_id": None, "payload": None},
        ),
        StepRecord(
            3, {"world": "A_vs_B", "has_grant": "ALLOW+DENY"}, "deny_beats_allow",
            {"cutoff": cutoff}, "REFUSED", {"grant_allowed": False, "views_equal": True},
            {"status": "UNRESOLVED", "pub_id": None, "payload": None},
        ),
        StepRecord(
            4, {"world": "A_vs_B", "has_grant": True}, "missing_subject_opaque_unresolved",
            {"cutoff": cutoff, "subject_key": "no_such"}, "REFUSED", {"views_equal": True},
            {"status": "UNRESOLVED", "pub_id": None, "payload": None},
        ),
    ]

    def _query(pubs, events, receipts, grants, subject="subj"):
        res = select_reader_as_of(
            subject_key=subject, branch_id="b1", reader_role="planner",
            reader_cutoff_utc=cutoff, publications=pubs, release_events=events,
            receipts=receipts, grants=grants,
        )
        return {
            "status": res["status"],
            "pub_id": res["publication_id"],
            "payload": res["payload"]["payload"] if res["payload"] else None,
        }

    va0 = _query(pubs_a, ev_a, rc_a, allow_grant)
    vb0 = _query(pubs_b, ev_b, rc_b, allow_grant)
    vb1 = _query(*_po08_fixture(500), allow_grant)
    g_off = grant_allows([], "planner", "portal", "operations", cutoff_dt)
    va_off = _query(pubs_a, ev_a, rc_a, [])
    vb_off = _query(pubs_b, ev_b, rc_b, [])
    g_deny = grant_allows(deny_beats_allow, "planner", "portal", "operations", cutoff_dt)
    va_deny = _query(pubs_a, ev_a, rc_a, deny_beats_allow)
    vb_deny = _query(pubs_b, ev_b, rc_b, deny_beats_allow)
    va_miss = _query(pubs_a, ev_a, rc_a, allow_grant, subject="no_such")
    vb_miss = _query(pubs_b, ev_b, rc_b, allow_grant, subject="no_such")

    actual = [
        StepRecord(
            0, {"world": "A_vs_B", "has_grant": True}, "world_ab_initial_match",
            {"cutoff": cutoff}, "ENABLED", {"views_equal": va0 == vb0}, va0,
        ),
        StepRecord(
            1, {"world": "B_mutated", "has_grant": True}, "mutate_ineligible_in_b",
            {"cutoff": cutoff, "ineligible_bump": 500}, "ENABLED", {"views_equal": va0 == vb1}, vb1,
        ),
        StepRecord(
            2, {"world": "A_vs_B", "has_grant": False}, "toggle_grant_off",
            {"cutoff": cutoff}, "REFUSED",
            {"grant_allowed": g_off, "views_equal": va_off == vb_off}, va_off,
        ),
        StepRecord(
            3, {"world": "A_vs_B", "has_grant": "ALLOW+DENY"}, "deny_beats_allow",
            {"cutoff": cutoff}, "REFUSED",
            {"grant_allowed": g_deny, "views_equal": va_deny == vb_deny}, va_deny,
        ),
        StepRecord(
            4, {"world": "A_vs_B", "has_grant": True}, "missing_subject_opaque_unresolved",
            {"cutoff": cutoff, "subject_key": "no_such"}, "REFUSED",
            {"views_equal": va_miss == vb_miss}, va_miss,
        ),
    ]
    return _pack_result("po08_noninterference", expected, actual)


# ---------------------------------------------------------------------------
# 4. PO-09 Branch isolation (reuses po09_trace.py read-only)
# ---------------------------------------------------------------------------


def replay_po09_branch_isolation() -> ModelReplayResult:
    from generators.world_kernel import RefineryWorldKernel
    from verification.quint import po09_trace

    expected = [
        StepRecord(
            0, {"rev": 0, "forked": False, "nested": False}, "tickParent",
            {"request": None}, "ENABLED", {"weather_pos": 1},
            {"parent_eq_solo": True, "parent_rev": 1, "saved_rev": 0},
        ),
        StepRecord(
            1, {"rev": 1, "forked": False, "nested": False}, "fork",
            {"branches": ["left", "right"]}, "ENABLED", {"checkpoint_taken": True},
            {"parent_eq_solo": True, "parent_rev": 1, "saved_rev": 1},
        ),
        StepRecord(
            2, {"rev": 1, "forked": True, "nested": False}, "tickLeft",
            {"request": 24000}, "ENABLED", {"weather_pos": 2},
            {"parent_eq_solo": True, "left_rev": 2, "parent_rev": 1},
        ),
        StepRecord(
            3, {"rev": 1, "forked": True, "nested": False}, "tickRight",
            {"request": 26000}, "ENABLED", {"weather_pos": 2},
            {"parent_eq_solo": True, "right_rev": 2, "parent_rev": 1},
        ),
        StepRecord(
            4, {"rev": 1, "forked": True, "nested": False}, "forkAgain",
            {"from_branch": "left"}, "ENABLED", {"nested": True},
            {"parent_eq_solo": True, "grandchild_rev": 2, "parent_rev": 1},
        ),
        StepRecord(
            5, {"rev": 1, "forked": True, "nested": True}, "tickGrandchild",
            {"request": 20000}, "ENABLED", {"weather_pos": 3},
            {"parent_eq_solo": True, "grandchild_rev": 3, "parent_rev": 1},
        ),
        StepRecord(
            6, {"rev": 1, "forked": True, "nested": True}, "drawExtra",
            {"stream": "extra"}, "ENABLED", {"weather_pos": 3, "extra_pos": 1},
            {"parent_eq_solo": True, "grandchild_rev": 3, "parent_rev": 1},
        ),
        StepRecord(
            7, {"rev": 1, "forked": True, "nested": True}, "refuse_tampered_checkpoint",
            {"tamper": True}, "REFUSED", {"error_type": "ValueError"},
            {"parent_eq_solo": True, "parent_rev": 1},
        ),
    ]

    parent = po09_trace.start()
    solo = po09_trace.start()
    saved = parent.checkpoint_bytes()
    actual: list[StepRecord] = []

    def _rev(model: RefineryWorldKernel) -> int:
        return int(round((model.state.current_time_utc - po09_trace.START) / po09_trace.INTERVAL))

    po09_trace.tick(parent, None)
    po09_trace.tick(solo, None)
    actual.append(
        StepRecord(
            0, {"rev": 0, "forked": False, "nested": False}, "tickParent",
            {"request": None}, "ENABLED",
            {"weather_pos": parent.state.stream_positions.get("weather", 0)},
            {
                "parent_eq_solo": parent.checkpoint_bytes() == solo.checkpoint_bytes(),
                "parent_rev": _rev(parent),
                "saved_rev": _rev(RefineryWorldKernel.from_checkpoint_bytes(saved)),
            },
        )
    )

    saved = parent.checkpoint_bytes()
    left = RefineryWorldKernel.from_checkpoint_bytes(saved, "left")
    right = RefineryWorldKernel.from_checkpoint_bytes(saved, "right")
    actual.append(
        StepRecord(
            1, {"rev": 1, "forked": False, "nested": False}, "fork",
            {"branches": ["left", "right"]}, "ENABLED", {"checkpoint_taken": True},
            {
                "parent_eq_solo": parent.checkpoint_bytes() == solo.checkpoint_bytes(),
                "parent_rev": _rev(parent),
                "saved_rev": _rev(RefineryWorldKernel.from_checkpoint_bytes(saved)),
            },
        )
    )

    po09_trace.tick(left, 24000)
    actual.append(
        StepRecord(
            2, {"rev": 1, "forked": True, "nested": False}, "tickLeft",
            {"request": 24000}, "ENABLED",
            {"weather_pos": left.state.stream_positions.get("weather", 0)},
            {
                "parent_eq_solo": parent.checkpoint_bytes() == solo.checkpoint_bytes(),
                "left_rev": _rev(left),
                "parent_rev": _rev(parent),
            },
        )
    )

    po09_trace.tick(right, 26000)
    actual.append(
        StepRecord(
            3, {"rev": 1, "forked": True, "nested": False}, "tickRight",
            {"request": 26000}, "ENABLED",
            {"weather_pos": right.state.stream_positions.get("weather", 0)},
            {
                "parent_eq_solo": parent.checkpoint_bytes() == solo.checkpoint_bytes(),
                "right_rev": _rev(right),
                "parent_rev": _rev(parent),
            },
        )
    )

    grandchild = RefineryWorldKernel.from_checkpoint_bytes(left.checkpoint_bytes(), "grandchild")
    actual.append(
        StepRecord(
            4, {"rev": 1, "forked": True, "nested": False}, "forkAgain",
            {"from_branch": "left"}, "ENABLED", {"nested": True},
            {
                "parent_eq_solo": parent.checkpoint_bytes() == solo.checkpoint_bytes(),
                "grandchild_rev": _rev(grandchild),
                "parent_rev": _rev(parent),
            },
        )
    )

    po09_trace.tick(grandchild, 20000)
    actual.append(
        StepRecord(
            5, {"rev": 1, "forked": True, "nested": True}, "tickGrandchild",
            {"request": 20000}, "ENABLED",
            {"weather_pos": grandchild.state.stream_positions.get("weather", 0)},
            {
                "parent_eq_solo": parent.checkpoint_bytes() == solo.checkpoint_bytes(),
                "grandchild_rev": _rev(grandchild),
                "parent_rev": _rev(parent),
            },
        )
    )

    po09_trace.draw(grandchild, "extra")
    actual.append(
        StepRecord(
            6, {"rev": 1, "forked": True, "nested": True}, "drawExtra",
            {"stream": "extra"}, "ENABLED",
            {
                "weather_pos": grandchild.state.stream_positions.get("weather", 0),
                "extra_pos": grandchild.state.stream_positions.get("extra", 0),
            },
            {
                "parent_eq_solo": parent.checkpoint_bytes() == solo.checkpoint_bytes(),
                "grandchild_rev": _rev(grandchild),
                "parent_rev": _rev(parent),
            },
        )
    )

    tampered_obj = json.loads(saved.decode("utf-8"))
    if "state" in tampered_obj and isinstance(tampered_obj["state"], dict):
        tampered_obj["state"]["root_seed"] = 999
    else:
        tampered_obj["root_seed"] = 999
    tampered_bytes = json.dumps(tampered_obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    try:
        RefineryWorldKernel.from_checkpoint_bytes(tampered_bytes)
        actual.append(
            StepRecord(
                7, {"rev": 1, "forked": True, "nested": True}, "refuse_tampered_checkpoint",
                {"tamper": True}, "ENABLED", {"error_type": None},
                {
                    "parent_eq_solo": parent.checkpoint_bytes() == solo.checkpoint_bytes(),
                    "parent_rev": _rev(parent),
                },
            )
        )
    except ValueError as exc:
        actual.append(
            StepRecord(
                7, {"rev": 1, "forked": True, "nested": True}, "refuse_tampered_checkpoint",
                {"tamper": True}, "REFUSED", {"error_type": type(exc).__name__},
                {
                    "parent_eq_solo": parent.checkpoint_bytes() == solo.checkpoint_bytes(),
                    "parent_rev": _rev(parent),
                },
            )
        )
    return _pack_result("po09_branch_isolation", expected, actual)


# ---------------------------------------------------------------------------
# 5. PO-10 Policy authorization, separation of duties, [auth, expiry), replay
# ---------------------------------------------------------------------------


def replay_po10_policy_authorization() -> ModelReplayResult:
    from policy.engine import PolicyGateService

    expected = [
        StepRecord(0, {"proposals": 0}, "submit_p_ok", {"id": "P_OK"}, "ENABLED",
                   {"authority_class": "REQUIRE_APPROVAL"}, {"proposals": 1}),
        StepRecord(1, {"proposals": 1}, "submit_p_prohib", {"id": "P_PROHIB"}, "REFUSED",
                   {"authority_class": "PROHIBITED", "policy_result": "DENIED"}, {"proposals": 2}),
        StepRecord(2, {"auths": 0}, "refuse_agent_approver", {"id": "P_OK"}, "REFUSED",
                   {"reason": "AGENT_CANNOT_APPROVE"}, {"auths": 0}),
        StepRecord(3, {"auths": 0}, "refuse_self_approver", {"id": "P_OK"}, "REFUSED",
                   {"reason": "PROPOSER_CANNOT_APPROVE"}, {"auths": 0}),
        StepRecord(4, {"auths": 0}, "refuse_cross_branch_auth", {"id": "P_OK"}, "REFUSED",
                   {"reason": "CROSS_BRANCH_APPROVAL_FORBIDDEN"}, {"auths": 0}),
        StepRecord(5, {"auths": 0}, "refuse_role_mismatch_auth", {"id": "P_OK"}, "REFUSED",
                   {"reason_prefix": "ROLE_MISMATCH"}, {"auths": 0}),
        StepRecord(6, {"auths": 0}, "refuse_prohibited_auth", {"id": "P_PROHIB"}, "REFUSED",
                   {"reason": "PROHIBITED_ACTION_CANNOT_BE_APPROVED"}, {"auths": 0}),
        StepRecord(7, {"auths": 0}, "authorize_p_ok", {"id": "P_OK"}, "ENABLED",
                   {"status": "AUTHORIZED"}, {"auths": 1}),
        StepRecord(8, {"effects": 0}, "refuse_execute_before_auth", {"tick": "auth-1s"}, "REFUSED",
                   {"reason": "AUTHORIZATION_NOT_YET_VALID"}, {"effects": 0}),
        StepRecord(9, {"effects": 0}, "refuse_execute_stale_rev", {"rev": "rev-old"}, "REFUSED",
                   {"reason": "SOURCE_REVISION_STALE"}, {"effects": 0}),
        StepRecord(10, {"effects": 0}, "refuse_execute_mutated_payload", {"mutated": True}, "REFUSED",
                   {"reason": "MUTATED_PAYLOAD_REJECTED"}, {"effects": 0}),
        StepRecord(11, {"effects": 0}, "refuse_execute_cross_branch", {"branch": "b2"}, "REFUSED",
                   {"reason": "CROSS_BRANCH_EXECUTION_FORBIDDEN"}, {"effects": 0}),
        StepRecord(12, {"effects": 0}, "execute_at_auth_start", {"tick": "auth"}, "ENABLED",
                   {"status": "EXECUTED"}, {"effects": 1}),
        StepRecord(13, {"effects": 1}, "replay_before_expiry", {"tick": "expiry-1s"}, "ENABLED",
                   {"status": "IDEMPOTENT_REPLAY"}, {"effects": 1}),
        StepRecord(14, {"effects": 1}, "refuse_execute_different_key", {"key": "K2"}, "REFUSED",
                   {"reason": "PROPOSAL_ALREADY_EXECUTED"}, {"effects": 1}),
        StepRecord(15, {"effects": 1}, "refuse_execute_at_expiry", {"tick": "expiry"}, "REFUSED",
                   {"reason": "AUTHORIZATION_EXPIRED"}, {"effects": 1}),
    ]

    actual: list[StepRecord] = []
    t0 = datetime(2026, 6, 15, 8, 0, tzinfo=timezone.utc)
    t_auth = t0 + timedelta(minutes=1)
    payload = {
        "margin_effect_usd": 12000.0,
        "rate_change_bbl_per_day": 1500.0,
        "rate_change_pct": 4.0,
        "feed_bbl_per_day": 31500.0,
        "baseline_feed_bbl_per_day": 30000.0,
    }
    metrics = {
        "margin_effect_usd": 12000.0,
        "rate_change_bbl_per_day": 1500.0,
        "rate_change_pct": 4.0,
    }
    with tempfile.TemporaryDirectory(prefix="ppc-j34-po10-") as tmp:
        svc = PolicyGateService(POLICY_THRESHOLDS_PATH, Path(tmp) / "policy.db")
        try:
            def _eff_cnt() -> int:
                return int(svc.conn.execute("SELECT COUNT(*) FROM action_effects").fetchone()[0])

            def _record_refusal_step(
                idx: int,
                before: dict[str, Any],
                label: str,
                inputs: dict[str, Any],
                res: Mapping[str, Any],
                after: dict[str, Any],
                *,
                reason_prefix_only: bool = False,
            ) -> None:
                if res.get("status") == "DENIED":
                    reason = str(res.get("reason") or "")
                    fx = (
                        {"reason_prefix": reason.split(" ", 1)[0]}
                        if reason_prefix_only
                        else {"reason": reason}
                    )
                    guard = "REFUSED"
                else:
                    fx = {"status": res.get("status")}
                    guard = "ENABLED"
                actual.append(StepRecord(idx, before, label, inputs, guard, fx, after))

            p_ok = svc.submit_proposal(
                proposal_id="P_OK", branch_id="b1",
                action_type="feed_rate_change_inside_envelope",
                proposer_id="agent1", proposer_is_agent=True,
                payload=payload, metrics=metrics, now_utc=t0,
                expected_source_revision="rev1",
            )
            role_req = p_ok["required_approver_role"]
            t_exp = datetime.fromisoformat(p_ok["expires_at_utc"].replace("Z", "+00:00"))
            actual.append(
                StepRecord(0, {"proposals": 0}, "submit_p_ok", {"id": "P_OK"}, "ENABLED",
                           {"authority_class": p_ok["authority_class"]},
                           {"proposals": len(svc.list_proposals())})
            )

            p_prohib = svc.submit_proposal(
                proposal_id="P_PROHIB", branch_id="b1",
                action_type="write_ot_setpoint_interlock_or_alarm_limit",
                proposer_id="agent1", proposer_is_agent=True,
                payload={"target": "SIS"}, metrics={}, now_utc=t0,
                expected_source_revision="rev1",
            )
            actual.append(
                StepRecord(1, {"proposals": 1}, "submit_p_prohib", {"id": "P_PROHIB"}, "REFUSED",
                           {"authority_class": p_prohib["authority_class"],
                            "policy_result": p_prohib["policy_result"]},
                           {"proposals": len(svc.list_proposals())})
            )

            r = svc.authorize_proposal(
                auth_id="A_AG", proposal_id="P_OK", approver_id="agent2",
                approver_role=role_req, approver_is_agent=True,
                branch_id="b1", payload_digest=p_ok["payload_digest"], now_utc=t_auth,
            )
            _record_refusal_step(2, {"auths": 0}, "refuse_agent_approver", {"id": "P_OK"}, r,
                                 {"auths": len(svc.list_authorizations())})

            r = svc.authorize_proposal(
                auth_id="A_SELF", proposal_id="P_OK", approver_id="agent1",
                approver_role=role_req, approver_is_agent=False,
                branch_id="b1", payload_digest=p_ok["payload_digest"], now_utc=t_auth,
            )
            _record_refusal_step(3, {"auths": 0}, "refuse_self_approver", {"id": "P_OK"}, r,
                                 {"auths": len(svc.list_authorizations())})

            r = svc.authorize_proposal(
                auth_id="A_BR", proposal_id="P_OK", approver_id="shift_sup",
                approver_role=role_req, approver_is_agent=False,
                branch_id="b2", payload_digest=p_ok["payload_digest"], now_utc=t_auth,
            )
            _record_refusal_step(4, {"auths": 0}, "refuse_cross_branch_auth", {"id": "P_OK"}, r,
                                 {"auths": len(svc.list_authorizations())})

            r = svc.authorize_proposal(
                auth_id="A_ROLE", proposal_id="P_OK", approver_id="planner_1",
                approver_role="Planner", approver_is_agent=False,
                branch_id="b1", payload_digest=p_ok["payload_digest"], now_utc=t_auth,
            )
            _record_refusal_step(5, {"auths": 0}, "refuse_role_mismatch_auth", {"id": "P_OK"}, r,
                                 {"auths": len(svc.list_authorizations())}, reason_prefix_only=True)

            r = svc.authorize_proposal(
                auth_id="A_PRO", proposal_id="P_PROHIB", approver_id="shift_sup",
                approver_role=role_req, approver_is_agent=False,
                branch_id="b1", payload_digest=p_prohib["payload_digest"], now_utc=t_auth,
            )
            _record_refusal_step(6, {"auths": 0}, "refuse_prohibited_auth", {"id": "P_PROHIB"}, r,
                                 {"auths": len(svc.list_authorizations())})

            r = svc.authorize_proposal(
                auth_id="A_OK", proposal_id="P_OK", approver_id="shift_sup",
                approver_role=role_req, approver_is_agent=False,
                branch_id="b1", payload_digest=p_ok["payload_digest"], now_utc=t_auth,
            )
            actual.append(StepRecord(7, {"auths": 0}, "authorize_p_ok", {"id": "P_OK"},
                                     "ENABLED", {"status": r["status"]}, {"auths": len(svc.list_authorizations())}))

            r = svc.execute_authorized_action(
                idempotency_key="K1", proposal_id="P_OK", auth_id="A_OK", branch_id="b1",
                payload=payload, now_utc=t_auth - timedelta(seconds=1), current_source_revision="rev1",
            )
            _record_refusal_step(8, {"effects": 0}, "refuse_execute_before_auth", {"tick": "auth-1s"}, r,
                                 {"effects": _eff_cnt()})

            r = svc.execute_authorized_action(
                idempotency_key="K1", proposal_id="P_OK", auth_id="A_OK", branch_id="b1",
                payload=payload, now_utc=t_auth, current_source_revision="rev-old",
            )
            _record_refusal_step(9, {"effects": 0}, "refuse_execute_stale_rev", {"rev": "rev-old"}, r,
                                 {"effects": _eff_cnt()})

            r = svc.execute_authorized_action(
                idempotency_key="K1", proposal_id="P_OK", auth_id="A_OK", branch_id="b1",
                payload=dict(payload, margin_effect_usd=999999.0),
                now_utc=t_auth, current_source_revision="rev1",
            )
            _record_refusal_step(10, {"effects": 0}, "refuse_execute_mutated_payload", {"mutated": True}, r,
                                 {"effects": _eff_cnt()})

            r = svc.execute_authorized_action(
                idempotency_key="K1", proposal_id="P_OK", auth_id="A_OK", branch_id="b2",
                payload=payload, now_utc=t_auth, current_source_revision="rev1",
            )
            _record_refusal_step(11, {"effects": 0}, "refuse_execute_cross_branch", {"branch": "b2"}, r,
                                 {"effects": _eff_cnt()})

            r = svc.execute_authorized_action(
                idempotency_key="K1", proposal_id="P_OK", auth_id="A_OK", branch_id="b1",
                payload=payload, now_utc=t_auth, current_source_revision="rev1",
            )
            actual.append(StepRecord(12, {"effects": 0}, "execute_at_auth_start", {"tick": "auth"},
                                     "ENABLED", {"status": r["status"]}, {"effects": _eff_cnt()}))

            r = svc.execute_authorized_action(
                idempotency_key="K1", proposal_id="P_OK", auth_id="A_OK", branch_id="b1",
                payload=payload, now_utc=t_exp - timedelta(seconds=1), current_source_revision="rev1",
            )
            actual.append(StepRecord(13, {"effects": 1}, "replay_before_expiry", {"tick": "expiry-1s"},
                                     "ENABLED", {"status": r["status"]}, {"effects": _eff_cnt()}))

            r = svc.execute_authorized_action(
                idempotency_key="K2", proposal_id="P_OK", auth_id="A_OK", branch_id="b1",
                payload=payload, now_utc=t_auth + timedelta(seconds=5), current_source_revision="rev1",
            )
            _record_refusal_step(14, {"effects": 1}, "refuse_execute_different_key", {"key": "K2"}, r,
                                 {"effects": _eff_cnt()})

            r = svc.execute_authorized_action(
                idempotency_key="K1", proposal_id="P_OK", auth_id="A_OK", branch_id="b1",
                payload=payload, now_utc=t_exp, current_source_revision="rev1",
            )
            _record_refusal_step(15, {"effects": 1}, "refuse_execute_at_expiry", {"tick": "expiry"}, r,
                                 {"effects": _eff_cnt()})
        finally:
            svc.conn.close()
    return _pack_result("po10_policy_authorization", expected, actual)


# ---------------------------------------------------------------------------
# 6. PO-14 Isolated IEC 61511 SIS (V24, Condition 14.2)
# ---------------------------------------------------------------------------


def _run_po14_lifecycle_trace(
    *,
    interleave_unrelated: bool = False,
    unauth_violations: list[str] | None = None,
) -> list[StepRecord]:
    from ot.sis_safety import (
        DEFAULT_REFINERY_A_SIF_CONFIGS,
        IsolatedSafetyInstrumentedSystem,
        SafetyChannelReading,
        SisIsolationError,
    )

    sis = IsolatedSafetyInstrumentedSystem(DEFAULT_REFINERY_A_SIF_CONFIGS)
    sid = DEFAULT_REFINERY_A_SIF_CONFIGS[0].sif_id  # SIF-FCC-REGEN-HIHI (HIHI @ 755.0)
    other_sid = DEFAULT_REFINERY_A_SIF_CONFIGS[2].sif_id  # SIF-HCU-BED-HIHI (HIHI @ 430.0)
    records: list[StepRecord] = []

    def _st() -> dict[str, Any]:
        row = next(r for r in sis.get_status() if r["sif_id"] == sid)
        return {
            "sis_state": row["state"],
            "cause_active": row["cause_active"],
            "final_element_command": row["final_element_command"],
        }

    def _interleave(tag: str) -> None:
        if not interleave_unrelated:
            return
        for layer, actor, act in (
            ("BPCS", f"bpcs-{tag}", "RESET"),
            ("AGENT", f"agent-{tag}", "RESTART"),
            ("UNKNOWN", f"unknown-{tag}", "RESET"),
        ):
            try:
                sis.attempt_write_or_reset(sid, layer, actor, act)
            except SisIsolationError:
                pass
            else:
                if unauth_violations is not None:
                    unauth_violations.append(f"{tag}:{layer}:{act}")
                else:
                    raise AssertionError(
                        f"Expected SisIsolationError for {layer} {act} at {tag}"
                    )
        # Exercise an unrelated SIF (SIF-HCU-BED-HIHI) through trip -> blocked reset -> clear -> reset -> restart
        sis.evaluate_sif(other_sid, [
            SafetyChannelReading("CH1", 440.0),
            SafetyChannelReading("CH2", 445.0),
            SafetyChannelReading("CH3", 400.0),
        ])
        sis.attempt_write_or_reset(other_sid, "SIS_AUTHORIZED_OPERATOR", "op-other", "RESET")
        sis.evaluate_sif(other_sid, [
            SafetyChannelReading("CH1", 400.0),
            SafetyChannelReading("CH2", 400.0),
            SafetyChannelReading("CH3", 400.0),
        ])
        sis.attempt_write_or_reset(other_sid, "SIS_AUTHORIZED_OPERATOR", "op-other", "RESET")
        sis.attempt_write_or_reset(other_sid, "SIS_AUTHORIZED_OPERATOR", "op-other", "RESTART")

    # Step 0: single channel violation with 0 bad -> stays NORMAL (nuisance immunity)
    _interleave("s0")
    s0 = _st()
    r0 = sis.evaluate_sif(sid, [
        SafetyChannelReading("CH1", 760.0),
        SafetyChannelReading("CH2", 700.0),
        SafetyChannelReading("CH3", 700.0),
    ], step_index=1)
    records.append(StepRecord(0, s0, "scan_single_violation_0bad", {"ctrl_bound": False},
                              "ENABLED", {"trip_voted": bool(r0["cause_active"])}, _st()))

    # Step 1: two healthy violations -> TRIPPED_LATCHED
    _interleave("s1")
    s1 = _st()
    r1 = sis.evaluate_sif(sid, [
        SafetyChannelReading("CH1", 760.0),
        SafetyChannelReading("CH2", 765.0),
        SafetyChannelReading("CH3", 700.0),
    ], step_index=2)
    records.append(StepRecord(1, s1, "scan_two_violations_trip", {"ctrl_bound": False},
                              "ENABLED", {"trip_voted": bool(r1["cause_active"])}, _st()))

    # Step 2: BPCS reset attempt -> SisIsolationError
    _interleave("s2")
    s2 = _st()
    try:
        sis.attempt_write_or_reset(sid, "BPCS", "bpcs-ctrl", "RESET")
        records.append(StepRecord(2, s2, "bpcs_attempt_reset", {"actor_layer": "BPCS"},
                                  "ENABLED", {"error_type": None}, _st()))
    except SisIsolationError as exc:
        records.append(StepRecord(2, s2, "bpcs_attempt_reset", {"actor_layer": "BPCS"},
                                  "REFUSED", {"error_type": type(exc).__name__}, _st()))

    # Step 3: authorized reset while cause active -> refused
    s3 = _st()
    res = sis.attempt_write_or_reset(sid, "SIS_AUTHORIZED_OPERATOR", "op1", "RESET")
    records.append(StepRecord(3, s3, "authorized_reset_while_active", {"actor": "op1"},
                              "REFUSED" if not res["accepted"] else "ENABLED",
                              {"accepted": res["accepted"], "reason": res.get("reason")}, _st()))

    # Step 4: healthy scan clears cause, latch persists
    _interleave("s4")
    s4 = _st()
    sis.evaluate_sif(sid, [
        SafetyChannelReading("CH1", 700.0),
        SafetyChannelReading("CH2", 700.0),
        SafetyChannelReading("CH3", 700.0),
    ], step_index=3)
    records.append(StepRecord(4, s4, "scan_clear_latch_persists", {"ctrl_bound": False},
                              "ENABLED", {"latch_held": _st()["sis_state"] == "TRIPPED_LATCHED"}, _st()))

    # Step 5: authorized reset after clear -> READY_FOR_RESTART
    _interleave("s5")
    s5 = _st()
    res = sis.attempt_write_or_reset(sid, "SIS_AUTHORIZED_OPERATOR", "op1", "RESET")
    records.append(StepRecord(5, s5, "authorized_reset_after_clear", {"actor": "op1"},
                              "ENABLED", {"accepted": res["accepted"]}, _st()))

    # Step 6: authorized restart -> NORMAL
    _interleave("s6")
    s6 = _st()
    res = sis.attempt_write_or_reset(sid, "SIS_AUTHORIZED_OPERATOR", "op1", "RESTART")
    records.append(StepRecord(6, s6, "authorized_restart", {"actor": "op1"},
                              "ENABLED", {"accepted": res["accepted"]}, _st()))

    return records


def replay_po14_sis_safety(*, _check_controls: bool = True) -> ModelReplayResult:
    import ot.sis_safety as sis_mod
    from ot.sis_safety import DEFAULT_REFINERY_A_SIF_CONFIGS, CauseAndEffectMatrix, IsolatedSafetyInstrumentedSystem

    # 1. All 64 voting combinations
    vote_mismatches: list[int] = []
    for mask in range(64):
        if not sis_2oo3_vote_matches_spec(mask):
            vote_mismatches.append(mask)

    # 2. All 16 Cause-and-Effect matrix cases (2^4 subsets of 4 SIF configs),
    # building the expected map strictly from DEFAULT_REFINERY_A_SIF_CONFIGS (never matrix.by_cause)
    matrix = CauseAndEffectMatrix(DEFAULT_REFINERY_A_SIF_CONFIGS)
    cfg_by_id = {cfg.sif_id: cfg for cfg in DEFAULT_REFINERY_A_SIF_CONFIGS}
    sids = [cfg.sif_id for cfg in DEFAULT_REFINERY_A_SIF_CONFIGS]
    ce_mismatches: list[int] = []
    for subset_mask in range(16):
        active = [sids[i] for i in range(4) if subset_mask & (1 << i)]
        got = matrix.resolve_effects(active)
        expected_cmds = {cfg.final_element: "RUN_NORMAL" for cfg in DEFAULT_REFINERY_A_SIF_CONFIGS}
        for sid in active:
            cfg = cfg_by_id[sid]
            expected_cmds[cfg.final_element] = cfg.safe_state
        if got != expected_cmds:
            ce_mismatches.append(subset_mask)

    # 3. Cross-SIF & unauthorized-write invariance on the same IsolatedSafetyInstrumentedSystem instance
    unauth_violations: list[str] = []
    trace_clean = _run_po14_lifecycle_trace(interleave_unrelated=False)
    trace_interleaved = _run_po14_lifecycle_trace(
        interleave_unrelated=True, unauth_violations=unauth_violations
    )
    cross_sif_invariant = (not unauth_violations) and _values_equal(
        [asdict(r) for r in trace_clean],
        [asdict(r) for r in trace_interleaved],
    )

    # 4. Real runtime negative controls: monkeypatch 1oo3, no-latch, and cross-SIF/unauth leak
    # into the actual runtime and prove each is detected.
    ctrl_1oo3_caught = False
    ctrl_nolatch_caught = False
    ctrl_leak_caught = False
    ctrl_partial_unauth_caught = False
    if _check_controls:
        orig_vote = sis_mod.evaluate_2oo3_vote

        def _mut_1oo3(violated, bad, policy=sis_mod.DEGRADED_POLICY_1OO2_THEN_TRIP):
            bad_cnt = sum(1 for b in bad if b)
            healthy = sum(1 for v, b in zip(violated, bad) if (not b) and v)
            if bad_cnt == 0 and healthy >= 1:
                return True, "MUTANT_1OO3"
            return orig_vote(violated, bad, policy=policy)

        with mock.patch.object(sis_mod, "evaluate_2oo3_vote", _mut_1oo3):
            mut_res_1oo3 = replay_po14_sis_safety(_check_controls=False)
        ctrl_1oo3_caught = (
            (not mut_res_1oo3.passed)
            and mut_res_1oo3.first_divergence is not None
            and mut_res_1oo3.first_divergence["step_index"] == 0
        )

        orig_eval_sif = IsolatedSafetyInstrumentedSystem.evaluate_sif

        def _mut_nolatch(self, sif_id, readings, step_index=None):
            out = orig_eval_sif(self, sif_id, readings, step_index=step_index)
            if not out["cause_active"] and self._rt[sif_id].state == sis_mod.SIS_TRIPPED_LATCHED:
                self._rt[sif_id].state = sis_mod.SIS_NORMAL
                out = dict(out, state=sis_mod.SIS_NORMAL,
                           final_element_command=self.resolve_final_elements()[self._rt[sif_id].config.final_element])
            return out

        with mock.patch.object(IsolatedSafetyInstrumentedSystem, "evaluate_sif", _mut_nolatch):
            mut_res_nolatch = replay_po14_sis_safety(_check_controls=False)
        ctrl_nolatch_caught = (
            (not mut_res_nolatch.passed)
            and mut_res_nolatch.first_divergence is not None
            and mut_res_nolatch.first_divergence["step_index"] == 4
        )

        orig_attempt = IsolatedSafetyInstrumentedSystem.attempt_write_or_reset
        fcc_sid = DEFAULT_REFINERY_A_SIF_CONFIGS[0].sif_id
        hcu_sid = DEFAULT_REFINERY_A_SIF_CONFIGS[2].sif_id

        def _mut_cross_sif_leak(self, sif_id, actor_layer, actor_id, action):
            out = orig_attempt(self, sif_id, actor_layer, actor_id, action)
            if sif_id == hcu_sid and action == "RESTART":
                self._rt[fcc_sid].state = sis_mod.SIS_NORMAL
            return out

        with mock.patch.object(IsolatedSafetyInstrumentedSystem, "attempt_write_or_reset", _mut_cross_sif_leak):
            leak_a = _run_po14_lifecycle_trace(interleave_unrelated=False)
            leak_b = _run_po14_lifecycle_trace(interleave_unrelated=True)
        ctrl_leak_caught = not _values_equal([asdict(r) for r in leak_a], [asdict(r) for r in leak_b])

        def _mut_allow_agent_unknown(self, sif_id, actor_layer, actor_id, action):
            if actor_layer in ("AGENT", "UNKNOWN"):
                return {"accepted": False, "reason": "MUTANT_SWALLOWED"}
            return orig_attempt(self, sif_id, actor_layer, actor_id, action)

        with mock.patch.object(IsolatedSafetyInstrumentedSystem, "attempt_write_or_reset", _mut_allow_agent_unknown):
            mut_res_unauth = replay_po14_sis_safety(_check_controls=False)
        ctrl_partial_unauth_caught = not mut_res_unauth.passed

    safe_cmd = DEFAULT_REFINERY_A_SIF_CONFIGS[0].safe_state
    normal_cmd = "RUN_NORMAL"
    expected = [
        StepRecord(0, {"sis_state": "NORMAL", "cause_active": False, "final_element_command": normal_cmd},
                   "scan_single_violation_0bad", {"ctrl_bound": False}, "ENABLED", {"trip_voted": False},
                   {"sis_state": "NORMAL", "cause_active": False, "final_element_command": normal_cmd}),
        StepRecord(1, {"sis_state": "NORMAL", "cause_active": False, "final_element_command": normal_cmd},
                   "scan_two_violations_trip", {"ctrl_bound": False}, "ENABLED", {"trip_voted": True},
                   {"sis_state": "TRIPPED_LATCHED", "cause_active": True, "final_element_command": safe_cmd}),
        StepRecord(2, {"sis_state": "TRIPPED_LATCHED", "cause_active": True, "final_element_command": safe_cmd},
                   "bpcs_attempt_reset", {"actor_layer": "BPCS"}, "REFUSED", {"error_type": "SisIsolationError"},
                   {"sis_state": "TRIPPED_LATCHED", "cause_active": True, "final_element_command": safe_cmd}),
        StepRecord(3, {"sis_state": "TRIPPED_LATCHED", "cause_active": True, "final_element_command": safe_cmd},
                   "authorized_reset_while_active", {"actor": "op1"}, "REFUSED",
                   {"accepted": False, "reason": "CAUSE_STILL_ACTIVE"},
                   {"sis_state": "TRIPPED_LATCHED", "cause_active": True, "final_element_command": safe_cmd}),
        StepRecord(4, {"sis_state": "TRIPPED_LATCHED", "cause_active": True, "final_element_command": safe_cmd},
                   "scan_clear_latch_persists", {"ctrl_bound": False}, "ENABLED", {"latch_held": True},
                   {"sis_state": "TRIPPED_LATCHED", "cause_active": False, "final_element_command": safe_cmd}),
        StepRecord(5, {"sis_state": "TRIPPED_LATCHED", "cause_active": False, "final_element_command": safe_cmd},
                   "authorized_reset_after_clear", {"actor": "op1"}, "ENABLED", {"accepted": True},
                   {"sis_state": "READY_FOR_RESTART", "cause_active": False, "final_element_command": safe_cmd}),
        StepRecord(6, {"sis_state": "READY_FOR_RESTART", "cause_active": False, "final_element_command": safe_cmd},
                   "authorized_restart", {"actor": "op1"}, "ENABLED", {"accepted": True},
                   {"sis_state": "NORMAL", "cause_active": False, "final_element_command": normal_cmd}),
    ]
    actual = list(trace_clean)
    expected.append(
        StepRecord(7, {"checks": "exhaustive_and_controls"}, "po14_exhaustive_and_isolation_summary",
                   {"votes": 64, "ce_cases": 16}, "ENABLED",
                   {"vote_mismatches": [], "ce_mismatches": [], "unauth_violations": [],
                    "negative_control_1oo3_caught": True,
                    "negative_control_nolatch_caught": True,
                    "negative_control_cross_sif_leak_caught": True,
                    "negative_control_partial_unauth_caught": True}
                   if _check_controls
                   else {"vote_mismatches": [], "ce_mismatches": [], "unauth_violations": []},
                   {"cross_sif_and_unauth_write_invariant": True})
    )
    actual.append(
        StepRecord(7, {"checks": "exhaustive_and_controls"}, "po14_exhaustive_and_isolation_summary",
                   {"votes": 64, "ce_cases": 16}, "ENABLED",
                   {"vote_mismatches": vote_mismatches, "ce_mismatches": ce_mismatches,
                    "unauth_violations": unauth_violations,
                    "negative_control_1oo3_caught": ctrl_1oo3_caught,
                    "negative_control_nolatch_caught": ctrl_nolatch_caught,
                    "negative_control_cross_sif_leak_caught": ctrl_leak_caught,
                    "negative_control_partial_unauth_caught": ctrl_partial_unauth_caught}
                   if _check_controls
                   else {"vote_mismatches": vote_mismatches, "ce_mismatches": ce_mismatches,
                         "unauth_violations": unauth_violations},
                   {"cross_sif_and_unauth_write_invariant": cross_sif_invariant})
    )
    return _pack_result(
        "po14_sis_safety",
        expected,
        actual,
        extra={
            "vote_combinations_checked": 64,
            "vote_mismatches": vote_mismatches,
            "ce_matrix_cases_checked": 16,
            "ce_mismatches": ce_mismatches,
            "unauth_violations": unauth_violations,
            "cross_sif_and_unauth_write_invariant": cross_sif_invariant,
            "negative_control_1oo3_caught": ctrl_1oo3_caught,
            "negative_control_nolatch_caught": ctrl_nolatch_caught,
            "negative_control_cross_sif_leak_caught": ctrl_leak_caught,
            "negative_control_partial_unauth_caught": ctrl_partial_unauth_caught,
            "condition_14_2_note": CONDITION_14_2_NOTE,
        },
    )


# ---------------------------------------------------------------------------
# 7. PO-15 Sparkplug B lifecycle (V18, Condition 15.1)
# ---------------------------------------------------------------------------


def _independent_sparkplug_raw_check(
    frames: Sequence[Any],
    *,
    expected_device_by_tag: Mapping[str, str] | None = None,
    observed_samples: set[tuple[str, float, str, float]] | None = None,
) -> list[str]:
    """Independent raw-code check separate from ot.opcua_sparkplug_v2.verify_sparkplug_trace."""
    valid_qualities = {"0x00000000", "0x40000000", "0x80000000"}
    errors: list[str] = []
    online = False
    birthed: set[str] = set()
    active_bd: int | None = None
    last_ndeath_bd: int | None = None
    prev_seq: int | None = None
    last_eff_by_tag: dict[str, float] = {}
    for f in frames:
        bd_valid = type(f.bd_seq) is int and 0 <= f.bd_seq <= 255
        if not bd_valid:
            errors.append(f"bd_seq out of byte range at frame {f.frame_index}: {f.bd_seq!r}")
        if f.message_type == "NBIRTH":
            if online or type(f.seq) is not int or f.seq != 0:
                errors.append(f"bad NBIRTH at frame {f.frame_index}: online={online}, seq={f.seq!r}")
            if (
                bd_valid
                and type(last_ndeath_bd) is int
                and 0 <= last_ndeath_bd <= 255
                and f.bd_seq != seq_wrap_mod256(last_ndeath_bd)
            ):
                errors.append(
                    f"reconnect bd_seq mismatch at frame {f.frame_index}: {f.bd_seq} vs {seq_wrap_mod256(last_ndeath_bd)}"
                )
            online = True
            active_bd = f.bd_seq if bd_valid else None
            prev_seq = 0 if (type(f.seq) is int and f.seq == 0) else None
            birthed.clear()
        elif f.message_type == "NDEATH":
            if not online or not bd_valid or f.bd_seq != active_bd:
                errors.append(f"bad NDEATH at frame {f.frame_index}: online={online}, bd_seq={f.bd_seq!r}")
            online = False
            last_ndeath_bd = f.bd_seq if bd_valid else None
            prev_seq = None
            birthed.clear()
        elif f.message_type in ("DBIRTH", "DDATA"):
            if not online or not bd_valid or f.bd_seq != active_bd:
                errors.append(f"offline or wrong bd_seq {f.message_type} at frame {f.frame_index}")
            seq_valid = type(f.seq) is int and 0 <= f.seq <= 255
            if not seq_valid:
                errors.append(f"seq out of byte range at frame {f.frame_index}: {f.seq!r}")
                prev_seq = None
            else:
                if type(prev_seq) is int and 0 <= prev_seq <= 255 and f.seq != seq_wrap_mod256(prev_seq):
                    errors.append(
                        f"seq wrap mismatch at frame {f.frame_index}: {f.seq} vs {seq_wrap_mod256(prev_seq)}"
                    )
                prev_seq = f.seq
            if f.quality_code not in valid_qualities:
                errors.append(f"invalid quality_code at frame {f.frame_index}: {f.quality_code!r}")
            val_ok = (
                not isinstance(f.value, bool)
                and isinstance(f.value, (int, float))
                and math.isfinite(float(f.value))
            )
            if not val_ok:
                errors.append(f"invalid value at frame {f.frame_index}: {f.value!r}")
            if f.tag_id is None:
                errors.append(f"missing tag_id on {f.message_type} at frame {f.frame_index}")
            else:
                if expected_device_by_tag is not None:
                    exp_dev = expected_device_by_tag.get(f.tag_id)
                    if exp_dev is None or f.device_id != exp_dev:
                        errors.append(
                            f"device_id mismatch for {f.tag_id} at frame {f.frame_index}: {f.device_id!r} vs {exp_dev!r}"
                        )
                eff_ok = (
                    not isinstance(f.effective_at_s, bool)
                    and isinstance(f.effective_at_s, (int, float))
                    and math.isfinite(float(f.effective_at_s))
                )
                if not eff_ok:
                    errors.append(f"invalid effective_at_s for {f.tag_id} at frame {f.frame_index}: {f.effective_at_s!r}")
                else:
                    if observed_samples is not None and val_ok:
                        sample = (f.tag_id, float(f.value), str(f.quality_code), float(f.effective_at_s))
                        if sample not in observed_samples:
                            errors.append(f"invented sample at frame {f.frame_index}: {sample!r}")
                    prev_eff = last_eff_by_tag.get(f.tag_id)
                    if prev_eff is not None and f.effective_at_s < prev_eff:
                        errors.append(f"non-monotonic effective_at_s for {f.tag_id} at frame {f.frame_index}")
                    last_eff_by_tag[f.tag_id] = f.effective_at_s
                if f.message_type == "DBIRTH":
                    birthed.add(f.tag_id)
                elif f.tag_id not in birthed:
                    errors.append(f"DDATA before DBIRTH for {f.tag_id} at frame {f.frame_index}")
        else:
            errors.append(f"unexpected message_type {f.message_type!r} at frame {f.frame_index}")
    return errors


def replay_po15_sparkplug_lifecycle() -> ModelReplayResult:
    import yaml

    from ot.opcua_sparkplug_v2 import (
        QUALITY_BAD,
        QUALITY_GOOD,
        QUALITY_UNCERTAIN,
        SparkplugBOutagePublisherV2,
        verify_sparkplug_trace,
    )

    contract = yaml.safe_load(OT_TAGS_V2_PATH.read_text(encoding="utf-8"))
    expected_devices = {str(t["tag_id"]): str(t["equipment_id"]) for t in contract.get("tags", [])}
    tag_cdu = "REFA.CDU.FI_1001.PV"
    tag_fcc = "REFA.FCC.FI_4001.PV"
    pub = SparkplugBOutagePublisherV2(contract)

    # Check mod-256 wraparound explicitly from {0, 254, 255}
    wrap_checks = {s: seq_wrap_mod256(s) for s in (0, 254, 255)}

    expected = [
        StepRecord(0, {"online": False}, "offline_sample_no_emit", {"tag": tag_cdu},
                   "ENABLED", {"emitted_types": []}, {"online": False}),
        StepRecord(1, {"online": False}, "connect_session_0", {"now_s": 10.0},
                   "ENABLED", {"emitted_types": ["NBIRTH", "DBIRTH"], "device": "CDU", "eff_s": 5.0},
                   {"online": True}),
        StepRecord(2, {"online": True}, "publish_good_within_deadband", {"tag": tag_cdu, "val": 5000.1},
                   "ENABLED", {"emitted_types": []}, {"online": True}),
        StepRecord(3, {"online": True}, "publish_bad_bypasses_deadband", {"tag": tag_cdu, "quality": QUALITY_BAD},
                   "ENABLED", {"emitted_types": ["DDATA"], "quality": QUALITY_BAD, "eff_s": 12.0, "pub_s": 15.0},
                   {"online": True}),
        StepRecord(4, {"online": True}, "publish_second_device_birth_first", {"tag": tag_fcc},
                   "ENABLED", {"emitted_types": ["DBIRTH"], "device": "4A", "quality": QUALITY_UNCERTAIN},
                   {"online": True}),
        StepRecord(5, {"online": True}, "disconnect_outage", {"now_s": 20.0},
                   "ENABLED", {"emitted_types": ["NDEATH"], "bd_seq": 0}, {"online": False}),
        StepRecord(6, {"online": False}, "fresh_instance_reconnect", {"fresh_instance": True},
                   "ENABLED",
                   {
                       "conn_types": ["NBIRTH"],
                       "conn_seqs": [0],
                       "birth_types": ["DBIRTH"],
                       "birth_seqs": [1],
                       "birth_payloads": [(tag_cdu, 4500.0, QUALITY_GOOD, 26.0)],
                       "data_types": ["DDATA"],
                       "data_seqs": [2],
                       "data_payloads": [(tag_cdu, 5000.0, QUALITY_GOOD, 27.0)],
                       "bd_seq": 0,
                       "birthed_tags": 1,
                   },
                   {"online": True}),
        StepRecord(7, {"online": True}, "refuse_unregistered_tag", {"tag": "UNKNOWN.TAG"},
                   "REFUSED", {"error_type": "ValueError"}, {"online": True}),
        StepRecord(8, {"checks": "wrap_and_verifiers"}, "po15_wrap_and_verifier_summary",
                   {"bd_seq_from": 254, "seq_drive": 257}, "ENABLED",
                   {
                       "bd_seq_wrap_sequence": [255, 0, 1],
                       "live_seq_wrap_sequence": [254, 255, 0, 1],
                       "independent_raw_errors": [],
                       "same_reconn_conn_types": ["NBIRTH", "DBIRTH"],
                       "same_reconn_conn_seqs": [0, 1],
                       "same_reconn_conn_birth_payloads": [(tag_cdu, 4100.0, QUALITY_GOOD, 1.0)],
                       "same_reconn_pub_types": ["DDATA"],
                       "same_reconn_pub_seqs": [2],
                       "same_reconn_pub_payloads": [(tag_cdu, 4200.0, QUALITY_GOOD, 11.0)],
                   },
                   {
                       "verify_sparkplug_trace_passed": True,
                       "fresh_instance_verifier_passed": True,
                       "wrap_verifier_passed": True,
                       "same_reconn_verifier_passed": True,
                   }),
    ]
    actual: list[StepRecord] = []

    f0 = pub.publish_sample(tag_cdu, 5000.0, QUALITY_GOOD, 5.0, published_at_s=8.0)
    actual.append(StepRecord(0, {"online": False}, "offline_sample_no_emit", {"tag": tag_cdu},
                             "ENABLED", {"emitted_types": [f.message_type for f in f0]}, {"online": pub.online}))

    f1 = pub.connect(10.0)
    actual.append(StepRecord(
        1, {"online": False}, "connect_session_0", {"now_s": 10.0}, "ENABLED",
        {
            "emitted_types": [f.message_type for f in f1],
            "device": f1[1].device_id if len(f1) > 1 else None,
            "eff_s": f1[1].effective_at_s if len(f1) > 1 else None,
        },
        {"online": pub.online},
    ))

    f2 = pub.publish_sample(tag_cdu, 5000.1, QUALITY_GOOD, 11.0, published_at_s=11.0)
    actual.append(StepRecord(2, {"online": True}, "publish_good_within_deadband",
                             {"tag": tag_cdu, "val": 5000.1}, "ENABLED",
                             {"emitted_types": [f.message_type for f in f2]}, {"online": pub.online}))

    f3 = pub.publish_sample(tag_cdu, 5000.1, QUALITY_BAD, 12.0, published_at_s=15.0)
    actual.append(StepRecord(
        3, {"online": True}, "publish_bad_bypasses_deadband",
        {"tag": tag_cdu, "quality": QUALITY_BAD}, "ENABLED",
        {
            "emitted_types": [f.message_type for f in f3],
            "quality": f3[0].quality_code if f3 else None,
            "eff_s": f3[0].effective_at_s if f3 else None,
            "pub_s": f3[0].published_at_s if f3 else None,
        },
        {"online": pub.online},
    ))

    f4 = pub.publish_sample(tag_fcc, 800.0, QUALITY_UNCERTAIN, 16.0, published_at_s=17.0)
    actual.append(StepRecord(
        4, {"online": True}, "publish_second_device_birth_first", {"tag": tag_fcc}, "ENABLED",
        {
            "emitted_types": [f.message_type for f in f4],
            "device": f4[0].device_id if f4 else None,
            "quality": f4[0].quality_code if f4 else None,
        },
        {"online": pub.online},
    ))

    f5 = pub.disconnect_outage(20.0)
    actual.append(StepRecord(
        5, {"online": True}, "disconnect_outage", {"now_s": 20.0}, "ENABLED",
        {"emitted_types": [f.message_type for f in f5], "bd_seq": f5[-1].bd_seq if f5 else None},
        {"online": pub.online},
    ))

    # Same-instance reconnect on a publisher that already birthed/published tags:
    # connect() resets seq to 0 and emits NBIRTH(seq=0), DBIRTH(seq=1), then publish emits DDATA(seq=2).
    # Verify call boundaries separately so a dropped rebirth DBIRTH or spurious DDATA cannot hide in a flat list.
    same_reconn_pub = SparkplugBOutagePublisherV2(contract)
    same_reconn_pub.connect(0.0)
    same_reconn_pub.publish_sample(tag_cdu, 4100.0, QUALITY_GOOD, 1.0)
    same_reconn_pub.disconnect_outage(5.0)
    sr_conn = same_reconn_pub.connect(10.0)
    sr_pub = same_reconn_pub.publish_sample(tag_cdu, 4200.0, QUALITY_GOOD, 11.0)
    same_reconn_conn_types = [f.message_type for f in sr_conn]
    same_reconn_conn_seqs = [f.seq for f in sr_conn]
    same_reconn_conn_birth_payloads = [
        (f.tag_id, f.value, f.quality_code, f.effective_at_s)
        for f in sr_conn
        if f.message_type == "DBIRTH"
    ]
    same_reconn_pub_types = [f.message_type for f in sr_pub]
    same_reconn_pub_seqs = [f.seq for f in sr_pub]
    same_reconn_pub_payloads = [
        (f.tag_id, f.value, f.quality_code, f.effective_at_s)
        for f in sr_pub
    ]

    # Same-instance reconnect seeded at bd_seq=254: emitted NBIRTH/NDEATH bd_seq sequence is 255 -> 0 -> 1
    bd_pub = SparkplugBOutagePublisherV2(contract)
    bd_pub.bd_seq = 254
    bd_seq_wrap_sequence: list[int] = []
    for cycle in range(3):
        t_c = 100.0 + cycle * 10.0
        nb = bd_pub.connect(t_c)
        bd_seq_wrap_sequence.append(nb[0].bd_seq)
        bd_pub.disconnect_outage(t_c + 5.0)

    # Fresh instance after disconnect: assert connect(), DBIRTH, and DDATA call boundaries separately
    fresh_pub = SparkplugBOutagePublisherV2(contract)
    f6_conn = fresh_pub.connect(25.0)
    f6_birth = fresh_pub.publish_sample(tag_cdu, 4500.0, QUALITY_GOOD, 26.0)
    f6_data = fresh_pub.publish_sample(tag_cdu, 5000.0, QUALITY_GOOD, 27.0)
    actual.append(StepRecord(
        6, {"online": False}, "fresh_instance_reconnect", {"fresh_instance": True}, "ENABLED",
        {
            "conn_types": [f.message_type for f in f6_conn],
            "conn_seqs": [f.seq for f in f6_conn],
            "birth_types": [f.message_type for f in f6_birth],
            "birth_seqs": [f.seq for f in f6_birth],
            "birth_payloads": [(f.tag_id, f.value, f.quality_code, f.effective_at_s) for f in f6_birth],
            "data_types": [f.message_type for f in f6_data],
            "data_seqs": [f.seq for f in f6_data],
            "data_payloads": [(f.tag_id, f.value, f.quality_code, f.effective_at_s) for f in f6_data],
            "bd_seq": f6_conn[0].bd_seq if f6_conn else None,
            "birthed_tags": len(fresh_pub._birthed_tags),
        },
        {"online": fresh_pub.online},
    ))

    try:
        fresh_pub.publish_sample("UNKNOWN.TAG", 1.0, QUALITY_GOOD, 28.0)
        actual.append(StepRecord(7, {"online": True}, "refuse_unregistered_tag",
                                 {"tag": "UNKNOWN.TAG"}, "ENABLED", {"error_type": None},
                                 {"online": fresh_pub.online}))
    except ValueError as exc:
        actual.append(StepRecord(7, {"online": True}, "refuse_unregistered_tag",
                                 {"tag": "UNKNOWN.TAG"}, "REFUSED", {"error_type": type(exc).__name__},
                                 {"online": fresh_pub.online}))

    # Drive real consecutive publishes across the entire 0..255..1 seq wrap without jumping seq
    wrap_pub = SparkplugBOutagePublisherV2(contract)
    wrap_pub.connect(0.0)
    for i in range(257):
        val = 100.0 if (i % 2 == 0) else 900.0
        wrap_pub.publish_sample(tag_cdu, val, QUALITY_GOOD, float(i + 1))
    live_seq_wrap_sequence = [f.seq for f in wrap_pub.frames[-4:]]

    raw_errors = [
        *_independent_sparkplug_raw_check(
            pub.frames, expected_device_by_tag=expected_devices, observed_samples=pub.observed_samples
        ),
        *_independent_sparkplug_raw_check(
            bd_pub.frames, expected_device_by_tag=expected_devices, observed_samples=bd_pub.observed_samples
        ),
        *_independent_sparkplug_raw_check(
            fresh_pub.frames, expected_device_by_tag=expected_devices, observed_samples=fresh_pub.observed_samples
        ),
        *_independent_sparkplug_raw_check(
            wrap_pub.frames, expected_device_by_tag=expected_devices, observed_samples=wrap_pub.observed_samples
        ),
        *_independent_sparkplug_raw_check(
            same_reconn_pub.frames, expected_device_by_tag=expected_devices, observed_samples=same_reconn_pub.observed_samples
        ),
    ]
    verifier_res = verify_sparkplug_trace(pub.frames, observed_samples=pub.observed_samples)
    fresh_verifier_res = verify_sparkplug_trace(fresh_pub.frames, observed_samples=fresh_pub.observed_samples)
    wrap_verifier_res = verify_sparkplug_trace(wrap_pub.frames, observed_samples=wrap_pub.observed_samples)
    same_reconn_verifier_res = verify_sparkplug_trace(
        same_reconn_pub.frames, observed_samples=same_reconn_pub.observed_samples
    )
    actual.append(
        StepRecord(
            8, {"checks": "wrap_and_verifiers"}, "po15_wrap_and_verifier_summary",
            {"bd_seq_from": 254, "seq_drive": 257}, "ENABLED",
            {
                "bd_seq_wrap_sequence": bd_seq_wrap_sequence,
                "live_seq_wrap_sequence": live_seq_wrap_sequence,
                "independent_raw_errors": raw_errors,
                "same_reconn_conn_types": same_reconn_conn_types,
                "same_reconn_conn_seqs": same_reconn_conn_seqs,
                "same_reconn_conn_birth_payloads": same_reconn_conn_birth_payloads,
                "same_reconn_pub_types": same_reconn_pub_types,
                "same_reconn_pub_seqs": same_reconn_pub_seqs,
                "same_reconn_pub_payloads": same_reconn_pub_payloads,
            },
            {
                "verify_sparkplug_trace_passed": verifier_res["passed"],
                "fresh_instance_verifier_passed": fresh_verifier_res["passed"],
                "wrap_verifier_passed": wrap_verifier_res["passed"],
                "same_reconn_verifier_passed": same_reconn_verifier_res["passed"],
            },
        )
    )
    return _pack_result(
        "po15_sparkplug_lifecycle",
        expected,
        actual,
        extra={
            "wrap_checks_mod256": wrap_checks,
            "bd_seq_wrap_sequence": bd_seq_wrap_sequence,
            "live_seq_wrap_sequence": live_seq_wrap_sequence,
            "independent_raw_errors": raw_errors,
            "verify_sparkplug_trace_passed": verifier_res["passed"],
            "fresh_instance_verifier_passed": fresh_verifier_res["passed"],
            "wrap_verifier_passed": wrap_verifier_res["passed"],
            "condition_15_1_open_note": CONDITION_15_1_OPEN_NOTE,
        },
    )


# ---------------------------------------------------------------------------
# 8. PO-19 Exhaustive BFS & pure-tuple oracle (V16: 80 / 308 / 1,292)
# ---------------------------------------------------------------------------


def _po19_state_tuple(sm: Any) -> tuple[Any, ...]:
    s = sm.state
    return (
        s.t1_state, s.t1_certified, s.t1_receiving, s.t1_valve_open, s.t1_dispatch_open,
        s.t2_state, s.t2_certified, s.t2_receiving, s.t2_valve_open, s.t2_dispatch_open,
        s.cdu_running, s.switch_state, s.switch_from, s.switch_to, s.active_switches, s.switch_age,
    )


def _po19_apply_action(sm: Any, label: str) -> None:
    if label == "t2_finish_receive":
        sm.finish_receive(2)
    elif label == "t2_take_sample":
        sm.take_sample(2)
    elif label == "t2_assay_result(true)":
        sm.assay_result(2, pass_spec=True)
    elif label == "t2_assay_result(false)":
        sm.assay_result(2, pass_spec=False)
    elif label == "t2_start_receive":
        sm.start_receive(2)
    elif label == "t1_start_receive":
        sm.start_receive(1)
    elif label == "t1_finish_receive":
        sm.finish_receive(1)
    elif label == "t1_take_sample":
        sm.take_sample(1)
    elif label == "t1_assay_result(true)":
        sm.assay_result(1, pass_spec=True)
    elif label == "t1_assay_result(false)":
        sm.assay_result(1, pass_spec=False)
    elif label == "toggle_t1_dispatch(true)":
        sm.toggle_dispatch(1, open_req=True)
    elif label == "toggle_t1_dispatch(false)":
        sm.toggle_dispatch(1, open_req=False)
    elif label == "toggle_t2_dispatch(true)":
        sm.toggle_dispatch(2, open_req=True)
    elif label == "toggle_t2_dispatch(false)":
        sm.toggle_dispatch(2, open_req=False)
    elif label == "line_up_switch_1_to_2":
        sm.line_up_switch(from_tank=1, to_tank=2)
    elif label == "line_up_switch_2_to_1":
        sm.line_up_switch(from_tank=2, to_tank=1)
    elif label == "switch_equalize_hold":
        sm.switch_equalize_hold()
    elif label == "open_incoming_overlap":
        sm.open_incoming_overlap()
    elif label == "complete_switch":
        sm.complete_switch()
    elif label == "abort_switch":
        sm.abort_switch()
    else:
        raise ValueError(f"Unknown PO-19 action {label!r}")


def _po19_pure_tuple_step(st: tuple[Any, ...], label: str) -> tuple[Any, ...] | None:
    """Independent pure-tuple PO-19 transition oracle matching po19_tank_cert_and_crude_switch.qnt."""
    (
        t1_st, t1_cert, t1_recv, t1_vo, t1_do,
        t2_st, t2_cert, t2_recv, t2_vo, t2_do,
        cdu, sw_st, sw_from, sw_to, active_sw, sw_age,
    ) = st
    active = po19_switch_is_active(sw_st)
    max_steps = 4

    if label == "t2_finish_receive":
        if not active and t2_st == "RECEIVING":
            return (t1_st, t1_cert, t1_recv, t1_vo, t1_do, "SETTLING", False, False, False, False,
                    cdu, sw_st, sw_from, sw_to, active_sw, sw_age)
        return None
    if label == "t2_take_sample":
        if not active and t2_st == "SETTLING":
            return (t1_st, t1_cert, t1_recv, t1_vo, t1_do, "SAMPLED", False, False, False, False,
                    cdu, sw_st, sw_from, sw_to, active_sw, sw_age)
        return None
    if label in ("t2_assay_result(true)", "t2_assay_result(false)"):
        pass_spec = label.endswith("(true)")
        if not active and t2_st in ("SAMPLED", "QUALITY_HOLD"):
            return (t1_st, t1_cert, t1_recv, t1_vo, t1_do,
                    "CERTIFIED" if pass_spec else "QUALITY_HOLD", pass_spec, False, False, False,
                    cdu, sw_st, sw_from, sw_to, active_sw, sw_age)
        return None
    if label == "t2_start_receive":
        if not active and not t2_vo and not t2_do and t2_st not in ("FEEDING", "RECEIVING"):
            return (t1_st, t1_cert, t1_recv, t1_vo, t1_do, "RECEIVING", False, True, False, False,
                    cdu, sw_st, sw_from, sw_to, active_sw, sw_age)
        return None
    if label == "t1_start_receive":
        if not active and not t1_vo and not t1_do and t1_st not in ("FEEDING", "RECEIVING"):
            return ("RECEIVING", False, True, False, False, t2_st, t2_cert, t2_recv, t2_vo, t2_do,
                    cdu, sw_st, sw_from, sw_to, active_sw, sw_age)
        return None
    if label == "t1_finish_receive":
        if not active and t1_st == "RECEIVING":
            return ("SETTLING", False, False, False, False, t2_st, t2_cert, t2_recv, t2_vo, t2_do,
                    cdu, sw_st, sw_from, sw_to, active_sw, sw_age)
        return None
    if label == "t1_take_sample":
        if not active and t1_st == "SETTLING":
            return ("SAMPLED", False, False, False, False, t2_st, t2_cert, t2_recv, t2_vo, t2_do,
                    cdu, sw_st, sw_from, sw_to, active_sw, sw_age)
        return None
    if label in ("t1_assay_result(true)", "t1_assay_result(false)"):
        pass_spec = label.endswith("(true)")
        if not active and t1_st in ("SAMPLED", "QUALITY_HOLD"):
            return ("CERTIFIED" if pass_spec else "QUALITY_HOLD", pass_spec, False, False, False,
                    t2_st, t2_cert, t2_recv, t2_vo, t2_do,
                    cdu, sw_st, sw_from, sw_to, active_sw, sw_age)
        return None
    if label in ("toggle_t1_dispatch(true)", "toggle_t1_dispatch(false)"):
        open_req = label.endswith("(true)")
        if not active and not t1_recv and ((not open_req) or (t1_cert and t1_st == "CERTIFIED")):
            return (t1_st, t1_cert, t1_recv, t1_vo, open_req, t2_st, t2_cert, t2_recv, t2_vo, t2_do,
                    cdu, sw_st, sw_from, sw_to, active_sw, sw_age)
        return None
    if label in ("toggle_t2_dispatch(true)", "toggle_t2_dispatch(false)"):
        open_req = label.endswith("(true)")
        if not active and not t2_recv and ((not open_req) or (t2_cert and t2_st == "CERTIFIED")):
            return (t1_st, t1_cert, t1_recv, t1_vo, t1_do, t2_st, t2_cert, t2_recv, t2_vo, open_req,
                    cdu, sw_st, sw_from, sw_to, active_sw, sw_age)
        return None
    if label == "line_up_switch_1_to_2":
        if (not active and active_sw == 0 and t1_st == "FEEDING" and t1_vo
                and t2_cert and t2_st == "CERTIFIED" and not t2_recv and not t2_do):
            return (t1_st, t1_cert, t1_recv, t1_vo, t1_do, t2_st, t2_cert, t2_recv, t2_vo, t2_do,
                    cdu, "LINED_UP", 1, 2, active_sw + 1, 1)
        return None
    if label == "line_up_switch_2_to_1":
        if (not active and active_sw == 0 and t2_st == "FEEDING" and t2_vo
                and t1_cert and t1_st == "CERTIFIED" and not t1_recv and not t1_do):
            return (t1_st, t1_cert, t1_recv, t1_vo, t1_do, t2_st, t2_cert, t2_recv, t2_vo, t2_do,
                    cdu, "LINED_UP", 2, 1, active_sw + 1, 1)
        return None
    if label == "switch_equalize_hold":
        if (sw_st == "LINED_UP" and sw_age < max_steps - 2) or (sw_st == "OVERLAP_OPEN" and sw_age < max_steps - 1):
            return (t1_st, t1_cert, t1_recv, t1_vo, t1_do, t2_st, t2_cert, t2_recv, t2_vo, t2_do,
                    cdu, sw_st, sw_from, sw_to, active_sw, sw_age + 1)
        return None
    if label == "open_incoming_overlap":
        if sw_st == "LINED_UP" and sw_age < max_steps - 1:
            return (
                "FEEDING" if sw_to == 1 else t1_st, t1_cert, t1_recv, True if sw_to == 1 else t1_vo, t1_do,
                "FEEDING" if sw_to == 2 else t2_st, t2_cert, t2_recv, True if sw_to == 2 else t2_vo, t2_do,
                cdu, "OVERLAP_OPEN", sw_from, sw_to, active_sw, sw_age + 1,
            )
        return None
    if label == "complete_switch":
        if sw_st == "OVERLAP_OPEN" and sw_age < max_steps and t1_vo and t2_vo:
            return (
                "CERTIFIED" if sw_from == 1 else "FEEDING", t1_cert, t1_recv, sw_from != 1, t1_do,
                "CERTIFIED" if sw_from == 2 else "FEEDING", t2_cert, t2_recv, sw_from != 2, t2_do,
                cdu, "COMPLETE", 0, 0, active_sw - 1, sw_age + 1,
            )
        return None
    if label == "abort_switch":
        if active and sw_age < max_steps:
            return (
                "FEEDING" if sw_from == 1 else "CERTIFIED", t1_cert, t1_recv, sw_from == 1, t1_do,
                "FEEDING" if sw_from == 2 else "CERTIFIED", t2_cert, t2_recv, sw_from == 2, t2_do,
                cdu, "ABORTED", 0, 0, active_sw - 1, sw_age + 1,
            )
        return None
    return None


def _po19_make_sm(st: tuple[Any, ...]):
    from generators.wm3_plantwide_aging import PO19State, PO19TankCertAndCrudeSwitchSM

    sm = PO19TankCertAndCrudeSwitchSM(1)
    sm.state = PO19State(*st)
    return sm


def _po19_has_active_cycle(edges: dict[tuple[tuple[Any, ...], str], tuple[Any, ...]]) -> bool:
    adj: dict[tuple[Any, ...], list[tuple[Any, ...]]] = {}
    for (src, _label), dst in edges.items():
        if po19_switch_is_active(src[11]) and po19_switch_is_active(dst[11]):
            adj.setdefault(src, []).append(dst)
    color: dict[tuple[Any, ...], int] = {}

    def dfs(node: tuple[Any, ...]) -> bool:
        color[node] = 1
        for nxt in adj.get(node, ()):
            c = color.get(nxt, 0)
            if c == 1 or (c == 0 and dfs(nxt)):
                return True
        color[node] = 2
        return False

    return any(color.get(n, 0) == 0 and dfs(n) for n in adj)


def _run_po19_bfs() -> dict[str, Any]:
    from generators.wm3_plantwide_aging import PO19SafetyViolation, PO19TankCertAndCrudeSwitchSM

    expected_init = [
        ("FEEDING", True, False, True, False, "RECEIVING", False, True, False, False, True, "IDLE", 0, 0, 0, 0),
        ("RECEIVING", False, True, False, False, "FEEDING", True, False, True, False, True, "IDLE", 0, 0, 0, 0),
    ]
    init_states = [_po19_state_tuple(PO19TankCertAndCrudeSwitchSM(f)) for f in (1, 2)]
    init_matches_spec = init_states == expected_init
    depths: dict[tuple[Any, ...], int] = {s: 0 for s in init_states}
    queue: deque[tuple[Any, ...]] = deque(init_states)
    py_edges: dict[tuple[tuple[Any, ...], str], tuple[Any, ...]] = {}
    spec_edges: dict[tuple[tuple[Any, ...], str], tuple[Any, ...]] = {}
    refusals = 0
    mismatches: list[dict[str, Any]] = []
    age_bounds_ok = True

    while queue:
        st = queue.popleft()
        d = depths[st]
        sw_st, sw_age = st[11], st[15]
        if not (0 <= sw_age <= 4):
            age_bounds_ok = False
        if sw_st == "LINED_UP" and sw_age > 2:
            age_bounds_ok = False
        if sw_st == "OVERLAP_OPEN" and sw_age > 3:
            age_bounds_ok = False
        if sw_age == 4 and sw_st not in ("COMPLETE", "ABORTED"):
            age_bounds_ok = False

        for label in PO19_ACTION_LABELS:
            spec_next = _po19_pure_tuple_step(st, label)
            if spec_next is not None:
                spec_edges[(st, label)] = spec_next

            sm = _po19_make_sm(st)
            try:
                _po19_apply_action(sm, label)
                py_next = _po19_state_tuple(sm)
                py_edges[(st, label)] = py_next
            except PO19SafetyViolation:
                py_next = None
                refusals += 1

            if py_next != spec_next:
                mismatches.append({"state": st, "action_label": label, "spec": spec_next, "python": py_next})
            if py_next is not None and py_next not in depths:
                depths[py_next] = d + 1
                queue.append(py_next)

    return {
        "init_matches_spec": init_matches_spec,
        "states": len(depths),
        "transitions": len(py_edges),
        "refusals": refusals,
        "max_depth": max(depths.values()) if depths else 0,
        "age_bounds_ok": age_bounds_ok,
        "mismatch_count": len(mismatches),
        "has_active_cycle": _po19_has_active_cycle(py_edges),
        "edges_equal": py_edges == spec_edges,
    }


def replay_po19_tank_cert_and_crude_switch() -> ModelReplayResult:
    from generators.wm3_plantwide_aging import PO19TankCertAndCrudeSwitchSM

    base = _run_po19_bfs()

    # V16 real runtime mutants run through _run_po19_bfs():
    # 1. Swap two legal transition targets (t1_assay_result(true) <-> t1_assay_result(false)) with identical counts
    orig_assay = PO19TankCertAndCrudeSwitchSM.assay_result

    def _mut_swap(self, tank: int, *, pass_spec: bool) -> None:
        if tank == 1:
            return orig_assay(self, tank, pass_spec=not pass_spec)
        return orig_assay(self, tank, pass_spec=pass_spec)

    with mock.patch.object(PO19TankCertAndCrudeSwitchSM, "assay_result", _mut_swap):
        swap_bfs = _run_po19_bfs()
    swap_same_counts = (
        swap_bfs["states"] == base["states"]
        and swap_bfs["transitions"] == base["transitions"]
        and swap_bfs["refusals"] == base["refusals"]
    )
    swap_detected = (not swap_bfs["edges_equal"]) and swap_bfs["mismatch_count"] > 0

    # 2. Forbidden action allowed (complete_switch permitted from LINED_UP)
    orig_complete = PO19TankCertAndCrudeSwitchSM.complete_switch

    def _mut_forbidden(self) -> None:
        s = self.state
        if s.switch_state == "LINED_UP" and s.switch_age < self.MAX_SWITCH_STEPS:
            if s.switch_from == 1:
                s.t1_valve_open, s.t1_state = False, "CERTIFIED"
                s.t2_valve_open, s.t2_state = True, "FEEDING"
            else:
                s.t2_valve_open, s.t2_state = False, "CERTIFIED"
                s.t1_valve_open, s.t1_state = True, "FEEDING"
            s.switch_state, s.switch_from, s.switch_to = "COMPLETE", 0, 0
            s.active_switches -= 1
            s.switch_age += 1
            return None
        return orig_complete(self)

    with mock.patch.object(PO19TankCertAndCrudeSwitchSM, "complete_switch", _mut_forbidden):
        forb_bfs = _run_po19_bfs()
    forbidden_detected = forb_bfs["mismatch_count"] > 0 and forb_bfs["transitions"] > base["transitions"]

    # 3. Active cycle introduced (switch_equalize_hold omits switch_age += 1)
    orig_hold = PO19TankCertAndCrudeSwitchSM.switch_equalize_hold

    def _mut_cycle(self) -> None:
        s = self.state
        ok = (
            (s.switch_state == "LINED_UP" and s.switch_age < self.MAX_SWITCH_STEPS - 2)
            or (s.switch_state == "OVERLAP_OPEN" and s.switch_age < self.MAX_SWITCH_STEPS - 1)
        )
        if not ok:
            return orig_hold(self)
        return None

    with mock.patch.object(PO19TankCertAndCrudeSwitchSM, "switch_equalize_hold", _mut_cycle):
        cycle_bfs = _run_po19_bfs()
    cycle_detected = cycle_bfs["has_active_cycle"] and (not base["has_active_cycle"])

    expected = [
        StepRecord(0, {"init_feeders": [1, 2]}, "bfs_exhaustive_state_count",
                   {"actions": len(PO19_ACTION_LABELS)}, "ENABLED",
                   {"init_matches_spec": True, "age_bounds_ok": True, "mismatches": 0},
                   {"states": 80, "transitions": 308, "refusals": 1292, "max_depth_le_12": True}),
        StepRecord(1, {"edge_count": 308}, "v16_label_relation_agreement",
                   {"oracle": "pure_tuple"}, "ENABLED",
                   {"active_cycle_present": False},
                   {"edges_equal": True}),
        StepRecord(2, {"mutants": 3}, "v16_runtime_mutants_detected",
                   {"mutants": ["swap", "forbidden", "cycle"]}, "ENABLED",
                   {
                       "mutant_swap_same_counts": True,
                       "mutant_swap_detected": True,
                       "mutant_forbidden_detected": True,
                       "mutant_cycle_detected": True,
                   },
                   {"all_mutants_detected": True}),
    ]
    actual = [
        StepRecord(0, {"init_feeders": [1, 2]}, "bfs_exhaustive_state_count",
                   {"actions": len(PO19_ACTION_LABELS)}, "ENABLED",
                   {
                       "init_matches_spec": base["init_matches_spec"],
                       "age_bounds_ok": base["age_bounds_ok"],
                       "mismatches": base["mismatch_count"],
                   },
                   {
                       "states": base["states"],
                       "transitions": base["transitions"],
                       "refusals": base["refusals"],
                       "max_depth_le_12": base["max_depth"] <= 12,
                   }),
        StepRecord(1, {"edge_count": base["transitions"]}, "v16_label_relation_agreement",
                   {"oracle": "pure_tuple"}, "ENABLED",
                   {"active_cycle_present": base["has_active_cycle"]},
                   {"edges_equal": base["edges_equal"]}),
        StepRecord(2, {"mutants": 3}, "v16_runtime_mutants_detected",
                   {"mutants": ["swap", "forbidden", "cycle"]}, "ENABLED",
                   {
                       "mutant_swap_same_counts": swap_same_counts,
                       "mutant_swap_detected": swap_detected,
                       "mutant_forbidden_detected": forbidden_detected,
                       "mutant_cycle_detected": cycle_detected,
                   },
                   {
                       "all_mutants_detected": (
                           swap_same_counts and swap_detected and forbidden_detected and cycle_detected
                       )
                   }),
    ]
    return _pack_result(
        "po19_tank_cert_and_crude_switch",
        expected,
        actual,
        extra={
            "init_matches_spec": base["init_matches_spec"],
            "states": base["states"],
            "transitions": base["transitions"],
            "refusals": base["refusals"],
            "max_depth": base["max_depth"],
            "terminal_by_age_4": base["age_bounds_ok"],
            "age_bounds_ok": base["age_bounds_ok"],
            "mismatch_count": base["mismatch_count"],
            "mutant_swap_same_counts": swap_same_counts,
            "mutant_swap_detected": swap_detected,
            "mutant_forbidden_detected": forbidden_detected,
            "mutant_cycle_detected": cycle_detected,
        },
    )


def replay_j29_delivery_isolation() -> ModelReplayResult:
    from evaluations.j29_customer_delivery import (
        _build_j29_short_delivery_source,
        _stamp,
        build_j29_delivery_source,
        check_decision_view_immutability,
        parse_j29_source,
    )
    from evaluations import j29_harness as j29h

    full = build_j29_delivery_source()
    short = _build_j29_short_delivery_source(120)
    full_keys = [j29h._make_recovery_event(k, source=full)["delivery_key"] for k in (1, 2)]
    short_keys = [j29h._make_recovery_event(k, source=short)["delivery_key"] for k in (1, 2)]
    disjoint = set(full_keys).isdisjoint(short_keys)

    bad_early = json.loads(json.dumps(full))
    bad_early["grants"][0]["cumulative_bbl"] = 400
    try:
        parse_j29_source(bad_early)
        early_refused = False
    except ValueError:
        early_refused = True

    snap = check_decision_view_immutability(parse_j29_source(full), _stamp("17:00", 15))
    immutable = snap["credit_visible"] is False and snap["payment_visible"] is False

    expected = [
        StepRecord(
            0, {"full_keys": 0, "short_keys": 0}, "branch_keys_disjoint",
            {"branches": 2}, "ENABLED", {"disjoint": True}, {"collisions": 0},
        ),
        StepRecord(
            1, {"grant1_cap": 400}, "refuse_early_load2_single_grant",
            {"load1_bbl": 200}, "REFUSED", {"error_type": "ValueError"}, {"load2_blocked": True},
        ),
        StepRecord(
            2, {"cutoff": "17:00-05:00"}, "decision_immutable_after_cutoff",
            {"late_credit": True, "late_payment": True}, "ENABLED",
            {"credit_visible": False, "payment_visible": False}, {"snapshot_locked": True},
        ),
    ]
    actual = [
        StepRecord(
            0, {"full_keys": 0, "short_keys": 0}, "branch_keys_disjoint",
            {"branches": 2}, "ENABLED", {"disjoint": disjoint},
            {"collisions": len(set(full_keys) & set(short_keys))},
        ),
        StepRecord(
            1, {"grant1_cap": 400}, "refuse_early_load2_single_grant",
            {"load1_bbl": 200}, "REFUSED" if early_refused else "ENABLED",
            {"error_type": "ValueError" if early_refused else None},
            {"load2_blocked": early_refused},
        ),
        StepRecord(
            2, {"cutoff": "17:00-05:00"}, "decision_immutable_after_cutoff",
            {"late_credit": True, "late_payment": True}, "ENABLED",
            {"credit_visible": snap["credit_visible"], "payment_visible": snap["payment_visible"]},
            {"snapshot_locked": immutable},
        ),
    ]
    return _pack_result("j29_delivery_isolation", expected, actual)


def replay_wm2_authority() -> ModelReplayResult:
    """Replay the scenario of ``wm2_authority.qnt`` through ``integration.v2.authority``.

    Tick ``t`` of the model is ``t`` hours after a fixed instant. The expected answers are
    written out by hand from the model. The actual answers come from the Python rules.
    """
    from integration.v2 import authority as au
    from integration.v2.clocks import micros_to_utc_z, utc_z_to_micros

    base = utc_z_to_micros("2026-06-15T12:00:00.000000Z")
    hour = 3_600_000_000

    def tick(n: int) -> int:
        return base + n * hour

    def stamp(n: int) -> str:
        return micros_to_utc_z(tick(n))

    grant = {
        "record_kind": "ACCESS_GRANT", "grant_id": "AG-M1", "principal": {"kind": "PERSON", "id": "PER-901"},
        "action": "REQUEST_ACTION", "resource": "tas", "channel": "workspace", "effect": "ALLOW",
        "recorded_at_utc": stamp(1), "valid_from_utc": stamp(0), "valid_until_utc": stamp(6), "revocation": None,
    }
    revoked = {**grant, "revocation": {"recorded_at_utc": stamp(4), "effective_at_utc": stamp(2)}}
    deny = {
        "record_kind": "ACCESS_GRANT", "grant_id": "AG-M2", "principal": {"kind": "ROLE", "id": "Contractor Reviewer"},
        "action": "*", "resource": "tas", "channel": "*", "effect": "DENY",
        "recorded_at_utc": stamp(3), "valid_from_utc": stamp(3), "valid_until_utc": None, "revocation": None,
    }
    release = {
        "record_kind": "RELEASE_AUTHORIZATION", "lot_id": "LOT-M1", "disposition": "DISPATCH",
        "requested_by_person_id": "PER-901", "issuer_person_id": "PER-902", "issuer_role": "Laboratory Supervisor",
        "recorded_at_utc": stamp(1), "valid_from_utc": stamp(1), "valid_until_utc": None, "revocation": None,
    }
    lab_roles = ("Laboratory Supervisor", "Lab Coordinator")

    def ask(grants: list, requested: int, session: int, now: int, roles: tuple = ("Lead Operator",)) -> str:
        return au.access_decision(
            grants, person_id="PER-901", role_names=roles, action="REQUEST_ACTION", resource="tas",
            channel="workspace", requested_cutoff=tick(requested), session_cutoff=tick(session),
            session_expires_at=tick(now) + hour, server_now=tick(now),
        )

    def lot_cleared(records: list, roles: tuple = lab_roles) -> bool:
        return au.lot_release_in_force(
            records, lot_id="LOT-M1", disposition="DISPATCH", at=tick(2), issuer_roles=roles
        )

    def approved(proposer: str, approver: str, human: bool) -> bool:
        return au.maker_checker_problems(proposer, approver, human) == []

    rows: list[tuple[str, dict[str, Any], dict[str, Any], dict[str, Any]]] = [
        ("backdated_grant_before_recording", {"cutoff": 0},
         {"decision": "DENY"}, {"decision": ask([grant], 0, 0, 0)}),
        ("grant_in_force_from_recording", {"cutoff": 1},
         {"decision": "ALLOW"}, {"decision": ask([grant], 1, 1, 1)}),
        ("grant_ends_at_valid_until", {"cutoffs": [5, 6]},
         {"decisions": ["ALLOW", "DENY"]}, {"decisions": [ask([grant], 5, 5, 5), ask([grant], 6, 6, 6)]}),
        ("revocation_not_retroactive", {"cutoffs": [3, 4], "now": 5},
         {"decisions": ["ALLOW", "DENY"]}, {"decisions": [ask([revoked], 3, 5, 5), ask([revoked], 4, 5, 5)]}),
        ("session_binds_cutoff", {"requested": 5, "session": [3, 7], "now": 5},
         {"decisions": ["ALLOW", "DENY"]}, {"decisions": [ask([revoked], 5, 3, 5), ask([revoked], 5, 7, 5)]}),
        ("deny_wins", {"cutoff": 3, "orders": ["allow_first", "deny_first"]},
         {"contractor": ["DENY", "DENY"], "operator": "ALLOW", "before_deny": "ALLOW"},
         {"contractor": [ask([grant, deny], 3, 3, 3, ("Contractor Reviewer",)),
                         ask([deny, grant], 3, 3, 3, ("Contractor Reviewer",))],
          "operator": ask([grant, deny], 3, 3, 3),
          "before_deny": ask([grant, deny], 2, 3, 3, ("Contractor Reviewer",))}),
        ("dispatch_needs_release", {"access": True},
         {"access_only": "DENY", "with_permit": "DENY", "with_release": "ALLOW"},
         {"access_only": au.authority_decision("LOT_DISPATCH", True, False, False),
          "with_permit": au.authority_decision("LOT_DISPATCH", True, False, True),
          "with_release": au.authority_decision("LOT_DISPATCH", True, True, False)}),
        ("work_needs_permit", {"access": True},
         {"access_only": "DENY", "with_release": "DENY", "with_permit": "ALLOW"},
         {"access_only": au.authority_decision("WORK_EXECUTION", True, False, False),
          "with_release": au.authority_decision("WORK_EXECUTION", True, True, False),
          "with_permit": au.authority_decision("WORK_EXECUTION", True, False, True)}),
        ("release_from_lab_only", {"lot": "LOT-M1"},
         {"lab": True, "manager": False, "permit_record": False, "requester_as_issuer": False},
         {"lab": lot_cleared([release]),
          "manager": lot_cleared([{**release, "issuer_role": "Refinery Operations Manager"}]),
          "permit_record": lot_cleared([{**release, "record_kind": "OPERATIONAL_PERMIT"}]),
          # The model's try_release refuses the requester as issuer. So does the release rule itself.
          "requester_as_issuer": lot_cleared([{**release, "issuer_person_id": "PER-901"}])}),
        ("separation_of_duties", {"proposer": "PER-950"},
         {"other_human": True, "proposer": False, "agent": False},
         {"other_human": approved("PER-950", "PER-902", True),
          "proposer": approved("PER-950", "PER-950", True),
          "agent": approved("PER-950", "PER-951", False)}),
        ("no_write_below_level_three", {"levels": [0, 1, 2, 3, 4]},
         {"approved": ["DENY", "DENY", "DENY", "ALLOW", "ALLOW"], "autonomous_level_3": "DENY", "unapproved_level_4": "DENY"},
         {"approved": [au.ot_write_decision(level, False, True) for level in range(5)],
          "autonomous_level_3": au.ot_write_decision(3, True, True),
          "unapproved_level_4": au.ot_write_decision(4, False, False)}),
    ]
    expected = [StepRecord(i, {}, label, inputs, "ENABLED", want, {}) for i, (label, inputs, want, _got) in enumerate(rows)]
    actual = [StepRecord(i, {}, label, inputs, "ENABLED", got, {}) for i, (label, inputs, _want, got) in enumerate(rows)]
    return _pack_result("wm2_authority", expected, actual)


def replay_wm2_runtime() -> ModelReplayResult:
    """Replay the scenario of ``wm2_runtime.qnt`` through the Branch runtime and its companions.

    The expected answers are written out by hand from the model. The actual answers come
    from Branches on real SQLite files in a temporary folder. Most steps run on one Branch,
    and some have a Branch of their own. Two answers come from a companion alone:
    ``close_decision`` for a close with one cent of imbalance, because the subledger refuses
    such an entry, and ``handoff_record`` for a change of tier at the tolerance.
    """
    import shutil
    import tempfile
    from pathlib import Path

    from generators.world_kernel import RefineryWorldKernel, TankState, WorldState
    from generators.v2 import branch_runtime as br
    from integration.v2 import clocks, fidelity_tiers as ft, finance_outbox as fo, resource_queue as rq
    from integration.v2 import state_authority as sa, subledger as sl, workforce

    t0 = "2026-05-06T16:00:00.000000Z"
    people = workforce.load_slice()
    folder = tempfile.mkdtemp(prefix="wm2-runtime-replay-")
    opened: list[Any] = []

    def movement(key: str, movement_id: str, *, cost: Any = "100/3", source: str = sa.PLANT_PHYSICS, kind: str = "RECEIPT",
                 product: str = "ULSD") -> dict:
        return sa.command("RECORD_INVENTORY_MOVEMENT", idempotency_key=key, effective_at_utc=t0, source_domain=source, payload={
            "kind": kind, "movement_id": movement_id, "product": product, "quantity": 3, "unit_cost_cents": cost,
            "source_ref": "RUN-1", "provenance_class": "SYNTHETIC"})

    try:
        db = str(Path(folder) / "branch.sqlite")
        state = WorldState("world-v2.0.0", "main", 42, clocks.parse_utc_z(t0))
        state.tanks["TK-301"] = TankState("TK-301", 0, 5000, 0.85, 400000.0, inflow_kg_s=2.5, outflow_kg_s=1.0)
        outbox = fo.FinanceOutbox(db, "main")
        opened.append(outbox)
        runtime = br.BranchRuntime(
            kernel=RefineryWorldKernel(state, step_seconds=3600),
            queue=rq.ResourceQueue("main", rq.baseline_resources(people["craft_daily_caps"]), t0),
            subledger=sl.Subledger("main", "2026-05"), outbox=outbox, workforce_slice=people, scenario_windows=[])

        def small(name: str, kind: type = br.BranchRuntime, **options: Any) -> Any:
            """Another Branch on its own database, for a step that needs a fault or that stops the Branch."""
            begin = WorldState("world-v2.0.0", "main", 42, clocks.parse_utc_z(t0))
            begin.tanks["TK-301"] = TankState("TK-301", 0, 5000, 0.85, 400000.0, inflow_kg_s=2.5, outflow_kg_s=1.0)
            box = fo.FinanceOutbox(str(Path(folder) / f"{name}.sqlite"), "main")
            opened.append(box)
            return kind(kernel=RefineryWorldKernel(begin, step_seconds=3600),
                        queue=rq.ResourceQueue("main", rq.baseline_resources(people["craft_daily_caps"]), t0),
                        subledger=sl.Subledger("main", "2026-05"), outbox=box, workforce_slice=people, **options)

        def seen(record: Mapping[str, Any], branch: Any = None) -> dict[str, Any]:
            branch = runtime if branch is None else branch
            return {"outcome": record["status"], "entries": len(branch.subledger.entries), "rows": len(branch.outbox.rows()),
                    "holds": len(branch.quality.lots)}

        def statuses() -> list[str]:
            return [row["status"] for row in runtime.outbox.rows()]

        rows: list[tuple[str, dict[str, Any], dict[str, Any], dict[str, Any]]] = []
        rows.append(("post_adds_one_entry_and_one_row", {"key": "k1", "source": "plant"},
                     {"outcome": "APPLIED", "entries": 1, "rows": 1, "holds": 0}, seen(runtime.dispatch(movement("k1", "M1")))))
        rows.append(("same_command_again_applies_once", {"key": "k1", "content": "same"},
                     {"outcome": "APPLIED", "entries": 1, "rows": 1, "holds": 0}, seen(runtime.dispatch(movement("k1", "M1")))))
        rows.append(("other_content_under_the_key_is_quarantined", {"key": "k1", "content": "other"},
                     {"outcome": "QUARANTINED", "entries": 1, "rows": 1, "holds": 0},
                     seen(runtime.dispatch(movement("k1", "M1", cost="101/3")))))
        rows.append(("non_writer_source_is_rejected", {"key": "k2", "source": "lab"},
                     {"outcome": "REJECTED", "entries": 1, "rows": 1, "holds": 0},
                     seen(runtime.dispatch(movement("k2", "M2", source=sa.LAB_QUALITY)))))
        rows.append(("the_source_is_checked_before_the_key", {"key": "k1", "source": "lab"},
                     {"outcome": "REJECTED", "entries": 1, "rows": 1, "holds": 0},
                     seen(runtime.dispatch(movement("k1", "M1", source=sa.LAB_QUALITY)))))
        rows.append(("failed_handler_changes_nothing", {"key": "k2", "fails": True},
                     {"outcome": "ROLLED_BACK", "entries": 1, "rows": 1, "holds": 0},
                     seen(runtime.dispatch(movement("k2", "M2", kind="TRANSFER")))))

        def posts_and_fails(command: Mapping[str, Any], parts: Mapping[str, Any]) -> dict[str, Any]:
            br._record_inventory_movement(command, parts)
            raise RuntimeError("the handler failed after its entry and its row were written")

        def posts_and_strays(command: Mapping[str, Any], parts: Mapping[str, Any]) -> dict[str, Any]:
            parts["quality_holds"].lots["LOT-9"] = {"status": "QUALITY_HOLD"}
            return br._record_inventory_movement(command, parts)

        for label, fault, inputs in (("late_failure_takes_back_the_entry_and_the_row", posts_and_fails, {"key": "k1", "fails": True}),
                                     ("write_into_another_domain_takes_back_everything", posts_and_strays, {"key": "k1", "strays": True})):
            faulty = small(label, extra_handlers={"RECORD_INVENTORY_MOVEMENT": fault})
            rows.append((label, inputs, {"outcome": "ROLLED_BACK", "entries": 0, "rows": 0, "holds": 0},
                         seen(faulty.dispatch(movement("k1", "M1")), faulty)))
        hold = sa.command("SET_QUALITY_HOLD", idempotency_key="k3", effective_at_utc=t0, source_domain=sa.LAB_QUALITY,
                          payload={"lot_id": "LOT-1", "reason": "ASSAY_PENDING"})
        rows.append(("hold_is_state_of_plant_physics", {"key": "k3", "source": "lab"},
                     {"outcome": "APPLIED", "entries": 1, "rows": 1, "holds": 1}, seen(runtime.dispatch(hold))))

        runtime.dispatch(movement("k4", "M4"))
        runtime.dispatch(movement("k5", "M5"))
        answers: list[Any] = [ConnectionError("down")]

        def finance(request: Mapping[str, Any]) -> dict[str, Any]:
            answer = answers.pop(0) if answers else None
            if isinstance(answer, BaseException):
                raise answer
            return {"finance_posting_id": "FIN-" + request["idempotency_key"]}

        runtime.outbox.deliver(finance)
        after_transient = statuses()
        answers.extend([None, ValueError("account closed")])
        runtime.outbox.deliver(finance)
        rows.append(("outbox_keeps_its_order_and_dead_letters", {"answers": ["TRANSIENT", "OK", "FATAL", "OK"]},
                     {"after_transient": ["PENDING", "PENDING", "PENDING"], "at_the_end": ["POSTED", "DEAD_LETTERED", "POSTED"]},
                     {"after_transient": after_transient, "at_the_end": statuses()}))

        runtime.outbox.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        backup = str(Path(folder) / "backup.sqlite")
        shutil.copyfile(db, backup)
        unknown = seen(runtime.dispatch(movement("k6", "M6", cost=None)))
        # Another Branch asks for the close, so that this one goes on with its period open whatever the answer is.
        waiting = small("waiting")
        waiting.dispatch(movement("k6", "M6", cost=None))
        blocked = waiting.finance(lambda ledger: ledger.close_period("2026-05"))
        rows.append(("unknown_cost_blocks_the_close", {"unknown_costs": 1, "imbalance_cents": 0},
                     {"outcome": "APPLIED", "rows": 3, "close": "BLOCKED", "reasons": ["UNKNOWN_COST"]},
                     {"outcome": unknown["outcome"], "rows": unknown["rows"], "close": blocked["status"],
                      "reasons": [item["reason"] for item in blocked["blocked"]]}))
        rows.append(("one_cent_of_imbalance_blocks_the_close", {"unknown_costs": 0, "imbalance_cents": [1, -1, 0]},
                     {"statuses": ["BLOCKED", "BLOCKED", "CLOSED"]},
                     {"statuses": [sl.close_decision("2026-05", holds=[], closed_periods=[], imbalance=cents, first_period="2026-05")["status"]
                                   for cents in (1, -1, 0)]}))

        posted = runtime.finance(lambda ledger: ledger.resolve_cost("HOLD-M6", 40))
        rows.append(("cost_that_arrives_posts_its_entry_and_its_row", {"unknown_costs": 1},
                     {"posted": ["JE-M6"], "entries": 4, "rows": 4, "last_row": "PENDING", "unknown_costs": 0},
                     {"posted": [entry["entry_id"] for entry in posted], "entries": len(runtime.subledger.entries),
                      "rows": len(runtime.outbox.rows()), "last_row": statuses()[-1],
                      "unknown_costs": len(runtime.subledger.unknown_cost_holds())}))
        closing = small("closing")
        closing.dispatch(movement("k1", "M1"))
        rows.append(("period_without_an_unknown_cost_closes", {"unknown_costs": 0, "imbalance_cents": 0}, {"close": "CLOSED"},
                     {"close": closing.finance(lambda ledger: ledger.close_period("2026-05"))["status"]}))

        def handoff(after_kg: float, gl_cents: int) -> str:
            totals = {ft.MASS: 1_000_000.0, ft.CARBON: None, ft.HYDROGEN: None, ft.SULFUR: None, ft.ENERGY: None}
            return ft.handoff_record(at_utc=t0, from_tier="R", to_tier="C", before=totals, after={**totals, ft.MASS: after_kg},
                                     gl_imbalance_before_cents=0, gl_imbalance_after_cents=gl_cents,
                                     pending_before_sha256="a" * 64, pending_after_sha256="a" * 64)["status"]

        rows.append(("handoff_holds_at_the_tolerance_and_stops_past_it", {"mass_jump": [0, 1, 2], "gl_cents": [0, 1]},
                     {"no_jump": "PASS", "at_tolerance": "PASS", "past_tolerance": "VIOLATION", "ledger_moved": "VIOLATION"},
                     {"no_jump": handoff(1_000_000.0, 0), "at_tolerance": handoff(1_000_001.0, 0),
                      "past_tolerance": handoff(1_000_002.0, 0), "ledger_moved": handoff(1_000_000.0, 1)}))

        class Jumps(br.BranchRuntime):
            jump_kg = 0.0

            def _enter_tier(self, tier: str) -> None:
                super()._enter_tier(tier)
                self.kernel.state.tanks["TK-301"].mass_kg += self.jump_kg

        def change_tier(jump_kg: float) -> dict[str, Any]:
            branch = small(f"jump-{jump_kg}", Jumps, scenario_windows=[["2026-05-06T17:00:00.000000Z", "2026-05-06T18:00:00.000000Z"]])
            branch.jump_kg = jump_kg
            try:
                branch.advance_to("2026-05-06T17:01:00.000000Z")
            except ft.TierHandoffViolation:
                pass
            try:
                branch.checkpoint()
                goes_on = True
            except br.BranchHalted:
                goes_on = False
            return {"tier": branch.tier_log.tier, "handoffs": len(branch.tier_log.records), "goes_on": goes_on}

        # The tank holds about 405,400 kg at the change, so one tolerance is about 0.4 kg.
        rows.append(("branch_stops_at_a_handoff_that_does_not_hold", {"mass_jump": [0.5, 2]},
                     {"inside": {"tier": "C", "handoffs": 1, "goes_on": True}, "outside": {"tier": "R", "handoffs": 0, "goes_on": False}},
                     {"inside": change_tier(0.2), "outside": change_tier(0.8)}))

        checkpoint = runtime.checkpoint()

        def restore(path: str) -> str:
            try:
                again = br.BranchRuntime.restore(checkpoint, outbox_db_path=path, workforce_slice=people)
            except fo.RecoveryGap as gap:
                return gap.code
            opened.append(again.outbox)
            return "RESTORED" if again.checkpoint().to_bytes() == checkpoint.to_bytes() else "ANOTHER_BRANCH"

        rows.append(("restore_needs_the_recorded_tail", {"recorded": 4, "found": [3, 4]},
                     {"recorded": 4, "older_database": "RECOVERY_GAP", "same_database": "RESTORED"},
                     {"recorded": checkpoint.manifest["outbox_head"]["sequence"], "older_database": restore(backup),
                      "same_database": restore(db)}))

        child = br.BranchRuntime.fork(checkpoint, "what-if", outbox_db_path=db, workforce_slice=people)
        opened.append(child.outbox)
        rows.append(("fork_clones_every_part", {"parts": ["holds", "journal", "rows"]},
                     {"holds": True, "journal": True, "rows": True, "kernel": True},
                     {"holds": child.quality.state_digest() == runtime.quality.state_digest(),
                      "journal": child.subledger.state_digest() == runtime.subledger.state_digest(),
                      "rows": child.outbox.state_digest() == runtime.outbox.state_digest(),
                      "kernel": child.kernel.state.digest() == runtime.kernel.state.digest()}))
    finally:
        for box in opened:
            box.close()
        shutil.rmtree(folder, ignore_errors=True)
    expected = [StepRecord(i, {}, label, inputs, "ENABLED", want, {}) for i, (label, inputs, want, _got) in enumerate(rows)]
    actual = [StepRecord(i, {}, label, inputs, "ENABLED", got, {}) for i, (label, inputs, _want, got) in enumerate(rows)]
    return _pack_result("wm2_runtime", expected, actual)


REPLAY_FUNCTIONS: dict[str, Callable[[], ModelReplayResult]] = {
    "po01_tank_bounds": replay_po01_tank_bounds,
    "po03_idempotency": replay_po03_idempotency,
    "po08_noninterference": replay_po08_noninterference,
    "po09_branch_isolation": replay_po09_branch_isolation,
    "po10_policy_authorization": replay_po10_policy_authorization,
    "po14_sis_safety": replay_po14_sis_safety,
    "po15_sparkplug_lifecycle": replay_po15_sparkplug_lifecycle,
    "po19_tank_cert_and_crude_switch": replay_po19_tank_cert_and_crude_switch,
    "j29_delivery_isolation": replay_j29_delivery_isolation,
    "wm2_authority": replay_wm2_authority,
    "wm2_runtime": replay_wm2_runtime,
}


def replay_all_models() -> dict[str, ModelReplayResult]:
    return {name: fn() for name, fn in REPLAY_FUNCTIONS.items()}


# ---------------------------------------------------------------------------
# Single-guard Python mutation probe for each registered model
# ---------------------------------------------------------------------------


def run_guard_mutation_probe(model: str) -> dict[str, Any]:
    """Mutate one Python guard in memory while leaving .qnt untouched and detect first divergence."""
    if model not in REPLAY_FUNCTIONS:
        raise ValueError(f"Unknown model {model!r}")

    if model == "po01_tank_bounds":
        import generators.equations as eq_mod

        orig = eq_mod.step_tank_with_exact_crossing

        def mut_po01(opening, min_m, max_m, in_r, out_r, dt_s, loss_rate_kg_s=0.0, rule="throttle"):
            if in_r < 0.0:
                in_r = 0.0
            return orig(opening, min_m, max_m, in_r, out_r, dt_s, loss_rate_kg_s=loss_rate_kg_s, rule=rule)

        with mock.patch.object(eq_mod, "step_tank_with_exact_crossing", mut_po01):
            res = replay_po01_tank_bounds()
    elif model == "po03_idempotency":
        from integration.outbox_inbox_service import AtomicStagingInboxService, ConsumeOutcome

        orig = AtomicStagingInboxService.consume_event

        def mut_po03(self, event, *, inject_crash_after_staging_before_ack=False):
            out = orig(self, event, inject_crash_after_staging_before_ack=inject_crash_after_staging_before_ack)
            if out.status == "CONFLICT_QUARANTINED":
                return ConsumeOutcome("IDEMPOTENT_DUPLICATE", out.delivery_key, out.event_id, out.payload_digest)
            return out

        with mock.patch.object(AtomicStagingInboxService, "consume_event", mut_po03):
            res = replay_po03_idempotency()
    elif model == "po08_noninterference":
        import lakehouse.delta.reader_as_of as reader_mod

        orig = reader_mod.grant_allows

        def mut_po08(grants, role, channel, purpose, cutoff):
            allow_only = [g for g in grants if g.effect == "ALLOW"]
            return orig(allow_only, role, channel, purpose, cutoff)

        with mock.patch.object(reader_mod, "grant_allows", mut_po08):
            res = replay_po08_noninterference()
    elif model == "po09_branch_isolation":
        from generators.world_kernel import RefineryWorldKernel

        orig = RefineryWorldKernel.draw_uniform

        def mut_po09(self, stream_key):
            if stream_key == "extra":
                orig(self, "weather")
            return orig(self, stream_key)

        with mock.patch.object(RefineryWorldKernel, "draw_uniform", mut_po09):
            res = replay_po09_branch_isolation()
    elif model == "po10_policy_authorization":
        from policy.engine import PolicyGateService

        orig = PolicyGateService._authorize_locked

        def mut_po10(self, **kwargs):
            if kwargs.get("approver_is_agent"):
                kwargs = dict(kwargs, approver_is_agent=False)
            return orig(self, **kwargs)

        with mock.patch.object(PolicyGateService, "_authorize_locked", mut_po10):
            res = replay_po10_policy_authorization()
    elif model == "po14_sis_safety":
        import ot.sis_safety as sis_mod

        orig = sis_mod.evaluate_2oo3_vote

        def mut_po14(violated, bad, policy=sis_mod.DEGRADED_POLICY_1OO2_THEN_TRIP):
            bad_cnt = sum(1 for b in bad if b)
            healthy = sum(1 for v, b in zip(violated, bad) if (not b) and v)
            if bad_cnt == 0 and healthy == 1:
                return True, "MUTANT_1OO3"
            return orig(violated, bad, policy=policy)

        with mock.patch.object(sis_mod, "evaluate_2oo3_vote", mut_po14):
            res = replay_po14_sis_safety()
    elif model == "po15_sparkplug_lifecycle":
        from ot.opcua_sparkplug_v2 import QUALITY_BAD, QUALITY_GOOD, SparkplugBOutagePublisherV2

        orig = SparkplugBOutagePublisherV2.publish_sample

        def mut_po15(self, tag_id, value, quality_code, effective_at_s, published_at_s=None):
            if quality_code == QUALITY_BAD and tag_id in self._birthed_tags:
                quality_code = QUALITY_GOOD
            return orig(self, tag_id, value, quality_code, effective_at_s, published_at_s=published_at_s)

        with mock.patch.object(SparkplugBOutagePublisherV2, "publish_sample", mut_po15):
            res = replay_po15_sparkplug_lifecycle()
    elif model == "po19_tank_cert_and_crude_switch":
        from generators.wm3_plantwide_aging import PO19TankCertAndCrudeSwitchSM

        orig = PO19TankCertAndCrudeSwitchSM.line_up_switch

        def mut_po19(self, *, from_tank, to_tank):
            s = self.state
            if (
                (from_tank, to_tank) == (1, 2)
                and not self.is_switch_active(s.switch_state)
                and s.active_switches == 0
                and s.t1_state == "FEEDING"
                and s.t1_valve_open
                and s.t2_state == "QUALITY_HOLD"
                and not s.t2_receiving
                and not s.t2_dispatch_open
            ):
                s.switch_state = "LINED_UP"
                s.switch_from = 1
                s.switch_to = 2
                s.active_switches += 1
                s.switch_age = 1
                return None
            return orig(self, from_tank=from_tank, to_tank=to_tank)

        with mock.patch.object(PO19TankCertAndCrudeSwitchSM, "line_up_switch", mut_po19):
            res = replay_po19_tank_cert_and_crude_switch()
    elif model == "j29_delivery_isolation":
        from evaluations import j29_harness as j29h

        orig = j29h._make_recovery_event

        def mut_j29(n, *, bbl=None, source=None):
            ev = orig(n, bbl=bbl, source=source)
            ev["delivery_key"] = f"DK-GLOBAL-{n}"
            return ev

        with mock.patch.object(j29h, "_make_recovery_event", mut_j29):
            res = replay_j29_delivery_isolation()
    elif model == "wm2_authority":
        from integration.v2 import authority as au

        def mut_wm2(any_allow: bool, any_deny: bool) -> str:
            # An ALLOW now wins over a DENY.
            return au.ALLOW if any_allow else au.DENY

        with mock.patch.object(au, "combine_effects", mut_wm2):
            res = replay_wm2_authority()
    elif model == "wm2_runtime":
        from integration.v2 import subledger as sl

        orig_close = sl.close_decision

        def mut_close(period, *, holds, closed_periods, imbalance, first_period):
            # The close no longer sees the holds of unknown costs, so none of them blocks it.
            return orig_close(period, holds=[], closed_periods=closed_periods, imbalance=imbalance, first_period=first_period)

        with mock.patch.object(sl, "close_decision", mut_close):
            res = replay_wm2_runtime()
    else:
        raise ValueError(f"Unhandled model {model!r}")

    return {
        "model": model,
        "mutation_detected": not res.passed,
        "first_divergence": res.first_divergence,
    }


# ---------------------------------------------------------------------------
# V07 gate-execution integrity verifier
# ---------------------------------------------------------------------------


def verify_quint_gate_integrity(report: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Verify scripts/quint_checks.py declares the full depth of each model and every mutant (real ppc-quint.json schema)."""
    from scripts import quint_checks

    errors: list[str] = []
    if dict(quint_checks.MODELS) != EXPECTED_MODEL_DEPTHS:
        errors.append(
            f"MODELS mismatch: expected {EXPECTED_MODEL_DEPTHS}, got {dict(quint_checks.MODELS)}"
        )
    if set(quint_checks.MUTANTS) != set(ALL_REGISTERED_MUTANTS):
        errors.append(
            f"MUTANTS mismatch: expected {sorted(ALL_REGISTERED_MUTANTS)}, got {sorted(quint_checks.MUTANTS)}"
        )
    else:
        for mutant, exp_model in ALL_REGISTERED_MUTANTS.items():
            actual_model = quint_checks.MUTANTS[mutant][0]
            if actual_model != exp_model:
                errors.append(
                    f"Mutant {mutant!r} maps to model {actual_model!r}, expected {exp_model!r}"
                )
    if not ORIGINAL_SIX_MUTANTS.issubset(quint_checks.MUTANTS):
        errors.append("Missing one or more of the 6 original registered mutants")
    if len(quint_checks.MUTANTS) != 45:
        errors.append(f"Expected 45 registered mutants, got {len(quint_checks.MUTANTS)}")

    live_checks: dict[str, str] = {}
    if report is not None:
        if report.get("schema") != "ppc-verification/1":
            errors.append(f"Unexpected report schema: {report.get('schema')!r}")
        if report.get("gate") != "quint":
            errors.append(f"Unexpected report gate: {report.get('gate')!r}")
        if report.get("status") != "passed":
            errors.append(f"Top-level report status must be 'passed', got {report.get('status')!r}")
        if "recorded_status" in report:
            errors.append(
                f"Saved/replayed report cannot count as live (recorded_status={report.get('recorded_status')!r})"
            )
        if report.get("omissions"):
            errors.append(f"Report contains non-empty omissions: {report.get('omissions')!r}")
        if report.get("not_run"):
            errors.append(f"Report contains non-empty not_run: {report.get('not_run')!r}")
        for exit_key in ("process_exit", "gate_exit"):
            if exit_key not in report:
                errors.append(f"Report missing required exit field {exit_key!r}")
            else:
                exit_val = report.get(exit_key)
                if type(exit_val) is not int or exit_val != 0:
                    errors.append(f"Report {exit_key} must be int 0, got {exit_val!r}")

        expected_keys = ["quint-cli", *EXPECTED_MODEL_DEPTHS, *ALL_REGISTERED_MUTANTS, "po09-traces"]
        expected_set = set(expected_keys)
        rep_expected = report.get("expected")
        if not isinstance(rep_expected, list):
            errors.append(f"Report 'expected' must be a list, got {rep_expected!r}")
        else:
            seen_exp: set[Any] = set()
            exp_bad = False
            for item in rep_expected:
                try:
                    hash(item)
                except TypeError:
                    errors.append(f"Report 'expected' contains unhashable entry: {item!r}")
                    exp_bad = True
                    continue
                if item in seen_exp:
                    errors.append(f"Report 'expected' contains duplicate entry: {item!r}")
                    exp_bad = True
                seen_exp.add(item)
            if not exp_bad and seen_exp != expected_set:
                errors.append(f"Report 'expected' mismatch: got {rep_expected!r}")

        results = report.get("results")
        if not isinstance(results, Mapping):
            errors.append("report['results'] must be a mapping")
        else:
            extra_keys = sorted(set(results) - expected_set)
            if extra_keys:
                errors.append(f"Unexpected extra entries in report['results']: {extra_keys}")
            non_live = {"skipped", "replayed", "cached", "omitted", "unavailable", "stale", "failed"}
            for label, entry in results.items():
                if not isinstance(entry, Mapping):
                    errors.append(f"Entry {label!r} must be a mapping")
                    continue
                status = entry.get("status")
                replayed = bool(entry.get("replayed"))
                skipped = bool(entry.get("skipped"))
                if status in non_live or "recorded_status" in entry or replayed or skipped:
                    errors.append(
                        f"Case {label!r} cannot count as live (status={status!r}, "
                        f"recorded_status={entry.get('recorded_status')!r}, replayed={replayed}, skipped={skipped})"
                    )
                elif status in ("passed", "counterexample"):
                    live_checks[label] = str(status)

            cli_entry = results.get("quint-cli")
            if not isinstance(cli_entry, Mapping) or cli_entry.get("status") != "passed":
                errors.append(f"Missing or non-passed 'quint-cli' entry: {cli_entry!r}")
            elif cli_entry.get("version") != quint_checks.QUINT_VERSION:
                errors.append(
                    f"quint-cli version must be {quint_checks.QUINT_VERSION!r}, got {cli_entry.get('version')!r}"
                )

            traces_entry = results.get("po09-traces")
            if not isinstance(traces_entry, Mapping) or traces_entry.get("status") != "passed":
                errors.append(f"Missing or non-passed 'po09-traces' entry: {traces_entry!r}")
            else:
                t_depth = traces_entry.get("depth")
                if type(t_depth) is not int or t_depth < 10:
                    errors.append(f"po09-traces depth must be int >= 10, got {t_depth!r}")
                if type(traces_entry.get("traces")) is not int or traces_entry.get("traces") != 32:
                    errors.append(f"po09-traces traces must be int 32, got {traces_entry.get('traces')!r}")
                if type(traces_entry.get("steps")) is not int or traces_entry.get("steps") != 320:
                    errors.append(f"po09-traces steps must be int 320, got {traces_entry.get('steps')!r}")
                if traces_entry.get("version") != quint_checks.QUINT_VERSION:
                    errors.append(
                        f"po09-traces version must be {quint_checks.QUINT_VERSION!r}, got {traces_entry.get('version')!r}"
                    )

            for model, (exp_inv, min_depth) in EXPECTED_MODEL_DEPTHS.items():
                entry = results.get(model)
                if not isinstance(entry, Mapping):
                    errors.append(f"Missing model entry {model!r}")
                elif entry.get("status") != "passed":
                    errors.append(f"Model {model!r} did not pass live (status={entry.get('status')!r})")
                else:
                    if entry.get("model") != model:
                        errors.append(
                            f"Model {model!r} model field mismatch: expected {model!r}, got {entry.get('model')!r}"
                        )
                    depth = entry.get("depth")
                    if type(depth) is not int or depth < min_depth:
                        errors.append(
                            f"Model {model!r} depth must be int >= {min_depth}, got {depth!r}"
                        )
                    if entry.get("invariant") != exp_inv:
                        errors.append(
                            f"Model {model!r} invariant mismatch: expected {exp_inv!r}, got {entry.get('invariant')!r}"
                        )
                    if type(entry.get("exit_code")) is not int or entry.get("exit_code") != 0:
                        errors.append(f"Model {model!r} exit_code must be int 0, got {entry.get('exit_code')!r}")
                    if entry.get("version") != quint_checks.QUINT_VERSION:
                        errors.append(
                            f"Model {model!r} Quint version mismatch: expected {quint_checks.QUINT_VERSION!r}, got {entry.get('version')!r}"
                        )
                    if entry.get("apalache") != quint_checks.APALACHE_VERSION:
                        errors.append(
                            f"Model {model!r} Apalache version mismatch: expected {quint_checks.APALACHE_VERSION!r}, got {entry.get('apalache')!r}"
                        )

            for mutant in ALL_REGISTERED_MUTANTS:
                entry = results.get(mutant)
                if not isinstance(entry, Mapping) or entry.get("status") != "counterexample":
                    errors.append(
                        f"Mutant {mutant!r} did not execute counterexample (entry={entry!r})"
                    )
                else:
                    mut_spec = quint_checks.MUTANTS.get(mutant)
                    if mut_spec is None:
                        errors.append(f"Mutant {mutant!r} missing from quint_checks.MUTANTS")
                        continue
                    depth = entry.get("depth")
                    exp_mut_model, exp_mut_inv, max_mut_depth = mut_spec[:3]
                    if type(depth) is not int or depth < 0 or depth > max_mut_depth:
                        errors.append(
                            f"Mutant {mutant!r} depth must be int in [0, {max_mut_depth}], got {depth!r}"
                        )
                    if entry.get("invariant") != exp_mut_inv:
                        errors.append(
                            f"Mutant {mutant!r} invariant mismatch: expected {exp_mut_inv!r}, got {entry.get('invariant')!r}"
                        )
                    if entry.get("model") != exp_mut_model:
                        errors.append(
                            f"Mutant {mutant!r} model mismatch: expected {exp_mut_model!r}, got {entry.get('model')!r}"
                        )
                    if type(entry.get("exit_code")) is not int or entry.get("exit_code") != 1:
                        errors.append(
                            f"Mutant {mutant!r} exit_code must be int 1, got {entry.get('exit_code')!r}"
                        )
                    if entry.get("version") != quint_checks.QUINT_VERSION:
                        errors.append(
                            f"Mutant {mutant!r} Quint version mismatch: expected {quint_checks.QUINT_VERSION!r}, got {entry.get('version')!r}"
                        )
                    if entry.get("apalache") != quint_checks.APALACHE_VERSION:
                        errors.append(
                            f"Mutant {mutant!r} Apalache version mismatch: expected {quint_checks.APALACHE_VERSION!r}, got {entry.get('apalache')!r}"
                        )

    return {
        "ok": len(errors) == 0,
        "model_count": len(quint_checks.MODELS),
        "mutant_count": len(quint_checks.MUTANTS),
        "original_six_present": ORIGINAL_SIX_MUTANTS.issubset(quint_checks.MUTANTS),
        "live_checks": live_checks,
        "errors": errors,
    }
