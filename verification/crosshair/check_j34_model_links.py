"""CrossHair symbolic contract checks for J34 Quint-to-Python model link helpers (#152).

Each property isolates one symbolic argument so CrossHair confirms every branch within
`--per_condition_timeout=10`.

Run via:
    PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.12 \
        --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
        python -m crosshair check --report_all --per_condition_timeout=10 \
        verification.crosshair.check_j34_model_links

Zero counterexamples is not a formal proof; Z3, dReal4, Quint/Apalache, and Hypothesis remain
the primary verification tools under ADR-0050.
"""
from __future__ import annotations

from verification.quint.model_witnesses import (
    first_divergent_step,
    po19_switch_is_active,
    seq_wrap_mod256,
    sis_2oo3_vote_matches_spec,
)


def prop_sis_2oo3_vote_all_64(mask: int) -> bool:
    """
    pre: 0 <= mask <= 63
    post: __return__
    """
    return sis_2oo3_vote_matches_spec(mask) is True


def prop_seq_wrap_mod256_bounded(seq: int) -> bool:
    """
    pre: 0 <= seq <= 255
    post: __return__
    """
    nxt = seq_wrap_mod256(seq)
    expected = 0 if seq == 255 else seq + 1
    return 0 <= nxt <= 255 and nxt == expected


def prop_po19_active_state_exact(state_name: str) -> bool:
    """
    pre: isinstance(state_name, str)
    post: __return__
    """
    expected = state_name == "LINED_UP" or state_name == "OVERLAP_OPEN"
    return po19_switch_is_active(state_name) is expected


def prop_first_divergent_step_catches_mismatch(diff_idx: int) -> bool:
    """
    pre: 0 <= diff_idx <= 15
    post: __return__
    """
    base = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]
    mutated = list(base)
    mutated[diff_idx] = -1
    return first_divergent_step(base, base) is None and first_divergent_step(base, mutated) == diff_idx
