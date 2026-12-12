"""The synthetic SCN-A-P1 release and the separate 08:16 decision view (ADR-0085)."""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from types import MappingProxyType
from typing import Any

from lakehouse.delta.reader_as_of import (
    AccessGrant,
    DeliveryReceipt,
    PublicationRecord,
    ReleaseEvent,
    parse_utc_timestamp,
    select_reader_as_of,
)

BRANCH = "scn-a-baseline"
SUBJECT = "unit:4B:derate"
SOURCE_ID = "SCN-A-P1"
SOURCE_RELEASE = "SCN-A-REL-1"
EFFECTIVE = "2026-06-15T08:10:00Z"
RECORDED = "2026-06-15T08:10:05Z"
PUBLISHED = "2026-06-15T08:15:30Z"
DECISION = "2026-06-15T08:16:00Z"
VIEW_ID = "SCN-A-VIEW-0816"
VIEW_RELEASE = "SCN-A-VIEW-REL-0816"
VIEW_SUBJECT = "decision:SCN-A-T125:0816"
COMPARISON = "2026-06-15T10:30:00Z"
CAP = 30000.0


@dataclass(frozen=True)
class DecisionEvidence:
    publications: tuple[PublicationRecord, ...]
    release_events: tuple[ReleaseEvent, ...]
    receipts: tuple[DeliveryReceipt, ...]
    grants: tuple[AccessGrant, ...]


def scenario_a_fixture(*, published_at: str = PUBLISHED, cap: float = CAP) -> DecisionEvidence:
    """Build the walkthrough's issued restriction and the assumed availability of the planning view."""
    source = PublicationRecord(
        publication_id=SOURCE_ID, release_id=SOURCE_RELEASE, subject_key=SUBJECT,
        branch_id=BRANCH, allowed_roles=("Planner",), supersession_ordinal=1,
        supersedes_publication_id=None, effective_at_utc=EFFECTIVE,
        recorded_at_utc=RECORDED, published_at_utc=published_at,
        payload=MappingProxyType({"unit": "4B", "max_feed_bbl_per_day": cap, "binding_constraint": "compressor_circulation_cap"}),
    )
    view = PublicationRecord(
        publication_id=VIEW_ID, release_id=VIEW_RELEASE, subject_key=VIEW_SUBJECT,
        branch_id=BRANCH, allowed_roles=("Planner",), supersession_ordinal=1,
        supersedes_publication_id=None, effective_at_utc=DECISION, recorded_at_utc=DECISION,
        published_at_utc=DECISION, provenance_class="SCENARIO_ASSUMPTION",
        payload=MappingProxyType({"publication_id": SOURCE_ID, "release_id": SOURCE_RELEASE}),
    )
    records = (source, view)
    return DecisionEvidence(
        publications=records,
        release_events=tuple(
            ReleaseEvent(r.release_id, "PUBLISHED", r.published_at_utc, r.published_at_utc, r.published_at_utc)
            for r in records
        ),
        receipts=tuple(
            DeliveryReceipt(r.publication_id, "Planner", "workspace", r.published_at_utc) for r in records
        ),
        grants=(AccessGrant(
            role="Planner", channel="workspace", purpose="operations",
            valid_from_utc="2026-06-15T08:00:00Z", recorded_at_utc="2026-06-15T08:00:00Z",
        ),),
    )


DEFAULT_EVIDENCE = scenario_a_fixture()


def decision_release() -> dict[str, str]:
    """Describe the view's own release after both the source and the view have resolved."""
    return {
        "publication_id": VIEW_ID, "release_id": VIEW_RELEASE,
        "published_at_utc": DECISION, "provenance_class": "SCENARIO_ASSUMPTION",
    }


