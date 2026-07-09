"""HA-data ophalen voor de warmtebatterij-module."""

from __future__ import annotations

import logging
import time
from contextlib import nullcontext
from datetime import datetime
from typing import Callable, Dict, List, Optional

import numpy as np
import pandas as pd
import requests
from authconfig import HA_URL, HA_TOKEN
from thermal.progress import ThermalFetchProgress
from settings import TIME_RESOLUTION_MINUTES
from data.loader import DataFetchError, DataLoader, HA_RESAMPLE_RULE
from thermal.artifacts import config_hash
from thermal.rooms import DEFAULT_OUTDOOR_SYSTEMS, DEFAULT_OUTDOOR_TEMP_SENSOR, get_thermal_rooms

logger = logging.getLogger(__name__)

CLIMATE_ACTIVE = {"cool", "heat", "auto", "dry", "fan_only"}
HA_CHUNK_DAYS = 10

ChunkCallback = Callable[[], None]


def _resample_rule() -> str:
    return "1h" if TIME_RESOLUTION_MINUTES == 60 else HA_RESAMPLE_RULE


def _chunk_count(start: pd.Timestamp, end: pd.Timestamp, chunk_days: int = HA_CHUNK_DAYS) -> int:
    span_days = max((end - start).total_seconds() / 86400.0, 0.0)
    return max(1, int(np.ceil(span_days / chunk_days)))


def _reference_index(start_date: datetime, end_date: datetime, rule: str) -> pd.DatetimeIndex:
    """Uniform simulatieraster voor gecachte thermal-raw data."""
    freq = "1h" if rule == "1h" else "15min"
    start = pd.Timestamp(start_date)
    end = pd.Timestamp(end_date)
    if start.tz is None:
        start = start.tz_localize("Europe/Amsterdam")
    else:
        start = start.tz_convert("Europe/Amsterdam")
    if end.tz is None:
        end = end.tz_localize("Europe/Amsterdam")
    else:
        end = end.tz_convert("Europe/Amsterdam")
    return pd.date_range(start.floor(freq), end, freq=freq, tz="Europe/Amsterdam", inclusive="left")


def _thermal_cache_type(
    rooms: Dict,
    outdoor_systems: Dict,
    *,
    rule: Optional[str] = None,
) -> str:
    """Cache-sleutel; wijzigt bij andere ruimte-/sensorconfig."""
    rule = rule or _resample_rule()
    return f"thermal_{rule}_{config_hash(rooms, outdoor_systems)}"


def _count_thermal_entities(rooms: Dict, outdoor_systems: Dict) -> int:
    """Aantal HA-entities in één thermal fetch."""
    per_room = 1 + 5 + 2  # temp + bools + current + schema koeling/verwarming
    return 1 + len(outdoor_systems) + len(rooms) * per_room


def _total_ha_requests(start_date: datetime, end_date: datetime, rooms: Dict, outdoor_systems: Dict) -> int:
    n_chunks = _chunk_count(pd.Timestamp(start_date), pd.Timestamp(end_date))
    return _count_thermal_entities(rooms, outdoor_systems) * n_chunks


def _align_series(s: pd.Series, target_index: pd.DatetimeIndex, *, bfill: bool = False) -> pd.Series:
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


def _finalize_outdoor_temp(data: Dict[str, pd.Series]) -> None:
    """Vul ontbrekende buitentemp aan via ClimaControl outdoor-sensoren."""
    main = data.get("outdoor_temp")
    if main is not None and main.notna().sum() > len(main) * 0.5:
        return
    unit_cols = [k for k in data if k.endswith("_unit_outdoor_temp")]
    if not unit_cols:
        return
    stack = pd.concat([data[c] for c in unit_cols], axis=1)
    fallback = stack.median(axis=1, skipna=True)
    if main is None or main.isna().all():
        data["outdoor_temp"] = fallback
    else:
        data["outdoor_temp"] = main.fillna(fallback)
    filled = int(data["outdoor_temp"].notna().sum())
    logger.info("Buitentemp aangevuld via unit-sensoren (%d/%d stappen)", filled, len(fallback))


