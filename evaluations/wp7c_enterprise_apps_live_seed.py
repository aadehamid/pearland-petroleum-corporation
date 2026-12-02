#!/usr/bin/env python3
"""Deterministic observable payload builders and live verifier for ADR-0080 WP-7C enterprise apps.

Builds strictly observable SYNTHETIC Refinery A payloads from canonical golden sources:
- `crm` (Twenty CRM v1.0): 12 wholesale customers from `fixtures/golden/refinery_a_design_basis.yaml`
- `erp` (ERPNext v15.58.0): SITE-REF-A Unit 5A operational/turnaround items (ADR-0079) + 12 customers
- `catalog` (OpenMetadata 1.6.0): 22 frozen OT tags from `fixtures/golden/refinery_a_ot_tags.yaml`

Never reads, references, or emits any `pearland-petroleum-hidden` or hidden-truth token.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import http.cookiejar
import json
from pathlib import Path
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DESIGN_BASIS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_design_basis.yaml"
OT_TAGS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_ot_tags.yaml"
EVIDENCE_PATH = REPO_ROOT / "fixtures" / "golden" / "wp7c_enterprise_apps_evidence.json"

FORBIDDEN_HIDDEN_TOKENS = (
    "pearland-petroleum-hidden",
    "r2-hidden",
    "evaluation/hidden",
    "hidden_evaluation_ledger",
    "hidden_truth",
    "secret_vp_counterparty",
)


def _canonical_json_bytes(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def compute_evidence_digest(payload: dict[str, Any]) -> str:
    """Compute deterministic SHA-256 digest over evidence payload excluding `evidence_sha256`."""
    body = {k: v for k, v in payload.items() if k != "evidence_sha256"}
    return hashlib.sha256(_canonical_json_bytes(body)).hexdigest()


def scan_for_hidden_leaks(obj: Any, *, max_depth: int = 32) -> list[str]:
    """Recursively scan arbitrary JSON-compatible structures (keys and values) for hidden tokens."""
    hits: list[str] = []

    def _walk(node: Any, path: str, depth: int) -> None:
        if depth > max_depth:
            hits.append(f"max_depth_exceeded:{path}")
            return
        if isinstance(node, dict):
            for k, v in node.items():
                k_str = str(k)
                k_low = k_str.lower()
                for tok in FORBIDDEN_HIDDEN_TOKENS:
                    if tok in k_low:
                        hits.append(f"key:{path}.{k_str}:{tok}")
                _walk(v, f"{path}.{k_str}", depth + 1)
        elif isinstance(node, (list, tuple)):
            for idx, item in enumerate(node):
                _walk(item, f"{path}[{idx}]", depth + 1)
        elif isinstance(node, str):
            low = node.lower()
            for tok in FORBIDDEN_HIDDEN_TOKENS:
                if tok in low:
                    hits.append(f"val:{path}:{tok}")

    _walk(obj, "$", 0)
    return hits


def build_crm_customer_payloads(design_basis: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Build Twenty CRM v1.0 `/rest/companies` payloads for the 12 Refinery A wholesale customers."""
    basis = design_basis or yaml.safe_load(DESIGN_BASIS_PATH.read_text(encoding="utf-8"))
    customers = basis.get("customers", [])
    payloads: list[dict[str, Any]] = []
    for cust in customers:
        slug = str(cust["id"]).lower().replace("-", "")
        payloads.append(
            {
                "name": f"{cust['id']} - {cust['name']}",
                "domainName": {
                    "primaryLinkUrl": f"https://{slug}.ppc-synthetic.example",
                    "primaryLinkLabel": str(cust["id"]),
                },
                "address": {
                    "addressCity": str(cust["primary_terminal"]),
                    "addressState": "TX",
                    "addressCountry": "US",
                },
                "annualRecurringRevenue": {
                    "amountMicros": int(
                        round(
                            float(cust["contract_bbl_per_day"])
                            * float(cust["penalty_usd_per_bbl"])
                            * 365.0
                            * 1_000_000
                        )
                    ),
                    "currencyCode": "USD",
                },
            }
        )
    if scan_for_hidden_leaks(payloads):
        raise ValueError("Forbidden hidden token detected in CRM payloads")
    return payloads


