#!/usr/bin/env python3
"""PPC Full-Stack FastAPI Backend (WP-3B, WP-5B, ADR-0052, ADR-0056, ADR-0062, ADR-0063).

Follows `fastapi/full-stack-fastapi-template` API conventions (`/api/v1/login/access-token`,
`/api/v1/users/me`, `/api/v1/utils/health-check`) and mounts PPC's authoritative workspace,
server-filtered Relate WASM graph package, ACID policy gate, saved investigation lifecycle,
and optional advisory triage endpoints.
"""
from __future__ import annotations

import os
import secrets
import sqlite3
import tempfile
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer, OAuth2PasswordRequestForm
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from lakehouse.delta.scenario_a_decision import DECISION
from api.evidence_service import ObservableEvidenceService
from api.scenario_a_audit import AuditArchive
from api.telemetry_service import ObservableTelemetryService
from api.workspace_service import DEFAULT_MAX_LOGICAL_CUTOFF_UTC, REPO_ROOT, WorkspaceService
from automation.openrouter_agent import (
    MalformedModelResponseError,
    MissingCredentialError,
    ModelTransportError,
    PolicyBoundaryError,
)

_BEARER = HTTPBearer(auto_error=False)


def _policy_denial(result: dict[str, Any]) -> HTTPException:
    reason = result.get("reason")
    if reason == "UNAUTHENTICATED_SESSION":
        code = status.HTTP_401_UNAUTHORIZED
    elif reason in ("PROPOSAL_ALREADY_EXECUTED", "IDEMPOTENCY_KEY_CONFLICT", "SOURCE_REVISION_STALE"):
        code = status.HTTP_409_CONFLICT
    else:
        code = status.HTTP_403_FORBIDDEN
    return HTTPException(status_code=code, detail=result)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class FeedProbeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    branch_id: str = "scn-a-baseline"
    requested_feed_bbl_per_day: float = Field(..., ge=0.0, allow_inf_nan=False)
    scenario_mode: str = "SCN-A-T125"
    cutoff_utc: str = DECISION
    role: str | None = None
    channel: str = "workspace"
    purpose: str = "operations"


class ProposalCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposal_id: str = Field(..., min_length=1, max_length=128)
    branch_id: str = Field(..., min_length=1, max_length=64)
    action_type: str = Field(..., min_length=1, max_length=128)
    payload: dict[str, Any]
    metrics: dict[str, Any]
    expected_source_revision: str = Field(default="rev-1", min_length=1, max_length=64)


class ProposalAuthorizeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    auth_id: str = Field(..., min_length=1, max_length=128)
    branch_id: str = Field(..., min_length=1, max_length=64)
    payload_digest: str = Field(..., min_length=16, max_length=128)


class ProposalExecuteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    idempotency_key: str = Field(..., min_length=1, max_length=128)
    auth_id: str | None = None
    branch_id: str = Field(..., min_length=1, max_length=64)
    payload: dict[str, Any]
    current_source_revision: str | None = None


class InvestigationCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    investigation_id: str = Field(..., min_length=1, max_length=128)
    request_id: str = Field(..., min_length=1, max_length=128)
    branch_id: str = "scn-a-baseline"
    cutoff_utc: str = DECISION
    subject_scope: str = "SITE-REF-A/HCU-4B"
    channel: str = "workspace"
    purpose: str = "operations"
    role: str | None = None


class InvestigationTransitionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_status: str = Field(..., min_length=1, max_length=64)


class TriageQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(..., min_length=1, max_length=64)
    type: Literal["noul", "choice", "score"]
    question: str | None = None
    criteria: dict[str, str] | None = None


class TriageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_kind: str = "triage"
    state: str = Field(..., min_length=1, max_length=4000)
    questions: list[TriageQuestion] = Field(..., min_length=1, max_length=10)


class AlarmShelveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    duration_seconds: float = Field(default=1800.0, ge=60.0, le=86400.0, allow_inf_nan=False)
    reason: str = Field(default="OPERATOR_SHELVE", min_length=1, max_length=256)


