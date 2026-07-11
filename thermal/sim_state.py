"""Hulpfuncties voor thermische simulatie bij gaten in de data."""

from __future__ import annotations

from typing import List, Optional, Tuple

import pandas as pd

from thermal.data_quality import overlap_valid_bounds, room_step_mask, sim_step_mask


def initial_measured_temp(
    thermal_df: pd.DataFrame,
    room_id: str,
    *,
    default: float = 20.0,
) -> float:
    """Starttemperatuur = eerste geldige stap (temp + vereiste velden)."""
    col = f"{room_id}_temp"
    meas = thermal_df.get(col)
    valid = sim_step_mask(thermal_df, room_id)
    if meas is not None and valid.any():
        first_with_temp = meas.notna() & valid
        if first_with_temp.any():
            return float(meas.loc[first_with_temp].iloc[0])
        return float(meas.loc[valid].iloc[0])
    if meas is not None and meas.notna().any():
        return float(meas.dropna().iloc[0])
    return default


def room_eval_mask(thermal_df: pd.DataFrame, room_id: str) -> pd.Series:
    """Uren voor RMSE/kalibratie-gewicht (volledig geldig datapunt)."""
    return room_step_mask(thermal_df, room_id)


def room_temp_coverage(thermal_df: pd.DataFrame, room_id: str) -> float:
    col = f"{room_id}_temp"
    if col not in thermal_df.columns or len(thermal_df) == 0:
        return 0.0
    return float(thermal_df[col].notna().mean())


def overlap_period_bounds(
    thermal_df: pd.DataFrame,
    room_ids: List[str],
) -> Tuple[Optional[pd.Timestamp], Optional[pd.Timestamp]]:
    return overlap_valid_bounds(thermal_df, room_ids)
