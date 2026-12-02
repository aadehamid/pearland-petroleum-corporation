# Owner Ruling Record: WP-7C Opt-In Enterprise App Profiles and Systematic Follow-Up Tracks (`ADR-0080`)

- Date: `2026-12-02` (UTC; session started `2026-12-01` CST)
- Authority: Owner (Hamid Adesokan)
- Governing ADR: [ADR-0080](../0080-owner-wp7c-optin-enterprise-app-profiles.md)

## Verbatim owner instructions

1. Authorizing systematic execution across all proposed follow-up tracks (Round 3 `PPC-018` polish plus the four follow-up tracks, including opt-in `WP-7C` local Docker Compose profiles for OpenMetadata, Twenty CRM, and ERPNext):
   > ate you suggesting we do all 5 or mive to the next big tucket itemn
   > can we work in all 5 syatematically. yiu have my permission to do so

2. Confirmation of full scope (selected via structured confirmation immediately following the permission above):
   > Both: complete the 5 Round 3 polish items first, then work through all 4 big-ticket items systematically
   - Included Big-Ticket Track 3: Add opt-in local Docker Compose profiles for the remaining `WP-7C` staged enterprise apps (`OpenMetadata`, `Twenty CRM`, `ERPNext`) while keeping the default Slice 1 `infra/docker-compose.yml` unchanged at `<= 8,192 MiB`, amending [ADR-0077](../0077-owner-wp7-kickoff-rulings-d12-through-d17.md) `D-13`.
   - Included Big-Ticket Tracks 1, 2, and 4: real-browser Playwright E2E suite for `apps/web/` (merged as PR `#101`), 12-slide newcomer presentation deck (`PPC-DECK-001`, merged as PR `#102`), and live upstream `ECE` corpus replay against the 384-document R2 `PPC-018` corpus (zero PPC data committed into public sibling repositories).
   - Preserved boundaries: `enterprise-performance-model` (`EPM`) and `semantic/adapters/epm.adapter.json` remain untouched (`R6` stays `QUALIFIED_PROVISIONAL`), and frozen [ADR-0069](../0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md) files remain byte-identical.
