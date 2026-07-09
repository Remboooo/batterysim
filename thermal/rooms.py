"""Ruimte- en outdoor-systeemdefinities voor de warmtebatterij-module."""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Dict, List


def _cc(room: str) -> str:
    return f"climacontrol_{room}"


def _room_key(ha_key: str) -> Dict[str, str]:
    """Standaard entity-mapping voor een ruimte (ClimaControl + HA-schema)."""
    cc = _cc(ha_key)
    return {
        "schema_koeling": f"climate.{ha_key}_schema_koeling",
        "schema_verwarming": f"climate.{ha_key}_schema_verwarming",
        "klimaat": f"climate.{ha_key}_klimaat",
        "climacontrol": f"climate.{cc}_climate",
        "temperature": f"sensor.{cc}_sensor_temperature",
        "set_temperature": f"sensor.{cc}_set_temperature",
        "outdoor_temperature": f"sensor.{cc}_outdoor_temperature",
        "operating": f"sensor.{cc}_operating",
        "consumption": f"sensor.{cc}_consumption",
        "current": f"sensor.{cc}_current",
        "aanwezigheid": f"binary_sensor.{ha_key}_klimaat_aanwezigheid",
        "schema_enable": f"binary_sensor.{ha_key}_klimaat_schema_enable",
        "schema_gepauzeerd": f"binary_sensor.{ha_key}_klimaat_schema_gepauzeerd",
    }


# Standaard setup: 5 ClimaControl-binnenunits op 2 outdoor-systemen.
DEFAULT_THERMAL_ROOMS: Dict[str, Dict[str, Any]] = {
    "woonkamer": {
        "label": "Woonkamer",
        "ha_key": "woonkamer",
        "nominal_kw": 5.0,
        "cop_nom_cool": 3.70,
        "cop_nom_heat": 3.72,
        "outdoor_system": "achter",
        "precondition_margin_c": 0.5,
        "off_hysteresis_c": 1.0,
        "entities": _room_key("woonkamer"),
    },
    "slaapkamer_groot": {
        "label": "Slaapkamer groot",
        "ha_key": "slaapkamer_groot",
        "nominal_kw": 2.0,
        "cop_nom_cool": 4.55,
        "cop_nom_heat": 4.58,
        "outdoor_system": "achter",
        "precondition_margin_c": 0.5,
        "off_hysteresis_c": 1.0,
        "entities": _room_key("slaapkamer_groot"),
    },
    "slaapkamer_klein": {
        "label": "Babykamer (Joep)",
        "ha_key": "slaapkamer_klein",
        "nominal_kw": 2.0,
        "cop_nom_cool": 4.55,
        "cop_nom_heat": 4.58,
        "outdoor_system": "achter",
        "precondition_margin_c": 0.5,
        "off_hysteresis_c": 1.0,
        "entities": _room_key("slaapkamer_klein"),
    },
    "slaapkamer_voor": {
        "label": "Slaapkamer Noud",
        "ha_key": "slaapkamer_voor",
        "nominal_kw": 2.0,
        "cop_nom_cool": 4.55,
        "cop_nom_heat": 4.58,
        "outdoor_system": "voor",
        "precondition_margin_c": 0.5,
        "off_hysteresis_c": 1.0,
        "entities": _room_key("slaapkamer_voor"),
    },
    "kantoor_zolder": {
        "label": "Kantoor / zolder",
        "ha_key": "zolder",
        "nominal_kw": 2.5,
        "cop_nom_cool": 4.03,
        "cop_nom_heat": 4.32,
        "outdoor_system": "voor",
        "precondition_margin_c": 0.5,
        "off_hysteresis_c": 1.0,
        "entities": {
            **_room_key("zolder"),
            "schema_koeling": "climate.zolder_schema_koeling",
            "schema_verwarming": "climate.zolder_schema_verwarming",
            "klimaat": "climate.zolder_klimaat",
            "climacontrol": "climate.climacontrol_kantoor_zolder_climate",
            "temperature": "sensor.climacontrol_kantoor_zolder_sensor_temperature",
            "set_temperature": "sensor.climacontrol_kantoor_zolder_set_temperature",
            "outdoor_temperature": "sensor.climacontrol_kantoor_zolder_outdoor_temperature",
            "operating": "sensor.climacontrol_kantoor_zolder_operating",
            "consumption": "sensor.climacontrol_kantoor_zolder_consumption",
            "current": "sensor.climacontrol_kantoor_zolder_current",
            "aanwezigheid": "binary_sensor.zolder_klimaat_aanwezigheid",
            "schema_enable": "binary_sensor.zolder_klimaat_schema_enable",
            "schema_gepauzeerd": "binary_sensor.zolder_klimaat_schema_gepauzeerd",
        },
    },
}

DEFAULT_OUTDOOR_SYSTEMS: Dict[str, Dict[str, str]] = {
    "achter": {
        "label": "SCM60 (zuid)",
        "power": "sensor.airco_achter_totaalvermogen",
        "energy": "sensor.airco_achter_totaalverbruik",
        "max_elec_kw": 5.8,
        "rooms": ["woonkamer", "slaapkamer_groot", "slaapkamer_klein"],
    },
    "voor": {
        "label": "SCM40 (noord)",
        "power": "sensor.airco_voor_totaalvermogen",
        "energy": "sensor.airco_voor_totaalverbruik",
        "max_elec_kw": 4.0,
        "rooms": ["slaapkamer_voor", "kantoor_zolder"],
    },
}

DEFAULT_OUTDOOR_TEMP_SENSOR = "sensor.temp_buiten"


def get_thermal_rooms(config_rooms=None) -> Dict[str, Dict[str, Any]]:
    """Geef ruimtedefinities (config override of standaard)."""
    if config_rooms is None:
        try:
            from settings import THERMAL_ROOMS
            config_rooms = THERMAL_ROOMS
        except ImportError:
            config_rooms = None
    if not config_rooms:
        return deepcopy(DEFAULT_THERMAL_ROOMS)
    return deepcopy(config_rooms)


def room_ids(rooms: Dict[str, Dict[str, Any]]) -> List[str]:
    return list(rooms.keys())
