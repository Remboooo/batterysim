"""Samenstellen van verbruiksprofielen met thermal shift."""

from __future__ import annotations

from typing import Dict, List, Literal, Optional, Tuple

import numpy as np
import pandas as pd

from settings import time_step_hours
from thermal.controller import ha_replay_mode, gates_open, simulate_room_series
from thermal.model import RoomParams, electrical_kw, params_from_artifact
from thermal.artifacts import load_presence_profile
from thermal.presence import presence_expected_series
from thermal.rooms import DEFAULT_OUTDOOR_SYSTEMS, get_thermal_rooms

ModeSource = Literal["simulated", "ha_replay"]


def measured_hvac_kwh(thermal_df: pd.DataFrame, outdoor_systems: Optional[Dict] = None) -> pd.Series:
    outdoor_systems = outdoor_systems or DEFAULT_OUTDOOR_SYSTEMS
    total = pd.Series(0.0, index=thermal_df.index)
    for sys_id in outdoor_systems:
        col = f"hvac_kwh_{sys_id}"
        if col in thermal_df.columns:
            total = total + thermal_df[col].fillna(0.0)
    return total.rename("hvac_measured_kwh")


def _cap_system_power(
    room_powers: List[Tuple[str, float]],
    *,
    max_kw: Optional[float],
) -> Dict[str, float]:
    """Schaal kamervermogens naar outdoor-unit maximum (multi-split)."""
    if not room_powers:
        return {}
    total = sum(p for _, p in room_powers)
    if total <= 0:
        return {rid: 0.0 for rid, _ in room_powers}
    cap = total
    if max_kw is not None and max_kw > 0:
        cap = min(cap, max_kw)
    scale = min(1.0, cap / total)
    return {rid: p * scale for rid, p in room_powers}


def _distribute_measured_kwh(
    active: List[Tuple[str, float]],
    measured_kwh: float,
) -> Dict[str, float]:
    """Verdeel gemeten outdoor-kWh over actieve ruimtes (gewogen naar nominaal elec)."""
    if measured_kwh <= 0 or not active:
        return {}
    total = sum(p for _, p in active)
    if total <= 0:
        share = measured_kwh / len(active)
        return {rid: share for rid, _ in active}
    return {rid: measured_kwh * (p / total) for rid, p in active}


def _build_mode_arrays(
    thermal_df: pd.DataFrame,
    artifact: Dict,
    *,
    strategy: str,
    mode_source: ModeSource,
    prepared: Optional[pd.DataFrame],
    presence_profile: Optional[Dict],
    use_operating_overlay: bool = False,
) -> Dict[str, np.ndarray]:
    rooms = get_thermal_rooms()
    n = len(thermal_df)
    modes: Dict[str, np.ndarray] = {}

    if mode_source == "ha_replay":
        for room_id in rooms:
            arr = np.array(["off"] * n, dtype=object)
            for i in range(n):
                arr[i] = ha_replay_mode(thermal_df.iloc[i], room_id)
            modes[room_id] = arr
        return modes

    for room_id, room_cfg in rooms.items():
        params = params_from_artifact(room_id, artifact)
        pf = None
        if strategy == "profile" and presence_profile is not None:
            pf = presence_expected_series(thermal_df.index, room_id, presence_profile)
        _, mode_sim = simulate_room_series(
            thermal_df,
            room_id,
            params,
            strategy=strategy,
            presence_forecast=pf,
            prepared=prepared,
            margin_c=float(room_cfg.get("precondition_margin_c", 0.0)),
        )
        arr = mode_sim.to_numpy()
        if use_operating_overlay:
            op_col = f"{room_id}_operating"
            if op_col in thermal_df.columns:
                for i in range(n):
                    if arr[i] != "off":
                        continue
                    row = thermal_df.iloc[i]
                    if not gates_open(row, room_id):
                        continue
                    op = row.get(op_col)
                    if pd.notna(op) and bool(op):
                        replay = ha_replay_mode(row, room_id)
                        if replay != "off":
                            arr[i] = replay
        modes[room_id] = arr
    return modes


