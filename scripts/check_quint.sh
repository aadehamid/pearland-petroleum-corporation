#!/usr/bin/env bash
# Deterministic Quint formal verification runner (ADR-0050, ADR-0064).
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

SPECS=(
  "verification/quint/po01_tank_bounds.qnt:safety_all"
  "verification/quint/po03_idempotency.qnt:safety_all"
  "verification/quint/po08_noninterference.qnt:non_interference"
  "verification/quint/po09_branch_isolation.qnt:safety_all"
  "verification/quint/po10_policy_authorization.qnt:safety_all"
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

echo "== Quint formal verification (Apalache bounded model check, max-steps=${MAX_STEPS}) =="
for pair in "${SPECS[@]}"; do
  spec="${pair%%:*}"
  inv="${pair##*:}"
  abs_spec="${REPO_ROOT}/${spec}"
  echo "  typecheck  ${spec}"
  (cd "$WORK_DIR" && "${QUINT_CMD[@]}" typecheck "${abs_spec}")
  echo "  verify     ${spec} (${inv})"
  (cd "$WORK_DIR" && "${QUINT_CMD[@]}" verify --max-steps="${MAX_STEPS}" --invariant="${inv}" "${abs_spec}")
done

echo "All ${#SPECS[@]} Quint specifications passed typecheck and Apalache verification."
