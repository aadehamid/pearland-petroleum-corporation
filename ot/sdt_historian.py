#!/usr/bin/env python3
"""AVEVA-Style Exception Reporting + Swinging Door Trending (SDT) Historian (WM-1c, ADR-0070, ADR-0071 C4).

Observable-only runtime OT module: NEVER imports or references hidden realism priors.
Consumes observable tag compression metadata (`exception_dev_pct`, `comp_dev_pct`, `comp_max_seconds`, `eu_range`)
from `fixtures/golden/refinery_a_ot_tags_v2.yaml` via `ot/v2_tag_contract.py`.

Storage targets per ADR-0070 (`POSTGRES_AND_DELTA_SDT`):
- Existing PostgreSQL 17 container (`ot_historian_sdt_archive`, monthly range-partitioned DDL, zero new containers).
- Delta/Parquet cold archive on local/R2 lakehouse via PyArrow with SHA-256 manifest.
"""
from __future__ import annotations

import bisect
import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence


QUALITY_GOOD = "0x00000000"
QUALITY_UNCERTAIN = "0x40000000"
QUALITY_BAD = "0x80000000"


@dataclass(frozen=True)
class HistorianSample:
    """Single timestamped process sample (`t_seconds` monotonic epoch or elapsed seconds)."""

    tag_id: str
    t_seconds: float
    value: float
    quality_code: str = QUALITY_GOOD


