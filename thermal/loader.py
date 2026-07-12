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
from thermal.columns import (
    raw_hvac_energy_cumulative_kwh,
    raw_hvac_power_w,
    raw_room_consumption_cumulative_kwh,
)
from thermal.data_quality import build_coverage_report
from thermal.rooms_registry import get_outdoor_systems, get_outdoor_temp_sensor, get_thermal_rooms
from thermal.transform import build_model_frame

logger = logging.getLogger(__name__)

CLIMATE_ACTIVE = {"cool", "heat", "auto", "dry", "fan_only"}
HA_CHUNK_DAYS = 10
HA_FETCH_RETRIES = 2  # extra pogingen na de eerste, bij timeout/verbindingsfout

ChunkCallback = Callable[[], None]


def _get_with_retry(url: str, headers: Dict[str, str], *, timeout: float) -> requests.Response:
    """GET met een paar retries bij timeout/verbindingsfout.

    Eén chunk-timeout gooide voorheen de complete entity-fetch weg (alle al
    opgehaalde chunks verloren), voor een heel jaar geschiedenis via losse
    10-dagen requests op sensoren die soms elke 30-60s een sample hebben —
    een enkele trage/verloren request is dan eerder regel dan uitzondering.
    """
    last_exc: Optional[requests.RequestException] = None
    for attempt in range(HA_FETCH_RETRIES + 1):
        try:
            response = requests.get(url, headers=headers, timeout=timeout)
            response.raise_for_status()
            return response
        except requests.RequestException as e:
            last_exc = e
            if attempt < HA_FETCH_RETRIES:
                time.sleep(1.5 * (attempt + 1))
    raise last_exc  # type: ignore[misc]


def _resample_rule() -> str:
    return "1h" if TIME_RESOLUTION_MINUTES == 60 else HA_RESAMPLE_RULE


def _chunk_count(start: pd.Timestamp, end: pd.Timestamp, chunk_days: int = HA_CHUNK_DAYS) -> int:
    span_days = max((end - start).total_seconds() / 86400.0, 0.0)
    return max(1, int(np.ceil(span_days / chunk_days)))


def _reference_index(start_date: datetime, end_date: datetime, rule: str) -> pd.DatetimeIndex:
    """Uniform opslagraster voor gecachte raw HA-data."""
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
    """Cache-sleutel voor onverwerkte HA-data."""
    rule = rule or _resample_rule()
    return f"thermal_ha_{rule}_{config_hash(rooms, outdoor_systems)}"


def _count_thermal_entities(rooms: Dict, outdoor_systems: Dict) -> int:
    per_room = 1 + 5 + 2 + 1
    return 1 + len(outdoor_systems) * 2 + len(rooms) * per_room


def _total_ha_requests(start_date: datetime, end_date: datetime, rooms: Dict, outdoor_systems: Dict) -> int:
    n_chunks = _chunk_count(pd.Timestamp(start_date), pd.Timestamp(end_date))
    return _count_thermal_entities(rooms, outdoor_systems) * n_chunks


def _align_observation_series(s: pd.Series, target_index: pd.DatetimeIndex) -> pd.Series:
    """Lijn waarnemingen uit zonder forward-fill (voor cumulatieve tellers)."""
    if s is None or s.empty:
        return pd.Series(np.nan, index=target_index)
    idx = pd.DatetimeIndex(pd.to_datetime(s.index))
    if idx.tz is None:
        idx = idx.tz_localize("Europe/Amsterdam")
    else:
        idx = idx.tz_convert("Europe/Amsterdam")
    s = pd.Series(s.to_numpy(), index=idx)
    s = s[~s.index.duplicated(keep="last")]
    return s.reindex(target_index)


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
            response = _get_with_retry(url, headers, timeout=60)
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
        # HA's recorder is log-on-change: a sensor holds its last value until a new one is
        # logged, so a stretch with no raw samples is NOT missing data — it means the value
        # was constant. Resampling the sparse raw samples straight to hourly buckets treats
        # such an hour as NaN (no samples to average), and a later ffill would then wrongly
        # carry forward the *previous hour's aggregate mean* instead of the true held value.
        # Reconstruct the continuous held-value signal at fine resolution first, then average
        # that into the target buckets — this makes e.g. a genuinely-idle hour average out to
        # the true idle value instead of inheriting whatever the prior (active) hour averaged.
        fine = s.resample("1min").ffill()
        return fine.resample(resample_rule).mean()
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
            response = _get_with_retry(url, headers, timeout=60)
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


_BOOL_TRUTHY = frozenset({"on", "true", "1", "home", "yes"})