def build_erp_refinery_a_payloads(
    design_basis: dict[str, Any] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Build ERPNext v15.58.0 observable SITE-REF-A Unit 5A items and 12 wholesale customers."""
    basis = design_basis or yaml.safe_load(DESIGN_BASIS_PATH.read_text(encoding="utf-8"))
    units = basis.get("units", [])
    unit_5a = next((u for u in units if str(u.get("id")) == "5A"), None)
    if unit_5a is None:
        raise ValueError("Canonical Unit 5A missing from refinery_a_design_basis.yaml")
    cap_bpsd = int(round(float(unit_5a["capacity_bbl_per_day"])))
    items = [
        {
            "item_code": "REFA-U5A-DHT-FEED",
            "item_name": f"SITE-REF-A Unit 5A {unit_5a['name']} Feed",
            "item_group": "Refinery A Observable",
            "stock_uom": "bbl",
            "is_stock_item": 0,
            "description": f"Observable SYNTHETIC Unit 5A ({cap_bpsd:,} BPSD) feed item",
        },
        {
            "item_code": "REFA-U5A-ULSD-PROD",
            "item_name": "SITE-REF-A Unit 5A ULSD Blend Component",
            "item_group": "Refinery A Observable",
            "stock_uom": "bbl",
            "is_stock_item": 0,
            "description": "Observable SYNTHETIC Unit 5A ULSD product item",
        },
        {
            "item_code": "REFA-U5A-TAR-WORKLIST",
            "item_name": "SITE-REF-A Unit 5A Turnaround Work Package (ADR-0079)",
            "item_group": "Refinery A Observable",
            "stock_uom": "bbl",
            "is_stock_item": 0,
            "description": "Observable SYNTHETIC TAR-5A-2028 turnaround maintenance item",
        },
    ]
    customers = [
        {
            "customer_name": f"{cust['id']} - {cust['name']}",
            "customer_type": "Company",
            "customer_group": "PPC Wholesale",
            "territory": "PADD 3 USGC",
        }
        for cust in basis.get("customers", [])
    ]
    bundle = {"items": items, "customers": customers}
    if scan_for_hidden_leaks(bundle):
        raise ValueError("Forbidden hidden token detected in ERP payloads")
    return bundle


def build_catalog_ot_tag_table_payload(ot_tags_doc: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build OpenMetadata 1.6.0 Table payload covering all 22 frozen observable Refinery A OT tags."""
    ot = ot_tags_doc or yaml.safe_load(OT_TAGS_PATH.read_text(encoding="utf-8"))
    tags = ot.get("tags", [])
    payload = {
        "service": {
            "name": "ppc_refinery_a_observable_ot",
            "displayName": "Pearland Refinery A Observable OT Historian",
            "description": "Observable SYNTHETIC Refinery A OT telemetry catalog (SITE-REF-A, ADR-0080).",
            "serviceType": "Postgres",
            "connection": {
                "config": {
                    "type": "Postgres",
                    "hostPort": "127.0.0.1:5432",
                    "username": "ppc_observable",
                    "database": "ppc_observable",
                }
            },
        },
        "database": {
            "name": "site_ref_a_observable",
            "service": "ppc_refinery_a_observable_ot",
            "description": "SITE-REF-A observable operational database (SYNTHETIC)",
        },
        "schema": {
            "name": "ot_historian",
            "database": "ppc_refinery_a_observable_ot.site_ref_a_observable",
            "description": f"Sparkplug group {ot.get('sparkplug_group_id', 'PPC_SITE_REF_A')} historian schema",
        },
        "table": {
            "name": "refinery_a_ot_tags_22",
            "databaseSchema": "ppc_refinery_a_observable_ot.site_ref_a_observable.ot_historian",
            "description": "22 frozen observable Refinery A OT tags (ADR-0069 / ADR-0080)",
            "columns": [
                {
                    "name": str(t["tag_id"]),
                    "dataType": "DOUBLE",
                    "description": (
                        f"equipment={t['equipment_id']} property={t['property']} "
                        f"unit={t['native_unit']} cadence={t['sample_seconds']}s "
                        f"range={t['eu_range']} provenance={t['provenance_class']}"
                    ),
                }
                for t in tags
            ],
        },
    }
    if scan_for_hidden_leaks(payload):
        raise ValueError("Forbidden hidden token detected in OpenMetadata catalog payload")
    return payload


def seed_and_verify_crm(
    *,
    base_url: str = "http://127.0.0.1:3002",
    admin_email: str = "commercial-ops@pearland-petroleum.example",
    admin_password: str = "PpcLocalDemo!2026",
) -> dict[str, Any]:
    """Seed 12 Refinery A customers into live Twenty CRM v1.0 and verify REST read-back."""

    def gql(query: str, variables: dict[str, Any] | None = None, token: str | None = None) -> dict[str, Any]:
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(
            f"{base_url}/graphql",
            data=json.dumps({"query": query, "variables": variables or {}}).encode("utf-8"),
            headers=headers,
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def rest(method: str, path: str, body: dict[str, Any] | None = None, token: str | None = None) -> dict[str, Any]:
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))

    health = json.loads(urllib.request.urlopen(f"{base_url}/healthz", timeout=15).read().decode("utf-8"))
    if health.get("status") != "ok":
        raise RuntimeError(f"Twenty CRM healthz not ok: {health}")

    signup = gql(
        "mutation SignUp($email: String!, $password: String!) { "
        "signUp(email: $email, password: $password) { tokens { accessToken { token } } } }",
        {"email": admin_email, "password": admin_password},
    )
    if "data" in signup and signup["data"]:
        agnostic_token = signup["data"]["signUp"]["tokens"]["accessToken"]["token"]
    else:
        signin = gql(
            "mutation SignIn($email: String!, $password: String!) { "
            "signIn(email: $email, password: $password) { tokens { accessToken { token } } } }",
            {"email": admin_email, "password": admin_password},
        )
        agnostic_token = signin["data"]["signIn"]["tokens"]["accessToken"]["token"]

    new_ws = gql(
        "mutation { signUpInNewWorkspace { workspace { id } loginToken { token } } }",
        token=agnostic_token,
    )
    login_tok = new_ws["data"]["signUpInNewWorkspace"]["loginToken"]["token"]
    auth = gql(
        "mutation GetAuth($loginToken: String!, $origin: String!) { "
        "getAuthTokensFromLoginToken(loginToken: $loginToken, origin: $origin) { "
        "tokens { accessToken { token } } } }",
        {"loginToken": login_tok, "origin": base_url},
    )
    ws_token = auth["data"]["getAuthTokensFromLoginToken"]["tokens"]["accessToken"]["token"]
    gql(
        "mutation Activate($data: ActivateWorkspaceInput!) { "
        "activateWorkspace(data: $data) { id displayName activationStatus } }",
        {"data": {"displayName": "Pearland Refinery A Commercial"}},
        token=ws_token,
    )

    payloads = build_crm_customer_payloads()
    for p in payloads:
        rest("POST", "/rest/companies", body=p, token=ws_token)

    fetched = rest("GET", "/rest/companies?limit=50", token=ws_token)
    ppc_names = sorted(
        c["name"] for c in fetched["data"]["companies"] if str(c.get("name", "")).startswith("CUST-")
    )
    if len(ppc_names) != 12:
        raise RuntimeError(f"Expected 12 seeded Refinery A CRM customers, found {len(ppc_names)}")
    if scan_for_hidden_leaks(fetched):
        raise RuntimeError("Hidden leak detected in Twenty CRM read-back")
    return {"profile": "crm", "seeded_customers": len(ppc_names), "hidden_leaks": 0}


