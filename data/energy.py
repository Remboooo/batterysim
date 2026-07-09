"""Hulpfuncties voor energiewaarden uit meetdata."""

from __future__ import annotations

import numpy as np
import pandas as pd


def energy_to_kwh(interval_delta, factor: float = 1000):
    """Zet energie-delta per interval uit HA om naar kWh.

    ``interval_delta`` komt uit de diff van een cumulatieve dagteller.
    ``factor``: 1000 als de teller in kWh staat, 1 als de teller in Wh staat.
    Werkt met floats, numpy-arrays en pandas-Series.
    """
    return interval_delta * float(factor) / 1000.0


def sanitize_energy_kwh(values, clip_negative: bool = True):
    """Vervang NaN/inf in energiewaarden door 0; optioneel negatieve waarden naar 0."""
    if hasattr(values, "to_numpy"):
        arr = values.to_numpy(dtype=float, copy=True)
        index = values.index
        name = values.name
    else:
        arr = np.asarray(values, dtype=float)
        index = name = None
    cleaned = np.where(np.isfinite(arr), arr, 0.0)
    if clip_negative:
        cleaned = np.maximum(cleaned, 0.0)
    if index is not None:
        return pd.Series(cleaned, index=index, name=name)
    return cleaned
