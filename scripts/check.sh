#!/usr/bin/env bash
# Repository mechanical checks, in one place. CI and the pre-push hook both call
# this script so local and CI runs execute the same gates.
#
# Usage: scripts/check.sh
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"

# Git exports hook variables when running pre-push. Clear them so tests that call
# git init in temporary directories never modify this repository.
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR GIT_PREFIX

tree_state() {
  python3 scripts/tree-state.py
}

before="$(tree_state)"

export PYTHONDONTWRITEBYTECODE=1
PPC_CHECK_REPORT="$(python3 -m scripts.verify_tests start "$before")"
export PPC_CHECK_REPORT
# Preserve the first failure. A zero exit also requires a complete report for this tree.
finish_verification() {
  local code=$?
  trap - EXIT
  python3 scripts/verification_report.py finish "$PPC_CHECK_REPORT" "$code" || exit $?
  echo "Repository check completed. See the verification summary above for omissions."
}
trap finish_verification EXIT

echo "== architecture package =="
python3 docs/enterprise-architecture/check_package.py
(cd docs/enterprise-architecture && python3 -m unittest test_check_package)

echo
echo "== check guard and pre-push hook =="
(cd scripts && python3 -m unittest test_tree_state test_pre_push_hook)
python3 -m unittest tests/test_verification_reports.py
uv run --no-project --with pyyaml --with numpy --with scipy --with deltalake --with duckdb --with pyarrow \
  python3 -m unittest tests/test_j34_model_conformance.py
python3 -m unittest tests/test_j36_empirical_readiness.py
uv run --no-project --with jsonschema --with pyyaml python3 -m unittest tests/test_j36_empirical_readiness.py

echo
command -v relate >/dev/null 2>&1 || python3 scripts/verification_report.py omit "$PPC_CHECK_REPORT" relate "Relate is unavailable. ADR graph, physical graph and memory tests that require it skip."
echo "== ADR graph =="
(cd scripts && python3 -m unittest -q test_adr_graph)
python3 scripts/adr_graph.py check
python3 scripts/adr_graph.py summary

echo
echo "== physical-model consistency graph =="
uv run --no-project --with pyyaml python3 -m unittest -q scripts/test_physical_graph.py
uv run --no-project --with pyyaml python3 scripts/physical_graph.py check
uv run --no-project --with pyyaml python3 scripts/physical_graph.py summary

echo
echo "== project memory =="
(cd scripts && python3 -m unittest test_memory)

echo
echo "== WP-0 contracts, schemas, adapters, semantic, and infra =="
uv run --no-project --with jsonschema --with referencing --with pyyaml --with rdflib --with pyshacl \
  python3 -m unittest tests/test_wp0_contracts.py

echo
echo "== WP-1a public data ingest contracts =="
uv run --no-project --with jsonschema python3 -m unittest tests/test_public_ingest.py

echo
echo "== WP-4A backup op-budget, recovery-gap checker, and SQLite restore drill =="
python3 -m unittest -q tests/test_wp4a_backup_recovery.py

echo
echo "== WP-4B real-writer Crash Point 1 & 2 chaos, restore, and BackupManifest drill =="
uv run --no-project --with deltalake --with duckdb --with pyarrow --with pyyaml --with rdflib --with pyshacl \
  python3 -m unittest -q tests/test_wp4b_live_chaos_drill.py

if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
  (cd infra && docker compose --profile all config -q)
  echo "  ok  infra/docker-compose.yml parses"
else
  python3 scripts/verification_report.py omit "$PPC_CHECK_REPORT" compose-config "Docker Compose is unavailable. The YAML checks still run."
fi

echo
echo "== WP-1b design basis, CFG-0 topology, and OT tags =="
uv run --no-project --with pyyaml python3 -m unittest tests/test_wp1b_design_basis.py

echo
echo "== WP-3 Delta Lake KPI store, EPM bindings, Neo4j RDF projection, and INFO-001 reader-as-of =="
uv run --no-project --with deltalake --with duckdb --with pyarrow --with pyyaml --with rdflib --with pyshacl \
  python3 -m scripts.verify_tests delivery

echo
echo "== WP-1c/1d Refinery A world kernel, EQ-01..EQ-08, Z3/Hypothesis proof obligations =="
uv run --no-project --with pyyaml --with numpy --with z3-solver --with hypothesis \
  python3 -m scripts.verify_tests kernel
uv run --no-project --with pyyaml --with numpy \
  python3 -m unittest tests/test_j13_paired_transfers.py tests/test_j14_time_grid.py

