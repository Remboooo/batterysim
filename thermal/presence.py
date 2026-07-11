"""Aanwezigheidsprofiel (uur × weekdag) voor thermal forecast."""

from __future__ import annotations

from typing import Dict, Optional

import numpy as np
import pandas as pd

from settings import THERMAL_PRESENCE_HORIZON_HOURS, THERMAL_PRESENCE_THRESHOLD, time_step_hours
from thermal.artifacts import save_presence_profile
from thermal.rooms_registry import get_thermal_rooms


def build_presence_profile(thermal_df: pd.DataFrame, rooms: Optional[Dict] = None) -> Dict:
    """Train P(present) per ruimte, uur en weekdag."""
    rooms = get_thermal_rooms(rooms)
    profile: Dict[str, np.ndarray] = {}
    meta = {"hours": list(range(24)), "dow": list(range(7))}
    for room_id in rooms:
        col = f"{room_id}_aanwezigheid"
        if col not in thermal_df.columns:
            continue
        s = thermal_df[col].fillna(0).astype(float)
        df = pd.DataFrame({"p": s, "hour": s.index.hour, "dow": s.index.dayofweek})
        grid = np.zeros((7, 24), dtype=float)
        for dow in range(7):
            for hour in range(24):
                mask = (df["dow"] == dow) & (df["hour"] == hour)
                if mask.any():
                    grid[dow, hour] = float(df.loc[mask, "p"].mean())
        profile[room_id] = grid
    return {"profile": profile, "meta": meta}


def presence_expected_series(
    index: pd.DatetimeIndex,
    room_id: str,
    profile: Dict,
    *,
    threshold: float = THERMAL_PRESENCE_THRESHOLD,
    horizon_hours: float = THERMAL_PRESENCE_HORIZON_HOURS,
) -> pd.Series:
    """Per timestep: True als P(present) > drempel in komende horizon."""
    grid = profile["profile"].get(room_id)
    if grid is None:
        return pd.Series(True, index=index)
    dt = time_step_hours()
    steps = max(1, int(round(horizon_hours / dt)))
    out = np.zeros(len(index), dtype=bool)
    for i, ts in enumerate(index):
        found = False
        for k in range(steps):
            j = min(i + k, len(index) - 1)
            tj = index[j]
            p = float(grid[tj.dayofweek, tj.hour])
            if p >= threshold:
                found = True
                break
        out[i] = found
    return pd.Series(out, index=index)


def train_and_save_presence(thermal_df: pd.DataFrame, rooms: Optional[Dict] = None) -> Dict:
    prof = build_presence_profile(thermal_df, rooms)
    save_presence_profile(prof)
    return prof