def seed_and_verify_erp(
    *,
    base_url: str = "http://127.0.0.1:8080",
    site_host: str = "ppc.localhost",
    admin_password: str = "ppc_erp_admin_change_me",
) -> dict[str, Any]:
    """Seed SITE-REF-A Unit 5A items and 12 customers into live ERPNext v15.58.0 and verify read-back."""
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

    def req(method: str, path: str, payload: dict[str, Any] | None = None) -> tuple[int, Any]:
        headers = {"Host": site_host, "Accept": "application/json"}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        r = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
        try:
            with opener.open(r, timeout=30) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8")

    st, ping = req("GET", "/api/method/ping")
    if st != 200 or ping.get("message") != "pong":
        raise RuntimeError(f"ERPNext ping failed: {st} {ping}")
    st, _ = req("POST", "/api/method/login", {"usr": "Administrator", "pwd": admin_password})
    if st != 200:
        raise RuntimeError(f"ERPNext admin login failed: {st}")

    for doctype, body in (
        ("Item Group", {"item_group_name": "Refinery A Observable", "is_group": 0}),
        ("UOM", {"uom_name": "bbl"}),
        ("Customer Group", {"customer_group_name": "PPC Wholesale", "is_group": 0}),
        ("Territory", {"territory_name": "PADD 3 USGC", "is_group": 0}),
    ):
        req("POST", f"/api/resource/{urllib.parse.quote(doctype)}", body)

    bundle = build_erp_refinery_a_payloads()
    for item in bundle["items"]:
        st, res = req("POST", "/api/resource/Item", item)
        if st not in (200, 409):
            raise RuntimeError(f"Failed creating ERPNext item {item['item_code']}: {st} {res}")
    for cust in bundle["customers"]:
        st, res = req("POST", "/api/resource/Customer", cust)
        if st not in (200, 409):
            raise RuntimeError(f"Failed creating ERPNext customer {cust['customer_name']}: {st} {res}")

    i_filt = urllib.parse.quote(json.dumps([["item_code", "like", "REFA-U5A-%"]]))
    c_filt = urllib.parse.quote(json.dumps([["customer_name", "like", "CUST-%"]]))
    _, items_rb = req("GET", f"/api/resource/Item?filters={i_filt}&limit_page_length=20")
    _, custs_rb = req("GET", f"/api/resource/Customer?filters={c_filt}&limit_page_length=20")
    if len(items_rb["data"]) != 3 or len(custs_rb["data"]) != 12:
        raise RuntimeError(
            f"Unexpected ERPNext read-back counts: items={len(items_rb['data'])}, customers={len(custs_rb['data'])}"
        )
    if scan_for_hidden_leaks({"items": items_rb, "customers": custs_rb}):
        raise RuntimeError("Hidden leak detected in ERPNext read-back")
    return {
        "profile": "erp",
        "seeded_unit_5a_items": len(items_rb["data"]),
        "seeded_customers": len(custs_rb["data"]),
        "hidden_leaks": 0,
    }


