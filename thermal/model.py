"""Drift-model per ruimte: simpel, data-gedreven, verslaat persistence.

Model (geen constante term — fysisch: bij T_room=T_out en PV=0 is drift nul):
    dT/dt = a·(T_out − T_room) + b·PV              (natuurlijke drift)
    dT/dt = drift + cooling_rate                    (airco koelen, ≤0)
    dT/dt = drift + heating_rate                    (airco verwarmen, ≥0)

Parameters worden gefit met lineaire regressie op HVAC-off periodes.
Cooling/heating rates worden geforceerd op het juiste teken.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Tuple

import numpy as np
import pandas as pd


@dataclass
class DriftParams:
    """Gekalibreerde drift-parameters per ruimte."""
    a: float  # koppeling met buitentemperatuur (1/h)
    b: float  # zoninstraling (K per kWh PV)
    
    cooling_rate: float = 0.0   # temperatuurdaling per uur bij koelen (≤0)
    heating_rate: float = 0.0   # temperatuurstijging per uur bij verwarmen (≥0)
    
    drift_rmse: float = 0.0
    n_off: int = 0
    n_cool: int = 0
    n_heat: int = 0


def fit_drift_model(
    thermal_df: pd.DataFrame,
    room_id: str,
) -> Optional[DriftParams]:
    """Fit drift + HVAC-effect op historische data."""
    meas = thermal_df.get(f"{room_id}_temp")
    t_out = thermal_df.get("outdoor_temp")
    pv = pd.to_numeric(
        thermal_df.get("pv_production", pd.Series(0, index=thermal_df.index)),
        errors="coerce",
    ).fillna(0.0)
    
    if meas is None or t_out is None or len(meas) < 48:
        return None
    
    dT = meas.diff().shift(-1)
    t_diff = t_out - meas
    
    from thermal.controller import ha_replay_mode
    modes = np.array([ha_replay_mode(thermal_df.iloc[i], room_id) for i in range(len(thermal_df))])
    
    # --- Drift fit op HVAC-off periodes (alleen a·(Tout−Troom) + b·PV, geen constante) ---
    off_mask = (
        (modes == "off")
        & dT.notna().to_numpy()
        & t_diff.notna().to_numpy()
        & np.isfinite(t_diff.to_numpy())
    )
    
    if off_mask.sum() < 48:
        return None
    
    X = np.column_stack([
        t_diff[off_mask].to_numpy(),
        pv[off_mask].to_numpy(),
    ])
    y = dT[off_mask].to_numpy()
    coeffs, residuals, rank, singular = np.linalg.lstsq(X, y, rcond=None)
    y_pred = X @ coeffs
    drift_rmse = float(np.sqrt(np.mean((y - y_pred) ** 2)))
    
    # --- Koel-effect (geforceerd ≤ 0) ---
    cool_mask = (
        (modes == "cool")
        & dT.notna().to_numpy()
        & t_diff.notna().to_numpy()
    )
    cooling_rate = 0.0
    n_cool = int(cool_mask.sum())
    if n_cool > 24:
        Xc = np.column_stack([
            t_diff[cool_mask].to_numpy(),
            pv[cool_mask].to_numpy(),
        ])
        drift_c = Xc @ coeffs
        actual_c = dT[cool_mask].to_numpy()
        raw = float(np.mean(actual_c - drift_c))
        cooling_rate = min(0.0, raw)  # forceer ≤ 0
    
    # --- Verwarmings-effect (geforceerd ≥ 0) ---
    heat_mask = (
        (modes == "heat")
        & dT.notna().to_numpy()
        & t_diff.notna().to_numpy()
    )
    heating_rate = 0.0
    n_heat = int(heat_mask.sum())
    if n_heat > 24:
        Xh = np.column_stack([
            t_diff[heat_mask].to_numpy(),
            pv[heat_mask].to_numpy(),
        ])
        drift_h = Xh @ coeffs
        actual_h = dT[heat_mask].to_numpy()
        raw = float(np.mean(actual_h - drift_h))
        heating_rate = max(0.0, raw)  # forceer ≥ 0
    
    return DriftParams(
        a=float(coeffs[0]),
        b=float(coeffs[1]),
        cooling_rate=cooling_rate,
        heating_rate=heating_rate,
        drift_rmse=drift_rmse,
        n_off=int(off_mask.sum()),
        n_cool=n_cool,
        n_heat=n_heat,
    )


def _drift_per_hour(t_room: float, t_out: float, pv_kwh: float, params: DriftParams) -> float:
    """Bereken natuurlijke drift (°C/h) — geen constante term."""
    return params.a * (t_out - t_room) + params.b * pv_kwh


def simulate_drift(
    t_start: float,
    t_out_series: np.ndarray,
    pv_series: np.ndarray,
    hvac_modes: np.ndarray,
    params: DriftParams,
    dt_h: float = 1.0,
) -> np.ndarray:
    """Simuleer temperatuurverloop met drift-model."""
    n = len(t_out_series)
    temps = np.full(n, np.nan)
    t = t_start
    
    for i in range(n):
        if not np.isfinite(t_out_series[i]):
            continue
        
        drift = dt_h * _drift_per_hour(t, t_out_series[i], pv_series[i], params)
        
        mode = hvac_modes[i] if i < len(hvac_modes) else "off"
        if mode == "cool":
            drift += dt_h * params.cooling_rate
        elif mode == "heat":
            drift += dt_h * params.heating_rate
        
        t += drift
        temps[i] = t
    
    return temps


def simulate_open_loop_drift(
    thermal_df: pd.DataFrame,
    room_id: str,
    params: DriftParams,
    *,
    hvac_off: bool = False,
    reanchor_hours: int = 72,
) -> np.ndarray:
    """Open-loop simulatie met periodieke herankering."""
    from thermal.controller import ha_replay_mode
    
    n = len(thermal_df)
    t_out = thermal_df["outdoor_temp"].to_numpy(dtype=float)
    pv = pd.to_numeric(
        thermal_df.get("pv_production", pd.Series(0, index=thermal_df.index)),
        errors="coerce",
    ).fillna(0.0).to_numpy()
    meas = thermal_df.get(f"{room_id}_temp")
    meas_arr = meas.to_numpy(dtype=float) if meas is not None else np.full(n, np.nan)
    
    modes = np.array(["off"] * n) if hvac_off else np.array([
        ha_replay_mode(thermal_df.iloc[i], room_id) for i in range(n)
    ])
    
    temps = np.full(n, np.nan)
    i = 0
    
    while i < n:
        while i < n and not (np.isfinite(t_out[i]) and np.isfinite(meas_arr[i])):
            i += 1
        if i >= n:
            break
        
        end = min(i + reanchor_hours, n)
        seg = simulate_drift(float(meas_arr[i]), t_out[i:end], pv[i:end], modes[i:end], params)
        for j in range(len(seg)):
            if np.isfinite(seg[j]):
                temps[i + j] = seg[j]
        
        i = end
    
    return temps
