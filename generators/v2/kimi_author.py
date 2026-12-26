"""Author the narrative text of World Model v2 artifacts with Kimi, inside hard limits.

Decisions: ADR-0095, ADR-0102. Property ID: ``WM2-KIMI-01``. The pure rules are in ``kimi_guards``.

A document brief has the shape of the PPC-018 catalog. Its ``knowledge_state`` holds only what the
author could know at the cutoff. ``validation_guards`` holds what the text must not say
(``forbidden_future_tokens``, ``forbidden_future_numbers``) and the facts it must cite
(``required_fact_keys``). The guards are never sent to the model.

The model writes prose only. Code writes every structured value, and a number in the prose must stand
in the brief. The module calls the model through ``transport``. The default transport starts nothing:
a live call needs ``live_transport(allow_live=True)`` and never runs under CI.
"""
from __future__ import annotations

import json
import os
import random
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from evaluations.v2_r2_prefix_map import V2_HIDDEN_PREFIXES, V2_OPERATIONAL_PREFIXES
from generators import ppc018_kimi_author as v1
from generators.ppc018_world_alignment import canonical_json_sha256
from generators.v2 import kimi_guards as guards
from generators.v2.kimi_guards import Caps, Usage

PROMPT_TEMPLATE_VERSION = "wm2-kimi-prompt-v1.0"
CACHE_DIR_VARIABLE = "PPC_KIMI_CACHE_DIR"
DIALOGUE_FORMATS = ("eml", "vtt", "chat_json")
REPO_ROOT = Path(__file__).resolve().parents[2]
OBSERVABLE, HIDDEN = "observable", "hidden"

COMPLETE, CAP_REACHED, INCOMPLETE, RESUME_LATER, REFUSED = "COMPLETE", "CAP_REACHED", "INCOMPLETE", "RESUME_LATER", "REFUSED"
EXIT_CODES: Mapping[str, int] = {COMPLETE: 0, CAP_REACHED: 3, INCOMPLETE: 4, REFUSED: 5, RESUME_LATER: 75}

_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}", re.ASCII)
_NUMBER = re.compile(r"[0-9][0-9,]*(?:\.[0-9]+)?", re.ASCII)

AGENT_PROFILE = """---
name: ppc-narrative-author
description: Writes the prose of synthetic enterprise documents from a given brief.
tools: []
subagents: []
---

You write realistic workplace documents for a fictional refinery company from the brief in the user message.
You have no tools. Answer with one JSON object and nothing else.
"""


class AuthoringError(RuntimeError):
    """A brief, a cache or a run setting is not usable. No call was made for it."""


@dataclass(frozen=True)
class CallResult:
    """What one call of the CLI returned. ``failure`` is empty when the call succeeded."""

    text: str = ""
    reasoning: str = ""
    usage: Usage | None = None
    resolved_model_id: str | None = None
    effort: str | None = None
    failure: str = ""
    message: str = ""


Transport = Callable[[str, int], CallResult]


# --- the brief, the prompt and the checks of an answer -------------------------------------------

def prompt_spec(doc: Mapping[str, Any]) -> dict[str, Any]:
    """Return the part of a brief the model may read. The guards are not part of it."""
    state = doc["knowledge_state"]
    return {
        **{name: doc[name] for name in ("artifact_id", "title", "artifact_family", "artifact_type", "file_format",
                                        "scenario_id", "author_role", "author_name", "author_dept")},
        "as_of_cutoff_utc": doc["timestamps"]["authored_at"],
        "decision_ids": doc["decision_ids"],
        "entity_refs": doc["entity_refs"],
        "value_provenance_classes": doc["value_provenance_classes"],
        "structured_facts": state["structured_facts"],
        "table_rows_sample": state["table_rows"][:6],
        "stale_or_disputed_note": state["stale_or_disputed_note"],
        "needs_dialogue_or_thread": doc["file_format"] in DIALOGUE_FORMATS,
        "facts_to_cite": sorted((doc.get("validation_guards") or {}).get("required_fact_keys") or []),
    }


def facts_sha256(doc: Mapping[str, Any]) -> str:
    """Hash the prompt version with everything the model reads about one document."""
    return canonical_json_sha256({"prompt_template_version": PROMPT_TEMPLATE_VERSION, "doc_spec": prompt_spec(doc)})


def numbers_in(text: str) -> set[Decimal]:
    """Return every number a text shows, without sign and thousands commas."""
    return {Decimal(found.replace(",", "")) for found in _NUMBER.findall(text)}


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, Mapping):
        for key, item in value.items():
            yield str(key)
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)
    elif value is not None and not isinstance(value, bool):
        yield str(value)


def _leaks(text: str, doc: Mapping[str, Any]) -> list[str]:
    """Name the hidden markers and the facts from after the cutoff that a text holds."""
    low = text.lower()
    found = [f"hidden marker {marker}" for marker in v1.HIDDEN_TRUTH_FORBIDDEN_MARKERS if marker in low]
    rules = doc.get("validation_guards") or {}
    found += [f"future token {token}" for token in rules.get("forbidden_future_tokens") or [] if token.lower() in low]
    shown = numbers_in(text)
    found += [f"future number {number}" for number in rules.get("forbidden_future_numbers") or []
              if abs(Decimal(str(number))) in shown]
    return found


