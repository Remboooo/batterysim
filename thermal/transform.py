"""Raw HA-cache → intern thermal datamodel (kWh / kW)."""

from __future__ import annotations

import logging
from typing import Dict, Optional

import pandas as pd

from settings import TIME_RESOLUTION_MINUTES
from thermal.columns import (
    LEGACY_HVAC_ENERGY_KWH,
    LEGACY_RAW_HVAC_CUM,
    LEGACY_RAW_HVAC_POWER,
    LEGACY_RAW_ROOM_CONSUMPTION_CUM,
    LEGACY_ROOM_CONSUMPTION_KWH,
    hvac_energy_kwh,
    hvac_power_kw,
    raw_hvac_energy_cumulative_kwh,
    raw_hvac_power_w,
    raw_room_consumption_cumulative_kwh,
    room_consumption_energy_kwh,
)
from thermal.energy import (
    cumulative_to_interval_kwh,
    integrate_power_kw_to_kwh,
    repair_legacy_interval_kwh,
    watts_to_kw,
    wh_to_kwh,
)
from thermal.power_alloc import fan_frac_from_mode

logger = logging.getLogger(__name__)


def _align_series(
    s: pd.Series,
    target_index: pd.DatetimeIndex,
    *,
    bfill: bool = False,
) -> pd.Series:
    if s is None or s.empty:
        return pd.Series(np.nan, index=target_index)
    idx = pd.DatetimeIndex(pd.to_datetime(s.index))
    if idx.tz is None:
        idx = idx.tz_localize("Europe/Amsterdam")
    else:
        idx = idx.tz_convert("Europe/Amsterdam")
    s = pd.Series(s.to_numpy(), index=idx)
    s = s[~s.index.duplicated(keep="last")]
    out = s.reindex(target_index).ffill()
    if bfill:
        out = out.bfill()
    return out


def _finalize_outdoor_temp(frame: pd.DataFrame) -> None:
    """Vul ontbrekende buitentemp aan via ClimaControl outdoor-sensoren."""
    if "outdoor_temp" not in frame.columns:
        return
    main = frame["outdoor_temp"]
    if main.notna().sum() > len(main) * 0.5:
        return
    unit_cols = [c for c in frame.columns if c.endswith("_unit_outdoor_temp")]
    if not unit_cols:
        return
    fallback = frame[unit_cols].median(axis=1, skipna=True)
    frame["outdoor_temp"] = main.fillna(fallback)
    filled = int(frame["outdoor_temp"].notna().sum())
    logger.info("Buitentemp aangevuld via unit-sensoren (%d/%d stappen)", filled, len(frame))


def align_raw_frame(raw: pd.DataFrame, target_index: pd.DatetimeIndex) -> pd.DataFrame:
    """Lijn gecachte raw HA-data uit op het simulatieraster (geen eenheidsconversie)."""
    if raw is None or raw.empty:
        return pd.DataFrame(index=target_index)
    data: Dict[str, pd.Series] = {}
    cumulative_suffixes = (
        "_energy_cumulative_kwh_",
        "_consumption_cumulative_kwh",
        "_cum_kwh_",
        "_consumption_cum",
    )
    for col in raw.columns:
        s = _align_series(raw[col], target_index, bfill=(col == "outdoor_temp"))
        if any(part in col for part in cumulative_suffixes):
            # Geen ffill: sparse cumulatieve standen blijven zichtbaar voor gap-aware diff.
            data[col] = s
        elif col.endswith("_fan_mode"):
            data[col] = s.fillna("auto").astype(str)
        elif col.endswith("_active") or col.endswith(
            ("_operating", "_aanwezigheid", "_schema_enable", "_schema_gepauzeerd")
        ):
            data[col] = s.fillna(0).astype(int)
        elif col.endswith("_temp") or col.endswith("_sp") or col == "outdoor_temp":
            data[col] = s
        elif col.startswith("hvac_power"):
            data[col] = s.fillna(0.0)
        else:
            data[col] = s
    frame = pd.DataFrame(data, index=target_index)
    return frame


def _resolve_raw_cumulative(
    frame: pd.DataFrame,
    *,
    new_col: str,
    legacy_cum_col: str,
) -> Optional[pd.Series]:
    if new_col in frame.columns:
        return frame[new_col]
    if legacy_cum_col in frame.columns:
        return frame[legacy_cum_col]
    return None


