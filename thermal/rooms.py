"""Ruimteconfig warmtebatterij — pas aan naar je eigen HA-setup (zie rooms.example.py)."""

from __future__ import annotations

from typing import Any, Dict

from thermal.room_entities import room_key

THERMAL_ROOMS: Dict[str, Dict[str, Any]] = {
    "woonkamer": {
        "label": "Woonkamer",
        "ha_key": "woonkamer",
        "nominal_kw": 5.0,
        "cop_nom_cool": 3.70,
        "cop_nom_heat": 3.72,
        "outdoor_system": "achter",
        "precondition_margin_c": 0.5,
        "off_hysteresis_c": 1.0,
        "entities": room_key("woonkamer"),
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
        "entities": room_key("slaapkamer_groot"),
        "notes": (
            "Raam vaak open, vooral 's nachts → effectief UA veel hoger dan bij dicht raam. "
            "Uitzondering: warme zomernachten met airco aan en raam dicht."
        ),
        "ventilation_filter": {
            "enabled": True,
            "night_start": 21,
            "night_end": 8,
            "close_delta_c": 4.0,
            "night_delta_c": 7.0,
        },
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
        "entities": room_key("slaapkamer_klein"),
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
        "entities": room_key("slaapkamer_voor"),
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
        "q_solar_hint": 0.8,
        "forecast_optional": True,
        "entities": {
            **room_key("zolder"),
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

OUTDOOR_SYSTEMS: Dict[str, Dict[str, Any]] = {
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

OUTDOOR_TEMP_SENSOR = "sensor.temp_buiten"