echo
echo "== CrossHair symbolic contract checks (ADR-0090) =="
python3 -m unittest tests.test_crosshair_report
for module in check_contracts check_j09_timeline; do
  uv run --no-project --python 3.12 --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
    python -m crosshair check --report_all --per_condition_timeout=10 "verification.crosshair.$module" \
    | python3 -m verification.crosshair.report "$module"
done
crosshair_out="$(mktemp)"
for ch_mod in \
  verification.crosshair.check_j12_edi_adoption \
  verification.crosshair.check_j15_assay \
  verification.crosshair.check_j19_ot \
  verification.crosshair.check_j10_source_cells \
  verification.crosshair.check_j13_paired_transfers \
  verification.crosshair.check_j20_ice \
  verification.crosshair.check_j14_time_grid \
  verification.crosshair.check_j21_fcc_balance \
  verification.crosshair.check_j16_resource_limits \
  verification.crosshair.check_j23_crude_switch \
  verification.crosshair.check_j26_ledger \
  verification.crosshair.check_j22_phase_boundaries; do
  uv run --no-project --python 3.12 --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
    python -m crosshair check --per_condition_timeout=10 "$ch_mod" \
    >"$crosshair_out" 2>&1 || { cat "$crosshair_out" >&2; rm -f "$crosshair_out"; exit 1; }
  cat "$crosshair_out"
  if grep -q "contain no checkable functions" "$crosshair_out"; then
    echo "FAIL: CrossHair found no checkable functions in $ch_mod." >&2
    rm -f "$crosshair_out"
    exit 1
  fi
done
rm -f "$crosshair_out"
j34_ch_out="$(mktemp)"
j34_ch_err="$(mktemp)"
uv run --no-project --python 3.12 --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
  python -m crosshair check --report_all --per_condition_timeout=10 verification.crosshair.check_j34_model_links \
  >"$j34_ch_out" 2>"$j34_ch_err" || { cat "$j34_ch_out" >&2; cat "$j34_ch_err" >&2; rm -f "$j34_ch_out" "$j34_ch_err"; exit 1; }
cat "$j34_ch_out"
python3 - "$j34_ch_out" verification/crosshair/check_j34_model_links.py <<'PY' || { cat "$j34_ch_err" >&2; rm -f "$j34_ch_out" "$j34_ch_err"; exit 1; }
import ast
from pathlib import Path
import re
import sys

out_path, src_path = Path(sys.argv[1]), Path(sys.argv[2])
text = out_path.read_text(encoding="utf-8")
lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
tree = ast.parse(src_path.read_text(encoding="utf-8"))
expected_lines: set[int] = set()
for node in tree.body:
    if isinstance(node, ast.FunctionDef) and node.name.startswith("prop_"):
        doc = ast.get_docstring(node, clean=False)
        if not doc:
            raise SystemExit(f"FAIL: {node.name} is missing a docstring contract")
        post_offsets = [i for i, doc_line in enumerate(doc.splitlines()) if doc_line.strip().startswith("post:")]
        if not post_offsets:
            raise SystemExit(f"FAIL: {node.name} is missing a post: contract line")
        for offset in post_offsets:
            expected_lines.add(node.body[0].lineno + offset)
if not expected_lines:
    raise SystemExit("FAIL: No prop_* post: lines discovered")
pattern = re.compile(r"(?:.*[/\\])?check_j34_model_links\.py:(\d+): info: Confirmed over all paths\.")
seen: list[int] = []
for ln in lines:
    if "Not confirmed." in ln or "contain no checkable functions" in ln or ": warning:" in ln or ": error:" in ln:
        raise SystemExit(f"FAIL: unexpected CrossHair diagnostic: {ln}")
    m = pattern.fullmatch(ln)
    if not m:
        raise SystemExit(f"FAIL: unrecognized CrossHair output line: {ln}")
    seen.append(int(m.group(1)))
if len(seen) != len(set(seen)):
    raise SystemExit(f"FAIL: duplicate CrossHair line reports: {seen}")
if set(seen) != expected_lines:
    raise SystemExit(f"FAIL: CrossHair line mismatch: expected={sorted(expected_lines)} got={sorted(seen)}")
print(f"  ok  check_j34_model_links confirmed {len(seen)}/{len(expected_lines)} prop_* post: lines")
PY
rm -f "$j34_ch_out" "$j34_ch_err"
crosshair_j24_out="$(mktemp)"
uv run --no-project --python 3.12 --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
  python -m crosshair check --report_all --per_condition_timeout=30 verification.crosshair.check_j24_equipment_history \
  >"$crosshair_j24_out" || { cat "$crosshair_j24_out" >&2; rm -f "$crosshair_j24_out"; exit 1; }