def seed_and_verify_catalog(
    *,
    base_url: str = "http://127.0.0.1:8585/api/v1",
    admin_email: str = "admin@open-metadata.org",
    admin_password: str = "admin",
) -> dict[str, Any]:
    """Seed 22 frozen observable Refinery A OT tags into live OpenMetadata 1.6.0 and verify read-back."""

    def om(method: str, path: str, body: dict[str, Any] | None = None, token: str | None = None) -> tuple[int, Any]:
        headers = {"Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8")

    pw_b64 = base64.b64encode(admin_password.encode("utf-8")).decode("ascii")
    st, login = om("POST", "/users/login", {"email": admin_email, "password": pw_b64})
    if st != 200:
        raise RuntimeError(f"OpenMetadata login failed: {st} {login}")
    token = login["accessToken"]

    payload = build_catalog_ot_tag_table_payload()
    for path, body in (
        ("/services/databaseServices", payload["service"]),
        ("/databases", payload["database"]),
        ("/databaseSchemas", payload["schema"]),
        ("/tables", payload["table"]),
    ):
        st, res = om("PUT", path, body, token=token)
        if st not in (200, 201):
            raise RuntimeError(f"OpenMetadata PUT {path} failed: {st} {res}")

    fqn = "ppc_refinery_a_observable_ot.site_ref_a_observable.ot_historian.refinery_a_ot_tags_22"
    st, read_back = om("GET", f"/tables/name/{fqn}", token=token)
    if st != 200:
        raise RuntimeError(f"OpenMetadata table read-back failed: {st} {read_back}")
    cols = [c["name"] for c in read_back.get("columns", [])]
    if len(cols) != 22:
        raise RuntimeError(f"Expected 22 OpenMetadata OT tag columns, got {len(cols)}")
    if scan_for_hidden_leaks(read_back):
        raise RuntimeError("Hidden leak detected in OpenMetadata read-back")
    return {"profile": "catalog", "seeded_ot_tags": len(cols), "hidden_leaks": 0}


def main() -> int:
    parser = argparse.ArgumentParser(description="Live seed and verify WP-7C enterprise profiles.")
    parser.add_argument("profile", choices=("crm", "erp", "catalog"))
    args = parser.parse_args()
    if args.profile == "crm":
        res = seed_and_verify_crm()
    elif args.profile == "erp":
        res = seed_and_verify_erp()
    else:
        res = seed_and_verify_catalog()
    print(json.dumps(res, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
