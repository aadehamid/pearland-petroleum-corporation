"""Local evidence for one invocation of a PPC gate. Requires only Python and Git."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "ppc-verification/1"
DREAL_ARCHIVE = "po18_dreal4_verification_evidence.json"
# A check that did not reach a conclusion supports no claim (ADR-0098). These three results
# stay distinct in the report, and each one keeps the gate from passing.
INCONCLUSIVE, TIMEOUT, UNSUPPORTED = "INCONCLUSIVE", "TIMEOUT", "UNSUPPORTED"
BLOCKING = frozenset({INCONCLUSIVE, TIMEOUT, UNSUPPORTED})
# Exit status of a helper script whose own tool reached its time limit. The caller records TIMEOUT.
TIMEOUT_EXIT = 124
# Only these cases can satisfy a requirement with an archived or omitted run.
ARCHIVES = {
    "tests.test_po18_dreal4.TestPO18DReal4Verification.test_committed_po18_dreal4_evidence_digest_and_formula_pins":
        ("po18-archive", DREAL_ARCHIVE),
    "tests.test_pr75_hardening_r6_po_wm3_turing.TestPR75R6POAuditAndWM3Turing.test_po01_po12b_audit_verified_and_owner_signed_off_adr0078":
        ("po-audit-archive", "po01_po12b_verification_audit.json"),
    "tests.test_ppc018_ece_live_replay.TestPpc018EceLiveReplay.test_committed_replay_evidence_hermetic_verification_passes":
        ("ece-archive", "ppc018_ece_live_replay_evidence.json"),
    "tests.test_wp7a_sibling_runtime_interop.TestWp7aSiblingRuntimeInterop.test_committed_evidence_hermetic_verification_passes":
        ("sibling-archive", "wp7a_sibling_runtime_interop_evidence.json"),
    "tests.test_unit5a_plant_bundle.TestUnit5APlantBundleAndEDIProof.test_committed_edi_proof_evidence_integrity":
        ("unit5a-edi-archive", "unit5a_plant_edi_proof_evidence.json"),
    "tests.test_unit5a_ot_context_bundle.TestUnit5AOtContextBundleAndProofs.test_committed_step3_evidence_integrity_crosswalk_and_tamper_rejection":
        ("unit5a-context-archive", "unit5a_bundle_ice_ece_proof_evidence.json"),
    "tests.test_unit5a_r2_publish.TestUnit5AR2PublishReceipt.test_committed_receipt_integrity_and_step3_parity":
        ("unit5a-r2-archive", "unit5a_r2_upload_receipt.json"),
}
OPTIONAL = {
    "tests.test_po18_dreal4.TestPO18DReal4Verification.test_live_dreal4_container_execution_when_available": "dreal",
    "tests.test_ppc018_ece_live_replay.TestPpc018EceLiveReplay.test_optional_live_r2_and_ece_replay": "ece-live",
    "tests.test_wp7a_sibling_runtime_interop.TestWp7aSiblingRuntimeInterop.test_live_sibling_runtimes_when_local_repos_present":
        "sibling-live",
    "tests.test_unit5a_plant_bundle.TestUnit5APlantBundleAndEDIProof.test_live_edi_execution_when_sibling_available":
        "unit5a-edi-live",
    "tests.test_unit5a_ot_context_bundle.TestUnit5AOtContextBundleAndProofs.test_live_full_bundle_ice_and_ece_when_siblings_and_r2_available":
        "unit5a-context-live",
    "tests.test_unit5a_r2_publish.TestUnit5AR2PublishReceipt.test_live_r2_readback_and_hidden_403_when_standard_env_present":
        "unit5a-r2-live",
    "tests.test_wp7c_compose_profiles.TestWP7CComposeProfiles.test_docker_compose_renders_overlay_profiles_without_polluting_default_all":
        "compose-overlay",
    "tests.test_wp7c_enterprise_profiles.TestWP7CEnterpriseProfiles.test_docker_compose_renders_all_three_files_without_cross_profile_leakage":
        "compose-enterprise",
    "tests.test_j29_customer_delivery.TestJ29CanonicalAndOracleParity.test_external_oracle_replay_parity_unchanged":
        "j29-oracle-live",
}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def input_hashes(paths) -> dict[str, str]:
    return {str(p): sha256((ROOT / p).read_bytes()) for p in sorted(paths)}


def git(*args) -> str:
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def tree_digest() -> str:
    # Include the index, modes and uncommitted files, as in check.sh.
    return subprocess.check_output([sys.executable, "scripts/tree-state.py"], cwd=ROOT, text=True).strip()


def save(path: Path, data: dict) -> None:
    """The gate writes serially. Readers can see an incomplete run, never a partial JSON object."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def start(gate: str, expected: list[str], *, tree: str | None = None) -> Path:
    parent = ROOT / git("rev-parse", "--git-path", "ppc-verification")
    parent.mkdir(parents=True, exist_ok=True)
    path = Path(tempfile.mkdtemp(dir=parent, prefix=gate + "-")) / "run.json"
    context = "ci" if os.environ.get("GITHUB_ACTIONS") == "true" else os.environ.get("PPC_CHECK_CONTEXT", "local")
    save(path, {
        "schema": SCHEMA, "gate": gate, "context": context,
        "revision": git("rev-parse", "HEAD"), "dirty": bool(git("status", "--porcelain")),
        "tree_sha256": tree or tree_digest(), "command": ["scripts/check.sh" if gate == "checks" else "scripts/check_quint.sh"],
        "started_utc": datetime.now(timezone.utc).isoformat(), "started_ns": time.monotonic_ns(),
        "status": "incomplete", "expected": expected, "results": {}, "omissions": {},
    })
    return path


