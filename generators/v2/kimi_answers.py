"""The brief, the prompt and the checks of an answer of the World Model v2 Kimi author.

Decisions: ADR-0095, ADR-0102. Property ID: ``WM2-KIMI-01``. Nothing here reads a clock, a file or the network.

A document brief has the shape of the PPC-018 catalog. Its ``knowledge_state`` holds only what the
author could know at the cutoff. ``validation_guards`` holds what the text must not say
(``forbidden_future_tokens``, ``forbidden_future_numbers``) and the facts it must cite
(``required_fact_keys``). The guards are never sent to the model, and no message about an answer repeats them.

What the checks cannot see: a number of the brief used for another quantity, a number spelled in words,
a fact that is cited and denied in the same text, and thinking inside a document that has no mark of thinking, names no field
of the prompt and copies no line of the thinking the CLI recorded. The checks look for the slips of a model, not for a text
made to deceive them. A document is plain text, because the renderers of its file format add the markup.
"""
from __future__ import annotations

import json
import re
import unicodedata
from decimal import Decimal
from typing import Any, Collection, Iterable, Mapping, Sequence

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
_BEFORE_A_NUMBER = r"[$*_~`'\"(\[]"  # may stand between a sign and its number, as in -$5 or minus **5**
_TOKEN = re.compile(rf"(?P<sign>(?<![0-9A-Za-z)%])-{_BEFORE_A_NUMBER}*|(?<![0-9A-Za-z])(?P<word>(?i:minus|negative))(?:\s|{_BEFORE_A_NUMBER})+)?"
                    rf"(?:{_DATE}|(?P<power>{_POWER})|(?P<run>\.[0-9]{_REST}|{_PLAIN_NUMBER}(?:-{_PLAIN_NUMBER})*{_REST}|[A-Za-z]{_REST}))"
                    r"|(?P<mark>[^\s_-])", re.ASCII)
_WORDS_AFTER = re.compile(r"(?:-[A-Za-z]?[a-z]{2,})+$")
_WITH_UNIT = re.compile(rf"({_PLAIN_NUMBER}|\.[0-9]+)-?([A-Za-z]+)")
_ONE_NUMBER = re.compile(rf"{_PLAIN_NUMBER}|\.[0-9]+")
_MARKS = re.compile(r"reasoning_content|</?think(?:ing)?>", re.I)
_PROMPT_WORDS = re.compile(r"(?<![0-9A-Za-z])(?:as_of_cutoff\w*|facts_to_cite|structured_facts|stale_or_disputed_note|needs_dialogue_or_thread|"
                           r"table_rows\w*|artifact_id)(?![0-9A-Za-z])", re.I)
_PLANNING = re.compile(r"\b(?:i should|i must|i will|i'll|i need to|let me|let's|we should|we need to|the user|the brief|the prompt|the answer|json)\b", re.I)
_ABOUT_THE_TASK = re.compile(r"\b(?:the user|the brief|the prompt|the answer|json)\b", re.I)
_SENTENCE_END = re.compile(r'(?:(?<=[.!?])|(?<=[.!?]["\')]))\s+')
# Signs of Markdown, HTML and the like. An underscore inside a tag such as FI_5101 is none.
_MARKUP = re.compile(r"[*~`\\|<>\[\]{}^]|(?<![0-9A-Za-z])_|_(?![0-9A-Za-z])")
_TAG = re.compile(r"</?[A-Za-z][^<>\n]*>")
_ESCAPE = re.compile(r'\\(?:u([0-9a-fA-F]{4})|(["\\/])|[bfnrt])')
_FENCE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.I | re.S)
_PLAIN = str.maketrans({"\u2014": " - ", "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2212": "-", "\u2018": "'", "\u2019": "'",
                        "\u201c": '"', "\u201d": '"', "\u2026": "...", "\u00a0": " ", "\u202f": " ", "\u2009": " "})

