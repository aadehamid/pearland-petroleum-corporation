"""The brief, the prompt and the checks of an answer of the World Model v2 Kimi author.

Decisions: ADR-0095, ADR-0102. Property ID: ``WM2-KIMI-01``. Nothing here reads a clock, a file or the network.

A document brief has the shape of the PPC-018 catalog. Its ``knowledge_state`` holds only what the
author could know at the cutoff. ``validation_guards`` holds what the text must not say
(``forbidden_future_tokens``, ``forbidden_future_numbers``) and the facts it must cite
(``required_fact_keys``). The guards are never sent to the model, and no message about an answer repeats them.

What the checks cannot see: a number of the brief used for another quantity, a number spelled in words,
a fact that is cited and denied in the same text, and thinking inside a document that has no mark of thinking, names no field
of the prompt and copies no line of the thinking the CLI recorded.
"""
from __future__ import annotations

import json
import re
import unicodedata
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

_NOT_JOINED = r"(?![0-9A-Za-z_]|[-.][0-9A-Za-z])"  # the token ends here and is no part of a longer one
_DATE = (r"(?P<date>([0-9]{4})-([0-9]{2})-([0-9]{2})(?:[T ]([0-9]{2}):([0-9]{2})(?::([0-9]{2}(?:\.[0-9]+)?))?Z?)?)" + _NOT_JOINED)
_PLAIN_NUMBER = r"(?:[0-9]{1,3}(?:,[0-9]{3})+(?![0-9])|[0-9]+)(?:\.[0-9]+)?"
_POWER = rf"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)[eE][-+]?[0-9]{{1,3}}{_NOT_JOINED}"
_REST = r"[0-9A-Za-z]*(?:[-_.][0-9A-Za-z]+)*"
# One token of a text: a date, a number, a tag or a word, each as long as it goes, or one other mark. Every digit is in a token.
_TOKEN = re.compile(rf"(?P<sign>(?<![0-9A-Za-z)%])-\$?|\b(?P<word>[Mm]inus|MINUS|[Nn]egative|NEGATIVE)[\s$]+)?"
                    rf"(?:{_DATE}|(?P<power>{_POWER})|(?P<run>\.[0-9]{_REST}|{_PLAIN_NUMBER}(?:-{_PLAIN_NUMBER})*{_REST}|[A-Za-z]{_REST}))"
                    r"|(?P<mark>[^\s_-])", re.ASCII)
_WORDS_AFTER = re.compile(r"(?:-[A-Za-z]?[a-z]{2,})+$")
_WITH_UNIT = re.compile(rf"({_PLAIN_NUMBER}|\.[0-9]+)-?([A-Za-z]+)")
_ONE_NUMBER = re.compile(rf"{_PLAIN_NUMBER}|\.[0-9]+")
_MARKS = re.compile(r"reasoning_content|</?think(?:ing)?>", re.I)
_PROMPT_WORDS = re.compile(r"\b(?:as_of_cutoff\w*|facts_to_cite|structured_facts|stale_or_disputed_note|needs_dialogue_or_thread|"
                           r"table_rows\w*|artifact_id)\b", re.I)
_THINKING_ALOUD = r"i should|i must|i will|i'll|i need to|let me|let's|we should|we need to|the user|the brief|the prompt"
_PLANNING = re.compile(rf"\b(?:{_THINKING_ALOUD}|the answer|json)\b", re.I)
_ALOUD = re.compile(rf"\b(?:{_THINKING_ALOUD})\b", re.I)
_THINKING_KEY = re.compile(r"think|thought|reason|scratch|plan|analysis", re.I)
_INSIDE_JSON = re.compile(r'(?:[\[,{]|"\s*:)\s*$')
_OBJECT_START = re.compile(r'\{\s*"[^"]*"\s*:')
_FENCE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.I | re.S)
_PLAIN = str.maketrans({"\u2014": " - ", "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2212": "-", "\u2018": "'", "\u2019": "'",
                        "\u201c": '"', "\u201d": '"', "\u2026": "...", "\u00a0": " ", "\u202f": " ", "\u2009": " "})

_LISTS = {"body_paragraphs": 2, "bullet_points": 2, "open_questions_or_uncertainties": 1}  # the fewest entries of each
_NARRATIVE_KEYS = {"summary", "dialogue_or_thread", *_LISTS}
_TURN_TEXTS = ("speaker_role", "speaker_name", "text")
NARRATIVE_FORM: dict[str, Any] = {"summary": None, **dict.fromkeys(_LISTS),
                                  "dialogue_or_thread": [dict.fromkeys(("offset_min", *_TURN_TEXTS))]}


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


