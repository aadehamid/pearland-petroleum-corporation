#!/usr/bin/env python3
"""Cutoff-isolated Kimi 3.1 Pro narrative author for PPC-018 unstructured corpus.

Invokes Kimi 3.1 Pro (`kimi-code/k3.1-pro`) strictly per cutoff-isolated batch
without ever exposing post-cutoff future tokens or hidden truth in the prompt,
caches every validated document keyed by `(artifact_id, model, prompt_template_version, facts_sha256)`,
and mechanically validates every authored narrative post-hoc.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from generators.ppc018_world_alignment import canonical_json_sha256

KIMI_MODEL = "kimi-code/k3.1-pro"
DEFAULT_CACHE_DIR = Path("/tmp/ppc018-kimi-cache-v2")

HIDDEN_TRUTH_FORBIDDEN_MARKERS: tuple[str, ...] = (
    "hidden_truth",
    "ground_truth",
    "grading_key",
    "scoring_key",
    "canonical_rationale",
    "hidden_canonical",
    "expected_answer_summary",
    "pearland-petroleum-hidden",
    "adversarial_probe",
    "evaluation/hidden/",
)


def _find_kimi_bin() -> str:
    found = shutil.which("kimi")
    if found:
        return found
    candidate = Path.home() / ".local" / "bin" / "kimi"
    if candidate.exists():
        return str(candidate)
    raise FileNotFoundError("kimi CLI not found in PATH or ~/.local/bin/kimi")


def _extract_json_object(text: str) -> dict[str, Any]:
    s = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", s, flags=re.DOTALL)
    if fence:
        s = fence.group(1).strip()
    start = s.find("{")
    end = s.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("No JSON object found in Kimi assistant output")
    parsed = json.loads(s[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("Top-level Kimi response must be a JSON object")
    return parsed


def _sanitize_ascii_punctuation(text: str) -> str:
    return (
        text.replace("\u2014", " - ")
        .replace("\u2013", "-")
        .replace("\u2212", "-")
        .replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
    )


def _sanitize_narrative(narr: dict[str, Any]) -> dict[str, Any]:
    out = {
        "summary": _sanitize_ascii_punctuation(str(narr.get("summary", "")).strip()),
        "body_paragraphs": [
            _sanitize_ascii_punctuation(str(p).strip())
            for p in (narr.get("body_paragraphs") or [])
            if str(p).strip()
        ],
        "bullet_points": [
            _sanitize_ascii_punctuation(str(b).strip())
            for b in (narr.get("bullet_points") or [])
            if str(b).strip()
        ],
        "dialogue_or_thread": [],
        "open_questions_or_uncertainties": [
            _sanitize_ascii_punctuation(str(u).strip())
            for u in (narr.get("open_questions_or_uncertainties") or [])
            if str(u).strip()
        ],
    }
    for idx, turn in enumerate(narr.get("dialogue_or_thread") or []):
        if isinstance(turn, dict) and str(turn.get("text", "")).strip():
            out["dialogue_or_thread"].append(
                {
                    "speaker_role": _sanitize_ascii_punctuation(str(turn.get("speaker_role", "Participant")).strip()),
                    "speaker_name": _sanitize_ascii_punctuation(str(turn.get("speaker_name", "Refinery Staff")).strip()),
                    "offset_min": int(turn.get("offset_min", idx * 3)) if str(turn.get("offset_min", "")).lstrip("-").isdigit() else idx * 3,
                    "text": _sanitize_ascii_punctuation(str(turn["text"]).strip()),
                }
            )
    return out


def _doc_prompt_spec(d: dict[str, Any]) -> dict[str, Any]:
    """Strictly observable, cutoff-isolated prompt input (NEVER includes forbidden_future_tokens)."""
    return {
        "artifact_id": d["artifact_id"],
        "title": d["title"],
        "artifact_family": d["artifact_family"],
        "artifact_type": d["artifact_type"],
        "file_format": d["file_format"],
        "scenario_id": d["scenario_id"],
        "author_role": d["author_role"],
        "author_name": d["author_name"],
        "author_dept": d["author_dept"],
        "as_of_cutoff_utc": d["timestamps"]["authored_at"],
        "decision_ids": d["decision_ids"],
        "entity_refs": d["entity_refs"],
        "value_provenance_classes": d.get("value_provenance_classes") or ["SYNTHETIC", "DERIVED"],
        "structured_facts": d["knowledge_state"]["structured_facts"],
        "table_rows_sample": d["knowledge_state"]["table_rows"][:6],
        "stale_or_disputed_note": d["knowledge_state"]["stale_or_disputed_note"],
        "needs_dialogue_or_thread": d["file_format"] in ("eml", "vtt", "chat_json"),
    }


PROMPT_TEMPLATE_VERSION = "ppc018-kimi-prompt-v2.1"


def _doc_facts_sha256(d: dict[str, Any]) -> str:
    return canonical_json_sha256(
        {
            "prompt_template_version": PROMPT_TEMPLATE_VERSION,
            "doc_spec": _doc_prompt_spec(d),
        }
    )


def validate_narrative_against_knowledge_state(doc: dict[str, Any], narr: dict[str, Any]) -> list[str]:
    """Validates a single document's authored narrative post-hoc fail-closed."""
    errors: list[str] = []
    if len(narr.get("summary", "")) < 40:
        errors.append("summary too short (<40 chars)")
    if len(narr.get("body_paragraphs") or []) < 2:
        errors.append("need at least 2 body_paragraphs")
    if len(narr.get("bullet_points") or []) < 2:
        errors.append("need at least 2 bullet_points")
    if len(narr.get("open_questions_or_uncertainties") or []) < 1:
        errors.append("need at least 1 open_questions_or_uncertainties entry")
    if doc["file_format"] in ("eml", "vtt", "chat_json") and len(narr.get("dialogue_or_thread") or []) < 2:
        errors.append(f"format {doc['file_format']} requires >=2 dialogue_or_thread turns")

    combined_text = json.dumps(narr, ensure_ascii=False)
    low = combined_text.lower()

    for marker in HIDDEN_TRUTH_FORBIDDEN_MARKERS:
        if marker in low:
            errors.append(f"forbidden hidden-truth marker detected: {marker}")

    guards = doc.get("validation_guards") or {}
    for tok in guards.get("forbidden_future_tokens") or []:
        if tok and tok.lower() in low:
            errors.append(f"post-cutoff future token leaked: {tok}")

    for num in guards.get("forbidden_future_numbers") or []:
        f = float(num)
        candidates: set[str] = {f"{f:g}"}
        if f.is_integer():
            candidates.add(str(int(f)))
            candidates.add(f"{int(f):,}")
        else:
            dps = (4, 6) if abs(f) < 1.0 else (2, 4, 6)
            for dp in dps:
                s = f"{f:.{dp}f}"
                if f != 0.0 and float(s) == 0.0:
                    continue
                candidates.add(s)
                if abs(f) >= 1000:
                    candidates.add(f"{f:,.{dp}f}")
        for c in candidates:
            if c and re.search(rf"(?<![0-9.]){re.escape(c)}(?![0-9])", combined_text):
                errors.append(f"post-cutoff future number leaked: {c}")
                break

    return errors


