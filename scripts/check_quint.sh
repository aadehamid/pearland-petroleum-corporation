#!/usr/bin/env bash
# Deterministic Quint formal verification runner (ADR-0050, ADR-0064, ADR-0071 Condition 1.5).
# Typechecks and runs Apalache bounded model checking on every spec under verification/quint/.
set -euo pipefail

REPO_ROOT="$(git rev-parse --show-toplevel)"
cd "$REPO_ROOT"

QUINT_VERSION="${PPC_QUINT_VERSION:-0.35.0}"
MAX_STEPS="${PPC_QUINT_MAX_STEPS:-8}"

if command -v quint >/dev/null 2>&1 && [ "$(quint --version 2>/dev/null | tr -d '[:space:]')" = "$QUINT_VERSION" ]; then
  QUINT_CMD=(quint)
elif command -v npx >/dev/null 2>&1; then
  QUINT_CMD=(npx --yes "@informalsystems/quint@${QUINT_VERSION}")
elif command -v quint >/dev/null 2>&1; then
  echo "WARN: using unpinned quint $(quint --version 2>/dev/null || true) instead of ${QUINT_VERSION}" >&2
  QUINT_CMD=(quint)
else
  echo "FAIL: neither 'quint' nor 'npx' is available on PATH" >&2
  exit 1
fi

# Format: "path:invariant:min_steps" (ADR-0071 Condition 1.5: min_steps >= longest_sequence + 2 and >= 8)
SPECS=(
  "verification/quint/po01_tank_bounds.qnt:safety_all:8"
  "verification/quint/po03_idempotency.qnt:safety_all:10"
  "verification/quint/po08_noninterference.qnt:non_interference:8"
  "verification/quint/po09_branch_isolation.qnt:safety_all:10"
  "verification/quint/po10_policy_authorization.qnt:safety_all:8"
  "verification/quint/po14_sis_safety.qnt:safety_all:10"
  "verification/quint/po15_sparkplug_lifecycle.qnt:safety_all:10"
  "verification/quint/po19_tank_cert_and_crude_switch.qnt:safety_all:12"
)

# Ensure every .qnt file under verification/quint/ (including subfolders) is registered above
expected_files="$(printf '%s\n' "${SPECS[@]}" | cut -d: -f1 | LC_ALL=C sort)"
actual_files="$(find verification/quint -type f -name '*.qnt' | LC_ALL=C sort)"
if [ "$expected_files" != "$actual_files" ]; then
  echo "FAIL: verification/quint/**/*.qnt files do not match scripts/check_quint.sh manifest" >&2
  diff -u <(printf '%s\n' "$expected_files") <(printf '%s\n' "$actual_files") >&2 || true
  exit 1
fi

# Run Apalache inside a temporary directory so _apalache-out/ never dirties the repository tree
WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/ppc-quint-XXXXXX")"
trap 'rm -rf "$WORK_DIR"' EXIT

echo "== Quint formal verification (Apalache bounded model check, base max-steps=${MAX_STEPS}) =="
for entry in "${SPECS[@]}"; do
  IFS=: read -r spec inv min_steps <<< "$entry"
  eff_steps="$MAX_STEPS"
  if [ "$min_steps" -gt "$eff_steps" ]; then
    eff_steps="$min_steps"
  fi
  if [ "$eff_steps" -lt 8 ]; then
    eff_steps=8
  fi
  abs_spec="${REPO_ROOT}/${spec}"
  echo "  typecheck  ${spec}"
  (cd "$WORK_DIR" && "${QUINT_CMD[@]}" typecheck "${abs_spec}")
  echo "  verify     ${spec} (${inv}, max-steps=${eff_steps})"
  (cd "$WORK_DIR" && "${QUINT_CMD[@]}" verify --max-steps="${eff_steps}" --invariant="${inv}" "${abs_spec}")
done

echo "All ${#SPECS[@]} Quint specifications passed typecheck and Apalache verification."