cat "$crosshair_j24_out"
python3 - "$crosshair_j24_out" <<'PY' || { rm -f "$crosshair_j24_out"; exit 1; }
import ast, pathlib, re, sys

out = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
src = pathlib.Path("verification/crosshair/check_j24_equipment_history.py").read_text(encoding="utf-8")
expected = {}
for node in ast.parse(src).body:
    if isinstance(node, ast.FunctionDef) and node.name.startswith("prop_"):
        doc = node.body[0]
        contract = ast.get_docstring(node, clean=False)
        if not contract:
            raise SystemExit(f"FAIL: {node.name} has no contract docstring")
        lines = [n for n, ln in enumerate(contract.splitlines(), start=doc.lineno) if ln.lstrip().startswith("post:")]
        if not lines:
            raise SystemExit(f"FAIL: {node.name} has no post: line")
        for n in lines:
            expected[n] = node.name
if not expected:
    raise SystemExit("FAIL: No prop_ postconditions found in check_j24_equipment_history.py")
results = {}
for line in out.splitlines():
    if not line.strip():
        continue
    m = re.fullmatch(r"(?:.*[/\\])?check_j24_equipment_history\.py:(\d+): info: Confirmed over all paths\.", line)
    if not m:
        raise SystemExit(f"FAIL: Unexpected CrossHair output for check_j24_equipment_history: {line}")
    ln = int(m.group(1))
    if ln in results:
        raise SystemExit(f"FAIL: Duplicate CrossHair result for line {ln}")
    results[ln] = "CONFIRMED"
if results.keys() != expected.keys():
    raise SystemExit(f"FAIL: CrossHair result lines differ from AST post: lines: {sorted(results.keys() ^ expected.keys())}")
print(f"CrossHair J24: {len(results)}/{len(expected)} confirmed over all paths.")
PY
rm -f "$crosshair_j24_out"
j36_crosshair_out="$(mktemp)"
PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.12 --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
  python -m crosshair check --report_all --per_condition_timeout=10 verification.crosshair.check_j36_readiness \
  >"$j36_crosshair_out" || { cat "$j36_crosshair_out" >&2; rm -f "$j36_crosshair_out"; exit 1; }
cat "$j36_crosshair_out"
python3 - "$j36_crosshair_out" <<'PY' || { rm -f "$j36_crosshair_out"; exit 1; }
import ast
from pathlib import Path
import re
import sys

source = Path("verification/crosshair/check_j36_readiness.py").read_text(encoding="utf-8")
output = Path(sys.argv[1]).read_text(encoding="utf-8")
expected = {}
for node in ast.parse(source).body:
    if not isinstance(node, ast.FunctionDef) or not node.name.startswith("prop_"):
        continue
    doc = node.body[0]
    contract = ast.get_docstring(node, clean=False)
    if not contract:
        raise SystemExit(f"FAIL: {node.name} has no contract docstring.")
    locations = [
        n for n, line in enumerate(contract.splitlines(), start=doc.lineno)
        if line.lstrip().startswith("post:")
    ]
    if not locations:
        raise SystemExit(f"FAIL: {node.name} has no postcondition.")
    for n in locations:
        expected[n] = node.name
if not expected:
    raise SystemExit("FAIL: No J36 CrossHair postconditions found.")
results = {}
for line in output.splitlines():
    if not line.strip():
        continue
    m = re.fullmatch(
        r"(?:.*[/\\])?check_j36_readiness\.py:(\d+): info: (Confirmed over all paths\.)",
        line,
    )
    if not m or int(m[1]) in results:
        raise SystemExit(f"FAIL: Unexpected, warning, unconfirmed, or duplicate J36 CrossHair output: {line}")
    results[int(m[1])] = m[2]
if results.keys() != expected.keys():
    raise SystemExit(f"FAIL: J36 CrossHair result lines differ: {sorted(results.keys() ^ expected.keys())}")
print(f"CrossHair J36: {len(results)}/{len(expected)} confirmed over all paths.")
PY
rm -f "$j36_crosshair_out"
j17_ch_out="$(mktemp)"
j17_ch_err="$(mktemp)"
PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.12 --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
  python -m crosshair check --report_all --per_condition_timeout=10 verification.crosshair.check_j17_trace \
  >"$j17_ch_out" 2>"$j17_ch_err" || { cat "$j17_ch_out" >&2; cat "$j17_ch_err" >&2; rm -f "$j17_ch_out" "$j17_ch_err"; exit 1; }