def fetch_ha_numeric_series(
    entity_id: str,
    start_date: datetime,
    end_date: datetime,
    *,
    resample_rule: str = HA_RESAMPLE_RULE,
    agg: str = "mean",
    on_chunk: Optional[ChunkCallback] = None,
) -> pd.Series:
    """Haal numerieke sensorhistorie op (temperatuur, vermogen, stroom)."""
    headers = {"Authorization": f"Bearer {HA_TOKEN}", "content-type": "application/json"}
    start = pd.to_datetime(start_date)
    end = pd.to_datetime(end_date)
    parts: List[pd.Series] = []
    current = start
    while current < end:
        chunk_end = min(current + pd.Timedelta(days=HA_CHUNK_DAYS), end)
        url = (
            f"{HA_URL}/api/history/period/{current.isoformat()}?"
            f"filter_entity_id={entity_id}&end_time={chunk_end.isoformat()}&minimal_response=1"
        )
        try:
            response = requests.get(url, headers=headers, timeout=60)
            response.raise_for_status()
            payload = response.json()
            if payload and payload[0]:
                df = pd.DataFrame(payload[0])
                df["last_changed"] = pd.to_datetime(df["last_changed"], format="ISO8601")
                df.set_index("last_changed", inplace=True)
                df["state"] = pd.to_numeric(df["state"], errors="coerce")
                parts.append(df["state"])
        except requests.RequestException as e:
            raise DataFetchError(f"Fout bij ophalen numerieke data voor {entity_id}: {e}") from e
        if on_chunk is not None:
            on_chunk()
        current = chunk_end

    if not parts:
        return pd.Series(dtype=float)
    s = pd.concat(parts)
    s = s[~s.index.duplicated(keep="last")].sort_index()
    if agg == "mean":
        return s.resample(resample_rule).mean()
    if agg == "last":
        return s.resample(resample_rule).last().ffill()
    raise ValueError(f"Onbekende agg: {agg}")


def fetch_ha_climate_setpoint(
    entity_id: str,
    start_date: datetime,
    end_date: datetime,
    *,
    resample_rule: str = HA_RESAMPLE_RULE,
    on_chunk: Optional[ChunkCallback] = None,
) -> tuple[pd.Series, pd.Series]:
    """Haal climate setpoint (attributes.temperature) en modus uit HA history."""
    headers = {"Authorization": f"Bearer {HA_TOKEN}", "content-type": "application/json"}
    start = pd.to_datetime(start_date)
    end = pd.to_datetime(end_date)
    times: List[pd.Timestamp] = []
    setpoints: List[float] = []
    modes: List[str] = []
    current = start
    while current < end:
        chunk_end = min(current + pd.Timedelta(days=HA_CHUNK_DAYS), end)
        url = (
            f"{HA_URL}/api/history/period/{current.isoformat()}?"
            f"filter_entity_id={entity_id}&end_time={chunk_end.isoformat()}"
        )
        try:
            response = requests.get(url, headers=headers, timeout=60)
            response.raise_for_status()
            payload = response.json()
            if payload and payload[0]:
                for row in payload[0]:
                    ts = pd.to_datetime(row["last_changed"], format="ISO8601")
                    attrs = row.get("attributes") or {}
                    temp = attrs.get("temperature")
                    try:
                        sp = float(temp) if temp is not None else np.nan
                    except (TypeError, ValueError):
                        sp = np.nan
                    times.append(ts)
                    setpoints.append(sp)
                    modes.append(str(row.get("state", "off")).lower())
        except requests.RequestException as e:
            raise DataFetchError(f"Fout bij ophalen climate data voor {entity_id}: {e}") from e
        if on_chunk is not None:
            on_chunk()
        current = chunk_end

    if not times:
        return pd.Series(dtype=float), pd.Series(dtype=object)

    sp_s = pd.Series(setpoints, index=pd.DatetimeIndex(times)).sort_index()
    sp_s = sp_s[~sp_s.index.duplicated(keep="last")]
    mode_s = pd.Series(modes, index=pd.DatetimeIndex(times)).sort_index()
    mode_s = mode_s[~mode_s.index.duplicated(keep="last")]
    sp_r = sp_s.resample(resample_rule).last().ffill()
    mode_r = mode_s.resample(resample_rule).last().ffill()
    return sp_r, mode_r