def brief_problems(doc: Mapping[str, Any]) -> list[str]:
    """Check a brief before any call is paid for it."""
    try:
        spec = prompt_spec(doc)
        text = "\n".join(_strings(spec))
        found = [] if _SAFE_ID.fullmatch(doc["artifact_id"]) else ["artifact_id is no safe file name"]
        missing = [key for key in spec["facts_to_cite"] if key not in spec["structured_facts"]]
        return found + [f"{key} is to be cited and is no fact" for key in missing] + _leaks(text, doc)
    except (KeyError, TypeError, AttributeError, ArithmeticError) as exc:
        return [f"the brief lacks a field or holds one of another type: {type(exc).__name__} {exc}"]


def narrative_problems(doc: Mapping[str, Any], narrative: Mapping[str, Any]) -> list[str]:
    """Check one answer. A number that is not in the brief was invented or miscopied."""
    found = v1.validate_narrative_against_knowledge_state(dict(doc), dict(narrative))
    spec = prompt_spec(doc)
    prose = "\n".join(text for name in ("summary", "body_paragraphs", "bullet_points", "open_questions_or_uncertainties")
                      for text in _strings(narrative.get(name)))
    prose += "\n" + "\n".join(f"{turn['speaker_role']} {turn['speaker_name']} {turn['text']}"
                              for turn in narrative.get("dialogue_or_thread") or [])
    found += [problem for problem in _leaks(prose, doc)]
    shown, known = numbers_in(prose), numbers_in("\n".join(_strings(spec)))
    found += [f"the number {number} is not in the brief" for number in sorted(shown - known)]
    for key in spec["facts_to_cite"]:
        wanted = numbers_in(str(spec["structured_facts"][key]))
        if not wanted <= shown:
            found.append(f"the fact {key} is not cited as given")
    return found


def reasoning_leaks(text: str, reasoning: str) -> bool:
    """Return whether an answer holds thinking text or a mark of it."""
    if re.search(r"reasoning_content|</?think(ing)?>", text, re.I):
        return True
    flat = " ".join(text.split())
    return any(len(line) >= 60 and line in flat for line in (" ".join(part.split()) for part in reasoning.splitlines()))


def build_prompt(batch_key: str, docs: Sequence[Mapping[str, Any]], corrective_note: str = "") -> str:
    """Write the prompt of one chunk. Every document in it shares the cutoff batch ``batch_key``."""
    parts = [
        "Write realistic workplace documents for Pearland Petroleum Corporation (PPC), a fictional US Gulf Coast refinery "
        "of 180,000 bbl/day. All of it is synthetic.",
        f"Cutoff batch: {batch_key}.",
        "RULES:",
        "1. Write only what the author could know at `as_of_cutoff_utc`. Never predict or mention a later event, assay, "
        "release or month-end figure.",
        "2. Use only numbers that stand in the brief, written exactly as given. Do not round, convert, add up or compare them. "
        "Spell out any other count in words.",
        "3. State the value of every key listed in `facts_to_cite`.",
        "4. Match the voice of `author_role`, `artifact_type` and `file_format`.",
        "5. If `stale_or_disputed_note` is not null, let the author hold that view.",
        "6. Do not mention prompts, tests, benchmarks or evaluation.",
        "7. Use plain ASCII punctuation, with straight quotes and hyphens.",
        "8. Return one JSON object whose keys are the exact `artifact_id` values below, and nothing else.",
        'Each value has this form: {"summary": "2-3 sentences", "body_paragraphs": ["3-4 sentences", "3-4 sentences"], '
        '"bullet_points": ["...", "...", "..."], "dialogue_or_thread": [{"speaker_role": "...", "speaker_name": "...", '
        '"offset_min": 0, "text": "..."}], "open_questions_or_uncertainties": ["...", "..."]}',
        "Give 3 to 4 turns in `dialogue_or_thread` when `needs_dialogue_or_thread` is true, else an empty list.",
    ]
    if corrective_note:
        parts.append(f"CORRECT THIS FROM THE LAST ANSWER: {corrective_note}")
    parts += ["DOCUMENTS:", json.dumps([prompt_spec(doc) for doc in docs], indent=1, sort_keys=True)]
    return "\n\n".join(parts)


# --- the call -------------------------------------------------------------------------------------

_USAGE_NAMES = {
    "input": ("inputOther", "prompt_tokens", "input_tokens"),
    "cached": ("inputCacheRead", "cached_tokens", "cache_read_input_tokens"),
    "output": ("output", "completion_tokens", "output_tokens"),
}