cat "$j17_ch_out"
python3 - "$j17_ch_out" verification/crosshair/check_j17_trace.py "$j17_ch_err" <<'PY' || { cat "$j17_ch_err" >&2; rm -f "$j17_ch_out" "$j17_ch_err"; exit 1; }
import ast
from pathlib import Path
import re
import sys

out_path, src_path, err_path = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
output = out_path.read_text(encoding="utf-8")
source = src_path.read_text(encoding="utf-8")
err_text = err_path.read_text(encoding="utf-8")
if err_text.strip():
    print(err_text, end="" if err_text.endswith("\n") else "\n", file=sys.stderr)
    for err_line in err_text.splitlines():
        low = err_line.lower()
        if any(
            tok in low
            for tok in (": warning:", ": error:", "not confirmed.", "contain no checkable functions", "traceback", "exception")
        ):
            raise SystemExit(f"FAIL: J17 CrossHair stderr diagnostic: {err_line}")
expected: dict[int, str] = {}
for node in ast.parse(source).body:
    if not isinstance(node, ast.FunctionDef) or not node.name.startswith("prop_"):
        continue
    doc = node.body[0]
    contract = ast.get_docstring(node, clean=False)
    if not contract:
        raise SystemExit(f"FAIL: {node.name} has no contract docstring.")
    locations = [
        n for n, line in enumerate(contract.splitlines(), start=doc.lineno)
        if line.lstrip().startswith("post:")
    ]
    if not locations:
        raise SystemExit(f"FAIL: {node.name} has no postcondition.")
    for n in locations:
        expected[n] = node.name
if not expected:
    raise SystemExit("FAIL: No J17 CrossHair postconditions found.")
results: dict[int, str] = {}
pattern = re.compile(
    r"(?:.*[/\\])?check_j17_trace\.py:(\d+): info: (Confirmed over all paths\.|Not confirmed\.)"
)
for line in output.splitlines():
    if not line.strip():
        continue
    if "contain no checkable functions" in line or ": warning:" in line or ": error:" in line:
        raise SystemExit(f"FAIL: unexpected J17 CrossHair diagnostic: {line}")
    m = pattern.fullmatch(line)
    if not m or int(m[1]) in results:
        raise SystemExit(f"FAIL: Unexpected, unrecognized, or duplicate J17 CrossHair output: {line}")
    results[int(m[1])] = m[2]
if results.keys() != expected.keys():
    raise SystemExit(f"FAIL: J17 CrossHair result lines differ: {sorted(results.keys() ^ expected.keys())}")
unresolved = [expected[n] for n, status in sorted(results.items()) if status == "Not confirmed."]
if unresolved:
    raise SystemExit(f"FAIL: Not confirmed. J17 CrossHair properties: {unresolved}")
print(f"CrossHair J17: {len(results)}/{len(expected)} confirmed over all paths.")
PY
rm -f "$j17_ch_out" "$j17_ch_err"
j29_ch_out="$(mktemp)"
j29_ch_err="$(mktemp)"
PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.12 --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
  python -m crosshair check --report_all --per_condition_timeout=30 verification.crosshair.check_j29_delivery \
  >"$j29_ch_out" 2>"$j29_ch_err" || { cat "$j29_ch_out" >&2; cat "$j29_ch_err" >&2; rm -f "$j29_ch_out" "$j29_ch_err"; exit 1; }
cat "$j29_ch_out"
python3 - "$j29_ch_out" verification/crosshair/check_j29_delivery.py "$j29_ch_err" <<'PY' || { cat "$j29_ch_err" >&2; rm -f "$j29_ch_out" "$j29_ch_err"; exit 1; }
import ast
from pathlib import Path
import re
import sys

out_path, src_path, err_path = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
output = out_path.read_text(encoding="utf-8")
source = src_path.read_text(encoding="utf-8")
err_text = err_path.read_text(encoding="utf-8")
if err_text.strip():
    print(err_text, end="" if err_text.endswith("\n") else "\n", file=sys.stderr)
    for err_line in err_text.splitlines():
        low = err_line.lower()
        if any(
            tok in low
            for tok in (": warning:", ": error:", "not confirmed.", "contain no checkable functions", "traceback", "exception")
        ):
            raise SystemExit(f"FAIL: J29 CrossHair stderr diagnostic: {err_line}")
expected: dict[int, str] = {}
for node in ast.parse(source).body:
    if not isinstance(node, ast.FunctionDef) or not node.name.startswith("prop_"):
        continue
    doc = node.body[0]
    contract = ast.get_docstring(node, clean=False)
    if not contract:
        raise SystemExit(f"FAIL: {node.name} has no contract docstring.")
    locations = [
        n for n, line in enumerate(contract.splitlines(), start=doc.lineno)
        if line.lstrip().startswith("post:")
    ]
    if not locations:
        raise SystemExit(f"FAIL: {node.name} has no postcondition.")
    for n in locations:
        expected[n] = node.name
