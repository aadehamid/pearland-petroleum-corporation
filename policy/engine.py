#!/usr/bin/env python3
"""Service-side ACID Policy-as-Code Gate (WP-3B, ADR-0056 G3-b, AGENT-001 §1, PO-10).

Reads schemas/policy_thresholds.yaml directly and enforces server-side:
- PROHIBITED actions always resolve to DENIED (never approvable or executable).
- AUTO_EXECUTE enforces zero physical/commercial/financial effect limits across all 7 effect
  magnitudes (and rejects non-finite NaN/Inf estimates) plus the 20/agent/logical-hour rate cap
  at BOTH classification and execution time.
- Required numeric estimates per action class: missing estimate counts as exceeded and escalates tier.
- Payload-to-metrics cross-check (_effective_metrics) prevents smuggling large payloads under small metrics;
  payload_digest binds the canonical payload and is verified at authorization and execution;
  expected_source_revision is persisted on the proposal and verified at execution, while policy_version
  is persisted on proposal and authorization rows and verified at both authorization and execution;
  metrics and decision_id are persisted on action_proposals (metrics conservatively merged at submission).
- proposer != approver and agents can never approve; supports session-bound authorization via AuthRBACStore.
- Clean single-use ActionReceipt execution with transaction rollback on error and mandatory
  current_source_revision freshness check (fails closed if omitted).
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import yaml


# Required numeric estimates per action_type (ADR-0056 G3-b: missing required estimate escalates tier)
REQUIRED_ACTION_METRICS: dict[str, tuple[str, ...]] = {
    "feed_rate_change_inside_envelope": ("margin_effect_usd", "rate_change_bbl_per_day", "rate_change_pct"),
    "unit_mode_change_inside_envelope": ("margin_effect_usd",),
    "cdu_vdu_cut_point_shift": ("margin_effect_usd", "cut_point_shift_c"),
    "in_refinery_tank_transfer": ("margin_effect_usd", "volume_bbl_60f"),
    "larger_feed_rate_change": ("margin_effect_usd", "volume_bbl_60f"),
    "max_distillate_or_max_gasoline_mode_swing": ("margin_effect_usd",),
    "inter_terminal_transfer": ("margin_effect_usd", "volume_bbl_60f"),
    "spot_purchase_or_sale": ("margin_effect_usd", "volume_bbl_60f", "notional_usd"),
    "delivery_reschedule": ("margin_effect_usd", "delivery_reschedule_hours"),
    "reroute_held_lot_to_another_hold": ("margin_effect_usd", "volume_bbl_60f"),
}


# A replay supplies a fixed logical instant. The workspace passes its server
# clock so a queued writer takes its reading after acquiring the SQLite lock.
DecisionTime = datetime | Callable[[], datetime]


def _decision_time(source: DecisionTime) -> datetime:
    return source() if callable(source) else source


def _event_time(now_utc: datetime, *, timespec: str = "auto") -> str:
    return now_utc.astimezone(timezone.utc).isoformat(timespec=timespec).replace("+00:00", "Z")


def recorded_at_utc(instant: datetime) -> str:
    """An explicit .000000 distinguishes an exact write from an older, truncated second."""
    return _event_time(instant, timespec="microseconds")


def canonical_digest(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _effective_metrics(payload: Mapping[str, Any], metrics: Mapping[str, Any]) -> dict[str, Any]:
    """Cross-check and derive threshold magnitudes from payload + metrics using conservative max magnitudes."""
    merged = dict(metrics)
    for field in (
        "margin_effect_usd",
        "rate_change_bbl_per_day",
        "rate_change_pct",
        "cut_point_shift_c",
        "volume_bbl_60f",
        "notional_usd",
        "delivery_reschedule_hours",
    ):
        p_val = payload.get(field)
        m_val = merged.get(field)
        if p_val is not None:
            if isinstance(p_val, bool):
                raise ValueError(f"Non-numeric payload metric {field}={p_val!r}")
            try:
                pf = float(p_val)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"Non-numeric payload metric {field}={p_val!r}") from exc
            if not math.isfinite(pf):
                raise ValueError(f"Non-finite payload metric {field}={p_val!r}")
        if m_val is not None:
            if isinstance(m_val, bool):
                raise ValueError(f"Non-numeric metric {field}={m_val!r}")
            try:
                mf = float(m_val)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"Non-numeric metric {field}={m_val!r}") from exc
            if not math.isfinite(mf):
                raise ValueError(f"Non-finite metric {field}={m_val!r}")
        if p_val is not None and m_val is not None:
            if abs(float(p_val)) > abs(float(m_val)):
                merged[field] = float(p_val)
        elif p_val is not None and m_val is None:
            merged[field] = float(p_val)

    # Reject non-finite or non-numeric auxiliary numeric fields in BOTH payload and metrics
    for aux_field in ("feed_bbl_per_day", "baseline_feed_bbl_per_day", "pinned_price_usd_per_bbl"):
        for container_name, container in (("payload", payload), ("metrics", merged)):
            aux_val = container.get(aux_field)
            if aux_val is not None:
                if isinstance(aux_val, bool):
                    raise ValueError(f"Non-numeric {container_name} field {aux_field}={aux_val!r}")
                try:
                    af = float(aux_val)
                except (TypeError, ValueError, OverflowError) as exc:
                    raise ValueError(f"Non-numeric {container_name} field {aux_field}={aux_val!r}") from exc
                if not math.isfinite(af):
                    raise ValueError(f"Non-finite {container_name} field {aux_field}={aux_val!r}")

    # Derive rate_change_bbl_per_day AND rate_change_pct whenever BOTH feed_bbl_per_day and
    # baseline_feed_bbl_per_day are provided. When feed_bbl_per_day is given without a baseline,
    # neither increases nor cuts can be bounded from target feed alone, so all caller-attested
    # metrics are preserved and classify_proposal treats the omitted baseline under ADR-0056's
    # recorded `missing_estimate_counts_as_exceeded` rule.
    feed_val = payload.get("feed_bbl_per_day") if payload.get("feed_bbl_per_day") is not None else merged.get("feed_bbl_per_day")
    base_val = (
        payload.get("baseline_feed_bbl_per_day")
        if payload.get("baseline_feed_bbl_per_day") is not None
        else merged.get("baseline_feed_bbl_per_day")
    )
    if feed_val is not None and base_val is not None:
        feed_f = float(feed_val)
        base_f = float(base_val)
        if base_f <= 0.0:
            raise ValueError(f"baseline_feed_bbl_per_day must be positive, got {base_val!r}")
        implied_delta = abs(feed_f - base_f)
        implied_pct = 100.0 * implied_delta / base_f
        if merged.get("rate_change_bbl_per_day") is None or implied_delta > abs(float(merged["rate_change_bbl_per_day"])):
            merged["rate_change_bbl_per_day"] = implied_delta
        if merged.get("rate_change_pct") is None or implied_pct > abs(float(merged["rate_change_pct"])):
            merged["rate_change_pct"] = implied_pct

    # Derive notional_usd per schemas/policy_thresholds.yaml formula: volume_bbl_60F * pinned_price_usd_per_bbl
    price_val = (
        payload.get("pinned_price_usd_per_bbl")
        if payload.get("pinned_price_usd_per_bbl") is not None
        else merged.get("pinned_price_usd_per_bbl")
    )
    vol_val = merged.get("volume_bbl_60f")
    if vol_val is not None and price_val is not None:
        implied_notional = abs(float(vol_val)) * abs(float(price_val))
        if not math.isfinite(implied_notional):
            raise ValueError("Derived notional_usd overflowed to non-finite value")
        if merged.get("notional_usd") is None or implied_notional > abs(float(merged["notional_usd"])):
            merged["notional_usd"] = implied_notional

    return merged


class PolicyGateService:
    """ACID ActionProposal -> ActionAuthorization -> ActionReceipt engine."""

    def __init__(self, thresholds_path: str | Path, db_path: str | Path, *, check_same_thread: bool = True):
        self.thresholds = yaml.safe_load(Path(thresholds_path).read_text(encoding="utf-8"))
        self.policy_version = str(self.thresholds.get("policy_version", "1.0.0"))
        t1_cfg = self.thresholds["authority_classes"]["REQUIRE_APPROVAL_TIER_1"]
        t2_cfg = self.thresholds["authority_classes"]["REQUIRE_APPROVAL_TIER_2"]
        self.tier2_action_domains: dict[str, str] = dict(t2_cfg.get("action_domains", {}))
        for act in (*t1_cfg["allowed_actions"], *t2_cfg["allowed_actions"]):
            dom = self.tier2_action_domains.get(act)
            if dom not in t2_cfg["approver_roles"]:
                raise ValueError(
                    f"schemas/policy_thresholds.yaml missing valid action_domains mapping for {act!r}: {dom!r}"
                )
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), isolation_level=None, check_same_thread=check_same_thread)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS action_proposals (
                proposal_id TEXT PRIMARY KEY,
                decision_id TEXT NOT NULL,
                branch_id TEXT NOT NULL,
                action_type TEXT NOT NULL,
                proposer_id TEXT NOT NULL,
                proposer_is_agent INTEGER NOT NULL,
                authority_class TEXT NOT NULL,
                required_tier INTEGER,
                required_approver_role TEXT,
                policy_result TEXT NOT NULL,
                policy_version TEXT NOT NULL,
                expected_source_revision TEXT NOT NULL,
                payload_digest TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                metrics_json TEXT NOT NULL,
                created_at_utc TEXT NOT NULL,
                expires_at_utc TEXT
            );
            CREATE TABLE IF NOT EXISTS action_authorizations (
                auth_id TEXT PRIMARY KEY,
                proposal_id TEXT NOT NULL,
                branch_id TEXT NOT NULL,
                approver_id TEXT NOT NULL,
                approver_role TEXT NOT NULL,
                payload_digest TEXT NOT NULL,
                policy_version TEXT NOT NULL,
                authorized_at_utc TEXT NOT NULL,
                expires_at_utc TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS action_receipts (
                idempotency_key TEXT PRIMARY KEY,
                proposal_id TEXT NOT NULL UNIQUE,
                auth_id TEXT,
                branch_id TEXT NOT NULL,
                proposer_id TEXT NOT NULL,
                authority_class TEXT NOT NULL,
                payload_digest TEXT NOT NULL,
                source_revision TEXT NOT NULL,
                execution_status TEXT NOT NULL,
                executed_at_utc TEXT NOT NULL
            );
            """
        )

    def _auto_execute_count_last_hour(self, proposer_id: str, now_utc: datetime) -> int:
        # This guards a current write. Include every prior commit since the cutoff,
        # even if a different writer has a faster clock.
        cutoff = now_utc - timedelta(hours=1)
        # Old writers dropped fractions. Keep their entire last second in the window.
        legacy_second = _event_time(cutoff, timespec="seconds")
        row = self.conn.execute(
            """
            SELECT COUNT(*) AS cnt FROM action_receipts
            WHERE proposer_id = ? AND authority_class = 'AUTO_EXECUTE'
              AND (rtrim(executed_at_utc, 'Z') >= ? OR executed_at_utc = ?)
            """,
            (proposer_id, _event_time(cutoff).removesuffix("Z"), legacy_second),
        ).fetchone()
        return int(row["cnt"]) if row else 0

    def classify_proposal(
        self,
        action_type: str,
        metrics: Mapping[str, Any],
        payload: Mapping[str, Any] | None = None,
        *,
        proposer_id: str | None = None,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """Classify an action against schemas/policy_thresholds.yaml (ADR-0056 G3-b)."""
        classes = self.thresholds["authority_classes"]
        eff_metrics = _effective_metrics(payload or {}, metrics)

        if action_type in classes["PROHIBITED"]["prohibited_actions"]:
            return {
                "authority_class": "PROHIBITED",
                "policy_result": "DENIED",
                "tier": None,
                "required_approver_role": None,
                "expiry_minutes": None,
                "policy_version": self.policy_version,
            }

        has_feed_target = (payload or {}).get("feed_bbl_per_day") is not None or metrics.get("feed_bbl_per_day") is not None
        has_baseline_feed = (
            (payload or {}).get("baseline_feed_bbl_per_day") is not None
            or metrics.get("baseline_feed_bbl_per_day") is not None
        )
        unverifiable_feed_target = has_feed_target and not has_baseline_feed

        if action_type in classes["AUTO_EXECUTE"]["allowed_actions"]:
            auto_lim = classes["AUTO_EXECUTE"]["limits"]
            max_hr = int(auto_lim["max_executions_per_agent_per_logical_hour"])
            exceeds_auto_limits = (
                unverifiable_feed_target
                or abs(float(eff_metrics.get("volume_bbl_60f") or 0.0)) > float(auto_lim["max_volume_bbl_60f"])
                or abs(float(eff_metrics.get("margin_effect_usd") or 0.0)) > float(auto_lim["max_margin_effect_usd"])
                or abs(float(eff_metrics.get("notional_usd") or 0.0)) > float(auto_lim["max_notional_usd"])
                or abs(float(eff_metrics.get("rate_change_bbl_per_day") or 0.0)) > 0.0
                or abs(float(eff_metrics.get("rate_change_pct") or 0.0)) > 0.0
                or abs(float(eff_metrics.get("cut_point_shift_c") or 0.0)) > 0.0
                or abs(float(eff_metrics.get("delivery_reschedule_hours") or 0.0)) > 0.0
            )
            rate_exceeded = bool(
                proposer_id and now_utc and self._auto_execute_count_last_hour(proposer_id, now_utc) >= max_hr
            )
            if not exceeds_auto_limits and not rate_exceeded:
                return {
                    "authority_class": "AUTO_EXECUTE",
                    "policy_result": "AUTO_EXECUTED",
                    "tier": 0,
                    "required_approver_role": None,
                    "expiry_minutes": None,
                    "policy_version": self.policy_version,
                }
            if rate_exceeded and not exceeds_auto_limits:
                t1 = classes["REQUIRE_APPROVAL_TIER_1"]
                return {
                    "authority_class": "REQUIRE_APPROVAL",
                    "policy_result": "PENDING_APPROVAL",
                    "tier": 1,
                    "required_approver_role": t1["approver_roles"]["default"],
                    "expiry_minutes": int(t1["expiry_logical_minutes"]),
                    "policy_version": self.policy_version,
                    "rate_limit_escalated": True,
                }
            # Exceeding AUTO_EXECUTE zero-effect limits falls through to higher-tier evaluation/escalation!

        required = REQUIRED_ACTION_METRICS.get(action_type, ("margin_effect_usd",))
        # Under ADR-0056 global_invariants.missing_estimate_counts_as_exceeded, omitting baseline_feed_bbl_per_day
        # when feed_bbl_per_day is specified leaves the feed change magnitude (increase or cut) unverifiable.
        missing_required = any(eff_metrics.get(k) is None for k in required) or unverifiable_feed_target

        margin_usd = eff_metrics.get("margin_effect_usd")
        vol_bbl = eff_metrics.get("volume_bbl_60f")
        notional_usd = eff_metrics.get("notional_usd")
        rate_chg_bbl = eff_metrics.get("rate_change_bbl_per_day")
        rate_chg_pct = eff_metrics.get("rate_change_pct")
        cut_shift_c = eff_metrics.get("cut_point_shift_c")
        resched_h = eff_metrics.get("delivery_reschedule_hours")

        t1 = classes["REQUIRE_APPROVAL_TIER_1"]
        t2 = classes["REQUIRE_APPROVAL_TIER_2"]

        if not missing_required and action_type in t1["allowed_actions"]:
            lim = t1["limits"]
            within_t1 = (
                margin_usd is not None
                and abs(float(margin_usd)) <= lim["max_margin_effect_usd"]
                and (rate_chg_bbl is None or abs(float(rate_chg_bbl)) <= lim["max_rate_change_bbl_per_day"])
                and (rate_chg_pct is None or abs(float(rate_chg_pct)) <= lim["max_rate_change_pct"])
                and (cut_shift_c is None or abs(float(cut_shift_c)) <= lim["max_cut_point_shift_c"])
                and (vol_bbl is None or abs(float(vol_bbl)) <= lim["max_transfer_volume_bbl_60f"])
            )
            if within_t1:
                return {
                    "authority_class": "REQUIRE_APPROVAL",
                    "policy_result": "PENDING_APPROVAL",
                    "tier": 1,
                    "required_approver_role": t1["approver_roles"]["default"],
                    "expiry_minutes": int(t1["expiry_logical_minutes"]),
                    "policy_version": self.policy_version,
                }

        if not missing_required and (action_type in t2["allowed_actions"] or action_type in t1["allowed_actions"]):
            lim = t2["limits"]
            within_t2 = (
                margin_usd is not None
                and abs(float(margin_usd)) <= lim["max_margin_effect_usd"]
                and (vol_bbl is None or abs(float(vol_bbl)) <= lim["max_volume_bbl_60f"])
                and (rate_chg_bbl is None or abs(float(rate_chg_bbl)) <= lim["max_volume_bbl_60f"])
                and (notional_usd is None or abs(float(notional_usd)) <= lim["max_notional_usd"])
                and (cut_shift_c is None or abs(float(cut_shift_c)) <= lim["max_cut_point_shift_c"])
                and (resched_h is None or abs(float(resched_h)) <= lim["max_delivery_reschedule_hours"])
            )
            if within_t2 and action_type in self.tier2_action_domains:
                domain = self.tier2_action_domains[action_type]
                role = t2["approver_roles"][domain]
                return {
                    "authority_class": "REQUIRE_APPROVAL",
                    "policy_result": "PENDING_APPROVAL",
                    "tier": 2,
                    "required_approver_role": role,
                    "expiry_minutes": int(t2["expiry_logical_minutes"]),
                    "policy_version": self.policy_version,
                }

        # ESCALATE expiry uses YAML ESCALATE.expiry_logical_minutes if defined, else Tier 2 expiry from YAML
        esc_expiry = int(classes["ESCALATE"].get("expiry_logical_minutes", t2["expiry_logical_minutes"]))
        return {
            "authority_class": "ESCALATE",
            "policy_result": "ESCALATED",
            "tier": 3,
            "required_approver_role": classes["ESCALATE"]["approver_roles"]["default"],
            "expiry_minutes": esc_expiry,
            "policy_version": self.policy_version,
            "requires_new_decision_id": bool(classes["ESCALATE"].get("requires_new_decision_id", True)),
        }

    def submit_proposal(
        self,
        *,
        proposal_id: str,
        branch_id: str,
        action_type: str,
        proposer_id: str,
        proposer_is_agent: bool,
        payload: Mapping[str, Any],
        metrics: Mapping[str, Any],
        now_utc: DecisionTime,
        decision_id: str | None = None,
        expected_source_revision: str = "rev-0",
        seed_if_empty: bool = False,
    ) -> dict[str, Any]:
        eff_metrics = _effective_metrics(payload, metrics)
        eff_decision_id = decision_id or f"DEC-{proposal_id}"
        digest = canonical_digest(payload)
        cur = self.conn.cursor()
        cur.execute("BEGIN IMMEDIATE")
        try:
            # Another process can initialize the store while the demo is being prepared.
            if seed_if_empty and cur.execute("SELECT 1 FROM action_proposals LIMIT 1").fetchone():
                cur.execute("ROLLBACK")
                return {"status": "SKIPPED", "reason": "STORE_NOT_EMPTY"}
            now = _decision_time(now_utc)
            cls = self.classify_proposal(
                action_type, eff_metrics, payload, proposer_id=proposer_id, now_utc=now
            )
            expires = (
                _event_time(now + timedelta(minutes=cls["expiry_minutes"]))
                if cls["expiry_minutes"] is not None
                else None
            )
            cur.execute(
                """
                INSERT INTO action_proposals (
                    proposal_id, decision_id, branch_id, action_type, proposer_id, proposer_is_agent,
                    authority_class, required_tier, required_approver_role, policy_result,
                    policy_version, expected_source_revision,
                    payload_digest, payload_json, metrics_json, created_at_utc, expires_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    proposal_id,
                    eff_decision_id,
                    branch_id,
                    action_type,
                    proposer_id,
                    1 if proposer_is_agent else 0,
                    cls["authority_class"],
                    cls["tier"],
                    cls["required_approver_role"],
                    cls["policy_result"],
                    self.policy_version,
                    expected_source_revision,
                    digest,
                    json.dumps(payload, sort_keys=True, separators=(",", ":")),
                    json.dumps(eff_metrics, sort_keys=True, separators=(",", ":")),
                    recorded_at_utc(now),
                    expires,
                ),
            )
            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK")
            raise
        return {
            "proposal_id": proposal_id,
            "decision_id": eff_decision_id,
            "branch_id": branch_id,
            "expected_source_revision": expected_source_revision,
            "payload_digest": digest,
            "expires_at_utc": expires,
            **cls,
        }

    def authorize_proposal_with_session(
        self,
        *,
        auth_store: Any,
        token: str,
        headers: Mapping[str, str] | None = None,
        auth_id: str,
        proposal_id: str,
        branch_id: str,
        payload_digest: str,
        now_utc: DecisionTime,
    ) -> dict[str, Any]:
        """Authorize a proposal deriving verified approver_id, roles, and is_agent strictly from AuthRBACStore."""
        # Wait out the current writer before refreshing the session. Release the
        # lock for the lookup, which may require a remote PostgreSQL round trip.
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
        ctx = auth_store.authenticate_request(token, headers=headers)
        if ctx is None:
            return {"status": "DENIED", "reason": "UNAUTHENTICATED_SESSION"}
        with self.conn:
            # Do not queue again with stale roles. If another writer won,
            # return the usual SQLite busy response, so a retry must refresh the session.
            timeout = int(self.conn.execute("PRAGMA busy_timeout").fetchone()[0])
            try:
                self.conn.execute("PRAGMA busy_timeout = 0")
                self.conn.execute("BEGIN IMMEDIATE")
            finally:
                self.conn.execute(f"PRAGMA busy_timeout = {timeout}")
            return self._authorize_locked(
                auth_id=auth_id, proposal_id=proposal_id, branch_id=branch_id,
                approver_id=ctx["user_id"], approver_roles=ctx["roles"],
                approver_is_agent=bool(ctx["is_agent"]), payload_digest=payload_digest, now_utc=now_utc,
            )

    def authorize_proposal(
        self,
        *,
        auth_id: str,
        proposal_id: str,
        approver_id: str,
        approver_role: str,
        approver_is_agent: bool,
        branch_id: str,
        payload_digest: str,
        now_utc: DecisionTime,
    ) -> dict[str, Any]:
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            return self._authorize_locked(
                auth_id=auth_id, proposal_id=proposal_id, branch_id=branch_id,
                approver_id=approver_id, approver_roles=(approver_role,),
                approver_is_agent=approver_is_agent, payload_digest=payload_digest, now_utc=now_utc,
            )

    def _authorize_locked(
        self,
        *,
        auth_id: str,
        proposal_id: str,
        approver_id: str,
        approver_roles: Sequence[str],
        approver_is_agent: bool,
        branch_id: str,
        payload_digest: str,
        now_utc: DecisionTime,
    ) -> dict[str, Any]:
        row = self.conn.execute(
            "SELECT * FROM action_proposals WHERE proposal_id = ?", (proposal_id,)
        ).fetchone()
        if row is None:
            return {"status": "DENIED", "reason": "UNKNOWN_PROPOSAL"}
        if row["authority_class"] == "PROHIBITED":
            return {"status": "DENIED", "reason": "PROHIBITED_ACTION_CANNOT_BE_APPROVED"}
        if row["authority_class"] == "ESCALATE" or row["policy_result"] == "ESCALATED":
            return {"status": "DENIED", "reason": "ESCALATED_PROPOSAL_IS_TERMINAL_REQUIRES_NEW_DECISION_ID"}
        if approver_is_agent:
            return {"status": "DENIED", "reason": "AGENT_CANNOT_APPROVE"}
        if approver_id == row["proposer_id"]:
            return {"status": "DENIED", "reason": "PROPOSER_CANNOT_APPROVE"}
        if branch_id != row["branch_id"]:
            return {"status": "DENIED", "reason": "CROSS_BRANCH_APPROVAL_FORBIDDEN"}
        if payload_digest != row["payload_digest"]:
            return {"status": "DENIED", "reason": "PAYLOAD_DIGEST_MISMATCH"}
        if row["policy_version"] != self.policy_version:
            return {"status": "DENIED", "reason": "POLICY_VERSION_MISMATCH"}
        required = row["required_approver_role"]
        if required and required not in approver_roles:
            return {"status": "DENIED", "reason": f"ROLE_MISMATCH (required {required})"}
        approver_role = required or (approver_roles[0] if approver_roles else "")
        now = _decision_time(now_utc)
        if row["expires_at_utc"]:
            exp = datetime.fromisoformat(row["expires_at_utc"].replace("Z", "+00:00"))
            if now > exp:
                return {"status": "DENIED", "reason": "PROPOSAL_EXPIRED"}

        self.conn.execute(
            """
            INSERT INTO action_authorizations (
                auth_id, proposal_id, branch_id, approver_id, approver_role,
                payload_digest, policy_version, authorized_at_utc, expires_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                auth_id, proposal_id, branch_id, approver_id, approver_role,
                payload_digest, self.policy_version, recorded_at_utc(now),
                row["expires_at_utc"] or _event_time(now),
            ),
        )
        return {"status": "AUTHORIZED", "auth_id": auth_id, "proposal_id": proposal_id}

    def execute_authorized_action(
        self,
        *,
        idempotency_key: str,
        proposal_id: str,
        auth_id: str | None,
        branch_id: str,
        payload: Mapping[str, Any],
        now_utc: DecisionTime,
        current_source_revision: str | None = None,
    ) -> dict[str, Any]:
        """Execute an authorized (or AUTO_EXECUTE) action with exact digest, branch, revision, expiry, and single-use checks."""
        digest = canonical_digest(payload)
        cur = self.conn.cursor()
        cur.execute("BEGIN IMMEDIATE")
        try:
            prior = cur.execute(
                "SELECT * FROM action_receipts WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
            if prior is not None:
                cur.execute("ROLLBACK")
                if prior["payload_digest"] == digest and prior["proposal_id"] == proposal_id:
                    return {"status": "IDEMPOTENT_REPLAY", "idempotency_key": idempotency_key, "proposal_id": proposal_id}
                return {"status": "DENIED", "reason": "IDEMPOTENCY_KEY_CONFLICT"}

            existing_prop_receipt = cur.execute(
                "SELECT idempotency_key FROM action_receipts WHERE proposal_id = ?", (proposal_id,)
            ).fetchone()
            if existing_prop_receipt is not None:
                cur.execute("ROLLBACK")
                return {
                    "status": "DENIED",
                    "reason": "PROPOSAL_ALREADY_EXECUTED",
                    "prior_idempotency_key": existing_prop_receipt["idempotency_key"],
                }

            prop = cur.execute(
                "SELECT * FROM action_proposals WHERE proposal_id = ?", (proposal_id,)
            ).fetchone()
            if prop is None:
                cur.execute("ROLLBACK")
                return {"status": "DENIED", "reason": "UNKNOWN_PROPOSAL"}
            if prop["authority_class"] == "PROHIBITED":
                cur.execute("ROLLBACK")
                return {"status": "DENIED", "reason": "PROHIBITED_ACTION_DENIED"}
            if prop["authority_class"] == "ESCALATE" or prop["policy_result"] == "ESCALATED":
                cur.execute("ROLLBACK")
                return {"status": "DENIED", "reason": "ESCALATED_PROPOSAL_IS_TERMINAL_REQUIRES_NEW_DECISION_ID"}
            if prop["branch_id"] != branch_id:
                cur.execute("ROLLBACK")
                return {"status": "DENIED", "reason": "CROSS_BRANCH_EXECUTION_FORBIDDEN"}
            if prop["payload_digest"] != digest:
                cur.execute("ROLLBACK")
                return {"status": "DENIED", "reason": "MUTATED_PAYLOAD_REJECTED"}
            if prop["policy_version"] != self.policy_version:
                cur.execute("ROLLBACK")
                return {"status": "DENIED", "reason": "POLICY_VERSION_MISMATCH"}
            if not current_source_revision:
                cur.execute("ROLLBACK")
                return {"status": "DENIED", "reason": "MISSING_CURRENT_SOURCE_REVISION"}
            eff_rev = str(current_source_revision)
            if eff_rev != prop["expected_source_revision"]:
                cur.execute("ROLLBACK")
                return {"status": "DENIED", "reason": "SOURCE_REVISION_STALE"}

            now = _decision_time(now_utc)
            if prop["authority_class"] == "AUTO_EXECUTE":
                auth_id = None
                max_hr = int(
                    self.thresholds["authority_classes"]["AUTO_EXECUTE"]["limits"][
                        "max_executions_per_agent_per_logical_hour"
                    ]
                )
                # Use the same connection and window inside this transaction as at classification.
                if self._auto_execute_count_last_hour(prop["proposer_id"], now) >= max_hr:
                    cur.execute("ROLLBACK")
                    return {"status": "DENIED", "reason": "AUTO_EXECUTE_RATE_LIMIT_EXCEEDED"}
            else:
                if not auth_id:
                    cur.execute("ROLLBACK")
                    return {"status": "DENIED", "reason": "MISSING_AUTHORIZATION"}
                auth = cur.execute(
                    "SELECT * FROM action_authorizations WHERE auth_id = ? AND proposal_id = ?",
                    (auth_id, proposal_id),
                ).fetchone()
                if auth is None:
                    cur.execute("ROLLBACK")
                    return {"status": "DENIED", "reason": "INVALID_AUTHORIZATION"}
                if auth["branch_id"] != branch_id:
                    cur.execute("ROLLBACK")
                    return {"status": "DENIED", "reason": "CROSS_BRANCH_APPROVAL_REUSE_FORBIDDEN"}
                if auth["payload_digest"] != digest:
                    cur.execute("ROLLBACK")
                    return {"status": "DENIED", "reason": "AUTHORIZATION_DIGEST_MISMATCH"}
                if auth["policy_version"] != self.policy_version:
                    cur.execute("ROLLBACK")
                    return {"status": "DENIED", "reason": "POLICY_VERSION_MISMATCH"}
                exp = datetime.fromisoformat(auth["expires_at_utc"].replace("Z", "+00:00"))
                if now > exp:
                    cur.execute("ROLLBACK")
                    return {"status": "DENIED", "reason": "AUTHORIZATION_EXPIRED"}

            cur.execute(
                """
                INSERT INTO action_receipts (
                    idempotency_key, proposal_id, auth_id, branch_id, proposer_id,
                    authority_class, payload_digest, source_revision, execution_status, executed_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'EXECUTED', ?)
                """,
                (
                    idempotency_key,
                    proposal_id,
                    auth_id,
                    branch_id,
                    prop["proposer_id"],
                    prop["authority_class"],
                    digest,
                    eff_rev,
                    recorded_at_utc(now),
                ),
            )
            cur.execute("COMMIT")
            return {
                "status": "EXECUTED",
                "idempotency_key": idempotency_key,
                "proposal_id": proposal_id,
                "auth_id": auth_id,
                "payload_digest": digest,
                "source_revision": eff_rev,
            }
        except Exception:
            cur.execute("ROLLBACK")
            raise

    def list_proposals(self, branch_id: str | None = None) -> list[dict[str, Any]]:
        if branch_id is not None:
            rows = self.conn.execute(
                "SELECT * FROM action_proposals WHERE branch_id = ? ORDER BY rtrim(created_at_utc, 'Z'), proposal_id",
                (branch_id,),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM action_proposals ORDER BY rtrim(created_at_utc, 'Z'), proposal_id"
            ).fetchall()
        result: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["proposer_is_agent"] = bool(item["proposer_is_agent"])
            item["payload"] = json.loads(item.pop("payload_json"))
            item["metrics"] = json.loads(item.pop("metrics_json"))
            result.append(item)
        return result

    def list_authorizations(self, proposal_id: str | None = None) -> list[dict[str, Any]]:
        if proposal_id is not None:
            rows = self.conn.execute(
                "SELECT * FROM action_authorizations WHERE proposal_id = ? ORDER BY rtrim(authorized_at_utc, 'Z'), auth_id",
                (proposal_id,),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM action_authorizations ORDER BY rtrim(authorized_at_utc, 'Z'), auth_id"
            ).fetchall()
        return [dict(r) for r in rows]

    def list_receipts(self, branch_id: str | None = None) -> list[dict[str, Any]]:
        if branch_id is not None:
            rows = self.conn.execute(
                "SELECT * FROM action_receipts WHERE branch_id = ? ORDER BY rtrim(executed_at_utc, 'Z'), idempotency_key",
                (branch_id,),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM action_receipts ORDER BY rtrim(executed_at_utc, 'Z'), idempotency_key"
            ).fetchall()
        # Older automatic receipts may contain an unused caller-supplied approval ID.
        return [{**r, "auth_id": None} if r["authority_class"] == "AUTO_EXECUTE" else dict(r) for r in rows]

    def close(self) -> None:
        self.conn.close()