def _build_subbatch_prompt(batch_key: str, docs: list[dict[str, Any]], corrective_note: str = "") -> str:
    doc_specs = [_doc_prompt_spec(d) for d in docs]
    prompt_parts = [
        "You are authoring realistic, role-voiced day-to-day enterprise documents for Pearland Petroleum Corporation (PPC), a US Gulf Coast 180,000 bbl/day refinery (Refinery A, Site SITE-REF-A, Units CDU, 4B Hydrocracker with K-201 compressor, 5A Diesel Hydrotreater, Unit 6 H2 Plant, Tanks TK-101H/TK-301/TK-302, Terminals TERM-01/02/03).",
        f"Cutoff-isolated batch: {batch_key}.",
        "STRICT RULES:",
        "1. Write ONLY from the actor's knowledge as of `as_of_cutoff_utc`. NEVER predict, invent, or reference any event, assay, release, realized month-end actual, or agency figure that has not occurred by `as_of_cutoff_utc`.",
        "2. Ground EVERY document strictly in the exact numbers, tags, lot IDs, equipment IDs, and metrics provided in `structured_facts` and `table_rows_sample`. Do not alter or extrapolate beyond those figures.",
        "3. Match each document's authentic workplace voice (`author_role`, `artifact_type`, `file_format`).",
        "4. If `stale_or_disputed_note` is non-null, naturally reflect that role perspective or discrepancy as of cutoff.",
        "5. Never use evaluation/benchmark meta-language.",
        "6. Use plain ASCII punctuation only (straight quotes, regular hyphens; no em dashes or en dashes).",
        "7. Return ONLY a single valid JSON object whose top-level keys are the exact `artifact_id` strings below. No prose outside JSON.",
        'Each value must follow: {"summary": "2-3 sentence summary citing exact key numbers", "body_paragraphs": ["3-4 sentence paragraph 1", "3-4 sentence paragraph 2"], "bullet_points": ["action/finding 1", "action/finding 2", "action/finding 3"], "dialogue_or_thread": [{"speaker_role": "...", "speaker_name": "...", "offset_min": 0, "text": "..."}], "open_questions_or_uncertainties": ["uncertainty 1", "uncertainty 2"]}',
        "For `needs_dialogue_or_thread: true`, include 3 to 4 realistic dialogue turns. For `false`, set `dialogue_or_thread` to [].",
    ]
    if corrective_note:
        prompt_parts.append(f"CORRECTION REQUIRED FROM PREVIOUS ATTEMPT: {corrective_note}")
    prompt_parts.append("DOCUMENTS TO AUTHOR:")
    prompt_parts.append(json.dumps(doc_specs, indent=2))
    return "\n\n".join(prompt_parts)


