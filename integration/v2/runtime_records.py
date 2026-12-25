"""What the records of a World Model v2 Branch share: canonical JSON, the sealed snapshot form, names and provenance classes.

Decision: ADR-0094. Property ID: ``WM2-RUN-01``.

Every companion of a Branch gives its state as canonical JSON, and a snapshot carries the
SHA-256 of its own content under ``state_digest``. The companions read these rules from this
one module, so two of them never disagree about what the canonical bytes of a record are.

This module is pure: it reads no clock and draws no random number.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

# The five provenance classes of PPC. Every stored value carries one of them.
PROVENANCE_CLASSES = ("OBSERVED", "DERIVED", "ESTIMATED", "SYNTHETIC", "SCENARIO_ASSUMPTION")

_SEAL = "state_digest"


def named(value: Any) -> bool:
    """True for a text that is not empty and has no outer spaces. A subclass of ``str`` is not a name."""
    return type(value) is str and bool(value) and value == value.strip()


def canonical(value: Any) -> bytes:
    """Return the one JSON form of a value: sorted keys, no spaces, UTF-8, and no ``NaN`` or infinity."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def digest(value: Any) -> str:
    """SHA-256 of the canonical JSON of a value."""
    return sha256_hex(canonical(value))


def sealed(payload: Mapping[str, Any]) -> bytes:
    """Return a payload as canonical JSON that also holds the SHA-256 of the payload under ``state_digest``.

    A snapshot is written before and after every command, so the payload is serialized once
    where that gives the same bytes: when ``state_digest`` sorts after every key of the
    payload, the sealed form is the payload with one more member at its end.
    """
    body = canonical(payload)
    seal = sha256_hex(body)
    if payload and all(type(key) is str and key < _SEAL for key in payload):
        return body[:-1] + b',"' + _SEAL.encode("ascii") + b'":"' + seal.encode("ascii") + b'"}'
    return canonical({**payload, _SEAL: seal})