if not expected:
    raise SystemExit("FAIL: No J29 CrossHair postconditions found.")
results: dict[int, str] = {}
pattern = re.compile(
    r"(?:.*[/\\])?verification/crosshair/check_j29_delivery\.py:(\d+): info: (Confirmed over all paths\.|Not confirmed\.)"
)
for line in output.splitlines():
    if not line.strip():
        continue
    if "contain no checkable functions" in line or ": warning:" in line or ": error:" in line:
        raise SystemExit(f"FAIL: unexpected J29 CrossHair diagnostic: {line}")
    m = pattern.fullmatch(line)
    if not m or int(m[1]) in results:
        raise SystemExit(f"FAIL: Unexpected, unrecognized, or duplicate J29 CrossHair output: {line}")
    results[int(m[1])] = m[2]
if results.keys() != expected.keys():
    raise SystemExit(f"FAIL: J29 CrossHair result lines differ: {sorted(results.keys() ^ expected.keys())}")
unresolved = [expected[n] for n, status in sorted(results.items()) if status == "Not confirmed."]
if unresolved:
    raise SystemExit(f"FAIL: Not confirmed. J29 CrossHair properties: {unresolved}")
print(f"CrossHair J29: {len(results)}/{len(expected)} confirmed over all paths.")
PY
rm -f "$j29_ch_out" "$j29_ch_err"

echo
echo "== WP-3B policy gate (ADR-0056), signed RBAC auth, and offline recorded-response agent (PO-10) =="
uv run --no-project --with pyyaml python3 -m scripts.verify_tests policy

echo
echo "== WP-3B/WP-5B FastAPI workspace API, RBAC, policy gate, and Relate WASM endpoint =="
uv run --no-project --with argon2-cffi --with "psycopg[binary]" --with fastapi --with httpx --with python-multipart --with pyyaml --with jsonschema --with pyomo --with highspy --with numpy \
  python3 -m scripts.verify_tests workspace

echo
echo "== WP-2 source outbox, Sparkplug B OT/ICE, EDI CFG-0, and atomic inbox (PO-03) =="
uv run --no-project --with pyyaml --with deltalake --with duckdb --with pyarrow \
  python3 -m scripts.verify_tests inbox

echo
echo "== WP-5B Relate WASM server-filtered graph package =="
python3 -m unittest tests/test_wp5b_relate_wasm.py

if [ -f apps/web/package.json ] && [ -d apps/web/node_modules ] && command -v npm >/dev/null 2>&1; then
  echo
  echo "== WP-3B/WP-5B apps/web frontend (TypeScript, @relate/relate-wasm Vitest, Vite build) =="
  (cd apps/web && npm run typecheck && npm test && npm run build)
elif [ -f apps/web/package.json ]; then
  if [ "${CI:-}" = "true" ]; then
    echo "FAIL: apps/web/node_modules missing in CI; run 'npm ci --prefix apps/web' before scripts/check.sh" >&2
    exit 1
  fi
  python3 scripts/verification_report.py omit "$PPC_CHECK_REPORT" web-build "Install npm and run npm ci --prefix apps/web to enable frontend checks."
fi

echo
echo "== WP-3A reduced Pyomo+HiGHS Planning LP, UC-3 backcasting (PO-12b), and closed-loop WP-1 checks =="
uv run --no-project --with pyomo --with highspy --with numpy --with pyyaml --with z3-solver --with hypothesis \
  python3 -m scripts.verify_tests planning
uv run --no-project --with pyomo --with highspy --with numpy --with pyyaml --with scipy \
  python3 -m unittest tests/test_j16_resource_constraints.py
uv run --no-project --with pyomo --with highspy --with numpy --with pyyaml \
  python3 -m unittest tests/test_j26_june_ledger.py
uv run --no-project --python 3.12 --with pyomo --with highspy --with numpy --with pyyaml --with scipy \
  --with deltalake --with duckdb --with pyarrow --with jsonschema --with fastapi --with httpx \
  --with python-multipart --with argon2-cffi --with z3-solver==5.5.0.0 --with hypothesis \
  python3 -m unittest tests/test_j17_scenario_a_trace.py
uv run --no-project --python 3.12 --with deltalake --with duckdb --with hypothesis --with pyarrow --with z3-solver==5.5.0.0 \
  python3 -m scripts.verify_tests j29

