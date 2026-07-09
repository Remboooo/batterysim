"""Kalibratie van 1R1C-parameters per ruimte."""

from __future__ import annotations

from contextlib import nullcontext
from typing import Dict, Optional, Tuple

import numpy as np
import pandas as pd
from scipy.optimize import minimize

from settings import THERMAL_CALIBRATION_DAYS, time_step_hours
from thermal.artifacts import config_hash, save_model
from thermal.controller import simulate_room_replay
from thermal.model import RoomParams
from thermal.presence import train_and_save_presence
from thermal.progress import CalibrateEvalProgress, CalibrateOverallProgress
from thermal.rooms import DEFAULT_OUTDOOR_SYSTEMS, get_thermal_rooms


def _default_params(room_cfg: Dict) -> RoomParams:
    return RoomParams(
        c_kwh_per_k=0.3,
        ua_kw_per_k=0.05,
        nominal_kw=float(room_cfg.get("nominal_kw", 2.0)),
        cop_nom_cool=float(room_cfg.get("cop_nom_cool", 4.0)),
        cop_nom_heat=float(room_cfg.get("cop_nom_heat", 4.0)),
    )


def _rmse(sim: np.ndarray, meas: np.ndarray) -> float:
    mask = np.isfinite(sim) & np.isfinite(meas)
    if not mask.any():
        return 1e6
    return float(np.sqrt(np.mean((sim[mask] - meas[mask]) ** 2)))


def _valid_calibration_df(thermal_df: pd.DataFrame) -> pd.DataFrame:
    if "outdoor_temp" not in thermal_df.columns:
        return thermal_df
    valid = thermal_df["outdoor_temp"].notna()
    return thermal_df.loc[valid] if valid.any() else thermal_df


def _simulate_with_params(
    thermal_df: pd.DataFrame,
    room_id: str,
    room_cfg: Dict,
    params: RoomParams,
    rooms: Dict,
) -> np.ndarray:
    t_sim, _ = simulate_room_replay(
        thermal_df, room_id, params, room_cfg, rooms=rooms,
    )
    return t_sim.to_numpy()


def calibrate_room(
    thermal_df: pd.DataFrame,
    room_id: str,
    room_cfg: Dict,
    *,
    rooms: Dict,
    show_progress: bool = True,
) -> Tuple[RoomParams, Dict]:
    """Fit C en UA op gemeten temperatuur met HA-gedreven HVAC-inputs."""
    label = room_cfg.get("label", room_id)
    cal_df = _valid_calibration_df(thermal_df)
    meas = cal_df.get(f"{room_id}_temp")
    if meas is None or meas.notna().sum() < 24:
        p = _default_params(room_cfg)
        return p, {"rmse": None, "note": "insufficient data"}

    t_init = float(meas.dropna().iloc[0])
    base = _default_params(room_cfg)
    eval_ctx = CalibrateEvalProgress(label) if show_progress else nullcontext()

    with eval_ctx as eval_prog:
        def objective(x):
            c, ua = x
            if c < 0.05 or c > 80.0 or ua < 0.005 or ua > 5.0:
                if eval_prog is not None:
                    eval_prog.tick()
                return 1e6
            p = RoomParams(
                c_kwh_per_k=c,
                ua_kw_per_k=ua,
                nominal_kw=base.nominal_kw,
                cop_nom_cool=base.cop_nom_cool,
                cop_nom_heat=base.cop_nom_heat,
            )
            sim = _simulate_with_params(cal_df, room_id, room_cfg, p, rooms)
            rmse = _rmse(sim, meas.to_numpy())
            if eval_prog is not None:
                eval_prog.tick(rmse)
            return rmse

        x0 = [base.c_kwh_per_k, base.ua_kw_per_k]
        res = minimize(objective, x0, method="Nelder-Mead", options={"maxiter": 250})

    c_opt, ua_opt = res.x
    params = RoomParams(
        c_kwh_per_k=float(np.clip(c_opt, 0.05, 80.0)),
        ua_kw_per_k=float(np.clip(ua_opt, 0.005, 5.0)),
        nominal_kw=base.nominal_kw,
        cop_nom_cool=base.cop_nom_cool,
        cop_nom_heat=base.cop_nom_heat,
    )
    sim = _simulate_with_params(cal_df, room_id, room_cfg, params, rooms)
    rmse = _rmse(sim, meas.to_numpy())
    return params, {"rmse": rmse, "success": bool(res.success), "n_eval": int(res.nfev)}


def calibrate_all(
    thermal_df: pd.DataFrame,
    *,
    rooms: Optional[Dict] = None,
    outdoor_systems: Optional[Dict] = None,
    calibration_days: int = THERMAL_CALIBRATION_DAYS,
) -> Dict:
    """Kalibreer alle ruimtes en sla artifact op."""
    rooms = get_thermal_rooms(rooms)
    outdoor_systems = outdoor_systems or DEFAULT_OUTDOOR_SYSTEMS
    cfg_hash = config_hash(rooms, outdoor_systems)

    room_results = {}
    metrics = {"rooms": {}}
    with CalibrateOverallProgress(len(rooms) + 1) as overall:
        for room_id, room_cfg in rooms.items():
            label = room_cfg.get("label", room_id)
            overall.set_label(label)
            params, m = calibrate_room(thermal_df, room_id, room_cfg, rooms=rooms)
            room_results[room_id] = {
                "c_kwh_per_k": params.c_kwh_per_k,
                "ua_kw_per_k": params.ua_kw_per_k,
                "cop_factor_cool": params.cop_factor_cool,
                "cop_factor_heat": params.cop_factor_heat,
                "nominal_kw": params.nominal_kw,
                "cop_nom_cool": params.cop_nom_cool,
                "cop_nom_heat": params.cop_nom_heat,
                "label": label,
                "outdoor_system": room_cfg.get("outdoor_system"),
                "precondition_margin_c": room_cfg.get("precondition_margin_c", 0.5),
                "off_hysteresis_c": room_cfg.get("off_hysteresis_c", 1.0),
            }
            metrics["rooms"][room_id] = m
            overall.advance()

        cal_df = _valid_calibration_df(thermal_df)
        for sys_id in outdoor_systems:
            col = f"hvac_kwh_{sys_id}"
            if col in cal_df.columns:
                metrics[f"hvac_kwh_{sys_id}"] = float(cal_df[col].sum())

        overall.set_label("presence-profiel")
        presence = train_and_save_presence(thermal_df, rooms)
        overall.advance()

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
