"""Detectie van ventilatie/open-raam uren (hoge UA, airco irrelevant)."""

from __future__ import annotations

from typing import Any, Dict

import numpy as np
import pandas as pd


def _filter_cfg(room_cfg: Dict[str, Any]) -> Dict[str, Any]:
    return room_cfg.get("ventilation_filter") or {}


def ventilation_mask(
    thermal_df: pd.DataFrame,
    room_id: str,
    room_cfg: Dict[str, Any],
) -> pd.Series:
    """
    True = ventilatie/open raam — uitsluiten bij kalibratie/validatie (UA_open).

    Heuristiek (alleen als ventilation_filter.enabled):
    - HVAC operating aan → raam dicht (behouden), ook warme zomernachten
    - HVAC uit + kamer volgt buitentemp → ventilatie
    - 's nachts HVAC uit + matige koppeling met buiten → waarschijnlijk open raam
    """
    cfg = _filter_cfg(room_cfg)
    if not cfg.get("enabled"):
        return pd.Series(False, index=thermal_df.index)

    n = len(thermal_df)
    if n == 0:
        return pd.Series(dtype=bool)

    night_start = int(cfg.get("night_start", 21))
    night_end = int(cfg.get("night_end", 8))
    close_delta = float(cfg.get("close_delta_c", 2.5))
    night_delta = float(cfg.get("night_delta_c", 5.0))

    temp_col = f"{room_id}_temp"
    op_col = f"{room_id}_operating"
    t_room = thermal_df[temp_col].to_numpy() if temp_col in thermal_df.columns else np.full(n, np.nan)
    t_out = thermal_df["outdoor_temp"].to_numpy() if "outdoor_temp" in thermal_df.columns else np.full(n, np.nan)
    if op_col in thermal_df.columns:
        operating = thermal_df[op_col].fillna(0).astype(bool).to_numpy()
    else:
        operating = np.zeros(n, dtype=bool)

    hours = np.array([ts.hour for ts in thermal_df.index], dtype=int)
    is_night = (hours >= night_start) | (hours < night_end)

    vent = np.zeros(n, dtype=bool)
    d_room = np.diff(t_room, prepend=np.nan)
    d_out = np.diff(t_out, prepend=np.nan)
    for i in range(n):
        if operating[i]:
            continue
        tr, to = t_room[i], t_out[i]
        if not (np.isfinite(tr) and np.isfinite(to)):
            continue
        delta = abs(tr - to)
        if delta < close_delta:
            vent[i] = True
        elif is_night[i] and delta < night_delta:
            vent[i] = True
        elif i > 0 and np.isfinite(d_room[i]) and np.isfinite(d_out[i]):
            # HVAC uit maar kamer volgt buiten (open raam / ventilatie)
            if abs(d_room[i]) > 0.12 and np.sign(d_room[i]) == np.sign(d_out[i]):
                if abs(d_room[i]) <= abs(d_out[i]) * 1.8 + 0.05:
                    vent[i] = True

    return pd.Series(vent, index=thermal_df.index)


def closed_window_mask(
    thermal_df: pd.DataFrame,
    room_id: str,
    room_cfg: Dict[str, Any],
) -> pd.Series:
    """True = gesloten-raam regime (UA_closed) — gebruiken voor fit en RMSE."""
    return ~ventilation_mask(thermal_df, room_id, room_cfg)


def mask_stats(mask: pd.Series) -> Dict[str, float]:
    """Samenvatting dekkingsstatistiek voor een boolean mask (True = behouden)."""
    if len(mask) == 0:
        return {"n": 0, "frac": 0.0}
    n = int(mask.sum())
    return {"n": n, "frac": float(n / len(mask))}
