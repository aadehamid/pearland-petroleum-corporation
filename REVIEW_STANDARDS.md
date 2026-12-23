# Review standards

Use [ADR-0089](docs/adr/0089-ppc-code-review.md) to select the independent reviewer and the pull request reviewer.

Apply the working rules in `AGENTS.md`, the pull-request process and verification checkpoint in the `way-of-working` skill, CrossHair checks (`ADR-0090`), and `pstack` workflow rules (`ADR-0091`). Read `scripts/check.sh` output for mechanical gates. Review the meaning, scope, and evidence of each change, including whether recorded decisions in `docs/PPC-REG-001_Architecture_Decision_Register.md` and `docs/adr/` support it.

No additional repository-specific judgement rules are recorded here yet. Add a rule only when an observed defect justifies it, with evidence of that defect.
