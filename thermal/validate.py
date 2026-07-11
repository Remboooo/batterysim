"""Validatiemetrieken voor thermal model."""

from __future__ import annotations

from typing import Dict, Optional

import numpy as np
import pandas as pd

from settings import THERMAL_FORECAST_ANCHOR_STRIDE, THERMAL_Q_SMOOTH_HOURS
from thermal.controller import gates_open, simulate_room_replay
from thermal.forecast_metrics import score_forecast_validation
from thermal.forecast_sim import room_forecast_metrics
from thermal.frame_enrich import attach_pv_to_thermal
from thermal.model import params_from_artifact
from thermal.columns import hvac_power_kw
from thermal.profile import measured_hvac_kwh, physics_hvac_modes, simulate_hvac_kwh
from thermal.data_quality import build_coverage_report, global_step_mask, mask_stats as dq_mask_stats
from thermal.rooms_registry import get_thermal_rooms
from thermal.sim_state import overlap_period_bounds, room_eval_mask, room_temp_coverage
from thermal.ventilation import closed_window_mask, mask_stats, ventilation_mask


def _metrics_pair(
    sim: np.ndarray,
    meas: np.ndarray,
    *,
    eval_mask: Optional[np.ndarray] = None,
) -> Dict:
    mask = np.isfinite(sim) & np.isfinite(meas)
    if eval_mask is not None:
        mask = mask & eval_mask
    if not mask.any():
        return {"rmse": None, "mae": None, "bias": None, "max_err": None, "n": 0}
    diff = sim[mask] - meas[mask]
    return {
        "rmse": float(np.sqrt(np.mean(diff ** 2))),
        "mae": float(np.mean(np.abs(diff))),
        "bias": float(np.mean(diff)),
        "max_err": float(np.max(np.abs(diff))),
        "n": int(mask.sum()),
    }


def _error_pct(sim_kwh: float, meas_kwh: float) -> Optional[float]:
    if meas_kwh <= 0:
        return None
    return 100.0 * (sim_kwh - meas_kwh) / meas_kwh


def _valid_mask(thermal_df: pd.DataFrame) -> pd.Series:
    """Uren met bruikbare buitentemp (vereist voor elke ruimte)."""
    return global_step_mask(thermal_df)


def _room_diagnostics(
    thermal_df: pd.DataFrame,
    room_id: str,
    mode_sim: pd.Series,
) -> Dict:
    n = len(thermal_df)
    if n == 0:
        return {}
    gates = np.array([gates_open(thermal_df.iloc[i], room_id) for i in range(n)])
    sim_on = mode_sim.to_numpy() != "off"
    op_col = f"{room_id}_operating"
    if op_col in thermal_df.columns:
        operating = thermal_df[op_col].fillna(0).astype(bool).to_numpy()
    else:
        operating = np.zeros(n, dtype=bool)
    return {
        "gates_open_frac": float(gates.mean()),
        "sim_on_frac": float(sim_on.mean()),
        "operating_frac": float(operating.mean()),
        "sim_on_given_gates": float(sim_on[gates].mean()) if gates.any() else None,
    }


def _verdict(
    room_stats: Dict[str, Dict],
    physics_err: Optional[float],
    forecast_score: Optional[Dict] = None,
    *,
    primary_room: str = "woonkamer",
) -> Dict:
    finite_rmse = [st.get("rmse") for st in room_stats.values() if st.get("rmse") is not None]
    avg_rmse = sum(finite_rmse) / len(finite_rmse) if finite_rmse else None
    median_rmse = float(np.median(finite_rmse)) if finite_rmse else None
    primary_rmse = room_stats.get(primary_room, {}).get("rmse")
    physics_ok = physics_err is not None and abs(physics_err) < 25

    h6_primary = None
    if forecast_score and forecast_score.get("rooms"):
        for rs in forecast_score["rooms"]:
            if rs.get("room_id") == primary_room:
                h6_primary = (rs.get("horizon_rmse") or {}).get(6)
                break

    forecast_ok = forecast_score.get("ok") if forecast_score else None
    primary_ol_ok = primary_rmse is not None and primary_rmse <= 2.5
    h6_ok = h6_primary is not None and h6_primary <= 1.5

    if forecast_ok and physics_ok:
        level = "good"
        text = "Open-loop + 6u-voorspelling redelijk — geschikt voor scenario-vergelijking"
    elif forecast_ok is False:
        level = "bad"
        text = "Forecast-metrics falen — model voorspelt onvoldoende vooruit (zie h=6 / open-loop)"
    elif primary_ol_ok and h6_ok and physics_ok:
        level = "good"
        text = "Redelijk — geschikt als basis voor scenario-vergelijking"
    elif median_rmse is not None and median_rmse > 4.0:
        level = "bad"
        text = "Temperatuur twijfelachtig — herkalibreren of entity-mapping checken"
    else:
        level = "warn"
        text = "Gemengd — check forecast-metrics per ruimte"
    return {
        "level": level,
        "text": text,
        "avg_rmse_c": avg_rmse,
        "median_rmse_c": median_rmse,
        "primary_rmse_c": primary_rmse,
        "primary_h6_rmse_c": h6_primary,
        "physics_hvac_error_pct": physics_err,
        "forecast_ok": forecast_ok,
    }


