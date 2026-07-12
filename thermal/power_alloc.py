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


def operating_mask(thermal_df: pd.DataFrame, room_ids: List[str]) -> pd.DataFrame:
    """Per-kamer boolean per uur: ``{room}_operating`` (compressor bevestigd op deze kamer).

    Betrouwbaarste signaal wanneer aanwezig, maar pas sinds 2026-04-16 geïntroduceerd —
    dekt dus maar een deel van een kalibratiejaar. Ontbrekende data valt terug op 0
    (niet onderscheiden van "bevestigd niet actief"): overal waar dit gebruikt wordt,
    leidt "geen signaal" toch al tot dezelfde fallback als "signaal zegt inactief", dus
    dat is geen probleem — zie ``combined_active_mask``.
    """
    return pd.DataFrame(
        {rid: thermal_df.get(f"{rid}_operating", 0).fillna(0).astype(bool) for rid in room_ids},
        index=thermal_df.index,
    )


def iu_fan_active_mask(thermal_df: pd.DataFrame, room_ids: List[str]) -> pd.DataFrame:
    """Per-kamer boolean per uur: indoor-unit ventilatorstand > 0.

    Dekt de volledige bruikbare periode (sinds installatie, ~gelijk met de eerste
    kamertemp-metingen) — in tegenstelling tot ``operating`` (pas sinds 2026-04-16).
    Gevalideerd tegen ruwe HA-geschiedenis: valt exact op 0 tijdens een onafhankelijk
    bevestigd nul-vermogen-uur. De concrete ventilatorstand (1–5+) bleek geen bruikbare
    verdeelsleutel tussen gelijktijdig actieve kamers (ruis/vertraging bij minuutresolutie,
    zie thermal/ROADMAP.md) — hier alleen gebruikt als aan/uit-gate, niet als gewicht.
    """
    from thermal.columns import room_iu_fan
    return pd.DataFrame(
        {rid: pd.to_numeric(thermal_df.get(room_iu_fan(rid), 0.0), errors="coerce").fillna(0.0) > 0
         for rid in room_ids},
        index=thermal_df.index,
    )


def combined_active_mask(
    schema_active: pd.DataFrame,
    iu_fan_active: pd.DataFrame,
    operating: pd.DataFrame,
) -> pd.DataFrame:
    """Verdeelpool per uur: ``operating`` > ``iu_fan`` > schema, in aflopende betrouwbaarheid.

    Alle drie geven "geen enkele kamer actief" terug wanneer ze zelf geen data hebben voor
    die periode (zie hun eigen docstrings) — dus deze cascade degradeert vanzelf netjes:
    - 2026-04-16 en later: ``operating`` beschikbaar, meest precies (compressor bevestigd).
    - installatiedatum t/m 2026-04-15: alleen ``iu_fan``, dekt bijna het hele jaar.
    - schema-only: puur als er ook geen ``iu_fan``-data is (bv. vóór installatie).
    Schema alleen ("een band is gepland") wordt nooit als "actief" bevestigd zodra er een
    beter signaal is — schema-actief-maar-idle (setpoint al bereikt) is precies het geval
    dat dit voorkomt.
    """
    any_fan = iu_fan_active.any(axis=1)
    any_operating = operating.any(axis=1)
    combined = schema_active.copy()
    combined.loc[any_fan] = iu_fan_active.loc[any_fan]
    combined.loc[any_operating] = operating.loc[any_operating]
    return combined.astype(bool)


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
        schema_active = system_active_mask(thermal_df, sys_rooms)
        iu_fan_active = iu_fan_active_mask(thermal_df, sys_rooms)
        operating = operating_mask(thermal_df, sys_rooms)
        active = combined_active_mask(schema_active, iu_fan_active, operating)
        weights = room_capacity_weights(rooms, sys_rooms)
        alloc = allocate_system_power(power_kw, active, weights)
        for rid in sys_rooms:
            alloc_by_room[rid] = alloc[rid]
    return alloc_by_room