def decision_view(
    evidence: DecisionEvidence | None, *, branch_id: str, reader_role: str,
    cutoff_utc: str, channel: str = "workspace", purpose: str = "operations",
) -> dict[str, Any]:
    """Resolve both releases. Missing, denied and ambiguous inputs have one opaque response."""
    withheld = {
        "status": "UNRESOLVED", "subject_key": SUBJECT, "branch_id": branch_id,
        "reader_cutoff_utc": cutoff_utc, "publication_id": None, "payload": None,
    }
    if evidence is None or (branch_id, reader_role, channel, purpose) != (BRANCH, "Planner", "workspace", "operations"):
        return withheld

    def read(subject: str, as_of: str) -> dict[str, Any]:
        return select_reader_as_of(
            subject_key=subject, branch_id=branch_id, reader_role=reader_role,
            reader_cutoff_utc=as_of, event_time_utc=as_of,
            publications=evidence.publications, release_events=evidence.release_events,
            receipts=evidence.receipts, grants=evidence.grants, channel=channel, purpose=purpose,
        )

    try:
        if parse_utc_timestamp(cutoff_utc) < parse_utc_timestamp(DECISION):
            return withheld
        # The decision cannot use a source first delivered after its own issue time.
        # A later denial, expiry or eligible successor must also suppress the old view.
        source = read(SUBJECT, DECISION)
        gate = read(VIEW_SUBJECT, DECISION)
        if (source.get("publication_id") != SOURCE_ID or source.get("release_id") != SOURCE_RELEASE
                or gate.get("publication_id") != VIEW_ID or gate.get("release_id") != VIEW_RELEASE
                or gate["payload"] != {"publication_id": SOURCE_ID, "release_id": SOURCE_RELEASE}):
            return withheld
        if cutoff_utc != DECISION and (read(SUBJECT, cutoff_utc) != {**source, "reader_cutoff_utc": cutoff_utc}
                                      or read(VIEW_SUBJECT, cutoff_utc) != {**gate, "reader_cutoff_utc": cutoff_utc}):
            return withheld
        # These two fixed identities each refer to one specific issue, even when
        # equivalent UTC offsets are used. Ignore unrelated and future records.
        for record in DEFAULT_EVIDENCE.publications:
            if not any(
                p.publication_id == record.publication_id and p.subject_key == record.subject_key
                and p.branch_id == BRANCH and p.release_id == record.release_id
                and p.allowed_roles == record.allowed_roles and p.provenance_class == record.provenance_class
                and p.supersession_ordinal == 1 and p.supersedes_publication_id is None
                and parse_utc_timestamp(p.recorded_at_utc) == parse_utc_timestamp(record.recorded_at_utc)
                and parse_utc_timestamp(p.published_at_utc) == parse_utc_timestamp(record.published_at_utc)
                and parse_utc_timestamp(p.effective_at_utc) == parse_utc_timestamp(record.effective_at_utc)
                and (p.effective_end_utc is None or parse_utc_timestamp(p.effective_end_utc) > parse_utc_timestamp(DECISION))
                for p in evidence.publications
            ):
                return withheld
            if not any(
                event.release_id == record.release_id and event.status in ("PUBLISHED", "SUPERSEDED")
                and parse_utc_timestamp(event.published_at_utc) == parse_utc_timestamp(record.published_at_utc)
                and parse_utc_timestamp(event.authorized_at_utc) <= parse_utc_timestamp(event.published_at_utc)
                <= parse_utc_timestamp(event.delivered_at_utc) <= parse_utc_timestamp(DECISION)
                for event in evidence.release_events
            ):
                return withheld
        fields = source["payload"]
        cap = fields["max_feed_bbl_per_day"]
        if (fields["unit"] != "4B" or fields["binding_constraint"] != "compressor_circulation_cap"
                or type(cap) not in (float, int) or not isfinite(cap) or cap <= 0):
            return withheld
    except (AttributeError, KeyError, ValueError, TypeError, OverflowError):
        return withheld

    return {
        "status": "RESOLVED", "subject_key": SUBJECT, "branch_id": BRANCH, "reader_cutoff_utc": cutoff_utc,
        "publication_id": SOURCE_ID, "release_id": SOURCE_RELEASE, "provenance_class": "SYNTHETIC",
        "effective_at_utc": EFFECTIVE, "published_at_utc": PUBLISHED,
        "payload": {"unit": "4B", "max_feed_bbl_per_day": float(cap), "binding_constraint": "compressor_circulation_cap"},
    }