def _fetch_bool_series(
    entity_id: str,
    start_date: datetime,
    end_date: datetime,
    *,
    on_chunk: Optional[ChunkCallback] = None,
) -> pd.Series:
    """Binary/status sensor via HA history (zelfde chunking als DataLoader)."""
    headers = {"Authorization": f"Bearer {HA_TOKEN}", "content-type": "application/json"}
    start = pd.to_datetime(start_date)
    end = pd.to_datetime(end_date)
    parts: List[pd.Series] = []
    current = start
    while current < end:
        chunk_end = min(current + pd.Timedelta(days=HA_CHUNK_DAYS), end)
        url = (
            f"{HA_URL}/api/history/period/{current.isoformat()}?"
            f"filter_entity_id={entity_id}&end_time={chunk_end.isoformat()}&minimal_response=1"
        )
        try:
            response = requests.get(url, headers=headers, timeout=30)
            response.raise_for_status()
            payload = response.json()
            if payload and payload[0]:
                df = pd.DataFrame(payload[0])
                df["last_changed"] = pd.to_datetime(df["last_changed"], format="ISO8601")
                df.set_index("last_changed", inplace=True)
                parts.append(df["state"].astype(str))
        except requests.RequestException as e:
            raise DataFetchError(f"Fout bij ophalen status voor {entity_id}: {e}") from e
        if on_chunk is not None:
            on_chunk()
        current = chunk_end

    if not parts:
        return pd.Series(dtype=object)
    s = pd.concat(parts)
    s = s[~s.index.duplicated(keep="last")].sort_index()
    return s.resample(HA_RESAMPLE_RULE).last().ffill()


def integrate_power_to_kwh(power_w: pd.Series, rule: str = HA_RESAMPLE_RULE) -> pd.Series:
    """Integreer momentaan vermogen (W) naar kWh per interval."""
    if power_w is None or power_w.empty:
        return pd.Series(dtype=float)
    s = power_w.sort_index()
    s = s[~s.index.duplicated(keep="last")]
    s = s.fillna(0.0)
    if rule == "1h":
        freq = "1h"
    else:
        freq = "15min"
    idx = pd.DatetimeIndex(pd.to_datetime(s.index))
    if idx.tz is None:
        idx = idx.tz_localize("Europe/Amsterdam")
    else:
        idx = idx.tz_convert("Europe/Amsterdam")
    s.index = idx
    grid = pd.date_range(s.index.min(), s.index.max(), freq=freq, tz="Europe/Amsterdam")
    s = s.reindex(grid).ffill().fillna(0.0)
    dt_h = pd.Timedelta(freq).total_seconds() / 3600.0
    return (s * dt_h / 1000.0).rename("kwh")