def _invoke_kimi_cli(prompt: str, model: str = KIMI_MODEL, timeout_s: int = 300) -> str:
    kimi_bin = _find_kimi_bin()
    isolated_dir = Path("/tmp/ppc018-kimi-empty")
    isolated_dir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            kimi_bin,
            "-p",
            prompt,
            "-m",
            model,
            "--output-format",
            "stream-json",
            "--skills-dir",
            str(isolated_dir),
        ],
        cwd=str(isolated_dir),
        capture_output=True,
        text=True,
        timeout=timeout_s,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"kimi CLI failed (rc={proc.returncode}): {proc.stderr[:400]}")

    assistant_chunks: list[str] = []
    for raw_line in proc.stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            evt = json.loads(line)
        except json.JSONDecodeError:
            continue
        if evt.get("role") == "assistant":
            content = evt.get("content")
            if isinstance(content, str) and content.strip():
                assistant_chunks.append(content)
            elif isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") == "text" and part.get("text"):
                        assistant_chunks.append(str(part["text"]))
    if not assistant_chunks:
        raise RuntimeError(f"kimi stream-json contained no assistant text (stdout_len={len(proc.stdout)})")
    return "\n".join(assistant_chunks)


def _cache_file_path(cache_dir: Path, artifact_id: str, model: str, facts_sha: str) -> Path:
    model_slug = re.sub(r"[^a-zA-Z0-9._-]+", "_", model)
    return cache_dir / "by_doc" / f"{artifact_id}__{model_slug}__{facts_sha[:12]}.json"


def _load_verified_keyed_cache(
    cache_dir: Path,
    docs: list[dict[str, Any]],
    model: str,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, str]]]:
    """Loads ONLY cache entries whose `(artifact_id, model, prompt_template_version, facts_sha256)` match exactly and pass validation."""
    loaded: dict[str, dict[str, Any]] = {}
    provenance: dict[str, dict[str, str]] = {}
    for d in docs:
        aid = d["artifact_id"]
        fsha = _doc_facts_sha256(d)
        p = _cache_file_path(cache_dir, aid, model, fsha)
        if not p.exists():
            continue
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if (
            isinstance(rec, dict)
            and rec.get("artifact_id") == aid
            and rec.get("model") == model
            and rec.get("facts_sha256") == fsha
            and isinstance(rec.get("narrative"), dict)
        ):
            san = _sanitize_narrative(rec["narrative"])
            if not validate_narrative_against_knowledge_state(d, san):
                loaded[aid] = san
                provenance[aid] = {
                    "model": model,
                    "facts_sha256": fsha,
                    "authored_at_run_utc": str(rec.get("authored_at_run_utc", "")),
                    "source": "verified_keyed_cache",
                }
    return loaded, provenance