echo
echo "== PO-03, PO-09, PO-10, PO-14, PO-15 & PO-19 registered Quint mutant counterexample checks (must produce Apalache [violation]) =="
run_expected_violation() {
  local label="$1"
  local main_mod="$2"
  local inv_name="$3"
  local mutant_file="$4"
  local max_steps="${5:-4}"
  local out_file="${WORK_DIR}/${label}.log"
  set +e
  (cd "$WORK_DIR" && "${QUINT_CMD[@]}" verify --main="${main_mod}" --max-steps="${max_steps}" --invariant="${inv_name}" "${mutant_file}" >"${out_file}" 2>&1)
  local rc=$?
  set -e
  if [ "$rc" -eq 0 ]; then
    echo "FAIL: mutant ${label} unexpectedly passed Apalache verification!" >&2
    cat "${out_file}" >&2
    exit 1
  fi
  if ! grep -q '\[violation\]' "${out_file}"; then
    echo "FAIL: mutant ${label} exited ${rc} without an Apalache [violation] counterexample (possible parse/module error)!" >&2
    cat "${out_file}" >&2
    exit 1
  fi
  echo "  ok  ${label} produced Apalache [violation] on ${inv_name}"
}

# Mutant 1: PO-14 1oo3 voting replaces 2oo3 (must violate voter_single_channel_nuisance_immunity)
sed 's/bad_cnt == 0 and healthy_viol >= 2/bad_cnt == 0 and healthy_viol >= 1/' \
  "${REPO_ROOT}/verification/quint/po14_sis_safety.qnt" > "${WORK_DIR}/po14_mutant_1oo3.qnt"
run_expected_violation "po14_mutant_1oo3" "po14_sis_safety" "voter_single_channel_nuisance_immunity" "${WORK_DIR}/po14_mutant_1oo3.qnt"

# Mutant 2: PO-14 non-latching trip returns to NORMAL when cause clears (must violate latch_persists_without_authorized_reset)
sed 's/sis_state'\'' = if (trip) "TRIPPED_LATCHED" else sis_state/sis_state'\'' = if (trip) "TRIPPED_LATCHED" else "NORMAL"/' \
  "${REPO_ROOT}/verification/quint/po14_sis_safety.qnt" > "${WORK_DIR}/po14_mutant_nolatch.qnt"
run_expected_violation "po14_mutant_nolatch" "po14_sis_safety" "latch_persists_without_authorized_reset" "${WORK_DIR}/po14_mutant_nolatch.qnt"

# Mutant 3: PO-15 no-wrap seq increment (must violate seq_in_byte_range via mid-session start at seq=255)
sed 's/pure def inc_u8(x: int): int = if (x >= 255) 0 else x + 1/pure def inc_u8(x: int): int = x + 1/' \
  "${REPO_ROOT}/verification/quint/po15_sparkplug_lifecycle.qnt" > "${WORK_DIR}/po15_mutant_nowrap.qnt"
run_expected_violation "po15_mutant_nowrap" "po15_sparkplug_lifecycle" "seq_in_byte_range" "${WORK_DIR}/po15_mutant_nowrap.qnt"

# Mutant 4: PO-19 close-before-open switch (closes outgoing valve before incoming valve opens -> violates cdu_always_has_open_feed_tank)
sed -e "s/t1_valve_open' = if (switch_to == 1) true else t1_valve_open,/t1_valve_open' = false,/" \
    -e "s/t2_valve_open' = if (switch_to == 2) true else t2_valve_open,/t2_valve_open' = false,/" \
  "${REPO_ROOT}/verification/quint/po19_tank_cert_and_crude_switch.qnt" > "${WORK_DIR}/po19_mutant_close_before_open.qnt"
run_expected_violation "po19_mutant_close_before_open" "po19_tank_cert_and_crude_switch" "cdu_always_has_open_feed_tank" "${WORK_DIR}/po19_mutant_close_before_open.qnt" 6

# Mutant 5: PO-19 uncertified tank lineup (allows lining up QUALITY_HOLD tank -> violates no_uncertified_tank_feeds_or_dispatches)
sed 's/t2_certified and t2_state == "CERTIFIED" and not(t2_receiving) and not(t2_dispatch_open)/t2_state == "QUALITY_HOLD" and not(t2_receiving) and not(t2_dispatch_open)/' \
  "${REPO_ROOT}/verification/quint/po19_tank_cert_and_crude_switch.qnt" > "${WORK_DIR}/po19_mutant_uncertified_feed.qnt"
run_expected_violation "po19_mutant_uncertified_feed" "po19_tank_cert_and_crude_switch" "no_uncertified_tank_feeds_or_dispatches" "${WORK_DIR}/po19_mutant_uncertified_feed.qnt" 6

