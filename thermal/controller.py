"""Aansturingslogica: HA-baseline en thermal arbitrage."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Tuple

import numpy as np
import pandas as pd

from settings import (
    THERMAL_OFF_HYSTERESIS_C,
    THERMAL_PRESENCE_HORIZON_HOURS,
    THERMAL_PRESENCE_THRESHOLD,
    time_step_hours,
)
from thermal.model import RoomParams, electrical_kw, power_to_thermal_kw, thermal_output_kw, thermal_step


@dataclass
class RoomBounds:
    cool_active: bool
    heat_active: bool
    t_cool_max: float
    t_heat_min: float


def parse_bounds(row: pd.Series, room_id: str) -> RoomBounds:
    cool_active = bool(row.get(f"{room_id}_koeling_active", 0))
    heat_active = bool(row.get(f"{room_id}_verwarming_active", 0))
    t_cool = row.get(f"{room_id}_koeling_sp", np.nan)
    t_heat = row.get(f"{room_id}_verwarming_sp", np.nan)
    return RoomBounds(
        cool_active=cool_active,
        heat_active=heat_active,
        t_cool_max=float(t_cool) if cool_active and pd.notna(t_cool) else np.nan,
        t_heat_min=float(t_heat) if heat_active and pd.notna(t_heat) else np.nan,
    )


def gates_open(row: pd.Series, room_id: str) -> bool:
    if not bool(row.get(f"{room_id}_schema_enable", 1)):
        return False
    if bool(row.get(f"{room_id}_schema_gepauzeerd", 0)):
        return False
    if bool(row.get(f"{room_id}_aanwezigheid", 0)):
        return True
    op_col = f"{room_id}_operating"
    if op_col in row.index:
        op = row.get(op_col)
        if pd.notna(op) and bool(op):
            return True
    return False


def baseline_mode(
    t: float,
    bounds: RoomBounds,
    *,
    prev_mode: str = "off",
    h: float = THERMAL_OFF_HYSTERESIS_C,
) -> str:
    """Bandbreedte-model met uitschakel-hysteresis (1°C onder setpoint)."""
    if not np.isfinite(t):
        return "off"
    if prev_mode == "cool" and bounds.cool_active and np.isfinite(bounds.t_cool_max):
        if t > bounds.t_cool_max - h:
            return "cool"
        return "off"
    if prev_mode == "heat" and bounds.heat_active and np.isfinite(bounds.t_heat_min):
        if t < bounds.t_heat_min + h:
            return "heat"
        return "off"
    if bounds.cool_active and np.isfinite(bounds.t_cool_max) and t > bounds.t_cool_max:
        return "cool"
    if bounds.heat_active and np.isfinite(bounds.t_heat_min) and t < bounds.t_heat_min:
        return "heat"
    return "off"


def setpoint_for_mode(mode: str, bounds: RoomBounds) -> Optional[float]:
    if mode == "cool" and bounds.cool_active:
        return bounds.t_cool_max
    if mode == "heat" and bounds.heat_active:
        return bounds.t_heat_min
    return None


def thermal_arbitrage_mode(
    t: float,
    bounds: RoomBounds,
    price: float,
    fwd_cheap: float,
    fwd_expensive: float,
    presence_expected: bool,
    *,
    prev_mode: str = "off",
    margin_c: float = 0.0,
    h: float = THERMAL_OFF_HYSTERESIS_C,
) -> str:
    """Anticipatie bij goedkope uren binnen band; anders baseline."""
    base = baseline_mode(t, bounds, prev_mode=prev_mode, h=h)
    if not presence_expected:
        return base
    cheap = price <= fwd_cheap
    expensive = price >= fwd_expensive
    if expensive:
        return "off" if base == "off" else base
    if cheap:
        if bounds.cool_active and np.isfinite(bounds.t_cool_max):
            target = bounds.t_cool_max - margin_c
            if t > target - h:
                return "cool"
        if bounds.heat_active and np.isfinite(bounds.t_heat_min):
            target = bounds.t_heat_min + margin_c
            if t < target + h:
                return "heat"
    return base


def ha_replay_mode(row: pd.Series, room_id: str) -> str:
    """Modus uit HA operating + schema-actief (ground truth voor energie-replay)."""
    op_col = f"{room_id}_operating"
    if op_col in row.index:
        op = row.get(op_col)
        if pd.notna(op) and not bool(op):
            return "off"
    cool = bool(row.get(f"{room_id}_koeling_active", 0))
    heat = bool(row.get(f"{room_id}_verwarming_active", 0))
    if cool and not heat:
        return "cool"
    if heat and not cool:
        return "heat"
    if cool:
        return "cool"
    if heat:
        return "heat"
    return "off"


def simulate_room_series(
    thermal_df: pd.DataFrame,
    room_id: str,
    params: RoomParams,
    *,
    strategy: str = "baseline",
    presence_forecast: Optional[pd.Series] = None,
    prepared: Optional[pd.DataFrame] = None,
    margin_c: float = 0.0,
) -> Tuple[pd.Series, pd.Series]:
    """
    Simuleer kamertemperatuur en HVAC-modus.

    Returns: (temperature_series, mode_series)
    """
    n = len(thermal_df)
    dt = time_step_hours()
    temps = np.zeros(n)
    modes = np.array(["off"] * n, dtype=object)
    t_out_arr = thermal_df["outdoor_temp"].to_numpy()

    t0 = thermal_df.get(f"{room_id}_temp", pd.Series(np.nan, index=thermal_df.index))
    t = float(t0.iloc[0]) if len(t0) and pd.notna(t0.iloc[0]) else 20.0
    prev_mode = "off"

    prices = prepared["price_kwh"].to_numpy() if prepared is not None else np.zeros(n)
    fwd_cheap = prepared.get("fwd_cheap", pd.Series(0, index=thermal_df.index)).to_numpy() if prepared is not None else np.zeros(n)
    fwd_exp = prepared.get("fwd_expensive", pd.Series(np.inf, index=thermal_df.index)).to_numpy() if prepared is not None else np.full(n, np.inf)

    for i in range(n):
        row = thermal_df.iloc[i]
        if not gates_open(row, room_id):
            modes[i] = "off"
            prev_mode = "off"
            temps[i] = thermal_step(t, t_out_arr[i], 0.0, params, dt)
            t = temps[i]
            continue

        bounds = parse_bounds(row, room_id)
        pres = bool(row.get(f"{room_id}_aanwezigheid", 0))
        if presence_forecast is not None:
            pres_exp = bool(presence_forecast.iloc[i])
        elif strategy == "oracle":
            # perfecte voorkennis: gebruik werkelijke aanwezigheid komende horizon
            horizon = max(1, int(THERMAL_PRESENCE_HORIZON_HOURS / dt))
            future = thermal_df[f"{room_id}_aanwezigheid"].iloc[i : i + horizon]
            pres_exp = bool(future.max()) if len(future) else pres
        elif strategy == "conservative":
            pres_exp = pres
        elif strategy == "profile":
            pres_exp = pres  # forecast applied externally via presence_forecast
        else:
            pres_exp = pres

        if strategy in ("baseline", "replay"):
            mode = baseline_mode(t, bounds, prev_mode=prev_mode)
        elif strategy in ("profile", "conservative", "oracle"):
            mode = thermal_arbitrage_mode(
                t, bounds, prices[i], fwd_cheap[i], fwd_exp[i], pres_exp,
                prev_mode=prev_mode, margin_c=margin_c,
            )
        else:
            mode = baseline_mode(t, bounds, prev_mode=prev_mode)

        modes[i] = mode
        q = thermal_output_kw(mode, params)
        temps[i] = thermal_step(t, t_out_arr[i], q, params, dt)
        t = temps[i]
        prev_mode = mode

    return (
        pd.Series(temps, index=thermal_df.index, name=f"{room_id}_temp_sim"),
        pd.Series(modes, index=thermal_df.index, name=f"{room_id}_mode_sim"),
    )


def _operating_rooms_on_system(row: pd.Series, sys_id: str, rooms: Dict) -> list[str]:
    active = []
    for rid, cfg in rooms.items():
        if cfg.get("outdoor_system", "achter") != sys_id:
            continue
        if ha_replay_mode(row, rid) != "off":
            active.append(rid)
    return active


def replay_thermal_kw(
    row: pd.Series,
    room_id: str,
    mode: str,
    t_out: float,
    params: RoomParams,
    room_cfg: Dict,
    *,
    rooms: Dict,
) -> float:
    """Thermisch vermogen (kW) uit gemeten stroom of outdoor-verdeling."""
    if mode == "off":
        return 0.0
    cur_w = float(row.get(f"{room_id}_current_w", 0) or 0)
    if cur_w > 10:
        return power_to_thermal_kw(cur_w / 1000.0, mode, t_out, params)
    sys_id = room_cfg.get("outdoor_system", "achter")
    p_out_kw = float(row.get(f"hvac_power_{sys_id}", 0) or 0) / 1000.0
    active = _operating_rooms_on_system(row, sys_id, rooms)
    if p_out_kw > 0 and active:
        share_kw = p_out_kw / len(active)
        return power_to_thermal_kw(share_kw, mode, t_out, params)
    # Geen meetdata: licht part-load fallback
    return thermal_output_kw(mode, params, frac=0.35)


def simulate_room_replay(
    thermal_df: pd.DataFrame,
    room_id: str,
    params: RoomParams,
    room_cfg: Dict,
    *,
    rooms: Dict,
) -> Tuple[pd.Series, pd.Series]:
    """
    Simuleer temperatuur met HA-gedreven modi + gemeten vermogen.

    Valideert het 1R1C-model gegeven werkelijke HVAC-inputs (niet het bandmodel).
    """
    n = len(thermal_df)
    dt = time_step_hours()
    temps = np.zeros(n)
    modes = np.array(["off"] * n, dtype=object)
    t_out_arr = thermal_df["outdoor_temp"].to_numpy()

    t0 = thermal_df.get(f"{room_id}_temp", pd.Series(np.nan, index=thermal_df.index))
    t = float(t0.dropna().iloc[0]) if t0.notna().any() else 20.0
    last_t_out = t

    for i in range(n):
        row = thermal_df.iloc[i]
        t_out = t_out_arr[i]
        if np.isfinite(t_out):
            last_t_out = float(t_out)
        else:
            t_out = last_t_out

        mode = ha_replay_mode(row, room_id)
        modes[i] = mode
        q = replay_thermal_kw(row, room_id, mode, t_out, params, room_cfg, rooms=rooms)
        temps[i] = thermal_step(t, t_out, q, params, dt)
        t = temps[i]

    return (
        pd.Series(temps, index=thermal_df.index, name=f"{room_id}_temp_replay"),
        pd.Series(modes, index=thermal_df.index, name=f"{room_id}_mode_replay"),
    )
