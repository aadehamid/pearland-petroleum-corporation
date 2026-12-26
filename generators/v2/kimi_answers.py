"""The brief, the prompt and the checks of an answer of the World Model v2 Kimi author.

Decisions: ADR-0095, ADR-0102. Property ID: ``WM2-KIMI-01``. Nothing here reads a clock, a file or the network.

A document brief has the shape of the PPC-018 catalog. Its ``knowledge_state`` holds only what the
author could know at the cutoff. ``validation_guards`` holds what the text must not say
(``forbidden_future_tokens``, ``forbidden_future_numbers``) and the facts it must cite
(``required_fact_keys``). The guards are never sent to the model, and no message about an answer repeats them.

What the checks cannot see: a number of the brief used for another quantity, a number spelled in words,
a fact that is cited and denied in the same text, and a short line of thinking that reads like the document.
"""
from __future__ import annotations

import json
import re
from decimal import Decimal
from typing import Any, Iterable, Mapping, Sequence

from generators import ppc018_kimi_author as v1
from generators.ppc018_world_alignment import canonical_json_sha256
from generators.v2 import kimi_guards as guards

PROMPT_TEMPLATE_VERSION = "wm2-kimi-prompt-v1.0"
DIALOGUE_FORMATS = ("eml", "vtt", "chat_json")
SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}", re.ASCII)

HIDDEN_MARKER = "it holds a hidden marker"
NOT_IN_THE_BRIEF = "it states something that is not in the brief"
THINKING = "the answer holds thinking text"

_DATE = re.compile(r"(?<![0-9A-Za-z_-])([0-9]{4})-([0-9]{2})-([0-9]{2})"
                   r"(?:[T ]([0-9]{2}):([0-9]{2})(?::([0-9]{2})(?:\.[0-9]+)?)?Z?)?(?![0-9A-Za-z])")
_JOINED = r"[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*"
# A name such as TK-301 or REFA.DHT.FI_5101.PV, or one that starts with digits, such as 510-P-0412.
_NAME = re.compile(rf"(?<![0-9A-Za-z_-])(?:(?=[A-Za-z]){_JOINED}|[0-9][A-Za-z0-9]*(?:[-_][A-Za-z0-9]+)+)(?:\.{_JOINED})*")
_WORDS_AFTER = re.compile(r"(?:[-_][A-Za-z]?[a-z]{2,})+$")
_SIGN = re.compile(r"(?:(?<![0-9A-Za-z_)%])-|\b(?:minus|negative) )(?=\$?[0-9.])", re.I)
_NUMBER = re.compile(r"(?:(?:(?<![0-9A-Za-z_)%])([-+])|\b(minus |negative ))\$?)?"
                     r"((?:[0-9]{1,3}(?:,[0-9]{3})+(?![0-9])|[0-9]+)(?:\.[0-9]+)?|\.[0-9]+)"
                     r"([eE][-+]?[0-9]{1,3}(?![0-9A-Za-z]))?", re.I)
_MARKS = re.compile(r"reasoning_content|</?think(?:ing)?>", re.I)
_PROMPT_WORDS = re.compile(r"\b(?:as_of_cutoff\w*|facts_to_cite|structured_facts|stale_or_disputed_note|needs_dialogue_or_thread|"
                           r"table_rows\w*|artifact_id)\b", re.I)
_THINKING_ALOUD = r"i should|i must|i will|i'll|i need to|let me|let's|we should|we need to|the user|the brief|the prompt"
_PLANNING = re.compile(rf"\b(?:{_THINKING_ALOUD}|the answer|json)\b", re.I)
_ALOUD = re.compile(rf"\b(?:{_THINKING_ALOUD})\b", re.I)
_FENCE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.I | re.S)
_PLAIN = str.maketrans({"\u2014": " - ", "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2212": "-", "\u2018": "'", "\u2019": "'",
                        "\u201c": '"', "\u201d": '"', "\u2026": "...", "\u00a0": " ", "\u202f": " ", "\u2009": " "})

