"""Dekking en geldigheid van thermal tijdreeksen (missende sensoren)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

# Kolommen die voor alle ruimtes nodig zijn om een uur te simuleren.
GLOBAL_REQUIRED = ("outdoor_temp",)


def _finite(series: pd.Series, index: pd.Index) -> pd.Series:
    if series is None:
        return pd.Series(False, index=index)
    return series.reindex(index).apply(lambda v: pd.notna(v) and np.isfinite(v))


def _room_control_columns(room_id: str) -> Tuple[str, ...]:
    """Aansturingssignalen (zonder kamertemp) voor simulatie."""
    return (
        f"{room_id}_operating",
        f"{room_id}_schema_enable",
        f"{room_id}_schema_gepauzeerd",
        f"{room_id}_aanwezigheid",
        f"{room_id}_koeling_active",
        f"{room_id}_verwarming_active",
    )


def _apply_setpoint_mask(
    thermal_df: pd.DataFrame,
    room_id: str,
    mask: pd.Series,
) -> pd.Series:
    cool_on = thermal_df.get(f"{room_id}_koeling_active", pd.Series(0, index=thermal_df.index)).astype(bool)
    heat_on = thermal_df.get(f"{room_id}_verwarming_active", pd.Series(0, index=thermal_df.index)).astype(bool)
    cool_sp = thermal_df.get(f"{room_id}_koeling_sp")
    heat_sp = thermal_df.get(f"{room_id}_verwarming_sp")
    if cool_sp is not None:
        mask &= ~cool_on | _finite(cool_sp, thermal_df.index)
    if heat_on is not None and heat_sp is not None:
        mask &= ~heat_on | _finite(heat_sp, thermal_df.index)
    return mask


def sim_step_mask(thermal_df: pd.DataFrame, room_id: str) -> pd.Series:
    """
    True = fysica mag doorrekenen (buitentemp + aansturing bekend).

    Kamertemp is niet vereist — die ontbreekt vóór ClimaControl-installatie.
    """
    mask = global_step_mask(thermal_df)
    for col in _room_control_columns(room_id):
        if col not in thermal_df.columns:
            mask &= False
        else:
            mask &= _finite(thermal_df[col], thermal_df.index)
    return _apply_setpoint_mask(thermal_df, room_id, mask)


def room_step_mask(thermal_df: pd.DataFrame, room_id: str) -> pd.Series:
    """
    True = uur telt mee voor kalibratie/validatie (volledig datapunt incl. kamertemp).
    """
    mask = sim_step_mask(thermal_df, room_id)
    col = f"{room_id}_temp"
    if col not in thermal_df.columns:
        mask &= False
    else:
        mask &= _finite(thermal_df[col], thermal_df.index)
    return mask


def global_step_mask(thermal_df: pd.DataFrame) -> pd.Series:
    """True = buitenmodel mag draaien (buitentemp bekend)."""
    mask = pd.Series(True, index=thermal_df.index)
    for col in GLOBAL_REQUIRED:
        if col not in thermal_df.columns:
            mask &= False
        else:
            mask &= _finite(thermal_df[col], thermal_df.index)
    return mask


def all_rooms_step_mask(thermal_df: pd.DataFrame, room_ids: List[str]) -> pd.Series:
    """Uren waar elke ruimte een volledig geldig datapunt heeft."""
    mask = global_step_mask(thermal_df)
    for rid in room_ids:
        mask &= room_step_mask(thermal_df, rid)
    return mask


def mask_stats(mask: pd.Series) -> Dict[str, Any]:
    n = int(mask.sum()) if len(mask) else 0
    total = len(mask)
    return {
        "n": n,
        "ignored": total - n,
        "frac": float(n / total) if total else 0.0,
    }


def column_coverage(thermal_df: pd.DataFrame, col: str) -> Optional[Dict[str, Any]]:
    if col not in thermal_df.columns or len(thermal_df) == 0:
        return None
    s = thermal_df[col]
    finite = s.apply(lambda v: pd.notna(v) and (not isinstance(v, (float, np.floating)) or np.isfinite(v)))
    first = s[finite].index[0] if finite.any() else None
    last = s[finite].index[-1] if finite.any() else None
    return {
        "coverage": float(finite.mean()),
        "first": pd.Timestamp(first).strftime("%d-%m-%Y %H:%M") if first is not None else None,
        "last": pd.Timestamp(last).strftime("%d-%m-%Y %H:%M") if last is not None else None,
    }


def build_coverage_report(
    thermal_df: pd.DataFrame,
    room_ids: List[str],
    *,
    room_labels: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Overzicht voor JSON/HTML: welke sensoren missen, per ruimte en globaal."""
    room_labels = room_labels or {}
    total = len(thermal_df)
    global_mask = global_step_mask(thermal_df)
    all_mask = all_rooms_step_mask(thermal_df, room_ids) if room_ids else global_mask

    global_cols = {col: column_coverage(thermal_df, col) for col in GLOBAL_REQUIRED}
    rooms_report: Dict[str, Any] = {}
    for rid in room_ids:
        rmask = room_step_mask(thermal_df, rid)
        cols = {
            "temp": column_coverage(thermal_df, f"{rid}_temp"),
            "operating": column_coverage(thermal_df, f"{rid}_operating"),
            "koeling_sp": column_coverage(thermal_df, f"{rid}_koeling_sp"),
            "verwarming_sp": column_coverage(thermal_df, f"{rid}_verwarming_sp"),
        }
        rooms_report[rid] = {
            "label": room_labels.get(rid, rid),
            "columns": {k: v for k, v in cols.items() if v is not None},
            "valid_steps": mask_stats(rmask),
        }

    return {
        "total_steps": total,
        "global": {
            "columns": {k: v for k, v in global_cols.items() if v is not None},
            "valid_steps": mask_stats(global_mask),
        },
        "all_rooms_valid": mask_stats(all_mask),
        "rooms": rooms_report,
    }


def overlap_valid_bounds(
    thermal_df: pd.DataFrame,
    room_ids: List[str],
) -> Tuple[Optional[pd.Timestamp], Optional[pd.Timestamp]]:
    """Eerste/laatste uur waar alle vereiste data voor de ruimte(s) beschikbaar is."""
    if not room_ids:
        mask = global_step_mask(thermal_df)
    elif len(room_ids) == 1:
        mask = room_step_mask(thermal_df, room_ids[0])
    else:
        mask = all_rooms_step_mask(thermal_df, room_ids)
    if not mask.any():
        return None, None
    idx = mask[mask].index
    return idx[0], idx[-1]
