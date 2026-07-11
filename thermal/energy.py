"""Eenheden en omrekeningen voor thermal energie/vermogen."""

from __future__ import annotations

import logging

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)


def watts_to_kw(power_w: pd.Series) -> pd.Series:
    return pd.to_numeric(power_w, errors="coerce").fillna(0.0) / 1000.0


def wh_to_kwh(values: pd.Series) -> pd.Series:
    """HA energy integrators often report cumulative Wh."""
    return pd.to_numeric(values, errors="coerce") / 1000.0


def cumulative_to_interval_kwh(
    cumulative_kwh: pd.Series,
    grid: pd.DatetimeIndex,
    *,
    max_kwh: float,
) -> pd.Series:
    """
    Zet cumulatieve teller om naar kWh per interval op ``grid``.

    Bij sparse HA-updates wordt een tellerstijging **verspreid** over alle uren
    sinds de vorige stand (niet in één uur gepropt — dat veroorzaakte 10k+ spikes).
    """
    if cumulative_kwh is None or cumulative_kwh.empty:
        return pd.Series(0.0, index=grid)
    raw = pd.to_numeric(cumulative_kwh, errors="coerce").reindex(grid)
    if raw.notna().sum() == 0:
        return pd.Series(0.0, index=grid)

    filled = raw.ffill()
    out = pd.Series(0.0, index=grid, dtype=float)
    n = len(grid)
    if n == 0:
        return out

    change_idx = [0]
    for i in range(1, n):
        if pd.notna(raw.iloc[i]) or (
            pd.notna(filled.iloc[i])
            and pd.notna(filled.iloc[i - 1])
            and filled.iloc[i] != filled.iloc[i - 1]
        ):
            change_idx.append(i)

    if len(change_idx) < 2:
        return out

    n_spread = 0
    n_capped = 0
    for j in range(1, len(change_idx)):
        i0 = change_idx[j - 1]
        i1 = change_idx[j]
        prev_val = filled.iloc[i0]
        val = filled.iloc[i1]
        if pd.isna(prev_val) or pd.isna(val):
            continue
        delta = float(val - prev_val)
        if delta < 0:
            delta = float(val) if val <= max_kwh else 0.0
        n_hours = max(i1 - i0, 1)
        per_hour = delta / n_hours
        if per_hour > max_kwh:
            n_capped += 1
            per_hour = 0.0
        if per_hour > 0:
            out.iloc[i0 + 1 : i1 + 1] = per_hour
            n_spread += 1

    if n_capped > 0 and n_capped >= 50:
        logger.debug(
            "Cumulatief→interval: %d grote sprongen gecapped (max %.1f kWh/uur)",
            n_capped,
            max_kwh,
        )
    return out.clip(lower=0.0, upper=max_kwh)


def integrate_power_kw_to_kwh(power_kw: pd.Series, dt_h: float) -> pd.Series:
    """Integreer gemiddeld vermogen (kW) naar energie (kWh) per interval."""
    return pd.to_numeric(power_kw, errors="coerce").fillna(0.0) * dt_h


def _cap_interval_kwh(interval_kwh: pd.Series, *, max_kwh: float) -> pd.Series:
    out = pd.to_numeric(interval_kwh, errors="coerce").fillna(0.0)
    absurd = out > max_kwh
    if not absurd.any():
        return out.clip(lower=0.0, upper=max_kwh)
    if float(absurd.mean()) > 0.5:
        logger.warning(
            "Interval-kWh grotendeels ongeldig (max=%.0f > %.1f) — uren genegeerd",
            float(out.max()),
            max_kwh,
        )
    else:
        logger.warning(
            "Filter %d interval-kWh spikes > %.1f (max gezien %.2f)",
            int(absurd.sum()),
            max_kwh,
            float(out.max()),
        )
    return out.where(~absurd, 0.0).clip(lower=0.0, upper=max_kwh)


def repair_legacy_interval_kwh(interval_kwh: pd.Series, *, max_kwh: float) -> pd.Series:
    """Herstel oude cache waar cumulatieve teller per ongeluk als interval-kWh stond."""
    out = pd.to_numeric(interval_kwh, errors="coerce")
    if out.empty or not np.isfinite(out.max()):
        return pd.Series(0.0, index=interval_kwh.index)
    if float(out.max()) > max(max_kwh * 3, 20.0):
        logger.warning(
            "Legacy kWh-kolom lijkt cumulatief (max=%.0f) — opnieuw differentiëren",
            float(out.max()),
        )
        out = cumulative_to_interval_kwh(out, out.index, max_kwh=max_kwh)
    return _cap_interval_kwh(out, max_kwh=max_kwh)
