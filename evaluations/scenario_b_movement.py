"""Synthetic Scenario B measurements shared by the timeline and current exports.

The older walkthrough and live qualification snapshots retain their original bytes.
"""
from types import MappingProxyType
from typing import Any, Mapping

from generators.equations import LOT_QUANTITY_BASIS, _is_finite_real, _valid_lot_basis

BRANCH = "scn-b-s2"
LOT = "LOT-44"
TANK = "TK-101H"
MOVEMENT = "S2-M1"
QUANTITY_BBL = 500.0
NOMINAL_CRUDE_BPD = 180_000.0

# schemas/policy_thresholds.yaml, measurement_basis
VOLUME = MappingProxyType({
    "units": "bbl_60F",
    "quantity_basis": LOT_QUANTITY_BASIS,
    "volume_reference_temperature_f": 60.0,
    "volume_reference_pressure_psia": 14.696,
})


def same_quantity(requested: float, received: float) -> bool:
    """A correction may change the assay but cannot resize the receipt."""
    return _is_finite_real(requested) and _is_finite_real(received) and requested == received


def standard_volume(units: str, basis: str, temperature_f: float, pressure_psia: float) -> bool:
    """No implicit conversion of a received quantity."""
    return (units == VOLUME["units"] and _valid_lot_basis(basis)
            and temperature_f == VOLUME["volume_reference_temperature_f"]
            and pressure_psia == VOLUME["volume_reference_pressure_psia"])


def supported_measurement(row: Mapping[str, Any], amount: str) -> bool:
    """The two channels deliver one quantity on the same standard basis."""
    return (row.get("movement_id") == MOVEMENT and row.get("lot_id") == LOT
            and row.get("branch_id") == BRANCH and row.get("tank_id") == TANK
            and same_quantity(row.get(amount), QUANTITY_BBL)
            and standard_volume(row.get("units"), row.get("quantity_basis"),
                                row.get("volume_reference_temperature_f"),
                                row.get("volume_reference_pressure_psia")))


def _movement() -> dict[str, Any]:
    return {
        "movement_id": MOVEMENT, "branch_id": BRANCH, "lot_id": LOT, "tank_id": TANK,
        "provenance_class": "SYNTHETIC",
        "effective_at_utc": "2026-06-15T08:00:00Z",
        "recorded_at_utc": "2026-06-15T08:05:00Z",
        "published_at_utc": "2026-06-15T08:05:00Z",
        **VOLUME,
    }


def erp_movement() -> dict[str, Any]:
    return {
        **_movement(),
        "event_type": "CRUDE_RECEIPT_HOLD",
        "receipt_bbl": QUANTITY_BBL,
        "delivered_at_utc": "2026-06-15T08:05:00Z",
    }


def ece_movement() -> dict[str, Any]:
    return {
        **_movement(),
        "volume_bbl": QUANTITY_BBL,
        "delivered_at_utc": "2026-06-15T08:10:00Z",
    }