def _fetch_thermal_raw(
    loader: DataLoader,
    start_date: datetime,
    end_date: datetime,
    *,
    rooms: Dict,
    outdoor_systems: Dict,
    rule: str,
    ref_index: pd.DatetimeIndex,
    progress: Optional[ThermalFetchProgress] = None,
) -> pd.DataFrame:
    """Haal alle thermal-kolommen op uit HA (zonder simulatie-index)."""
    del loader  # bool-fetch loopt lokaal voor tqdm-voortgang
    data: Dict[str, pd.Series] = {}

    def tick(label: str) -> ChunkCallback:
        if progress is None:
            return lambda: None
        return lambda: progress.tick(label)

    entity = DEFAULT_OUTDOOR_TEMP_SENSOR
    try:
        tout = fetch_ha_numeric_series(
            entity, start_date, end_date, resample_rule=rule, on_chunk=tick("buitentemp"),
        )
        data["outdoor_temp"] = _align_series(tout, ref_index)
    except DataFetchError as e:
        logger.warning("Buitentemp mislukt (%s): %s", entity, e)
        data["outdoor_temp"] = pd.Series(np.nan, index=ref_index)

    for sys_id, sys_cfg in outdoor_systems.items():
        entity = sys_cfg["power"]
        try:
            pw = fetch_ha_numeric_series(
                entity, start_date, end_date, resample_rule=rule, agg="mean",
                on_chunk=tick(f"vermogen {sys_id}"),
            )
            data[f"hvac_power_{sys_id}"] = _align_series(pw, ref_index).fillna(0.0)
            kwh = integrate_power_to_kwh(pw, rule if rule != "1h" else "1h")
            data[f"hvac_kwh_{sys_id}"] = _align_series(kwh, ref_index).fillna(0.0)
        except DataFetchError as e:
            logger.warning("Outdoor vermogen mislukt (%s): %s", entity, e)
            data[f"hvac_power_{sys_id}"] = pd.Series(0.0, index=ref_index)
            data[f"hvac_kwh_{sys_id}"] = pd.Series(0.0, index=ref_index)

    for room_id, room in rooms.items():
        ent = room["entities"]
        label = room.get("label", room_id)
        prefix = room_id

        entity = ent["temperature"]
        try:
            t = fetch_ha_numeric_series(
                entity, start_date, end_date, resample_rule=rule,
                on_chunk=tick(f"{label} temp"),
            )
            data[f"{prefix}_temp"] = _align_series(t, ref_index)
        except DataFetchError as e:
            logger.warning("Kamertemp mislukt (%s): %s", entity, e)
            data[f"{prefix}_temp"] = pd.Series(np.nan, index=ref_index)

        unit_out = ent.get("outdoor_temperature")
        if unit_out:
            try:
                tout_unit = fetch_ha_numeric_series(
                    unit_out, start_date, end_date, resample_rule=rule,
                    on_chunk=tick(f"{label} buiten (unit)"),
                )
                data[f"{prefix}_unit_outdoor_temp"] = _align_series(tout_unit, ref_index)
            except DataFetchError as e:
                logger.warning("Unit-buitentemp mislukt (%s): %s", unit_out, e)

        cur_ent = ent.get("current")
        if cur_ent:
            try:
                cur = fetch_ha_numeric_series(
                    cur_ent, start_date, end_date, resample_rule=rule, agg="mean",
                    on_chunk=tick(f"{label} stroom"),
                )
                data[f"{prefix}_current_w"] = _align_series(cur, ref_index).fillna(0.0)
            except DataFetchError as e:
                logger.warning("Stroomsensor mislukt (%s): %s", cur_ent, e)
                data[f"{prefix}_current_w"] = pd.Series(0.0, index=ref_index)

        for suffix, key in [
            ("operating", "operating"),
            ("aanwezigheid", "aanwezigheid"),
            ("schema_enable", "schema_enable"),
            ("schema_gepauzeerd", "schema_gepauzeerd"),
        ]:
            entity = ent[key]
            try:
                b = _fetch_bool_series(entity, start_date, end_date, on_chunk=tick(f"{label} {suffix}"))
                b = b.astype(str).str.lower().isin({"on", "true", "1", "home", "yes"}).astype(int)
                b = b.resample(rule).max().fillna(0).astype(int) if not b.empty else b
                data[f"{prefix}_{suffix}"] = _align_series(b, ref_index).fillna(0).astype(int)
            except DataFetchError as e:
                logger.warning("Binary sensor mislukt (%s): %s", entity, e)
                data[f"{prefix}_{suffix}"] = pd.Series(0, index=ref_index, dtype=int)

        for suffix, ent_key in [("koeling", "schema_koeling"), ("verwarming", "schema_verwarming")]:
            entity = ent[ent_key]
            try:
                sp, mode = fetch_ha_climate_setpoint(
                    entity, start_date, end_date, resample_rule=rule,
                    on_chunk=tick(f"{label} {suffix}"),
                )
                data[f"{prefix}_{suffix}_sp"] = _align_series(sp, ref_index)
                mode_a = _align_series(mode, ref_index).astype(str)
                data[f"{prefix}_{suffix}_active"] = mode_a.isin(CLIMATE_ACTIVE).astype(int)
            except DataFetchError as e:
                logger.warning("Climate schema mislukt (%s): %s", entity, e)
                data[f"{prefix}_{suffix}_sp"] = pd.Series(np.nan, index=ref_index)
                data[f"{prefix}_{suffix}_active"] = pd.Series(0, index=ref_index, dtype=int)

    _finalize_outdoor_temp(data)
    return pd.DataFrame(data, index=ref_index)