_LISTS = {"body_paragraphs": 2, "bullet_points": 2, "open_questions_or_uncertainties": 1}  # the fewest entries of each
_NARRATIVE_KEYS = {"summary", "dialogue_or_thread", *_LISTS}
_TURN_TEXTS = ("speaker_role", "speaker_name", "text")


# --- the brief and the prompt ---------------------------------------------------------------------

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


def build_prompt(docs: Sequence[Mapping[str, Any]], corrective_note: str = "") -> str:
    """Write the prompt of one chunk. The caller puts documents of one cutoff batch in it."""
    parts = [
        "Write realistic workplace documents for Pearland Petroleum Corporation (PPC), a fictional US Gulf Coast refinery "
        "of 180,000 bbl/day. All of it is synthetic.",
        "RULES:",
        "1. Write only what the author could know at `as_of_cutoff_utc`. Never predict or mention a later event, assay, "
        "release or month-end figure.",
        "2. Use only numbers and identifiers that stand in the brief, written exactly as given and with their sign. Do not round, "
        "convert, add up or compare numbers. Put a space between a number and its unit. Spell out any other count in words.",
        "3. State the value of every key listed in `facts_to_cite`, written exactly as given.",
        "4. Match the voice of `author_role`, `artifact_type` and `file_format`.",
        "5. If `stale_or_disputed_note` is not null, let the author hold that view.",
        "6. Do not mention prompts, tests, benchmarks or evaluation.",
        "7. Use plain ASCII punctuation, with straight quotes and hyphens.",
        "8. Return one JSON object whose keys are the exact `artifact_id` values below, and nothing else.",
        'Each value has exactly this form: {"summary": "2-3 sentences", "body_paragraphs": ["3-4 sentences", "3-4 sentences"], '
        '"bullet_points": ["...", "...", "..."], "dialogue_or_thread": [{"speaker_role": "...", "speaker_name": "...", '
        '"offset_min": 0, "text": "..."}], "open_questions_or_uncertainties": ["...", "..."]}',
        "Give 3 to 4 turns in `dialogue_or_thread` when `needs_dialogue_or_thread` is true, else an empty list.",
    ]
    if corrective_note:
        parts.append(f"CORRECT THIS FROM THE LAST ANSWER: {corrective_note}")
    parts += ["DOCUMENTS:", json.dumps([prompt_spec(doc) for doc in docs], indent=1, sort_keys=True, allow_nan=False)]
    return "\n\n".join(parts)


def leaves_room(prompt: str) -> bool:
    """Tell whether a call with this prompt may still think and answer inside its allowance."""
    return guards.output_limit(len(prompt)) >= guards.ASSUMED_THINKING_TOKENS


# --- numbers, identifiers and text ----------------------------------------------------------------

