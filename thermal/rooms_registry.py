"""Laad ruimteconfig uit ``thermal/rooms.py`` (gitignored) of ``config.THERMAL_ROOMS``."""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Dict, List

_ROOMS_SETUP = (
    "Kopieer thermal/rooms.example.py naar thermal/rooms.py en pas je HA-entity-namen aan."
)


def _load_rooms_module():
    try:
        from thermal import rooms as user_rooms
    except ImportError as exc:
        raise FileNotFoundError(_ROOMS_SETUP) from exc
    if not hasattr(user_rooms, "THERMAL_ROOMS"):
        raise FileNotFoundError(
            f"{_ROOMS_SETUP} (thermal/rooms.py mist THERMAL_ROOMS)"
        )
    return user_rooms


def get_thermal_rooms(config_rooms: Dict[str, Any] | None = None) -> Dict[str, Dict[str, Any]]:
    """
    Ruimtedefinities voor kalibratie/simulatie.

    Prioriteit: expliciet argument → ``config.THERMAL_ROOMS`` (indien gezet) → ``thermal/rooms.py``.
    """
    if config_rooms is not None:
        return deepcopy(config_rooms)
    try:
        from settings import THERMAL_ROOMS
        if THERMAL_ROOMS:
            return deepcopy(THERMAL_ROOMS)
    except ImportError:
        pass
    return deepcopy(_load_rooms_module().THERMAL_ROOMS)


def get_outdoor_systems() -> Dict[str, Dict[str, Any]]:
    """Outdoor-unitgroepen (multi-split) uit ``thermal/rooms.py``."""
    mod = _load_rooms_module()
    systems = getattr(mod, "OUTDOOR_SYSTEMS", None)
    if not systems:
        raise FileNotFoundError(
            f"{_ROOMS_SETUP} (thermal/rooms.py mist OUTDOOR_SYSTEMS)"
        )
    return deepcopy(systems)


def get_outdoor_temp_sensor() -> str:
    """Buitentemperatuursensor uit ``thermal/rooms.py``."""
    mod = _load_rooms_module()
    sensor = getattr(mod, "OUTDOOR_TEMP_SENSOR", None)
    if not sensor:
        raise FileNotFoundError(
            f"{_ROOMS_SETUP} (thermal/rooms.py mist OUTDOOR_TEMP_SENSOR)"
        )
    return str(sensor)


def room_ids(rooms: Dict[str, Dict[str, Any]]) -> List[str]:
    return list(rooms.keys())
