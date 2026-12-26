"""Author the narrative text of World Model v2 artifacts with Kimi, inside hard limits.

Decisions: ADR-0095, ADR-0102, ADR-0104. Property ID: ``WM2-KIMI-01``. The pure rules are in ``kimi_guards``.

The briefs, the prompt and the checks of an answer are in ``kimi_answers``. The model writes prose only.
Code writes every structured value, and a number in the prose must stand in the brief. The module calls the model through ``transport``. The default transport starts nothing:
a live call needs ``live_transport(allow_live=True)`` and never runs under CI.
"""
from __future__ import annotations

import json
import math
import os
import random
import re
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from evaluations.v2_r2_prefix_map import V2_HIDDEN_PREFIXES, V2_OPERATIONAL_PREFIXES
from generators.ppc018_world_alignment import canonical_json_sha256
from generators.v2 import kimi_guards as guards
from generators.v2.kimi_answers import (NARRATIVE_FORM, PROMPT_TEMPLATE_VERSION, SAFE_ID, THINKING, answer_object, brief_problems, build_prompt,
                                        corrective_note, facts_sha256, fit_to_tell, leaves_room, narrative_problems,
                                        holds_hidden_marker, in_form, read_narrative, reasoning_leaks, shape_problems, strings, thinking_marks)
from generators.v2.kimi_guards import Caps, Usage

CACHE_DIR_VARIABLE = "PPC_KIMI_CACHE_DIR"
REPO_ROOT = Path(__file__).resolve().parents[2]
OBSERVABLE, HIDDEN = "observable", "hidden"
TOOK_TOO_LONG = "the call took too long"

COMPLETE, CAP_REACHED, INCOMPLETE, RESUME_LATER, REFUSED = "COMPLETE", "CAP_REACHED", "INCOMPLETE", "RESUME_LATER", "REFUSED"
EXIT_CODES: Mapping[str, int] = {COMPLETE: 0, CAP_REACHED: 3, INCOMPLETE: 4, REFUSED: 5, RESUME_LATER: 75}

LEDGER_TEMPLATE_PREFIX = "wm2-kimi-ledger-"
LEDGER_TEMPLATE_VERSION = LEDGER_TEMPLATE_PREFIX + "v1.0"
_LEDGER_KEYS = {
    "decisions_hidden": ("decision_id", "canonical_rationale", "actual_outcome_summary"),
    "contradictions_hidden": ("contradiction_id", "classification", "summary", "artifact_ids", "true_resolution"),
    "golden_evaluation_questions": ("question_id", "as_of_utc", "question", "expected_answer_summary", "expected_evidence_artifacts"),
}
_ARTIFACT_LISTS = ("artifact_ids", "expected_evidence_artifacts")
_LEDGER_FORM = {name: [{key: [None] if key in _ARTIFACT_LISTS else None for key in keys}] for name, keys in _LEDGER_KEYS.items()}
_UTC_SECOND = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", re.ASCII)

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
    """What one call of the CLI returned. ``failure`` is empty when the call succeeded.

    ``ran`` tells whether there is any sign that the model worked, which makes a failed call cost something.
    """

    text: str = ""
    reasoning: str = ""
    usage: Usage | None = None
    resolved_model_id: str | None = None
    effort: str | None = None
    failure: str = ""
    message: str = ""
    ran: bool = False


Transport = Callable[[str, int], CallResult]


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
    models: list[str | None] = []
    ran = False
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if "usage" in event:
            usages.append(_usage_of(event))
        if "model" in event:
            models.append(_name(event["model"]))
        ran = ran or "usage" in event or event.get("role") == "assistant"
        if event.get("role") != "assistant":
            continue
        if isinstance(event.get("reasoning_content"), str):
            thoughts.append(event["reasoning_content"])
        content = event.get("content")
        parts = [{"type": "text", "text": content}] if isinstance(content, str) else content if isinstance(content, list) else []
        for part in parts:
            if isinstance(part, dict) and isinstance(part.get("text") or part.get("think"), str):
                (texts if part.get("type") == "text" else thoughts).append(part.get("text") or part.get("think"))
    text = "\n".join(texts)
    empty = not text.strip()
    return CallResult(text, "\n".join(thoughts), _total(usages), _agreed(models, guards.is_author_model),
                      failure=guards.TRANSIENT if empty else "", message="the CLI returned no answer" if empty else "", ran=ran)


