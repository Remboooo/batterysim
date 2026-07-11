"""Aansturingslogica: HA-baseline en thermal arbitrage."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Tuple

import numpy as np
import pandas as pd

from settings import (
    THERMAL_MAX_TEMP_STEP_C_PER_H,
    THERMAL_MODULATION_TAU_H,
    THERMAL_OFF_HYSTERESIS_C,
    THERMAL_PRESENCE_HORIZON_HOURS,
    THERMAL_PRESENCE_THRESHOLD,
    THERMAL_Q_IDLE_FRAC,
    THERMAL_TEMP_MODULATION_FRAC,
    time_step_hours,
)
from thermal.model import RoomParams, electrical_kw, thermal_output_kw, thermal_step
from thermal.data_quality import room_step_mask, sim_step_mask
from thermal.power_alloc import fan_frac_from_row, measured_thermal_kw
from thermal.rooms_registry import get_thermal_rooms
from thermal.sim_state import initial_measured_temp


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
    """Modus uit HA: schema-state primair; operating als confirmatie (niet als gate).

    De ClimaControl operating-sensor rapporteert alleen ``true`` bij significante
    koelactiviteit — niet bij verwarmen en niet bij laag-last koelen.  De
    schema-sensoren (``koeling_active`` / ``verwarming_active``) zijn wél
    betrouwbaar het hele jaar door.
    """
    cool = bool(row.get(f"{room_id}_koeling_active", 0))
    heat = bool(row.get(f"{room_id}_verwarming_active", 0))
    operating = bool(row.get(f"{room_id}_operating", 0))

    # Schema-state primair: als een schema actief is, draait de unit.
    if cool and not heat:
        return "cool"
    if heat and not cool:
        return "heat"

    if cool and heat:
        # Beide schema's actief — disambigueer via operating of buitentemp.
        if operating:
            # operating=1 in de zomer → koelen; in de winter kan dit niet
            # (operating blijft false bij verwarmen).
            return "cool"
        t_out = row.get("outdoor_temp")
        if pd.notna(t_out) and float(t_out) > 14.0:
            return "cool"
        if pd.notna(t_out) and float(t_out) < 12.0:
            return "heat"
        # Fallback: kamertemp vs setpoint
        t_cool = row.get(f"{room_id}_koeling_sp")
        t_room = row.get(f"{room_id}_temp")
        if pd.notna(t_room) and pd.notna(t_cool) and float(t_room) >= float(t_cool) - 1.0:
            return "cool"
        return "cool"

    # Geen schema actief, maar operating=1 (ClimaControl-lag) —
    # inferentie uit setpoint + buitentemp zoals voorheen.
    if operating:
        t_cool = row.get(f"{room_id}_koeling_sp")
        t_heat = row.get(f"{room_id}_verwarming_sp")
        t_room = row.get(f"{room_id}_temp")
        t_out = row.get("outdoor_temp")
        if pd.notna(t_cool) and pd.notna(t_out) and float(t_out) > 14.0:
            return "cool"
        if pd.notna(t_heat) and pd.notna(t_out) and float(t_out) < 12.0:
            return "heat"
        if pd.notna(t_room) and pd.notna(t_cool) and float(t_room) >= float(t_cool) - 1.0:
            return "cool"
        if pd.notna(t_room) and pd.notna(t_heat) and float(t_room) <= float(t_heat) + 1.0:
            return "heat"
        return "cool"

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
    control_temp: Optional[pd.Series] = None,
    rooms: Optional[Dict] = None,
    room_cfg: Optional[Dict] = None,
) -> Tuple[pd.Series, pd.Series]:
    """
    Simuleer kamertemperatuur en HVAC-modus.

    control_temp: optioneel gemeten temp voor aansturingsbeslissing (validatie/kalibratie).
    """
    n = len(thermal_df)
    dt = time_step_hours()
    rooms = rooms or get_thermal_rooms()
    room_cfg = room_cfg or rooms[room_id]
    temps = np.full(n, np.nan)
    modes = np.array(["off"] * n, dtype=object)
    t_out_arr = thermal_df["outdoor_temp"].to_numpy()

    meas_col = f"{room_id}_temp"
    meas_series = thermal_df.get(meas_col, pd.Series(np.nan, index=thermal_df.index))
    eval_mask = room_step_mask(thermal_df, room_id).to_numpy()
    sim_valid = sim_step_mask(thermal_df, room_id).to_numpy()
    t = initial_measured_temp(thermal_df, room_id)
    prev_mode = "off"
    after_gap = True

    prices = prepared["price_kwh"].to_numpy() if prepared is not None else np.zeros(n)
    fwd_cheap = prepared.get("fwd_cheap", pd.Series(0, index=thermal_df.index)).to_numpy() if prepared is not None else np.zeros(n)
    fwd_exp = prepared.get("fwd_expensive", pd.Series(np.inf, index=thermal_df.index)).to_numpy() if prepared is not None else np.full(n, np.inf)

    for i in range(n):
        if not sim_valid[i]:
            after_gap = True
            prev_mode = "off"
            temps[i] = np.nan
            continue
        row = thermal_df.iloc[i]
        if after_gap:
            mv = meas_series.iloc[i]
            if pd.notna(mv):
                t = float(mv)
            prev_mode = "off"
            after_gap = False
        tout = float(t_out_arr[i])

        if not gates_open(row, room_id):
            modes[i] = "off"
            prev_mode = "off"
            t = bounded_thermal_step(t, tout, 0.0, params, dt)
            if eval_mask[i]:
                temps[i] = t
            continue

        bounds = parse_bounds(row, room_id)
        t_ctrl = t
        if control_temp is not None:
            mt = control_temp.iloc[i]
            if pd.notna(mt):
                t_ctrl = float(mt)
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
            mode = baseline_mode(t_ctrl, bounds, prev_mode=prev_mode)
        elif strategy in ("profile", "conservative", "oracle"):
            mode = thermal_arbitrage_mode(
                t_ctrl, bounds, prices[i], fwd_cheap[i], fwd_exp[i], pres_exp,
                prev_mode=prev_mode, margin_c=margin_c,
            )
        else:
            mode = baseline_mode(t_ctrl, bounds, prev_mode=prev_mode)

        modes[i] = mode
        q = simulated_thermal_kw(mode, t_ctrl, row, room_id, tout, params, dt_h=dt)
        t = bounded_thermal_step(t, tout, q, params, dt)
        if eval_mask[i]:
            temps[i] = t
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


def _steady_state_thermal_kw(
    mode: str,
    t_out: float,
    bounds: RoomBounds,
    params: RoomParams,
) -> float:
    """Benader Q voor evenwicht op schema-setpoint (UA·(T_sp − T_out))."""
    sp = setpoint_for_mode(mode, bounds)
    if sp is None or not np.isfinite(sp) or not np.isfinite(t_out):
        return 0.0
    q = params.ua_kw_per_k * (sp - t_out)
    if mode == "heat":
        return max(0.0, q)
    if mode == "cool":
        return min(0.0, q)
    return 0.0


def bounded_thermal_step(
    t_room: float,
    t_out: float,
    q_hvac_kw: float,
    params: RoomParams,
    dt_h: float,
) -> float:
    """1R1C-stap met begrenzing op max. temperatuurverandering per uur."""
    t_next = thermal_step(t_room, t_out, q_hvac_kw, params, dt_h)
    if not (np.isfinite(t_room) and np.isfinite(t_next)):
        return t_next
    max_delta = THERMAL_MAX_TEMP_STEP_C_PER_H * dt_h
    return float(np.clip(t_next, t_room - max_delta, t_room + max_delta))


def simulated_thermal_kw(
    mode: str,
    t_room: float,
    row: pd.Series,
    room_id: str,
    t_out: float,
    params: RoomParams,
    *,
    dt_h: float,
) -> float:
    """
    Geschat thermisch vermogen voor toekomst-scenario's (arbitrage / bandmodel).

    Gebruikt setpoint-fout × ventilatorstand — niet voor kalibratie op historische data.
    """
    if mode == "off":
        return 0.0
    bounds = parse_bounds(row, room_id)
    sp = setpoint_for_mode(mode, bounds)
    fan_frac = fan_frac_from_row(row, room_id)
    q_max = params.nominal_kw * fan_frac
    q_idle = THERMAL_Q_IDLE_FRAC * q_max
    tau = max(float(THERMAL_MODULATION_TAU_H), 0.25)

    if sp is None or not np.isfinite(sp) or not np.isfinite(t_room):
        return thermal_output_kw(mode, params, frac=fan_frac * THERMAL_TEMP_MODULATION_FRAC)

    q_ss = _steady_state_thermal_kw(mode, t_out, bounds, params)
    if mode == "heat":
        e = max(0.0, sp - t_room)
        q_track = params.c_kwh_per_k * e / tau
        q = min(q_max, max(0.0, max(0.0, q_ss) + q_track))
        if e > 0.05 and q < q_idle:
            q = q_idle
        return q
    if mode == "cool":
        e = max(0.0, t_room - sp)
        q_track = params.c_kwh_per_k * e / tau
        q_raw = min(0.0, q_ss) - q_track
        q = max(-q_max, min(0.0, q_raw))
        if e > 0.05 and abs(q) < q_idle:
            q = -q_idle
        return q
    return 0.0


def replay_thermal_kw(
    row: pd.Series,
    room_id: str,
    mode: str,
    t_room: float,
    t_out: float,
    params: RoomParams,
    room_cfg: Dict,
    *,
    rooms: Dict,
    dt_h: float,
) -> float:
    """Alias: gemeten Q uit HA (kalibratie/validatie)."""
    del t_room
    return measured_thermal_kw(
        mode, row, room_id, room_cfg, t_out, params, rooms, dt_h=dt_h,
    )


def simulate_room_replay(
    thermal_df: pd.DataFrame,
    room_id: str,
    params: RoomParams,
    room_cfg: Dict,
    *,
    rooms: Dict,
    smooth_q_hours: int = 0,
) -> Tuple[pd.Series, pd.Series]:
    """
    Open-loop replay met gemeten Q/T_out/PV — primaire validatieserie.

    Herankert alleen bij datagaten; fouten stapelen zich (geen hourly reset).
    """
    from thermal.forecast_sim import precompute_replay_inputs, simulate_open_loop

    n = len(thermal_df)
    dt = time_step_hours()
    temps = simulate_open_loop(
        thermal_df, room_id, params, room_cfg, rooms, smooth_q_hours=smooth_q_hours,
    )
    modes = np.array(["off"] * n, dtype=object)
    q, _, _, sim_valid, _, _ = precompute_replay_inputs(
        thermal_df, room_id, params, room_cfg, rooms, smooth_q_hours=smooth_q_hours,
    )
    for i in range(n):
        if not sim_valid[i]:
            continue
        modes[i] = ha_replay_mode(thermal_df.iloc[i], room_id)

    return (
        pd.Series(temps, index=thermal_df.index, name=f"{room_id}_temp_replay"),
        pd.Series(modes, index=thermal_df.index, name=f"{room_id}_mode_replay"),
    )
