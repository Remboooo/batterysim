"""Tijdresolutie en energie per simulatiestap."""

import config


def time_step_hours() -> float:
    """Duur van één simulatiestap in uren (1.0 bij uurprijzen, 0.25 bij kwartierprijzen)."""
    return config.TIME_RESOLUTION_MINUTES / 60.0


def energy_per_step(rate_kw: float) -> float:
    """Maximale energie (kWh) per simulatiestap bij een gegeven vermogen (kW)."""
    return rate_kw * time_step_hours()