def complete_dreal(version: str | None, details: dict) -> bool:
    """Match both probes and all five solver calls to the signed PO-18 inputs."""
    pin = json.loads((ROOT / "fixtures/golden" / DREAL_ARCHIVE).read_bytes())
    image = pin["solver_image_digest"]
    delta = pin["precision_delta"]
    probes = details.get("version_checks", [])
    calls = details.get("invocations", [])
    docker = ["docker", "run", "--pull=never", "--rm", "--platform", "linux/amd64"]
    inspect = ["docker", "image", "inspect", pin["solver_image"], "--format",
               "{{range .RepoDigests}}{{println .}}{{end}}"]
    if (not isinstance(probes, list) or not isinstance(calls, list)
            or len(probes) != 2 or any(not isinstance(p, dict) or p.get("exit_code") != 0 for p in probes)
            or probes[0].get("command") != inspect
            or probes[0].get("required_image") != image or probes[0].get("matched") is not True
            or probes[1].get("command") != [*docker, image, "dreal", "--version"]
            or probes[1].get("version") != version or version != pin["solver_version"]
            or details.get("image") != image or details.get("delta") != delta):
        return False
    queries = pin["checks"]
    if (details.get("queries") != queries or len(calls) != 5
            or any(not isinstance(call, dict) or not isinstance(call.get("query"), str) for call in calls)
            or {call["query"] for call in calls} != queries.keys()):
        return False
    for call in calls:
        name = call["query"]
        result = details["queries"][name]
        command = call.get("command", [])
        if (result["passed"] is not True or result["exit_code"] != 0
                or result["smt2_sha256"] != call.get("smt2_sha256")
                or not isinstance(command, list) or len(command) <= len(docker) + 1):
            return False
        mount = command[len(docker) + 1]
        if not isinstance(mount, str) or not mount.endswith(":/work:ro"):
            return False
        if command != [*docker, "-v", mount, image, "dreal", "--precision", f"{delta:g}", f"/work/{name}.smt2"]:
            return False
    return True


_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
_J29_ORACLE_MOD = "evaluations/j29_customer_delivery.py"


def complete_j29_oracle(details: dict, inputs: dict[str, str]) -> bool:
    oracle_sha = details.get("oracle_sha256")
    oracle_path = details.get("oracle_path")
    oracle_rev = details.get("oracle_git_revision")
    oracle_dirty = details.get("oracle_git_dirty")
    digests = details.get("input_digests")
    git_state_ok = (
        (oracle_rev is None and oracle_dirty is None)
        or (
            isinstance(oracle_rev, str)
            and bool(_HEX40_RE.fullmatch(oracle_rev))
            and isinstance(oracle_dirty, bool)
        )
    )
    return (
        isinstance(oracle_sha, str) and bool(_HEX64_RE.fullmatch(oracle_sha))
        and isinstance(oracle_path, str) and bool(oracle_path.strip())
        and git_state_ok
        and isinstance(digests, dict) and bool(digests)
        and "full_source_sha256" in digests
        and "j29_module_sha256" in digests
        and _J29_ORACLE_MOD in inputs
        and inputs[_J29_ORACLE_MOD] == digests["j29_module_sha256"]
        and all(
            isinstance(k, str) and isinstance(v, str) and bool(_HEX64_RE.fullmatch(v))
            for k, v in digests.items()
        )
    )


