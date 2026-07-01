"""
Data loader module voor de thuisbatterij simulator.

Dit module verzorgt het inladen van historische data uit Home Assistant,
het ophalen van dynamische prijzen, en het beheren van caching.
"""

import os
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
    PRESENCE_GLOBAL_SENSOR,
    PERSON_1_SENSOR,
    PERSON_2_SENSOR,
    WEATHER_SENSOR,
    CACHE_ENABLED,
    CACHE_DIR,
    sensor_enabled,
)
from authconfig import HA_URL, HA_TOKEN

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
            Pandas Series met de uurlijkse data
        """
        headers = {"Authorization": f"Bearer {HA_TOKEN}", "content-type": "application/json"}
        start = pd.to_datetime(start_date)
        end = pd.to_datetime(end_date)
        all_hourly_data = []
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

                    # Bereken uurlijkse verschillen
                    raw_diff = df['state'].diff().fillna(0)
                    raw_diff[raw_diff < 0] = 0  # Negatieve waarden negeren (resetten van sensoren)
                    all_hourly_data.append(raw_diff.resample('1h').sum())
            except requests.RequestException as e:
                raise DataFetchError(f"Fout bij ophalen data voor {entity_id}: {e}") from e
            except (ValueError, KeyError, IndexError) as e:
                raise DataFetchError(
                    f"Ongeldig antwoord van Home Assistant voor {entity_id}: {e}"
                ) from e

            current_start = current_end

        if all_hourly_data:
            combined = pd.concat(all_hourly_data)
            return combined[~combined.index.duplicated(keep='last')]
        return pd.Series(dtype=float)

    def fetch_ha_state_series(self, entity_id: str, start_date: datetime, end_date: datetime,
                              chunk_days: int = 10) -> pd.Series:
        """
        Haal de ruwe (categorische) toestand van een entiteit op en resample naar
        uurwaarden (laatst bekende toestand per uur, forward-filled).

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
        return s.resample('1h').last().ffill()

    @staticmethod
    def plug_state_to_bool(states: pd.Series) -> pd.Series:
        """Zet EV plug-status-strings om naar 0/1 (1 = stekker zit in de auto)."""
        if states is None or states.empty:
            return pd.Series(dtype=int)
        s = states.astype(str).str.lower().str.strip()
        disconnected = (
            s.isin(['', 'a', 'unavailable', 'unknown', 'none', 'nan', '0', 'off', 'false'])
            | s.str.contains('disconnect', na=False)
            | s.str.contains('niet verbonden', na=False)
            | s.str.contains('losgekoppeld', na=False)
        )
        return (~disconnected).astype(int)

    def fetch_fraunhofer_prices(self, start_date: datetime, end_date: datetime) -> pd.DataFrame:
        """
        Haal dynamische energieprijzen op van Fraunhofer API.

        Args:
            start_date: Startdatum voor de prijzen
            end_date: Einddatum voor de prijzen

        Returns:
            DataFrame met prijzen per uur
        """
        start_str = start_date.strftime('%Y-%m-%d')
        end_str = end_date.strftime('%Y-%m-%d')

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
                timestamps = pd.to_datetime(
                    data['unix_seconds'], unit='s', utc=True
                ).tz_convert('Europe/Amsterdam')
                return pd.DataFrame(
                    {'price_kwh': np.array(data['price']) / 1000.0}, index=timestamps
                )
            except (requests.RequestException, ValueError) as e:
                last_error = e
                if attempt < 2:
                    time.sleep(attempt + 1)
        raise DataFetchError(f"Kon energieprijzen niet ophalen: {last_error}") from last_error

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
            # Vul ontbrekende periodes aan vanuit de API en cache ze afzonderlijk.
            for gstart, gend in gaps:
                print(f"Cache aanvullen ({data_type}): {gstart:%Y-%m-%d %H:%M} -> {gend:%Y-%m-%d %H:%M}")
                # Kleine overlap vooraf zodat de eerste-uur-delta (diff) correct berekend wordt.
                part = fetch_range(gstart - timedelta(days=1), gend)
                part = self._slice_window(part, gstart, gend)
                self.save_cached_data(part, data_type, gstart, gend)

        # Stel het eindresultaat samen uit alle overlappende caches (oud + nieuw).
        # Sorteer op (eind, start) zodat recentere data wint bij overlap.
        frames = []
        for s, e, f in sorted(self._cached_intervals(data_type), key=lambda t: (t[1], t[0])):
            if min(e, end_date) <= max(s, start_date):
                continue  # geen overlap met het gevraagde venster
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
        return self._slice_window(merged, start_date, end_date)

    def _fetch_energy_range(self, start_date: datetime, end_date: datetime) -> pd.DataFrame:
        """Haal energiedata + prijzen voor één periode op uit Home Assistant / prijs-API."""
        print("Bezig met ophalen van energiedata uit Home Assistant...")

        grid_import = self.fetch_ha_data(GRID_IMPORT_SENSOR, start_date, end_date)
        grid_export = self.fetch_ha_data(GRID_EXPORT_SENSOR, start_date, end_date)
        if sensor_enabled(PV_PRODUCTION_SENSOR):
            pv_production = self.fetch_ha_data(PV_PRODUCTION_SENSOR, start_date, end_date) / 1000.0
        else:
            pv_production = pd.Series(0.0, index=grid_import.index)
        if sensor_enabled(EV_CHARGING_SENSOR):
            ev_charging = self.fetch_ha_data(EV_CHARGING_SENSOR, start_date, end_date)
        else:
            ev_charging = pd.Series(0.0, index=grid_import.index)
        prices = self.fetch_fraunhofer_prices(start_date, end_date)
        if prices.empty:
            raise DataFetchError(
                f"Geen prijsdata ontvangen voor {start_date:%Y-%m-%d} -> {end_date:%Y-%m-%d}"
            )

        df = pd.DataFrame({
            'grid_import': grid_import,
            'grid_export': grid_export,
            'pv_production': pv_production,
            'ev_charging': ev_charging,
        }).fillna(0)

        df = df.join(prices, how='left').ffill()
        if df['price_kwh'].isna().all():
            raise DataFetchError(
                f"Prijsdata dekt de opgehaalde energiedata niet "
                f"({start_date:%Y-%m-%d} -> {end_date:%Y-%m-%d})"
            )

        df.index = pd.to_datetime(df.index, utc=True).tz_convert('Europe/Amsterdam')
        if sensor_enabled(EV_PLUG_STATUS_SENSOR):
            ev_plug_state = self.fetch_ha_state_series(EV_PLUG_STATUS_SENSOR, start_date, end_date)
            df['ev_plugged'] = self._align_plugged(ev_plug_state, df.index)
        else:
            df['ev_plugged'] = 0
        return df

    def load_energy_data(self, start_date: datetime, end_date: datetime) -> pd.DataFrame:
        """Laad energiedata voor de periode, incrementeel aangevuld vanuit de cache."""
        df = self._load_incremental('energy_data', start_date, end_date, self._fetch_energy_range)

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
        """Zet plug-status om naar 0/1 en lijn uit op de gegeven (Amsterdam-tz) uur-index."""
        plugged = self.plug_state_to_bool(plug_state)
        if plugged is None or plugged.empty:
            return pd.Series(0, index=target_index, dtype=int)
        idx = pd.to_datetime(plugged.index, utc=True).tz_convert('Europe/Amsterdam')
        plugged = pd.Series(plugged.to_numpy(), index=idx)
        plugged = plugged[~plugged.index.duplicated(keep='last')]
        return plugged.reindex(target_index).fillna(0).astype(int)

    def _fetch_ev_plugged_aligned(self, start_date: datetime, end_date: datetime,
                                  target_index: pd.DatetimeIndex) -> pd.Series:
        """Haal de EV plug-status op en lijn uit op de gegeven uur-index (voor cache-upgrade)."""
        if not sensor_enabled(EV_PLUG_STATUS_SENSOR):
            return pd.Series(0, index=target_index, dtype=int)
        plug_state = self.fetch_ha_state_series(EV_PLUG_STATUS_SENSOR, start_date, end_date)
        return self._align_plugged(plug_state, target_index)

    @staticmethod
    def _sensor_enabled(entity_id: str) -> bool:
        """Backwards-compatible alias."""
        return sensor_enabled(entity_id)

    def _fetch_presence_range(self, start_date: datetime, end_date: datetime) -> pd.DataFrame:
        """Haal aanwezigheidsdata voor één periode op uit Home Assistant."""
        print("Bezig met ophalen van aanwezigheidsdata uit Home Assistant...")

        cols = {}
        if sensor_enabled(PRESENCE_GLOBAL_SENSOR):
            cols['presence_global'] = self.fetch_ha_data(PRESENCE_GLOBAL_SENSOR, start_date, end_date)
        if sensor_enabled(PERSON_1_SENSOR):
            cols['presence_person_1'] = self.fetch_ha_data(PERSON_1_SENSOR, start_date, end_date)
        if sensor_enabled(PERSON_2_SENSOR):
            cols['presence_person_2'] = self.fetch_ha_data(PERSON_2_SENSOR, start_date, end_date)

        if not cols:
            return pd.DataFrame()

        df = pd.DataFrame(cols).fillna(0)
        df.index = pd.to_datetime(df.index, utc=True).tz_convert('Europe/Amsterdam')
        return df

    def load_presence_data(self, start_date: datetime, end_date: datetime) -> pd.DataFrame:
        """Laad aanwezigheidsdata voor de periode, incrementeel aangevuld vanuit de cache."""
        return self._load_incremental('presence_data', start_date, end_date, self._fetch_presence_range)

    def _fetch_weather_range(self, start_date: datetime, end_date: datetime) -> pd.DataFrame:
        """Haal weersdata voor één periode op uit Home Assistant."""
        print("Bezig met ophalen van weersdata uit Home Assistant...")

        weather_data = self.fetch_ha_data(WEATHER_SENSOR, start_date, end_date)
        df = pd.DataFrame({'weather': weather_data})
        df.index = pd.to_datetime(df.index, utc=True).tz_convert('Europe/Amsterdam')
        return df

    def load_weather_data(self, start_date: datetime, end_date: datetime) -> pd.DataFrame:
        """Laad weersdata voor de periode, incrementeel aangevuld vanuit de cache."""
        return self._load_incremental('weather_data', start_date, end_date, self._fetch_weather_range)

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

        return {
            'energy': self.load_energy_data(start_date, end_date),
            **({'presence': self.load_presence_data(start_date, end_date)}
               if any(sensor_enabled(s) for s in
                      (PRESENCE_GLOBAL_SENSOR, PERSON_1_SENSOR, PERSON_2_SENSOR)) else {}),
            **({'weather': self.load_weather_data(start_date, end_date)}
               if sensor_enabled(WEATHER_SENSOR) else {}),
        }