@dataclass(frozen=True)
class CompressionConfig:
    """Observable per-tag compression settings."""

    tag_id: str
    eu_min: float
    eu_max: float
    exception_dev_pct: float
    comp_dev_pct: float
    comp_max_seconds: int
    exc_max_seconds: int | None = None

    def __post_init__(self) -> None:
        if self.eu_max <= self.eu_min:
            raise ValueError(f"Invalid EU range for {self.tag_id}: [{self.eu_min}, {self.eu_max}]")
        if self.exception_dev_pct < 0.0 or self.comp_dev_pct < 0.0:
            raise ValueError(f"Negative compression dev for {self.tag_id}")
        if self.comp_max_seconds <= 0:
            raise ValueError(f"comp_max_seconds must be > 0 for {self.tag_id}")
        if self.exc_max_seconds is not None:
            if self.exc_max_seconds <= 0:
                raise ValueError(f"exc_max_seconds must be > 0 for {self.tag_id}")
            if self.exc_max_seconds > self.comp_max_seconds:
                raise ValueError(
                    f"exc_max_seconds ({self.exc_max_seconds}) exceeds comp_max_seconds ({self.comp_max_seconds}) on {self.tag_id}"
                )

    @property
    def span(self) -> float:
        return self.eu_max - self.eu_min

    @property
    def exc_dev_eu(self) -> float:
        return (self.exception_dev_pct / 100.0) * self.span

    @property
    def comp_dev_eu(self) -> float:
        return (self.comp_dev_pct / 100.0) * self.span

    @property
    def effective_exc_max_seconds(self) -> int:
        if self.exc_max_seconds is not None and self.exc_max_seconds > 0:
            return int(self.exc_max_seconds)
        return max(1, min(self.comp_max_seconds, self.comp_max_seconds // 4 or self.comp_max_seconds))

    @classmethod
    def from_v2_tag(cls, tag_entry: Mapping[str, Any]) -> "CompressionConfig":
        eu_min, eu_max = float(tag_entry["eu_range"][0]), float(tag_entry["eu_range"][1])
        return cls(
            tag_id=str(tag_entry["tag_id"]),
            eu_min=eu_min,
            eu_max=eu_max,
            exception_dev_pct=float(tag_entry["exception_dev_pct"]),
            comp_dev_pct=float(tag_entry["comp_dev_pct"]),
            comp_max_seconds=int(tag_entry["comp_max_seconds"]),
        )


class ExceptionFilter:
    """Stage 1: AVEVA PI-style Exception Reporting filter.

    Emits a point whenever:
    - It is the first sample,
    - Quality code changes (always bypasses deadband),
    - Elapsed time since last reported sample reaches `exc_max_seconds`, or
    - `|value - last_reported.value| > exc_dev_eu` (emitting previous held point first if unemitted,
      then the triggering sample so step onset timing is preserved).
    """

    def __init__(self, exc_dev_eu: float, exc_max_seconds: int) -> None:
        if exc_dev_eu < 0.0:
            raise ValueError("exc_dev_eu must be >= 0")
        if exc_max_seconds <= 0:
            raise ValueError("exc_max_seconds must be > 0")
        self.exc_dev_eu = float(exc_dev_eu)
        self.exc_max_seconds = int(exc_max_seconds)

    def filter_series(self, samples: Sequence[HistorianSample]) -> list[HistorianSample]:
        if not samples:
            return []
        _validate_monotonic_samples(samples)
        out: list[HistorianSample] = [samples[0]]
        last_sent = samples[0]
        prev_held: HistorianSample | None = None

        for cur in samples[1:]:
            dt = cur.t_seconds - last_sent.t_seconds
            quality_changed = cur.quality_code != last_sent.quality_code
            timeout = dt >= self.exc_max_seconds
            exceeded = abs(cur.value - last_sent.value) > self.exc_dev_eu + 1e-12

            if quality_changed or exceeded:
                if prev_held is not None and prev_held.t_seconds > last_sent.t_seconds:
                    out.append(prev_held)
                out.append(cur)
                last_sent = cur
                prev_held = None
            elif timeout:
                if dt > self.exc_max_seconds and prev_held is not None and prev_held.t_seconds > last_sent.t_seconds:
                    out.append(prev_held)
                    last_sent = prev_held
                    prev_held = None
                    if cur.t_seconds - last_sent.t_seconds >= self.exc_max_seconds or abs(cur.value - last_sent.value) > self.exc_dev_eu + 1e-12:
                        out.append(cur)
                        last_sent = cur
                    else:
                        prev_held = cur
                else:
                    out.append(cur)
                    last_sent = cur
                    prev_held = None
            else:
                prev_held = cur

        # Flush final sample so archive spans the full raw time range
        if out[-1].t_seconds < samples[-1].t_seconds:
            out.append(samples[-1])
        return out


class SwingingDoorCompressor:
    """Stage 2: Exact Bristol (1990) Swinging Door Trending (SDT) compressor (ADR-0071 C4).

    Guarantees two hard mathematical invariants over any monotonic raw series whose input spacing
    does not exceed `comp_max_seconds`:
    1. Linear interpolation between consecutive archived points deviates from EVERY raw sample
       by at most `comp_dev_eu` (within 1e-12 floating-point tolerance).
    2. Consecutive archived timestamps are separated by at most `comp_max_seconds`.
    3. Every quality-code transition is archived losslessly without interpolating across quality changes.
    """

    def __init__(self, comp_dev_eu: float, comp_max_seconds: int) -> None:
        if comp_dev_eu < 0.0:
            raise ValueError("comp_dev_eu must be >= 0")
        if comp_max_seconds <= 0:
            raise ValueError("comp_max_seconds must be > 0")
        self.comp_dev_eu = float(comp_dev_eu)
        self.comp_max_seconds = int(comp_max_seconds)

    def compress(self, samples: Sequence[HistorianSample]) -> list[HistorianSample]:
        if not samples:
            return []
        _validate_monotonic_samples(samples)
        if len(samples) == 1:
            return [samples[0]]

        archived: list[HistorianSample] = [samples[0]]
        pivot = samples[0]
        prev = samples[0]
        # Corridor [slope_min, slope_max] across all buffered points strictly between pivot and cur
        slope_min = -math.inf
        slope_max = math.inf
        eps = 1e-12

        def _update_corridor(base: HistorianSample, pt: HistorianSample, s_min: float, s_max: float) -> tuple[float, float]:
            dt_pt = pt.t_seconds - base.t_seconds
            if dt_pt <= 0.0:
                return s_min, s_max
            s_lo = ((pt.value - self.comp_dev_eu) - base.value) / dt_pt
            s_hi = ((pt.value + self.comp_dev_eu) - base.value) / dt_pt
            return max(s_min, s_lo), min(s_max, s_hi)

        for cur in samples[1:]:
            # Quality transition: flush previous buffered point and archive transition point directly
            if cur.quality_code != pivot.quality_code:
                if prev.t_seconds > pivot.t_seconds:
                    archived.append(prev)
                archived.append(cur)
                pivot = cur
                prev = cur
                slope_min = -math.inf
                slope_max = math.inf
                continue

            dt = cur.t_seconds - pivot.t_seconds
            # Enforce strict archive interval <= comp_max_seconds
            if dt > self.comp_max_seconds + eps:
                if prev.t_seconds > pivot.t_seconds:
                    archived.append(prev)
                    pivot = prev
                    slope_min = -math.inf
                    slope_max = math.inf
                    dt = cur.t_seconds - pivot.t_seconds
                if dt >= self.comp_max_seconds - eps:
                    archived.append(cur)
                    pivot = cur
                    prev = cur
                    slope_min = -math.inf
                    slope_max = math.inf
                    continue

            if dt == 0.0:
                if abs(cur.value - pivot.value) > self.comp_dev_eu + eps:
                    archived.append(cur)
                    pivot = cur
                    prev = cur
                    slope_min = -math.inf
                    slope_max = math.inf
                continue

            # Exact chord-validity test: chord from pivot to cur is valid for ALL earlier buffered
            # points j iff slope_min <= m_cur <= slope_max.
            m_cur = (cur.value - pivot.value) / dt
            chord_valid = (m_cur >= slope_min - eps) and (m_cur <= slope_max + eps)

            # Also check if updating corridor with cur keeps corridor non-empty
            new_s_min, new_s_max = _update_corridor(pivot, cur, slope_min, slope_max)
            corridor_open = new_s_min <= new_s_max + eps

            if (not chord_valid) or (not corridor_open):
                # Archive prev (whose chord from pivot was valid for all earlier buffered points)
                if prev.t_seconds > pivot.t_seconds:
                    archived.append(prev)
                    pivot = prev
                    slope_min, slope_max = _update_corridor(pivot, cur, -math.inf, math.inf)
                else:
                    archived.append(cur)
                    pivot = cur
                    slope_min = -math.inf
                    slope_max = math.inf
            else:
                slope_min = new_s_min
                slope_max = new_s_max

            # If exact CompMax boundary reached, archive cur now to cap interval
            if cur.t_seconds - pivot.t_seconds >= self.comp_max_seconds - eps:
                if archived[-1].t_seconds < cur.t_seconds:
                    archived.append(cur)
                pivot = cur
                slope_min = -math.inf
                slope_max = math.inf

            prev = cur

        # Flush final sample
        if archived[-1].t_seconds < samples[-1].t_seconds:
            archived.append(samples[-1])
        return archived


class TwoStageHistorianCompressor:
    """Combined AVEVA-style Exception Reporting + Swinging Door Trending pipeline.

    When `strict_comp_dev_budget=True` (default), reserves `2 * exc_dev_eu` for stage-1 exception
    suppression and runs stage-2 SDT at `max(0.0, comp_dev_eu - 2 * exc_dev_eu)`, guaranteeing that
    even the two-stage archive reconstructs EVERY raw sample within `<= comp_dev_eu`!
    """

    def __init__(self, config: CompressionConfig, strict_comp_dev_budget: bool = True) -> None:
        self.config = config
        self.strict_comp_dev_budget = bool(strict_comp_dev_budget)
        if self.strict_comp_dev_budget and config.comp_dev_eu + 1e-12 < 2.0 * config.exc_dev_eu:
            raise ValueError(
                f"strict_comp_dev_budget requires comp_dev_eu ({config.comp_dev_eu}) >= 2 * exc_dev_eu "
                f"({2.0 * config.exc_dev_eu}) for {config.tag_id}"
            )
        self.exception_filter = ExceptionFilter(
            exc_dev_eu=config.exc_dev_eu,
            exc_max_seconds=config.effective_exc_max_seconds,
        )
        sdt_dev = (
            max(0.0, config.comp_dev_eu - 2.0 * config.exc_dev_eu)
            if self.strict_comp_dev_budget
            else config.comp_dev_eu
        )
        self.sdt_compressor = SwingingDoorCompressor(
            comp_dev_eu=sdt_dev,
            comp_max_seconds=config.comp_max_seconds,
        )

    def compress(self, samples: Sequence[HistorianSample]) -> tuple[list[HistorianSample], dict[str, Any]]:
        if not samples:
            return [], {"raw_count": 0, "after_exception_count": 0, "archived_count": 0, "compression_ratio": 1.0}
        exc = self.exception_filter.filter_series(samples)
        arch = self.sdt_compressor.compress(exc)
        ratio = float(len(samples)) / float(max(1, len(arch)))
        return arch, {
            "tag_id": self.config.tag_id,
            "raw_count": len(samples),
            "after_exception_count": len(exc),
            "archived_count": len(arch),
            "compression_ratio": round(ratio, 3),
        }


def reconstruct_linear(archived: Sequence[HistorianSample], query_timestamps: Sequence[float]) -> list[float]:
    """Piecewise-linear historian reconstruction matching archived quality boundaries."""
    if not archived:
        raise ValueError("Cannot reconstruct from an empty archive")
    _validate_monotonic_samples(archived)

    out: list[float] = []
    idx = 0
    n = len(archived)
    prev_tq: float | None = None
    for q_idx, tq in enumerate(query_timestamps):
        if not math.isfinite(tq):
            raise ValueError(f"Non-finite query timestamp at index {q_idx}: {tq!r}")
        if prev_tq is not None and tq < prev_tq:
            raise ValueError(
                f"Non-monotonic query_timestamps at index {q_idx}: {tq} < {prev_tq}"
            )
        prev_tq = tq
        while idx + 1 < n and archived[idx + 1].t_seconds <= tq:
            idx += 1
        a0 = archived[idx]
        if idx + 1 >= n or tq <= a0.t_seconds:
            out.append(a0.value)
            continue
        a1 = archived[idx + 1]
        if a1.quality_code != a0.quality_code or a1.t_seconds == a0.t_seconds:
            out.append(a0.value)
            continue
        frac = (tq - a0.t_seconds) / (a1.t_seconds - a0.t_seconds)
        out.append(a0.value + frac * (a1.value - a0.value))
    return out


def verify_sdt_bounds(
    raw: Sequence[HistorianSample],
    archived: Sequence[HistorianSample],
    comp_dev_eu: float,
    comp_max_seconds: int,
    tol_eps: float = 1e-9,
) -> dict[str, Any]:
    """Audit C4 bounds: max linear interpolation error <= CompDev, max archive interval <= CompMax,
    endpoint coverage, finite values, and step-hold quality-code parity."""
    if not raw:
        return {
            "passed": True,
            "first_timestamp_covered": True,
            "last_timestamp_covered": True,
            "quality_codes_ok": True,
            "max_abs_error_eu": 0.0,
            "max_archive_gap_seconds": 0.0,
            "archived_count": 0,
        }
    if not math.isfinite(comp_dev_eu) or comp_dev_eu < 0.0:
        raise ValueError(f"comp_dev_eu must be finite and >= 0, got {comp_dev_eu!r}")
    if not math.isfinite(comp_max_seconds) or comp_max_seconds <= 0:
        raise ValueError(f"comp_max_seconds must be finite and > 0, got {comp_max_seconds!r}")
    if not math.isfinite(tol_eps) or tol_eps < 0.0:
        raise ValueError(f"tol_eps must be finite and >= 0, got {tol_eps!r}")
    ts = [s.t_seconds for s in raw]
    recon = reconstruct_linear(archived, ts)
    errors = [abs(r - s.value) for r, s in zip(recon, raw)]
    finite_err = all(math.isfinite(e) for e in errors)
    max_err = max(errors) if finite_err else math.inf
    gaps = [archived[i + 1].t_seconds - archived[i].t_seconds for i in range(len(archived) - 1)]
    finite_gap = all(math.isfinite(g) for g in gaps)
    max_gap = (max(gaps) if gaps else 0.0) if finite_gap else math.inf
    first_covered = archived[0].t_seconds <= raw[0].t_seconds
    last_covered = archived[-1].t_seconds >= raw[-1].t_seconds
    arch_ts = [a.t_seconds for a in archived]
    arch_qs = [a.quality_code for a in archived]
    raw_ts = [r.t_seconds for r in raw]
    raw_qs = [r.quality_code for r in raw]
    quality_ok = True
    for s in raw:
        pos = bisect.bisect_right(arch_ts, s.t_seconds) - 1
        if pos < 0 or arch_qs[pos] != s.quality_code:
            quality_ok = False
            break
    if quality_ok:
        for a in archived:
            if raw_ts[0] <= a.t_seconds <= raw_ts[-1]:
                rpos = bisect.bisect_right(raw_ts, a.t_seconds) - 1
                if rpos >= 0 and a.quality_code != raw_qs[rpos]:
                    quality_ok = False
                    break
    passed = (
        first_covered
        and last_covered
        and quality_ok
        and finite_err
        and finite_gap
        and (max_err <= comp_dev_eu + tol_eps)
        and (max_gap <= comp_max_seconds + tol_eps)
    )
    return {
        "passed": passed,
        "first_timestamp_covered": first_covered,
        "last_timestamp_covered": last_covered,
        "quality_codes_ok": quality_ok,
        "max_abs_error_eu": max_err,
        "comp_dev_eu": comp_dev_eu,
        "max_archive_gap_seconds": max_gap,
        "comp_max_seconds": comp_max_seconds,
        "raw_count": len(raw),
        "archived_count": len(archived),
        "compression_ratio": round(len(raw) / max(1, len(archived)), 3),
    }


def postgres_sdt_archive_ddl() -> str:
    """Canonical PostgreSQL 17 partitioned DDL for existing Compose PostgreSQL (zero new containers)."""
    return """-- Refinery A WM-1c SDT Historian Archive (PostgreSQL 17, ADR-0070 POSTGRES_AND_DELTA_SDT)
CREATE TABLE IF NOT EXISTS ot_historian_sdt_archive (
    tag_id            TEXT             NOT NULL,
    archived_at_utc   TIMESTAMPTZ      NOT NULL,
    value_eu          DOUBLE PRECISION NOT NULL,
    quality_code      TEXT             NOT NULL,
    comp_stage        TEXT             NOT NULL DEFAULT 'SDT_V2',
    provenance_class  TEXT             NOT NULL DEFAULT 'SYNTHETIC',
    PRIMARY KEY (tag_id, archived_at_utc)
) PARTITION BY RANGE (archived_at_utc);

CREATE TABLE IF NOT EXISTS ot_historian_sdt_archive_default
    PARTITION OF ot_historian_sdt_archive DEFAULT;

CREATE INDEX IF NOT EXISTS idx_ot_historian_sdt_tag_time
    ON ot_historian_sdt_archive (tag_id, archived_at_utc DESC);
"""


def write_sdt_parquet_archive(
    archived_samples: Sequence[HistorianSample],
    output_dir: str | Path,
    epoch_start_utc: datetime,
    partition_name: str = "part-00000.parquet",
) -> dict[str, Any]:
    """Write compressed SDT points to a deterministic Parquet archive with SHA-256 manifest."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    if epoch_start_utc.tzinfo is None:
        epoch_start_utc = epoch_start_utc.replace(tzinfo=timezone.utc)
    base_ts = epoch_start_utc.timestamp()

    rows_tag = [s.tag_id for s in archived_samples]
    rows_t = [float(s.t_seconds) for s in archived_samples]
    rows_iso = [
        datetime.fromtimestamp(base_ts + float(s.t_seconds), tz=timezone.utc).isoformat().replace("+00:00", "Z")
        for s in archived_samples
    ]
    rows_val = [float(s.value) for s in archived_samples]
    rows_q = [s.quality_code for s in archived_samples]
    rows_prov = ["SYNTHETIC" for _ in archived_samples]

    table = pa.table(
        {
            "tag_id": pa.array(rows_tag, type=pa.string()),
            "t_seconds": pa.array(rows_t, type=pa.float64()),
            "archived_at_utc": pa.array(rows_iso, type=pa.string()),
            "value_eu": pa.array(rows_val, type=pa.float64()),
            "quality_code": pa.array(rows_q, type=pa.string()),
            "provenance_class": pa.array(rows_prov, type=pa.string()),
        }
    )
    parquet_file = out_path / partition_name
    pq.write_table(table, parquet_file, compression="snappy")
    digest = hashlib.sha256(parquet_file.read_bytes()).hexdigest()
    manifest = {
        "schema_version": "2.0.0",
        "format": "parquet_sdt_archive",
        "file": partition_name,
        "row_count": len(archived_samples),
        "sha256": digest,
        "postgres_table": "ot_historian_sdt_archive",
    }
    (out_path / "_sdt_manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def read_sdt_parquet_archive(parquet_file: str | Path) -> list[HistorianSample]:
    """Read compressed SDT points back from a Parquet archive."""
    import pyarrow.parquet as pq

    tbl = pq.read_table(Path(parquet_file))
    cols = tbl.to_pydict()
    return [
        HistorianSample(
            tag_id=str(cols["tag_id"][i]),
            t_seconds=float(cols["t_seconds"][i]),
            value=float(cols["value_eu"][i]),
            quality_code=str(cols["quality_code"][i]),
        )
        for i in range(tbl.num_rows)
    ]


def _validate_monotonic_samples(samples: Sequence[HistorianSample]) -> None:
    if not samples:
        return
    if not math.isfinite(samples[0].t_seconds):
        raise ValueError(f"Non-finite timestamp at index 0: {samples[0].t_seconds!r}")
    for i in range(1, len(samples)):
        if not math.isfinite(samples[i].t_seconds):
            raise ValueError(f"Non-finite timestamp at index {i}: {samples[i].t_seconds!r}")
        if samples[i].t_seconds <= samples[i - 1].t_seconds:
            raise ValueError(
                f"Non-strictly-increasing timestamps at index {i}: {samples[i].t_seconds} <= {samples[i - 1].t_seconds}"
            )