def _align_frame(raw: pd.DataFrame, target_index: pd.DatetimeIndex) -> pd.DataFrame:
    """Lijn gecachte raw thermal-data uit op het simulatieraster."""
    if raw is None or raw.empty:
        return pd.DataFrame(index=target_index)
    data: Dict[str, pd.Series] = {}
    for col in raw.columns:
        s = _align_series(raw[col], target_index, bfill=(col == "outdoor_temp"))
        if col.startswith("hvac_"):
            data[col] = s.fillna(0.0)
        elif col.endswith("_current_w"):
            data[col] = s.fillna(0.0)
        elif col.endswith("_active") or any(
            col.endswith(sfx) for sfx in ("_operating", "_aanwezigheid", "_schema_enable", "_schema_gepauzeerd")
        ):
            data[col] = s.fillna(0).astype(int)
        else:
            data[col] = s
    frame = pd.DataFrame(data, index=target_index)
    if "outdoor_temp" in frame.columns:
        unit_cols = [c for c in frame.columns if c.endswith("_unit_outdoor_temp")]
        if unit_cols and frame["outdoor_temp"].notna().mean() < 0.5:
            fallback = frame[unit_cols].median(axis=1, skipna=True)
            frame["outdoor_temp"] = frame["outdoor_temp"].fillna(fallback)
    return frame


def load_thermal_frame(
    loader: DataLoader,
    start_date: datetime,
    end_date: datetime,
    target_index: pd.DatetimeIndex,
    *,
    rooms: Optional[Dict] = None,
    outdoor_systems: Optional[Dict] = None,
) -> pd.DataFrame:
    """Laad thermal-kolommen uit cache of HA, uitgelijnd op target_index."""
    rooms = get_thermal_rooms(rooms)
    outdoor_systems = outdoor_systems or DEFAULT_OUTDOOR_SYSTEMS
    rule = _resample_rule()
    cache_type = _thermal_cache_type(rooms, outdoor_systems, rule=rule)

    def fetch_range(range_start: datetime, range_end: datetime) -> pd.DataFrame:
        ref_index = _reference_index(range_start, range_end, rule)
        if len(ref_index) == 0:
            return pd.DataFrame()
        total_req = _total_ha_requests(range_start, range_end, rooms, outdoor_systems)
        period = f"{range_start:%Y-%m-%d} → {range_end:%Y-%m-%d}"
        ctx = ThermalFetchProgress(total_req, period=period) if total_req > 0 else nullcontext(None)
        with ctx as progress:
            return _fetch_thermal_raw(
                loader, range_start, range_end,
                rooms=rooms, outdoor_systems=outdoor_systems, rule=rule,
                ref_index=ref_index, progress=progress,
            )

    t0 = time.monotonic()
    raw = loader._load_incremental(cache_type, start_date, end_date, fetch_range)
    aligned = _align_frame(raw, target_index)
    if "outdoor_temp" in aligned.columns:
        cov = float(aligned["outdoor_temp"].notna().mean())
        if cov < 0.5:
            logger.warning(
                "Buitentemp beschikbaar voor %.0f%% van periode — "
                "verwijder oude thermal-cache en haal opnieuw op (of check sensor.temp_buiten)",
                100 * cov,
            )
    logger.info(
        "Thermal data: %d kolommen, %d stappen (%.1fs, cache=%s)",
        len(aligned.columns), len(aligned), time.monotonic() - t0, cache_type,
    )
    return aligned
