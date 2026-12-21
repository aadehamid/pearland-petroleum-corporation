---
status: Decided
date: 2026-12-20
extends: ADR-0050
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-20-pstack-formal-verification.md
---

# ADR-0091. pstack formal-verification skills alongside PPC's assurance stack

## Context

[ADR-0050](0050-formal-verification-and-benchmark-stack.md) locked Quint/Apalache, Python with `z3-solver` and Hypothesis, and independent engineering benchmarks as PPC's assurance stack, and [ADR-0090](0090-crosshair-symbolic-checks-for-pure-contracts.md) added CrossHair symbolic checks for pure-Python contracts. Repeated J29 review rounds showed that formal checks drift when they are not tied to exact files, commands, sync commits, and deliberate break tests. On 2026-12-20, `pstack 0.15.51` (`6e5454d3`) was installed locally on operator workstations and provides three formal-verification workflow skills (`create-formal-verification-skill`, `maintain-formal-verification-skill`, and `statechart`).

## Decision

Verbatim owner words are saved in [answers/2026-12-20-pstack-formal-verification.md](answers/2026-12-20-pstack-formal-verification.md):

> then make sure to use pstack formal verification then. Let us document this as what PPC should also use it where relevant in addition to other tools for formal verification.

> /goal approve go ahead. Also the Pstack formal verificatio should be adopted by all siblings repo in this home repo not only PPC.

PPC uses `pstack`'s formal-verification skills alongside (not replacing) Quint/Apalache, `z3-solver`, Hypothesis, CrossHair, and `dReal4`:

- **`create-formal-verification-skill`:** Generate project-local verify skills covering high-risk code with exact file lists, runnable commands, and a sync commit, proving each check fails on a deliberate break.
- **`maintain-formal-verification-skill`:** After merges or refactors touching verified code, update the verification to match the code, rerun, distinguish verification drift from real bugs, and advance the sync commit only after confirming alignment.
- **`statechart`:** Visualize TLA+/TLC counterexamples or Lean 4 proofs when those tools are used.

The cross-repository standard lives once in `personal-agent-skills` (`skills/engineering/way-of-working/references/guardrails.md`) so all writable sibling repositories inherit it (read-only release outputs excluded).

## Limits

- `pstack` is installed locally on operator workstations, not bundled inside this repository or GitHub Actions CI.
- Project-local verify skills created by `pstack` must follow PPC's existing repo guardrails (for example, no directory symlinks that break `scripts/tree-state.py`, and zero-counterexample CrossHair runs remain bounded checks under `ADR-0090`).
- `Alloy 6`, `Dafny`, `Kani`, `Nagini`, `Lean`, `TLA+` (TLC), and `Bend 2` remain deferred unless a concrete obligation exceeds existing tools.