_LISTS = {"body_paragraphs": 2, "bullet_points": 2, "open_questions_or_uncertainties": 1}  # the fewest entries of each
_NARRATIVE_KEYS = {"summary", "dialogue_or_thread", *_LISTS}
_TURN_TEXTS = ("speaker_role", "speaker_name", "text")
NARRATIVE_FORM: dict[str, Any] = {"summary": None, **dict.fromkeys(_LISTS, [None]),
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
        "7. Write plain text without Markdown, HTML or other markup. Use ASCII punctuation, with straight quotes and hyphens.",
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


def joined(value: Any) -> str:
    """Return every key and value inside a value as one text. The bar keeps a word of one field from reading on into the next."""
    return "\n|\n".join(strings(value))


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
        found += [("mark", mark) for mark in re.findall(r"[^\sA-Za-z_-]", sign)]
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


def _bare(text: str) -> str:
    """Return only the letters and digits of a text and the points inside its numbers, so 64,200 bbl and **64200** bbl are the same."""
    return re.sub(r"[^\w.]|_|(?<![0-9])\.|\.(?![0-9])", "", text.casefold())


def _bare_forms(texts: Iterable[str]) -> list[str]:
    """Return each text bare, once with the letters of its tags and once without them."""
    return [_bare(form) for text in texts for form in (text, _TAG.sub("", text))]


def holds_hidden_marker(texts: Iterable[str]) -> bool:
    """Tell whether one of the texts holds a word that only hidden files use."""
    forms = _bare_forms(texts)
    return any(_bare(marker) in form for marker in v1.HIDDEN_TRUTH_FORBIDDEN_MARKERS for form in forms)


def _states(text: str, value: str) -> bool:
    """Tell whether a text holds the tokens of a value in one piece. So 5 C is not in 2.5 C, and not in TK-5 C."""
    held, wanted = tokens(text), tokens(value)
    return bool(wanted) and any(held[start:start + len(wanted)] == wanted for start in range(len(held) - len(wanted) + 1))


def _odd_characters(text: str, known: str) -> bool:
    """Tell whether a text holds a sign of markup, or a digit, dash, space or sign outside ASCII, that the brief does not hold."""
    return not set(_MARKUP.findall(text)) <= set(_MARKUP.findall(known)) or any(not mark.isascii() and mark != "\u00b0" and (mark.isnumeric() or not mark.isalpha()) for mark in set(text) - set(known))


def leaks(fields: Iterable[str], doc: Mapping[str, Any]) -> list[str]:
    """Name what the fields of a text hold from after the cutoff, by the place of the rule in the brief and never by its words."""
    fields = list(fields)
    text, forms = joined(fields), _bare_forms(fields)
    rules = doc.get("validation_guards") or {}
    found = [HIDDEN_MARKER] if holds_hidden_marker(fields) else []
    found += [f"it holds future token {place}" for place, token in enumerate(rules.get("forbidden_future_tokens") or [], 1)
              if any(_bare(token) in form for form in forms)]
    # A number from after the cutoff may not stand inside a date or an identifier either.
    digits = {Decimal(number.replace(",", "")) for number in _ONE_NUMBER.findall(text)}
    shown = digits | {number.copy_abs() for number in numbers_in(text)}
    found += [f"it holds future number {place}" for place, number in enumerate(rules.get("forbidden_future_numbers") or [], 1)
              if Decimal(str(number)).copy_abs() in shown]
    return found


def _repeats(problem: str, doc: Mapping[str, Any]) -> bool:
    """Tell whether a message shows something the author may not know, or the number of a token the author may not know."""
    tokens = " ".join((doc.get("validation_guards") or {}).get("forbidden_future_tokens") or [])
    return bool(leaks([problem], doc)) or not set(re.findall(r"[0-9]+", problem)).isdisjoint(re.findall(r"[0-9]+", tokens))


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
        if not all(type(token) is str and _bare(token) for token in rules.get("forbidden_future_tokens") or []):
            found.append("a forbidden token is no text")
        for key in spec["facts_to_cite"]:
            if key not in facts:
                found.append(f"{key} is to be cited and is no fact")
            elif type(facts[key]) not in (int, float, str) or not tokens(str(facts[key])):
                found.append(f"{key} is to be cited and is neither a number nor text")
        if found:
            return found
        fields = list(strings([doc["batch_key"], spec]))
        text = joined(fields)
        if not all(type(number) is not bool and Decimal(str(number)).is_finite() for number in rules.get("forbidden_future_numbers") or []):
            found.append("a forbidden number is no number")
        if any(mark.isnumeric() and not mark.isascii() for mark in text):
            found.append("the brief shows a number in other digits than 0 to 9")
        if any(unicodedata.category(mark) == "Cf" for mark in text):
            found.append("the brief holds an invisible character")
        if not leaves_room(build_prompt([doc])):
            found.append("the brief is too long for one call")
        return found + leaks(fields, doc)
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
    marks = re.compile(r"[*~`'\"()\[\]\\|]")  # such as in **facts**_to_cite
    return any(_MARKS.search(form) or _PROMPT_WORDS.search(form)
               for text in texts for form in (text, marks.sub("", text), marks.sub("", _TAG.sub("", text))))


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


def in_form(answer: Any, asked: Any) -> bool:
    """Tell whether an answer holds nothing but the form it was asked for. What stands elsewhere may be thinking.

    ``asked`` is the form: a mapping with all its keys, a list with the form of its entries, or None for one text or number.
    A key that is missing is another mistake and is found by the check of the shape.
    """
    if isinstance(asked, Mapping):
        return isinstance(answer, Mapping) and set(answer) <= set(asked) and all(in_form(item, asked[key]) for key, item in answer.items())
    if isinstance(asked, list):
        return isinstance(answer, list) and all(in_form(item, asked[0]) for item in answer)
    return not isinstance(answer, (Mapping, list))


def _plain_words(text: str) -> str:
    """Return the words of a text without tags and marks, so **brief** and _json_ are found as words."""
    return " ".join(re.split(r"[\s*~`\"()\[\]\\|_]+", _TAG.sub("", text)))


def _quotations(line: str) -> list[tuple[int, int]]:
    """Return where each closed quotation of a line starts and ends. A quotation inside another one belongs to it.

    A mark opens when no word or stop stands before it and a word follows it. A quotation that is never closed is none.
    """
    found, start, depth = [], 0, 0
    for place in (place for place, sign in enumerate(line) if sign == '"'):
        before, after = line[:place][-1:], line[place + 1:][:1]
        if after and not after.isspace() and after not in ',.;:!?)]}"' and not before.isalnum() and before not in (*".,;!?)%'\"",):
            start, depth = start if depth else place, depth + 1
        elif depth:
            depth -= 1
            if not depth:
                found.append((start, place + 1))
    return found


def _own_thinking(line: str, fields: Collection[str]) -> list[str]:
    """Return one line of thinking and its sentences, without the drafts of the document.

    The model tries out a sentence inside quotation marks and then uses it, and that is no leak. A sentence is a draft when
    all its words stand inside a closed quotation, or all but the name of the field it is for, and it does not speak of the
    task. ``fields`` holds the bare names of the fields of the answer. Such a name before a draft would make the line a copy,
    because the answer has the name before the text too.
    """
    ends = [0, *(found.end() for found in _SENTENCE_END.finditer(line)), len(line)]
    quotations = _quotations(line)
    own = []
    for start, end in dict.fromkeys([(0, len(line)), *zip(ends, ends[1:])]):
        outside = "".join(line[place] for place in range(start, end) if not any(first <= place < last for first, last in quotations))
        draft = not _bare(outside) or outside.rstrip().endswith(":") and _bare(outside) in fields
        if not draft or _ABOUT_THE_TASK.search(_plain_words(line[start:end])):
            own.append(line[start:end].strip())
    return own


def reasoning_leaks(text: str, reasoning: str) -> list[str]:
    """Return the kind of each piece of thinking an answer holds: a mark of thinking or a line copied from it.

    A kind never repeats the text, so a receipt can say why an answer was refused.

    A copied line counts from 60 characters on, and from 20 on when it plans the answer. Marks and spaces do not hide it.
    A draft of the document in a closed quotation does not count.
    """
    plain = _ESCAPE.sub(lambda found: chr(int(found[1], 16)) if found[1] else found[2] or " ", text)  # also when it is no whole JSON
    if thinking_marks([text, plain]):
        return ["a mark of thinking or a field of the prompt"]
    forms = _bare_forms([plain])
    fields = {_bare(name) for name in re.findall(r'"(\w+)"\s*:', plain)}
    lines = [part for line in tidy(reasoning).splitlines() for part in _own_thinking(line, fields)]
    kinds = {}
    for line in (" ".join(part.split()) for part in lines):
        plans = _PLANNING.search(_plain_words(line))
        if len(line) >= 60 or len(line) >= 20 and plans:
            kinds[_bare(_TAG.sub("", line))] = (f"a copied line of {len(line)} characters, {'with' if plans else 'without'} a word of planning, "
                                                f"{'with' if '\"' in line else 'without'} a quotation mark")
    return [kind for line, kind in kinds.items() if len(line) >= 12 and any(line in form for form in forms)]


def narrative_problems(doc: Mapping[str, Any], narrative: Any) -> list[str]:
    """Check one narrative against its brief. A number or identifier that is not in the brief was invented or miscopied."""
    found = shape_problems(narrative, doc["file_format"] in DIALOGUE_FORMATS)
    if found:
        return found + leaks(strings(narrative), doc)
    fields = list(strings([*(narrative[name] for name in sorted(_NARRATIVE_KEYS - {"dialogue_or_thread"})),
                           *([turn[name] for name in _TURN_TEXTS] for turn in narrative["dialogue_or_thread"])]))
    prose = joined(fields)
    spec = prompt_spec(doc)
    brief = joined(spec)
    found = leaks(fields, doc)
    if thinking_marks([prose]):
        found.append(THINKING)
    if tidy(narrative) != narrative or _odd_characters("\n".join(fields), "\n".join(strings(spec))):
        found.append("a digit or a punctuation mark in it is not plain, or it has markup")
    shown, known = numbers_in(prose), numbers_in(brief) | {Decimal(number) for key in _keys(spec) for number in re.findall("[0-9]+", key)}
    unknown = [f"the number {number} is not in the brief" for number in sorted(shown - known)]
    unknown += [f"the identifier {name} is not in the brief" for name in sorted(identifiers_in(prose) - _parts_of(identifiers_in(brief)))]
    found += dict.fromkeys(NOT_IN_THE_BRIEF if _repeats(problem, doc) else problem for problem in unknown)
    for key in spec["facts_to_cite"]:
        value = spec["structured_facts"][key]
        cited = any(_states(field, value) for field in fields) if type(value) is str else numbers_in(str(value)) <= shown
        if not cited:
            found.append(f"the fact {key} is not cited as given")
    return found


def read_narrative(doc: Mapping[str, Any], given: Any) -> tuple[dict[str, Any], list[str]]:
    """Return the narrative the model gave for one document, with plain punctuation, and what is wrong with it."""
    narrative = tidy(given)
    return (narrative if isinstance(narrative, dict) else {}), narrative_problems(doc, narrative)