def validate_thermal(
    thermal_df: pd.DataFrame,
    artifact: Dict,
    *,
    prepared: Optional[pd.DataFrame] = None,
) -> Dict:
    """Bereken validatiestatistieken (open-loop replay + multi-horizon forecast)."""
    rooms = get_thermal_rooms()
    room_labels = {rid: cfg.get("label", rid) for rid, cfg in rooms.items()}
    eval_df = attach_pv_to_thermal(thermal_df, prepared)
    eval_prep = prepared
    global_valid = global_step_mask(thermal_df)

    room_stats: Dict[str, Dict] = {}
    forecast_by_room: Dict[str, Dict] = {}
    sim_temps: Dict[str, pd.Series] = {}
    diagnostics: Dict[str, Dict] = {}
    hvac_modes = physics_hvac_modes(eval_df, artifact, prepared=eval_prep)

    for room_id in rooms:
        params = params_from_artifact(room_id, artifact)
        room_cfg = rooms[room_id]
        t_sim, mode_sim = simulate_room_replay(
            eval_df, room_id, params, room_cfg, rooms=rooms,
            smooth_q_hours=THERMAL_Q_SMOOTH_HOURS,
        )
        sim_temps[room_id] = t_sim
        forecast_by_room[room_id] = room_forecast_metrics(
            eval_df, room_id, params, room_cfg, rooms,
            anchor_stride=THERMAL_FORECAST_ANCHOR_STRIDE,
            smooth_q_hours=THERMAL_Q_SMOOTH_HOURS,
        )
        meas = eval_df.get(f"{room_id}_temp")
        closed = closed_window_mask(eval_df, room_id, room_cfg)
        vent = ventilation_mask(eval_df, room_id, room_cfg)
        if meas is not None:
            eval_mask = room_eval_mask(eval_df, room_id).to_numpy()
            stats = _metrics_pair(
                t_sim.to_numpy(), meas.to_numpy(),
                eval_mask=eval_mask & closed.to_numpy(),
            )
            valid_steps = dq_mask_stats(room_eval_mask(eval_df, room_id))
            stats["n_total"] = int(valid_steps["n"])
            stats["ignored_steps"] = int(valid_steps["ignored"])
            stats["valid_step_frac"] = valid_steps["frac"]
            stats["closed_window_frac"] = mask_stats(closed)["frac"]
            stats["ventilation_frac"] = mask_stats(vent)["frac"]
            fc = forecast_by_room[room_id]
            stats["one_step_rmse"] = fc.get("one_step_rmse")
            stats["h6_rmse"] = (fc.get("horizons") or {}).get("6", {}).get("rmse")
            stats["h6_skill"] = (fc.get("horizons") or {}).get("6", {}).get("skill_vs_persistence")
            stats["forecast_lag_h"] = (fc.get("lag") or {}).get("best_lag_h")
            room_stats[room_id] = stats
        else:
            room_stats[room_id] = {"rmse": None}
        diag = _room_diagnostics(eval_df, room_id, hvac_modes[room_id])
        vf = room_cfg.get("ventilation_filter") or {}
        if vf.get("enabled"):
            diag["ventilation_excluded_frac"] = mask_stats(vent)["frac"]
            diag["closed_window_eval_frac"] = mask_stats(closed)["frac"]
        diagnostics[room_id] = diag

    outdoor_on_frac = None
    power_cols = [hvac_power_kw("achter"), hvac_power_kw("voor")]
    if any(c in eval_df.columns for c in power_cols):
        pachter = eval_df.get(hvac_power_kw("achter"), pd.Series(0, index=eval_df.index)).fillna(0)
        pvoor = eval_df.get(hvac_power_kw("voor"), pd.Series(0, index=eval_df.index)).fillna(0)
        outdoor_on_frac = float(((pachter + pvoor) > 0.05).mean())

    hvac_meas = measured_hvac_kwh(eval_df, artifact.get("outdoor_systems"))
    meas_total = float(hvac_meas.sum())
    physics = simulate_hvac_kwh(
        eval_df, artifact, strategy="baseline", prepared=eval_prep,
        mode_source="simulated", use_operating_overlay=True, cap_at_measured=True,
    )
    ha_replay = simulate_hvac_kwh(
        eval_df, artifact, strategy="baseline", prepared=eval_prep, mode_source="ha_replay",
    )
    physics_total = float(physics.sum())
    replay_total = float(ha_replay.sum())

    physics_err = _error_pct(physics_total, meas_total)
    replay_err = _error_pct(replay_total, meas_total)

    hvac_stats = {
        "measured_kwh": meas_total,
        "physics_kwh": physics_total,
        "physics_error_pct": physics_err,
        "ha_replay_kwh": replay_total,
        "ha_replay_error_pct": replay_err,
        "simulated_kwh": physics_total,
        "error_pct": physics_err,
    }

    period_start = period_end = None
    period_steps = 0
    if not eval_df.empty:
        t0, t1 = eval_df.index[0], eval_df.index[-1]
        period_start = pd.Timestamp(t0).strftime("%d-%m-%Y %H:%M")
        period_end = pd.Timestamp(t1).strftime("%d-%m-%Y %H:%M")
        period_steps = len(eval_df)

    forecast_score_obj = score_forecast_validation(forecast_by_room)
    forecast_score = {
        "ok": forecast_score_obj.ok,
        "issues": forecast_score_obj.issues,
        "rooms": [
            {
                "room_id": r.room_id,
                "open_loop_rmse": r.open_loop_rmse,
                "one_step_rmse": r.one_step_rmse,
                "horizon_rmse": r.horizon_rmse,
                "horizon_skill": r.horizon_skill,
                "best_lag_h": r.best_lag_h,
                "issues": r.issues,
            }
            for r in forecast_score_obj.rooms
        ],
    }

    verdict = _verdict(room_stats, physics_err, forecast_score)

    temp_cov = {}
    for room_id in rooms:
        col = f"{room_id}_temp"
        if col in thermal_df.columns:
            temp_cov[room_id] = room_temp_coverage(thermal_df, room_id)

    overlap_start, overlap_end = overlap_period_bounds(thermal_df, list(rooms.keys()))
    overlap_meta = {}
    if overlap_start is not None:
        overlap_meta = {
            "start": pd.Timestamp(overlap_start).strftime("%d-%m-%Y %H:%M"),
            "end": pd.Timestamp(overlap_end).strftime("%d-%m-%Y %H:%M") if overlap_end else None,
        }
    min_temp_cov = min(temp_cov.values()) if temp_cov else None

    data_quality = build_coverage_report(
        thermal_df, list(rooms.keys()), room_labels=room_labels,
    )

    return {
        "rooms": room_stats,
        "hvac": hvac_stats,
        "sim_temps": sim_temps,
        "forecast": forecast_by_room,
        "forecast_score": forecast_score,
        "artifact_metrics": artifact.get("metrics", {}),
        "diagnostics": {
            **diagnostics,
            "outdoor_on_frac": outdoor_on_frac,
        },
        "verdict": verdict,
        "meta": {
            "period_start": period_start,
            "period_end": period_end,
            "period_steps": period_steps,
            "total_steps": len(thermal_df),
            "outdoor_temp_coverage": float(global_valid.mean()) if len(global_valid) else 0.0,
            "temp_coverage": temp_cov,
            "min_temp_coverage": min_temp_cov,
            "overlap_period": overlap_meta,
            "data_quality": data_quality,
            "room_labels": room_labels,
            "temperature_model": "open_loop_measured_q_pv",
        },
    }