def _usage_of(event: Mapping[str, Any]) -> Usage | None:
    """Read the tokens of one event. A shape that is not known gives None, and the caller estimates."""
    usage = event.get("usage")
    if not isinstance(usage, Mapping):
        return None
    created = usage.get("inputCacheCreation", 0)
    if type(created) is not int or created < 0:
        return None
    picked = {}
    for kind, names in _USAGE_NAMES.items():
        name = next((name for name in names if name in usage), None)
        value = usage[name] if name else (0 if kind == "cached" else None)
        if type(value) is not int or value < 0:
            return None
        picked[kind] = (name, value)
    name, given = picked["input"]
    cached = picked["cached"][1]
    if name == "prompt_tokens":  # this name counts the cached tokens too
        given = max(0, given - cached)
    if given + cached <= 0 or picked["output"][1] <= 0:
        return None
    return Usage(given + created, cached, picked["output"][1])


def _total(usages: Sequence[Usage | None]) -> Usage | None:
    """Add up the tokens of several events. One event that cannot be read makes the total unknown."""
    if not usages or None in usages:
        return None
    total = Usage()
    for usage in usages:
        total = total.plus(usage)
    return total


def parse_stream(stdout: str) -> CallResult:
    """Split the JSON lines of ``--output-format stream-json`` into answer, thinking, tokens and model."""
    texts: list[str] = []
    thoughts: list[str] = []
    usages: list[Usage | None] = []
    model = None
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if "usage" in event:
            usages.append(_usage_of(event))
        if event.get("role") != "assistant":
            continue
        if type(event.get("model")) is str and event["model"].strip():
            model = event["model"].strip()
        if isinstance(event.get("reasoning_content"), str):
            thoughts.append(event["reasoning_content"])
        content = event.get("content")
        parts = [{"type": "text", "text": content}] if isinstance(content, str) else content if isinstance(content, list) else []
        for part in parts:
            if isinstance(part, dict) and isinstance(part.get("text") or part.get("think"), str):
                (texts if part.get("type") == "text" else thoughts).append(part.get("text") or part.get("think"))
    text = "\n".join(texts)
    empty = not text.strip()
    return CallResult(text, "\n".join(thoughts), _total(usages), model, failure=guards.TRANSIENT if empty else "",
                      message="the CLI returned no answer" if empty else "")


def take_session(home: Path, work_name: str) -> dict[str, Any]:
    """Read the tokens, the effort and the model from the session files of one call, then delete that session.

    The CLI keeps each prompt in its session folder. ``work_name`` is the unique name of the call's working
    folder, so no other session matches.
    """
    if not re.fullmatch(r"ppc-kimi-[0-9a-f]{32}", work_name):
        raise AuthoringError("Only the session of a call of this module may be read and deleted")
    usages: list[Usage | None] = []
    thoughts: list[str] = []
    efforts: list[str] = []
    asked: list[str] = []  # the alias of each usage record
    answered: list[str] = []  # the name the service gave, when the CLI recorded one
    for folder in sorted((home / "sessions").glob(f"wd_{work_name}_*")):
        for path in sorted(folder.rglob("wire.jsonl")):
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                if event.get("type") == "usage.record":
                    usages.append(_usage_of(event))
                    asked += _name(event.get("model"))
                elif event.get("type") == "profile.bind":
                    efforts += _name(event.get("thinkingEffort"))
                elif event.get("type") == "context.append_loop_event" and isinstance(event.get("event"), dict):
                    inner = event["event"]
                    answered += _name(inner.get("model"))
                    thoughts += [part["think"] for part in _parts(inner) if isinstance(part.get("think"), str)]
        shutil.rmtree(folder)
    return {"usage": _total(usages), "effort": _odd_one(efforts, lambda name: name == guards.AUTHOR_EFFORT),
            "resolved_model_id": _odd_one(asked + answered, guards.is_author_model), "reasoning": "\n".join(thoughts)}


def _name(value: Any) -> list[str]:
    return [value.strip()] if isinstance(value, str) and value.strip() else []


def _odd_one(names: Sequence[str], expected: Callable[[str], bool]) -> str | None:
    """Return the first name that is not the expected one, else the last name, else None."""
    return next((name for name in names if not expected(name)), names[-1] if names else None)


def _parts(value: Any) -> Iterable[Mapping[str, Any]]:
    """Return every mapping inside a value."""
    if isinstance(value, Mapping):
        yield value
        for item in value.values():
            yield from _parts(item)
    elif isinstance(value, list):
        for item in value:
            yield from _parts(item)


def _no_live_call(prompt: str, timeout_seconds: int) -> CallResult:
    raise AuthoringError("No transport was given. Offline runs use a stub, and a live run uses live_transport.")


def _find_cli() -> str:
    found = shutil.which("kimi")
    if not found:
        raise AuthoringError("The kimi CLI is not on the PATH")
    return found


def cli_version() -> str:
    """Return what ``kimi --version`` prints. This makes no model call."""
    done = subprocess.run([_find_cli(), "--version"], capture_output=True, text=True, timeout=30, check=True)
    return done.stdout.strip()


