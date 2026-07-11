"""Open-loop en multi-step thermal voorspelling (bekende toekomstige inputs)."""

from __future__ import annotations

from typing import Dict, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from settings import THERMAL_REPLAY_BOUNDED, time_step_hours
from thermal.controller import bounded_thermal_step, ha_replay_mode
from thermal.data_quality import room_step_mask, sim_step_mask
from thermal.model import RoomParams, thermal_step
from thermal.power_alloc import measured_thermal_kw
from thermal.sim_state import initial_measured_temp
from thermal.ventilation import closed_window_mask


def _pv_series(thermal_df: pd.DataFrame) -> np.ndarray:
    if "pv_production" not in thermal_df.columns:
        return np.zeros(len(thermal_df))
    return pd.to_numeric(thermal_df["pv_production"], errors="coerce").fillna(0.0).to_numpy()


def _solar_gain_kw(pv_kwh: float, params: RoomParams) -> float:
    if pv_kwh <= 0 or params.q_solar_kw_per_kwh_pv <= 0:
        return 0.0
    return float(params.q_solar_kw_per_kwh_pv * pv_kwh)


def thermal_step_with_solar(
    t_room: float,
    t_out: float,
    q_hvac_kw: float,
    params: RoomParams,
    dt_h: float,
    *,
    pv_kwh: float = 0.0,
    bounded: bool = True,
) -> float:
    q_solar = _solar_gain_kw(pv_kwh, params)
    q_total = q_hvac_kw + q_solar
    if bounded and THERMAL_REPLAY_BOUNDED:
        return bounded_thermal_step(t_room, t_out, q_total, params, dt_h)
    return thermal_step(t_room, t_out, q_total, params, dt_h)


