"""Koppel PV en bereken forecast-metrics op thermal data."""

from __future__ import annotations

from typing import Dict, Optional

import pandas as pd


def attach_pv_to_thermal(
    thermal_df: pd.DataFrame,
    prepared: Optional[pd.DataFrame],
) -> pd.DataFrame:
    """Voeg ``pv_production`` (kWh/uur) toe, uitgelijnd op thermal index."""
    if prepared is None or "pv_production" not in prepared.columns:
        return thermal_df
    out = thermal_df.copy()
    out["pv_production"] = (
        pd.to_numeric(prepared["pv_production"], errors="coerce")
        .reindex(out.index)
        .fillna(0.0)
    )
    return out
