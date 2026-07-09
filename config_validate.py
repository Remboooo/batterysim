"""Validatie en normalisatie van waarden uit ``config.py``."""


def apply_validated_settings(settings: dict) -> None:
    """Pas geclamped/ gevalideerde waarden toe op een settings-namespace (in-place)."""
    settings["BATTERY_MIN_SOC"] = max(0.0, min(1.0, settings["BATTERY_MIN_SOC"]))
    settings["BATTERY_MAX_SOC"] = max(0.0, min(1.0, settings["BATTERY_MAX_SOC"]))
    if settings["BATTERY_MIN_SOC"] >= settings["BATTERY_MAX_SOC"]:
        raise ValueError(
            f"BATTERY_MIN_SOC ({settings['BATTERY_MIN_SOC']}) moet kleiner zijn dan "
            f"BATTERY_MAX_SOC ({settings['BATTERY_MAX_SOC']})"
        )

    settings["BATTERY_ROUND_TRIP_EFFICIENCY"] = max(
        0.0, min(1.0, settings["BATTERY_ROUND_TRIP_EFFICIENCY"])
    )
    settings["BATTERY_DEGRADATION_PER_YEAR"] = max(
        0.0, min(1.0, settings["BATTERY_DEGRADATION_PER_YEAR"])
    )
    settings["EV_CHARGE_EFFICIENCY"] = max(0.0, min(1.0, settings["EV_CHARGE_EFFICIENCY"]))

    settings["ARBITRAGE_CHEAP_QUANTILE"] = max(
        0.0, min(1.0, settings["ARBITRAGE_CHEAP_QUANTILE"])
    )
    settings["ARBITRAGE_DISCHARGE_QUANTILE"] = max(
        0.0, min(1.0, settings["ARBITRAGE_DISCHARGE_QUANTILE"])
    )
    settings["ARBITRAGE_EXPENSIVE_QUANTILE"] = max(
        0.0, min(1.0, settings["ARBITRAGE_EXPENSIVE_QUANTILE"])
    )
    settings["ARBITRAGE_SOLAR_RESERVE_MAX_FRAC"] = max(
        0.0, min(1.0, settings["ARBITRAGE_SOLAR_RESERVE_MAX_FRAC"])
    )

    if settings["TIME_RESOLUTION_MINUTES"] not in (15, 60):
        raise ValueError(
            f"TIME_RESOLUTION_MINUTES moet 15 of 60 zijn, "
            f"niet {settings['TIME_RESOLUTION_MINUTES']}"
        )

    if settings["HA_DATA_SOURCE"] not in ("history", "statistics"):
        raise ValueError(
            f"HA_DATA_SOURCE moet 'history' of 'statistics' zijn, "
            f"niet {settings['HA_DATA_SOURCE']!r}"
        )

    if (
        settings["HA_DATA_SOURCE"] == "statistics"
        and settings["TIME_RESOLUTION_MINUTES"] != 60
    ):
        raise ValueError(
            "HA_DATA_SOURCE='statistics' vereist TIME_RESOLUTION_MINUTES=60. "
            "Long-term statistics zijn alleen op uurbasis beschikbaar voor periodes van ~1 jaar. "
            "Zet TIME_RESOLUTION_MINUTES op 60, of gebruik HA_DATA_SOURCE='history' "
            "voor kwartiersimulatie."
        )

    settings["HISTORY_COVERAGE_TOLERANCE_DAYS"] = max(
        0, int(settings["HISTORY_COVERAGE_TOLERANCE_DAYS"])
    )
    settings["HISTORY_COVERAGE_MIN_FRACTION"] = max(
        0.0, min(1.0, float(settings["HISTORY_COVERAGE_MIN_FRACTION"]))
    )