def _resolve_raw_power_w(frame: pd.DataFrame, sys_id: str) -> Optional[pd.Series]:
    new_col = raw_hvac_power_w(sys_id)
    legacy_col = LEGACY_RAW_HVAC_POWER.format(sys_id=sys_id)
    if new_col in frame.columns:
        return frame[new_col]
    if legacy_col in frame.columns:
        return frame[legacy_col]
    return None


def build_model_frame(
    raw: pd.DataFrame,
    target_index: pd.DatetimeIndex,
    *,
    outdoor_systems: Dict,
    rooms: Dict,
) -> pd.DataFrame:
    """
    Zet uitgelijnde raw HA-data om naar het interne datamodel.

    Intern model:
      - energie per interval: kWh (``hvac_energy_kwh_*``, ``*_consumption_energy_kwh``)
      - vermogen per interval: kW (``hvac_power_kw_*``)
    """
    aligned = align_raw_frame(raw, target_index)
    if aligned.empty:
        return pd.DataFrame(index=target_index)

    dt_h = TIME_RESOLUTION_MINUTES / 60.0
    model = aligned.copy()

    for sys_id, sys_cfg in outdoor_systems.items():
        max_kwh = float(sys_cfg.get("max_elec_kw", 8) or 8) * 1.5
        e_col = hvac_energy_kwh(sys_id)
        p_col = hvac_power_kw(sys_id)

        cum = _resolve_raw_cumulative(
            model,
            new_col=raw_hvac_energy_cumulative_kwh(sys_id),
            legacy_cum_col=LEGACY_RAW_HVAC_CUM.format(sys_id=sys_id),
        )
        legacy_interval = LEGACY_HVAC_ENERGY_KWH.format(sys_id=sys_id)

        power_w = _resolve_raw_power_w(model, sys_id)
        if power_w is not None:
            model[p_col] = watts_to_kw(power_w)
        else:
            model[p_col] = pd.Series(0.0, index=model.index)

        e_from_power = integrate_power_kw_to_kwh(model[p_col], dt_h)
        e_from_cum = None
        if cum is not None:
            cum_kwh = wh_to_kwh(cum)
            e_from_cum = cumulative_to_interval_kwh(cum_kwh, model.index, max_kwh=max_kwh)

        if (model[p_col].fillna(0) > 0).any():
            model[e_col] = e_from_power
        elif e_from_cum is not None:
            model[e_col] = e_from_cum
        else:
            model[e_col] = 0.0

        if legacy_interval in model.columns and model[e_col].fillna(0).sum() <= 0:
            model[e_col] = repair_legacy_interval_kwh(model[legacy_interval], max_kwh=max_kwh)

        for drop_col in (
            raw_hvac_energy_cumulative_kwh(sys_id),
            LEGACY_RAW_HVAC_CUM.format(sys_id=sys_id),
            LEGACY_HVAC_ENERGY_KWH.format(sys_id=sys_id),
            raw_hvac_power_w(sys_id),
            LEGACY_RAW_HVAC_POWER.format(sys_id=sys_id),
        ):
            if drop_col in model.columns:
                model = model.drop(columns=[drop_col])

    for room_id in rooms:
        alloc_col = room_consumption_energy_kwh(room_id)
        cum = _resolve_raw_cumulative(
            model,
            new_col=raw_room_consumption_cumulative_kwh(room_id),
            legacy_cum_col=LEGACY_RAW_ROOM_CONSUMPTION_CUM.format(room_id=room_id),
        )
        legacy_interval = LEGACY_ROOM_CONSUMPTION_KWH.format(room_id=room_id)
        max_kwh = 0.6
        if cum is not None:
            model[alloc_col] = cumulative_to_interval_kwh(cum, model.index, max_kwh=max_kwh)
        elif legacy_interval in model.columns:
            model[alloc_col] = repair_legacy_interval_kwh(model[legacy_interval], max_kwh=max_kwh)
        else:
            model[alloc_col] = 0.0

        fan_col = f"{room_id}_fan_mode"
        if fan_col in model.columns:
            model[f"{room_id}_fan_frac"] = model[fan_col].map(fan_frac_from_mode).astype(float)
        elif f"{room_id}_fan_frac" not in model.columns:
            model[f"{room_id}_fan_frac"] = fan_frac_from_mode("auto")

        for drop_col in (
            raw_room_consumption_cumulative_kwh(room_id),
            LEGACY_RAW_ROOM_CONSUMPTION_CUM.format(room_id=room_id),
            legacy_interval,
        ):
            if drop_col in model.columns:
                model = model.drop(columns=[drop_col])

    _finalize_outdoor_temp(model)
    return model
