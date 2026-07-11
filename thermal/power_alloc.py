"""Vermogensschatting en outdoor→kamer verdeling."""

from __future__ import annotations

from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from settings import THERMAL_FAN_FRAC, THERMAL_TEMP_MODULATION_FRAC
from thermal.columns import hvac_energy_kwh, hvac_power_kw, room_consumption_energy_kwh
from thermal.model import RoomParams, power_to_thermal_kw
from thermal.rooms_registry import get_outdoor_systems


def fan_frac_from_mode(fan_mode: Optional[str]) -> float:
    """Map ClimaControl fan_mode (auto, 1–4) naar max. modulatiefractie."""
    if fan_mode is None or (isinstance(fan_mode, float) and np.isnan(fan_mode)):
        return float(THERMAL_FAN_FRAC.get("auto", 0.70))
    key = str(fan_mode).strip().lower()
    if key in THERMAL_FAN_FRAC:
        return float(THERMAL_FAN_FRAC[key])
    return float(THERMAL_FAN_FRAC.get("auto", THERMAL_TEMP_MODULATION_FRAC))


def fan_frac_from_row(row: pd.Series, room_id: str) -> float:
    col = f"{room_id}_fan_frac"
    if col in row.index:
        v = row.get(col)
        if pd.notna(v) and np.isfinite(v):
            return float(v)
    mode_col = f"{room_id}_fan_mode"
    mode = row.get(mode_col) if mode_col in row.index else None
    return fan_frac_from_mode(mode)


def active_hvac_rooms_on_system(row: pd.Series, sys_id: str, rooms: Dict) -> List[str]:
    """Kamers die daadwerkelijk HVAC draaien op deze outdoor unit."""
    operating: List[str] = []
    schema: List[str] = []
    for rid, cfg in rooms.items():
        if cfg.get("outdoor_system", "achter") != sys_id:
            continue
        if bool(row.get(f"{rid}_operating", 0)):
            operating.append(rid)
            continue
        cool = bool(row.get(f"{rid}_koeling_active", 0))
        heat = bool(row.get(f"{rid}_verwarming_active", 0))
        if cool or heat:
            schema.append(rid)
    if operating:
        return operating
    return schema


def operating_rooms_on_system(row: pd.Series, sys_id: str, rooms: Dict) -> List[str]:
    """Alias voor backward compatibility."""
    return active_hvac_rooms_on_system(row, sys_id, rooms)


# Max. plausible allocation-key per room per hour (ClimaControl updates sporadically).
MAX_ALLOCATION_KWH_PER_H = 0.6


def consumption_weights(
    row: pd.Series,
    sys_id: str,
    rooms: Dict,
    *,
    room_ids: Optional[List[str]] = None,
) -> Dict[str, float]:
    """Verdeelsleutels uit ClimaControl consumption (kWh/uur per ruimte)."""
    if room_ids is None:
        room_ids = active_hvac_rooms_on_system(row, sys_id, rooms)
    if not room_ids:
        return {}
    weights: Dict[str, float] = {}
    for rid in room_ids:
        w = float(row.get(room_consumption_energy_kwh(rid), 0) or 0)
        if w > MAX_ALLOCATION_KWH_PER_H:
            w = 0.0
        if w > 0:
            weights[rid] = w
    total = sum(weights.values())
    if total <= 0:
        share = 1.0 / len(room_ids)
        return {rid: share for rid in room_ids}
    return {rid: weights[rid] / total for rid in weights}


def room_consumption_elec_kw(
    row: pd.Series,
    room_id: str,
    *,
    dt_h: float,
) -> Optional[float]:
    """Elektrisch kW uit ClimaControl consumption (kWh/uur), indien betrouwbaar."""
    col = room_consumption_energy_kwh(room_id)
    if col not in row.index:
        return None
    kwh = float(row.get(col, 0) or 0)
    if kwh <= 1e-9 or kwh > MAX_ALLOCATION_KWH_PER_H:
        return None
    return kwh / max(dt_h, 1e-9)


def allocated_elec_kw(
    row: pd.Series,
    room_id: str,
    room_cfg: Dict,
    rooms: Dict,
    *,
    dt_h: float,
) -> Optional[float]:
    """Elektrisch kW: outdoor vermogen (primair) of kWh/uur × consumption-aandeel."""
    sys_id = room_cfg.get("outdoor_system", "achter")
    active = active_hvac_rooms_on_system(row, sys_id, rooms)
    if room_id not in active:
        return None

    p_col = hvac_power_kw(sys_id)
    if p_col in row.index:
        power_kw = float(row.get(p_col, 0) or 0)
        if power_kw > 1e-9:
            shares = consumption_weights(row, sys_id, rooms, room_ids=active)
            share = shares.get(room_id, 0.0)
            if share <= 0:
                share = 1.0 / len(active)
            return power_kw * share

    kcol = hvac_energy_kwh(sys_id)
    if kcol not in row.index:
        return None
    measured_kwh = float(row.get(kcol, 0) or 0)
    sys_cfg = get_outdoor_systems().get(sys_id, {})
    max_kwh = float(sys_cfg.get("max_elec_kw", 8) or 8) * 1.5
    if measured_kwh > max_kwh:
        measured_kwh = 0.0
    if measured_kwh <= 1e-9:
        return None
    shares = consumption_weights(row, sys_id, rooms, room_ids=active)
    share = shares.get(room_id, 0.0)
    if share <= 0:
        return None
    return measured_kwh * share / max(dt_h, 1e-9)


def measured_thermal_kw(
    mode: str,
    row: pd.Series,
    room_id: str,
    room_cfg: Dict,
    t_out: float,
    params: RoomParams,
    rooms: Dict,
    *,
    dt_h: float,
) -> float:
    """
    Thermisch vermogen (kW) uit gemeten HA-data.

    Outdoor kWh/uur × consumption-verdeelsleutel × geschatte COP.
    Geen modulatie-schatting — geschikt voor kalibratie en validatie.
    """
    if mode == "off":
        return 0.0
    elec_kw = allocated_elec_kw(row, room_id, room_cfg, rooms, dt_h=dt_h)
    if elec_kw is None:
        elec_kw = room_consumption_elec_kw(row, room_id, dt_h=dt_h)
    if elec_kw is None or elec_kw <= 1e-9:
        return 0.0
    q = power_to_thermal_kw(elec_kw, mode, t_out, params)
    cap = float(params.nominal_kw)
    if mode == "cool":
        return max(q, -cap)
    if mode == "heat":
        return min(q, cap)
    return q


def distribute_measured_kwh(
    room_ids: List[str],
    measured_kwh: float,
    row: pd.Series,
    sys_id: str,
    rooms: Dict,
) -> Dict[str, float]:
    """Verdeel outdoor-kWh over actieve kamers (consumption-gewogen)."""
    if measured_kwh <= 0 or not room_ids:
        return {}
    shares = consumption_weights(row, sys_id, rooms, room_ids=room_ids)
    return {rid: measured_kwh * shares.get(rid, 0.0) for rid in room_ids}
