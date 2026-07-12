"""Kolomnamen voor thermal raw-cache (HA) en intern simulatiemodel."""

from __future__ import annotations

# --- Raw cache: waarden zoals HA ze levert (cumulatief / W / °C) ---

def raw_hvac_energy_cumulative_kwh(sys_id: str) -> str:
    return f"hvac_energy_cumulative_kwh_{sys_id}"


def raw_hvac_power_w(sys_id: str) -> str:
    return f"hvac_power_w_{sys_id}"


def raw_room_consumption_cumulative_kwh(room_id: str) -> str:
    return f"{room_id}_consumption_cumulative_kwh"


# Legacy raw-kolommen (oude cache; worden bij inladen herkend)
LEGACY_RAW_HVAC_CUM = "hvac_cum_kwh_{sys_id}"
LEGACY_RAW_HVAC_POWER = "hvac_power_{sys_id}"
LEGACY_RAW_ROOM_CONSUMPTION_CUM = "{room_id}_consumption_cum"


# --- Intern model: kWh per interval, kW gemiddeld vermogen ---

def hvac_energy_kwh(sys_id: str) -> str:
    """Elektrisch verbruik outdoor unit per simulatiestap (kWh)."""
    return f"hvac_energy_kwh_{sys_id}"


def hvac_power_kw(sys_id: str) -> str:
    """Gemiddeld elektrisch vermogen outdoor unit per stap (kW)."""
    return f"hvac_power_kw_{sys_id}"


def room_consumption_energy_kwh(room_id: str) -> str:
    """ClimaControl allocation-key per stap (kWh); geen ground-truth totaal."""
    return f"{room_id}_consumption_energy_kwh"


def room_iu_fan(room_id: str) -> str:
    """Indoor-unit ventilatorstand (0 = uit) — betrouwbare, volledig-jaar gate-signaal."""
    return f"{room_id}_iu_fan"


# Legacy model-kolommen (oude cache / oude code)
LEGACY_HVAC_ENERGY_KWH = "hvac_kwh_{sys_id}"
LEGACY_ROOM_CONSUMPTION_KWH = "{room_id}_consumption_kwh"
