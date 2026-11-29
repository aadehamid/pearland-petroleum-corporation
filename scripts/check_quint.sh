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
  QUINT_CMD=(quint)
else
  echo "FAIL: neither 'quint' nor 'npx' is available on PATH" >&2
  exit 1
fi

# Format: "path:invariant:min_steps" (ADR-0071 Condition 1.5: min_steps >= longest_sequence + 2 and >= 8)
SPECS=(
  "verification/quint/po01_tank_bounds.qnt:safety_all:8"
  "verification/quint/po03_idempotency.qnt:safety_all:8"
  "verification/quint/po08_noninterference.qnt:non_interference:8"
  "verification/quint/po09_branch_isolation.qnt:safety_all:8"
  "verification/quint/po10_policy_authorization.qnt:safety_all:8"
  "verification/quint/po14_sis_safety.qnt:safety_all:10"
  "verification/quint/po15_sparkplug_lifecycle.qnt:safety_all:10"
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
echo "== PO-14 registered Quint mutant counterexample checks (must FAIL Apalache) =="
# Mutant 1: 1oo3 voting replaces 2oo3 (must violate voter_single_channel_nuisance_immunity)
sed 's/bad_cnt == 0 and healthy_viol >= 2/bad_cnt == 0 and healthy_viol >= 1/' \
  "${REPO_ROOT}/verification/quint/po14_sis_safety.qnt" > "${WORK_DIR}/po14_mutant_1oo3.qnt"
if (cd "$WORK_DIR" && "${QUINT_CMD[@]}" verify --max-steps=4 --invariant=safety_all "${WORK_DIR}/po14_mutant_1oo3.qnt" >/dev/null 2>&1); then
  echo "FAIL: PO-14 1oo3 mutant unexpectedly passed Apalache verification!" >&2
  exit 1
fi
echo "  ok  PO-14 1oo3 mutant rejected by Apalache"

# Mutant 2: non-latching trip returns to NORMAL when cause clears (must violate latch_persists_without_authorized_reset)
sed 's/sis_state'\'' = if (trip) "TRIPPED_LATCHED" else sis_state/sis_state'\'' = if (trip) "TRIPPED_LATCHED" else "NORMAL"/' \
  "${REPO_ROOT}/verification/quint/po14_sis_safety.qnt" > "${WORK_DIR}/po14_mutant_nolatch.qnt"
if (cd "$WORK_DIR" && "${QUINT_CMD[@]}" verify --max-steps=4 --invariant=safety_all "${WORK_DIR}/po14_mutant_nolatch.qnt" >/dev/null 2>&1); then
  echo "FAIL: PO-14 non-latching mutant unexpectedly passed Apalache verification!" >&2
  exit 1
fi
echo "  ok  PO-14 non-latching mutant rejected by Apalache"