def strings(value: Any) -> Iterable[str]:
    """Return every key and every value inside a value as text. True, false and null show nothing."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            yield str(key)
            yield from strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from strings(item)
    elif value is not None and not isinstance(value, bool):
        yield str(value)


def _keys(value: Any) -> Iterable[str]:
    if isinstance(value, Mapping):
        yield from map(str, value)
        for item in value.values():
            yield from _keys(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _keys(item)


def _dates_as_numbers(text: str) -> str:
    return _DATE.sub(lambda found: " " + " ".join(part for part in found.groups() if part) + " ", text)


def _numbers(text: str) -> set[Decimal]:
    found = set()
    for sign, word, digits, power in _NUMBER.findall(text):
        value = Decimal(digits.replace(",", "") + power)
        found.add(value.copy_negate() if sign == "-" or word else value)
    return found


def _identifier(name: str) -> str:
    """Return the identifier in a name, or an empty text. A plain word after it, as in TK-301-related, is not part of it.

    A name that starts with a digit counts when it has a capital letter or more digits after its letters. So 510-P-0412
    is an identifier, and 24-hour is a number with a word.
    """
    name = _WORDS_AFTER.sub("", name)
    if not re.search("[0-9]", name) or not re.search("[A-Za-z]", name):
        return ""
    return name if name[0].isalpha() or re.search("[A-Z]|[a-z].*[0-9]", name) else ""


def numbers_in(text: str) -> set[Decimal]:
    """Return the numbers a text states, each with its sign. A digit of an identifier such as TK-301 is no number."""
    return _numbers(_NAME.sub(lambda found: " " if _identifier(found[0]) else found[0], _dates_as_numbers(text)))


def identifiers_in(text: str) -> set[str]:
    """Return the identifiers of a text in small letters."""
    return {name.lower() for found in _NAME.findall(_DATE.sub(" ", text)) if (name := _identifier(found))}


def _parts_of(names: Iterable[str]) -> set[str]:
    """Return the names and each run of their parts between dots, so FI_5101.PV stands for REFA.DHT.FI_5101.PV."""
    split = [name.split(".") for name in names]
    return {".".join(parts[start:end]) for parts in split for start in range(len(parts)) for end in range(start + 1, len(parts) + 1)}


def _flat(text: str) -> str:
    return " ".join(re.split(r"[\s_-]+", text.casefold())).strip()


def _states(text: str, value: str) -> bool:
    """Tell whether a text holds a value word for word, with the sign of a number in front of it."""
    text, value = (_flat(_SIGN.sub(" minus ", tidy(given))) for given in (text, value))
    return re.search(rf"(?<![0-9a-z])(?<!minus ){re.escape(value)}(?![0-9a-z])", text) is not None


def _odd_characters(text: str, known: str) -> bool:
    """Tell whether a text holds a digit, dash, space or sign outside ASCII that the brief does not hold."""
    return any(not mark.isascii() and mark != "\u00b0" and (mark.isnumeric() or not mark.isalpha()) for mark in set(text) - set(known))


def leaks(text: str, doc: Mapping[str, Any]) -> list[str]:
    """Name what a text holds from after the cutoff, by the place of the rule in the brief and never by its words."""
    low, flat = text.lower(), _flat(text)
    rules = doc.get("validation_guards") or {}
    found = [HIDDEN_MARKER] if any(marker in low for marker in v1.HIDDEN_TRUTH_FORBIDDEN_MARKERS) else []
    found += [f"it holds future token {place}" for place, token in enumerate(rules.get("forbidden_future_tokens") or [], 1)
              if _flat(token) in flat]
    dated = _dates_as_numbers(text)
    shown = {number.copy_abs() for number in _numbers(dated) | numbers_in(text)}
    found += [f"it holds future number {place}" for place, number in enumerate(rules.get("forbidden_future_numbers") or [], 1)
              if Decimal(str(number)).copy_abs() in shown]
    return found


def _repeats(problem: str, doc: Mapping[str, Any]) -> bool:
    """Tell whether a message shows something the author may not know, or the number of a token the author may not know."""
    tokens = " ".join((doc.get("validation_guards") or {}).get("forbidden_future_tokens") or [])
    return bool(leaks(problem, doc)) or not set(re.findall(r"[0-9]+", problem)).isdisjoint(re.findall(r"[0-9]+", tokens))


def fit_to_tell(problems: Sequence[str], docs: Sequence[Mapping[str, Any]]) -> list[str]:
    """Return the messages without any word or number that one of the documents may not know."""
    return list(dict.fromkeys(NOT_IN_THE_BRIEF if not problem.startswith("it holds ") and any(_repeats(problem, doc) for doc in docs)
                              else problem for problem in problems))


def corrective_note(problems: Mapping[str, Sequence[str]], docs: Sequence[Mapping[str, Any]]) -> str:
    """Write what the model has to correct. It repeats nothing that any document of the chunk may not know."""
    def told(found: Sequence[str]) -> Iterable[str]:
        return dict.fromkeys(NOT_IN_THE_BRIEF if problem.startswith("it holds ") else problem for problem in fit_to_tell(found, docs))
    return " | ".join(f"{name}: {'; '.join(told(found))}" for name, found in problems.items())[:1500]


# --- the checks -----------------------------------------------------------------------------------

def brief_problems(doc: Mapping[str, Any]) -> list[str]:
    """Check a brief before any call is paid for it."""
    try:
        spec, facts = prompt_spec(doc), doc["knowledge_state"]["structured_facts"]
        rules = doc.get("validation_guards") or {}
        found = [] if type(doc["artifact_id"]) is str and SAFE_ID.fullmatch(doc["artifact_id"]) else ["artifact_id is no safe file name"]
        if type(doc["batch_key"]) is not str or not doc["batch_key"].strip():
            found.append("batch_key is no text")
        if not all(type(token) is str and _flat(token) for token in rules.get("forbidden_future_tokens") or []):
            found.append("a forbidden token is no text")
        for key in spec["facts_to_cite"]:
            if key not in facts:
                found.append(f"{key} is to be cited and is no fact")
            elif type(facts[key]) not in (int, float, str) or not str(facts[key]).strip():
                found.append(f"{key} is to be cited and is neither a number nor text")
        if found:
            return found
        text = "\n".join([doc["batch_key"], *strings(spec)])
        if not all(type(number) is not bool and Decimal(str(number)).is_finite() for number in rules.get("forbidden_future_numbers") or []):
            found.append("a forbidden number is no number")
        if any(mark.isnumeric() and not mark.isascii() for mark in text):
            found.append("the brief shows a number in other digits than 0 to 9")
        if not leaves_room(build_prompt([doc])):
            found.append("the brief is too long for one call")
        return found + leaks(text, doc)
    except (KeyError, TypeError, AttributeError, ArithmeticError, ValueError, RecursionError) as exc:
        return [f"the brief lacks a field or holds one of another type: {type(exc).__name__}"]


def _is_text(value: Any) -> bool:
    return type(value) is str and value.strip() != ""


def shape_problems(narrative: Any, needs_dialogue: bool = False) -> list[str]:
    """Check the fields and types of a narrative."""
    if not isinstance(narrative, Mapping) or set(narrative) != _NARRATIVE_KEYS:
        return ["it does not have exactly the five fields"]
    found = [] if _is_text(narrative["summary"]) and len(narrative["summary"]) >= 40 else ["summary is no text of 40 characters or more"]
    for name, fewest in _LISTS.items():
        rows = narrative[name]
        if type(rows) is not list or len(rows) < fewest or not all(map(_is_text, rows)):
            found.append(f"{name} is no list of {fewest} or more texts")
    turns = narrative["dialogue_or_thread"]
    if type(turns) is not list or not all(
            isinstance(turn, Mapping) and set(turn) == {"offset_min", *_TURN_TEXTS} and all(_is_text(turn[name]) for name in _TURN_TEXTS)
            and type(turn["offset_min"]) is int and turn["offset_min"] >= 0 for turn in turns):
        found.append("dialogue_or_thread has a turn of another shape")
    elif needs_dialogue and len(turns) < 2:
        found.append("dialogue_or_thread needs 2 or more turns")
    return found


def tidy(value: Any) -> Any:
    """Write the punctuation of a narrative in ASCII and trim each text."""
    if isinstance(value, Mapping):
        return {key: tidy(item) for key, item in value.items()}
    if isinstance(value, list):
        return [tidy(item) for item in value]
    return value.translate(_PLAIN).strip() if isinstance(value, str) else value


def thinking_marks(texts: Iterable[str]) -> bool:
    """Tell whether a text names a field of the prompt or holds a mark of the model's thinking."""
    return any(_MARKS.search(text) or _PROMPT_WORDS.search(text) for text in texts)


