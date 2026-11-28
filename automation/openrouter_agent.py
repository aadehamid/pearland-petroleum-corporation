#!/usr/bin/env python3
"""OpenRouter Live Agent Adapter & Optional Perplexity Decider Triage Router (WP-3B, ADR-0062, ADR-0063).

Architecture contract:
- Primary reasoning and tool-calling model: OpenRouter `thinkingmachines/inkling-small`
  via `POST https://openrouter.ai/api/v1/chat/completions` (ADR-0062).
- Optional front-end triage helper: OpenRouter `perplexity/pplx-decider-v1.3:free`
  via `POST https://openrouter.ai/api/alpha/decisions` (`noul`, `choice`, `score` per
  OpenRouter's primary model guide), automatically falling back to the primary model
  when `/api/alpha/decisions` or `:free` limits fail (ADR-0063).
- Hard governance boundary (ADR-0056): only explicitly allowlisted advisory task kinds
  are accepted; neither model may authorize consequential actions, release quality holds,
  resolve identity conflicts, or access hidden truth. Every consequential proposal still
  passes `policy/engine.py` deterministically.
- CI and golden tests remain offline by default via `RecordedResponseAgentAdapter`.
"""
from __future__ import annotations

import http.client
import json
import math
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Mapping

from automation.offline_agent import redact_otel_attributes

DEFAULT_PRIMARY_MODEL = "thinkingmachines/inkling-small"
DEFAULT_CHAT_ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_DECIDER_MODEL = "perplexity/pplx-decider-v1.3:free"
DEFAULT_DECISIONS_ENDPOINT = "https://openrouter.ai/api/alpha/decisions"
DEFAULT_ENV_FILE = Path.home() / ".config" / "openrouter" / "openrouter.env"
ALLOWED_OPENROUTER_HOSTS = frozenset({"openrouter.ai"})

ALLOWED_DECIDER_QUESTION_TYPES = frozenset({"noul", "choice", "score"})
ALLOWED_INVESTIGATION_TASKS = frozenset({"investigation", "scenario_analysis", "evidence_synthesis"})
ALLOWED_TRIAGE_TASKS = frozenset({"triage", "alert_routing", "urgency_scoring"})

HttpPostFn = Callable[[str, Mapping[str, str], Mapping[str, Any], float], tuple[int, Any]]


class MissingCredentialError(RuntimeError):
    """Raised when no OpenRouter API key is available from environment or config file."""


class PolicyBoundaryError(PermissionError):
    """Raised when a caller attempts to invoke an LLM outside explicitly allowlisted advisory tasks."""


class ModelTransportError(RuntimeError):
    """Raised when an upstream OpenRouter HTTP call fails, redirects, or times out."""


class MalformedModelResponseError(ValueError):
    """Raised when an upstream model returns non-JSON, refused, or schema-invalid output."""


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse HTTP redirects so Authorization headers can never be forwarded to another host or HTTP."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ModelTransportError(f"OpenRouter HTTP redirect ({code}) refused")


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler())


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    try:
        content = path.read_text(encoding="utf-8-sig")
    except (UnicodeDecodeError, OSError) as exc:
        raise MissingCredentialError("OpenRouter credential file could not be read as UTF-8") from exc
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if val and val[0] in ("'", '"'):
            quote = val[0]
            end_idx = val.find(quote, 1)
            if end_idx != -1:
                trailing = val[end_idx + 1 :].strip()
                if not trailing or trailing.startswith("#"):
                    val = val[1:end_idx]
        else:
            val = re.split(r"\s+#", val, maxsplit=1)[0].strip()
        if key and val:
            values[key] = val
    return values


