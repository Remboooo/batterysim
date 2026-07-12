"""Helpers voor ClimaControl entity-namen (geen gebruikersconfig)."""

from __future__ import annotations

from typing import Dict


def climacontrol_prefix(ha_key: str) -> str:
    """HA-prefix voor ClimaControl-entities, bv. ``woonkamer`` → ``climacontrol_woonkamer``."""
    return f"climacontrol_{ha_key}"


def room_key(ha_key: str) -> Dict[str, str]:
    """
    Standaard entity-mapping voor een ruimte met ClimaControl + HA-schema.

    ``ha_key`` is de korte naam in je HA-entities (bv. ``woonkamer``,
    ``slaapkamer_groot``). Als je afwijkende entity-namen hebt (bv. zolder /
    kantoor_zolder), overschrijf losse velden in ``entities`` handmatig.
    """
    cc = climacontrol_prefix(ha_key)
    return {
        "schema_koeling": f"climate.{ha_key}_schema_koeling",
        "schema_verwarming": f"climate.{ha_key}_schema_verwarming",
        "klimaat": f"climate.{ha_key}_klimaat",
        "climacontrol": f"climate.{cc}_climate",
        "temperature": f"sensor.{cc}_sensor_temperature",
        "set_temperature": f"sensor.{cc}_set_temperature",
        "outdoor_temperature": f"sensor.{cc}_outdoor_temperature",
        "operating": f"sensor.{cc}_operating",
        "iu_fan": f"sensor.{cc}_iu_fan",
        "consumption": f"sensor.{cc}_consumption",
        "current": f"sensor.{cc}_current",
        "aanwezigheid": f"binary_sensor.{ha_key}_klimaat_aanwezigheid",
        "schema_enable": f"binary_sensor.{ha_key}_klimaat_schema_enable",
        "schema_gepauzeerd": f"binary_sensor.{ha_key}_klimaat_schema_gepauzeerd",
    }