def answer_object(text: str) -> dict[str, Any]:
    """Return the one JSON object an answer consists of. Any text around it, except a code fence, is refused."""
    def once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        if len(dict(pairs)) != len(pairs):
            raise ValueError("a key occurs twice")
        return dict(pairs)

    def no_number(_: str) -> None:
        raise ValueError("a value is no number")

    fenced = _FENCE.fullmatch(text.strip())
    try:
        found = json.loads(fenced[1] if fenced else text, object_pairs_hook=once, parse_constant=no_number)
    except RecursionError as exc:
        raise ValueError("it is nested too deep") from exc
    if not isinstance(found, dict):
        raise ValueError("it is of another type")
    return found


def _thinks_around(text: str) -> bool:
    """Tell whether an answer that is not one JSON object thinks before or after its braces.

    Such text counts from 60 characters on, and at any length when it thinks aloud. What follows the last brace of
    an answer that was cut off is a piece of the document, so there only thinking aloud counts.
    """
    first = text.find("{")
    try:
        end, whole = json.JSONDecoder().raw_decode(text, first)[1] if first >= 0 else len(text), True
    except (ValueError, RecursionError):
        end, whole = text.rfind("}") + 1 or len(text), False
    before, after = (" ".join(re.sub(r"```(?:json)?", " ", tidy(piece), flags=re.I).split())
                     for piece in (text if first < 0 else text[:first], text[end:]))
    return len(before) >= 60 or whole and len(after) >= 60 or any(_ALOUD.search(piece) for piece in (before, after))