def _author_subbatch_with_kimi(
    sub_key: str,
    batch_key: str,
    docs: list[dict[str, Any]],
    cache_dir: Path,
    model: str = KIMI_MODEL,
    max_retries: int = 4,
) -> tuple[str, dict[str, dict[str, Any]], dict[str, dict[str, str]], int]:
    """Authors one cutoff-isolated sub-batch via live Kimi 3.1 Pro and writes keyed cache entries."""
    (cache_dir / "by_doc").mkdir(parents=True, exist_ok=True)
    cleaned: dict[str, dict[str, Any]] = {}
    prov: dict[str, dict[str, str]] = {}
    remaining = list(docs)
    corrective_note = ""
    last_err = ""
    live_calls = 0

    for attempt in range(1, max_retries + 1):
        prompt = _build_subbatch_prompt(batch_key, remaining, corrective_note=corrective_note)
        live_calls += 1
        try:
            raw_text = _invoke_kimi_cli(prompt, model=model)
            parsed = _extract_json_object(raw_text)
            still_remaining: list[dict[str, Any]] = []
            violations: list[str] = []
            now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            for d in remaining:
                aid = d["artifact_id"]
                if aid not in parsed or not isinstance(parsed[aid], dict):
                    violations.append(f"{aid}: missing object in JSON")
                    still_remaining.append(d)
                    continue
                san = _sanitize_narrative(parsed[aid])
                errs = validate_narrative_against_knowledge_state(d, san)
                if errs:
                    violations.append(f"{aid}: " + "; ".join(errs))
                    still_remaining.append(d)
                else:
                    fsha = _doc_facts_sha256(d)
                    cleaned[aid] = san
                    prov[aid] = {
                        "model": model,
                        "facts_sha256": fsha,
                        "authored_at_run_utc": now_utc,
                        "source": "live_kimi_call",
                    }
                    cache_payload = {
                        "artifact_id": aid,
                        "model": model,
                        "facts_sha256": fsha,
                        "authored_at_run_utc": now_utc,
                        "narrative": san,
                    }
                    _cache_file_path(cache_dir, aid, model, fsha).write_text(
                        json.dumps(cache_payload, indent=2, sort_keys=True),
                        encoding="utf-8",
                    )
            if not still_remaining:
                return sub_key, cleaned, prov, live_calls
            remaining = still_remaining
            last_err = " | ".join(violations)
            print(f"  [retry {attempt}/{max_retries}] {sub_key} ({len(remaining)} left): {last_err[:200]}", flush=True)
            corrective_note = "Ensure every document uses ONLY facts present in its structured_facts as of as_of_cutoff_utc and follows the exact JSON schema."
        except Exception as exc:  # noqa: BLE001
            last_err = f"{type(exc).__name__}: {exc}"
            print(f"  [retry {attempt}/{max_retries}] {sub_key} ({len(remaining)} left): {last_err[:200]}", flush=True)
            corrective_note = f"Previous response failed JSON parsing ({last_err}). Output ONLY valid JSON."

    raise RuntimeError(f"Sub-batch {sub_key} failed Kimi authoring after {max_retries} attempts: {last_err}")


