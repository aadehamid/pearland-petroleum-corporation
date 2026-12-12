import { expect, test, type Page } from "@playwright/test";

const E2E_PASSWORD = process.env.PPC_E2E_PASSWORD ?? "";

async function signIn(page: Page, username: string, password = E2E_PASSWORD): Promise<void> {
  if (!password) {
    throw new Error("PPC_E2E_PASSWORD must be provided by scripts/check_web_e2e.sh");
  }
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Enterprise Intelligence Workspace" })).toBeVisible();
  await page.locator("#ppc-user").fill(username);
  await page.locator("#ppc-pass").fill(password);
  await page.locator("#ppc-start").selectOption("comparison");
  await page.getByRole("button", { name: "Sign In" }).click();
  await expect(page.getByRole("button", { name: "Sign Out" })).toBeVisible();
}

async function signOut(page: Page): Promise<void> {
  await page.getByRole("button", { name: "Sign Out" }).click();
  await expect(page.getByRole("heading", { name: "Enterprise Intelligence Workspace" })).toBeVisible();
}

test.describe("PPC Refinery A Enterprise Intelligence Workspace E2E", () => {
  test("rejects invalid login and enforces server-verified session RBAC on sign-in and sign-out", async ({ page }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await page.goto("/");
    await page.locator("#ppc-user").fill("planner_1");
    await page.locator("#ppc-pass").fill("wrong-password-denied");
    await page.getByRole("button", { name: "Sign In" }).click();
    await expect(page.locator(".alert-error")).toBeVisible();
    await expect(page.getByRole("button", { name: "Sign In" })).toBeVisible();

    await signIn(page, "planner_1");
    await expect(page.locator(".session-pill")).toContainText("planner_1");
    await expect(page.locator(".session-pill")).toContainText("Planner");

    const storedToken = await page.evaluate(() => sessionStorage.getItem("ppc_access_token"));
    expect(storedToken).toBeTruthy();

    await signOut(page);
    const clearedToken = await page.evaluate(() => sessionStorage.getItem("ppc_access_token"));
    expect(clearedToken).toBeNull();
    expect(pageErrors).toEqual([]);
  });

  test("the default planner view never requests a comparison, even on reload", async ({ page }) => {
    const requests: URL[] = [];
    const scripts: Promise<string>[] = [];
    page.on("response", (response) => {
      // A cached 304 on reload has no body. Inspect every actual script download.
      if (response.ok() && response.request().resourceType() === "script") scripts.push(response.text());
    });
    page.on("request", (r) => {
      const url = new URL(r.url());
      if (url.pathname.startsWith("/api/v1/")) requests.push(url);
    });
    await page.goto("/");
    await page.locator("#ppc-user").fill("planner_1");
    await page.locator("#ppc-pass").fill(E2E_PASSWORD);
    await expect(page.locator("#ppc-start")).toHaveValue("2026-06-15T08:16:00Z");
    await page.getByRole("button", { name: "Sign In" }).click();
    await expect(page.locator("main")).toContainText("SCN-A-P1");
    await expect(page.locator("main")).toContainText("Assumed availability · SCN-A-VIEW-0816");
    await expect(page.locator("main")).toContainText("30,000");
    await expect(page.locator("body")).not.toContainText(/08:40 fork|Execution residual|LP Calibration/i);
    const rate = page.getByLabel("Proposed feed (bbl/day)");
    await rate.fill("30001");
    await page.getByRole("button", { name: "Check published limit" }).click();
    await expect(page.getByRole("status")).toHaveText("Above the published limit.");
    await rate.fill("30000");
    await expect(page.getByRole("status")).toHaveCount(0);
    await page.getByRole("button", { name: "Check published limit" }).click();
    await expect(page.getByRole("status")).toHaveText("Within the published limit.");
    await page.reload();
    await expect(page.locator("main")).toContainText("SCN-A-P1");
    await expect(rate).toHaveValue("");
    await expect(page.getByLabel("Knowledge Cutoff (UTC)")).not.toContainText(/10:30|13:15/);
    expect(scripts.length).toBeGreaterThan(0);
    const code = (await Promise.all(scripts)).join("\n");
    expect(code).toContain("Planner decision");
    const withheld = [
      /child[-_]24k|08:40|h2cont|infeasible_probe|30,001|30001|scn[-_]a[-_]t125/gi,
      /2026-06-15T(?:10:30|13:15):00Z|(?:10:30|13:15) UTC/gi,
      /LP Calibration|lp_calibration_effect|HCU Feed Trajectory|decision_time_opportunity|quote_effect_usd|Margin change from plan|issued_price_comparison/gi,
      /child fork|vs child|child_processed_bbl|submit tier 1 hcu setpoint|\[(?:20000|2e4),(?:38000|38e3)\]/gi,
      /CONTRACT-K|CONTRACT-EXEC|LOT-44|TK-301|185000|28500|30k cap/gi,
    ];
    for (const pattern of withheld) expect(code.match(pattern)).toBeNull();
    expect(requests.filter((r) => /proposals|investigations|graph|audit/.test(r.pathname))).toEqual([]);
    const views = requests.filter((r) => r.pathname.endsWith("/overview"));
    expect(views.length).toBeGreaterThanOrEqual(2);
    for (const view of views) expect(view.searchParams.get("cutoff_utc")).toBe("2026-06-15T08:16:00Z");
  });

  test("a failed comparison request can be retried without revealing a result", async ({ page }) => {
    await page.route("**/api/v1/workspace/overview?*", (route) =>
      route.fulfill({ status: 503, json: { detail: "temporary outage" } }), { times: 1 });
    await signIn(page, "planner_1");
    await expect(page.locator("main .alert-error")).toContainText("unavailable");
    await expect(page.locator(".chart-grid")).toHaveCount(0);
    await expect(page.getByLabel("Knowledge Cutoff (UTC)")).toBeEnabled();
    await page.getByRole("button", { name: "Retry this view" }).click({ timeout: 4000 });
    await expect(page.locator(".chart-grid svg.main-svg").first()).toBeVisible();
    await expect(page.locator("main .alert-error")).toHaveCount(0);
  });

  for (const asset of ["comparisonCutoffs", "ComparisonOverview", "PolicyQueue"]) {
    test("the workspace survives a missing " + asset + " script", async ({ page }) => {
      const errors: string[] = [];
      page.on("pageerror", (error) => errors.push(error.message));
      const missing = "**/assets/" + asset + "-*.js";
      const failed = page.waitForResponse((r) => r.url().includes("/assets/" + asset + "-") && r.status() === 404);
      await page.route(missing, (route) => route.fulfill({ status: 404, body: "build changed" }), { times: 1 });
      await signIn(page, "planner_1");
      // A build may defer the queue until its tab opens.
      if (asset === "PolicyQueue") {
        const policy = page.getByRole("tab", { name: "Policy Gate & Approvals" });
        await Promise.race([failed, policy.waitFor()]);
        if (await policy.isVisible()) await policy.click();
      }
      await failed;
      await expect(page.locator("main .alert-error")).toContainText("unavailable", { timeout: 4000 });
      await expect(page.locator(".chart-grid")).toHaveCount(0);
      await expect(page.getByLabel("Knowledge Cutoff (UTC)")).toBeEnabled();
      await page.getByRole("button", { name: "Reload workspace" }).click({ timeout: 4000 });
      await expect(page.locator("main")).toContainText("SCN-A-P1");
      await expect(page.getByLabel("Knowledge Cutoff (UTC)")).toHaveValue("2026-06-15T08:16:00Z");
      await page.getByLabel("Knowledge Cutoff (UTC)").selectOption("comparison");
      await expect(page.locator(".chart-grid svg.main-svg").first()).toBeVisible();
      await page.getByRole("tab", { name: "Policy Gate & Approvals" }).click();
      await expect(page.getByRole("button", { name: "Submit Tier 1 HCU Setpoint" })).toBeVisible();
      expect(errors).toEqual([]);
    });
  }

  test("separates the diesel quote and withholds the baseline close on other branches", async ({ page }) => {
    await signIn(page, "planner_1");
    const panel = page.getByRole("region", { name: "Baseline backcast" });
    await expect(panel).toContainText("operating difference is $0.00 per day");
    await expect(page.getByText("Assumed margin relative to plan")).toBeVisible();
    await expect(panel).toContainText("The candidate repeats every recalibrated setpoint.");
    await expect(panel).toContainText("Separate price and cost effect · $107,294.39 per day");
    await expect(panel).toContainText("53,647.19403 bbl/day");
    await expect(panel.locator("svg.main-svg").first()).toBeVisible();
    await panel.locator("summary").click();
    await expect(panel).toContainText("NONLINEAR_CHEVRON_RVP_EXCEEDED");
    await expect(panel).toContainText("117.02 more bbl/day of vacuum gas oil");
    await expect(panel).toContainText("Unexplained -$76,782.88");
    await expect(panel).toContainText("53,738.75 bbl/day");
    await expect(panel).toContainText("$107,477.50 per day");
    await expect(panel.locator("code")).toHaveCount(7);
    await expect(panel.getByRole("row")).toHaveCount(6);
    await expect(panel.getByRole("row", { name: /Atmospheric gas oil/ }).getByRole("cell")).toHaveText(["71.08", "0", "0"]);
    await expect(panel).toContainText("Revalued candidate · SCN-A-UC3-ALT-EQ04");
    const branch = page.getByRole("combobox", { name: "Branch" });
    for (const id of ["scn-a-child-24k", "scn-a-h2cont"]) {
      await branch.selectOption(id);
      await expect(page.getByText("Margin comparison unavailable")).toBeVisible();
      await expect(page.locator("body")).not.toContainText(/\$107,(477\.50|294\.39)/);
      await expect(page.locator("body")).not.toContainText("Assumed margin relative to plan");
    }
    await branch.selectOption("scn-a-baseline");
    await expect(panel).toBeVisible();
    await page.getByLabel("Knowledge Cutoff (UTC)").selectOption("2026-06-15T08:16:00Z");
    await expect(panel).toHaveCount(0);
    await expect(page.locator("body")).not.toContainText(/\$107,(477\.50|294\.39)/);
  });

  test("switching to a failed earlier read removes the comparison before the response", async ({ page }) => {
    await signIn(page, "planner_1");
    const chart = page.locator(".chart-grid svg.main-svg");
    await expect(chart.first()).toBeVisible();
    const cutoff = page.getByLabel("Knowledge Cutoff (UTC)");
    let release!: () => void;
    const pending = new Promise<void>((resolve) => { release = resolve; });
    await page.route("**/api/v1/workspace/overview?*", async (route) => {
      await pending;
      await route.fulfill({ status: 503, json: { detail: "temporary outage" } });
    });
    try {
      await cutoff.selectOption("2026-06-15T08:16:00Z");
      await expect(page.getByRole("status")).toContainText("Loading");
      await expect(chart).toHaveCount(0);
      await expect(page.locator("body")).not.toContainText(/08:40 fork|Execution residual|LP Calibration/i);
    } finally {
      release();
    }
    await expect(page.locator(".alert-error")).toContainText("unavailable");
    await expect(chart).toHaveCount(0);
    await expect(page.locator("main")).not.toContainText("2026-06-15T10:30:00Z");
  });

  test("Scenario A & B cutoffs, Plotly charts, and live Pyomo+HiGHS feasibility probe", async ({ page }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await signIn(page, "planner_1");

    const readerCard = page.locator(".metric-card", { hasText: "Reader-as-of (INFO-001)" });
    const probeCard = page.locator(".metric-card", { hasText: "30,001 bbl/day Probe" });

    // Explicit 10:30 UTC fixed comparison
    const comparisonCard = page.locator(".metric-card", { hasText: "Comparison fixture" });
    await expect(comparisonCard.locator(".badge")).toHaveText("RESOLVED");
    await expect(probeCard.locator(".badge")).toHaveText("INFEASIBLE");
    const choices = page.getByLabel("Knowledge Cutoff (UTC)");
    await expect(choices).toContainText("10:30 UTC");
    await expect(choices).toContainText("13:15 UTC");
    await expect(probeCard).toContainText("30,000");
    await expect(page.locator(".chart-grid").filter({ hasText: "HCU Feed Trajectory" })).toContainText("08:40 fork");
    await expect(page.getByLabel("Scenario Mode")).toContainText("SCN-A-H2CONT");

    // Plotly renders real SVG charts on the overview tab
    await expect(page.locator(".chart-grid svg.main-svg").first()).toBeVisible();

    // Live Pyomo+HiGHS probe: 30,001 bbl/day is INFEASIBLE, 28,500 bbl/day is FEASIBLE
    await page.getByRole("button", { name: "Run LP Feasibility Probe" }).click();
    await expect(page.locator(".panel .alert-error")).toContainText("INFEASIBLE");
    await expect(page.locator(".panel .alert-error")).toContainText("30,001");

    const feedInput = page.locator(".probe-form input[type='number']");
    await feedInput.fill("28500");
    await page.getByRole("button", { name: "Run LP Feasibility Probe" }).click();
    await expect(page.locator(".panel .alert-ok")).toContainText("FEASIBLE");
    await expect(page.locator(".panel .alert-ok")).toContainText("28,500");

    // Pinning a view refreshes the catalog without changing the inputs under the result.
    await page.getByRole("tab", { name: "Saved As-Of Investigations" }).click();
    const pin = page.getByRole("button", { name: "Pin Current View as Investigation" });
    await pin.click();
    await expect(page.locator(".panel .alert-ok")).toContainText("Pinned INV-");
    await expect(pin).toBeEnabled();
    await page.getByRole("tab", { name: "Scenario A & Plotly Charts" }).click();
    await expect(feedInput).toHaveValue("28500");
    await expect(page.locator(".panel .alert-ok")).toContainText("28,500");
    await feedInput.fill("28600");
    await expect(page.locator(".panel .alert-ok")).toHaveCount(0);

    // Before the issue time, neither the overview nor a rate check supplies the limit.
    const cutoffSelect = page.locator("label.control-group", { hasText: "Knowledge Cutoff (UTC)" }).locator("select");
    await cutoffSelect.selectOption("2026-06-15T08:15:00Z");
    await expect(readerCard.locator(".badge")).toHaveText("UNRESOLVED");
    await page.getByLabel("Proposed feed (bbl/day)").fill("30001");
    await page.getByRole("button", { name: "Check published limit" }).click();
    await expect(page.locator(".panel .alert-error")).toContainText("UNRESOLVED");

    // Server logical-clock ceiling (12:00:00Z) clamps future 13:15:00Z requests and excludes ASSAY-S2-P2
    await cutoffSelect.selectOption("comparison");
    await expect(comparisonCard.locator(".badge")).toHaveText("RESOLVED");
    await page.getByRole("tab", { name: "Relate WASM Context Explorer" }).click();
    await expect(page.locator(".explorer-grid")).toContainText("2026-06-15T10:30:00Z");
    const allEntitiesBtn = page.getByRole("button", { name: "All authorized entities" });
    await expect(allEntitiesBtn).toBeEnabled();
    await allEntitiesBtn.click();
    await expect(page.locator(".cypher-box table.data-table tbody")).toContainText("CONTRACT-K");
    await expect(page.locator(".cypher-box table.data-table tbody")).not.toContainText("ASSAY-S2-P2");

    await cutoffSelect.selectOption("later");
    await expect(page.locator(".explorer-grid")).toContainText("2026-06-15T12:00:00Z");
    await expect(allEntitiesBtn).toBeEnabled();
    await allEntitiesBtn.click();
    await expect(page.locator(".cypher-box table.data-table tbody")).toContainText("CONTRACT-K");
    await expect(page.locator(".cypher-box table.data-table tbody")).not.toContainText("ASSAY-S2-P2");
    await expect(page.locator(".cypher-box table.data-table tbody")).not.toContainText("FUTURE_LAB_CORRECTION_1300Z");
    expect(pageErrors).toEqual([]);
  });

  test("Scenario C Hurricane Harvey cutoffs, UC-4 mode swing, and OT telemetry / SIS tab", async ({ page }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await signIn(page, "planner_1");
    await page.getByRole("tab", { name: "Scenario C: Harvey & UC-4" }).click();
    await expect(page.getByRole("heading", { name: /Scenario C: Hurricane Harvey/ })).toBeVisible();

    // Default 2017-08-26T12:00:00Z landfall cutoff shows UC-4 mode chart and hides post-trough EIA card
    await expect(page.getByRole("heading", { name: "UC-4 Mode-Swing LP Margin Comparison" })).toBeVisible();
    await expect(page.locator("svg.main-svg").first()).toBeVisible();
    await expect(page.getByRole("heading", { name: /Retrospective Post-Trough PyMC/ })).toHaveCount(0);

    // Pre-advisory 2017-08-24 cutoff shows PRE-ADVISORY / Nominal Ops
    const harveyCutoff = page.locator("label.control-group", { hasText: "Harvey Cutoff (UTC)" }).locator("select");
    await harveyCutoff.selectOption("2017-08-24T12:00:00Z");
    const policyTierCard = page.locator(".metric-card", { hasText: "Policy Gate Tier" });
    await expect(policyTierCard.locator(".badge")).toHaveText("PRE-ADVISORY");
    await expect(policyTierCard.locator(".metric-value")).toHaveText("Nominal Ops");

    // Post-trough 2017-09-15 cutoff reveals PyMC attribution and EIA PADD 3 60.7% trough
    await harveyCutoff.selectOption("2017-09-15T12:00:00Z");
    await expect(page.getByRole("heading", { name: /Retrospective Post-Trough PyMC/ })).toBeVisible();
    await expect(page.locator("main")).toContainText("60.7%");

    // OT Telemetry, Alarms & SIS tab renders live SDT chart, C4 PASS, alarm rows, SIS 2oo3 rows, and WM-1 PASSED
    await page.getByRole("tab", { name: "OT Telemetry, Alarms & SIS" }).click();
    await expect(page.getByRole("heading", { name: /Swinging Door Historian Trend/ })).toBeVisible();
    const c4Card = page.locator(".metric-card", { hasText: "C4 Bound Check" });
    await expect(c4Card.locator(".metric-value")).toHaveText("PASS");
    await expect(page.locator("svg.main-svg").first()).toBeVisible();

    const alarmSection = page.locator("section.panel", { hasText: "ISA-18.2 Alarm Console" });
    await expect(alarmSection.locator("tbody tr").first()).toContainText(/REFA\./);

    const sisSection = page.locator("section.panel", { hasText: "Isolated IEC 61511 SIS 2oo3 Status" });
    await expect(sisSection.locator("tbody tr").first()).toContainText("2oo3");

    const wm1Card = page.locator(".metric-card", { hasText: "WM-1 Level E" });
    await expect(wm1Card.locator(".metric-value")).toHaveText("PASSED");
    expect(pageErrors).toEqual([]);
  });

  test("Relate WASM browser Web Worker hydrates server-filtered graph, enforces RBAC in WASM, and blocks writes", async ({ page }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    // Planner sees authorized entities inside live WASM query results and NEVER sees executive confidential records
    await signIn(page, "planner_1");
    await page.getByRole("tab", { name: "Relate WASM Context Explorer" }).click();
    await expect(page.locator(".status-inline")).toContainText(/Hydrated \d+ nodes and \d+ edges in browser WASM/);
    await page.getByRole("button", { name: "All authorized entities" }).click();

    const wasmTable = page.locator(".cypher-box table.data-table tbody");
    await expect(wasmTable).toContainText("4B");
    await expect(wasmTable).toContainText("CONTRACT-K");
    await expect(wasmTable).not.toContainText("CONTRACT-EXEC-CONFIDENTIAL");
    await expect(wasmTable).not.toContainText("SECRET_VP_COUNTERPARTY_DELTA_999");

    // Write Cypher query fails closed with exact read-only guard message in the browser worker
    await page.locator("#cypher-input").fill("CREATE (x:Rogue {id: 'ROGUE'}) RETURN x");
    await page.getByRole("button", { name: "Run Cypher in Relate WASM" }).click();
    await expect(page.locator(".cypher-box .alert-error")).toContainText("read-only openCypher queries only");

    // VP Supply and Operations receives server-authorized executive contract inside the live WASM store
    await signOut(page);
    await signIn(page, "vp_supply_ops");
    await page.getByRole("tab", { name: "Relate WASM Context Explorer" }).click();
    await expect(page.locator(".status-inline")).toContainText(/Hydrated \d+ nodes and \d+ edges in browser WASM/);
    await page.getByRole("button", { name: "All authorized entities" }).click();
    await expect(page.locator(".cypher-box table.data-table tbody")).toContainText("CONTRACT-EXEC-CONFIDENTIAL");
    expect(pageErrors).toEqual([]);
  });

  test("a failed refresh keeps the confirmed write and the revision used for the next decision", async ({ page }) => {
    const policy = page.getByRole("tab", { name: "Policy Gate & Approvals" });
    const retry = page.getByRole("button", { name: "Retry this view" });
    const revision = page.getByLabel("Current Source Revision");
    const failRead = () => page.route("**/api/v1/workspace/overview?*", (route) =>
      route.fulfill({ status: 503, json: { detail: "Store busy" } }), { times: 1 });
    await signIn(page, "planner_1");
    await policy.click();
    await page.getByRole("button", { name: "Submit Tier 1 HCU Setpoint" }).click();
    const notice = page.locator(".panel .alert-ok");
    await expect(notice).toContainText("Submitted");
    const id = (await notice.innerText()).match(/PROP-UI-[A-Z0-9]+/)![0];
    const row = page.locator("tbody tr", { hasText: id });
    await expect(row).toContainText("exp rev rev-1");
    await signOut(page);

    await signIn(page, "shift_supervisor");
    await policy.click();
    const writes: string[] = [];
    page.on("request", (r) => {
      if (r.method() === "POST") writes.push(new URL(r.url()).pathname);
    });
    await revision.fill("rev-2");
    await failRead();
    await row.getByRole("button", { name: "Authorize" }).click();
    await expect(retry).toBeVisible();
    await expect.soft(page.locator("main")).toContainText(`Authorized ${id}`);
    await expect(row).toHaveCount(0);
    await retry.click();
    await expect(row).toContainText("AUTHORIZED");
    await expect.soft(revision).toHaveValue("rev-2");
    expect(writes).toEqual([`/api/v1/proposals/${id}/authorize`]);

    const result = page.waitForResponse((r) => r.url().endsWith(`/${id}/execute`));
    await row.getByRole("button", { name: "Execute" }).click();
    const response = await result;
    expect(response.request().postDataJSON().current_source_revision).toBe("rev-2");
    expect(response.status()).toBe(409);
    await expect(page.locator(".panel .alert-error")).toContainText("SOURCE_REVISION_STALE");

    await page.getByRole("tab", { name: "Saved As-Of Investigations" }).click();
    await policy.click();
    await expect(revision).toHaveValue("rev-2");
    await signOut(page);
    await signIn(page, "planner_1");
    await policy.click();
    await expect(revision).toHaveValue("rev-1");
  });

  test("retry identifies the selected branch and clears it on return to the decision", async ({ page }) => {
    await signIn(page, "planner_1");
    const branch = page.locator(".topbar-controls label").filter({ hasText: "Branch" }).locator("select");
    const child = "scn-a-child-24k";
    await expect(branch).toBeEnabled();
    await page.route("**/api/v1/workspace/overview?*", (route) =>
      route.fulfill({ status: 503, json: { detail: "Store busy" } }), { times: 1 });
    await branch.selectOption(child);
    const retry = page.getByRole("button", { name: "Retry this view" });
    await expect(retry).toBeVisible();
    await expect(branch).toBeDisabled();
    await expect(branch).toHaveValue(child);
    await retry.click();
    await expect(branch).toBeEnabled();
    await expect(branch).toHaveValue(child);
    await page.getByLabel("Knowledge Cutoff (UTC)").selectOption("2026-06-15T08:16:00Z");
    await expect(branch).toHaveValue("scn-a-baseline");
    await expect(page.locator("main")).toContainText("SCN-A-P1");
    await expect(page.locator("body")).not.toContainText(child);
  });

  test("Policy gate blocks PROHIBITED and self-approval, executes with dual control, and pins saved investigations", async ({ page }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await signIn(page, "planner_1");
    await page.getByRole("tab", { name: "Policy Gate & Approvals" }).click();
    await expect(page.getByRole("heading", { name: /Consequential Action Policy Gate/ })).toBeVisible();
    await expect(page.getByText("Current work.", { exact: false })).toBeVisible();

    // PROHIBITED action is recorded as DENIED
    await page.getByRole("button", { name: "Test PROHIBITED Action" }).click();
    await expect(page.locator(".panel .alert-ok")).toContainText("PROHIBITED");
    await expect(page.locator(".panel .alert-ok")).toContainText("DENIED");

    // Submit Tier 1 HCU setpoint as planner_1 and verify exact PROPOSER_CANNOT_APPROVE denial
    await page.getByRole("button", { name: "Submit Tier 1 HCU Setpoint" }).click();
    const submitBanner = page.locator(".panel .alert-ok");
    await expect(submitBanner).toContainText(/Submitted PROP-UI-[A-Z0-9]+/);
    const bannerText = (await submitBanner.textContent()) ?? "";
    const match = bannerText.match(/PROP-UI-[A-Z0-9]+/);
    expect(match).not.toBeNull();
    const proposalId = match![0];

    const plannerRow = page.locator("tbody tr", { hasText: proposalId });
    await expect(plannerRow).toBeVisible();
    await expect(plannerRow.getByRole("button", { name: "Execute" })).toHaveCount(0);
    await plannerRow.getByRole("button", { name: "Authorize" }).click();
    await expect(page.locator(".panel .alert-error")).toContainText("Denied: PROPOSER_CANNOT_APPROVE");

    // Switch to Shift Supervisor to authorize and execute under dual control
    await signOut(page);
    await signIn(page, "shift_supervisor");
    await page.getByRole("tab", { name: "Policy Gate & Approvals" }).click();

    const supRow = page.locator("tbody tr", { hasText: proposalId });
    await expect(supRow).toBeVisible();
    await supRow.getByRole("button", { name: "Authorize" }).click();
    await expect(page.locator(".panel .alert-ok")).toContainText(`Authorized ${proposalId}`);
    await expect(supRow).toContainText("AUTHORIZED (Shift Supervisor)");

    await signOut(page);
    await signIn(page, "planner_1");
    await page.getByRole("tab", { name: "Policy Gate & Approvals" }).click();
    await expect(plannerRow).toContainText("AUTHORIZED (Shift Supervisor)");
    await expect(plannerRow.getByRole("button", { name: "Execute" })).toHaveCount(0);
    await signOut(page);

    // Simulate a second supervisor on reads. The real service still validates every write.
    let myGrant = "";
    const seeOtherApproval = async (includeMine: boolean) => {
      await page.route("**/api/v1/proposals?*", async (route) => {
        const response = await route.fetch();
        const state = await response.json();
        const grant = state.authorizations.find((a: { proposal_id: string }) => a.proposal_id === proposalId);
        expect(grant).toBeDefined();
        myGrant = grant.auth_id;
        const other = { ...grant, auth_id: "OTHER-GRANT", approver_id: "OTHER-SUPERVISOR" };
        if (includeMine) state.authorizations.push(other);
        else Object.assign(grant, other);
        await route.fulfill({ response, json: state });
      }, { times: 1 });
      await signIn(page, "shift_supervisor");
      await page.getByRole("tab", { name: "Policy Gate & Approvals" }).click();
      await expect(supRow).toContainText("AUTHORIZED (Shift Supervisor)");
    };
    await seeOtherApproval(false);
    await expect(supRow.getByRole("button", { name: "Execute" })).toHaveCount(0);
    await signOut(page);

    await seeOtherApproval(true);
    const execution = page.waitForRequest((r) => r.url().endsWith("/" + proposalId + "/execute"));
    await supRow.getByRole("button", { name: "Execute" }).click();
    expect((await execution).postDataJSON().auth_id).toBe(myGrant);
    await expect(page.locator(".panel .alert-ok")).toContainText(`Execution result for ${proposalId}: EXECUTED`);
    await expect(supRow).toContainText("EXECUTED");

    // Saved As-Of Investigations: pin current view and verify badge transitions OPEN -> SAVED
    await page.getByRole("tab", { name: "Saved As-Of Investigations" }).click();
    await expect(page.getByText("Current work.", { exact: false })).toBeVisible();
    await page.getByRole("button", { name: "Pin Current View as Investigation" }).click();
    const pinBanner = page.locator(".panel .alert-ok");
    await expect(pinBanner).toContainText(/Pinned INV-[A-Z0-9]+/);
    const invMatch = ((await pinBanner.textContent()) ?? "").match(/INV-[A-Z0-9]+/);
    expect(invMatch).not.toBeNull();
    const invId = invMatch![0];

    const invRow = page.locator("tbody tr", { hasText: invId });
    await expect(invRow.locator(".badge")).toHaveText("OPEN");
    await invRow.getByRole("button", { name: "SAVED" }).click();
    await expect(page.locator(".panel .alert-ok")).toContainText(`Transitioned ${invId} to SAVED`);
    await expect(invRow.locator(".badge")).toHaveText("SAVED");
    expect(pageErrors).toEqual([]);
  });

  test("Evidence & Reports (PPC-018) tab enforces cutoff clamping, RBAC filtering, and renders Plotly + sandboxed HTML previews", async ({ page }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await signIn(page, "planner_1");
    await page.getByRole("tab", { name: "Evidence & Reports (PPC-018)" }).click();
    await expect(page.getByRole("heading", { name: /Observable Evidence & Reports/ })).toBeVisible();
    await expect(page.locator(".panel .badge-ok", { hasText: "0 HIDDEN LEAKS" })).toBeVisible();

    const admittedCard = page.getByTestId("evidence-admitted-count");
    await expect(admittedCard).toHaveText(/^\d+$/);
    const plannerText = (await admittedCard.textContent()) ?? "";
    const plannerCount = Number(plannerText);
    expect(plannerCount).toBeGreaterThan(0);
    // Planner must never see executive-commercial restricted items
    await expect(page.locator(".explorer-grid")).not.toContainText("EXEC/COMMERCIAL");

    // Pagination reaches all filtered artifacts beyond the first page (no silent row cap)
    const pageRange = page.getByTestId("evidence-page-range");
    await expect(pageRange).toContainText(`Showing 1-50 of ${plannerCount}`);
    await page.getByRole("button", { name: "Next Page" }).click();
    await expect(pageRange).toContainText(`Showing 51-100 of ${plannerCount}`);
    const secondPageFirstRow = page.locator(".explorer-grid tbody tr").first();
    const secondPageId = ((await secondPageFirstRow.locator("strong").textContent()) ?? "").trim();
    expect(secondPageId.length).toBeGreaterThan(0);
    await secondPageFirstRow.click();
    await expect(page.getByTestId("evidence-preview-panel")).toContainText(secondPageId);
    await expect(page.locator(`iframe[title='Sandboxed preview of ${secondPageId}']`)).toBeVisible();

    // Filter to interactive Plotly reports and verify real SVG chart + sandboxed iframe preview
    await page.getByRole("button", { name: "Plotly Reports Only" }).click();
    await expect(page.locator(".explorer-grid svg.main-svg").first()).toBeVisible();
    await expect(page.locator("iframe[title^='Sandboxed preview of ']")).toBeVisible();

    // Future 13:15:00Z cutoff must clamp to 12:00:00Z
    const cutoffSelect = page.locator("label.control-group", { hasText: "Knowledge Cutoff (UTC)" }).locator("select");
    await cutoffSelect.selectOption("later");
    await expect(page.locator(".metrics-grid")).toContainText("2026-06-15T12:00:00Z");
    await expect(page.locator(".metrics-grid")).toContainText("CLAMPED BY LOGICAL CLOCK");

    // Sign out and sign in as vp_supply_ops: must admit strictly more executive/commercial items
    await signOut(page);
    await signIn(page, "vp_supply_ops");
    await page.getByRole("tab", { name: "Evidence & Reports (PPC-018)" }).click();
    await expect(admittedCard).toHaveText(/^\d+$/);
    const vpText = (await admittedCard.textContent()) ?? "";
    const vpCount = Number(vpText);
    expect(vpCount).toBeGreaterThan(plannerCount);

    // Live browser-originated verification of exact 60s ingestion lag boundary and RBAC 404 denial
    const boundaryCheck = await page.evaluate(async (pw: string) => {
      const login = async (username: string) => {
        const body = new URLSearchParams({ username, password: pw });
        const r = await fetch("/api/v1/login/access-token", { method: "POST", body });
        return (await r.json()).access_token as string;
      };
      const [plannerTok, vpTok] = await Promise.all([login("planner_1"), login("vp_supply_ops")]);
      const vpList = await (
        await fetch("/api/v1/workspace/evidence?cutoff_utc=2026-06-15T10:30:00Z", {
          headers: { Authorization: `Bearer ${vpTok}` },
        })
      ).json();
      const commItem = vpList.items.find((it: { artifact_family: string }) => it.artifact_family === "Commercial/Trading");
      const opItem = vpList.items.find((it: { artifact_family: string }) => it.artifact_family === "Operational");
      const plannerCommStatus = (
        await fetch(`/api/v1/workspace/evidence/${encodeURIComponent(commItem.artifact_id)}/preview?cutoff_utc=2026-06-15T10:30:00Z`, {
          headers: { Authorization: `Bearer ${plannerTok}` },
        })
      ).status;
      const delivMs = Date.parse(opItem.timestamps.delivered_at);
      const ingMs = Date.parse(opItem.timestamps.ingested_at);
      const lagSeconds = Math.round((ingMs - delivMs) / 1000);
      const atPlus59Iso = new Date(delivMs + 59_000).toISOString().replace(".000Z", "Z");
      const lagAtDeliveredStatus = (
        await fetch(`/api/v1/workspace/evidence/${encodeURIComponent(opItem.artifact_id)}/preview?cutoff_utc=${encodeURIComponent(opItem.timestamps.delivered_at)}`, {
          headers: { Authorization: `Bearer ${plannerTok}` },
        })
      ).status;
      const lagAtPlus59Status = (
        await fetch(`/api/v1/workspace/evidence/${encodeURIComponent(opItem.artifact_id)}/preview?cutoff_utc=${encodeURIComponent(atPlus59Iso)}`, {
          headers: { Authorization: `Bearer ${plannerTok}` },
        })
      ).status;
      const lagAtIngestedStatus = (
        await fetch(`/api/v1/workspace/evidence/${encodeURIComponent(opItem.artifact_id)}/preview?cutoff_utc=${encodeURIComponent(opItem.timestamps.ingested_at)}`, {
          headers: { Authorization: `Bearer ${plannerTok}` },
        })
      ).status;
      return { plannerCommStatus, lagSeconds, lagAtDeliveredStatus, lagAtPlus59Status, lagAtIngestedStatus };
    }, E2E_PASSWORD);
    expect(boundaryCheck.plannerCommStatus).toBe(404);
    expect(boundaryCheck.lagSeconds).toBe(60);
    expect(boundaryCheck.lagAtDeliveredStatus).toBe(404);
    expect(boundaryCheck.lagAtPlus59Status).toBe(404);
    expect(boundaryCheck.lagAtIngestedStatus).toBe(200);
    expect(pageErrors).toEqual([]);
  });
});
