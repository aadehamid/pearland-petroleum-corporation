# Owner Ruling Record: Unit 5A Turnaround Digital Twin Alignment (`ADR-0079`)

- Date: `2026-12-01` (UTC; session started `2026-11-30` CST)
- Authority: Owner (Hamid Adesokan)
- Governing ADR: [ADR-0079](../0079-unit-5a-turnaround-digital-twin-alignment.md)

## Verbatim owner instructions

1. Supporting documents viewer and PPC Refinery A enrichment:
   > Option 2. Let me actually share with you the document that prompted this TAR demo to see if there is a way we can make it richer and more realistic given that we now have PPC to work from .

2. Hybrid Python and Kimi K3.1 Pro synthetic data generation split:
   > By the way I like the spilit between deterministic synthetic data generation done in python versus the non-deterministic (unstructued) data for Kimi K3.1 Pro is the right split. Did I get that correct?

3. Inclusion of all six turnaround 3.1 enhancements and documenting the Kimi split:
   > Please include all six. By the way are all these relevant to what was captured in the workshop?
   > Also make sure to add to the project README or AGENT.md that kimi 3.1 Pro is now responsible for the unstructured deterministic data generation as we discussed.

4. Merge PR 1 to `main`, validate local, Windows, and `exe.dev`, and execute PR 2 in PPC:
   > make sure to validate bot the local laptop and exe as well. if we need to validate these two does this mean we have to merge to main before we can vlaidate both
   > If the answer is no. go right eahed. But if the answer is yes. go ahead and merge to main... I think we can always reverte the merge to main.
   > if you do merge to main... just go ahead and di PR 2 as well. make sure to do the end to end validation including testing that things work in windows locally and in exe. make sure to uodate the runbook and confirm that every steps in the runbiik works. to validate on windows use windows instance from github.