echo
echo "== WP-6 Scenario B vertical slice (S2-* crude-quality rejection & delayed restatement) =="
uv run --no-project --with deltalake --with duckdb --with pyarrow --with pyyaml \
  python3 -m unittest tests/test_wp6_scenario_b.py tests/test_j09_lot44_timeline.py

echo
echo "== WP-8A DuckDB-vs-Databricks KPI parity and WP-8B Certified WorldExportBundle v1 =="
uv run --no-project --with dagster --with duckdb --with pyarrow --with jsonschema python3 -m unittest tests/test_wp8_parity_and_bundle.py

echo
echo "== WP-8B Slice 1 WorldExportBundle v1, sister-repo smoke evidence, and R5 RunEvidence =="
uv run --no-project --with deltalake --with duckdb --with pyarrow --with pyomo --with highspy --with numpy --with pyyaml --with jsonschema \
  python3 -m unittest tests/test_wp8b_r5_qualification.py

echo
echo "== Phase 2 WP-8B two-bucket R2 certification, pinned-commit smoke, and live-stack R5 RunEvidence =="
uv run --no-project --with deltalake --with duckdb --with pyarrow --with pyomo --with highspy --with numpy --with pyyaml --with jsonschema --with argon2-cffi \
  --with fastapi --with httpx --with python-multipart \
  python3 -m unittest tests/test_wp8b_phase2_certification.py tests/test_scenario_a_audit.py tests/test_scenario_a_dossier.py

echo
echo "== Owner R4 (WP-4B) and R5 (Slice 1) QUALIFIED_PROVISIONAL closure attestation (ADR-0069) =="
python3 -m unittest tests/test_r4_r5_owner_closure.py

echo
echo "== ADR-0068 Conditions 11 & 12: 43k value-based leak detection, salted hidden seeds, Delta per-cutoff delivery =="
uv run --no-project --with deltalake --with numpy --with pyarrow --with pyyaml --with jsonschema \
  python3 -m unittest tests/test_world_export_bundle_v2.py

echo
echo "== WM-1a v2 observable OT tag contract and hidden realism-prior boundary (ADR-0070, ADR-0071) =="
uv run --no-project --with pyyaml --with jsonschema --with pyarrow \
  python3 -m unittest tests/test_wm1a_v2_tag_contract.py

echo
echo "== WM-1b L3-L4 realism skin, valve stiction, velocity PID, E1/E5, and PO-13/A7 invariants =="
uv run --no-project --with pyyaml --with jsonschema --with numpy --with hypothesis --with pyarrow \
  python3 -m scripts.verify_tests sensors

echo
echo "== WM-1c SDT historian (C4), ISA-18.2 alarms (E2-E4), ASTM LIMS (E6), Sparkplug B & OPC UA (PO-15) =="
uv run --no-project --with pyyaml --with jsonschema --with numpy --with hypothesis --with pyarrow --with asyncua==2.2.0 \
  python3 -m scripts.verify_tests alarms

echo
echo "== WM-1d isolated IEC 61511 SIS (PO-14 Z3/Quint) and 30-day x 5-seed WM-1 Level E validation =="
uv run --no-project --with z3-solver --with pyyaml --with jsonschema --with numpy --with pyarrow \
  python3 -m scripts.verify_tests wm1

echo
echo "== WM-2 dynamic CasADi+IDAS FCC DAE (PO-16..PO-18, Levels A-D, MIT CEP-FCC-Benchmark, E7 R2 pack) =="
uv run --no-project --with casadi --with scipy --with scikit-learn --with pyarrow --with pyyaml --with jsonschema --with numpy \
  python3 -m scripts.verify_tests wm2
uv run --no-project --with casadi --with scipy --with scikit-learn --with pyarrow --with pyyaml --with jsonschema --with numpy \
  python3 -m unittest tests/test_j21_fcc_coke_balance.py

echo
echo "== WM-3 formal-verification prep, primary Equinor assays, plantwide aging, PR thermo (C8), PO-19, hold-out SGC switch (C7) =="
uv run --no-project --with pyyaml --with openpyxl --with thermo --with chemicals --with scipy --with numpy \
  python3 -m scripts.verify_tests wm3
uv run --no-project --with openpyxl --with thermo --with chemicals --with scipy --with numpy \
  python3 -m unittest tests/test_j23_crude_switch_mixture.py
python3 -m unittest tests/test_j24_equipment_history.py
uv run --no-project --with openpyxl --with thermo --with chemicals --with scipy --with numpy \
  python3 -m unittest tests/test_j22_phase_boundaries.py

