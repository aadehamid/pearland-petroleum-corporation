#!/usr/bin/env python3
"""Public Hurricane Harvey (August 2017) NOAA/NHC & EIA PADD 3 Vintage Ingestion (ADR-0077 D-14, PR-7.1).

Downloads, SHA-256 verifies, parses, and pins seven official public Hurricane Harvey (August 2017)
datasets as secret-free OBSERVED vintages, uploading the raw artifacts and manifest to the
operational Cloudflare R2 bucket (`pearland-petroleum-corp`) via `cf` with round-trip SHA-256 checks:

1. NOAA/NHC ATCF Best Track (`bal092017.dat.gz`, AL092017 Hurricane Harvey)
2. NOAA/NHC Public Advisory #16 (`al092017.public.016.shtml`, pre-landfall 2017-08-24T15:00Z)
3. NOAA/NHC Public Advisory #23 (`al092017.public.023.shtml`, Cat 4 landfall 2017-08-26T03:00Z)
4. NOAA/NHC Public Advisory #30 (`al092017.public.030.shtml`, Houston flood stall 2017-08-27T21:00Z)
5. NOAA NCEI GHCN-Daily Houston Hobby Airport (`USW00012918`, 2017-08-20..2017-09-05 PRCP/AWND/WSF2)
6. EIA Weekly Gulf Coast (PADD 3) Refinery Utilization (`W_NA_YUP_R30_PERw.xls`, Aug-Oct 2017 window)
7. EIA Weekly Gulf Coast (PADD 3) Refiner Net Input of Crude Oil (`WCRRIP32w.xls`, Aug-Oct 2017 window)

Provenance discipline (AGENTS.md, SCENARIO-001 §4):
- Directly parsed NOAA/NHC track points, public advisory headers/winds/pressures, NCEI daily
  precipitation/wind rows, and EIA weekly utilization and crude-input rows are classed `OBSERVED`.
- Summary metrics (Haversine distances to SYNTHETIC Pearland coordinates, track-derived elapsed
  hours within 250 km of Pearland, 5-day cumulative Hobby rainfall, peak gust converted to knots,
  and PADD 3 drops from the 2017-08-25 baseline) are classed `DERIVED`.
- Hidden-truth bucket `pearland-petroleum-hidden` is refused fail-closed (`ADR-0057`).
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import gzip
import hashlib
import html
import io
import json
import math
from pathlib import Path
import re
from typing import Any, Callable, Mapping, Sequence
import urllib.request

from generators.equinor_assay_ingest import (
    ALLOWED_OPERATIONAL_BUCKETS,
    DEFAULT_OPERATIONAL_BUCKET,
    _cf_r2_get_sha256,
    _cf_r2_put,
    canonical_json_sha256,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_VINTAGE_PATH = REPO_ROOT / "fixtures" / "golden" / "harvey_2017_noaa_eia_vintage.json"
GENERATOR_VERSION = "wp7b-harvey-vintage-ingest-1.1.0"

# Pearland / Houston Ship Channel nominal reference coordinates (SYNTHETIC site location, deg N / deg W)
PEARLAND_REF_LAT_DEG: float = 29.5636
PEARLAND_REF_LON_DEG: float = -95.2860
PEARLAND_PROXIMITY_RADIUS_KM: float = 250.0

HARVEY_TRACK_START_UTC = "2017-08-24T00:00:00Z"
HARVEY_TRACK_END_UTC = "2017-09-01T00:00:00Z"
HARVEY_EIA_START_DATE = "2017-08-04"
HARVEY_EIA_END_DATE = "2017-10-13"
HARVEY_EIA_BASELINE_DATE = "2017-08-25"
HARVEY_RAIN_WINDOW_START = "2017-08-25"
HARVEY_RAIN_WINDOW_END = "2017-08-29"

HARVEY_SOURCE_CATALOG: tuple[dict[str, str], ...] = (
    {
        "source_key": "nhc_best_track",
        "source_agency": "NOAA/NHC",
        "dataset_id": "NHC-ATCF-BEST-AL092017-HARVEY",
        "r2_subdir": "noaa",
        "r2_filename": "bal092017.dat.gz",
        "content_type": "application/gzip",
        "expected_sha256": "e637e59fafadd8a6db96dfb4d4a931b35ac082731104d0cd77d79a662f0c806b",
        "source_url": "https://ftp.nhc.noaa.gov/atcf/archive/2017/bal092017.dat.gz",
    },
    {
        "source_key": "nhc_advisory_016",
        "source_agency": "NOAA/NHC",
        "dataset_id": "NHC-PUBLIC-ADV-016-AL092017",
        "r2_subdir": "noaa",
        "r2_filename": "al092017_public_016.shtml",
        "content_type": "text/html; charset=utf-8",
        "expected_sha256": "2a98d6716620ba5e73bd133a1adfb888c29049ef9eb5051f3f0754935f038bf8",
        "source_url": "https://www.nhc.noaa.gov/archive/2017/al09/al092017.public.016.shtml?",
    },
    {
        "source_key": "nhc_advisory_023",
        "source_agency": "NOAA/NHC",
        "dataset_id": "NHC-PUBLIC-ADV-023-AL092017",
        "r2_subdir": "noaa",
        "r2_filename": "al092017_public_023.shtml",
        "content_type": "text/html; charset=utf-8",
        "expected_sha256": "a6e16352d81f0a8fe75c4321bd6b407c158339608f7c7c0e8b04dc13bb8e64ea",
        "source_url": "https://www.nhc.noaa.gov/archive/2017/al09/al092017.public.023.shtml?",
    },
    {
        "source_key": "nhc_advisory_030",
        "source_agency": "NOAA/NHC",
        "dataset_id": "NHC-PUBLIC-ADV-030-AL092017",
        "r2_subdir": "noaa",
        "r2_filename": "al092017_public_030.shtml",
        "content_type": "text/html; charset=utf-8",
        "expected_sha256": "3a5389a30ed7fe88a4c58dd79c2753a22f41bfa435fe6abb780a35d1a821551b",
        "source_url": "https://www.nhc.noaa.gov/archive/2017/al09/al092017.public.030.shtml?",
    },
    {
        "source_key": "ncei_hobby_daily",
        "source_agency": "NOAA/NCEI",
        "dataset_id": "NCEI-GHCND-USW00012918-20170820-20170905",
        "r2_subdir": "noaa",
        "r2_filename": "ncei_usw00012918_harvey_2017.csv",
        "content_type": "text/csv",
        "expected_sha256": "60755154e82c44cd2637af5e050d8653a8b78c4ec30e5561d2f04c2137878201",
        "source_url": (
            "https://www.ncei.noaa.gov/access/services/data/v1"
            "?dataset=daily-summaries&stations=USW00012918"
            "&startDate=2017-08-20&endDate=2017-09-05"
            "&dataTypes=PRCP,AWND,WSF2&format=csv&units=metric"
        ),
    },
    {
        "source_key": "eia_padd3_utilization",
        "source_agency": "EIA",
        "dataset_id": "EIA-PET-W_NA_YUP_R30_PER-WEEKLY",
        "r2_subdir": "eia",
        "r2_filename": "W_NA_YUP_R30_PERw.xls",
        "content_type": "application/vnd.ms-excel",
        "expected_sha256": "9f7816b911df8e276eb09a385eb4a2e5c2abf6991d3928eb8807df18eb1f3d6b",
        "source_url": "https://www.eia.gov/dnav/pet/hist_xls/W_NA_YUP_R30_PERw.xls",
    },
    {
        "source_key": "eia_padd3_crude_input",
        "source_agency": "EIA",
        "dataset_id": "EIA-PET-WCRRIP32-WEEKLY",
        "r2_subdir": "eia",
        "r2_filename": "WCRRIP32w.xls",
        "content_type": "application/vnd.ms-excel",
        "expected_sha256": "86079580169c01a5de4ff4c1f9c575ab597cc063fed9fd0781cf522ead83a308",
        "source_url": "https://www.eia.gov/dnav/pet/hist_xls/WCRRIP32w.xls",
    },
)


def haversine_km(lat1_deg: float, lon1_deg: float, lat2_deg: float, lon2_deg: float) -> float:
    """Great-circle distance in km (WGS84 mean spherical Earth radius 6371.0088 km)."""
    r_km = 6371.0088
    p1 = math.radians(lat1_deg)
    p2 = math.radians(lat2_deg)
    dp = math.radians(lat2_deg - lat1_deg)
    dl = math.radians(lon2_deg - lon1_deg)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r_km * math.asin(math.sqrt(min(1.0, max(0.0, a))))


def _parse_atcf_coord(token: str) -> float:
    s = token.strip().upper()
    if len(s) < 2 or s[-1] not in ("N", "S", "E", "W"):
        raise ValueError(f"Invalid ATCF coordinate token: {token!r}")
    val = int(s[:-1]) / 10.0
    return -val if s[-1] in ("S", "W") else val


def parse_nhc_best_track_gz(raw_bytes: bytes) -> dict[str, Any]:
    """Parse NOAA/NHC ATCF `bal092017.dat.gz` into deduplicated OBSERVED track fixes + DERIVED summary."""
    text = gzip.decompress(raw_bytes).decode("ascii")
    by_ts: dict[str, dict[str, Any]] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 11:
            raise ValueError(f"Malformed ATCF line with {len(parts)} columns: {line!r}")
        basin, cyclone_num, ymdh = parts[0], parts[1], parts[2]
        if basin != "AL" or cyclone_num != "09":
            raise ValueError(f"Unexpected ATCF storm identifier: {basin}{cyclone_num}")
        if len(ymdh) != 10 or not ymdh.isdigit():
            raise ValueError(f"Unexpected ATCF timestamp: {ymdh!r}")
        dt_utc = f"{ymdh[0:4]}-{ymdh[4:6]}-{ymdh[6:8]}T{ymdh[8:10]}:00:00Z"
        if not (HARVEY_TRACK_START_UTC <= dt_utc <= HARVEY_TRACK_END_UTC):
            continue
        if dt_utc in by_ts:
            continue
        lat_deg = _parse_atcf_coord(parts[6])
        lon_deg = _parse_atcf_coord(parts[7])
        vmax_kt = int(parts[8])
        mslp_mb = int(parts[9])
        status = parts[10]
        dist_km = round(haversine_km(lat_deg, lon_deg, PEARLAND_REF_LAT_DEG, PEARLAND_REF_LON_DEG), 2)
        by_ts[dt_utc] = {
            "timestamp_utc": dt_utc,
            "lat_deg": round(lat_deg, 2),
            "lon_deg": round(lon_deg, 2),
            "vmax_kt": vmax_kt,
            "mslp_mb": mslp_mb,
            "storm_status": status,
            "distance_to_pearland_km": dist_km,
            "provenance_class": "OBSERVED",
            "distance_provenance_class": "DERIVED",
        }

    fixes = [by_ts[k] for k in sorted(by_ts)]
    if len(fixes) < 20:
        raise ValueError(f"Expected >= 20 Harvey track fixes in window, found {len(fixes)}")

    peak_fix = max(fixes, key=lambda r: (r["vmax_kt"], -r["mslp_mb"]))
    closest_fix = min(fixes, key=lambda r: r["distance_to_pearland_km"])
    # Derive proximity residence hours dynamically from fixes within PEARLAND_PROXIMITY_RADIUS_KM.
    near_fixes = [r for r in fixes if r["distance_to_pearland_km"] <= PEARLAND_PROXIMITY_RADIUS_KM]
    if len(near_fixes) >= 2:
        t0 = datetime.fromisoformat(near_fixes[0]["timestamp_utc"].replace("Z", "+00:00"))
        t1 = datetime.fromisoformat(near_fixes[-1]["timestamp_utc"].replace("Z", "+00:00"))
        within_250km_hours = round((t1 - t0).total_seconds() / 3600.0, 2)
        near_start = near_fixes[0]["timestamp_utc"]
        near_end = near_fixes[-1]["timestamp_utc"]
    else:
        within_250km_hours = 0.0
        near_start = None
        near_end = None

    return {
        "storm_id": "AL092017",
        "storm_name": "HARVEY",
        "window_utc": {"start": HARVEY_TRACK_START_UTC, "end": HARVEY_TRACK_END_UTC},
        "fix_count": len(fixes),
        "fixes": fixes,
        "observed_peaks": {
            "provenance_class": "OBSERVED",
            "peak_vmax_kt": peak_fix["vmax_kt"],
            "peak_mslp_mb": peak_fix["mslp_mb"],
            "peak_timestamp_utc": peak_fix["timestamp_utc"],
            "peak_lat_deg": peak_fix["lat_deg"],
            "peak_lon_deg": peak_fix["lon_deg"],
        },
        "derived_summary": {
            "provenance_class": "DERIVED",
            "proximity_radius_km": PEARLAND_PROXIMITY_RADIUS_KM,
            "closest_approach_km_to_pearland": closest_fix["distance_to_pearland_km"],
            "closest_approach_timestamp_utc": closest_fix["timestamp_utc"],
            "within_250km_pearland_fix_count": len(near_fixes),
            "within_250km_pearland_start_utc": near_start,
            "within_250km_pearland_end_utc": near_end,
            "within_250km_pearland_hours": within_250km_hours,
        },
    }


def parse_nhc_public_advisory_html(raw_bytes: bytes, *, expected_advisory_number: int) -> dict[str, Any]:
    """Parse an official NOAA/NHC Harvey 2017 Public Advisory `.shtml` archive page."""
    text = html.unescape(raw_bytes.decode("utf-8", "replace"))
    pre_match = re.search(r"<pre>(.*?)</pre>", text, re.S | re.I)
    body = pre_match.group(1) if pre_match else text

    adv_match = re.search(r"ADVISORY\s+NUMBER\s+(\d+)", body, re.I)
    if not adv_match:
        raise ValueError("Missing NHC ADVISORY NUMBER header in public advisory")
    adv_num = int(adv_match.group(1))
    if adv_num != expected_advisory_number:
        raise ValueError(f"Expected NHC advisory {expected_advisory_number}, got {adv_num}")

    if "HARVEY" not in body.upper() or "AL092017" not in body.upper():
        raise ValueError("Public advisory does not reference AL092017 HARVEY")

    # Parse local CDT issue header (e.g. "1000 AM CDT Thu Aug 24 2017") and UTC from SUMMARY line.
    cdt_match = re.search(
        r"^(\d{3,4}\s+[AP]M\s+CDT\s+[A-Z][a-z]{2}\s+[A-Z][a-z]{2}\s+\d{1,2}\s+\d{4})\s*$",
        body,
        re.M,
    )
    if not cdt_match:
        raise ValueError(f"Could not parse CDT issue timestamp in NHC advisory {adv_num}")
    cdt_str = cdt_match.group(1).strip()
    dt_cdt = datetime.strptime(cdt_str, "%I%M %p CDT %a %b %d %Y")
    # CDT is UTC-5
    issued_utc_dt = datetime(
        dt_cdt.year, dt_cdt.month, dt_cdt.day, dt_cdt.hour, dt_cdt.minute, tzinfo=timezone.utc
    )
    from datetime import timedelta

    issued_utc = (issued_utc_dt + timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ")

    wind_match = re.search(r"MAXIMUM SUSTAINED WINDS\.{3}(\d+)\s+MPH", body)
    pres_match = re.search(r"MINIMUM CENTRAL PRESSURE\.{3}(\d+)\s+MB", body)
    move_match = re.search(r"PRESENT MOVEMENT\.{3}([^\n]+)", body)
    if not wind_match or not pres_match or not move_match:
        raise ValueError(f"Missing wind/pressure/movement summary fields in NHC advisory {adv_num}")

    max_wind_mph = int(wind_match.group(1))
    min_pressure_mb = int(pres_match.group(1))
    movement = " ".join(move_match.group(1).strip().split())
    return {
        "storm_id": "AL092017",
        "advisory_number": adv_num,
        "issued_cdt_text": cdt_str,
        "issued_utc": issued_utc,
        "max_sustained_winds_mph": max_wind_mph,
        "min_central_pressure_mb": min_pressure_mb,
        "present_movement": movement,
        "mentions_storm_surge": "STORM SURGE" in body.upper(),
        "mentions_flooding_rainfall": "RAINFALL:" in body.upper() and "FLOOD" in body.upper(),
        "provenance_class": "OBSERVED",
    }


def parse_ncei_hobby_csv(raw_bytes: bytes) -> dict[str, Any]:
    """Parse NOAA NCEI GHCN-Daily metric CSV for Houston Hobby Airport (`USW00012918`)."""
    text = raw_bytes.decode("utf-8")
    reader = csv.DictReader(io.StringIO(text))
    rows: list[dict[str, Any]] = []
    for rec in reader:
        station = (rec.get("STATION") or "").strip()
        if station != "USW00012918":
            raise ValueError(f"Unexpected NCEI station id: {station!r}")
        date_str = (rec.get("DATE") or "").strip()
        prcp_mm = float(rec["PRCP"])
        awnd_m_s = float(rec["AWND"])
        wsf2_m_s = float(rec["WSF2"])
        for val in (prcp_mm, awnd_m_s, wsf2_m_s):
            if not math.isfinite(val) or val < 0.0:
                raise ValueError(f"Invalid NCEI metric value on {date_str}: {rec}")
        rows.append(
            {
                "date": date_str,
                "prcp_mm": round(prcp_mm, 2),
                "awnd_m_s": round(awnd_m_s, 2),
                "wsf2_m_s": round(wsf2_m_s, 2),
                "provenance_class": "OBSERVED",
            }
        )

    rows.sort(key=lambda r: r["date"])
    if len(rows) < 10:
        raise ValueError(f"Expected >= 10 daily NCEI rows, found {len(rows)}")

    rain_window = [
        r for r in rows if HARVEY_RAIN_WINDOW_START <= r["date"] <= HARVEY_RAIN_WINDOW_END
    ]
    if len(rain_window) != 5:
        raise ValueError(f"Expected 5 core Harvey rainfall days (2017-08-25..29), found {len(rain_window)}")
    cum_5d_mm = sum(r["prcp_mm"] for r in rain_window)
    peak_day = max(rain_window, key=lambda r: r["prcp_mm"])
    peak_wind = max(rain_window, key=lambda r: r["wsf2_m_s"])
    return {
        "station_id": "USW00012918",
        "station_name": "HOUSTON WILLIAM P HOBBY AIRPORT, TX US",
        "units": {"prcp_mm": "mm", "awnd_m_s": "m/s", "wsf2_m_s": "m/s"},
        "day_count": len(rows),
        "daily_observations": rows,
        "observed_peaks": {
            "provenance_class": "OBSERVED",
            "peak_daily_prcp_mm": peak_day["prcp_mm"],
            "peak_daily_prcp_date": peak_day["date"],
            "peak_wsf2_m_s": peak_wind["wsf2_m_s"],
            "peak_wsf2_date": peak_wind["date"],
        },
        "derived_summary": {
            "provenance_class": "DERIVED",
            "core_5day_window": {"start": HARVEY_RAIN_WINDOW_START, "end": HARVEY_RAIN_WINDOW_END},
            "cumulative_5day_prcp_mm": round(cum_5d_mm, 2),
            "cumulative_5day_prcp_in": round(cum_5d_mm / 25.4, 2),
            "peak_wsf2_kt": round(peak_wind["wsf2_m_s"] * 1.9438444924, 2),
        },
    }


def parse_eia_weekly_xls(
    raw_bytes: bytes,
    *,
    expected_sourcekey: str,
    value_unit: str,
) -> dict[str, Any]:
    """Parse an EIA Petroleum weekly `.xls` file (`Data 1` sheet) for the Aug-Oct 2017 Harvey window."""
    import xlrd

    wb = xlrd.open_workbook(file_contents=raw_bytes)
    if "Data 1" not in wb.sheet_names():
        raise ValueError(f"Expected 'Data 1' sheet in EIA workbook, found {wb.sheet_names()}")
    sh = wb.sheet_by_name("Data 1")
    sourcekey = str(sh.cell_value(1, 1)).strip()
    if sourcekey != expected_sourcekey:
        raise ValueError(f"Expected EIA Sourcekey {expected_sourcekey!r}, got {sourcekey!r}")
    series_title = str(sh.cell_value(2, 1)).strip()

    weekly_rows: list[dict[str, Any]] = []
    for r in range(3, sh.nrows):
        raw_date = sh.cell_value(r, 0)
        raw_val = sh.cell_value(r, 1)
        if not isinstance(raw_date, float) or not isinstance(raw_val, (int, float)):
            continue
        dt = xlrd.xldate_as_datetime(raw_date, wb.datemode)
        date_str = dt.strftime("%Y-%m-%d")
        if HARVEY_EIA_START_DATE <= date_str <= HARVEY_EIA_END_DATE:
            val = float(raw_val)
            if not math.isfinite(val) or val <= 0.0:
                raise ValueError(f"Invalid EIA value on {date_str}: {raw_val!r}")
            weekly_rows.append(
                {
                    "week_ending_date": date_str,
                    "value": round(val, 4),
                    "unit": value_unit,
                    "provenance_class": "OBSERVED",
                }
            )

    weekly_rows.sort(key=lambda row: row["week_ending_date"])
    by_date = {row["week_ending_date"]: row["value"] for row in weekly_rows}
    if HARVEY_EIA_BASELINE_DATE not in by_date:
        raise ValueError(f"Missing pre-Harvey baseline date {HARVEY_EIA_BASELINE_DATE} in {expected_sourcekey}")
    baseline_val = by_date[HARVEY_EIA_BASELINE_DATE]
    post_rows = [row for row in weekly_rows if row["week_ending_date"] > HARVEY_EIA_BASELINE_DATE]
    if not post_rows:
        raise ValueError(f"Missing post-Harvey observations in {expected_sourcekey}")
    trough_row = min(post_rows, key=lambda row: row["value"])
    drop_abs = trough_row["value"] - baseline_val
    drop_rel_pct = (drop_abs / baseline_val) * 100.0
    return {
        "sourcekey": sourcekey,
        "series_title": series_title,
        "unit": value_unit,
        "window_dates": {"start": HARVEY_EIA_START_DATE, "end": HARVEY_EIA_END_DATE},
        "observation_count": len(weekly_rows),
        "weekly_observations": weekly_rows,
        "observed_extremes": {
            "provenance_class": "OBSERVED",
            "pre_harvey_baseline_date": HARVEY_EIA_BASELINE_DATE,
            "pre_harvey_baseline_value": baseline_val,
            "trough_date": trough_row["week_ending_date"],
            "trough_value": trough_row["value"],
        },
        "derived_summary": {
            "provenance_class": "DERIVED",
            "drop_from_baseline_abs": round(drop_abs, 4),
            "drop_from_baseline_rel_pct": round(drop_rel_pct, 4),
        },
    }


def _default_fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": f"PPC/{GENERATOR_VERSION}"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()


def _cf_r2_upload_and_verify(
    *,
    bucket: str,
    r2_key: str,
    payload: bytes,
    content_type: str,
) -> dict[str, Any]:
    if bucket not in ALLOWED_OPERATIONAL_BUCKETS:
        raise ValueError(
            f"Refusing R2 upload to non-allowlisted bucket {bucket!r}; "
            f"allowed operational buckets: {sorted(ALLOWED_OPERATIONAL_BUCKETS)} (ADR-0057)"
        )
    expected_sha = hashlib.sha256(payload).hexdigest()
    _cf_r2_put(bucket, r2_key, payload, content_type)
    roundtrip_sha, roundtrip_len = _cf_r2_get_sha256(bucket, r2_key)
    if roundtrip_sha != expected_sha or roundtrip_len != len(payload):
        raise RuntimeError(
            f"R2 round-trip verification failed for {bucket}/{r2_key}: "
            f"uploaded=({expected_sha}, {len(payload)}) downloaded=({roundtrip_sha}, {roundtrip_len})"
        )
    return {
        "r2_uri": f"s3://{bucket}/{r2_key}",
        "r2_key": r2_key,
        "sha256": expected_sha,
        "byte_size": len(payload),
        "roundtrip_verified": True,
    }


def _parse_catalog_payload(entry: Mapping[str, str], raw_bytes: bytes) -> dict[str, Any]:
    key = entry["source_key"]
    if key == "nhc_best_track":
        return parse_nhc_best_track_gz(raw_bytes)
    if key == "nhc_advisory_016":
        return parse_nhc_public_advisory_html(raw_bytes, expected_advisory_number=16)
    if key == "nhc_advisory_023":
        return parse_nhc_public_advisory_html(raw_bytes, expected_advisory_number=23)
    if key == "nhc_advisory_030":
        return parse_nhc_public_advisory_html(raw_bytes, expected_advisory_number=30)
    if key == "ncei_hobby_daily":
        return parse_ncei_hobby_csv(raw_bytes)
    if key == "eia_padd3_utilization":
        return parse_eia_weekly_xls(
            raw_bytes,
            expected_sourcekey="W_NA_YUP_R30_PER",
            value_unit="percent_operable_capacity",
        )
    if key == "eia_padd3_crude_input":
        return parse_eia_weekly_xls(
            raw_bytes,
            expected_sourcekey="WCRRIP32",
            value_unit="thousand_barrels_per_day",
        )
    raise ValueError(f"Unsupported Harvey catalog source_key: {key!r}")


def _manifest_digest(manifest: Mapping[str, Any]) -> str:
    """Deterministic digest excluding non-semantic wall-clock generation timestamp."""
    payload = {k: v for k, v in manifest.items() if k not in ("manifest_sha256", "generated_at_utc")}
    return canonical_json_sha256(payload)


def ingest_harvey_vintage(
    *,
    vintage_date: str = "2026-11-29",
    bucket: str = DEFAULT_OPERATIONAL_BUCKET,
    catalog: Sequence[Mapping[str, str]] = HARVEY_SOURCE_CATALOG,
    fetch_fn: Callable[[str], bytes] = _default_fetch,
    upload_fn: Callable[..., dict[str, Any]] | None = _cf_r2_upload_and_verify,
    output_path: Path | None = None,
    overwrite_golden: bool = False,
) -> dict[str, Any]:
    """Two-phase fetch, SHA-256 verify, parse, optional R2 upload, and manifest write."""
    if bucket not in ALLOWED_OPERATIONAL_BUCKETS:
        raise ValueError(
            f"Refusing non-allowlisted R2 bucket {bucket!r}; "
            f"allowed operational buckets: {sorted(ALLOWED_OPERATIONAL_BUCKETS)} (ADR-0057)"
        )
    target = output_path if output_path is not None else (DEFAULT_VINTAGE_PATH if upload_fn is not None else None)
    if target is not None and target.resolve() == DEFAULT_VINTAGE_PATH.resolve():
        if upload_fn is None:
            raise ValueError(
                "Refusing to overwrite committed golden fixture in dry-run (--no-upload) mode; "
                "pass a distinct output_path or enable R2 upload."
            )
        if DEFAULT_VINTAGE_PATH.exists() and not overwrite_golden:
            raise ValueError(
                "Committed golden Harvey vintage fixture already exists; pass overwrite_golden=True "
                "(--overwrite-golden) to explicitly refresh it."
            )

    # Phase 1: fetch, verify SHA-256 pins, and parse all sources before touching R2.
    staged: list[tuple[Mapping[str, str], bytes, str, dict[str, Any]]] = []
    for entry in catalog:
        raw_bytes = fetch_fn(entry["source_url"])
        actual_sha = hashlib.sha256(raw_bytes).hexdigest()
        expected_sha = entry.get("expected_sha256")
        if not expected_sha:
            raise ValueError(f"Catalog entry {entry['source_key']!r} missing required expected_sha256 pin")
        if actual_sha != expected_sha:
            raise ValueError(
                f"SHA-256 pin mismatch for {entry['source_key']!r}: "
                f"expected={expected_sha} actual={actual_sha}"
            )
        parsed = _parse_catalog_payload(entry, raw_bytes)
        staged.append((entry, raw_bytes, actual_sha, parsed))

    # Phase 2: upload all verified raw artifacts + manifest to operational R2 bucket.
    sources_section: dict[str, Any] = {}
    for entry, raw_bytes, actual_sha, parsed in staged:
        r2_key = f"raw/external/{entry['r2_subdir']}/vintage={vintage_date}/{entry['r2_filename']}"
        if upload_fn is not None:
            r2_receipt = upload_fn(
                bucket=bucket,
                r2_key=r2_key,
                payload=raw_bytes,
                content_type=entry["content_type"],
            )
        else:
            r2_receipt = {
                "r2_uri": f"s3://{bucket}/{r2_key}",
                "r2_key": r2_key,
                "sha256": actual_sha,
                "byte_size": len(raw_bytes),
                "roundtrip_verified": False,
            }
        sources_section[entry["source_key"]] = {
            "dataset_id": entry["dataset_id"],
            "source_agency": entry["source_agency"],
            "source_url": entry["source_url"],
            "r2_key": r2_key,
            "r2_uri": r2_receipt["r2_uri"],
            "sha256": actual_sha,
            "byte_size": len(raw_bytes),
            "roundtrip_verified": bool(r2_receipt["roundtrip_verified"]),
            "provenance_class": "OBSERVED",
            "parsed": parsed,
        }

    manifest_r2_key = f"manifests/ingestion/harvey_2017_noaa_eia_vintage_{vintage_date}.json"
    manifest: dict[str, Any] = {
        "schema_version": "1.0.0",
        "vintage_id": f"PPC-HARVEY-2017-OBSERVED-VINTAGE-{vintage_date.replace('-', '')}",
        "vintage_date": vintage_date,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generator_version": GENERATOR_VERSION,
        "governing_adrs": ["ADR-0057", "ADR-0077"],
        "provenance_class": "OBSERVED",
        "r2_bucket": bucket,
        "manifest_r2_key": manifest_r2_key,
        "manifest_r2_uri": f"s3://{bucket}/{manifest_r2_key}",
        "upload_status": "UPLOADED_TO_R2" if upload_fn is not None else "DRY_RUN_NO_UPLOAD",
        "pearland_reference_coordinates_synthetic": {
            "lat_deg": PEARLAND_REF_LAT_DEG,
            "lon_deg": PEARLAND_REF_LON_DEG,
            "provenance_class": "SYNTHETIC",
        },
        "sources": sources_section,
    }
    manifest["manifest_sha256"] = _manifest_digest(manifest)

    if upload_fn is not None:
        manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")
        upload_fn(
            bucket=bucket,
            r2_key=manifest_r2_key,
            payload=manifest_bytes,
            content_type="application/json",
        )

    if target is not None:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    return manifest


def load_pinned_harvey_vintage(path: Path = DEFAULT_VINTAGE_PATH) -> dict[str, Any]:
    """Load and SHA-256 verify the committed Hurricane Harvey OBSERVED vintage fixture."""
    data = json.loads(path.read_text(encoding="utf-8"))
    expected = data.get("manifest_sha256")
    actual = _manifest_digest(data)
    if expected != actual:
        raise ValueError(f"Harvey vintage manifest_sha256 mismatch: expected={expected} actual={actual}")
    return data


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ingest pinned public Hurricane Harvey NOAA/EIA vintages.")
    parser.add_argument("--vintage-date", default="2026-11-29")
    parser.add_argument("--bucket", default=DEFAULT_OPERATIONAL_BUCKET)
    parser.add_argument("--no-upload", action="store_true", help="Skip Cloudflare R2 uploads (dry run).")
    parser.add_argument("--overwrite-golden", action="store_true", help="Explicitly overwrite committed golden fixture.")
    parser.add_argument("--output", type=Path, default=None, help="Optional output manifest JSON path.")
    args = parser.parse_args(argv)

    manifest = ingest_harvey_vintage(
        vintage_date=args.vintage_date,
        bucket=args.bucket,
        upload_fn=None if args.no_upload else _cf_r2_upload_and_verify,
        output_path=args.output,
        overwrite_golden=args.overwrite_golden,
    )
    print(
        json.dumps(
            {
                "vintage_id": manifest["vintage_id"],
                "upload_status": manifest["upload_status"],
                "r2_bucket": manifest["r2_bucket"],
                "manifest_sha256": manifest["manifest_sha256"],
                "sources": {k: v["sha256"] for k, v in manifest["sources"].items()},
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