def precompute_replay_inputs(
    thermal_df: pd.DataFrame,
    room_id: str,
    params: RoomParams,
    room_cfg: Dict,
    rooms: Dict,
    *,
    smooth_q_hours: int = 0,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Bereken Q, T_out, PV en masks als numpy-arrays."""
    dt = time_step_hours()
    n = len(thermal_df)
    q = np.zeros(n)
    t_out = thermal_df["outdoor_temp"].to_numpy(dtype=float)
    pv = _pv_series(thermal_df)
    sim_valid = sim_step_mask(thermal_df, room_id).to_numpy()
    eval_mask = room_step_mask(thermal_df, room_id).to_numpy()
    meas = thermal_df.get(f"{room_id}_temp")
    meas_arr = (
        pd.to_numeric(meas, errors="coerce").to_numpy(dtype=float)
        if meas is not None
        else np.full(n, np.nan)
    )

    for i in range(n):
        if not sim_valid[i]:
            continue
        row = thermal_df.iloc[i]
        mode = ha_replay_mode(row, room_id)
        q[i] = measured_thermal_kw(
            mode, row, room_id, room_cfg, float(t_out[i]), params, rooms, dt_h=dt,
        )

    if smooth_q_hours > 1:
        op_col = f"{room_id}_operating"
        operating = (
            thermal_df[op_col].fillna(0).astype(bool).to_numpy()
            if op_col in thermal_df.columns
            else np.zeros(n, dtype=bool)
        )
        win = max(1, int(smooth_q_hours))
        q_smooth = q.copy()
        for i in range(n):
            if not operating[i]:
                continue
            i0 = max(0, i - win + 1)
            q_smooth[i] = float(np.mean(q[i0 : i + 1]))
        q = q_smooth

    return q, t_out, pv, sim_valid, eval_mask, meas_arr


def simulate_open_loop(
    thermal_df: pd.DataFrame,
    room_id: str,
    params: RoomParams,
    room_cfg: Dict,
    rooms: Dict,
    *,
    smooth_q_hours: int = 0,
) -> np.ndarray:
    """
    Open-loop integratie: heranker alleen bij gaten in sim/meet-data.

    Dit is de primaire validatie — fouten stapelen zich op i.p.v. elk uur reset.
    """
    dt = time_step_hours()
    n = len(thermal_df)
    temps = np.full(n, np.nan)
    q, t_out, pv, sim_valid, eval_mask, meas_arr = precompute_replay_inputs(
        thermal_df, room_id, params, room_cfg, rooms, smooth_q_hours=smooth_q_hours,
    )
    t = initial_measured_temp(thermal_df, room_id)
    after_gap = True

    for i in range(n):
        if not sim_valid[i]:
            after_gap = True
            continue
        if not np.isfinite(meas_arr[i]):
            after_gap = True
            continue
        if after_gap:
            t = float(meas_arr[i])
            after_gap = False
        t = thermal_step_with_solar(
            t, float(t_out[i]), q[i], params, dt, pv_kwh=float(pv[i]), bounded=True,
        )
        if eval_mask[i]:
            temps[i] = t
    return temps


def simulate_one_step_ahead(
    thermal_df: pd.DataFrame,
    room_id: str,
    params: RoomParams,
    room_cfg: Dict,
    rooms: Dict,
    *,
    smooth_q_hours: int = 0,
) -> np.ndarray:
    """Diagnostisch: voorspelt T(i) vanuit gemeten T(i-1) — maskeert drift."""
    dt = time_step_hours()
    n = len(thermal_df)
    temps = np.full(n, np.nan)
    q, t_out, pv, sim_valid, eval_mask, meas_arr = precompute_replay_inputs(
        thermal_df, room_id, params, room_cfg, rooms, smooth_q_hours=smooth_q_hours,
    )
    t_init = initial_measured_temp(thermal_df, room_id)

    for i in range(n):
        if not sim_valid[i] or not eval_mask[i] or not np.isfinite(meas_arr[i]):
            continue
        if i > 0 and np.isfinite(meas_arr[i - 1]):
            t0 = float(meas_arr[i - 1])
        else:
            t0 = float(meas_arr[i]) if np.isfinite(meas_arr[i]) else t_init
        temps[i] = thermal_step_with_solar(
            t0, float(t_out[i]), q[i], params, dt, pv_kwh=float(pv[i]), bounded=True,
        )
    return temps


def rolling_forecast_at_horizon(
    q: np.ndarray,
    t_out: np.ndarray,
    pv: np.ndarray,
    meas_arr: np.ndarray,
    sim_valid: np.ndarray,
    eval_mask: np.ndarray,
    params: RoomParams,
    *,
    horizon: int,
    anchor_stride: int = 1,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """
    Per anker-uur t: voorspel T(t+h) open-loop vanuit gemeten T(t).

    Gebruikt bekende toekomstige T_out, Q en PV (perfecte input-oracle voor fysica-test).

    Returns (errors, persistence_errors, anchor_indices) — alleen finite entries.
    """
    dt = time_step_hours()
    n = len(q)
    h = max(1, int(horizon))
    errors = []
    pers_errors = []
    anchors = []

    for i in range(0, n - h, max(1, anchor_stride)):
        if not eval_mask[i] or not sim_valid[i] or not np.isfinite(meas_arr[i]):
            continue
        target_i = i + h
        if not eval_mask[target_i] or not np.isfinite(meas_arr[target_i]):
            continue
        path_ok = True
        for j in range(i + 1, target_i + 1):
            if not sim_valid[j]:
                path_ok = False
                break
        if not path_ok:
            continue

        t = float(meas_arr[i])
        for j in range(i + 1, target_i + 1):
            t = thermal_step_with_solar(
                t, float(t_out[j]), q[j], params, dt, pv_kwh=float(pv[j]), bounded=True,
            )
        pred = t
        actual = float(meas_arr[target_i])
        errors.append(pred - actual)
        pers_errors.append(float(meas_arr[i]) - actual)
        anchors.append(i)

    return (
        np.array(errors, dtype=float),
        np.array(pers_errors, dtype=float),
        np.array(anchors, dtype=int),
    )


def forecast_horizon_stats(
    errors: np.ndarray,
    persistence_errors: np.ndarray,
) -> Dict[str, float]:
    if len(errors) == 0:
        return {"n": 0, "rmse": float("nan"), "mae": float("nan"), "bias": float("nan")}
    pers_rmse = float(np.sqrt(np.mean(persistence_errors ** 2))) if len(persistence_errors) else float("nan")
    rmse = float(np.sqrt(np.mean(errors ** 2)))
    skill = rmse / pers_rmse if pers_rmse > 1e-9 else float("nan")
    return {
        "n": int(len(errors)),
        "rmse": rmse,
        "mae": float(np.mean(np.abs(errors))),
        "bias": float(np.mean(errors)),
        "max_err": float(np.max(np.abs(errors))),
        "p95_err": float(np.percentile(np.abs(errors), 95)),
        "persistence_rmse": pers_rmse,
        "skill_vs_persistence": skill,
        "spike_frac_2c": float(np.mean(np.abs(errors) > 2.0)),
        "spike_frac_4c": float(np.mean(np.abs(errors) > 4.0)),
    }


def lag_correlation_hours(
    sim: np.ndarray,
    meas: np.ndarray,
    *,
    max_lag: int = 6,
) -> Dict[str, float]:
    """Detecteer 1-uur achterstand: max correlatie van Δsim vs Δmeas bij lag L."""
    dsim = np.diff(sim)
    dmeas = np.diff(meas)
    mask = np.isfinite(dsim) & np.isfinite(dmeas)
    if mask.sum() < 24:
        return {"best_lag_h": float("nan"), "best_corr": float("nan")}
    dsim = dsim[mask]
    dmeas = dmeas[mask]
    best_lag = 0
    best_corr = -2.0
    for lag in range(-max_lag, max_lag + 1):
        if lag >= 0:
            a = dsim[lag:]
            b = dmeas[: len(a)]
        else:
            b = dmeas[-lag:]
            a = dsim[: len(b)]
        if len(a) < 24:
            continue
        corr = float(np.corrcoef(a, b)[0, 1])
        if np.isfinite(corr) and corr > best_corr:
            best_corr = corr
            best_lag = lag
    return {"best_lag_h": float(best_lag), "best_corr": best_corr}


def room_forecast_metrics(
    thermal_df: pd.DataFrame,
    room_id: str,
    params: RoomParams,
    room_cfg: Dict,
    rooms: Dict,
    *,
    horizons: Sequence[int] = (1, 3, 6, 12, 24),
    anchor_stride: int = 3,
    smooth_q_hours: int = 0,
) -> Dict:
    q, t_out, pv, sim_valid, eval_mask, meas_arr = precompute_replay_inputs(
        thermal_df, room_id, params, room_cfg, rooms, smooth_q_hours=smooth_q_hours,
    )
    closed = closed_window_mask(thermal_df, room_id, room_cfg).to_numpy()
    eval_closed = eval_mask & closed
    open_loop = simulate_open_loop(
        thermal_df, room_id, params, room_cfg, rooms, smooth_q_hours=smooth_q_hours,
    )
    one_step = simulate_one_step_ahead(
        thermal_df, room_id, params, room_cfg, rooms, smooth_q_hours=smooth_q_hours,
    )

    mask = eval_closed & np.isfinite(open_loop) & np.isfinite(meas_arr)
    ol_err = open_loop[mask] - meas_arr[mask]
    os_mask = eval_closed & np.isfinite(one_step) & np.isfinite(meas_arr)
    os_err = one_step[os_mask] - meas_arr[os_mask]

    horizon_stats = {}
    for h in horizons:
        err, pers, _ = rolling_forecast_at_horizon(
            q, t_out, pv, meas_arr, sim_valid, eval_closed, params,
            horizon=h, anchor_stride=anchor_stride,
        )
        horizon_stats[str(h)] = forecast_horizon_stats(err, pers)

    lag = lag_correlation_hours(one_step[os_mask], meas_arr[os_mask])

    return {
        "open_loop": forecast_horizon_stats(ol_err, np.zeros_like(ol_err)),
        "one_step": forecast_horizon_stats(os_err, np.zeros_like(os_err)),
        "horizons": horizon_stats,
        "lag": lag,
        "open_loop_rmse": float(np.sqrt(np.mean(ol_err ** 2))) if len(ol_err) else float("nan"),
        "one_step_rmse": float(np.sqrt(np.mean(os_err ** 2))) if len(os_err) else float("nan"),
    }