echo
echo "== WP-5 Scenario A vertical slice (SCN-A-T125 & SCN-A-H2CONT end-to-end) =="
uv run --no-project --with deltalake --with duckdb --with pyarrow --with pyomo --with highspy --with numpy --with pyyaml \
  python3 -m unittest tests/test_wp5_scenario_a.py

echo
echo "== Live-stack Scenario A & B, DEV-R5-06 adverse/shift & live Compose suites, and persistent WP-5 Delta evidence =="
uv run --no-project --with deltalake --with duckdb --with pyarrow --with pyomo --with highspy --with numpy --with pyyaml --with argon2-cffi \
  python3 -m unittest tests/test_live_slice1_r5.py tests/test_dev_r5_06_live_compose.py

echo
echo "== WP-7B Hurricane Harvey OBSERVED vintage (NOAA/NHC/NCEI + EIA PADD 3) and SCN-C manifest/oracle =="
uv run --no-project --with xlrd --with jsonschema --with pyyaml \
  python3 -m unittest tests/test_harvey_vintage_and_scn_c_oracle.py

echo
echo "== WP-7B Scenario C vertical slice (PyMC, UC-4 mode swing, workspace API, Condition 12 Delta) =="
uv run --no-project --with pymc --with numpy --with pyyaml --with pyomo --with highspy --with deltalake --with pyarrow --with scipy --with jsonschema --with fastapi --with httpx --with python-multipart --with argon2-cffi \
  python3 -m unittest tests/test_wp7b_scenario_c.py

echo
echo "== WP-7B Blind ECE Agent Evaluation (PPC-016) and ADR-0068 Condition 11 closure =="
uv run --no-project --with numpy --with pyyaml --with deltalake --with pyarrow --with jsonschema --with pyomo --with highspy \
  python3 -m unittest tests/test_wp7b_blind_ece_eval.py

echo
echo "== WP-7C Opt-in Local Compose Profiles (Grafana, Superset UC-4 DuckDB, ClickHouse Langfuse v3 & OTLP Redaction) =="
uv run --no-project --with duckdb --with pyarrow --with pyyaml --with numpy --with jsonschema --with pyomo --with highspy --with deltalake \
  python3 -m scripts.verify_tests compose

echo
echo "== WP-7C Opt-in Local Enterprise App Profiles (OpenMetadata, Twenty CRM, ERPNext; ADR-0080) =="
uv run --no-project --with pyyaml \
  python3 -m scripts.verify_tests enterprise

echo
echo "== WP-7A Machine-Readable Approved Upstream Contract Validation (EDI, ECE, ICE; EPM provisional) =="
uv run --no-project --with jsonschema --with referencing --with rfc3339-validator --with pyyaml --with pyarrow --with numpy --with pyomo --with highspy --with duckdb --with deltalake \
  python3 -m unittest tests/test_wp7a_v1_contract_validation.py tests/test_j20_ice_exchange.py

echo
echo "== WP-7A Live Sibling Runtime Interoperability (ICE + Mosquitto, ECE CLI, EDI M2; EPM untouched) =="
uv run --no-project --with pydantic --with paho-mqtt --with neo4j --with markdown-it-py --with jsonschema --with referencing --with rfc3339-validator --with pyyaml --with pyarrow --with deltalake --with numpy --with pyomo --with highspy --with duckdb \
  python3 -m scripts.verify_tests siblings

echo
echo "== PR-7.5 Fail-Closed R6 Qualification Harness, PO-01..PO-12b Audit, and WM-3 Blind Turing Pack =="
uv run --no-project --with duckdb --with pyarrow --with pyyaml --with numpy --with jsonschema --with pyomo --with highspy --with deltalake --with casadi --with scipy --with scikit-learn --with thermo --with chemicals --with openpyxl \
  python3 -m scripts.verify_tests audit

echo
echo "== ADR-0079 Unit 5A Turnaround Digital Twin interface contract =="
uv run --no-project --with pyyaml --with pyomo --with highspy --with numpy --with scipy \
  python3 -m unittest tests/test_unit5a_turnaround_twin_interface.py

echo
echo "== ADR-0081 Step 2 Unit 5A plant bundle (pydexpi==2.1.0) and EDI structured-dexpi-v1.0.0 proof =="
uv run --no-project --with pydexpi==2.1.0 --with pyyaml --with jsonschema --with referencing --with rfc3339-validator --with pydantic --with neo4j --with markdown-it-py --with pyarrow --with numpy --with pyomo --with highspy --with duckdb --with deltalake \
  python3 -m scripts.verify_tests unit5a-plant

