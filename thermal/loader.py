"""HA-data ophalen voor de warmtebatterij-module."""

from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Callable, Dict, List, Optional

import numpy as np
import pandas as pd
import requests
from authconfig import HA_URL, HA_TOKEN
from thermal.progress import ThermalFetchProgress
from settings import TIME_RESOLUTION_MINUTES
from data.loader import DataFetchError, DataLoader, HA_RESAMPLE_RULE
from thermal.columns import (
    raw_hvac_energy_cumulative_kwh,
    raw_hvac_power_w,
    raw_room_consumption_cumulative_kwh,
    room_iu_fan,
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


def _entity_cache_type(key: str, rule: str) -> str:
    """Filesystem-veilige, per-veld cache-sleutel.

    Eén cachebestand per opgehaald veld (temperatuur, vermogen, operating, ...) i.p.v.
    één hash over de hele roomconfig samen — een nieuw veld toevoegen (of een
    entity-naam wijzigen voor één kamer) dwingt dan alleen een fetch voor dat ene veld
    af, niet een volledige refetch van het hele jaar voor alles.
    """
    safe = key.replace(".", "_").replace("/", "_").replace(" ", "_")
    return f"thermal_ent_{rule}_{safe}"


def _load_field(
    loader: DataLoader,
    cache_key: str,
    start_date: datetime,
    end_date: datetime,
    rule: str,
    label: str,
    fetch_one: Callable[[datetime, datetime, pd.DatetimeIndex, "ThermalFetchProgress"], pd.DataFrame],
) -> pd.DataFrame:
    """Haal één thermal-veld op met een eigen incrementele cache (zie ``_entity_cache_type``)."""
    def fetch_range(range_start: datetime, range_end: datetime) -> pd.DataFrame:
        ref_index = _reference_index(range_start, range_end, rule)
        if len(ref_index) == 0:
            return pd.DataFrame()
        n_chunks = _chunk_count(pd.Timestamp(range_start), pd.Timestamp(range_end))
        period = f"{range_start:%Y-%m-%d} → {range_end:%Y-%m-%d}"
        with ThermalFetchProgress(n_chunks, period=f"{label} · {period}") as progress:
            return fetch_one(range_start, range_end, ref_index, progress)

    return loader._load_incremental(_entity_cache_type(cache_key, rule), start_date, end_date, fetch_range)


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


def _load_thermal_fields(
    loader: DataLoader,
    start_date: datetime,
    end_date: datetime,
    *,
    rooms: Dict,
    outdoor_systems: Dict,
    rule: str,
) -> pd.DataFrame:
    """
    Haal alle onverwerkte thermal-velden op uit HA, elk met een eigen incrementele cache.

    Omzetting naar kWh/kW gebeurt bij ``load_thermal_frame`` (via ``build_model_frame``).
    """
    columns: Dict[str, pd.Series] = {}

    def add(cache_key: str, label: str, fetch_one) -> pd.DataFrame:
        return _load_field(loader, cache_key, start_date, end_date, rule, label, fetch_one)

    def take(df: pd.DataFrame, col: str, dtype) -> pd.Series:
        return df[col] if col in df.columns else pd.Series(dtype=dtype)

    # --- buitentemperatuur (globaal) ---
    outdoor_entity = get_outdoor_temp_sensor()

    def _fetch_outdoor_temp(s, e, ref, progress):
        try:
            tout = fetch_ha_numeric_series(outdoor_entity, s, e, resample_rule=rule, on_chunk=lambda: progress.tick(""))
            return _align_series(tout, ref).to_frame("outdoor_temp")
        except DataFetchError as ex:
            logger.warning("Buitentemp mislukt (%s): %s", outdoor_entity, ex)
            return pd.DataFrame({"outdoor_temp": pd.Series(np.nan, index=ref)})

    columns["outdoor_temp"] = take(
        add(outdoor_entity, "buitentemp", _fetch_outdoor_temp), "outdoor_temp", float,
    )
    if len(columns["outdoor_temp"]) and columns["outdoor_temp"].notna().mean() < 0.1:
        raise DataFetchError(
            f"Buitentemp grotendeels leeg voor {start_date:%Y-%m-%d}..{end_date:%Y-%m-%d} "
            f"— check {outdoor_entity}"
        )

    # --- outdoor units: vermogen + energie ---
    for sys_id, sys_cfg in outdoor_systems.items():
        power_ent = sys_cfg.get("power")
        if power_ent:
            col = raw_hvac_power_w(sys_id)

            def _fetch_power(s, e, ref, progress, power_ent=power_ent, col=col):
                try:
                    pw = fetch_ha_numeric_series(power_ent, s, e, resample_rule=rule, agg="mean", on_chunk=lambda: progress.tick(""))
                    return _align_series(pw, ref).fillna(0.0).to_frame(col)
                except DataFetchError as ex:
                    logger.warning("Outdoor vermogen mislukt (%s): %s", power_ent, ex)
                    return pd.DataFrame({col: pd.Series(np.nan, index=ref)})

            columns[col] = take(add(power_ent, f"vermogen {sys_id}", _fetch_power), col, float)

        energy_ent = sys_cfg.get("energy")
        if energy_ent:
            col = raw_hvac_energy_cumulative_kwh(sys_id)

            def _fetch_energy(s, e, ref, progress, energy_ent=energy_ent, col=col):
                try:
                    cum = fetch_ha_numeric_series(energy_ent, s, e, resample_rule=rule, agg="last", on_chunk=lambda: progress.tick(""))
                    return _align_observation_series(cum, ref).to_frame(col)
                except DataFetchError as ex:
                    logger.warning("Outdoor energie-integrator mislukt (%s): %s", energy_ent, ex)
                    return pd.DataFrame({col: pd.Series(np.nan, index=ref)})

            columns[col] = take(add(energy_ent, f"energie {sys_id}", _fetch_energy), col, float)

    # --- per kamer ---
    for room_id, room in rooms.items():
        ent = room["entities"]
        label = room.get("label", room_id)
        prefix = room_id

        entity = ent["temperature"]
        col = f"{prefix}_temp"

        def _fetch_temp(s, e, ref, progress, entity=entity, col=col):
            try:
                t = fetch_ha_numeric_series(entity, s, e, resample_rule=rule, on_chunk=lambda: progress.tick(""))
                return _align_series(t, ref).to_frame(col)
            except DataFetchError as ex:
                logger.warning("Kamertemp mislukt (%s): %s", entity, ex)
                return pd.DataFrame({col: pd.Series(np.nan, index=ref)})

        columns[col] = take(add(entity, f"{label} temp", _fetch_temp), col, float)

        unit_out = ent.get("outdoor_temperature")
        if unit_out:
            col = f"{prefix}_unit_outdoor_temp"

            def _fetch_unit_out(s, e, ref, progress, unit_out=unit_out, col=col):
                try:
                    tout_unit = fetch_ha_numeric_series(unit_out, s, e, resample_rule=rule, on_chunk=lambda: progress.tick(""))
                    return _align_series(tout_unit, ref).to_frame(col)
                except DataFetchError as ex:
                    logger.warning("Unit-buitentemp mislukt (%s): %s", unit_out, ex)
                    return pd.DataFrame({col: pd.Series(np.nan, index=ref)})

            columns[col] = take(add(unit_out, f"{label} buiten (unit)", _fetch_unit_out), col, float)

        fan_ent = ent.get("iu_fan")
        if fan_ent:
            col = room_iu_fan(prefix)

            def _fetch_fan(s, e, ref, progress, fan_ent=fan_ent, col=col):
                try:
                    fan_speed = fetch_ha_numeric_series(fan_ent, s, e, resample_rule=rule, on_chunk=lambda: progress.tick(""))
                    return _align_series(fan_speed, ref).fillna(0.0).to_frame(col)
                except DataFetchError as ex:
                    logger.warning("IU fan mislukt (%s): %s", fan_ent, ex)
                    return pd.DataFrame({col: pd.Series(0.0, index=ref)})

            columns[col] = take(add(fan_ent, f"{label} iu_fan", _fetch_fan), col, float)

        cons_ent = ent.get("consumption")
        if cons_ent:
            col = raw_room_consumption_cumulative_kwh(prefix)

            def _fetch_cons(s, e, ref, progress, cons_ent=cons_ent, col=col):
                try:
                    cum = fetch_ha_numeric_series(cons_ent, s, e, resample_rule=rule, agg="last", on_chunk=lambda: progress.tick(""))
                    return _align_observation_series(cum, ref).to_frame(col)
                except DataFetchError as ex:
                    logger.warning("Consumption mislukt (%s): %s", cons_ent, ex)
                    return pd.DataFrame({col: pd.Series(np.nan, index=ref)})

            columns[col] = take(add(cons_ent, f"{label} consumption", _fetch_cons), col, float)

        cc_ent = ent.get("climacontrol")
        if cc_ent:
            col = f"{prefix}_fan_mode"

            def _fetch_fan_mode(s, e, ref, progress, cc_ent=cc_ent, col=col):
                try:
                    fan = fetch_ha_climate_fan_mode(cc_ent, s, e, resample_rule=rule, on_chunk=lambda: progress.tick(""))
                    return _align_series(fan, ref).fillna("auto").astype(str).to_frame(col)
                except DataFetchError as ex:
                    logger.warning("Fan mode mislukt (%s): %s", cc_ent, ex)
                    return pd.DataFrame({col: pd.Series("auto", index=ref)})

            columns[col] = take(add(cc_ent, f"{label} fan", _fetch_fan_mode), col, object)

        for suffix, key in [
            ("operating", "operating"),
            ("aanwezigheid", "aanwezigheid"),
            ("schema_enable", "schema_enable"),
            ("schema_gepauzeerd", "schema_gepauzeerd"),
        ]:
            entity = ent[key]
            col = f"{prefix}_{suffix}"

            def _fetch_bool(s, e, ref, progress, entity=entity, col=col):
                try:
                    b = _fetch_bool_series(entity, s, e, on_chunk=lambda: progress.tick(""))
                    b = b.resample(rule).max().fillna(0).astype(int) if not b.empty else b
                    return _align_series(b, ref).fillna(0).astype(int).to_frame(col)
                except DataFetchError as ex:
                    logger.warning("Binary sensor mislukt (%s): %s", entity, ex)
                    return pd.DataFrame({col: pd.Series(0, index=ref, dtype=int)})

            columns[col] = take(add(entity, f"{label} {suffix}", _fetch_bool), col, int)

        for suffix, ent_key in [("koeling", "schema_koeling"), ("verwarming", "schema_verwarming")]:
            entity = ent[ent_key]
            sp_col = f"{prefix}_{suffix}_sp"
            active_col = f"{prefix}_{suffix}_active"

            def _fetch_schema(s, e, ref, progress, entity=entity, sp_col=sp_col, active_col=active_col):
                try:
                    sp, mode = fetch_ha_climate_setpoint(entity, s, e, resample_rule=rule, on_chunk=lambda: progress.tick(""))
                    sp_a = _align_series(sp, ref)
                    mode_a = _align_series(mode, ref).astype(str)
                    active_a = mode_a.isin(CLIMATE_ACTIVE).astype(int)
                    return pd.DataFrame({sp_col: sp_a, active_col: active_a})
                except DataFetchError as ex:
                    logger.warning("Climate schema mislukt (%s): %s", entity, ex)
                    return pd.DataFrame({
                        sp_col: pd.Series(np.nan, index=ref),
                        active_col: pd.Series(0, index=ref, dtype=int),
                    })

            df = add(entity, f"{label} {suffix}", _fetch_schema)
            columns[sp_col] = take(df, sp_col, float)
            columns[active_col] = take(df, active_col, int)

    # Elk veld is onafhankelijk gecachet en kan dus een net iets andere dekking hebben;
    # combineren tot één DataFrame lijnt automatisch uit op de unie van hun indices.
    non_empty = {k: v for k, v in columns.items() if len(v)}
    return pd.DataFrame(non_empty) if non_empty else pd.DataFrame()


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

    t0 = time.monotonic()
    raw = _load_thermal_fields(
        loader, start_date, end_date, rooms=rooms, outdoor_systems=outdoor_systems, rule=rule,
    )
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
        "Thermal data: %d kolommen, %d stappen (%.1fs, per-veld cache)",
        len(model.columns), len(model), time.monotonic() - t0,
    )
    return model