def load_openrouter_api_key(
    *,
    api_key: str | None = None,
    env: Mapping[str, str] | None = None,
    env_file: str | Path | None = DEFAULT_ENV_FILE,
) -> str:
    """Resolve OpenRouter API key at runtime without logging or persisting secret values."""
    if api_key is not None and api_key.strip():
        return api_key.strip()

    env_map = os.environ if env is None else env
    for var_name in ("OPENROUTER_API_KEY", "DECIDER_API_KEY"):
        candidate = env_map.get(var_name, "").strip()
        if candidate:
            return candidate

    if env_file is not None:
        parsed = _parse_env_file(Path(env_file))
        for var_name in ("OPENROUTER_API_KEY", "DECIDER_API_KEY"):
            candidate = parsed.get(var_name, "").strip()
            if candidate:
                return candidate

    raise MissingCredentialError(
        "No OpenRouter API key found in OPENROUTER_API_KEY, DECIDER_API_KEY, or ~/.config/openrouter/openrouter.env"
    )


def _validate_endpoint_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        raise ValueError(f"Refusing non-HTTPS OpenRouter endpoint scheme: {parsed.scheme!r}")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Refusing OpenRouter endpoint URL containing userinfo")
    if parsed.port not in (None, 443):
        raise ValueError(f"Refusing non-standard OpenRouter endpoint port: {parsed.port!r}")
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_OPENROUTER_HOSTS:
        raise ValueError(f"Refusing unpinned OpenRouter host: {host!r}; allowed: {sorted(ALLOWED_OPENROUTER_HOSTS)}")
    return url


def _default_http_post(
    url: str,
    headers: Mapping[str, str],
    payload: Mapping[str, Any],
    timeout_s: float,
) -> tuple[int, Any]:
    _validate_endpoint_url(url)
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    try:
        with _NO_REDIRECT_OPENER.open(req, timeout=timeout_s) as resp:
            status = int(resp.getcode())
            raw = resp.read().decode("utf-8", errors="replace")
    except ModelTransportError:
        raise
    except urllib.error.HTTPError as exc:
        err_body = ""
        if exc.fp is not None:
            try:
                err_body = exc.read().decode("utf-8", errors="replace")[:400]
            except (http.client.HTTPException, TimeoutError, OSError):
                err_body = ""
        return int(exc.code), {"error": err_body}
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as exc:
        raise ModelTransportError(f"OpenRouter transport error: {type(exc).__name__}") from exc

    try:
        return status, json.loads(raw)
    except (json.JSONDecodeError, ValueError) as exc:
        raise MalformedModelResponseError("OpenRouter returned non-JSON response body") from exc


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = raw_text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            text = "\n".join(lines[1:-1]).strip()
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, ValueError) as exc:
        raise MalformedModelResponseError("Model content is not valid JSON") from exc
    if not isinstance(parsed, dict):
        raise MalformedModelResponseError("Model content must be a JSON object")
    return parsed


def _assert_allowed_task(task_kind: Any, allowed: frozenset[str]) -> str:
    if not isinstance(task_kind, str):
        raise PolicyBoundaryError("PROHIBITED_LLM_BOUNDARY: task_kind must be an allowlisted string")
    norm = task_kind.strip().lower()
    if norm not in allowed:
        raise PolicyBoundaryError(
            f"PROHIBITED_LLM_BOUNDARY: task {norm!r} is not in allowlist {sorted(allowed)} (ADR-0056)"
        )
    return norm