def cli_environment(base: Mapping[str, str], output_tokens: int) -> dict[str, str]:
    """Fix the effort, cap the output and stop the CLI from retrying by itself, so each counted call is one call.

    The CLI reads an output cap of 0 as no cap, so 0 is refused.
    """
    if output_tokens < 1:
        raise AuthoringError("The prompt leaves no room for an answer")
    kept = {name: value for name, value in base.items() if not name.startswith(("KIMI_MODEL_", "KIMI_LOOP_"))
            and name != "KIMI_CODE_INFINITE_RETRY"}
    return {**kept, "KIMI_MODEL_THINKING_EFFORT": guards.AUTHOR_EFFORT, "KIMI_LOOP_MAX_ATTEMPTS_PER_STEP": "1",
            "KIMI_LOOP_MAX_STEPS_PER_TURN": "1", "KIMI_MODEL_MAX_COMPLETION_TOKENS": str(output_tokens),
            "KIMI_DISABLE_TELEMETRY": "1"}


def live_transport(*, allow_live: bool = False, model: str = guards.AUTHOR_ALIAS,
                   environ: Mapping[str, str] | None = None) -> Transport:
    """Return the transport that calls the local Kimi CLI. It is refused under CI and without ``allow_live``."""
    environ = os.environ if environ is None else environ
    guards.require_author(model)
    if allow_live is not True:
        raise AuthoringError("A live call needs allow_live=True")
    if environ.get("CI") or environ.get("GITHUB_ACTIONS"):
        raise AuthoringError("CI never calls Kimi")
    program = _find_cli()
    home = Path(environ.get("KIMI_CODE_HOME") or Path.home() / ".kimi-code")

    def call(prompt: str, timeout_seconds: int) -> CallResult:
        work_name = f"ppc-kimi-{uuid.uuid4().hex}"
        try:
            result = start(prompt, timeout_seconds, work_name)
        finally:
            session = take_session(home, work_name)
        found = {name: value for name, value in session.items() if value}
        if result.reasoning and "reasoning" in found:
            found["reasoning"] = result.reasoning + "\n" + found["reasoning"]
        if result.resolved_model_id and not guards.is_author_model(result.resolved_model_id):
            found["resolved_model_id"] = result.resolved_model_id
        result = replace(result, **found)
        refused = ""
        if result.effort != guards.AUTHOR_EFFORT and (result.effort or not result.failure):
            refused = f"the call ran at the effort {result.effort or 'the CLI did not record'}"
        elif not guards.is_author_model(result.resolved_model_id) and (result.resolved_model_id or not result.failure):
            refused = f"the call was answered by {result.resolved_model_id or 'a model the CLI did not record'}"
        if refused:
            result = replace(result, failure=guards.FATAL, message=refused)
        if result.usage is None and (refused or result.reasoning):  # the model ran, and nobody knows for how long
            result = replace(result, usage=guards.CUT_OFF_CALL)
        return result

    def start(prompt: str, timeout_seconds: int, work_name: str) -> CallResult:
        with tempfile.TemporaryDirectory(prefix="ppc-kimi-") as folder:
            root = Path(folder)
            for name in ("skills", work_name):
                (root / name).mkdir()
            # The prompt goes through a file, so no process list shows it.
            (root / "prompt.txt").write_text(prompt, encoding="utf-8")
            (root / "author.md").write_text(AGENT_PROFILE, encoding="utf-8")
            command = [program, "-p", "--file", str(root / "prompt.txt"), "-m", model, "--output-format", "stream-json",
                       "--skills-dir", str(root / "skills"), "--agent-file", str(root / "author.md")]
            try:
                done = subprocess.run(command, cwd=root / work_name, env=cli_environment(environ, guards.output_limit(len(prompt))), stdin=subprocess.DEVNULL,
                                      capture_output=True, text=True, encoding="utf-8", errors="replace",
                                      timeout=timeout_seconds, check=False)
            except subprocess.TimeoutExpired:
                return CallResult(failure=guards.TRANSIENT, message="the call took too long", usage=guards.CUT_OFF_CALL)
        if done.returncode != 0:
            message = (done.stderr or done.stdout)[-2000:]
            return CallResult(failure=guards.failure_class(message, False), message=message)
        return parse_stream(done.stdout)

    return call


def provenance_header(version: str, template: str, facts_sha: str, resolved: str | None) -> dict[str, Any]:
    """Return the eight provenance fields of an answer of the author."""
    return {"requested_model_alias": guards.AUTHOR_ALIAS, "resolved_model_id": resolved, "fallback_used": False,
            "fallback_reason": None, "cli_version": version, "effective_effort": guards.AUTHOR_EFFORT,
            "prompt_template_version": template, "facts_sha256": facts_sha}


# --- the cache ------------------------------------------------------------------------------------

def default_cache_dir(environ: Mapping[str, str] | None = None) -> Path:
    """Return the local folder of the observable cache."""
    given = (os.environ if environ is None else environ).get(CACHE_DIR_VARIABLE)
    return Path(given) if given else Path.home() / ".cache" / "ppc" / "kimi_v2"


