"""HA-baseline modus-inferentie (gebruikt door kalibratie en validatie)."""

from __future__ import annotations

import pandas as pd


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
