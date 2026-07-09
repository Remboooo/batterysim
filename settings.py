"""
Gevalideerde instellingen en helpers voor applicatiecode.

Pas alleen ``config.py`` aan (constanten). Importeer in code ``settings``, niet ``config``.
"""

from __future__ import annotations

import config as _config
from config_validate import apply_validated_settings

_public = {name: getattr(_config, name) for name in dir(_config) if name.isupper()}
globals().update(_public)
apply_validated_settings(globals())

from pricing import dynamic_export_price, dynamic_import_price
from sensors import has_current_pv, has_ev_charging, has_thermal_battery, sensor_enabled
from simulation.resolution import energy_per_step, time_step_hours
from data.energy import energy_to_kwh, sanitize_energy_kwh

__all__ = sorted(_public.keys()) + [
    "dynamic_import_price",
    "dynamic_export_price",
    "sensor_enabled",
    "has_current_pv",
    "has_ev_charging",
    "has_thermal_battery",
    "time_step_hours",
    "energy_per_step",
    "energy_to_kwh",
    "sanitize_energy_kwh",
]