echo
echo "== ADR-0081 Step 3 Unit 5A ot/, context/, bundle_manifest, ICE v1.2.0, and ECE v1.0.0 proofs =="
uv run --no-project --with pydexpi==2.1.0 --with boto3 --with pypdf --with pyyaml --with jsonschema --with referencing --with rfc3339-validator --with pydantic --with pyarrow --with numpy --with pyomo --with highspy --with duckdb --with deltalake \
  python3 -m scripts.verify_tests unit5a-context

echo
echo "== ADR-0081 Step 4 Unit 5A additive observable R2 publication receipt and live read-back =="
uv run --no-project --with pydexpi==2.1.0 --with boto3 --with pypdf --with pyyaml --with jsonschema --with referencing --with rfc3339-validator --with pydantic --with pyarrow --with numpy --with pyomo --with highspy --with duckdb --with deltalake \
  python3 -m scripts.verify_tests unit5a-r2

echo
echo "== ADR-0083 Unit 5A unit5a-v2/ domain bundle and INFO-001 observable query guard =="
uv run --no-project --with pyyaml --with numpy --with scipy --with jsonschema --with pyarrow --with duckdb --with deltalake \
  python3 -m unittest tests/test_unit5a_v2_domain_bundle.py tests/test_unit5a_review.py tests/test_unit5a_access.py tests/test_unit5a_network.py

echo "== ADR-0088 Unit 5A staffing, replay and independent objective bounds =="
uv run --no-project --python 3.12 --with 'ortools==9.15.6755' --with z3-solver \
  --with pyyaml --with numpy --with scipy --with jsonschema --with pyarrow \
  --with duckdb --with deltalake python3 -m scripts.verify_tests unit5a-schedule

echo
echo "== Unit 5A bay, isolated rendering and repeatability checks =="
uv run --no-project --python 3.12 --with pyyaml --with jsonschema --with numpy --with scipy --with build123d==0.14.0 \
  python -m unittest tests/test_unit5a_bay.py

echo
echo "== PPC-018 12-Month Native Unstructured Evidence Corpus (World-Model Alignment, Native Formats & ECE v1.0.0) =="
uv run --no-project --with pyyaml --with numpy --with scipy --with pyomo --with highspy --with openpyxl --with python-docx --with python-pptx --with reportlab --with pypdf --with plotly --with jsonschema --with referencing --with rfc3339-validator --with deltalake --with pyarrow --with duckdb \
  python3 -m unittest tests/test_ppc018_unstructured_corpus.py tests/test_j10_source_cell_validator.py

echo
echo "== PPC-018 Live Upstream ECE Corpus Replay (384 R2 Native Docs, 27 Cutoffs, 4 Negative Controls) =="
uv run --no-project --with pyyaml --with numpy --with scipy --with pyomo --with highspy --with openpyxl --with python-docx --with python-pptx --with reportlab --with pypdf --with plotly --with jsonschema --with referencing --with rfc3339-validator --with deltalake --with pyarrow --with duckdb \
  python3 -m scripts.verify_tests ece

echo
echo "== PPC-018 Web Evidence & Reports Tab (Z3 SMT Proofs, Hypothesis Properties, FastAPI Cutoff/RBAC) =="
uv run --no-project --with fastapi --with httpx --with argon2-cffi --with python-multipart --with pyyaml --with jsonschema --with pyomo --with highspy --with numpy --with scipy --with z3-solver --with hypothesis \
  python3 -m scripts.verify_tests evidence

echo
echo "== Living build log (PPC-LOG-001), World Model Compendium (PPC-REVIEW-008), and Newcomer Deck (PPC-DECK-001) sync =="
python3 scripts/build_world_model_compendium.py --check
python3 scripts/build_program_build_log.py --check
python3 -m unittest tests/test_living_docs_sync.py
uv run --no-project --with python-pptx python3 scripts/build_newcomer_deck.py --check
uv run --no-project --with python-pptx python3 -m unittest tests/test_newcomer_deck.py

echo
echo "== shell syntax =="
while IFS= read -r script; do
  bash -n "$script"
  echo "  ok  $script"
done < <(git ls-files 'scripts/*.sh' 'scripts/hooks/*')

if [ "$(git config --get core.bare || true)" = "true" ]; then
  echo >&2
  echo "FAIL: core.bare is true after the checks: a test re-initialised this repository." >&2
  exit 1
fi

after="$(tree_state)"
if [ "$before" != "$after" ]; then
  echo >&2
  echo "FAIL: the checks changed the working tree." >&2
  git status --short >&2
  exit 1
fi
