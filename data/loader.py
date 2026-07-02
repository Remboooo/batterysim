"""
Data loader module voor de thuisbatterij simulator.

Dit module verzorgt het inladen van historische data uit Home Assistant,
het ophalen van dynamische prijzen, en het beheren van caching.
"""

import pickle
import time
import pandas as pd
import numpy as np
import requests
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional, Tuple
from pathlib import Path


class DataFetchError(RuntimeError):
    """Fout bij het ophalen van externe data (Home Assistant of prijs-API)."""

from config import (
    GRID_IMPORT_SENSOR,
    GRID_EXPORT_SENSOR,
    PV_PRODUCTION_SENSOR,
    EV_CHARGING_SENSOR,
    EV_PLUG_STATUS_SENSOR,
    EV_PLUGGED_STATUS_VALUES,
    GRID_IMPORT_ENERGY_FACTOR,
    GRID_EXPORT_ENERGY_FACTOR,
    PV_PRODUCTION_ENERGY_FACTOR,
    EV_CHARGING_ENERGY_FACTOR,
    CACHE_ENABLED,
    CACHE_DIR,
    TIME_RESOLUTION_MINUTES,
    sensor_enabled,
    energy_to_kwh,
)
from authconfig import HA_URL, HA_TOKEN

# Verbruik wordt altijd per kwartier opgeslagen; prijzen per gekozen resolutie.
CONSUMPTION_CACHE_TYPE = 'consumption_15m'
PRICES_CACHE_1H = 'prices_1h'
PRICES_CACHE_15M = 'prices_15m'
LEGACY_ENERGY_CACHE_TYPE = 'energy_data'  # oude gecombineerde uur-cache

HA_RESAMPLE_RULE = '15min'

# Eerste leveringsdag met echte day-ahead kwartierprijzen in NL/EU (SDAC ISP15).
QUARTER_HOUR_DAY_AHEAD_START = pd.Timestamp('2025-10-01', tz='Europe/Amsterdam')


def price_data_assumptions(index) -> Dict:
    """
    Metadata over prijsresolutie en eventuele waarschuwing voor pre-oktober-2025 data.

    Bij kwartierprijzen vóór 1 oktober 2025 zijn alleen uurprijzen beschikbaar; die
    worden per kwartier herhaald in de loader.
    """
    resolution = TIME_RESOLUTION_MINUTES
    label = 'kwartierprijzen (15 min)' if resolution == 15 else 'uurprijzen (60 min)'
    result: Dict = {
        'price_resolution_minutes': resolution,
        'price_resolution_label': label,
        'quarter_hour_prices_since': '01-10-2025',
        'pre_quarter_hour_warning': None,
    }
    if index is None or len(index) == 0 or resolution != 15:
        return result

    idx = pd.DatetimeIndex(pd.to_datetime(index))
    if idx.tz is None:
        idx = idx.tz_localize('Europe/Amsterdam')
    else:
        idx = idx.tz_convert('Europe/Amsterdam')

    pre = idx < QUARTER_HOUR_DAY_AHEAD_START
    if not pre.any():
        return result

    pre_idx = idx[pre]
    result['pre_quarter_hour_warning'] = {
        'from': pre_idx[0].strftime('%d-%m-%Y'),
        'until': pre_idx[-1].strftime('%d-%m-%Y %H:%M'),
    }
    return result