def _oracle_git_state(oracle_file: Path) -> tuple[str | None, bool | None]:
    try:
        top = subprocess.check_output(
            ["git", "-C", str(oracle_file.resolve().parent), "rev-parse", "--show-toplevel"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        rev = subprocess.check_output(
            ["git", "-C", top, "rev-parse", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        dirty = bool(
            subprocess.check_output(
                ["git", "-C", top, "status", "--porcelain"],
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
        )
        return rev, dirty
    except (OSError, subprocess.SubprocessError):
        return None, None


def record(path: Path, key: str, *, status: str, tool: str, version: str | None,
           command: list[str], inputs: dict[str, str], started_ns: int, reason: str = "", **details) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    if key not in data["expected"] or key in data["results"] or data["status"] != "incomplete":
        raise ValueError(f"Unexpected or duplicate result for {key}")
    if (data["gate"] == "checks" and key == "dreal" and status == "passed"
            and (tool != "dReal" or not complete_dreal(version, details))):
        status, reason = "failed", "Live dReal evidence is incomplete"
    if (key == "j29-oracle-live" and status == "passed"
            and not complete_j29_oracle(details, inputs)):
        status, reason = "failed", "Live J29 oracle evidence is incomplete"
    if status in {"passed", "counterexample", "cached"} and not (tool and version and command and inputs):
        raise ValueError(f"Missing execution evidence for {key}")
    if status in BLOCKING and not (isinstance(reason, str) and reason.strip()):
        raise ValueError(f"{status} needs a reason for {key}")
    data["results"][key] = {
        "status": status, "tool": tool, "version": version, "command": command,
        "input_sha256": inputs, "duration_ms": (time.monotonic_ns() - started_ns) // 1_000_000,
        "reason": reason, **details,
    }
    save(path, data)


def omit(path: Path, key: str, reason: str) -> None:
    """Keep the existing optional setup checks visible, outside the proof suites."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if (data["gate"] != "checks" or data["status"] != "incomplete" or not reason
            or key not in {"relate", "compose-config", "web-build"} or key in data["omissions"]):
        raise ValueError(f"Invalid optional check {key}")
    data["omissions"][key] = reason
    save(path, data)
    print(f"  skip  {key} · {reason}")


def stale(data: dict) -> bool:
    if data["status"] == "stale" or any(row["status"] == "stale" for row in data["results"].values()):
        return True
    if data["revision"] != git("rev-parse", "HEAD") or data["tree_sha256"] != tree_digest():
        return True
    rows = data["results"].values()
    try:
        current = input_hashes({name for row in rows for name in row["input_sha256"]})
        for key, row in data["results"].items():
            status = row.get("status")
            if status not in {"passed", "cached"}:
                continue
            # A saved row that never passed has no completeness to recheck. That includes the three
            # unfinished results, which the gate rule reports on their own.
            if status == "cached" and row.get("recorded_status") in {"unavailable", "skipped", "failed",
                                                                     "counterexample", *BLOCKING}:
                continue
            if (data.get("gate") == "checks" and key == "dreal"
                    and (row.get("tool") != "dReal" or not complete_dreal(row.get("version"), row))):
                return True
            if key == "j29-oracle-live" or "oracle_path" in row or "oracle_sha256" in row:
                if not complete_j29_oracle(row, row.get("input_sha256", {})):
                    return True
                opath = row.get("oracle_path")
                osha = row.get("oracle_sha256")
                if not (isinstance(opath, str) and opath.strip() and isinstance(osha, str) and _HEX64_RE.fullmatch(osha)):
                    return True
                oracle_file = Path(opath)
                if not oracle_file.is_file() or sha256(oracle_file.read_bytes()) != osha:
                    return True
                orev = row.get("oracle_git_revision")
                odirty = row.get("oracle_git_dirty")
                if orev is None and odirty is None:
                    continue
                if not (isinstance(orev, str) and _HEX40_RE.fullmatch(orev) and isinstance(odirty, bool)):
                    return True
                cur_rev, cur_dirty = _oracle_git_state(oracle_file)
                if cur_rev != orev or cur_dirty != odirty:
                    return True
    except OSError:
        return True
    return any(current[name] != digest for row in rows for name, digest in row["input_sha256"].items())


def summary(data: dict) -> str:
    lines = [f"### PPC {data['gate']} · {data['context']} · {data['status']}",
             "", f"Revision \x60{data['revision']}\x60" + (" (working tree changed)" if data["dirty"] else ""),
             "", "| Check | Result | Tool and version | Depth | Time (ms) | Detail |",
             "|---|---|---|---:|---:|---|"]
    if "recorded_status" in data:
        lines.insert(3, f"Original gate result was **{data['recorded_status']}**. This view ran no checks.")
    elif data["status"] == "stale":
        lines.insert(3, "Inputs changed during the run. Rerun the gate on a stable checkout.")
    for key in data["expected"]:
        row = data["results"].get(key, {})
        detail = row.get("reason", "").replace("|", "/").replace("\n", " ")
        tool = row.get("tool", "")
        version = row.get("version") or ""
        tool = version if version.startswith(tool + " ") else f"{tool} {version}".strip()
        if "apalache" in row:
            tool += f" / Apalache {row['apalache']}"
        if row.get("packages"):
            tool += " / " + ", ".join(f"{k} {v}" for k, v in row["packages"].items())
        if not row:
            detail = "No result received"
        if "recorded_status" in row:
            detail = f"Recorded {row['recorded_status']}. {detail}"
        lines.append(f"| {key} | {row.get('status', 'not run')} | {tool} | "
                     f"{row.get('depth', '')} | {row.get('duration_ms', '')} | {detail} |")
    if data.get("blocked_claims"):
        lines.extend(["", "Claims left open. A check that did not reach a conclusion supports no claim.", ""])
        lines.extend(f"- {key} · {status}" for key, status in data["blocked_claims"].items())
    if data.get("omissions"):
        lines.extend(["", "Other omitted checks", ""])
        lines.extend(f"- {key} · {reason}" for key, reason in data["omissions"].items())
    return "\n".join(lines) + "\n"


def mark_saved(data: dict, status: str) -> dict:
    data["status"] = status
    for row in data["results"].values():
        row.setdefault("recorded_status", row["status"])
        row["status"] = status
    return data


def accepted(gate: str, key: str, row: dict) -> bool:
    status = row["status"]
    if status in BLOCKING:
        return False
    if gate == "checks":
        for name, archive in ARCHIVES.values():
            if key == name:
                return status == "cached" and f"fixtures/golden/{archive}" in row["input_sha256"]
        if status in {"skipped", "unavailable"}:
            return key in OPTIONAL.values() and bool(row.get("reason"))
    if gate == "quint" and "_mutant_" in key:
        return status == "counterexample"
    return status == "passed"


def gate_outcome(rejected: int, blocked: int, missing: int, exit_code: int,
                 is_stale: bool, omitted: bool) -> str:
    """Decide the gate result from counts alone, so the rule can be checked on every input.

    ``rejected`` counts rows with a failure, ``blocked`` counts INCONCLUSIVE, TIMEOUT and
    UNSUPPORTED rows, and ``missing`` counts expected rows with no result. A blocked row never
    yields a pass. It yields INCONCLUSIVE when no failure was observed.
    """
    if is_stale:
        return "stale"
    if rejected:
        return "failed"
    if blocked:
        return INCONCLUSIVE
    if exit_code or missing:
        return "failed"
    return "passed with omissions" if omitted else "passed"


def finish(path: Path, exit_code: int) -> int:
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = data["results"]
    if data["status"] != "incomplete":
        raise ValueError("This run is already closed")
    missing = set(data["expected"]) - rows.keys()
    blocked = {key: row["status"] for key, row in sorted(rows.items()) if row["status"] in BLOCKING}
    rejected = sum(key not in blocked and not accepted(data["gate"], key, row) for key, row in rows.items())
    omitted = bool(data["omissions"]) or any(r["status"] in {"skipped", "unavailable"} for r in rows.values())
    status = gate_outcome(rejected, len(blocked), len(missing), exit_code, stale(data), omitted)
    if status == "stale":
        mark_saved(data, status)
    result = exit_code or int(status in {"stale", "failed", INCONCLUSIVE})
    data.update(status=status, process_exit=exit_code, gate_exit=result, not_run=sorted(missing),
                blocked_claims=blocked,
                duration_ms=(time.monotonic_ns() - data["started_ns"]) // 1_000_000)
    save(path, data)
    report = summary(data)
    print(report, end="")
    print(f"Verification evidence saved in {path}")
    if os.environ.get("GITHUB_ACTIONS") == "true":
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as out:
            out.write(report)
        shutil.copyfile(path, Path(os.environ["RUNNER_TEMP"]) / f"ppc-{data['gate']}.json")
    return result


def read_saved(path: Path) -> dict:
    """Reading an earlier result cannot turn it into a fresh execution."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema") != SCHEMA:
        raise ValueError("Unknown report format")
    data["recorded_status"] = data["status"]
    return mark_saved(data, "stale" if stale(data) else "cached")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "show":
        print(summary(read_saved(Path(sys.argv[2]))), end="")
    elif len(sys.argv) == 3 and sys.argv[1] == "json":
        print(json.dumps(read_saved(Path(sys.argv[2])), indent=2))
    elif len(sys.argv) == 5 and sys.argv[1] == "omit":
        omit(Path(sys.argv[2]), sys.argv[3], sys.argv[4])
    elif len(sys.argv) == 4 and sys.argv[1] == "finish":
        sys.exit(finish(Path(sys.argv[2]), int(sys.argv[3])))
    else:
        sys.exit("usage: python3 scripts/verification_report.py {show|json} <run.json>")