def create_app(
    *,
    state_dir: str | Path,
    signing_secret: str,
    fixture_password: str = "ppc-fixture-dev-only",
    update_existing_passwords: bool = False,
    enable_live_llm: bool = False,
    seed_demo_proposal: bool = False,
    expose_fixture_roster: bool = False,
    static_dist_dir: str | Path | None = None,
    clock: Callable[[], datetime] | None = None,
    max_logical_cutoff_utc: str = DEFAULT_MAX_LOGICAL_CUTOFF_UTC,
    postgres_dsn: str | None = None,
    seed_postgres_accounts: bool = False,
    postgres_conn: Any | None = None,
    audit_archive: AuditArchive | None = None,
) -> FastAPI:
    service = WorkspaceService(
        state_dir=state_dir,
        signing_secret=signing_secret,
        fixture_password=fixture_password,
        update_existing_passwords=update_existing_passwords,
        enable_live_llm=enable_live_llm,
        seed_demo_proposal=seed_demo_proposal,
        clock=clock,
        max_logical_cutoff_utc=max_logical_cutoff_utc,
        postgres_dsn=postgres_dsn,
        seed_postgres_accounts=seed_postgres_accounts,
        postgres_conn=postgres_conn,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            service.close()

    app = FastAPI(
        title="Pearland Petroleum Corporation Workspace API",
        version="1.0.0",
        openapi_url="/api/v1/openapi.json",
        lifespan=lifespan,
    )
    app.state.workspace_service = service
    telemetry_clock = (lambda: clock().timestamp()) if clock is not None else None
    telemetry_service = ObservableTelemetryService(repo_root=REPO_ROOT, clock_seconds=telemetry_clock)
    app.state.telemetry_service = telemetry_service
    evidence_service = ObservableEvidenceService(max_logical_cutoff_utc=max_logical_cutoff_utc)
    app.state.evidence_service = evidence_service

    @app.exception_handler(sqlite3.OperationalError)
    async def sqlite_exception_handler(_request: Request, exc: sqlite3.OperationalError) -> JSONResponse:
        # SQLite uses the low byte for the primary code, including extended lock errors.
        if (getattr(exc, "sqlite_errorcode", 0) & 0xFF) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise exc
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            headers={"Retry-After": "1"},
            content={"detail": "Workspace storage is busy. Retry the request."},
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
        # Strip raw `input` so non-finite floats (NaN/Infinity) return 422 cleanly instead of 500 JSON encoding errors
        sanitized = [
            {k: v for k, v in err.items() if k != "input"}
            for err in exc.errors()
        ]
        return JSONResponse(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, content={"detail": sanitized})

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "http://127.0.0.1:8000",
            "http://localhost:8000",
        ],
        allow_credentials=True,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    def require_session(
        request: Request,
        credentials: HTTPAuthorizationCredentials | None = Depends(_BEARER),
    ) -> tuple[str, dict[str, Any]]:
        if credentials is None or credentials.scheme.lower() != "bearer":
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing bearer token")
        ctx = service.authenticate(credentials.credentials, headers=dict(request.headers))
        if ctx is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired bearer token")
        return credentials.credentials, ctx

    @app.get("/api/v1/utils/health-check")
    def health_check() -> dict[str, Any]:
        return {
            "status": "ok",
            "service": "ppc-workspace-api",
            "stack": "fastapi-full-stack-template",
            "live_llm_enabled": service.enable_live_llm,
        }

    @app.post("/api/v1/login/access-token", response_model=TokenResponse)
    def login_access_token(form_data: OAuth2PasswordRequestForm = Depends()) -> TokenResponse:
        tok = service.issue_token(form_data.username, form_data.password)
        if tok is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Incorrect username or password")
        return TokenResponse(access_token=tok, token_type="bearer")

    @app.get("/api/v1/users/me")
    def read_users_me(session: tuple[str, dict[str, Any]] = Depends(require_session)) -> dict[str, Any]:
        _, ctx = session
        return ctx

    @app.get("/api/v1/users/fixture-roster")
    def read_fixture_roster() -> dict[str, Any]:
        if not expose_fixture_roster:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
        return {"accounts": service.list_fixture_roster()}

    @app.get("/api/v1/audit/scenario-a/dossier", response_class=Response)
    def audit_scenario_a(
        request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(_BEARER),
    ) -> Response:
        headers = {"Cache-Control": "private, no-store"}
        query = request.query_params
        denied = Response(status_code=404, headers=headers)
        if audit_archive is None or credentials is None:
            return denied
        if "audit_as_of_utc" not in query or len(query.multi_items()) != 1:
            return denied
        ctx = service.authenticate(credentials.credentials, headers=dict(request.headers))
        if not ctx:
            return denied
        now = clock() if clock else datetime.now(timezone.utc)
        raw = audit_archive.read(ctx, query["audit_as_of_utc"], now)
        if raw is None:
            return denied
        return Response(content=raw, media_type="application/json", headers=headers)

    @app.get("/api/v1/workspace/overview")
    def workspace_overview(
        branch_id: str = Query(default="scn-a-baseline"),
        cutoff_utc: str = Query(default=DECISION),
        role: str | None = Query(default=None),
        channel: str = Query(default="workspace"),
        purpose: str = Query(default="operations"),
        session: tuple[str, dict[str, Any]] = Depends(require_session),
    ) -> dict[str, Any]:
        _, ctx = session
        try:
            return service.get_workspace_overview(
                ctx=ctx, branch_id=branch_id, cutoff_utc=cutoff_utc, requested_role=role,
                channel=channel, purpose=purpose,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc

    @app.post("/api/v1/workspace/probe-feed")
    def workspace_probe_feed(
        body: FeedProbeRequest,
        session: tuple[str, dict[str, Any]] = Depends(require_session),
    ) -> dict[str, Any]:
        _, ctx = session
        try:
            return service.probe_feed_feasibility(
                ctx=ctx,
                branch_id=body.branch_id,
                requested_feed_bbl_per_day=body.requested_feed_bbl_per_day,
                scenario_mode=body.scenario_mode,
                cutoff_utc=body.cutoff_utc,
                requested_role=body.role,
                channel=body.channel,
                purpose=body.purpose,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc

    @app.get("/api/v1/graph/package")
    def graph_package(
        branch_id: str = Query(default="scn-a-baseline"),
        cutoff_utc: str = Query(default=DECISION),
        role: str | None = Query(default=None),
        channel: str = Query(default="workspace"),
        purpose: str = Query(default="operations"),
        session: tuple[str, dict[str, Any]] = Depends(require_session),
    ) -> dict[str, Any]:
        _, ctx = session
        try:
            return service.get_filtered_graph_package(
                ctx=ctx, branch_id=branch_id, cutoff_utc=cutoff_utc, requested_role=role,
                channel=channel, purpose=purpose,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc

    @app.get("/api/v1/proposals")
    def list_proposals(
        branch_id: str | None = Query(default=None),
        cutoff_utc: str | None = Query(default=None),
        session: tuple[str, dict[str, Any]] = Depends(require_session),
    ) -> dict[str, Any]:
        _, ctx = session
        try:
            return service.list_policy_state(ctx=ctx, branch_id=branch_id, cutoff_utc=cutoff_utc)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid cutoff") from exc

    @app.post("/api/v1/proposals", status_code=status.HTTP_201_CREATED)
    def create_proposal(
        body: ProposalCreateRequest,
        session: tuple[str, dict[str, Any]] = Depends(require_session),
    ) -> dict[str, Any]:
        _, ctx = session
        try:
            return service.submit_proposal(
                ctx=ctx,
                proposal_id=body.proposal_id,
                branch_id=body.branch_id,
                action_type=body.action_type,
                payload=body.payload,
                metrics=body.metrics,
                expected_source_revision=body.expected_source_revision,
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Proposal ID already exists") from exc
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc

    @app.post("/api/v1/proposals/{proposal_id}/authorize")
    def authorize_proposal(
        proposal_id: str,
        body: ProposalAuthorizeRequest,
        request: Request,
        session: tuple[str, dict[str, Any]] = Depends(require_session),
    ) -> dict[str, Any]:
        token, ctx = session
        try:
            res = service.authorize_proposal(
                ctx=ctx,
                token=token,
                headers=dict(request.headers),
                auth_id=body.auth_id,
                proposal_id=proposal_id,
                branch_id=body.branch_id,
                payload_digest=body.payload_digest,
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Authorization ID already exists") from exc
        if res.get("status") != "AUTHORIZED":
            raise _policy_denial(res)
        return res

    @app.post("/api/v1/proposals/{proposal_id}/execute")
    def execute_proposal(
        proposal_id: str,
        body: ProposalExecuteRequest,
        request: Request,
        session: tuple[str, dict[str, Any]] = Depends(require_session),
    ) -> dict[str, Any]:
        token, ctx = session
        res = service.execute_proposal(
            ctx=ctx,
            token=token,
            headers=dict(request.headers),
            idempotency_key=body.idempotency_key,
            proposal_id=proposal_id,
            auth_id=body.auth_id,
            branch_id=body.branch_id,
            payload=body.payload,
            current_source_revision=body.current_source_revision,
        )
        if res.get("status") not in ("EXECUTED", "IDEMPOTENT_REPLAY"):
            raise _policy_denial(res)
        return res

    @app.get("/api/v1/investigations")
    def list_investigations(
        cutoff_utc: str | None = Query(default=None),
        session: tuple[str, dict[str, Any]] = Depends(require_session),
    ) -> dict[str, Any]:
        _, ctx = session
        try:
            return {"investigations": service.list_investigations(ctx=ctx, cutoff_utc=cutoff_utc)}
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid cutoff") from exc

    @app.post("/api/v1/investigations", status_code=status.HTTP_201_CREATED)
    def create_investigation(
        body: InvestigationCreateRequest,
        session: tuple[str, dict[str, Any]] = Depends(require_session),
    ) -> dict[str, Any]:
        _, ctx = session
        try:
            return service.create_investigation(
                ctx=ctx,
                investigation_id=body.investigation_id,
                request_id=body.request_id,
                branch_id=body.branch_id,
                cutoff_utc=body.cutoff_utc,
                subject_scope=body.subject_scope,
                channel=body.channel,
                purpose=body.purpose,
                requested_role=body.role,
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Investigation ID already exists") from exc
        except PermissionError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc

    @app.get("/api/v1/investigations/{investigation_id}")
    def get_investigation(
        investigation_id: str,
        cutoff_utc: str | None = Query(default=None),
        session: tuple[str, dict[str, Any]] = Depends(require_session),
    ) -> dict[str, Any]:
        _, ctx = session
        try:
            inv = service.get_investigation(ctx=ctx, investigation_id=investigation_id, cutoff_utc=cutoff_utc)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid cutoff") from exc
        if inv is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Investigation not found")
        return inv

    @app.post("/api/v1/investigations/{investigation_id}/transition")
    def transition_investigation(
        investigation_id: str,
        body: InvestigationTransitionRequest,
        session: tuple[str, dict[str, Any]] = Depends(require_session),
    ) -> dict[str, Any]:
        _, ctx = session
        outcome, payload = service.transition_investigation(
            ctx=ctx, investigation_id=investigation_id, target_status=body.target_status
        )
        if outcome == "NOT_FOUND":
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Investigation not found")
        if outcome == "INVALID_TRANSITION":
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=payload)
        return payload or {}

    @app.post("/api/v1/triage")
    def advisory_triage(
        body: TriageRequest,
        session: tuple[str, dict[str, Any]] = Depends(require_session),
    ) -> dict[str, Any]:
        _, ctx = session
        try:
            return service.run_advisory_triage(
                ctx=ctx,
                task_kind=body.task_kind,
                state=body.state,
                questions=[q.model_dump(exclude_none=True) for q in body.questions],
            )
        except PolicyBoundaryError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
        except (MissingCredentialError, ModelTransportError, MalformedModelResponseError) as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

    @app.get("/api/v1/telemetry/sdt-trend")
    def telemetry_sdt_trend(
        tag_id: str | None = Query(default=None),
        horizon_minutes: int = Query(default=120, ge=10, le=720),
        _session: tuple[str, dict[str, Any]] = Depends(require_session),
    ) -> dict[str, Any]:
        try:
            return telemetry_service.get_sdt_trend(tag_id=tag_id, horizon_minutes=horizon_minutes)
        except KeyError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc.args[0])) from exc
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc

    @app.get("/api/v1/telemetry/alarms")
    def telemetry_alarms(
        _session: tuple[str, dict[str, Any]] = Depends(require_session),
    ) -> dict[str, Any]:
        return telemetry_service.get_alarms()

    @app.post("/api/v1/telemetry/alarms/{alarm_id}/ack")
    def telemetry_ack_alarm(
        alarm_id: str,
        session: tuple[str, dict[str, Any]] = Depends(require_session),
    ) -> dict[str, Any]:
        _, ctx = session
        try:
            return telemetry_service.acknowledge_alarm(alarm_id, ctx=ctx)
        except PermissionError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc.args[0])) from exc

    @app.post("/api/v1/telemetry/alarms/{alarm_id}/shelve")
    def telemetry_shelve_alarm(
        alarm_id: str,
        body: AlarmShelveRequest,
        session: tuple[str, dict[str, Any]] = Depends(require_session),
    ) -> dict[str, Any]:
        _, ctx = session
        try:
            return telemetry_service.shelve_alarm(
                alarm_id, ctx=ctx, duration_seconds=body.duration_seconds, reason=body.reason
            )
        except PermissionError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc.args[0])) from exc
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc

    @app.post("/api/v1/telemetry/alarms/{alarm_id}/unshelve")
    def telemetry_unshelve_alarm(
        alarm_id: str,
        session: tuple[str, dict[str, Any]] = Depends(require_session),
    ) -> dict[str, Any]:
        _, ctx = session
        try:
            return telemetry_service.unshelve_alarm(alarm_id, ctx=ctx)
        except PermissionError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc.args[0])) from exc

    @app.get("/api/v1/telemetry/sis-status")
    def telemetry_sis_status(
        _session: tuple[str, dict[str, Any]] = Depends(require_session),
    ) -> dict[str, Any]:
        return telemetry_service.get_sis_status()

    @app.get("/api/v1/telemetry/validation-summary")
    def telemetry_validation_summary(
        _session: tuple[str, dict[str, Any]] = Depends(require_session),
    ) -> dict[str, Any]:
        return telemetry_service.get_validation_summary()

    @app.get("/api/v1/workspace/scenario-c")
    def workspace_scenario_c(
        cutoff_utc: str = Query(default="2017-08-26T12:00:00Z"),
        mode_swing: str = Query(default="max_distillate"),
        realization: str = Query(default="HARVEY_MEDIAN_FLOOD"),
        session: tuple[str, dict[str, Any]] = Depends(require_session),
    ) -> dict[str, Any]:
        _, ctx = session
        try:
            return service.get_scenario_c_mode_swing(
                ctx=ctx,
                cutoff_utc=cutoff_utc,
                mode_swing=mode_swing,
                realization=realization,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc

    @app.get("/api/v1/workspace/evidence")
    def workspace_evidence_list(
        cutoff_utc: str = Query(default=DECISION),
        scenario_id: str | None = Query(default=None),
        file_format: str | None = Query(default=None),
        family: str | None = Query(default=None),
        query: str | None = Query(default=None),
        role: str | None = Query(default=None),
        session: tuple[str, dict[str, Any]] = Depends(require_session),
    ) -> dict[str, Any]:
        _, ctx = session
        try:
            reader_role = service.resolve_reader_role(ctx, role)
            return evidence_service.list_evidence(
                reader_role=reader_role,
                cutoff_utc=cutoff_utc,
                scenario_id=scenario_id,
                file_format=file_format,
                family=family,
                query=query,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc

    @app.get("/api/v1/workspace/evidence/{artifact_id}/preview")
    def workspace_evidence_preview(
        artifact_id: str,
        cutoff_utc: str = Query(default=DECISION),
        role: str | None = Query(default=None),
        session: tuple[str, dict[str, Any]] = Depends(require_session),
    ) -> dict[str, Any]:
        _, ctx = session
        try:
            reader_role = service.resolve_reader_role(ctx, role)
            return evidence_service.get_evidence_preview(
                artifact_id=artifact_id,
                reader_role=reader_role,
                cutoff_utc=cutoff_utc,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc.args[0])) from exc
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc

    if static_dist_dir is not None:
        dist_path = Path(static_dist_dir)
        if dist_path.is_dir():
            app.mount("/", StaticFiles(directory=str(dist_path), html=True), name="web-spa")

    return app


def create_default_app() -> FastAPI:
    """Build default runtime app with fail-closed ephemeral signing secret and opt-in dev roster."""
    state_dir = os.environ.get("PPC_WORKSPACE_STATE_DIR") or str(Path(tempfile.gettempdir()) / "ppc-workspace-state")
    env_secret = os.environ.get("PPC_SIGNING_SECRET", "").strip()
    if env_secret:
        if len(env_secret) < 16:
            raise ValueError("PPC_SIGNING_SECRET must be at least 16 characters")
        signing_secret = env_secret
    else:
        # Never fall back to a hardcoded in-repo secret: generate an ephemeral per-process secret
        signing_secret = secrets.token_hex(32)

    env_password = os.environ.get("PPC_FIXTURE_PASSWORD", "").strip()
    if env_password:
        fixture_password = env_password
        update_passwords = True
    else:
        # Never fall back to an in-repo password: generate an ephemeral per-process password
        fixture_password = secrets.token_urlsafe(24)
        update_passwords = True
    enable_live_llm = os.environ.get("PPC_ENABLE_LIVE_LLM", "0").strip() == "1"
    expose_roster = os.environ.get("PPC_EXPOSE_FIXTURE_ROSTER", "0").strip() == "1"
    postgres_dsn = os.environ.get("PPC_POSTGRES_DSN", "").strip() or None
    dist_dir = REPO_ROOT / "apps" / "web" / "dist"
    return create_app(
        state_dir=state_dir,
        signing_secret=signing_secret,
        fixture_password=fixture_password,
        update_existing_passwords=update_passwords,
        enable_live_llm=enable_live_llm,
        seed_demo_proposal=True,
        expose_fixture_roster=expose_roster,
        static_dist_dir=dist_dir if dist_dir.is_dir() else None,
        postgres_dsn=postgres_dsn,
    )
