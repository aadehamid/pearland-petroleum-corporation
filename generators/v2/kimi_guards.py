"""Pure rules for the Kimi author of World Model v2: models, caps, retries, cache headers and provenance.

Decisions: ADR-0095 (caps, retry limits, eight provenance fields, blocked aliases, cache rules) and
ADR-0102 (Kimi 3.1 Pro is the author and no fallback model is named). ADR-0104 raises the dollar cap of
the full run and allows the subscription login only. Property ID: ``WM2-KIMI-01``.

Nothing here reads a clock, a file or the network. Money is a whole number of nano-dollars, so a cap
is compared exactly. The dollar figures are API-equivalent prices, because the Kimi Code CLI bills a
subscription and prints no invoice.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

AUTHOR_ALIAS = "kimi-code/k3.1-pro"
AUTHOR_EFFORT = "high"
# The names the CLI records for the author: its alias, and the name the service uses.
AUTHOR_NAMES = (AUTHOR_ALIAS, "k3.1-pro")
# Aliases a run may never name, each with the reason ADR-0095 or issue 236 gives.
BLOCKED_ALIASES: Mapping[str, str] = {
    "kimi-code/k3": "a retiring model",
    "kimi-code/k3-256k": "a retiring model",
    "kimi-code/k3.1-pro-highspeed": "a highspeed alias at twice the quota",
    "kimi-code/kimi-for-coding-highspeed": "a highspeed alias at twice the quota",
    "kimi-k2.8-preview": "a gateway slug and no alias of the CLI",
}

NANOS_PER_DOLLAR = 1_000_000_000
# API-equivalent price of kimi-k3.1-pro in nano-dollars per token as
# docs/research/kimi-v2-authoring-cost.md gives them on the branch research/kimi-v2-authoring-cost, commit 1685573.
# That note takes them from the provider's documentation summary and from price trackers.
PRICE_INPUT, PRICE_CACHED_INPUT, PRICE_OUTPUT = 2_000, 200, 10_000

CHUNK_SIZE = 3
WAVE_CHUNKS = 40
MAX_WORKERS = 4
MAX_WORKERS_WITH_FLAG = 12
MAX_CONTENT_ATTEMPTS = 3
CALL_TIMEOUT_SECONDS = 420
BACKOFF_SECONDS = (15, 30, 60, 120)
CHARS_PER_TOKEN_TENTHS = 32
ASSUMED_THINKING_TOKENS = 9_000
CLI_PROMPT_TOKENS = 2_000  # reserve for what the CLI adds to a prompt; an assumption the pilot measures

PROVENANCE_FIELDS = (
    "requested_model_alias", "resolved_model_id", "fallback_used", "fallback_reason",
    "cli_version", "effective_effort", "prompt_template_version", "facts_sha256",
)

HIT, CLI_DRIFT, MISS = "HIT", "HIT_WITH_OLDER_CLI", "MISS"
RATE_LIMITED, WINDOW_EXHAUSTED, TRANSIENT, FATAL = "RATE_LIMITED", "WINDOW_EXHAUSTED", "TRANSIENT", "FATAL"

_SHA256 = re.compile(r"[0-9a-f]{64}", re.ASCII)


class ModelRefused(ValueError):
    """The run names a model that may not write an artifact."""


def require_author(alias: Any) -> str:
    """Return the alias when it is the author. Every other name is refused, because no fallback is named."""
    if type(alias) is str and alias == AUTHOR_ALIAS:
        return alias
    reason = BLOCKED_ALIASES.get(alias, "not the author") if type(alias) is str else "no text"
    raise ModelRefused(f"{alias!r} is {reason}. ADR-0102 names {AUTHOR_ALIAS} and no fallback.")


def is_author_model(name: Any) -> bool:
    """Tell whether a model name the CLI recorded is the author. A name that was not recorded is not."""
    return type(name) is str and name in AUTHOR_NAMES


@dataclass(frozen=True)
class Usage:
    """Tokens of one or more calls. ``measured`` is false when any part was estimated."""

    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    measured: bool = True

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.cached_tokens + self.output_tokens

    @property
    def nanos(self) -> int:
        return self.input_tokens * PRICE_INPUT + self.cached_tokens * PRICE_CACHED_INPUT + self.output_tokens * PRICE_OUTPUT

    def plus(self, other: "Usage") -> "Usage":
        return Usage(self.input_tokens + other.input_tokens, self.cached_tokens + other.cached_tokens,
                     self.output_tokens + other.output_tokens, self.measured and other.measured)


@dataclass(frozen=True)
class Caps:
    """Hard limits of one run. A run starts no call that could take it past one of them."""

    name: str
    artifacts: int
    tokens: int
    nanos: int
    seconds: int


FULL_RUN = Caps("full", 750, 8_500_000, 46 * NANOS_PER_DOLLAR, 240 * 60)
INCREMENTAL_RUN = Caps("incremental", 100, 1_000_000, 3 * NANOS_PER_DOLLAR, 30 * 60)
PILOT_RUN = Caps("pilot", 12, 300_000, 1 * NANOS_PER_DOLLAR, 15 * 60)
CHUNK_TOKENS, CHUNK_NANOS = 35_000, 150_000_000
CHUNK_WARN_TOKENS, CHUNK_WARN_NANOS = 20_000, 80_000_000
# What a call is charged when nobody knows its tokens: exactly the chunk allowance that was reserved for it.
CUT_OFF_CALL = Usage(25_000, 0, 10_000, False)


def tokens_of(characters: int) -> int:
    """Estimate tokens at 3.2 characters a token, rounded up."""
    if type(characters) is not int or characters < 0:
        raise ValueError("A character count is a whole number and not negative")
    return -(-characters * 10 // CHARS_PER_TOKEN_TENTHS)


def estimated_usage(prompt_characters: int, output_characters: int) -> Usage:
    """Return the conservative estimate used when the CLI reports no tokens."""
    return Usage(tokens_of(prompt_characters), 0, tokens_of(output_characters) + ASSUMED_THINKING_TOKENS, False)


def usage_is_sound(usage: Usage) -> bool:
    """Tell whether every token count is a whole number and not negative, and ``measured`` a yes or a no."""
    counts = (usage.input_tokens, usage.cached_tokens, usage.output_tokens)
    return all(type(count) is int and count >= 0 for count in counts) and type(usage.measured) is bool


def cut_off_usage(seen: Usage | None) -> Usage:
    """Return the charge of a call that was cut off. ``seen`` is what it had reported by then, which is a part at most.

    The charge covers the reserved tokens and the reserved cost, each for itself.
    """
    if seen is None or (seen.tokens <= CUT_OFF_CALL.tokens and seen.nanos <= CUT_OFF_CALL.nanos):
        return CUT_OFF_CALL
    return Usage(max(seen.input_tokens, CUT_OFF_CALL.input_tokens), seen.cached_tokens,
                 max(seen.output_tokens, CUT_OFF_CALL.output_tokens), False)


def answer_refusal(effort: Any, model: Any, failed: bool) -> str:
    """Return why a call may not count, or an empty text.

    An answer needs the author's effort and model on record. A failed call may lack them, but not name others.
    """
    if effort != AUTHOR_EFFORT and not (failed and effort is None):
        return "the call ran at another effort" if effort else "the effort of the call was not recorded"
    if not is_author_model(model) and not (failed and model is None):
        return "another model answered the call" if model else "the model of the call was not recorded"
    return ""


def output_limit(prompt_characters: int) -> int:
    """Return the most output tokens a call may use, so that it stays inside its chunk allowance."""
    given = tokens_of(prompt_characters) + CLI_PROMPT_TOKENS
    return max(0, min(CHUNK_TOKENS - given, (CHUNK_NANOS - given * PRICE_INPUT) // PRICE_OUTPUT))


def may_start_call(spent: Usage, calls_in_flight: int, elapsed_seconds: float, caps: Caps) -> bool:
    """Return whether one more call fits when every call in flight uses its whole chunk allowance."""
    if type(calls_in_flight) is not int or calls_in_flight < 0 or not usage_is_sound(spent):
        return False
    if type(elapsed_seconds) not in (int, float) or not math.isfinite(elapsed_seconds):
        return False
    calls = calls_in_flight + 1
    return (spent.tokens + calls * CHUNK_TOKENS <= caps.tokens and spent.nanos + calls * CHUNK_NANOS <= caps.nanos
            and 0 <= elapsed_seconds < caps.seconds)


def chunk_state(spent: Usage) -> str:
    """Return ``STOP`` when a chunk has used its allowance, ``WARN`` when it is near it, else ``OK``."""
    if spent.tokens >= CHUNK_TOKENS or spent.nanos >= CHUNK_NANOS:
        return "STOP"
    return "WARN" if spent.tokens >= CHUNK_WARN_TOKENS or spent.nanos >= CHUNK_WARN_NANOS else "OK"


def scaled_up(measured: int, pilot: int, bulk: int) -> int:
    """Scale a measured total to the bulk run and round up."""
    if any(type(value) is not int for value in (measured, pilot, bulk)) or measured < 0 or pilot < 1 or bulk < 0:
        raise ValueError("Totals are whole numbers and the pilot holds at least one document")
    return -(-measured * bulk // pilot)


def bulk_fits(tokens: int, nanos: int, seconds: int, caps: Caps) -> bool:
    """Tell whether the extrapolated totals stay inside all three caps."""
    return 0 <= tokens <= caps.tokens and 0 <= nanos <= caps.nanos and 0 <= seconds <= caps.seconds


def workers_allowed(workers: Any, raised_by_flag: bool) -> bool:
    """Four workers are the default limit. The flag raises it to twelve."""
    limit = MAX_WORKERS_WITH_FLAG if raised_by_flag is True else MAX_WORKERS
    return type(workers) is int and 1 <= workers <= limit


def backoff_seconds(failures: int, retry_after: float | None, jitter: float) -> float | None:
    """Return the wait before the next try after ``failures`` transient failures in a row, or None to stop.

    Four retries are allowed. The server's Retry-After counts when it is longer than the step.
    ``jitter`` lies in [0, 1) and adds up to a tenth of the step.
    """
    if type(failures) is not int or failures < 1:
        raise ValueError("Count at least one failure")
    if not 0 <= jitter < 1:
        raise ValueError("The jitter lies in [0, 1)")
    if failures > len(BACKOFF_SECONDS):
        return None
    step = float(BACKOFF_SECONDS[failures - 1])
    asked = float(retry_after) if retry_after is not None and math.isfinite(retry_after) and retry_after > 0 else 0.0
    return max(step, asked) + step * jitter / 10


# Variables that give the CLI an API key or send it to another service, and settings that hold a key.
_OTHER_ACCESS = re.compile(r"^(KIMI|MOONSHOT)_(.*_)?(API_KEY|BASE_URL|OAUTH_HOST)$", re.I)
_KEY_SETTING = re.compile(r"api_?key|^env$|header", re.I)
SUBSCRIPTION_URL = "https://api.kimi.com/coding/v1"
_PAYMENT = re.compile(r"\b402\b|payment required|insufficient (account )?balance|(insufficient|not enough|out of|no) credits?\b|"
                      r"\bapi[ _-]?key", re.I)
_WINDOW = re.compile(r"(5|five)[- ]?h(ou)?r|usage (limit|window)|quota|membership", re.I)
_RATE = re.compile(r"\b429\b|rate.?limit|too many requests|overloaded", re.I)
_FATAL = re.compile(r"\b40[13]\b|unauthori[sz]ed|not logged in|login required|unknown model|model .{0,60}not (found|configured)|"
                    r"unknown option|invalid config", re.I)
_RETRY_AFTER = re.compile(r"retry[- ]after[\"']?\s*[:=]?\s*([0-9]+(?:\.[0-9]+)?)", re.I)


def _entry(table: Any, name: Any) -> Mapping[str, Any]:
    """Return the settings a table holds under a name, or an empty mapping."""
    found = table.get(name) if isinstance(table, Mapping) and isinstance(name, str) else None
    return found if isinstance(found, Mapping) else {}


def paid_access(names: Iterable[str], config: Mapping[str, Any]) -> str | None:
    """Return why a live call would not use the subscription login (ADR-0104), or None when it would.

    ``names`` are the names of the environment variables, and ``config`` is the settings file of the CLI.
    The reason holds names of settings and never a value.
    """
    if found := sorted(name for name in names if _OTHER_ACCESS.search(name)):
        return f"{', '.join(found)} is set"
    model = _entry(config.get("models"), AUTHOR_ALIAS)
    provider = _entry(config.get("providers"), model.get("provider"))
    if found := sorted(name for part in (model, provider) for name, value in part.items() if value and _KEY_SETTING.search(name)):
        return f"the settings of the CLI hold {', '.join(found)} for {AUTHOR_ALIAS}"
    if not _entry(provider, "oauth"):
        return f"the settings of the CLI hold no subscription login for {AUTHOR_ALIAS}"
    if provider.get("base_url") != SUBSCRIPTION_URL or model.get("base_url"):
        return f"the settings of the CLI send {AUTHOR_ALIAS} to another service"
    return None


def failure_class(message: str, timed_out: bool) -> str:
    """Sort a failed call. A call that asks for a payment or an API key and an exhausted usage window stop the run.

    An unknown error is tried again.
    """
    if timed_out:
        return TRANSIENT
    if _PAYMENT.search(message):
        return FATAL
    if _WINDOW.search(message):
        return WINDOW_EXHAUSTED
    if _RATE.search(message):
        return RATE_LIMITED
    return FATAL if _FATAL.search(message) else TRANSIENT


def retry_after_seconds(message: str) -> float | None:
    """Return the Retry-After value a failure message names, if any."""
    found = _RETRY_AFTER.search(message)
    return float(found.group(1)) if found else None


def provenance_problems(record: Any) -> list[str]:
    """Return what is wrong with the eight provenance fields. An empty list means they are complete."""
    if not isinstance(record, Mapping):
        return ["the provenance is no mapping"]
    found = [f"{name} is missing" for name in PROVENANCE_FIELDS if name not in record]
    found += [f"{name} is no provenance field" for name in record if name not in PROVENANCE_FIELDS]
    if found:
        return found
    if record["requested_model_alias"] != AUTHOR_ALIAS:
        found.append("requested_model_alias is not the author")
    if not is_author_model(record["resolved_model_id"]):
        found.append("resolved_model_id is not the author")
    if record["fallback_used"] is not False or record["fallback_reason"] is not None:
        found.append("a fallback was used, and none is named")
    for name in ("cli_version", "prompt_template_version"):
        if not is_text(record[name]):
            found.append(f"{name} is no text")
    if record["effective_effort"] != AUTHOR_EFFORT:
        found.append(f"effective_effort is not {AUTHOR_EFFORT}")
    if type(record["facts_sha256"]) is not str or not _SHA256.fullmatch(record["facts_sha256"]):
        found.append("facts_sha256 is no SHA-256")
    return found


def is_text(value: Any) -> bool:
    return type(value) is str and value != "" and value == value.strip()


def cache_verdict(entry: Any, artifact_id: str, wanted: Mapping[str, Any], *, invalidate_cli_drift: bool = False) -> str:
    """Compare the header of a cache entry with what the run would write now.

    A change of the facts, the prompt, the effort or the alias is a miss. A newer CLI alone keeps the
    entry with its first provenance, unless ``invalidate_cli_drift`` is set. ``wanted`` names no resolved
    model, because no call was made yet, and the model of the entry must be the author.
    """
    if not isinstance(entry, Mapping) or entry.get("artifact_id") != artifact_id:
        return MISS
    header = entry.get("provenance")
    if provenance_problems(header):
        return MISS
    if any(header[name] != wanted.get(name) for name in
           ("requested_model_alias", "effective_effort", "prompt_template_version", "facts_sha256", "fallback_used")):
        return MISS
    if header["cli_version"] == wanted.get("cli_version"):
        return HIT
    return MISS if invalidate_cli_drift else CLI_DRIFT