class CacheStore:
    """A local folder that mirrors one Kimi cache prefix of R2. An entry is written whole or not at all."""

    def __init__(self, root: Path, kind: str = OBSERVABLE) -> None:
        if kind not in (OBSERVABLE, HIDDEN):
            raise AuthoringError(f"{kind!r} is no cache kind")
        self.root, self.kind = Path(root).resolve(), kind
        hidden_home = REPO_ROOT / V2_HIDDEN_PREFIXES["v2_kimi_cache"]
        inside_hidden = self.root == hidden_home or hidden_home in self.root.parents
        if REPO_ROOT in (self.root, *self.root.parents) and not (kind == HIDDEN and inside_hidden):
            raise AuthoringError("A cache lives outside the repository. Only the hidden cache may use its ignored folder.")

    def name_of(self, artifact_id: str, facts_sha: str) -> str:
        if not _SAFE_ID.fullmatch(artifact_id):
            raise AuthoringError(f"{artifact_id!r} is no safe file name")
        slug = re.sub(r"[^A-Za-z0-9._-]+", "_", guards.AUTHOR_ALIAS)
        return f"by_doc/{artifact_id}__{slug}__{facts_sha[:12]}.json"

    def remote_key(self, name: str) -> str:
        """Return the R2 key of an entry in the bucket of this cache."""
        prefixes = V2_HIDDEN_PREFIXES if self.kind == HIDDEN else V2_OPERATIONAL_PREFIXES
        return prefixes["v2_kimi_cache"] + name

    @staticmethod
    def has_hidden_marker(text: str) -> bool:
        return any(marker in text.lower() for marker in v1.HIDDEN_TRUTH_FORBIDDEN_MARKERS)

    def read(self, artifact_id: str, facts_sha: str) -> Any:
        try:
            return json.loads((self.root / self.name_of(artifact_id, facts_sha)).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def write(self, artifact_id: str, provenance: Mapping[str, Any], narrative: Mapping[str, Any], authored_at: str) -> Path:
        problems = guards.provenance_problems(provenance)
        if problems:
            raise AuthoringError("The entry has no complete provenance: " + "; ".join(problems))
        entry = {"artifact_id": artifact_id, "provenance": dict(provenance), "authored_at_run_utc": authored_at,
                 "narrative": narrative}
        body = json.dumps(entry, indent=2, sort_keys=True) + "\n"
        if self.kind == OBSERVABLE and self.has_hidden_marker(body):
            raise AuthoringError("The observable cache takes no text with a hidden marker")
        target = self.root / self.name_of(artifact_id, provenance["facts_sha256"])
        target.parent.mkdir(parents=True, exist_ok=True)
        handle, partial = tempfile.mkstemp(dir=target.parent, suffix=".partial")
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
                stream.write(body)
            os.replace(partial, target)
        except BaseException:
            Path(partial).unlink(missing_ok=True)
            raise
        return target


# --- one run --------------------------------------------------------------------------------------

class RunLedger:
    """The tokens, cost and time of one named run. It is kept on disk, so a resumed run goes on counting."""

    def __init__(self, path: Path, caps: Caps, clock: Callable[[], float] = time.monotonic) -> None:
        self.path, self.caps, self._clock, self._lock = Path(path), caps, clock, threading.Lock()
        self.spent, self.calls, self._earlier, self.in_flight = Usage(), 0, 0.0, 0
        if self.path.exists():
            try:
                kept = json.loads(self.path.read_text(encoding="utf-8"))
                self.spent = Usage(**kept["spent"])
                self.calls, self._earlier = int(kept["calls"]), float(kept["seconds"])
                for _ in range(kept["in_flight"]):  # calls that were cut off are charged their whole allowance
                    self.spent = self.spent.plus(guards.CUT_OFF_CALL)
                same = kept["caps"] == caps.name
            except (ValueError, KeyError, TypeError) as exc:
                raise AuthoringError(f"The run ledger cannot be read, so the spending is unknown: {exc}") from exc
            if not same:
                raise AuthoringError(f"The run ledger belongs to a {kept['caps']} run")
        self._start = clock()

    def seconds(self) -> float:
        return self._earlier + (self._clock() - self._start)

    def seconds_left(self) -> float:
        return self.caps.seconds - self.seconds()

    def open_call(self) -> bool:
        with self._lock:
            if not guards.may_start_call(self.spent, self.in_flight, self.seconds(), self.caps):
                return False
            self.in_flight += 1
            self._save()
            return True

    def close_call(self, usage: Usage) -> None:
        with self._lock:
            self.in_flight -= 1
            self.calls += 1
            self.spent = self.spent.plus(usage)
            self._save()

    def save(self) -> None:
        with self._lock:
            self._save()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        spent = {"input_tokens": self.spent.input_tokens, "cached_tokens": self.spent.cached_tokens,
                 "output_tokens": self.spent.output_tokens, "measured": self.spent.measured}
        body = json.dumps({"caps": self.caps.name, "spent": spent, "calls": self.calls, "in_flight": self.in_flight, "seconds": round(self.seconds(), 3)},
                          indent=2, sort_keys=True)
        partial = self.path.with_suffix(".partial")
        partial.write_text(body + "\n", encoding="utf-8")
        os.replace(partial, self.path)


@dataclass
class ChunkReport:
    """What one chunk did. ``spent`` counts every call, also one that failed."""

    key: str
    spent: Usage = field(default_factory=Usage)
    calls: int = 0
    content_attempts: int = 0
    transient_failures: int = 0
    warned: bool = False
    stopped: str = ""
    problems: dict[str, list[str]] = field(default_factory=dict)
    seconds: float = 0.0
    corrective_notes: list[str] = field(default_factory=list)


@dataclass
class RunReport:
    """The result of a run. ``status`` is COMPLETE only when every document has a checked narrative."""

    status: str
    narratives: dict[str, dict[str, Any]]
    provenance: dict[str, dict[str, Any]]
    cache_hits: dict[str, str]
    chunks: list[ChunkReport]
    missing: dict[str, list[str]]
    reasoning_leaks: int
    spent: Usage
    seconds: float

    @property
    def exit_code(self) -> int:
        return EXIT_CODES[self.status]


class Caller:
    """Makes the calls of one run. Every call goes through the run ledger, and one stop ends them all."""

    def __init__(self, ledger: RunLedger, transport: Transport = _no_live_call, *, sleep: Callable[[float], None] = time.sleep,
                 jitter: Callable[[], float] = random.random) -> None:
        self.ledger, self.transport, self._sleep, self._jitter = ledger, transport, sleep, jitter
        self.stopped = ""
        self.efforts: list[str | None] = []
        self._lock = threading.Lock()

    def halt(self, status: str) -> None:
        with self._lock:
            self.stopped = self.stopped or status

    def call(self, prompt: str, report: ChunkReport) -> CallResult | None:
        """Make one call and wait out transient failures. They never change the prompt."""
        failures = 0
        if guards.output_limit(len(prompt)) < guards.ASSUMED_THINKING_TOKENS:
            report.stopped = "the prompt leaves too little room for an answer"
            return None
        while True:
            if self.stopped:
                report.stopped = f"the run stopped ({self.stopped})"
                return None
            if not self.ledger.open_call():
                self.halt(CAP_REACHED)
                continue
            usage = guards.CUT_OFF_CALL  # what the call costs if the transport raises
            try:
                timeout = max(1, min(guards.CALL_TIMEOUT_SECONDS, int(self.ledger.seconds_left())))
                result = self.transport(prompt, timeout)
                if result.usage is not None:
                    usage = result.usage
                elif result.failure in (guards.RATE_LIMITED, guards.WINDOW_EXHAUSTED, guards.FATAL):
                    usage = Usage()  # the service refused the call before the model ran
                else:
                    usage = guards.estimated_usage(len(prompt), len(result.text))
            finally:
                self.ledger.close_call(usage)
                report.spent = report.spent.plus(usage)
                report.calls += 1
            report.warned = report.warned or guards.chunk_state(report.spent) != "OK"
            if not result.failure:
                with self._lock:
                    self.efforts.append(result.effort)
                return result
            if result.failure == guards.FATAL:
                self.halt(REFUSED)
                continue
            if result.failure == guards.WINDOW_EXHAUSTED:
                self.halt(RESUME_LATER)
                continue
            failures += 1
            report.transient_failures += 1
            wait = guards.backoff_seconds(failures, guards.retry_after_seconds(result.message), self._jitter())
            if wait is None and result.failure == guards.RATE_LIMITED:
                self.halt(RESUME_LATER)
                continue
            if wait is None or guards.chunk_state(report.spent) == "STOP":
                report.stopped = "transient failures used up the retries" if wait is None else "the chunk used its allowance"
                return None
            if wait >= self.ledger.seconds_left():
                self.halt(RESUME_LATER if result.failure == guards.RATE_LIMITED else CAP_REACHED)
                continue
            self._sleep(wait)


class KimiAuthor:
    """Writes the narratives of a list of briefs in waves of chunks and keeps each checked answer in the cache."""

    def __init__(self, store: CacheStore, caller: Caller, *, version: str, model: str = guards.AUTHOR_ALIAS,
                 workers: int = guards.MAX_WORKERS, more_workers: bool = False, invalidate_cli_drift: bool = False,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        guards.require_author(model)
        if not guards.workers_allowed(workers, more_workers):
            raise AuthoringError(f"{workers!r} workers are not allowed")
        if store.kind != OBSERVABLE:
            raise AuthoringError("Narratives go to the observable cache")
        self.store, self.caller, self.ledger, self.version, self.model = store, caller, caller.ledger, version, model
        self.workers, self.invalidate_cli_drift, self._now = workers, invalidate_cli_drift, now
        self._leaks = 0
        self._lock = threading.Lock()

    def header(self, doc: Mapping[str, Any], resolved: str | None = None) -> dict[str, Any]:
        """Return the eight provenance fields of a document written now."""
        return provenance_header(self.version, PROMPT_TEMPLATE_VERSION, facts_sha256(doc), resolved)

    def cached(self, doc: Mapping[str, Any]) -> tuple[str, dict[str, Any] | None]:
        """Return the cache verdict and the entry. An entry that fails today's checks is a miss."""
        wanted = self.header(doc)
        entry = self.store.read(doc["artifact_id"], wanted["facts_sha256"])
        verdict = guards.cache_verdict(entry, doc["artifact_id"], wanted, invalidate_cli_drift=self.invalidate_cli_drift)
        if verdict == guards.MISS:
            return verdict, None
        try:
            clean = narrative_problems(doc, entry["narrative"]) == []
        except (KeyError, TypeError, AttributeError):
            clean = False
        return (verdict, entry) if clean else (guards.MISS, None)

    def run(self, docs: Sequence[Mapping[str, Any]]) -> RunReport:
        """Author every document that the cache does not hold."""
        refused = {str(doc.get("artifact_id")): problems for doc in docs if (problems := brief_problems(doc))}
        ids = [str(doc.get("artifact_id")) for doc in docs]
        refused.update({name: ["the artifact_id occurs twice"] for name in ids if ids.count(name) > 1})
        if refused:
            return RunReport(REFUSED, {}, {}, {}, [], refused, 0, self.ledger.spent, self.ledger.seconds())
        narratives: dict[str, dict[str, Any]] = {}
        provenance: dict[str, dict[str, Any]] = {}
        hits: dict[str, str] = {}
        todo = []
        for doc in docs:
            verdict, entry = self.cached(doc)
            if entry is None:
                todo.append(doc)
                continue
            hits[doc["artifact_id"]] = verdict
            narratives[doc["artifact_id"]], provenance[doc["artifact_id"]] = entry["narrative"], dict(entry["provenance"])
        chunks: list[ChunkReport] = []
        if len(todo) > self.ledger.caps.artifacts:
            self.caller.halt(CAP_REACHED)
        else:
            parts = self._chunks(todo)
            for start in range(0, len(parts), guards.WAVE_CHUNKS):
                if self.caller.stopped:
                    break
                with ThreadPoolExecutor(max_workers=self.workers) as pool:
                    for report, done in pool.map(lambda part: self._chunk(*part), parts[start:start + guards.WAVE_CHUNKS]):
                        chunks.append(report)
                        for name, (text, header) in done.items():
                            narratives[name], provenance[name] = text, header
                self.ledger.save()
        said = {name: problems for report in chunks for name, problems in report.problems.items()}
        missing = {name: said.get(name, ["no call was made"]) for name in ids if name not in narratives}
        status = COMPLETE if not missing else self.caller.stopped or INCOMPLETE
        return RunReport(status, narratives, provenance, hits, chunks, missing, self._leaks, self.ledger.spent,
                         self.ledger.seconds())

    @staticmethod
    def _chunks(docs: Sequence[Mapping[str, Any]]) -> list[tuple[str, str, list[Mapping[str, Any]]]]:
        """Group by cutoff batch, so no prompt mixes two cutoffs, and cut each group into chunks."""
        batches: dict[str, list[Mapping[str, Any]]] = {}
        for doc in docs:
            batches.setdefault(f"{doc['batch_key']} at {doc['timestamps']['authored_at']}", []).append(doc)
        return [(f"{key} #{start // guards.CHUNK_SIZE + 1}", key, batches[key][start:start + guards.CHUNK_SIZE])
                for key in sorted(batches) for start in range(0, len(batches[key]), guards.CHUNK_SIZE)]

    def _chunk(self, key: str, batch: str, docs: list[Mapping[str, Any]]) -> tuple[ChunkReport, dict[str, Any]]:
        report, done = ChunkReport(key), {}
        remaining, note, began = list(docs), "", self.ledger.seconds()
        for attempt in range(1, guards.MAX_CONTENT_ATTEMPTS + 1):
            # The last attempt asks for each failing document alone.
            groups = [[doc] for doc in remaining] if attempt == guards.MAX_CONTENT_ATTEMPTS else [remaining]
            report.content_attempts, left, said = attempt, [], []
            for group in groups:
                if report.stopped or guards.chunk_state(report.spent) == "STOP":
                    report.stopped = report.stopped or "the chunk used its allowance"
                    left += group
                    continue
                result = self.caller.call(build_prompt(batch, group, note), report)
                if result is None:
                    left += group
                    continue
                failed = self._read(group, result, report, done)
                left += failed
                said += [f"{doc['artifact_id']}: {'; '.join(report.problems[doc['artifact_id']])}" for doc in failed]
            remaining = left
            if not remaining or report.stopped:
                break
            note = " | ".join(said)[:1500]
            report.corrective_notes.append(note)
        for doc in remaining:
            report.problems.setdefault(doc["artifact_id"], [report.stopped or "no checked answer"])
        report.seconds = self.ledger.seconds() - began
        return report, done

    def _read(self, group: list[Mapping[str, Any]], result: CallResult, report: ChunkReport,
              done: dict[str, Any]) -> list[Mapping[str, Any]]:
        """Check the answer for each document and keep the good ones. Return the documents that failed."""
        try:
            answer = v1._extract_json_object(result.text)
        except ValueError as exc:
            answer = {}
            broken = [f"the answer is no JSON object ({exc})"]
        else:
            broken = ["the answer has no object for it"]
        leaked = reasoning_leaks(result.text, result.reasoning)
        if leaked:
            with self._lock:
                self._leaks += 1
        failed = []
        for doc in group:
            name = doc["artifact_id"]
            given = answer.get(name)
            if isinstance(given, dict):
                try:
                    narrative = v1._sanitize_narrative(given)
                    problems = narrative_problems(doc, narrative)
                except (KeyError, TypeError, ValueError, AttributeError) as exc:
                    narrative, problems = {}, [f"the answer has another shape ({type(exc).__name__})"]
            else:
                narrative, problems = {}, list(broken)
            if leaked:
                problems.append("the answer holds thinking text")
            if problems:
                report.problems[name] = problems
                failed.append(doc)
                continue
            report.problems.pop(name, None)
            header = self.header(doc, result.resolved_model_id)
            self.store.write(name, header, narrative, self._now().strftime("%Y-%m-%dT%H:%M:%SZ"))
            done[name] = (narrative, header)
        return failed


# --- the hidden evaluation ledger -----------------------------------------------------------------

LEDGER_TEMPLATE_VERSION = "wm2-kimi-ledger-v1.0"
_LEDGER_KEYS = {
    "decisions_hidden": ("decision_id", "canonical_rationale", "actual_outcome_summary"),
    "contradictions_hidden": ("contradiction_id", "classification", "summary", "artifact_ids", "true_resolution"),
    "golden_evaluation_questions": ("question_id", "as_of_utc", "question", "expected_answer_summary", "expected_evidence_artifacts"),
}


def ledger_problems(answer: Any, decision_ids: Sequence[str], artifact_ids: Sequence[str]) -> list[str]:
    """Check the shape and the references of a hidden ledger. No message repeats what the ledger says."""
    if not isinstance(answer, Mapping) or set(answer) != set(_LEDGER_KEYS):
        return ["the ledger does not have its three lists"]
    found = []
    for name, keys in _LEDGER_KEYS.items():
        rows = answer[name]
        if not isinstance(rows, list) or not rows or not all(isinstance(row, Mapping) and set(row) == set(keys) for row in rows):
            found.append(f"{name} has rows of another shape")
            continue
        for key in ("artifact_ids", "expected_evidence_artifacts"):
            if key in keys and not all(isinstance(row[key], list) and row[key] and all(type(item) is str for item in row[key])
                                       and set(row[key]) <= set(artifact_ids) for row in rows):
                found.append(f"{name} names an artifact that is not in the run")
    if not found and sorted(str(row["decision_id"]) for row in answer["decisions_hidden"]) != sorted(decision_ids):
        found.append("decisions_hidden does not hold each decision once")
    return found


def author_hidden_ledger(caller: Caller, store: CacheStore, *, version: str, context: Mapping[str, Any],
                         decision_ids: Sequence[str], artifact_ids: Sequence[str], run_id: str) -> ChunkReport:
    """Ask for the hidden ledger of one run and write it to the hidden cache only.

    ``context`` may hold Hidden Truth. The report holds counts and named problems and none of the text.
    """
    if store.kind != HIDDEN:
        raise AuthoringError("The hidden ledger goes to the hidden cache only")
    facts = canonical_json_sha256({"prompt_template_version": LEDGER_TEMPLATE_VERSION, "context": context,
                                   "decision_ids": list(decision_ids), "artifact_ids": list(artifact_ids)})
    shape = {name: [dict.fromkeys(keys, "...")] for name, keys in _LEDGER_KEYS.items()}
    prompt = "\n\n".join([
        "Write a restricted evaluation ledger for a synthetic refinery company from the timeline below.",
        f"Return one JSON object of this form and nothing else: {json.dumps(shape)}",
        "`decisions_hidden` holds each id of `decision_ids` once. `artifact_ids` and `expected_evidence_artifacts` are lists that "
        "name only ids of `artifact_ids`. Give two contradictions and two questions. Use plain ASCII punctuation.",
        json.dumps({"decision_ids": list(decision_ids), "artifact_ids": list(artifact_ids), "timeline": context}, indent=1, sort_keys=True),
    ])
    report, began = ChunkReport(run_id), caller.ledger.seconds()
    for attempt in range(1, guards.MAX_CONTENT_ATTEMPTS + 1):
        if guards.chunk_state(report.spent) == "STOP":
            report.stopped = "the chunk used its allowance"
            break
        report.content_attempts = attempt
        result = caller.call(prompt, report)
        if result is None:
            break
        try:
            answer = v1._extract_json_object(result.text)
        except ValueError:
            answer = None
        problems = ledger_problems(answer, decision_ids, artifact_ids)
        if reasoning_leaks(result.text, result.reasoning):
            problems.append("the answer holds thinking text")
        if not problems:
            store.write(run_id, provenance_header(version, LEDGER_TEMPLATE_VERSION, facts, result.resolved_model_id), answer,
                        datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
            report.problems = {}
            break
        report.problems = {run_id: problems}
    if report.stopped:
        report.problems = {run_id: [report.stopped]}
    report.seconds = caller.ledger.seconds() - began
    return report