def _numbers_of(run: str) -> list[Decimal] | None:
    """Return the numbers of a token without letters, such as 64,200 or 5-10. Something like 1.2.3 is no number."""
    parts = re.split("[-_]", run)
    return [Decimal(part.replace(",", "")) for part in parts] if all(map(_ONE_NUMBER.fullmatch, parts)) else None


def _read_run(run: str) -> tuple[list[Decimal], str, list[str]]:
    """Return the numbers, the identifier and the words of one token.

    A token with a digit always gives a number or an identifier. A plain word after a hyphen, as in 24-hour or
    TK-301-related, is not part of either. A number with letters at its end, such as 8.4ppm or 8.5-PPM, is a number.
    A whole number with one letter or a capital, such as 5A or 510-P, may be a tag too, so it counts as both.
    """
    if not re.search("[0-9]", run):
        return [], "", re.split("[-_.]", run)
    stem = _WORDS_AFTER.sub("", run)
    words = [word for word in run[len(stem):].split("-") if word]
    numbers = _numbers_of(stem)
    if numbers is not None:
        return numbers, "", words
    unit = _WITH_UNIT.fullmatch(stem)
    if unit is None:
        return [], stem, words
    tag = unit[1].isdigit() and (len(unit[2]) == 1 or not unit[2].islower())
    return _numbers_of(unit[1]) or [], stem if tag else "", [unit[2], *words]


def tokens(text: str) -> list[tuple[str, Any]]:
    """Read a text once, from left to right, as numbers with their sign, identifiers, words and marks.

    Everything the checks know of a text comes from here. A changed letter, digit or sign of a number changes what is read.
    """
    found: list[tuple[str, Any]] = []
    for token in _TOKEN.finditer(tidy(text)):
        if token["mark"]:
            found.append(("mark", token["mark"].casefold()))
            continue
        sign = token["sign"] or ""
        if token["date"]:
            numbers, name, words = [Decimal(part) for part in re.findall(r"[0-9.]+", token["date"])], "", []
        elif token["power"]:
            numbers, name, words = [Decimal(token["power"])], "", []
        else:
            numbers, name, words = _read_run(token["run"])
        if sign and numbers:
            numbers[0] = numbers[0].copy_negate()
        elif token["word"]:  # as in negative margin, where no number follows
            found.append(("word", token["word"].casefold()))
        found += [("mark", "$")] * ("$" in sign)
        found += [("name", name.lower())] * bool(name)
        found += [("number", number) for number in numbers] + [("word", word.casefold()) for word in words if word]
    return found


def numbers_in(text: str) -> set[Decimal]:
    """Return the numbers a text states, each with its sign. A digit of an identifier such as TK-301 is no number."""
    return {value for kind, value in tokens(text) if kind == "number"}


def identifiers_in(text: str) -> set[str]:
    """Return the identifiers of a text in small letters."""
    return {value for kind, value in tokens(text) if kind == "name"}


def _parts_of(names: Iterable[str]) -> set[str]:
    """Return the names and each run of their parts between dots, so FI_5101.PV stands for REFA.DHT.FI_5101.PV."""
    split = [name.split(".") for name in names]
    return {".".join(parts[start:end]) for parts in split for start in range(len(parts)) for end in range(start + 1, len(parts) + 1)}


def _flat(text: str) -> str:
    return " ".join(re.split(r"[\s_-]+", text.casefold())).strip()


def _states(text: str, value: str) -> bool:
    """Tell whether a text holds the tokens of a value in one piece. So 5 C is not in 2.5 C, and not in TK-5 C."""
    held, wanted = tokens(text), tokens(value)
    return bool(wanted) and any(held[start:start + len(wanted)] == wanted for start in range(len(held) - len(wanted) + 1))


def _odd_characters(text: str, known: str) -> bool:
    """Tell whether a text holds a digit, dash, space or sign outside ASCII that the brief does not hold."""
    return any(not mark.isascii() and mark != "\u00b0" and (mark.isnumeric() or not mark.isalpha()) for mark in set(text) - set(known))


