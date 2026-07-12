"""Ventilatorstand-mapping en vermogensverdeling voor ClimaControl multi-split systemen."""

from __future__ import annotations

from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from settings import THERMAL_FAN_FRAC, THERMAL_TEMP_MODULATION_FRAC


def fan_frac_from_mode(fan_mode: Optional[str]) -> float:
    """Map ClimaControl fan_mode (auto, 1–4) naar max. modulatiefractie."""
    if fan_mode is None or (isinstance(fan_mode, float) and np.isnan(fan_mode)):
        return float(THERMAL_FAN_FRAC.get("auto", 0.70))
    key = str(fan_mode).strip().lower()
    if key in THERMAL_FAN_FRAC:
        return float(THERMAL_FAN_FRAC[key])
    return float(THERMAL_FAN_FRAC.get("auto", THERMAL_TEMP_MODULATION_FRAC))


def room_capacity_weights(rooms_cfg: Dict[str, Dict], room_ids: List[str]) -> Dict[str, float]:
    """Karakteristiek vermogen (kW) per kamer — verdeelsleutel bij gelijktijdige activiteit.

    Gebaseerd op ``nominal_kw`` (binnenunit typeplaatje) uit de roomconfig: een kamer met
    een groter nominaal vermogen trekt naar verwachting een groter deel van de gedeelde
    compressorcapaciteit wanneer meerdere kamers op hetzelfde buitensysteem tegelijk
    actief zijn. (Empirisch bleek fan-snelheid geen bruikbare verdeelsleutel — vermogen
    tijdens solo-actieve uren correleerde met de kamer, niet met de fan_mode.)
    """
    return {rid: float((rooms_cfg.get(rid) or {}).get("nominal_kw", 2.0)) for rid in room_ids}


def system_active_mask(thermal_df: pd.DataFrame, room_ids: List[str]) -> pd.DataFrame:
    """Per-kamer boolean per uur: koelt of verwarmt deze kamer (schema-gebaseerd, ``ha_replay_mode``)."""
    from thermal.controller import ha_replay_mode
    n = len(thermal_df)
    data = {}
    for rid in room_ids:
        modes = np.array([ha_replay_mode(thermal_df.iloc[i], rid) for i in range(n)])
        data[rid] = modes != "off"
    return pd.DataFrame(data, index=thermal_df.index)


def allocate_system_power(
    power_kw: pd.Series,
    active: pd.DataFrame,
    weights: Dict[str, float],
) -> pd.DataFrame:
    """Verdeel gemeten outdoor-vermogen proportioneel over gelijktijdig actieve kamers.

    ``active`` is een boolean DataFrame (kolommen = kamers op dit systeem). Het gemeten
    ``power_kw`` (totaal van de buitenunit, per uur) wordt per uur verdeeld naar rato van
    elke actieve kamer's karakteristieke gewicht; niet-actieve kamers krijgen 0. Dit
    reproduceert het waargenomen gedrag dat gedeeld vermogen minder dan additief is
    (twee kamers samen trekken minder dan de som van hun solo-vermogen) zonder een aparte
    capaciteitslimiet te hoeven modelleren — de meting zelf legt het totaal al vast.
    """
    rooms = list(active.columns)
    w = active.astype(float).mul(pd.Series({r: weights.get(r, 0.0) for r in rooms}))
    total_w = w.sum(axis=1)
    share = w.divide(total_w.replace(0.0, np.nan), axis=0)
    return share.multiply(power_kw, axis=0).fillna(0.0)


def allocate_all_rooms(
    thermal_df: pd.DataFrame,
    rooms: Dict[str, Dict],
    outdoor_systems: Dict[str, Dict],
) -> Dict[str, pd.Series]:
    """Bereken toegewezen vermogen (kW) per kamer per uur, voor elk buitensysteem."""
    from thermal.columns import hvac_power_kw

    alloc_by_room: Dict[str, pd.Series] = {}
    for sys_id, sys_cfg in outdoor_systems.items():
        sys_rooms = [r for r in sys_cfg.get("rooms", []) if r in rooms]
        if not sys_rooms:
            continue
        power_col = hvac_power_kw(sys_id)
        if power_col not in thermal_df.columns:
            continue
        power_kw = pd.to_numeric(thermal_df[power_col], errors="coerce").fillna(0.0)
        active = system_active_mask(thermal_df, sys_rooms)
        weights = room_capacity_weights(rooms, sys_rooms)
        alloc = allocate_system_power(power_kw, active, weights)
        for rid in sys_rooms:
            alloc_by_room[rid] = alloc[rid]
    return alloc_by_room