def _said_by_the_cli(stdout: str) -> str:
    """Return the lines of the output that are not the model's, because an answer may hold a number such as 429 or 401."""
    def of_the_model(line: str) -> bool:
        try:
            event = json.loads(line)
        except ValueError:
            return False
        return isinstance(event, dict) and (event.get("role") == "assistant" or "usage" in event)
    return "\n".join(line for line in stdout.splitlines() if not of_the_model(line))


# The CLI keeps only the first 40 characters of the working folder's name in the name of the session folder.
SESSION_NAME_LENGTH = 40


def new_work_name() -> str:
    """Return a unique name for the working folder of one call. It is short enough for the CLI to keep it whole."""
    return f"ppc-kimi-{secrets.token_hex(12)}"


def take_session(home: Path, work_name: str) -> dict[str, Any]:
    """Read the tokens, the effort and the model from the session files of one call, then delete that session.

    The CLI keeps each prompt in its session folder. ``work_name`` is the unique name of the call's working
    folder, so no other session matches. ``records`` counts the usage records, also one that cannot be read.
    A usage record without a model and a profile without an effort make the model and the effort unknown.
    """
    if not re.fullmatch(r"ppc-kimi-[0-9a-f]{24}", work_name):
        raise AuthoringError("Only the session of a call of this module may be read and deleted")
    usages: list[Usage | None] = []
    thoughts: list[str] = []
    efforts: list[str | None] = []
    asked: list[str | None] = []  # the alias of each usage record
    answered: list[str | None] = []  # the name the service gave, when the CLI recorded one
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
                    asked.append(_name(event.get("model")))
                elif event.get("type") == "profile.bind":
                    efforts.append(_name(event.get("thinkingEffort")))
                elif event.get("type") == "turn.ended" and isinstance(event.get("replyModel"), dict):
                    answered.append(_name(event["replyModel"].get("model")))
                elif event.get("type") == "context.append_loop_event" and isinstance(event.get("event"), dict):
                    inner = event["event"]
                    if "model" in inner:
                        answered.append(_name(inner["model"]))
                    thoughts += [part["think"] for part in _parts(inner) if isinstance(part.get("think"), str)]
        shutil.rmtree(folder)
    return {"usage": _total(usages), "records": len(usages), "effort": _agreed(efforts, lambda name: name == guards.AUTHOR_EFFORT),
            "resolved_model_id": _agreed(asked + answered, guards.is_author_model), "reasoning": "\n".join(thoughts)}


