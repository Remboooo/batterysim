"""Ventilatorstand-mapping voor ClimaControl."""

from __future__ import annotations

from typing import Optional

import numpy as np

from settings import THERMAL_FAN_FRAC, THERMAL_TEMP_MODULATION_FRAC


def fan_frac_from_mode(fan_mode: Optional[str]) -> float:
    """Map ClimaControl fan_mode (auto, 1–4) naar max. modulatiefractie."""
    if fan_mode is None or (isinstance(fan_mode, float) and np.isnan(fan_mode)):
        return float(THERMAL_FAN_FRAC.get("auto", 0.70))
    key = str(fan_mode).strip().lower()
    if key in THERMAL_FAN_FRAC:
        return float(THERMAL_FAN_FRAC[key])
    return float(THERMAL_FAN_FRAC.get("auto", THERMAL_TEMP_MODULATION_FRAC))