def reasoning_leaks(text: str, reasoning: str) -> bool:
    """Tell whether an answer holds a mark of thinking or a line copied from it.

    A copied line counts from 60 characters on, and from 20 on when it plans the answer.
    """
    try:
        inside = list(strings(answer_object(text)))
    except ValueError:
        inside = [text]
        if _thinks_around(text):
            return True
    if _MARKS.search(text) or thinking_marks(inside):
        return True
    flat = " ".join(tidy("\n".join([text, *inside])).split())
    lines = [part for line in tidy(reasoning).splitlines() for part in (line, *re.split(r"(?<=[.!?])\s+", line))]
    return any(line in flat for line in (" ".join(part.split()) for part in lines)
               if len(line) >= 60 or len(line) >= 20 and _PLANNING.search(line))


def narrative_problems(doc: Mapping[str, Any], narrative: Any) -> list[str]:
    """Check one narrative against its brief. A number or identifier that is not in the brief was invented or miscopied."""
    found = shape_problems(narrative, doc["file_format"] in DIALOGUE_FORMATS)
    if found:
        return found + leaks("\n".join(strings(narrative)), doc)
    prose = "\n".join(strings([narrative[name] for name in sorted(_NARRATIVE_KEYS - {"dialogue_or_thread"})]
                              + [[turn[name] for name in _TURN_TEXTS] for turn in narrative["dialogue_or_thread"]]))
    spec = prompt_spec(doc)
    brief = "\n".join(strings(spec))
    found = leaks(prose, doc)
    if thinking_marks([prose]):
        found.append(THINKING)
    if tidy(narrative) != narrative or _odd_characters(prose, brief):
        found.append("a digit or a punctuation mark in it is not plain")
    shown, known = numbers_in(prose), numbers_in(brief) | _numbers(" ".join(re.sub(r"[^0-9]+", " ", key) for key in _keys(spec)))
    unknown = [f"the number {number} is not in the brief" for number in sorted(shown - known)]
    unknown += [f"the identifier {name} is not in the brief" for name in sorted(identifiers_in(prose) - _parts_of(identifiers_in(brief)))]
    found += dict.fromkeys(NOT_IN_THE_BRIEF if _repeats(problem, doc) else problem for problem in unknown)
    for key in spec["facts_to_cite"]:
        value = spec["structured_facts"][key]
        cited = _states(prose, value) if type(value) is str else numbers_in(str(value)) <= shown
        if not cited:
            found.append(f"the fact {key} is not cited as given")
    return found


def read_narrative(doc: Mapping[str, Any], given: Any) -> tuple[dict[str, Any], list[str]]:
    """Return the narrative the model gave for one document, with plain punctuation, and what is wrong with it."""
    narrative = tidy(given)
    return (narrative if isinstance(narrative, dict) else {}), narrative_problems(doc, narrative)
