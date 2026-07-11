"""Kalibratie van 1R1C-parameters per ruimte (multi-horizon forecast loss)."""

from __future__ import annotations

from contextlib import nullcontext
from typing import Dict, Optional, Tuple

import numpy as np
import pandas as pd
from scipy.optimize import minimize

from settings import (
    THERMAL_CALIBRATION_DAYS,
    THERMAL_FORECAST_ANCHOR_STRIDE,
    THERMAL_Q_SMOOTH_HOURS,
    time_step_hours,
)
from thermal.artifacts import config_hash, save_model
from thermal.data_quality import mask_stats as dq_mask_stats, overlap_valid_bounds, room_step_mask
from thermal.columns import hvac_energy_kwh
from thermal.forecast_sim import (
    precompute_replay_inputs,
    rolling_forecast_at_horizon,
    simulate_open_loop,
)
from thermal.model import RoomParams
from thermal.rooms_registry import get_outdoor_systems, get_thermal_rooms
from thermal.presence import train_and_save_presence
from thermal.progress import CalibrateEvalProgress, CalibrateOverallProgress
from thermal.sim_state import initial_measured_temp
from thermal.ventilation import closed_window_mask, mask_stats, ventilation_mask


def _default_params(room_cfg: Dict) -> RoomParams:
    return RoomParams(
        c_kwh_per_k=0.3,
        ua_kw_per_k=0.05,
        nominal_kw=float(room_cfg.get("nominal_kw", 2.0)),
        cop_nom_cool=float(room_cfg.get("cop_nom_cool", 4.0)),
        cop_nom_heat=float(room_cfg.get("cop_nom_heat", 4.0)),
    )


def _weighted_rmse(sim: np.ndarray, meas: np.ndarray, weights: np.ndarray) -> float:
    mask = np.isfinite(sim) & np.isfinite(meas) & (weights > 0)
    if not mask.any():
        return 1e6
    diff = sim[mask] - meas[mask]
    w = weights[mask]
    return float(np.sqrt(np.sum(w * diff ** 2) / np.sum(w)))


def _plain_rmse(errors: np.ndarray) -> float:
    if len(errors) == 0:
        return 1e6
    return float(np.sqrt(np.mean(errors ** 2)))


def _calibration_weights(
    cal_df: pd.DataFrame,
    room_id: str,
    room_cfg: Dict,
) -> np.ndarray:
    n = len(cal_df)
    op_col = f"{room_id}_operating"
    operating = (
        cal_df[op_col].fillna(0).astype(float).to_numpy()
        if op_col in cal_df.columns
        else np.zeros(n)
    )
    from thermal.controller import gates_open

    gates = np.array([gates_open(cal_df.iloc[i], room_id) for i in range(n)], dtype=float)
    weights = 1.0 + 5.0 * operating + 2.0 * gates
    closed = closed_window_mask(cal_df, room_id, room_cfg).to_numpy()
    weights = weights * closed.astype(float)
    valid = room_step_mask(cal_df, room_id).to_numpy()
    return weights * valid.astype(float)


def _valid_calibration_df(thermal_df: pd.DataFrame) -> pd.DataFrame:
    if "outdoor_temp" not in thermal_df.columns:
        return thermal_df
    valid = thermal_df["outdoor_temp"].notna()
    return thermal_df.loc[valid] if valid.any() else thermal_df