# Mutant 6: PO-19 dropped single-switch guard (allows concurrent second line-up -> active_switches == 2 -> violates at_most_one_switch_active)
sed 's/not(is_switch_active(switch_state)) and active_switches == 0,/true,/' \
  "${REPO_ROOT}/verification/quint/po19_tank_cert_and_crude_switch.qnt" > "${WORK_DIR}/po19_mutant_double_switch.qnt"
run_expected_violation "po19_mutant_double_switch" "po19_tank_cert_and_crude_switch" "at_most_one_switch_active" "${WORK_DIR}/po19_mutant_double_switch.qnt" 6

# PO-03. A later commit can suppress a pending write. Matching keys alone can hide changed bytes.
sed 's/^    ledger_txn1_done,$/    true,/' \
  "${REPO_ROOT}/verification/quint/po03_idempotency.qnt" > "${WORK_DIR}/po03_mutant_order.qnt"
run_expected_violation "po03_mutant_order" "po03_idempotency" "ordered_delivery" "${WORK_DIR}/po03_mutant_order.qnt" 6

sed 's/^    sink1 == expected1,$/    sink1.keys() == pinned_txn1,/' \
  "${REPO_ROOT}/verification/quint/po03_idempotency.qnt" > "${WORK_DIR}/po03_mutant_bytes.qnt"
run_expected_violation "po03_mutant_bytes" "po03_idempotency" "exact_receipts" "${WORK_DIR}/po03_mutant_bytes.qnt" 6

# PO-10. Require counterexamples for inclusive expiry, an unchecked retry and a double effect.
sed 's/req.tick < 3/req.tick <= 3/' \
  "$REPO_ROOT/verification/quint/po10_policy_authorization.qnt" > "$WORK_DIR/po10_mutant_expiry.qnt"
run_expected_violation "po10_mutant_expiry" "po10_policy_authorization" "in_window" "$WORK_DIR/po10_mutant_expiry.qnt"

sed 's/^    if (allowed) all {/    if (allowed or replay) all {/' \
  "$REPO_ROOT/verification/quint/po10_policy_authorization.qnt" > "$WORK_DIR/po10_mutant_replay.qnt"
run_expected_violation "po10_mutant_replay" "po10_policy_authorization" "scoped_grant" "$WORK_DIR/po10_mutant_replay.qnt"

sed 's/if (replay) effects else effects + 1/effects + 1/' \
  "$REPO_ROOT/verification/quint/po10_policy_authorization.qnt" > "$WORK_DIR/po10_mutant_duplicate.qnt"
run_expected_violation "po10_mutant_duplicate" "po10_policy_authorization" "one_effect" "$WORK_DIR/po10_mutant_duplicate.qnt"

# PO-09. The parent, the frozen cut, the paired stream and grandchild origin are distinct checks.
src="$REPO_ROOT/verification/quint/po09_branch_isolation.qnt"
sed "s/^    parent' = parent,$/    parent' = advance(grandchild, 20),/" "$src" > "$WORK_DIR/po09_mutant_parent.qnt"
run_expected_violation "po09_mutant_parent" "po09_branch_isolation" "inv_parent_unmutated" "$WORK_DIR/po09_mutant_parent.qnt"

sed "s/^    saved' = saved,$/    saved' = advance(grandchild, 20),/" "$src" > "$WORK_DIR/po09_mutant_checkpoint.qnt"
run_expected_violation "po09_mutant_checkpoint" "po09_branch_isolation" "inv_checkpoint_monotonic" "$WORK_DIR/po09_mutant_checkpoint.qnt"

sed 's/grandchild.with("extra", grandchild.extra + 1)/grandchild.with("weather", grandchild.weather + 1)/' "$src" > "$WORK_DIR/po09_mutant_stream.qnt"
run_expected_violation "po09_mutant_stream" "po09_branch_isolation" "inv_paired" "$WORK_DIR/po09_mutant_stream.qnt"

sed "s/grandchild' = left,/grandchild' = right,/" "$src" > "$WORK_DIR/po09_mutant_origin.qnt"
run_expected_violation "po09_mutant_origin" "po09_branch_isolation" "inv_grandchild_origin" "$WORK_DIR/po09_mutant_origin.qnt"

# The model and the simulator must also agree on the reachable branch traces.
echo "== PO-09 Quint trace comparison with the Python world kernel =="
uv run --no-project --with numpy python3 -B -m verification.quint.po09_trace "${QUINT_CMD[@]}"
