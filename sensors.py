"""Hulpfuncties rond Home Assistant-sensorconfiguratie."""

from typing import Optional, Union

import config


def sensor_enabled(entity_id: Optional[Union[str, object]]) -> bool:
    """True als een HA-entity-ID is ingevuld (niet None/leeg)."""
    if entity_id is None:
        return False
    return bool(str(entity_id).strip())


def has_current_pv() -> bool:
    """True als er gemeten PV is: sensor ingevuld én PV_CURRENT_WP > 0."""
    return sensor_enabled(config.PV_PRODUCTION_SENSOR) and float(config.PV_CURRENT_WP or 0) > 0


def has_ev_charging() -> bool:
    """True als EV-laden wordt meegenomen in de simulatie."""
    return sensor_enabled(config.EV_CHARGING_SENSOR)


def has_thermal_battery() -> bool:
    """True als de warmtebatterij-module actief is."""
    return bool(config.ENABLE_THERMAL_BATTERY)
