"""Thermisch model en warmtepomp-COP voor per-ruimte simulatie."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional

import numpy as np


@dataclass
class RoomParams:
    """Gekalibreerde parameters per ruimte."""
    c_kwh_per_k: float
    ua_kw_per_k: float
    q_internal_kw: float = 0.0
    q_solar_kw_per_kwh_pv: float = 0.0  # extra warmtegain per kWh PV-opwek (zon)
    cop_factor_cool: float = 1.0
    cop_factor_heat: float = 1.0
    nominal_kw: float = 2.0  # thermisch nominaal vermogen (kW), niet elektrisch
    cop_nom_cool: float = 4.0
    cop_nom_heat: float = 4.0


def thermal_output_kw(mode: str, params: RoomParams, *, frac: float = 1.0) -> float:
    """Thermisch HVAC-vermogen (kW); koelen is negatief."""
    if mode == "cool":
        return -params.nominal_kw * frac
    if mode == "heat":
        return params.nominal_kw * frac
    return 0.0


def electrical_kw(mode: str, t_out: float, params: RoomParams, *, frac: float = 1.0) -> float:
    """Elektrisch vermogen (kW) bij thermisch nominaal vermogen."""
    if mode == "off":
        return 0.0
    q = abs(thermal_output_kw(mode, params, frac=frac))
    if mode == "cool":
        return q / max(cop_cool(t_out, params), 0.1)
    if mode == "heat":
        return q / max(cop_heat(t_out, params), 0.1)
    return 0.0


def cop_cool(t_out: float, params: RoomParams) -> float:
    """Eenvoudige COP-curve koelen (nominaal bij 35°C buiten)."""
    t_out = float(t_out) if np.isfinite(t_out) else 20.0
    base = params.cop_nom_cool * params.cop_factor_cool
    return max(1.5, base * (1.0 + 0.02 * (35.0 - t_out)))


def cop_heat(t_out: float, params: RoomParams) -> float:
    """Eenvoudige COP-curve verwarmen (nominaal bij 7°C buiten)."""
    t_out = float(t_out) if np.isfinite(t_out) else 7.0
    base = params.cop_nom_heat * params.cop_factor_heat
    return max(1.5, base * (1.0 + 0.03 * (7.0 - t_out)))


def thermal_step(
    t_room: float,
    t_out: float,
    q_hvac_kw: float,
    params: RoomParams,
    dt_h: float,
) -> float:
    """1R1C discrete stap: C dT/dt = Q_hvac + Q_int - UA (T - T_out)."""
    if not np.isfinite(t_room):
        t_room = t_out if np.isfinite(t_out) else 20.0
    if not np.isfinite(t_out):
        t_out = t_room
    loss = params.ua_kw_per_k * (t_room - t_out)
    d_t = (q_hvac_kw + params.q_internal_kw - loss) * dt_h / max(params.c_kwh_per_k, 1e-6)
    t_next = t_room + d_t
    if not np.isfinite(t_next):
        return t_room
    return t_next


def power_to_thermal_kw(p_elec_kw: float, mode: str, t_out: float, params: RoomParams) -> float:
    """Elektrisch vermogen → thermisch (kW). Koelen: Q negatief."""
    if p_elec_kw <= 0 or mode == "off":
        return 0.0
    if mode == "cool":
        return -p_elec_kw * cop_cool(t_out, params)
    if mode == "heat":
        return p_elec_kw * cop_heat(t_out, params)
    return 0.0


def elec_from_thermal_kw(q_kw: float, mode: str, t_out: float, params: RoomParams) -> float:
    """Thermisch vermogen → elektrisch (kW)."""
    if abs(q_kw) < 1e-9 or mode == "off":
        return 0.0
    if mode == "cool" and q_kw < 0:
        return abs(q_kw) / max(cop_cool(t_out, params), 0.1)
    if mode == "heat" and q_kw > 0:
        return q_kw / max(cop_heat(t_out, params), 0.1)
    return 0.0


def params_from_artifact(room_id: str, artifact: Dict) -> RoomParams:
    r = artifact["rooms"][room_id]
    return RoomParams(
        c_kwh_per_k=float(r["c_kwh_per_k"]),
        ua_kw_per_k=float(r["ua_kw_per_k"]),
        q_internal_kw=float(r.get("q_internal_kw", 0.0)),
        q_solar_kw_per_kwh_pv=float(r.get("q_solar_kw_per_kwh_pv", 0.0)),
        cop_factor_cool=float(r.get("cop_factor_cool", 1.0)),
        cop_factor_heat=float(r.get("cop_factor_heat", 1.0)),
        nominal_kw=float(r.get("nominal_kw", 2.0)),
        cop_nom_cool=float(r.get("cop_nom_cool", 4.0)),
        cop_nom_heat=float(r.get("cop_nom_heat", 4.0)),
    )