def _fetch_bool_series(
    entity_id: str,
    start_date: datetime,
    end_date: datetime,
    *,
    on_chunk: Optional[ChunkCallback] = None,
) -> pd.Series:
    """Binary/status sensor via HA history, als 0/1 op HA_RESAMPLE_RULE.

    Resampled met ``.max()`` (any-true-wins), niet ``.last()``: een korte
    True-puls die volledig binnen één 15-min bucket valt (bv. compressor-
    ``operating`` dat binnen enkele minuten weer omslaat) zou anders
    verdwijnen zodra de bucket toevallig op False eindigt — dat onderschat
    snel wisselende signalen systematisch, ook na een latere max-resample
    naar een groter interval (die kan alleen nog terugvinden wat hier al
    bewaard is gebleven).
    """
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
            response = _get_with_retry(url, headers, timeout=30)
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
        return pd.Series(dtype=float)
    s = pd.concat(parts)
    s = s[~s.index.duplicated(keep="last")].sort_index()
    b = s.str.lower().isin(_BOOL_TRUTHY).astype(int)
    return b.resample(HA_RESAMPLE_RULE).max().ffill()


def fetch_ha_climate_fan_mode(
    entity_id: str,
    start_date: datetime,
    end_date: datetime,
    *,
    resample_rule: str = HA_RESAMPLE_RULE,
    on_chunk: Optional[ChunkCallback] = None,
) -> pd.Series:
    """Haal fan_mode (attributes) uit climate entity history."""
    headers = {"Authorization": f"Bearer {HA_TOKEN}", "content-type": "application/json"}
    start = pd.to_datetime(start_date)
    end = pd.to_datetime(end_date)
    times: List[pd.Timestamp] = []
    fans: List[str] = []
    current = start
    while current < end:
        chunk_end = min(current + pd.Timedelta(days=HA_CHUNK_DAYS), end)
        url = (
            f"{HA_URL}/api/history/period/{current.isoformat()}?"
            f"filter_entity_id={entity_id}&end_time={chunk_end.isoformat()}"
        )
        try:
            response = _get_with_retry(url, headers, timeout=60)
            payload = response.json()
            if payload and payload[0]:
                for row in payload[0]:
                    ts = pd.to_datetime(row["last_changed"], format="ISO8601")
                    attrs = row.get("attributes") or {}
                    fan = attrs.get("fan_mode")
                    if fan is None:
                        fan = attrs.get("fan_speed")
                    times.append(ts)
                    fans.append(str(fan).lower() if fan is not None else "auto")
        except requests.RequestException as e:
            raise DataFetchError(f"Fout bij ophalen fan_mode voor {entity_id}: {e}") from e
        if on_chunk is not None:
            on_chunk()
        current = chunk_end

    if not times:
        return pd.Series(dtype=object)
    fan_s = pd.Series(fans, index=pd.DatetimeIndex(times)).sort_index()
    fan_s = fan_s[~fan_s.index.duplicated(keep="last")]
    return fan_s.resample(resample_rule).last().ffill()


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
    """
    Haal onverwerkte thermal-kolommen op uit HA.

    Cache bevat alleen HA-waarden (cumulatief kWh, vermogen in W, temperaturen, status).
    Omzetting naar kWh/kW gebeurt bij ``load_thermal_frame``.
    """
    del loader
    data: Dict[str, pd.Series] = {}

    def tick(label: str) -> ChunkCallback:
        if progress is None:
            return lambda: None
        return lambda: progress.tick(label)

    entity = get_outdoor_temp_sensor()
    try:
        tout = fetch_ha_numeric_series(
            entity, start_date, end_date, resample_rule=rule, on_chunk=tick("buitentemp"),
        )
        data["outdoor_temp"] = _align_series(tout, ref_index)
    except DataFetchError as e:
        logger.warning("Buitentemp mislukt (%s): %s", entity, e)
        data["outdoor_temp"] = pd.Series(np.nan, index=ref_index)

    for sys_id, sys_cfg in outdoor_systems.items():
        power_ent = sys_cfg.get("power")
        energy_ent = sys_cfg.get("energy")
        if power_ent:
            try:
                pw = fetch_ha_numeric_series(
                    power_ent, start_date, end_date, resample_rule=rule, agg="mean",
                    on_chunk=tick(f"vermogen {sys_id}"),
                )
                data[raw_hvac_power_w(sys_id)] = _align_series(pw, ref_index).fillna(0.0)
            except DataFetchError as e:
                logger.warning("Outdoor vermogen mislukt (%s): %s", power_ent, e)
        if energy_ent:
            try:
                cum = fetch_ha_numeric_series(
                    energy_ent, start_date, end_date, resample_rule=rule, agg="last",
                    on_chunk=tick(f"energie {sys_id}"),
                )
                data[raw_hvac_energy_cumulative_kwh(sys_id)] = _align_observation_series(cum, ref_index)
            except DataFetchError as e:
                logger.warning("Outdoor energie-integrator mislukt (%s): %s", energy_ent, e)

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

        cons_ent = ent.get("consumption")
        if cons_ent:
            try:
                cum = fetch_ha_numeric_series(
                    cons_ent, start_date, end_date, resample_rule=rule, agg="last",
                    on_chunk=tick(f"{label} consumption"),
                )
                data[raw_room_consumption_cumulative_kwh(prefix)] = _align_observation_series(cum, ref_index)
            except DataFetchError as e:
                logger.warning("Consumption mislukt (%s): %s", cons_ent, e)

        cc_ent = ent.get("climacontrol")
        if cc_ent:
            try:
                fan = fetch_ha_climate_fan_mode(
                    cc_ent, start_date, end_date, resample_rule=rule,
                    on_chunk=tick(f"{label} fan"),
                )
                data[f"{prefix}_fan_mode"] = _align_series(fan, ref_index).fillna("auto").astype(str)
            except DataFetchError as e:
                logger.warning("Fan mode mislukt (%s): %s", cc_ent, e)
                data[f"{prefix}_fan_mode"] = pd.Series("auto", index=ref_index)

        for suffix, key in [
            ("operating", "operating"),
            ("aanwezigheid", "aanwezigheid"),
            ("schema_enable", "schema_enable"),
            ("schema_gepauzeerd", "schema_gepauzeerd"),
        ]:
            entity = ent[key]
            try:
                b = _fetch_bool_series(entity, start_date, end_date, on_chunk=tick(f"{label} {suffix}"))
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

    return pd.DataFrame(data, index=ref_index)