def author_hidden_evaluation_ledger(
    *,
    snapshot: dict[str, Any],
    decisions_observable: list[dict[str, Any]],
    author_mode: str = "kimi_3_1_pro",
    model: str = KIMI_MODEL,
    valid_artifact_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Generates hidden canonical evaluation rationales, contradictions, and blind Q&A strictly at runtime (never in Git)."""
    if author_mode == "deterministic_ci_fixture":
        # Purely dummy in-memory CI placeholder (zero real scenario keys or resolutions in Git)
        sample_aids = sorted(valid_artifact_ids)[:2] if valid_artifact_ids else ["ART-CI-DUMMY-01", "ART-CI-DUMMY-02"]
        return {
            "decisions_hidden": [
                {
                    "decision_id": d["decision_id"],
                    "scenario_id": d["scenario_id"],
                    "canonical_rationale": f"Ephemeral CI dummy rationale placeholder for {d['decision_id']} under test run.",
                    "actual_outcome_summary": f"Ephemeral CI dummy outcome placeholder after {d['decision_time_utc']}.",
                }
                for d in decisions_observable
            ],
            "contradictions_hidden": [
                {
                    "contradiction_id": "CONTR-CI-DUMMY-01",
                    "scenario_id": "CI-DUMMY-SCENARIO",
                    "classification": "temporal",
                    "summary": "Ephemeral CI placeholder discrepancy record for unit test validation only.",
                    "artifact_ids": list(sample_aids),
                    "true_resolution": "Ephemeral CI dummy resolution placeholder for offline testing.",
                }
            ],
            "golden_evaluation_questions": [
                {
                    "question_id": "Q-CI-DUMMY-01",
                    "as_of_utc": "2026-01-01T00:00:00Z",
                    "question": "Ephemeral CI placeholder evaluation prompt?",
                    "expected_answer_summary": "Ephemeral CI dummy answer placeholder for offline schema testing only.",
                    "expected_evidence_artifacts": [sample_aids[0]],
                }
            ],
        }

    # Live Kimi 3.1 Pro restricted authoring pass -> output is written ONLY to pearland-petroleum-hidden
    summary_context = {
        "decisions": decisions_observable,
        "valid_artifact_ids": sorted(valid_artifact_ids) if valid_artifact_ids else [],
        "months_close_summary": [
            {
                "code": m["code"],
                "ym": m["ym"],
                "pi_orig": m["economics_usd_per_day"]["pi_orig_plan"],
                "pi_recal": m["economics_usd_per_day"]["pi_recal_plan"],
                "pi_actual": m["economics_usd_per_day"]["pi_actual"],
                "rvp_chev": m["blending"]["bob_rvp_chevron_psi"],
                "rvp_lin": m["blending"]["bob_rvp_linear_psi"],
                "wabt_c": m["aging"]["unit_5a_wabt_c"],
            }
            for m in snapshot["months"]
        ],
        "scenario_a": snapshot["scenario_a"],
        "scenario_b": snapshot["scenario_b"],
        "scenario_c": {
            "cutoffs_utc": snapshot["scenario_c"]["cutoffs_utc"],
            "pymc_median_loss_bpd": snapshot["scenario_c"]["pymc_median_loss_bpd"],
            "median_realization": snapshot["scenario_c"]["median_realization"],
            "severe_realization": snapshot["scenario_c"]["severe_realization"],
            "eia_trough_we20170908_pct": snapshot["scenario_c"]["observed_vintage"]["eia_padd3_util_trough_pct"],
        },
        "unit_5a_turnaround": snapshot["unit_5a_turnaround"],
    }
    prompt = (
        "You are generating a restricted blind-evaluation ledger from the structured simulation timeline below (stored strictly in an isolated hidden bucket, never in observable files).\n"
        "Return ONLY valid JSON with three top-level keys:\n"
        "1. `decisions_hidden`: list of 26 objects matching EVERY decision_id in `decisions`, each with keys `decision_id`, `scenario_id`, `canonical_rationale` (1-2 sentence post-hoc rationale grounded in the exact numbers), and `actual_outcome_summary` (1 sentence post-cutoff outcome).\n"
        "2. `contradictions_hidden`: list of 10 to 12 factual, temporal, model, data, or role discrepancies evident across the provided timeline. Each object has `contradiction_id`, `scenario_id`, `classification` (one of temporal/model/role/data/metric), `summary`, `artifact_ids` (non-empty list drawn strictly from `valid_artifact_ids`), `true_resolution`.\n"
        "3. `golden_evaluation_questions`: list of 5 as-of blind evaluation questions testing temporal non-leakage and quantitative grounding across the timeline, each with `question_id`, `as_of_utc`, `question`, `expected_answer_summary`, `expected_evidence_artifacts` (non-empty list drawn strictly from `valid_artifact_ids`).\n"
        "Use plain ASCII punctuation only. Return ONLY valid JSON.\n\n"
        + json.dumps(summary_context, indent=2)
    )
    for attempt in range(1, 4):
        try:
            raw = _invoke_kimi_cli(prompt, model=model, timeout_s=300)
            obj = _extract_json_object(raw)
            dh = obj.get("decisions_hidden") or []
            ch = obj.get("contradictions_hidden") or []
            gq = obj.get("golden_evaluation_questions") or []
            dec_ids = {d["decision_id"] for d in decisions_observable}
            got_ids = {x.get("decision_id") for x in dh if isinstance(x, dict)}
            bad_refs: list[str] = []
            if valid_artifact_ids:
                for item in ch:
                    aids = item.get("artifact_ids") if isinstance(item, dict) else None
                    if not isinstance(aids, list) or not aids or not all(isinstance(aid, str) and aid in valid_artifact_ids for aid in aids):
                        bad_refs.append(f"contradiction:{item.get('contradiction_id') if isinstance(item, dict) else 'unknown'}")
                for item in gq:
                    aids = item.get("expected_evidence_artifacts") if isinstance(item, dict) else None
                    if not isinstance(aids, list) or not aids or not all(isinstance(aid, str) and aid in valid_artifact_ids for aid in aids):
                        bad_refs.append(f"question:{item.get('question_id') if isinstance(item, dict) else 'unknown'}")
            if got_ids == dec_ids and len(ch) >= 8 and len(gq) >= 5 and not bad_refs:
                return {
                    "decisions_hidden": dh,
                    "contradictions_hidden": ch,
                    "golden_evaluation_questions": gq,
                }
            raise ValueError(
                f"Incomplete or unreferenced hidden ledger: decisions={len(got_ids)}/{len(dec_ids)}, "
                f"contradictions={len(ch)}, questions={len(gq)}, bad_refs={bad_refs[:5]}"
            )
        except Exception as exc:  # noqa: BLE001
            if attempt == 3:
                raise RuntimeError(f"Failed Kimi hidden evaluation ledger authoring: {exc}") from exc
            print(f"  [retry hidden ledger {attempt}/3]: {exc}", flush=True)
    raise RuntimeError("Unreachable")


def build_deterministic_ci_narrative(doc: dict[str, Any]) -> dict[str, Any]:
    """Offline deterministic fixture narrative used ONLY by hermetic CI unit tests."""
    facts = doc["knowledge_state"]["structured_facts"]
    numeric_pairs = []
    other_pairs = []
    for k, v in facts.items():
        if isinstance(v, bool):
            other_pairs.append(f"{k}={v}")
        elif isinstance(v, (int, float)):
            numeric_pairs.append(f"{k}={v}")
        elif not isinstance(v, (dict, list)):
            other_pairs.append(f"{k}={v}")
    snippet = ", ".join((numeric_pairs[:4] + other_pairs[:2])[:6])
    note = doc["knowledge_state"].get("stale_or_disputed_note")
    p2 = (
        f"Role perspective note as of cutoff: {note}"
        if note
        else f"Operating teams across {', '.join(doc['entity_refs'][:4])} confirmed current bounds for {', '.join(doc['decision_ids'])}."
    )
    turns = []
    if doc["file_format"] in ("eml", "vtt", "chat_json"):
        turns = [
            {
                "speaker_role": doc["author_role"],
                "speaker_name": doc["author_name"],
                "offset_min": 0,
                "text": f"Sharing as-of {doc['timestamps']['authored_at']} status for {doc['title']}: {snippet}.",
            },
            {
                "speaker_role": "Supply Planner",
                "speaker_name": "Marcus Vance",
                "offset_min": 4,
                "text": f"Logged against {', '.join(doc['decision_ids'])}; keeping current planning assumptions aligned with these figures.",
            },
            {
                "speaker_role": "Shift Supervisor",
                "speaker_name": "Carla Jenkins",
                "offset_min": 8,
                "text": f"Operations monitoring {', '.join(doc['entity_refs'][:3])} and will flag any shift variance at next handover.",
            },
        ]
    return {
        "summary": f"As of {doc['timestamps']['authored_at']}, {doc['author_role']} ({doc['author_name']}) recorded {doc['title']} with key snapshot metrics: {snippet}.",
        "body_paragraphs": [
            f"This {doc['artifact_type']} covers {doc['scenario_id']} within {doc['artifact_family']} using only information published up to {doc['timestamps']['authored_at']}. Confirmed operating parameters include {snippet}.",
            p2,
        ],
        "bullet_points": [
            f"Verified world-model metrics for {', '.join(doc['entity_refs'][:3])} at cutoff {doc['timestamps']['authored_at']}.",
            f"Linked to enterprise decision scope: {', '.join(doc['decision_ids'])}.",
            "Retained all open operational and laboratory uncertainties without post-cutoff adjustments.",
        ],
        "dialogue_or_thread": turns,
        "open_questions_or_uncertainties": [
            f"Subsequent shift readings after {doc['timestamps']['authored_at']} remain pending.",
            "Secondary downstream allocation effects depend on next scheduled LP refresh.",
        ],
    }


def author_all_narratives(
    docs: list[dict[str, Any]],
    *,
    author_mode: str = "kimi_3_1_pro",
    model: str = KIMI_MODEL,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    max_workers: int = 12,
    chunk_size: int = 3,
    progress_cb: Any = None,
) -> dict[str, Any]:
    """Authors narratives for all catalog documents using Kimi 3.1 Pro or CI fixture mode."""
    if author_mode == "deterministic_ci_fixture":
        narratives = {d["artifact_id"]: build_deterministic_ci_narrative(d) for d in docs}
        for d in docs:
            errs = validate_narrative_against_knowledge_state(d, narratives[d["artifact_id"]])
            if errs:
                raise RuntimeError(f"CI fixture narrative failed validation on {d['artifact_id']}: {errs}")
        return {
            "author_mode": author_mode,
            "author_model": "deterministic_ci_fixture",
            "authored_count": len(narratives),
            "kimi_authored_total": 0,
            "kimi_live_calls_in_run": 0,
            "kimi_verified_cache_hits_in_run": 0,
            "subbatch_count": 0,
            "narratives": narratives,
            "narrative_provenance": {},
            "narratives_digest_sha256": canonical_json_sha256(narratives),
        }

    if author_mode != "kimi_3_1_pro":
        raise ValueError(f"Unsupported author_mode: {author_mode}")

    narratives, narrative_prov = _load_verified_keyed_cache(cache_dir, docs, model)
    cache_hits = len(narratives)
    if cache_hits and progress_cb:
        progress_cb(0, 0, f"KEYED_CACHE_{cache_hits}", cache_hits, True)

    by_batch: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for d in docs:
        if d["artifact_id"] not in narratives:
            by_batch[d["batch_key"]].append(d)

    subbatches: list[tuple[str, str, list[dict[str, Any]]]] = []
    for bkey in sorted(by_batch.keys()):
        bdocs = by_batch[bkey]
        for idx in range(0, len(bdocs), chunk_size):
            chunk = bdocs[idx : idx + chunk_size]
            sub_idx = (idx // chunk_size) + 1
            subbatches.append((f"{bkey}_c{sub_idx:02d}", bkey, chunk))

    done_count = 0
    total_live_calls = 0
    if subbatches:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futs = {
                pool.submit(_author_subbatch_with_kimi, skey, bkey, chunk, cache_dir, model): (skey, len(chunk))
                for skey, bkey, chunk in subbatches
            }
            for fut in as_completed(futs):
                skey, n_docs = futs[fut]
                _, res, prov_map, live_calls = fut.result()
                narratives.update(res)
                narrative_prov.update(prov_map)
                total_live_calls += live_calls
                done_count += 1
                if progress_cb:
                    progress_cb(done_count, len(subbatches), skey, n_docs, False)

    if len(narratives) != len(docs):
        raise RuntimeError(f"Authored {len(narratives)} vs expected {len(docs)}")
    verified_kimi = sum(1 for aid, p in narrative_prov.items() if p.get("model") == model)
    return {
        "author_mode": author_mode,
        "author_model": model,
        "authored_count": len(narratives),
        "kimi_authored_total": verified_kimi,
        "kimi_live_calls_in_run": total_live_calls,
        "kimi_verified_cache_hits_in_run": cache_hits,
        "subbatch_count": len(subbatches),
        "narratives": narratives,
        "narrative_provenance": narrative_prov,
        "narratives_digest_sha256": canonical_json_sha256(narratives),
    }