def _validate_decider_questions(questions: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    if not isinstance(questions, Mapping) or not questions:
        raise ValueError("Decisions API requires a non-empty questions mapping")
    validated: dict[str, dict[str, Any]] = {}
    for qid, qspec in questions.items():
        if not isinstance(qid, str) or not qid.strip():
            raise ValueError("Question ID must be a non-empty string")
        if not isinstance(qspec, Mapping):
            raise ValueError(f"Question {qid!r} must be a mapping")
        qtype = str(qspec.get("type", "")).strip()
        if qtype not in ALLOWED_DECIDER_QUESTION_TYPES:
            raise ValueError(
                f"Question {qid!r} has unsupported Decisions API type {qtype!r}; "
                f"allowed: {sorted(ALLOWED_DECIDER_QUESTION_TYPES)}"
            )
        instructions = str(qspec.get("instructions", "")).strip()
        if not instructions:
            raise ValueError(f"Question {qid!r} requires non-empty instructions")
        cleaned: dict[str, Any] = {"type": qtype, "instructions": instructions}
        if qtype == "choice":
            criteria = qspec.get("criteria")
            if isinstance(criteria, Mapping):
                valid_criteria = bool(criteria) and all(isinstance(k, str) and k.strip() for k in criteria)
            elif isinstance(criteria, (list, tuple)):
                valid_criteria = bool(criteria) and all(isinstance(c, str) and c.strip() for c in criteria)
            else:
                valid_criteria = False
            if not valid_criteria:
                raise ValueError(
                    f"Choice question {qid!r} requires a non-empty mapping or list of non-empty string criteria"
                )
            cleaned["criteria"] = criteria
        elif "criteria" in qspec:
            cleaned["criteria"] = qspec["criteria"]
        validated[qid] = cleaned
    return validated


def _is_finite_number(val: Any) -> bool:
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        return False
    try:
        return math.isfinite(float(val))
    except OverflowError:
        return False


def _validate_triage_answers(
    raw_answers: Any,
    validated_questions: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Fail-closed validation of every triage answer against its requested question type and criteria."""
    if not isinstance(raw_answers, Mapping):
        raise MalformedModelResponseError("Triage response answers must be a JSON object")
    clean: dict[str, dict[str, Any]] = {}
    for qid, qspec in validated_questions.items():
        if qid not in raw_answers:
            raise MalformedModelResponseError(f"Triage response missing answer for question {qid!r}")
        ans = raw_answers[qid]
        if not isinstance(ans, Mapping):
            raise MalformedModelResponseError(f"Triage answer for {qid!r} must be a JSON object")
        expected_type = str(qspec["type"])
        actual_type = ans.get("type")
        if actual_type != expected_type:
            raise MalformedModelResponseError(
                f"Triage answer for {qid!r} has type {actual_type!r}; expected {expected_type!r}"
            )
        if expected_type == "noul":
            prob = ans.get("noul")
            if not _is_finite_number(prob) or not (0.0 <= float(prob) <= 1.0):
                raise MalformedModelResponseError(f"Triage noul answer for {qid!r} must be in [0, 1]")
        elif expected_type == "choice":
            choice = ans.get("choice")
            if not isinstance(choice, str) or not choice.strip():
                raise MalformedModelResponseError(f"Triage choice answer for {qid!r} must be a non-empty string")
            criteria = qspec.get("criteria")
            if isinstance(criteria, Mapping) and choice not in criteria:
                raise MalformedModelResponseError(f"Triage choice {choice!r} for {qid!r} not in allowed criteria")
            if isinstance(criteria, (list, tuple)) and choice not in criteria:
                raise MalformedModelResponseError(f"Triage choice {choice!r} for {qid!r} not in allowed criteria")
        elif expected_type == "score":
            score_val = ans.get("score")
            if not _is_finite_number(score_val):
                raise MalformedModelResponseError(f"Triage score answer for {qid!r} must be a finite number")
        clean[qid] = dict(ans)
    return clean


class OpenRouterAgentAdapter:
    """Live WP-3B OpenRouter adapter (thinkingmachines/inkling-small + optional pplx-decider triage)."""

    mode = "LIVE_OPENROUTER_CONFIGURED"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        env: Mapping[str, str] | None = None,
        env_file: str | Path | None = DEFAULT_ENV_FILE,
        primary_model: str = DEFAULT_PRIMARY_MODEL,
        chat_endpoint: str = DEFAULT_CHAT_ENDPOINT,
        decider_model: str = DEFAULT_DECIDER_MODEL,
        decisions_endpoint: str = DEFAULT_DECISIONS_ENDPOINT,
        enable_decider_triage: bool = True,
        fallback_to_primary: bool = True,
        timeout_s: float = 30.0,
        http_post: HttpPostFn | None = None,
    ):
        self._api_key = load_openrouter_api_key(api_key=api_key, env=env, env_file=env_file)
        self.primary_model = primary_model
        self.chat_endpoint = _validate_endpoint_url(chat_endpoint)
        self.decider_model = decider_model
        self.decisions_endpoint = _validate_endpoint_url(decisions_endpoint)
        self.enable_decider_triage = enable_decider_triage
        self.fallback_to_primary = fallback_to_primary
        self.timeout_s = timeout_s
        self._http_post = _default_http_post if http_post is None else http_post

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "X-Title": "pearland-petroleum-corporation-wp3b",
        }

    def _call_primary_chat_json(
        self,
        *,
        system_prompt: str,
        user_payload: Mapping[str, Any],
    ) -> dict[str, Any]:
        payload = {
            "model": self.primary_model,
            "temperature": 0.0,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(user_payload, sort_keys=True)},
            ],
        }
        status, resp = self._http_post(self.chat_endpoint, self._headers(), payload, self.timeout_s)
        if status != 200:
            raise ModelTransportError(f"OpenRouter chat completion failed with HTTP {status}")
        if not isinstance(resp, Mapping):
            raise MalformedModelResponseError("OpenRouter chat completion body must be a JSON object")
        choices = resp.get("choices")
        if not isinstance(choices, list) or not choices:
            raise MalformedModelResponseError("OpenRouter chat completion missing choices")
        message = choices[0].get("message") if isinstance(choices[0], Mapping) else None
        content = message.get("content") if isinstance(message, Mapping) else None
        if not isinstance(content, str) or not content.strip():
            raise MalformedModelResponseError("OpenRouter chat completion missing text content")
        return _extract_json_object(content)

    def run_investigation(
        self,
        scenario_id: str,
        cutoff_utc: str,
        reader_role: str,
        *,
        context_summary: Mapping[str, Any] | None = None,
        task_kind: str = "investigation",
    ) -> dict[str, Any]:
        """Run a structured investigation on the primary model with fail-closed schema validation."""
        _assert_allowed_task(task_kind, ALLOWED_INVESTIGATION_TASKS)
        if not scenario_id.strip() or not cutoff_utc.strip() or not reader_role.strip():
            raise ValueError("scenario_id, cutoff_utc, and reader_role must be non-empty strings")

        system_prompt = (
            "You are the PPC WP-3B synthetic refinery investigation assistant. "
            "Return ONLY a JSON object with keys: potential_exposure_paths (list of objects where every "
            "item has badge='POTENTIAL_EXPOSURE'), model_quantified_cards (list of objects where every "
            "item has badge='MODEL_QUANTIFIED'), and recommended_action (object). Never authorize actions "
            "or bypass ADR-0056 policy gates."
        )
        parsed = self._call_primary_chat_json(
            system_prompt=system_prompt,
            user_payload={
                "scenario_id": scenario_id,
                "cutoff_utc": cutoff_utc,
                "reader_role": reader_role,
                "context_summary": dict(context_summary or {}),
            },
        )
        paths = parsed.get("potential_exposure_paths")
        cards = parsed.get("model_quantified_cards")
        rec_action = parsed.get("recommended_action")
        if not isinstance(paths, list) or not all(isinstance(p, dict) for p in paths):
            raise MalformedModelResponseError("potential_exposure_paths must be a list of objects")
        if any(p.get("badge") != "POTENTIAL_EXPOSURE" for p in paths):
            raise MalformedModelResponseError("Every potential_exposure_paths item must carry badge='POTENTIAL_EXPOSURE'")
        if not isinstance(cards, list) or not all(isinstance(c, dict) for c in cards):
            raise MalformedModelResponseError("model_quantified_cards must be a list of objects")
        if any(c.get("badge") != "MODEL_QUANTIFIED" for c in cards):
            raise MalformedModelResponseError("Every model_quantified_cards item must carry badge='MODEL_QUANTIFIED'")
        if not isinstance(rec_action, dict):
            raise MalformedModelResponseError("recommended_action must be a JSON object")

        trace = redact_otel_attributes(
            {
                "scenario_id": scenario_id,
                "cutoff_utc": cutoff_utc,
                "reader_role": reader_role,
                "adapter_mode": self.mode,
                "endpoint": self.chat_endpoint,
                "model": self.primary_model,
                "auth_configured": True,
            }
        )
        return {
            "scenario_id": scenario_id,
            "cutoff_utc": cutoff_utc,
            "model": self.primary_model,
            "advisory_only": True,
            "requires_policy_gate": True,
            "potential_exposure_paths": paths,
            "model_quantified_cards": cards,
            "recommended_action": rec_action,
            "otel_span": trace,
            "provenance_class": "SYNTHETIC",
            "epistemic_status": "INFERENCE",
        }

    def triage_event(
        self,
        *,
        state: Any,
        questions: Mapping[str, Mapping[str, Any]],
        task_kind: str = "triage",
        scenario_id: str | None = None,
    ) -> dict[str, Any]:
        """Run optional front-end triage on perplexity/pplx-decider-v1.3:free with fallback to primary model."""
        norm_task = _assert_allowed_task(task_kind, ALLOWED_TRIAGE_TASKS)
        validated_questions = _validate_decider_questions(questions)

        fallback_reason: str | None = None
        if self.enable_decider_triage:
            payload = {
                "model": self.decider_model,
                "state": state,
                "questions": validated_questions,
            }
            try:
                status, resp = self._http_post(
                    self.decisions_endpoint, self._headers(), payload, self.timeout_s
                )
                if status == 200 and isinstance(resp, Mapping):
                    raw_answers = resp.get("answers", resp.get("decisions", resp.get("results")))
                    validated_answers = _validate_triage_answers(raw_answers, validated_questions)
                    resolved_model = str(resp.get("model") or self.decider_model)
                    trace = redact_otel_attributes(
                        {
                            "scenario_id": scenario_id or "unspecified",
                            "task_kind": norm_task,
                            "triage_backend": "perplexity_decider",
                            "endpoint": self.decisions_endpoint,
                            "model": resolved_model,
                            "auth_configured": True,
                        }
                    )
                    return {
                        "triage_backend": "perplexity_decider",
                        "model": resolved_model,
                        "decisions": validated_answers,
                        "fallback_reason": None,
                        "advisory_only": True,
                        "may_bypass_policy_gate": False,
                        "may_resolve_identity_conflict": False,
                        "otel_span": trace,
                        "provenance_class": "SYNTHETIC",
                        "epistemic_status": "INFERENCE",
                    }
                fallback_reason = f"DECISIONS_HTTP_{status}"
            except (ModelTransportError, MalformedModelResponseError) as exc:
                fallback_reason = f"DECISIONS_ERROR:{type(exc).__name__}"

            if not self.fallback_to_primary:
                raise ModelTransportError(f"Perplexity Decider triage failed: {fallback_reason}")
        else:
            fallback_reason = "DECIDER_TRIAGE_DISABLED"

        # Fallback to primary model (ADR-0063) enforcing identical typed answer schema
        system_prompt = (
            "You are a fast triage fallback classifier for PPC WP-3B. "
            "Return ONLY a JSON object with an 'answers' object keyed by each requested question ID. "
            "Each answer MUST match its requested type: "
            "for type='choice' return {'type':'choice','choice':'<exact criteria key when criteria is a map, never the description value>'}; "
            "for type='noul' return {'type':'noul','noul':<float in 0..1>}; "
            "for type='score' return {'type':'score','score':<finite number>}. "
            "Never authorize actions or resolve identity conflicts."
        )
        parsed = self._call_primary_chat_json(
            system_prompt=system_prompt,
            user_payload={"state": state, "questions": validated_questions},
        )
        raw_answers = parsed.get("answers", parsed.get("decisions", parsed))
        validated_answers = _validate_triage_answers(raw_answers, validated_questions)

        trace = redact_otel_attributes(
            {
                "scenario_id": scenario_id or "unspecified",
                "task_kind": norm_task,
                "triage_backend": "fallback_primary_model",
                "endpoint": self.chat_endpoint,
                "model": self.primary_model,
                "fallback_reason": fallback_reason,
                "auth_configured": True,
            }
        )
        return {
            "triage_backend": "fallback_primary_model",
            "model": self.primary_model,
            "decisions": validated_answers,
            "fallback_reason": fallback_reason,
            "advisory_only": True,
            "may_bypass_policy_gate": False,
            "may_resolve_identity_conflict": False,
            "otel_span": trace,
            "provenance_class": "SYNTHETIC",
            "epistemic_status": "INFERENCE",
        }