def load_thermal_frame(
    loader: DataLoader,
    start_date: datetime,
    end_date: datetime,
    target_index: pd.DatetimeIndex,
    *,
    rooms: Optional[Dict] = None,
    outdoor_systems: Optional[Dict] = None,
) -> pd.DataFrame:
    """Laad raw HA-data uit cache, zet om naar intern model (kWh/kW), uitgelijnd op target_index."""
    rooms = get_thermal_rooms(rooms)
    outdoor_systems = outdoor_systems or get_outdoor_systems()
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
            raw = _fetch_thermal_raw(
                loader, range_start, range_end,
                rooms=rooms, outdoor_systems=outdoor_systems, rule=rule,
                ref_index=ref_index, progress=progress,
            )
        if not raw.empty and "outdoor_temp" in raw.columns:
            cov = float(raw["outdoor_temp"].notna().mean())
            if cov < 0.1:
                raise DataFetchError(
                    f"Buitentemp ontbreekt voor {range_start:%Y-%m-%d}..{range_end:%Y-%m-%d} "
                    f"(dekking {cov:.0%}) — check {get_outdoor_temp_sensor()}"
                )
        return raw

    t0 = time.monotonic()
    raw = loader._load_incremental(cache_type, start_date, end_date, fetch_range)
    model = build_model_frame(
        raw, target_index, outdoor_systems=outdoor_systems, rooms=rooms,
    )
    if "outdoor_temp" in model.columns:
        cov = float(model["outdoor_temp"].notna().mean())
        if cov < 0.5:
            logger.warning(
                "Buitentemp beschikbaar voor %.0f%% van periode — "
                "verwijder oude thermal-cache en haal opnieuw op (of check sensor.temp_buiten)",
                100 * cov,
            )
    coverage = build_coverage_report(model, list(rooms.keys()))
    total_steps = coverage.get("total_steps", len(model))
    global_vs = coverage.get("global", {}).get("valid_steps", {})
    if global_vs.get("ignored", 0) > 0 and (
        global_vs.get("frac", 1.0) < 0.99 or global_vs.get("ignored", 0) >= 24
    ):
        logger.warning(
            "Buitentemp ontbreekt in %d/%d uren (%.0f%% bruikbaar) — "
            "die uren worden overgeslagen voor alle ruimtes",
            global_vs.get("ignored", 0),
            total_steps,
            100 * global_vs.get("frac", 0),
        )
    for room_id, room_cov in coverage.get("rooms", {}).items():
        vs = room_cov.get("valid_steps", {})
        ignored = vs.get("ignored", 0)
        if ignored <= 0:
            continue
        frac = vs.get("frac", 1.0)
        if frac >= 0.99 and ignored < 24:
            continue
        temp_col = room_cov.get("columns", {}).get("temp", {})
        first = temp_col.get("first", "?")
        logger.warning(
            "Ruimte %s: %d/%d uren bruikbaar (%.0f%%) — ontbrekende sensordata "
            "(buitentemp, kamertemp of schema) wordt overgeslagen; eerste kamertemp %s",
            room_id,
            vs.get("n", 0),
            total_steps,
            100 * frac,
            first,
        )
    logger.info(
        "Thermal data: %d kolommen, %d stappen (%.1fs, cache=%s)",
        len(model.columns), len(model), time.monotonic() - t0, cache_type,
    )
    return model
