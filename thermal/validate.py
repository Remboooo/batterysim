"""Validatiemetrieken voor thermal model."""

from __future__ import annotations

from typing import Dict, Optional

import numpy as np
import pandas as pd

from thermal.controller import gates_open, simulate_room_replay, simulate_room_series
from thermal.model import params_from_artifact
from thermal.profile import measured_hvac_kwh, physics_hvac_modes, simulate_hvac_kwh
from thermal.rooms import get_thermal_rooms


def _metrics_pair(sim: np.ndarray, meas: np.ndarray) -> Dict:
    mask = np.isfinite(sim) & np.isfinite(meas)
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
    """Uren met bruikbare buitentemp (simulatie mogelijk)."""
    if "outdoor_temp" not in thermal_df.columns:
        return pd.Series(False, index=thermal_df.index)
    return thermal_df["outdoor_temp"].notna()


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


def _verdict(rmse_vals: list, physics_err: Optional[float]) -> Dict:
    finite_rmse = [v for v in rmse_vals if v is not None]
    avg_rmse = sum(finite_rmse) / len(finite_rmse) if finite_rmse else None
    bad_rmse = sum(1 for v in finite_rmse if v is not None and v > 2.5)
    if bad_rmse >= 2 or (avg_rmse is not None and avg_rmse > 2.5):
        level = "bad"
        text = "Temperatuur twijfelachtig — herkalibreren of entity-mapping checken"
    elif avg_rmse is not None and avg_rmse <= 1.5 and physics_err is not None and abs(physics_err) < 35:
        level = "good"
        text = "Redelijk — geschikt als basis voor scenario-vergelijking"
    else:
        level = "warn"
        text = "Gemengd — check diagnostics en data-dekking (outdoor_temp)"
    return {"level": level, "text": text, "avg_rmse_c": avg_rmse, "physics_hvac_error_pct": physics_err}


def validate_thermal(
    thermal_df: pd.DataFrame,
    artifact: Dict,
    *,
    prepared: Optional[pd.DataFrame] = None,
) -> Dict:
    """Bereken validatiestatistieken (replay-fysica + bandmodel)."""
    rooms = get_thermal_rooms()
    valid = _valid_mask(thermal_df)
    eval_df = thermal_df.loc[valid] if valid.any() else thermal_df
    eval_prep = prepared.loc[valid] if prepared is not None and valid.any() else prepared

    room_stats: Dict[str, Dict] = {}
    control_stats: Dict[str, Dict] = {}
    sim_temps: Dict[str, pd.Series] = {}
    diagnostics: Dict[str, Dict] = {}
    hvac_modes = physics_hvac_modes(eval_df, artifact, prepared=eval_prep)

    for room_id, room_cfg in rooms.items():
        params = params_from_artifact(room_id, artifact)
        t_replay, mode_replay = simulate_room_replay(
            eval_df, room_id, params, room_cfg, rooms=rooms,
        )
        t_ctrl, _ = simulate_room_series(
            eval_df, room_id, params, strategy="baseline", prepared=eval_prep,
        )
        sim_temps[room_id] = t_replay
        meas = eval_df.get(f"{room_id}_temp")
        if meas is not None:
            room_stats[room_id] = _metrics_pair(t_replay.to_numpy(), meas.to_numpy())
            control_stats[room_id] = _metrics_pair(t_ctrl.to_numpy(), meas.to_numpy())
        else:
            room_stats[room_id] = {"rmse": None}
            control_stats[room_id] = {"rmse": None}
        diagnostics[room_id] = _room_diagnostics(eval_df, room_id, mode_replay)

    outdoor_on_frac = None
    if "hvac_power_achter" in eval_df.columns or "hvac_power_voor" in eval_df.columns:
        pachter = eval_df.get("hvac_power_achter", pd.Series(0, index=eval_df.index)).fillna(0)
        pvoor = eval_df.get("hvac_power_voor", pd.Series(0, index=eval_df.index)).fillna(0)
        outdoor_on_frac = float(((pachter + pvoor) > 50).mean())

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

    rmse_vals = [st.get("rmse") for st in room_stats.values()]
    verdict = _verdict(rmse_vals, physics_err)

    temp_cov = {}
    for room_id in rooms:
        col = f"{room_id}_temp"
        if col in thermal_df.columns:
            temp_cov[room_id] = float(thermal_df[col].notna().mean())

    return {
        "rooms": room_stats,
        "rooms_control": control_stats,
        "hvac": hvac_stats,
        "sim_temps": sim_temps,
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
            "outdoor_temp_coverage": float(valid.mean()) if len(valid) else 0.0,
            "temp_coverage": temp_cov,
            "room_labels": {rid: cfg.get("label", rid) for rid, cfg in rooms.items()},
            "temperature_model": "ha_replay",
        },
    }