def _name(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _agreed(names: Sequence[str | None], expected: Callable[[str], bool]) -> str | None:
    """Return the first name that is not the expected one. Return None when a name is missing, else the last name."""
    odd = next((name for name in names if name is not None and not expected(name)), None)
    return odd or (names[-1] if names and None not in names else None)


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


def require_subscription(environ: Mapping[str, str], home: Path) -> None:
    """Refuse a live call that would not use the subscription login of the CLI (ADR-0104)."""
    try:
        config = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise AuthoringError("The settings of the CLI cannot be read, so the subscription login is not established") from None
    reason = guards.paid_access(environ, config)
    if reason:
        raise AuthoringError(f"Only the subscription login may be used (ADR-0104): {reason}")


def live_transport(*, allow_live: bool = False, model: str = guards.AUTHOR_ALIAS,
                   environ: Mapping[str, str] | None = None) -> Transport:
    """Return the transport that calls the local Kimi CLI. It is refused under CI and without ``allow_live``.

    The environment is copied once, and each call names the settings folder that was checked. So the CLI
    cannot read another folder than the one this function checks and cleans.
    """
    environ = dict(os.environ if environ is None else environ)
    guards.require_author(model)
    if allow_live is not True:
        raise AuthoringError("A live call needs allow_live=True")
    if environ.get("CI") or environ.get("GITHUB_ACTIONS"):
        raise AuthoringError("CI never calls Kimi")
    home = Path(environ.get("KIMI_CODE_HOME") or Path.home() / ".kimi-code").absolute()
    environ["KIMI_CODE_HOME"] = str(home)
    require_subscription(environ, home)
    program = _find_cli()

    def call(prompt: str, timeout_seconds: int) -> CallResult:
        require_subscription(environ, home)
        work_name = new_work_name()
        try:
            result = start(prompt, timeout_seconds, work_name)
        finally:
            session = take_session(home, work_name)
        records, model = session["records"], session["resolved_model_id"]
        usage = session["usage"] if records else result.usage
        if result.message == TOOK_TOO_LONG:
            usage = guards.cut_off_usage(usage)
        streamed = result.resolved_model_id
        if streamed is not None and (not guards.is_author_model(streamed) or model is None and not records):
            model = streamed  # another model in the answer itself counts, whatever the session says
        return replace(result, usage=usage, effort=session["effort"], resolved_model_id=model,
                       reasoning="\n".join(filter(None, (result.reasoning, session["reasoning"]))),
                       ran=result.ran or records > 0 or bool(session["reasoning"]))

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
                return CallResult(failure=guards.TRANSIENT, message=TOOK_TOO_LONG, ran=True)
        if done.returncode != 0:
            message = "\n".join(part.strip()[-2000:] for part in (done.stderr, _said_by_the_cli(done.stdout)) if part.strip())
            return replace(parse_stream(done.stdout), failure=guards.failure_class(message, False), message=message)
        return parse_stream(done.stdout)

    return call


def require_version(version: Any) -> None:
    """Refuse a run whose entries could not be kept, before any call is paid."""
    if not guards.is_text(version):
        raise AuthoringError("The version of the CLI is not known, or has a space or a line end around it")


def provenance_header(version: str, template: str, facts_sha: str, resolved: str | None) -> dict[str, Any]:
    """Return the eight provenance fields of an answer of the author."""
    return {"requested_model_alias": guards.AUTHOR_ALIAS, "resolved_model_id": resolved, "fallback_used": False,
            "fallback_reason": None, "cli_version": version, "effective_effort": guards.AUTHOR_EFFORT,
            "prompt_template_version": template, "facts_sha256": facts_sha}


# --- the cache ------------------------------------------------------------------------------------

def default_cache_dir(environ: Mapping[str, str] | None = None) -> Path:
    """Return the local folder of the observable cache: the one the variable names, or one in the home of this process."""
    given = (os.environ if environ is None else environ).get(CACHE_DIR_VARIABLE)
    return Path(given) if given else Path.home() / ".cache" / "ppc" / "kimi_v2"


def entry_body(entry: Mapping[str, Any]) -> str:
    """Write a cache entry as text. One entry has one text, so a file with other text was not written by the cache."""
    return json.dumps(entry, indent=2, sort_keys=True, allow_nan=False) + "\n"


def entry_problems(entry: Any, kind: str) -> list[str]:
    """Return why something is no entry of a cache of this kind. No message repeats what the entry says."""
    if not isinstance(entry, Mapping) or set(entry) != {"artifact_id", "provenance", "authored_at_run_utc", "narrative"}:
        return ["the entry does not have exactly its four fields"]
    found = guards.provenance_problems(entry["provenance"])
    if type(entry["artifact_id"]) is not str or not SAFE_ID.fullmatch(entry["artifact_id"]):
        found.append("artifact_id is no safe file name")
    if type(entry["authored_at_run_utc"]) is not str or not _UTC_SECOND.fullmatch(entry["authored_at_run_utc"]):
        found.append("authored_at_run_utc is no UTC time")
    if found:
        return found
    of_ledger = entry["provenance"]["prompt_template_version"].startswith(LEDGER_TEMPLATE_PREFIX)
    if of_ledger != (kind == HIDDEN):
        return ["the entry belongs to the other cache"]
    if kind == HIDDEN:
        return [] if isinstance(entry["narrative"], Mapping) and set(entry["narrative"]) == set(_LEDGER_KEYS) else ["the entry holds no ledger"]
    found = shape_problems(entry["narrative"])
    if holds_hidden_marker(strings(entry)):
        found.append("the entry holds a hidden marker")
    return found + ([THINKING] if thinking_marks(strings(entry["narrative"])) else [])


def _git_folder(path: Path) -> Path | None:
    """Return the working tree of Git that holds a path, if any."""
    return next((folder for folder in (path, *path.parents) if (folder / ".git").exists()), None)


class CacheStore:
    """A local folder that mirrors one Kimi cache prefix of R2. An entry is written whole or not at all."""

    def __init__(self, root: Path, kind: str = OBSERVABLE) -> None:
        if kind not in (OBSERVABLE, HIDDEN):
            raise AuthoringError(f"{kind!r} is no cache kind")
        self.root, self.kind = Path(root).resolve(), kind
        self.folder()

    def folder(self) -> Path:
        """Return the folder of the entries. It is refused inside a Git working tree, also when a link leads there."""
        folder = self.root / "by_doc"
        if folder.resolve() != folder:
            raise AuthoringError("The folder of a cache is no link and does not move")
        hidden_home = REPO_ROOT / V2_HIDDEN_PREFIXES["v2_kimi_cache"]
        own_hidden = self.kind == HIDDEN and hidden_home in folder.parents
        if not own_hidden and (REPO_ROOT in folder.parents or _git_folder(folder) is not None):
            raise AuthoringError("A cache lives outside every Git working tree. Only the hidden cache may use its ignored folder.")
        return folder

    def name_of(self, artifact_id: str, facts_sha: str) -> str:
        if not SAFE_ID.fullmatch(artifact_id):
            raise AuthoringError(f"{artifact_id!r} is no safe file name")
        slug = re.sub(r"[^A-Za-z0-9._-]+", "_", guards.AUTHOR_ALIAS)
        return f"by_doc/{artifact_id}__{slug}__{facts_sha[:12]}.json"

    def remote_key(self, name: str) -> str:
        """Return the R2 key of an entry in the bucket of this cache."""
        prefixes = V2_HIDDEN_PREFIXES if self.kind == HIDDEN else V2_OPERATIONAL_PREFIXES
        return prefixes["v2_kimi_cache"] + name

    def read(self, artifact_id: str, facts_sha: str) -> Any:
        """Return the entry of a document, or None when there is no sound one."""
        self.folder()
        path = self.root / self.name_of(artifact_id, facts_sha)
        try:
            entry = None if path.is_symlink() else json.loads(path.read_text(encoding="utf-8"))
            return None if entry_problems(entry, self.kind) else entry
        except (OSError, ValueError, RecursionError):
            return None

    def write(self, artifact_id: str, provenance: Mapping[str, Any], narrative: Mapping[str, Any], authored_at: str) -> Path:
        entry = {"artifact_id": artifact_id, "provenance": dict(provenance), "authored_at_run_utc": authored_at,
                 "narrative": narrative}
        problems = entry_problems(entry, self.kind)
        if problems:
            raise AuthoringError(f"The {self.kind} cache does not take this entry: " + "; ".join(problems))
        folder = self.folder()
        target = self.root / self.name_of(artifact_id, provenance["facts_sha256"])
        folder.mkdir(parents=True, exist_ok=True)
        handle, partial = tempfile.mkstemp(dir=folder, suffix=".partial")
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
                stream.write(entry_body(entry))
            os.replace(partial, target)
        except BaseException:
            Path(partial).unlink(missing_ok=True)
            raise
        return target


# --- one run --------------------------------------------------------------------------------------

def _kept_run(text: str) -> tuple[str, Usage, int, int, float]:
    """Read a run ledger. A field that is missing, negative or of another type makes the spending unknown."""
    kept = json.loads(text)
    if set(kept) != {"caps", "spent", "calls", "in_flight", "seconds"} or \
            set(kept["spent"]) != {"input_tokens", "cached_tokens", "output_tokens", "measured"}:
        raise ValueError("a field is missing or unknown")
    spent, seconds = Usage(**kept["spent"]), kept["seconds"]
    if not guards.usage_is_sound(spent) or any(type(kept[name]) is not int or kept[name] < 0 for name in ("calls", "in_flight")):
        raise ValueError("a count is no whole number or is negative")
    if kept["in_flight"] > guards.MAX_WORKERS_WITH_FLAG:
        raise ValueError("more calls were open than a run may make at once")
    if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0:
        raise ValueError("the time is no number or is negative")
    return kept["caps"], spent, kept["calls"], kept["in_flight"], float(seconds)


class RunLedger:
    """The tokens, cost and time of one named run. It is kept on disk, so a resumed run goes on counting.

    One process holds a run at a time. The operating system frees the hold when the process ends, however it ends.
    """

    def __init__(self, path: Path, caps: Caps, clock: Callable[[], float] = time.monotonic) -> None:
        self.path, self.caps, self._clock, self._lock = Path(path), caps, clock, threading.Lock()
        self.spent, self.calls, self._earlier, self.in_flight = Usage(), 0, 0.0, 0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # SQLite locks a file in the same way on macOS, Linux and Windows.
        self._hold: sqlite3.Connection | None = sqlite3.connect(self.path.with_suffix(".lock"), timeout=0, isolation_level=None,
                                                                check_same_thread=False)
        try:
            self._hold.execute("BEGIN EXCLUSIVE")
            if self.path.exists():
                self._resume()
        except sqlite3.OperationalError as exc:
            self.close()
            raise AuthoringError("Another process holds this run, or its lock file cannot be used") from exc
        except BaseException:
            self.close()
            raise
        self._start = clock()

    def _resume(self) -> None:
        try:
            name, self.spent, self.calls, cut_off, self._earlier = _kept_run(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise AuthoringError(f"The run ledger cannot be read, so the spending is unknown: {exc}") from exc
        if name != self.caps.name:
            raise AuthoringError(f"The run ledger belongs to a {name} run")
        for _ in range(cut_off):  # calls that were cut off are charged their whole allowance
            self.spent = self.spent.plus(guards.CUT_OFF_CALL)

    def close(self) -> None:
        """Let another process continue the run. A closed ledger opens no call."""
        if self._hold is not None:
            self._hold.close()
            self._hold = None

    def seconds(self) -> float:
        return self._earlier + (self._clock() - self._start)

    def seconds_left(self) -> float:
        return self.caps.seconds - self.seconds()

    def open_call(self) -> bool:
        with self._lock:
            if not guards.may_start_call(self.spent, self.in_flight, self.seconds(), self.caps):
                return False
            self.in_flight += 1
            try:
                self._save()
            except BaseException:
                self.in_flight -= 1  # the call does not start
                raise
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
        if self._hold is None:
            raise AuthoringError("The run ledger is closed")
        spent = {"input_tokens": self.spent.input_tokens, "cached_tokens": self.spent.cached_tokens,
                 "output_tokens": self.spent.output_tokens, "measured": self.spent.measured}
        body = json.dumps({"caps": self.caps.name, "spent": spent, "calls": self.calls, "in_flight": self.in_flight,
                           "seconds": round(self.seconds(), 3)}, indent=2, sort_keys=True)
        partial = self.path.with_suffix(".partial")
        partial.write_text(body + "\n", encoding="utf-8")
        os.replace(partial, self.path)


@dataclass
class ChunkReport:
    """What one chunk did. ``spent`` counts every call, also one that failed.

    ``answers`` holds the recorded effort and model of each call that gave an answer or was refused for one of them.
    """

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
    answers: list[tuple[str | None, str | None]] = field(default_factory=list)
    reasoning_leaks: int = 0
    leak_kinds: list[str] = field(default_factory=list)  # what was found, without its text
    answers_out_of_form: int = 0


@dataclass
class RunReport:
    """The result of a run. ``status`` is COMPLETE only when every document has a checked narrative."""

    status: str
    narratives: dict[str, dict[str, Any]]
    provenance: dict[str, dict[str, Any]]
    cache_hits: dict[str, str]
    chunks: list[ChunkReport]
    missing: dict[str, list[str]]
    spent: Usage
    seconds: float

    @property
    def reasoning_leaks(self) -> int:
        return sum(chunk.reasoning_leaks for chunk in self.chunks)

    @property
    def answers_out_of_form(self) -> int:
        return sum(chunk.answers_out_of_form for chunk in self.chunks)

    @property
    def exit_code(self) -> int:
        return EXIT_CODES[self.status]


class Caller:
    """Makes the calls of one run. Every call goes through the run ledger, and one stop ends them all."""

    def __init__(self, ledger: RunLedger, transport: Transport = _no_live_call, *, sleep: Callable[[float], None] = time.sleep,
                 jitter: Callable[[], float] = random.random) -> None:
        self.ledger, self.transport, self._sleep, self._jitter = ledger, transport, sleep, jitter
        self.stopped = ""
        self._failed_in_a_row = 0  # over all chunks, without the failures that cost nothing
        self._lock = threading.Lock()

    def halt(self, status: str) -> None:
        """Stop the run. A refusal replaces another reason, because waiting does not mend it."""
        with self._lock:
            self.stopped = status if status == REFUSED else self.stopped or status

    def _reserve(self) -> bool:
        """Open a call, unless the run has stopped. No stop can come between the two."""
        with self._lock:
            if not self.stopped and not self.ledger.open_call():
                self.stopped = CAP_REACHED
            return not self.stopped

    def _too_many_failures(self, failure: str, usage: Usage) -> bool:
        """Count the failures since the last answer. A fifth one stops the run, also when each hit another chunk.

        A refusal for a rate limit counts when the call cost something. One that is free is waited out.
        """
        with self._lock:
            if failure == guards.TRANSIENT or failure and usage.tokens:
                self._failed_in_a_row += 1
            elif not failure:
                self._failed_in_a_row = 0
            return self._failed_in_a_row > len(guards.BACKOFF_SECONDS)

    @staticmethod
    def _cost(result: CallResult, prompt_characters: int) -> Usage:
        """Return what a checked call costs."""
        if result.usage is not None:
            return result.usage
        if result.failure and result.ran:  # the model worked, and nobody knows for how long
            return guards.CUT_OFF_CALL
        if result.failure in (guards.RATE_LIMITED, guards.WINDOW_EXHAUSTED, guards.FATAL):
            return Usage()  # the service refused the call before the model ran
        return guards.estimated_usage(prompt_characters, len(result.text))

    @staticmethod
    def _checked(result: CallResult) -> tuple[CallResult, bool]:
        """Refuse a call of another effort or model. Tell too whether its effort and model are those of an answer.

        A call that failed before the model answered names no model, and that says nothing about the author.
        """
        refused = guards.answer_refusal(result.effort, result.resolved_model_id, bool(result.failure))
        if refused:
            return replace(result, failure=guards.FATAL, message=refused, ran=True), True
        return result, not result.failure

    def call(self, prompt: str, report: ChunkReport) -> CallResult | None:
        """Make one call and wait out transient failures. They never change the prompt."""
        failures = 0
        if not leaves_room(prompt):
            report.stopped = "the prompt leaves too little room for an answer"
            return None
        while True:
            if not self._reserve():
                report.stopped = f"the run stopped ({self.stopped})"
                return None
            usage = guards.CUT_OFF_CALL  # what the call costs if the transport raises
            try:
                timeout = max(1, min(guards.CALL_TIMEOUT_SECONDS, int(self.ledger.seconds_left())))
                result, answered = self._checked(self.transport(prompt, timeout))
                usage = self._cost(result, len(prompt))
            except BaseException:
                self.halt(REFUSED)
                raise
            finally:
                self.ledger.close_call(usage)
                report.spent = report.spent.plus(usage)
                report.calls += 1
            report.warned = report.warned or guards.chunk_state(report.spent) != "OK"
            if answered:
                report.answers.append((result.effort, result.resolved_model_id))
            too_many = self._too_many_failures(result.failure, usage)
            if result.failure == guards.FATAL:  # first, because waiting does not mend it
                self.halt(REFUSED)
                continue
            if too_many:
                self.halt(RESUME_LATER)
                continue
            if not result.failure:
                return result
            if result.failure == guards.WINDOW_EXHAUSTED:
                self.halt(RESUME_LATER)
                continue
            failures += 1
            report.transient_failures += 1
            wait = guards.backoff_seconds(failures, guards.retry_after_seconds(result.message), self._jitter())
            if wait is None:  # four waits did not help, so the next chunk would not fare better
                self.halt(RESUME_LATER)
                continue
            if guards.chunk_state(report.spent) == "STOP":
                report.stopped = "the chunk used its allowance"
                return None
            if wait >= self.ledger.seconds_left():
                self.halt(RESUME_LATER if result.failure == guards.RATE_LIMITED else CAP_REACHED)
                continue
            self._sleep(wait)


def refused_briefs(docs: Sequence[Mapping[str, Any]]) -> dict[str, list[str]]:
    """Return what is wrong with each brief that may not be sent."""
    ids = [str(doc.get("artifact_id")) for doc in docs]
    found = {name: problems for name, doc in zip(ids, docs) if (problems := brief_problems(doc))}
    return {**found, **{name: ["the artifact_id occurs twice"] for name in ids if ids.count(name) > 1}}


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
        require_version(version)
        self.store, self.caller, self.ledger, self.version, self.model = store, caller, caller.ledger, version, model
        self.workers, self.invalidate_cli_drift, self._now = workers, invalidate_cli_drift, now

    def header(self, doc: Mapping[str, Any], resolved: str | None = None) -> dict[str, Any]:
        """Return the eight provenance fields of a document written now."""
        return provenance_header(self.version, PROMPT_TEMPLATE_VERSION, facts_sha256(doc), resolved)

    def cached(self, doc: Mapping[str, Any]) -> tuple[str, dict[str, Any] | None]:
        """Return the cache verdict and the entry. An entry that fails today's checks is a miss."""
        wanted = self.header(doc)  # it names no model that answered, because no call was made
        entry = self.store.read(doc["artifact_id"], wanted["facts_sha256"])
        verdict = guards.cache_verdict(entry, doc["artifact_id"], wanted, invalidate_cli_drift=self.invalidate_cli_drift)
        if verdict == guards.MISS:
            return verdict, None
        return (verdict, entry) if narrative_problems(doc, entry["narrative"]) == [] else (guards.MISS, None)

    def run(self, docs: Sequence[Mapping[str, Any]]) -> RunReport:
        """Author every document that the cache does not hold."""
        refused, ids = refused_briefs(docs), [str(doc.get("artifact_id")) for doc in docs]
        if refused:
            return RunReport(REFUSED, {}, {}, {}, [], refused, self.ledger.spent, self.ledger.seconds())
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
        return RunReport(status, narratives, provenance, hits, chunks, missing, self.ledger.spent,
                         self.ledger.seconds())

    @staticmethod
    def _chunks(docs: Sequence[Mapping[str, Any]]) -> list[tuple[str, list[Mapping[str, Any]]]]:
        """Group by cutoff batch, so no prompt mixes two cutoffs, and cut each group into chunks."""
        batches: dict[str, list[Mapping[str, Any]]] = {}
        for doc in docs:
            batches.setdefault(f"{doc['batch_key']} at {doc['timestamps']['authored_at']}", []).append(doc)
        return [(f"{key} #{start // guards.CHUNK_SIZE + 1}", batches[key][start:start + guards.CHUNK_SIZE])
                for key in sorted(batches) for start in range(0, len(batches[key]), guards.CHUNK_SIZE)]

    def _chunk(self, key: str, docs: list[Mapping[str, Any]]) -> tuple[ChunkReport, dict[str, Any]]:
        report, done = ChunkReport(key), {}
        remaining, note, began = list(docs), "", self.ledger.seconds()
        for attempt in range(1, guards.MAX_CONTENT_ATTEMPTS + 1):
            # The last attempt asks for each failing document alone.
            groups = [[doc] for doc in remaining] if attempt == guards.MAX_CONTENT_ATTEMPTS else [remaining]
            report.content_attempts, left = attempt, []
            for group in groups:
                if report.stopped or guards.chunk_state(report.spent) == "STOP":
                    report.stopped = report.stopped or "the chunk used its allowance"
                    left += group
                    continue
                result = self.caller.call(build_prompt(group, note), report)
                if result is None:
                    left += group
                    continue
                left += self._read(group, result, report, done, docs)
            remaining = left
            if not remaining or report.stopped:
                break
            note = corrective_note({doc["artifact_id"]: report.problems[doc["artifact_id"]] for doc in remaining}, docs)
            report.corrective_notes.append(note)
        for doc in remaining:
            report.problems.setdefault(doc["artifact_id"], [report.stopped or "no checked answer"])
        report.seconds = self.ledger.seconds() - began
        return report, done

    def _read(self, group: list[Mapping[str, Any]], result: CallResult, report: ChunkReport,
              done: dict[str, Any], chunk: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
        """Check the answer for each document and keep the good ones. Return the documents that failed.

        The report names what is wrong without anything that a document of the chunk may not know.
        """
        try:
            answer = answer_object(result.text)
        except ValueError as exc:
            answer, unread = {}, [f"the answer is no JSON object ({exc})"]
        else:
            unread = []
        asked = {doc["artifact_id"] for doc in group}
        leaked = reasoning_leaks(result.text, result.reasoning)
        report.reasoning_leaks += bool(leaked)
        report.leak_kinds += leaked
        report.answers_out_of_form += bool(unread) or not in_form(answer, dict.fromkeys(asked, NARRATIVE_FORM))
        failed = []
        for doc in group:
            name = doc["artifact_id"]
            given = answer.get(name)
            narrative, problems = read_narrative(doc, given) if name in answer else ({}, unread or ["the answer has no object for it"])
            if set(answer) - asked:
                problems.append("the answer holds a key that nobody asked for")
            if leaked and THINKING not in problems:
                problems.append(THINKING)
            if problems:
                report.problems[name] = fit_to_tell(problems, chunk)
                failed.append(doc)
                continue
            report.problems.pop(name, None)
            header = self.header(doc, result.resolved_model_id)
            self.store.write(name, header, narrative, self._now().strftime("%Y-%m-%dT%H:%M:%SZ"))
            done[name] = (narrative, header)
        return failed


# --- the hidden evaluation ledger -----------------------------------------------------------------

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
        if not all(type(row[key]) is str and row[key].strip() for row in rows for key in keys if key not in _ARTIFACT_LISTS):
            found.append(f"{name} has a field without text")
        for key in _ARTIFACT_LISTS:
            if key in keys and not all(isinstance(row[key], list) and row[key] and all(type(item) is str for item in row[key])
                                       and set(row[key]) <= set(artifact_ids) for row in rows):
                found.append(f"{name} names an artifact that is not in the run")
    if not found and sorted(row["decision_id"] for row in answer["decisions_hidden"]) != sorted(decision_ids):
        found.append("decisions_hidden does not hold each decision once")
    return found


def hidden_context_problems(context: Any, decision_ids: Any, artifact_ids: Sequence[str]) -> list[str]:
    """Check what the hidden ledger is asked from, before any call is paid. No message repeats what the context says."""
    if type(decision_ids) is not list or not decision_ids or not all(type(name) is str and name.strip() for name in decision_ids) \
            or len(set(decision_ids)) != len(decision_ids):
        return ["decision_ids is no list of different texts"]
    if not isinstance(context, (Mapping, list)) or not context:
        return ["the timeline is empty or of another type"]
    try:
        prompt = ledger_prompt(context, decision_ids, artifact_ids)
    except (TypeError, ValueError):
        return ["the timeline cannot be written as JSON"]
    return [] if leaves_room(prompt) else ["the timeline is too long for one call"]


def ledger_prompt(context: Any, decision_ids: Sequence[str], artifact_ids: Sequence[str]) -> str:
    """Write the prompt of the hidden ledger."""
    shape = {name: [dict.fromkeys(keys, "...")] for name, keys in _LEDGER_KEYS.items()}
    return "\n\n".join([
        "Write a restricted evaluation ledger for a synthetic refinery company from the timeline below.",
        f"Return one JSON object of this form and nothing else: {json.dumps(shape)}",
        "`decisions_hidden` holds each id of `decision_ids` once. `artifact_ids` and `expected_evidence_artifacts` are lists that "
        "name only ids of `artifact_ids`. Give two contradictions and two questions. Use plain ASCII punctuation.",
        json.dumps({"decision_ids": list(decision_ids), "artifact_ids": list(artifact_ids), "timeline": context}, indent=1,
                   sort_keys=True, allow_nan=False),
    ])


def author_hidden_ledger(caller: Caller, store: CacheStore, *, version: str, context: Any,
                         decision_ids: Sequence[str], artifact_ids: Sequence[str], run_id: str) -> ChunkReport:
    """Ask for the hidden ledger of one run and write it to the hidden cache only.

    ``context`` may hold Hidden Truth. The report holds counts and named problems and none of the text.
    """
    if store.kind != HIDDEN:
        raise AuthoringError("The hidden ledger goes to the hidden cache only")
    require_version(version)
    if type(run_id) is not str or not SAFE_ID.fullmatch(run_id):
        raise AuthoringError("The run_id is no safe file name")
    problems = hidden_context_problems(context, decision_ids, artifact_ids)
    if problems:
        raise AuthoringError("The hidden context is not usable: " + "; ".join(problems))
    facts = canonical_json_sha256({"prompt_template_version": LEDGER_TEMPLATE_VERSION, "context": context,
                                   "decision_ids": list(decision_ids), "artifact_ids": list(artifact_ids)})
    prompt = ledger_prompt(context, decision_ids, artifact_ids)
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
            answer = answer_object(result.text)
        except ValueError:
            answer = None
        problems = ledger_problems(answer, decision_ids, artifact_ids)
        report.answers_out_of_form += not in_form(answer, _LEDGER_FORM)
        if leaked := reasoning_leaks(result.text, result.reasoning):
            report.reasoning_leaks += 1
            report.leak_kinds += leaked
            problems.append(THINKING)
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