def leaks(text: str, doc: Mapping[str, Any]) -> list[str]:
    """Name what a text holds from after the cutoff, by the place of the rule in the brief and never by its words."""
    text = tidy(text)
    low, flat = text.lower(), _flat(text)
    rules = doc.get("validation_guards") or {}
    found = [HIDDEN_MARKER] if any(marker in low for marker in v1.HIDDEN_TRUTH_FORBIDDEN_MARKERS) else []
    found += [f"it holds future token {place}" for place, token in enumerate(rules.get("forbidden_future_tokens") or [], 1)
              if _flat(tidy(token)) in flat]
    # A number from after the cutoff may not stand inside a date or an identifier either.
    digits = {Decimal(number.replace(",", "")) for number in _ONE_NUMBER.findall(text)}
    shown = digits | {number.copy_abs() for number in numbers_in(text)}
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
            elif type(facts[key]) not in (int, float, str) or not tokens(str(facts[key])):
                found.append(f"{key} is to be cited and is neither a number nor text")
        if found:
            return found
        text = "\n".join([doc["batch_key"], *strings(spec)])
        if not all(type(number) is not bool and Decimal(str(number)).is_finite() for number in rules.get("forbidden_future_numbers") or []):
            found.append("a forbidden number is no number")
        if any(mark.isnumeric() and not mark.isascii() for mark in text):
            found.append("the brief shows a number in other digits than 0 to 9")
        if any(unicodedata.category(mark) == "Cf" for mark in text):
            found.append("the brief holds an invisible character")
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


def _thinks(text: str, at_any_length: bool = True) -> bool:
    """Tell whether text outside the asked fields thinks. It counts from 60 characters on, and at any length when it thinks aloud."""
    text = " ".join(re.sub(r"```(?:json)?", " ", tidy(text), flags=re.I).split())
    return at_any_length and len(text) >= 60 or _ALOUD.search(text) is not None


def _thinks_around(text: str) -> bool:
    """Tell whether an answer that is not one JSON object thinks before or after the object.

    A brace in a sentence, as in {ART-01} or {"ART-01": ...}, starts no object, and neither does one inside an object.
    What follows the last brace of an answer that was cut off is a piece of the document, so there only thinking aloud counts.
    """
    starts = [found.start() for found in _OBJECT_START.finditer(text) if not _INSIDE_JSON.search(text[max(0, found.start() - 200):found.start()])]
    if not starts:
        return _thinks(text)
    for start in starts:
        try:
            end = json.JSONDecoder().raw_decode(text, start)[1]
        except (ValueError, RecursionError):
            continue
        return _thinks(text[:start]) or _thinks(text[end:])
    return _thinks(text[:starts[-1]]) or _thinks(text[max(text.rfind("}") + 1, starts[-1]):], False)


def _strays(value: Any, asked: Any) -> Iterable[tuple[str, str, bool]]:
    """Return each key and text that stands where the asked form has none, and whether a long text there counts as thinking.

    ``asked`` is the form: a mapping of keys, a list with the form of its entries, or None for a text or a list of texts.
    """
    if isinstance(asked, list) and isinstance(value, list):
        for item in value:
            yield from _strays(item, asked[0])
    elif isinstance(asked, list):  # one entry without the brackets around it
        yield from _strays(value, asked[0])
    elif isinstance(asked, Mapping) and isinstance(value, Mapping):
        for key, item in value.items():
            if key in asked:
                yield from _strays(item, asked[key])
            elif isinstance(item, Mapping) and _NARRATIVE_KEYS & set(item):  # a document under a wrong key
                yield from _strays(item, NARRATIVE_FORM)
            else:
                yield key, " ".join(strings(item)), True
    elif isinstance(value, Mapping):
        for key, item in value.items():
            yield key, " ".join(strings(item)), False
    elif isinstance(value, list):
        for item in value:
            yield from _strays(item, None)
    elif asked is not None and isinstance(value, str):
        yield "", value, False


def thinks_outside(answer: Any, asked: Mapping[str, Any]) -> bool:
    """Tell whether an answer holds thinking in a place that nobody asked for, at any depth."""
    return any(_THINKING_KEY.search(key) is not None or _thinks(text, long_counts) for key, text, long_counts in _strays(answer, asked))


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
    shown, known = numbers_in(prose), numbers_in(brief) | {Decimal(number) for key in _keys(spec) for number in re.findall("[0-9]+", key)}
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