def _forecast_loss(
    cal_df: pd.DataFrame,
    room_id: str,
    room_cfg: Dict,
    params: RoomParams,
    rooms: Dict,
    weights: np.ndarray,
    meas: pd.Series,
    *,
    smooth_q_hours: int,
    anchor_stride: int,
) -> Tuple[float, Dict[str, float]]:
    """
    Gecombineerde loss: open-loop + rolling h=6 (+ lichte h=1 term).

    Leidend voor bruikbaarheid: 6-uur voorspelling met bekende toekomstige inputs.
    """
    q, t_out, pv, sim_valid, eval_mask, meas_arr = precompute_replay_inputs(
        cal_df, room_id, params, room_cfg, rooms, smooth_q_hours=smooth_q_hours,
    )
    eval_closed = eval_mask & closed_window_mask(cal_df, room_id, room_cfg).to_numpy()
    open_loop = simulate_open_loop(
        cal_df, room_id, params, room_cfg, rooms, smooth_q_hours=smooth_q_hours,
    )
    ol_rmse = _weighted_rmse(open_loop, meas.to_numpy(), weights)

    err6, pers6, _ = rolling_forecast_at_horizon(
        q, t_out, pv, meas_arr, sim_valid, eval_closed, params,
        horizon=6, anchor_stride=anchor_stride,
    )
    h6_rmse = _plain_rmse(err6)
    pers6_rmse = _plain_rmse(pers6)
    skill6 = h6_rmse / max(pers6_rmse, 0.05)

    err1, _, _ = rolling_forecast_at_horizon(
        q, t_out, pv, meas_arr, sim_valid, eval_closed, params,
        horizon=1, anchor_stride=max(1, anchor_stride // 2),
    )
    h1_rmse = _plain_rmse(err1)

    skill_penalty = max(0.0, skill6 - 0.85) * 8.0
    loss = 1.0 * h6_rmse + 1.2 * ol_rmse + 0.1 * h1_rmse + skill_penalty
    return loss, {
        "h1_rmse": h1_rmse,
        "h6_rmse": h6_rmse,
        "h6_skill": skill6,
        "open_loop_rmse": ol_rmse,
    }


def calibrate_room(
    thermal_df: pd.DataFrame,
    room_id: str,
    room_cfg: Dict,
    *,
    show_progress: bool = True,
    smooth_q_hours: int = THERMAL_Q_SMOOTH_HOURS,
    anchor_stride: int = THERMAL_FORECAST_ANCHOR_STRIDE,
) -> Tuple[RoomParams, Dict]:
    """Fit C, UA, Q_int en Q_solar op multi-horizon forecast + open-loop."""
    label = room_cfg.get("label", room_id)
    cal_df = _valid_calibration_df(thermal_df)
    bounds = overlap_valid_bounds(cal_df, [room_id])
    if bounds[0] is not None and bounds[1] is not None:
        cal_df = cal_df.loc[bounds[0] : bounds[1]]
    valid_stats = dq_mask_stats(room_step_mask(cal_df, room_id))
    meas = cal_df.get(f"{room_id}_temp")
    if meas is None or valid_stats["n"] < 48:
        p = _default_params(room_cfg)
        return p, {"rmse": None, "note": "insufficient data", "valid_steps": valid_stats}

    base = _default_params(room_cfg)
    closed_stats = mask_stats(closed_window_mask(cal_df, room_id, room_cfg))
    vent_stats = mask_stats(ventilation_mask(cal_df, room_id, room_cfg))
    if closed_stats["n"] < 48:
        p = _default_params(room_cfg)
        return p, {
            "rmse": None,
            "note": "insufficient closed-window hours",
            "closed_window_n": closed_stats["n"],
            "ventilation_frac": vent_stats["frac"],
        }

    weights = _calibration_weights(cal_df, room_id, room_cfg)
    eval_ctx = CalibrateEvalProgress(label) if show_progress else nullcontext()
    rooms = get_thermal_rooms()

    with eval_ctx as eval_prog:
        def objective(x):
            c, ua, q_int, q_sol, cop_fc = x
            # C < 1 kWh/K geeft onrealistische open-loop divergentie (negatieve kamertemp).
            if c < 1.0 or c > 80.0 or ua < 0.012 or ua > 5.0 or q_int < 0.0 or q_int > 0.8:
                if eval_prog is not None:
                    eval_prog.tick()
                return 1e6
            if q_sol < 0.0 or q_sol > 5.0 or cop_fc < 0.5 or cop_fc > 1.5:
                if eval_prog is not None:
                    eval_prog.tick()
                return 1e6
            p = RoomParams(
                c_kwh_per_k=c,
                ua_kw_per_k=ua,
                q_internal_kw=q_int,
                q_solar_kw_per_kwh_pv=q_sol,
                cop_factor_cool=float(cop_fc),
                nominal_kw=base.nominal_kw,
                cop_nom_cool=base.cop_nom_cool,
                cop_nom_heat=base.cop_nom_heat,
            )
            loss, parts = _forecast_loss(
                cal_df, room_id, room_cfg, p, rooms, weights, meas,
                smooth_q_hours=smooth_q_hours, anchor_stride=anchor_stride,
            )
            if eval_prog is not None:
                eval_prog.tick(parts.get("h6_rmse", loss))
            return loss

        x0 = [
            max(base.c_kwh_per_k, 2.0),
            max(base.ua_kw_per_k, 0.04),
            0.05,
            float(room_cfg.get("q_solar_hint", 0.0)),
            1.0,
        ]
        res = minimize(objective, x0, method="Nelder-Mead", options={"maxiter": 100, "xatol": 0.01, "fatol": 0.001})

    c_opt, ua_opt, q_opt, qs_opt, cop_fc_opt = res.x
    params = RoomParams(
        c_kwh_per_k=float(np.clip(c_opt, 1.0, 80.0)),
        ua_kw_per_k=float(np.clip(ua_opt, 0.012, 5.0)),
        q_internal_kw=float(np.clip(q_opt, 0.0, 0.8)),
        q_solar_kw_per_kwh_pv=float(np.clip(qs_opt, 0.0, 5.0)),
        cop_factor_cool=float(np.clip(cop_fc_opt, 0.5, 1.5)),
        nominal_kw=base.nominal_kw,
        cop_nom_cool=base.cop_nom_cool,
        cop_nom_heat=base.cop_nom_heat,
    )
    _, parts = _forecast_loss(
        cal_df, room_id, room_cfg, params, rooms, weights, meas,
        smooth_q_hours=smooth_q_hours, anchor_stride=anchor_stride,
    )
    return params, {
        "rmse": parts.get("open_loop_rmse"),
        "h6_rmse": parts.get("h6_rmse"),
        "h1_rmse": parts.get("h1_rmse"),
        "success": bool(res.success),
        "n_eval": int(res.nfev),
        "valid_steps": valid_stats,
        "closed_window_n": closed_stats["n"],
        "closed_window_frac": closed_stats["frac"],
        "ventilation_frac": vent_stats["frac"],
    }


def _calibrate_one_room(args: tuple) -> tuple:
    """Pickleable wrapper voor parallelle kalibratie."""
    thermal_df, room_id, room_cfg = args
    from thermal.calibrate import calibrate_room
    params, m = calibrate_room(thermal_df, room_id, room_cfg, show_progress=False)
    return room_id, params, m


def calibrate_all(
    thermal_df: pd.DataFrame,
    *,
    rooms: Optional[Dict] = None,
    outdoor_systems: Optional[Dict] = None,
    calibration_days: int = THERMAL_CALIBRATION_DAYS,
    parallel: bool = True,
) -> Dict:
    """Kalibreer alle ruimtes en sla artifact op.

    ``parallel=True`` gebruikt ProcessPoolExecutor voor gelijktijdige
    kalibratie van meerdere ruimtes (≈5× sneller op 8 cores).
    """
    from concurrent.futures import ProcessPoolExecutor, as_completed
    import os

    rooms = get_thermal_rooms(rooms)
    outdoor_systems = outdoor_systems or get_outdoor_systems()
    cfg_hash = config_hash(rooms, outdoor_systems)

    room_results = {}
    metrics = {"rooms": {}}

    # Determine number of workers: one per room, capped at CPU count
    n_workers = min(len(rooms), os.cpu_count() or 4)

    if parallel and len(rooms) > 1 and n_workers > 1:
        print(f"Parallelle kalibratie: {len(rooms)} ruimtes op {n_workers} workers")
        work_items = [(thermal_df, rid, cfg) for rid, cfg in rooms.items()]
        with CalibrateOverallProgress(len(rooms) + 1) as overall:
            with ProcessPoolExecutor(max_workers=n_workers) as pool:
                futures = {
                    pool.submit(_calibrate_one_room, item): item[1]
                    for item in work_items
                }
                for future in as_completed(futures):
                    rid = futures[future]
                    try:
                        room_id, params, m = future.result()
                    except Exception as e:
                        print(f"  FOUT bij {rid}: {e}")
                        params = _default_params(rooms[rid])
                        m = {"rmse": None, "note": str(e)}
                        room_id = rid
                    room_results[room_id] = {
                        "c_kwh_per_k": params.c_kwh_per_k,
                        "ua_kw_per_k": params.ua_kw_per_k,
                        "q_internal_kw": params.q_internal_kw,
                        "q_solar_kw_per_kwh_pv": params.q_solar_kw_per_kwh_pv,
                        "cop_factor_cool": params.cop_factor_cool,
                        "cop_factor_heat": params.cop_factor_heat,
                        "nominal_kw": params.nominal_kw,
                        "cop_nom_cool": params.cop_nom_cool,
                        "cop_nom_heat": params.cop_nom_heat,
                        "label": rooms[room_id].get("label", room_id),
                        "outdoor_system": rooms[room_id].get("outdoor_system"),
                        "precondition_margin_c": rooms[room_id].get("precondition_margin_c", 0.5),
                        "off_hysteresis_c": rooms[room_id].get("off_hysteresis_c", 0.5),
                    }
                    metrics["rooms"][room_id] = m
                    overall.set_label(rooms[room_id].get("label", room_id))
                    overall.advance()
                    if m.get("rmse") is not None:
                        print(f"  {rooms[room_id].get('label', room_id)}: RMSE {m['rmse']:.2f}°C · h6 {m.get('h6_rmse', '?'):}°C")
    else:
        with CalibrateOverallProgress(len(rooms) + 1) as overall:
            for room_id, room_cfg in rooms.items():
                label = room_cfg.get("label", room_id)
                overall.set_label(label)
                params, m = calibrate_room(thermal_df, room_id, room_cfg)
                room_results[room_id] = {
                    "c_kwh_per_k": params.c_kwh_per_k,
                    "ua_kw_per_k": params.ua_kw_per_k,
                    "q_internal_kw": params.q_internal_kw,
                    "q_solar_kw_per_kwh_pv": params.q_solar_kw_per_kwh_pv,
                    "cop_factor_cool": params.cop_factor_cool,
                    "cop_factor_heat": params.cop_factor_heat,
                    "nominal_kw": params.nominal_kw,
                    "cop_nom_cool": params.cop_nom_cool,
                    "cop_nom_heat": params.cop_nom_heat,
                    "label": label,
                    "outdoor_system": room_cfg.get("outdoor_system"),
                    "precondition_margin_c": room_cfg.get("precondition_margin_c", 0.5),
                    "off_hysteresis_c": room_cfg.get("off_hysteresis_c", 0.5),
                }
                metrics["rooms"][room_id] = m
                overall.advance()

    cal_df = _valid_calibration_df(thermal_df)
    for sys_id in outdoor_systems:
        col = hvac_energy_kwh(sys_id)
        if col in cal_df.columns:
            metrics[col] = float(cal_df[col].sum())

    # Presence profile (serial, fast)
    presence = train_and_save_presence(thermal_df, rooms)

    artifact = {
        "config_hash": cfg_hash,
        "calibration_days": calibration_days,
        "rooms": room_results,
        "outdoor_systems": outdoor_systems,
        "metrics": metrics,
        "presence_meta": presence.get("meta"),
    }
    save_model(artifact)
    return artifact