class DataLoader:
    """Klasse voor het inladen en beheren van historische data."""

    def __init__(self, cache_only: bool = False):
        """Initialiseer de DataLoader met configuratie."""
        self.cache_dir = Path(CACHE_DIR)
        self.cache_enabled = CACHE_ENABLED
        self.cache_only = cache_only

        # Zorg dat cache directory bestaat
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def fetch_ha_data(self, entity_id: str, start_date: datetime, end_date: datetime,
                     chunk_days: int = 10) -> pd.Series:
        """
        Haal historische data op uit Home Assistant voor een specifieke entiteit.

        Args:
            entity_id: De Home Assistant entiteit ID
            start_date: Startdatum voor de data
            end_date: Einddatum voor de data
            chunk_days: Aantal dagen per request (om API limieten te vermijden)

        Returns:
            Pandas Series met kwartierdata (15 minuten)
        """
        headers = {"Authorization": f"Bearer {HA_TOKEN}", "content-type": "application/json"}
        start = pd.to_datetime(start_date)
        end = pd.to_datetime(end_date)
        all_interval_data = []
        current_start = start

        while current_start < end:
            current_end = min(current_start + timedelta(days=chunk_days), end)
            url = (f"{HA_URL}/api/history/period/{current_start.isoformat()}?"
                   f"filter_entity_id={entity_id}&end_time={current_end.isoformat()}&minimal_response=1")

            try:
                response = requests.get(url, headers=headers, timeout=30)
                response.raise_for_status()
                payload = response.json()
                if payload and payload[0]:
                    df = pd.DataFrame(payload[0])
                    df['last_changed'] = pd.to_datetime(df['last_changed'], format='ISO8601')
                    df.set_index('last_changed', inplace=True)
                    df['state'] = pd.to_numeric(df['state'], errors='coerce')

                    raw_diff = df['state'].diff().fillna(0)
                    raw_diff[raw_diff < 0] = 0  # Negatieve waarden negeren (resetten van sensoren)
                    all_interval_data.append(raw_diff.resample(HA_RESAMPLE_RULE).sum())
            except requests.RequestException as e:
                raise DataFetchError(f"Fout bij ophalen data voor {entity_id}: {e}") from e
            except (ValueError, KeyError, IndexError) as e:
                raise DataFetchError(
                    f"Ongeldig antwoord van Home Assistant voor {entity_id}: {e}"
                ) from e

            current_start = current_end

        if all_interval_data:
            combined = pd.concat(all_interval_data)
            return combined[~combined.index.duplicated(keep='last')]
        return pd.Series(dtype=float)

    def fetch_ha_state_series(self, entity_id: str, start_date: datetime, end_date: datetime,
                              chunk_days: int = 10) -> pd.Series:
        """
        Haal de ruwe (categorische) toestand van een entiteit op en resample naar
        kwartierwaarden (laatst bekende toestand per kwartier, forward-filled).

        Geschikt voor status-sensoren zoals de EV plug-status (geen tellers).
        """
        headers = {"Authorization": f"Bearer {HA_TOKEN}", "content-type": "application/json"}
        start = pd.to_datetime(start_date)
        end = pd.to_datetime(end_date)
        parts = []
        current_start = start

        while current_start < end:
            current_end = min(current_start + timedelta(days=chunk_days), end)
            url = (f"{HA_URL}/api/history/period/{current_start.isoformat()}?"
                   f"filter_entity_id={entity_id}&end_time={current_end.isoformat()}&minimal_response=1")
            try:
                response = requests.get(url, headers=headers, timeout=30)
                response.raise_for_status()
                payload = response.json()
                if payload and payload[0]:
                    df = pd.DataFrame(payload[0])
                    df['last_changed'] = pd.to_datetime(df['last_changed'], format='ISO8601')
                    df.set_index('last_changed', inplace=True)
                    parts.append(df['state'].astype(str))
            except requests.RequestException as e:
                raise DataFetchError(f"Fout bij ophalen status voor {entity_id}: {e}") from e
            except (ValueError, KeyError, IndexError) as e:
                raise DataFetchError(
                    f"Ongeldig antwoord van Home Assistant voor {entity_id}: {e}"
                ) from e
            current_start = current_end

        if not parts:
            return pd.Series(dtype=object)

        s = pd.concat(parts)
        s = s[~s.index.duplicated(keep='last')].sort_index()
        return s.resample(HA_RESAMPLE_RULE).last().ffill()

    @staticmethod
    def plug_state_to_bool(states: pd.Series) -> pd.Series:
        """Zet EV plug-status-strings om naar 0/1 (1 = stekker zit in de auto)."""
        if states is None or states.empty:
            return pd.Series(dtype=int)
        plugged = {v.lower().strip() for v in EV_PLUGGED_STATUS_VALUES}
        s = states.astype(str).str.lower().str.strip()
        return s.isin(plugged).astype(int)

    def fetch_fraunhofer_prices_raw(self, start_date: datetime, end_date: datetime) -> pd.DataFrame:
        """
        Haal dynamische energieprijzen op van Fraunhofer API (ruwe API-resolutie).

        De API levert sinds de ISP15-overgang kwartierdata; oudere periodes zijn uurlijks.
        """
        start_d = pd.Timestamp(start_date).date()
        end_d = pd.Timestamp(end_date).date()
        # De API verwacht end strikt na start (zelfde dag geeft 404); end is exclusief.
        api_end_d = max(end_d, start_d) + timedelta(days=1)
        start_str = start_d.strftime('%Y-%m-%d')
        end_str = api_end_d.strftime('%Y-%m-%d')

        url = f"https://api.energy-charts.info/price?bzn=NL&start={start_str}&end={end_str}"
        last_error: Optional[Exception] = None
        for attempt in range(3):
            try:
                response = requests.get(url, timeout=30)
                response.raise_for_status()
                if not response.text.strip():
                    raise ValueError("lege response")
                data = response.json()
                if not isinstance(data, dict) or 'unix_seconds' not in data or 'price' not in data:
                    raise ValueError("onverwacht antwoordformaat")
                if data['price'] is None:
                    raise ValueError("geen prijsdata in response")
                timestamps = pd.to_datetime(
                    data['unix_seconds'], unit='s', utc=True
                ).tz_convert('Europe/Amsterdam')
                prices_eur_mwh = pd.to_numeric(data['price'], errors='coerce')
                df = pd.DataFrame({'price_kwh': prices_eur_mwh / 1000.0}, index=timestamps)
                df = df.dropna(subset=['price_kwh'])
                if df.empty:
                    raise ValueError("geen geldige prijzen in response")
                return df[~df.index.duplicated(keep='last')].sort_index()
            except (requests.RequestException, ValueError, TypeError) as e:
                last_error = e
                if attempt < 2:
                    time.sleep(attempt + 1)
        raise DataFetchError(f"Kon energieprijzen niet ophalen: {last_error}") from last_error

    @staticmethod
    def _prices_to_hourly(prices: pd.DataFrame) -> pd.DataFrame:
        """Aggregeer prijzen naar uur (gemiddelde); uurdata blijft ongewijzigd."""
        if prices is None or prices.empty:
            return prices
        idx = pd.to_datetime(prices.index)
        if idx.tz is None:
            idx = idx.tz_localize('Europe/Amsterdam')
        prices = prices.copy()
        prices.index = idx
        return prices.resample('1h').mean()

    @staticmethod
    def _prices_to_quarter_hour(prices: pd.DataFrame) -> pd.DataFrame:
        """
        Zet prijzen om naar kwartierresolutie.

        Kwartierdata uit de API blijft staan; uurdata wordt per kwartier herhaald
        (historisch was er geen fijnere granulariteit beschikbaar).
        """
        if prices is None or prices.empty:
            return prices
        idx = pd.to_datetime(prices.index)
        if idx.tz is None:
            idx = idx.tz_localize('Europe/Amsterdam')
        prices = prices.copy()
        prices.index = idx
        if len(prices) < 2:
            return prices
        median_step = pd.Series(prices.index).diff().median()
        if median_step <= pd.Timedelta(minutes=20):
            return prices
        expanded = prices['price_kwh'].resample('15min').ffill()
        return pd.DataFrame({'price_kwh': expanded})

    def _ensure_prices_15m(self, prices: pd.DataFrame) -> pd.DataFrame:
        """Normaliseer prijzen naar een volledig kwartierrooster (ook bij gaten in cache)."""
        out = self._prices_to_quarter_hour(prices)
        if out is None or out.empty:
            return out
        idx = pd.DatetimeIndex(pd.to_datetime(out.index))
        if idx.tz is None:
            idx = idx.tz_localize('Europe/Amsterdam')
        else:
            idx = idx.tz_convert('Europe/Amsterdam')
        full = pd.date_range(idx.min(), idx.max(), freq='15min', tz='Europe/Amsterdam')
        series = out['price_kwh'].copy()
        series.index = idx
        series = series[~series.index.duplicated(keep='last')]
        return pd.DataFrame({'price_kwh': series.reindex(full).ffill().bfill()})

    def _ensure_prices_1h(self, prices: pd.DataFrame) -> pd.DataFrame:
        """Normaliseer prijzen naar een volledig uurrooster."""
        out = self._prices_to_hourly(prices)
        if out is None or out.empty:
            return out
        idx = pd.DatetimeIndex(pd.to_datetime(out.index))
        if idx.tz is None:
            idx = idx.tz_localize('Europe/Amsterdam')
        else:
            idx = idx.tz_convert('Europe/Amsterdam')
        full = pd.date_range(idx.min(), idx.max(), freq='1h', tz='Europe/Amsterdam')
        series = out['price_kwh'].copy()
        series.index = idx
        series = series[~series.index.duplicated(keep='last')]
        return pd.DataFrame({'price_kwh': series.reindex(full).ffill().bfill()})

    @staticmethod
    def _align_prices_to_index(prices: pd.Series, target_index: pd.DatetimeIndex) -> pd.Series:
        """Lijn prijzen uit op target_index met forward- en backward-fill."""
        target = pd.DatetimeIndex(pd.to_datetime(target_index))
        if target.tz is None:
            target = target.tz_localize('Europe/Amsterdam')
        else:
            target = target.tz_convert('Europe/Amsterdam')

        p = prices.copy()
        p.index = pd.DatetimeIndex(pd.to_datetime(p.index))
        if p.index.tz is None:
            p = p.tz_localize('Europe/Amsterdam')
        else:
            p = p.tz_convert('Europe/Amsterdam')
        p = p[~p.index.duplicated(keep='last')]

        union = target.union(p.index).sort_values()
        return p.reindex(union).ffill().bfill().reindex(target).ffill().bfill()

    def fetch_fraunhofer_prices(self, start_date: datetime, end_date: datetime,
                                resolution_minutes: int = 60) -> pd.DataFrame:
        """Haal energieprijzen op in de gevraagde resolutie (60 of 15 minuten)."""
        raw = self.fetch_fraunhofer_prices_raw(start_date, end_date)
        if resolution_minutes == 15:
            return self._prices_to_quarter_hour(raw)
        return self._prices_to_hourly(raw)

    def get_cache_filename(self, data_type: str, start_date: datetime, end_date: datetime) -> Path:
        """Genereer een cache bestandsnaam voor een specifiek datatype en periode.

        Uur-precisie (`%Y%m%d%H`), zodat ook deelperiodes binnen een dag eenduidig
        in de bestandsnaam staan. Oudere dag-precisie bestanden blijven leesbaar.
        """
        start_str = start_date.strftime('%Y%m%d%H')
        end_str = end_date.strftime('%Y%m%d%H')
        return Path(CACHE_DIR) / f"{data_type}_{start_str}_{end_str}.pkl"

    def load_cached_data(self, data_type: str, start_date: datetime, end_date: datetime) -> Optional[pd.DataFrame]:
        """Laad gecachte data als deze bestaat en caching is ingeschakeld."""
        if not self.cache_enabled:
            return None

        cache_file = self.get_cache_filename(data_type, start_date, end_date)
        if cache_file.exists():
            try:
                with open(cache_file, 'rb') as f:
                    return pickle.load(f)
            except Exception as e:
                print(f"Fout bij laden cache {cache_file}: {e}")
                return None
        return None

    def save_cached_data(self, data: pd.DataFrame, data_type: str, start_date: datetime, end_date: datetime) -> None:
        """Sla data op in cache als caching is ingeschakeld."""
        if not self.cache_enabled:
            return

        cache_file = self.get_cache_filename(data_type, start_date, end_date)
        try:
            with open(cache_file, 'wb') as f:
                pickle.dump(data, f)
        except Exception as e:
            print(f"Fout bij opslaan cache {cache_file}: {e}")

    # -------------------------------------------------------------------------
    # Incrementele cache: vertrouw op de datumrange in de bestandsnaam
    # -------------------------------------------------------------------------

    def _cached_intervals(self, data_type: str):
        """
        Lees de gedekte periodes (uit de bestandsnamen) van alle caches van dit type.

        We vertrouwen bewust op de range in de bestandsnaam, niet op de werkelijke
        inhoud: een bestand `..._<start>_<end>.pkl` claimt dekking van [start, end].
        Zowel uur-precisie (`%Y%m%d%H`) als oudere dag-precisie (`%Y%m%d`) tokens
        worden ondersteund.

        Retourneert een lijst van (start_dt, end_dt, Path).
        """
        intervals = []
        prefix = f"{data_type}_"
        for f in self.cache_dir.glob(f"{data_type}_*.pkl"):
            stem = f.stem[len(prefix):]
            parts = stem.split('_')
            if len(parts) < 2:
                continue
            try:
                s = self._parse_token(parts[-2])
                e = self._parse_token(parts[-1])
            except ValueError:
                continue
            intervals.append((s, e, f))
        return intervals

    @staticmethod
    def _parse_token(token: str) -> datetime:
        """Parse een datum/tijd-token uit een cache-bestandsnaam."""
        if len(token) == 10:
            return datetime.strptime(token, '%Y%m%d%H')
        if len(token) == 8:
            return datetime.strptime(token, '%Y%m%d')
        raise ValueError(f"Onbekend cache-token: {token}")

    @staticmethod
    def _compute_gaps(start: datetime, end: datetime, covered):
        """Bepaal de deelperiodes binnen [start, end] die nog niet gedekt zijn."""
        segs = sorted(
            (max(s, start), min(e, end))
            for s, e in covered
            if min(e, end) > max(s, start)
        )
        gaps = []
        cursor = start
        for s, e in segs:
            if s > cursor:
                gaps.append((cursor, s))
            cursor = max(cursor, e)
        if cursor < end:
            gaps.append((cursor, end))
        return gaps

    @staticmethod
    def _slice_window(df: pd.DataFrame, start_date: datetime, end_date: datetime) -> pd.DataFrame:
        """Knip een tz-aware DataFrame tot [start_date, end_date] (naive UTC grenzen)."""
        if df is None or df.empty:
            return df
        start_ams = pd.Timestamp(start_date, tz='UTC').tz_convert('Europe/Amsterdam')
        end_ams = pd.Timestamp(end_date, tz='UTC').tz_convert('Europe/Amsterdam')
        return df[(df.index >= start_ams) & (df.index <= end_ams)]

    def _load_incremental(self, data_type: str, start_date: datetime, end_date: datetime,
                          fetch_range) -> pd.DataFrame:
        """
        Laad [start_date, end_date] door bestaande caches te hergebruiken en alleen
        ontbrekende periodes uit de API bij te halen.

        - Dekking wordt afgeleid uit de datumranges in de bestandsnamen.
        - Elk opgehaald gat wordt als apart cachebestand weggeschreven, met de
          *gevraagde* range in de naam.
        - Er wordt niets opgehaald dichter dan ~24 uur bij nu (recente data en
          day-ahead prijzen kunnen nog binnendruppelen).
        """
        if not self.cache_enabled:
            return fetch_range(start_date, end_date)

        now_utc = datetime.now(tz=timezone.utc).replace(tzinfo=None)
        end_date = min(end_date, now_utc - timedelta(hours=24))
        if end_date <= start_date:
            return fetch_range(start_date, end_date)

        covered = [(s, e) for s, e, _ in self._cached_intervals(data_type)]
        gaps = self._compute_gaps(start_date, end_date, covered)

        if self.cache_only and gaps:
            for gstart, gend in gaps:
                print(
                    f"Cache-only: ontbrekende periode overgeslagen ({data_type}): "
                    f"{gstart:%Y-%m-%d %H:%M} -> {gend:%Y-%m-%d %H:%M}"
                )
        elif gaps:
            for gstart, gend in gaps:
                gap_len = gend - gstart
                if gap_len < timedelta(hours=1):
                    print(
                        f"Cache: recent gat overgeslagen ({data_type}, "
                        f"{gap_len.total_seconds() / 60:.0f} min): "
                        f"{gstart:%Y-%m-%d %H:%M} -> {gend:%Y-%m-%d %H:%M}"
                    )
                    continue
                print(f"Cache aanvullen ({data_type}): {gstart:%Y-%m-%d %H:%M} -> {gend:%Y-%m-%d %H:%M}")
                overlap = timedelta(days=1) if data_type == CONSUMPTION_CACHE_TYPE else timedelta(0)
                try:
                    part = fetch_range(gstart - overlap, gend)
                    part = self._slice_window(part, gstart, gend)
                    if part is not None and not part.empty:
                        self.save_cached_data(part, data_type, gstart, gend)
                    else:
                        print(
                            f"Cache: geen data voor gat ({data_type}) "
                            f"{gstart:%Y-%m-%d %H:%M} -> {gend:%Y-%m-%d %H:%M} (nog niet beschikbaar)"
                        )
                except (DataFetchError, ValueError, TypeError) as ex:
                    print(
                        f"Waarschuwing: cache niet aangevuld ({data_type}) "
                        f"{gstart:%Y-%m-%d %H:%M} -> {gend:%Y-%m-%d %H:%M}: {ex}"
                    )

        frames = []
        cache_files = sorted(self._cached_intervals(data_type), key=lambda t: (t[1], t[0]))
        for s, e, f in cache_files:
            if min(e, end_date) <= max(s, start_date):
                continue
            try:
                with open(f, 'rb') as fh:
                    frames.append(pickle.load(fh))
            except Exception as ex:
                print(f"Fout bij laden cache {f}: {ex}")

        if not frames:
            if self.cache_only:
                raise DataFetchError(
                    f"Geen gecachte {data_type} beschikbaar voor "
                    f"{start_date:%Y-%m-%d %H:%M} -> {end_date:%Y-%m-%d %H:%M}"
                )
            return fetch_range(start_date, end_date)

        merged = pd.concat(frames)
        merged = merged[~merged.index.duplicated(keep='last')].sort_index()
        result = self._slice_window(merged, start_date, end_date)
        if result is not None and not result.empty:
            print(
                f"Cache geladen ({data_type}): {len(cache_files)} bestand(en), "
                f"{len(result)} tijdstappen "
                f"({result.index.min():%Y-%m-%d %H:%M} -> {result.index.max():%Y-%m-%d %H:%M})"
            )
        return result

    def _fetch_consumption_range(self, start_date: datetime, end_date: datetime) -> pd.DataFrame:
        """Haal verbruiksdata (HA) op per kwartier, zonder prijzen."""
        print("Bezig met ophalen van energiedata uit Home Assistant...")

        grid_import = energy_to_kwh(
            self.fetch_ha_data(GRID_IMPORT_SENSOR, start_date, end_date),
            GRID_IMPORT_ENERGY_FACTOR,
        )
        grid_export = energy_to_kwh(
            self.fetch_ha_data(GRID_EXPORT_SENSOR, start_date, end_date),
            GRID_EXPORT_ENERGY_FACTOR,
        )
        if sensor_enabled(PV_PRODUCTION_SENSOR):
            pv_production = energy_to_kwh(
                self.fetch_ha_data(PV_PRODUCTION_SENSOR, start_date, end_date),
                PV_PRODUCTION_ENERGY_FACTOR,
            )
        else:
            pv_production = pd.Series(0.0, index=grid_import.index)
        if sensor_enabled(EV_CHARGING_SENSOR):
            ev_charging = energy_to_kwh(
                self.fetch_ha_data(EV_CHARGING_SENSOR, start_date, end_date),
                EV_CHARGING_ENERGY_FACTOR,
            )
        else:
            ev_charging = pd.Series(0.0, index=grid_import.index)

        df = pd.DataFrame({
            'grid_import': grid_import,
            'grid_export': grid_export,
            'pv_production': pv_production,
            'ev_charging': ev_charging,
        }).fillna(0)

        df.index = pd.to_datetime(df.index, utc=True).tz_convert('Europe/Amsterdam')
        if sensor_enabled(EV_PLUG_STATUS_SENSOR):
            ev_plug_state = self.fetch_ha_state_series(EV_PLUG_STATUS_SENSOR, start_date, end_date)
            df['ev_plugged'] = self._align_plugged(ev_plug_state, df.index)
        else:
            df['ev_plugged'] = 0
        return df

    def _fetch_prices_range(self, start_date: datetime, end_date: datetime,
                            resolution_minutes: int) -> pd.DataFrame:
        """Haal prijzen op in de gevraagde resolutie."""
        print(f"Bezig met ophalen van energieprijzen ({resolution_minutes} min)...")
        prices = self.fetch_fraunhofer_prices(start_date, end_date, resolution_minutes)
        if prices.empty:
            raise DataFetchError(
                f"Geen prijsdata ontvangen voor {start_date:%Y-%m-%d} -> {end_date:%Y-%m-%d}"
            )
        prices.index = pd.to_datetime(prices.index, utc=True).tz_convert('Europe/Amsterdam')
        if resolution_minutes == 15:
            prices = self._ensure_prices_15m(prices)
        else:
            prices = self._ensure_prices_1h(prices)
        return self._slice_window(prices, start_date, end_date)

    @staticmethod
    def _aggregate_consumption_hourly(df: pd.DataFrame) -> pd.DataFrame:
        """Aggregeer kwartierverbruik naar uur."""
        if df is None or df.empty:
            return df
        energy_cols = ['grid_import', 'grid_export', 'pv_production', 'ev_charging']
        agg = {c: 'sum' for c in energy_cols if c in df.columns}
        if 'ev_plugged' in df.columns:
            agg['ev_plugged'] = 'max'
        return df.resample('1h').agg(agg)

    def _fetch_legacy_energy_range(self, start_date: datetime, end_date: datetime) -> pd.DataFrame:
        """Oude gecombineerde fetch (uur) — alleen voor backward compatibility."""
        consumption = self._aggregate_consumption_hourly(
            self._fetch_consumption_range(start_date, end_date)
        )
        prices = self._fetch_prices_range(start_date, end_date, 60)
        df = self._join_consumption_and_prices(consumption, prices)
        if df['price_kwh'].isna().all():
            raise DataFetchError(
                f"Prijsdata dekt de opgehaalde energiedata niet "
                f"({start_date:%Y-%m-%d} -> {end_date:%Y-%m-%d})"
            )
        return df

    def _join_consumption_and_prices(self, consumption: pd.DataFrame,
                                     prices: pd.DataFrame) -> pd.DataFrame:
        """Combineer verbruik en prijzen; valideer dat prijzen de periode dekken."""
        df = consumption.copy()
        df['price_kwh'] = self._align_prices_to_index(prices['price_kwh'], df.index)
        if df['price_kwh'].isna().any():
            raise DataFetchError(
                "Prijsdata dekt de opgehaalde energiedata niet "
                f"({df['price_kwh'].isna().sum()} tijdstappen zonder prijs)"
            )
        return df

    def _load_prices(self, start_date: datetime, end_date: datetime) -> pd.DataFrame:
        """Laad prijzen in de actieve resolutie."""
        if TIME_RESOLUTION_MINUTES == 15:
            cache_type = PRICES_CACHE_15M
            resolution = 15
            normalize = self._ensure_prices_15m
        else:
            cache_type = PRICES_CACHE_1H
            resolution = 60
            normalize = self._ensure_prices_1h

        fetch = lambda s, e: self._fetch_prices_range(s, e, resolution)
        prices = self._load_incremental(cache_type, start_date, end_date, fetch)
        if prices is not None and not prices.empty:
            prices = normalize(prices)
        return prices

    def load_energy_data(self, start_date: datetime, end_date: datetime) -> pd.DataFrame:
        """Laad energiedata voor de periode, incrementeel aangevuld vanuit de cache."""
        consumption_15m = self._load_incremental(
            CONSUMPTION_CACHE_TYPE, start_date, end_date, self._fetch_consumption_range
        )

        # Backward compatibility: oude gecombineerde uur-cache als er nog geen
        # kwartierverbruik is opgebouwd en we in uurmodus draaien.
        if (consumption_15m is None or consumption_15m.empty) and TIME_RESOLUTION_MINUTES == 60:
            df = self._load_incremental(
                LEGACY_ENERGY_CACHE_TYPE, start_date, end_date, self._fetch_legacy_energy_range
            )
        else:
            prices = self._load_prices(start_date, end_date)
            if TIME_RESOLUTION_MINUTES == 15:
                consumption = consumption_15m
            else:
                consumption = self._aggregate_consumption_hourly(consumption_15m)
            df = self._join_consumption_and_prices(consumption, prices)

        # Robuustheid: oudere caches zonder EV plug-status alsnog aanvullen.
        if sensor_enabled(EV_PLUG_STATUS_SENSOR) and 'ev_plugged' not in df.columns:
            if self.cache_only:
                df = df.copy()
                df['ev_plugged'] = 0
            else:
                print("Cache upgraden: EV plug-status toevoegen...")
                df = df.copy()
                df['ev_plugged'] = self._fetch_ev_plugged_aligned(start_date, end_date, df.index)
        elif 'ev_plugged' in df.columns:
            df['ev_plugged'] = df['ev_plugged'].fillna(0).astype(int)
        else:
            df['ev_plugged'] = 0

        if df is None or df.empty:
            raise DataFetchError(
                f"Geen energiedata beschikbaar voor "
                f"{start_date:%Y-%m-%d %H:%M} -> {end_date:%Y-%m-%d %H:%M}"
            )

        return df

    def _align_plugged(self, plug_state: pd.Series, target_index: pd.DatetimeIndex) -> pd.Series:
        """Zet plug-status om naar 0/1 en lijn uit op de gegeven (Amsterdam-tz) index."""
        plugged = self.plug_state_to_bool(plug_state)
        if plugged is None or plugged.empty:
            return pd.Series(0, index=target_index, dtype=int)
        idx = pd.to_datetime(plugged.index, utc=True).tz_convert('Europe/Amsterdam')
        plugged = pd.Series(plugged.to_numpy(), index=idx)
        plugged = plugged[~plugged.index.duplicated(keep='last')]
        return plugged.reindex(target_index).fillna(0).astype(int)

    def _fetch_ev_plugged_aligned(self, start_date: datetime, end_date: datetime,
                                  target_index: pd.DatetimeIndex) -> pd.Series:
        """Haal de EV plug-status op en lijn uit op de gegeven index (voor cache-upgrade)."""
        if not sensor_enabled(EV_PLUG_STATUS_SENSOR):
            return pd.Series(0, index=target_index, dtype=int)
        plug_state = self.fetch_ha_state_series(EV_PLUG_STATUS_SENSOR, start_date, end_date)
        return self._align_plugged(plug_state, target_index)

    def load_all_data(self, days_back: int = 365) -> Dict[str, pd.DataFrame]:
        """
        Laad alle benodigde data voor de simulatie.

        Args:
            days_back: Aantal dagen terug in de tijd om data op te halen

        Returns:
            Dictionary met alle databronnen
        """
        end_date = datetime.now(tz=timezone.utc).replace(tzinfo=None)
        start_date = end_date - timedelta(days=days_back)

        return {'energy': self.load_energy_data(start_date, end_date)}
