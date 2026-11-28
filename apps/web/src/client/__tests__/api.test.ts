import { afterEach, describe, expect, it, vi } from "vitest";
import { fetchGraphPackage, loginAccessToken } from "../api";

afterEach(() => {
  vi.restoreAllMocks();
});

describe("FastAPI full-stack client contract (ADR-0063)", () => {
  it("posts OAuth2 form credentials to /api/v1/login/access-token", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ access_token: "tok.sig", token_type: "bearer" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    const token = await loginAccessToken("planner_1", "ppc-fixture-dev-only");
    expect(token).toBe("tok.sig");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/v1/login/access-token");
    expect(init?.method).toBe("POST");
    expect(String(init?.body)).toContain("username=planner_1");
  });

  it("sends Bearer token without any spoofable X-Role header on /api/v1/graph/package", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ nodes: [], edges: [], model_quantified_cards: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    await fetchGraphPackage("signed.token", "scn-a-baseline", "2026-06-15T10:30:00Z");
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe(
      "/api/v1/graph/package?branch_id=scn-a-baseline&cutoff_utc=2026-06-15T10%3A30%3A00Z",
    );
    const headers = new Headers(init?.headers);
    expect(headers.get("Authorization")).toBe("Bearer signed.token");
    expect(headers.has("X-Role")).toBe(false);
  });

  it("surfaces plain-text HTTP errors cleanly without throwing JSON SyntaxError", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response("Bad Gateway", { status: 502, headers: { "Content-Type": "text/plain" } }),
    );
    await expect(
      fetchGraphPackage("signed.token", "scn-a-baseline", "2026-06-15T10:30:00Z"),
    ).rejects.toThrow("Bad Gateway");
  });
});