def simulate_hvac_kwh(
    thermal_df: pd.DataFrame,
    artifact: Dict,
    *,
    strategy: str = "baseline",
    prepared: Optional[pd.DataFrame] = None,
    presence_profile: Optional[Dict] = None,
    mode_source: ModeSource = "simulated",
    use_operating_overlay: bool = False,
    cap_at_measured: bool = False,
) -> pd.Series:
    """
    Simuleer totaal HVAC-verbruik (kWh per stap).

    mode_source:
      - ``simulated``: modi uit 1R1C + aansturingslogica (fysica)
      - ``ha_replay``: modi uit HA operating/schema; energie = gemeten outdoor-verdeling

    use_operating_overlay: alleen validatie — vul gemiste HVAC-uren aan via HA operating.
    cap_at_measured: alleen validatie — per uur/outdoor maximaal gemeten kWh.
    """
    rooms = get_thermal_rooms()
    outdoor_systems = artifact.get("outdoor_systems", DEFAULT_OUTDOOR_SYSTEMS)
    dt = time_step_hours()
    n = len(thermal_df)
    t_out = thermal_df["outdoor_temp"].to_numpy()
    room_modes = _build_mode_arrays(
        thermal_df, artifact,
        strategy=strategy, mode_source=mode_source,
        prepared=prepared, presence_profile=presence_profile,
        use_operating_overlay=use_operating_overlay,
    )

    total_kwh = np.zeros(n)
    for i in range(n):
        row = thermal_df.iloc[i]
        for sys_id, sys_cfg in outdoor_systems.items():
            pcol = f"hvac_power_{sys_id}"
            kcol = f"hvac_kwh_{sys_id}"
            measured_kw = float(row.get(pcol, 0) or 0) / 1000.0 if pcol in thermal_df.columns else 0.0
            measured_kwh = float(row.get(kcol, 0) or 0) if kcol in thermal_df.columns else measured_kw * dt
            max_kw = float(sys_cfg.get("max_elec_kw", 0) or 0) or None

            active: List[Tuple[str, float]] = []
            for room_id, room_cfg in rooms.items():
                if room_cfg.get("outdoor_system", "achter") != sys_id:
                    continue
                mode = str(room_modes[room_id][i])
                if mode == "off":
                    continue
                params = params_from_artifact(room_id, artifact)
                p = electrical_kw(mode, t_out[i], params)
                if p > 0:
                    active.append((room_id, p))

            if mode_source == "ha_replay":
                if measured_kwh > 0:
                    allocated = _distribute_measured_kwh(active, measured_kwh)
                    if not allocated:
                        total_kwh[i] += measured_kwh
                    else:
                        total_kwh[i] += sum(allocated.values())
                continue

            capped = _cap_system_power(active, max_kw=max_kw)
            full_kwh = sum(capped.values()) * dt
            if full_kwh > 0:
                if cap_at_measured and measured_kwh > 0:
                    total_kwh[i] += min(full_kwh, measured_kwh)
                else:
                    total_kwh[i] += full_kwh

    name = f"hvac_sim_{strategy}" if mode_source == "simulated" else f"hvac_ha_replay_{strategy}"
    return pd.Series(total_kwh, index=thermal_df.index, name=name)


def physics_hvac_modes(
    thermal_df: pd.DataFrame,
    artifact: Dict,
    *,
    strategy: str = "baseline",
    prepared: Optional[pd.DataFrame] = None,
    presence_profile: Optional[Dict] = None,
    use_operating_overlay: bool = True,
) -> Dict[str, pd.Series]:
    """Modi gebruikt voor fysica-HVAC (optioneel operating-overlay voor validatie)."""
    arrays = _build_mode_arrays(
        thermal_df,
        artifact,
        strategy=strategy,
        mode_source="simulated",
        prepared=prepared,
        presence_profile=presence_profile,
        use_operating_overlay=use_operating_overlay,
    )
    return {
        room_id: pd.Series(arr, index=thermal_df.index, name=f"{room_id}_hvac_mode")
        for room_id, arr in arrays.items()
    }


def apply_thermal_to_prepared(
    prepared: pd.DataFrame,
    *,
    hvac_measured: pd.Series,
    hvac_simulated: pd.Series,
    suffix: str,
) -> pd.DataFrame:
    """Vervang gemeten HVAC in house_consumption door gesimuleerde HVAC."""
    out = prepared.copy()
    meas = hvac_measured.reindex(out.index).fillna(0.0)
    sim = hvac_simulated.reindex(out.index).fillna(0.0)
    house = out["house_consumption"].astype(float)
    base = (house - meas).clip(lower=0.0)
    out["house_base_load"] = base
    out["hvac_measured_kwh"] = meas
    out[f"hvac_sim_{suffix}"] = sim
    out[f"house_thermal_{suffix}"] = base + sim
    return out


def build_thermal_profiles(
    prepared: pd.DataFrame,
    thermal_df: pd.DataFrame,
    artifact: Dict,
    *,
    presence_profile: Optional[Dict] = None,
) -> pd.DataFrame:
    """Bouw house_thermal_* kolommen voor baseline + arbitrage-tiers."""
    thermal_df = thermal_df.reindex(prepared.index)
    hvac_meas = measured_hvac_kwh(thermal_df, artifact.get("outdoor_systems"))
    out = prepared.copy()
    out["house_base_load"] = (out["house_consumption"] - hvac_meas.reindex(out.index).fillna(0.0)).clip(lower=0.0)
    out["hvac_measured_kwh"] = hvac_meas.reindex(out.index).fillna(0.0)

    strategies = ("baseline", "conservative", "profile", "oracle")
    for strategy in strategies:
        hvac_sim = simulate_hvac_kwh(
            thermal_df,
            artifact,
            strategy=strategy,
            prepared=prepared,
            presence_profile=presence_profile,
            mode_source="simulated",
        )
        out[f"hvac_sim_{strategy}"] = hvac_sim.reindex(out.index).fillna(0.0)
        out[f"house_thermal_{strategy}"] = out["house_base_load"] + out[f"hvac_sim_{strategy}"]
    return out
