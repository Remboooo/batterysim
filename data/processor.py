"""
Data processor module voor de thuisbatterij simulator.

Dit module verzorgt de voorbewerking van ruwe data en
berekent forward-looking variabelen (oracles) via snelle pandas rolling functies.
"""

import pandas as pd
import numpy as np
from datetime import datetime, timedelta
from typing import Dict, Tuple, Optional

from config import (
    FIXED_RATE,
    FIXED_FEED_IN_TARIFF,
    dynamic_import_price,
    dynamic_export_price,
    EV_MAX_CHARGE_RATE_KW,
    FORECAST_HORIZON_HOURS,
    SOLAR_ORACLE_HORIZON_HOURS,
    ARBITRAGE_CHEAP_QUANTILE,
    ARBITRAGE_DISCHARGE_QUANTILE,
    ARBITRAGE_EXPENSIVE_QUANTILE,
    has_ev_charging,
)

class DataProcessor:
    """Klasse voor het voorbewerken van data en genereren van vooruitkijkende (rolling) metrics."""

    def __init__(self):
        """Initialiseer de DataProcessor met configuratie."""
        self.forecast_horizon = FORECAST_HORIZON_HOURS  # Voorspellingshorizon (uren)

    def preprocess_energy_data(self, df: pd.DataFrame) -> pd.DataFrame:
        """Voorbehandel de energiedata en bereken afgeleide variabelen."""
        # Zorg dat de index een datetime is
        df.index = pd.to_datetime(df.index)

        # Bereken netto grid-uitwisseling (import - export)
        df['net_consumption'] = df['grid_import'] - df['grid_export']

        # Zorg ervoor dat ontbrekende ev_charging kolommen 0 zijn
        if 'ev_charging' not in df.columns:
            df['ev_charging'] = 0.0

        # Bruto huisverbruik via de energiebalans:
        #   bronnen (pv + import) = afnemers (huis + ev + export)
        #   => huis = pv + import - export - ev
        # Zo is het huisverbruik onafhankelijk van de PV-opwek (incl. wat direct
        # achter de meter wordt gebruikt) en klopt de PV-uitbreidingssimulatie.
        df['house_consumption'] = (
            df['pv_production'] + df['grid_import'] - df['grid_export'] - df['ev_charging']
        ).clip(lower=0)

        # Bereken zelfverbruik van zonne-energie
        df['solar_self_consumption'] = np.minimum(df['pv_production'], df['house_consumption'] + df['ev_charging'])
        df['solar_export'] = df['pv_production'] - df['solar_self_consumption']

        # Tijdsgerelateerde variabelen
        df['hour'] = df.index.hour
        df['day_of_week'] = df.index.dayofweek
        df['month'] = df.index.month
        df['is_weekend'] = df['day_of_week'].isin([5, 6]).astype(int)

        return df

    def preprocess_presence_data(self, df: pd.DataFrame) -> pd.DataFrame:
        """Voorbehandel de aanwezigheidsdata."""
        df.index = pd.to_datetime(df.index)
        if 'presence_person_1' in df.columns and 'presence_person_2' in df.columns:
            df['total_people_home'] = (df['presence_person_1'] + df['presence_person_2']).clip(upper=2)
        else:
            df['total_people_home'] = 1
        return df

    def preprocess_weather_data(self, df: pd.DataFrame) -> pd.DataFrame:
        """Voorbehandel de weersdata."""
        df.index = pd.to_datetime(df.index)
        return df

    def process_ev_charging(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Verwerk EV-laaddata en bouw twee laadschema's met dezelfde sessie-energie:

        - ``flexible_ev_charging``: de energie per laadsessie wordt verschoven naar
          de goedkoopste uren *binnen diezelfde sessie* (voor dynamische contracten).
        - ``immediate_ev_charging``: laden begint direct bij het inpluggen, op maximaal
          vermogen tot de sessiebehoefte gedekt is (voor een vast contract, waar er
          geen prijsprikkel is om te wachten).

        Een sessie is een aaneengesloten ingeplugd-venster (mag over middernacht
        lopen). Zonder plug-data valt het algoritme terug op een aanname per
        kalenderdag (18:00-07:00) en zijn beide schema's gelijk.
        """
        df.index = pd.to_datetime(df.index)
        df['date'] = df.index.date

        if 'ev_charging' not in df.columns:
            df['flexible_ev_charging'] = 0.0
            df['immediate_ev_charging'] = 0.0
            return df

        df['flexible_ev_charging'] = 0.0
        df['immediate_ev_charging'] = 0.0
        max_rate = EV_MAX_CHARGE_RATE_KW
        has_plug = 'ev_plugged' in df.columns and df['ev_plugged'].sum() > 0

        if has_plug:
            # Beschikbaar = stekker zit erin (of er werd aantoonbaar geladen, voor
            # het geval de plug-sensor een gaatje had tijdens het laden).
            available = ((df['ev_plugged'] > 0) | (df['ev_charging'] > 0)).to_numpy()
            self._schedule_ev_sessions(df, available, max_rate)
        else:
            self._schedule_ev_daily_fallback(df, max_rate)
            # Zonder plug-info kunnen we "direct laden" niet beter inschatten.
            df['immediate_ev_charging'] = df['flexible_ev_charging']

        return df

    def _schedule_ev_sessions(self, df: pd.DataFrame, available: np.ndarray, max_rate: float) -> None:
        """Plan EV-laden per aaneengesloten ingeplugd-venster (flexibel én direct)."""
        prices = df['price_kwh'].to_numpy()
        ev = df['ev_charging'].to_numpy()
        flex = np.zeros(len(df))
        immediate = np.zeros(len(df))
        n = len(df)

        i = 0
        while i < n:
            if not available[i]:
                i += 1
                continue
            # Vind het einde van de aaneengesloten sessie
            j = i
            while j < n and available[j]:
                j += 1

            block = list(range(i, j))
            need = float(ev[i:j].sum())
            if need > 1e-3:
                # Flexibel: vul de goedkoopste uren eerst, tot maximaal laadvermogen
                remaining = need
                for k in sorted(block, key=lambda x: prices[x]):
                    if remaining <= 1e-3:
                        break
                    amount = min(max_rate, remaining)
                    flex[k] = amount
                    remaining -= amount
                if remaining > 1e-3:  # behoefte groter dan venstercapaciteit
                    for k in block:
                        flex[k] += remaining / len(block)

                # Direct: laad chronologisch vanaf het inpluggen op maximaal vermogen
                remaining = need
                for k in block:
                    if remaining <= 1e-3:
                        break
                    amount = min(max_rate, remaining)
                    immediate[k] = amount
                    remaining -= amount
                if remaining > 1e-3:
                    for k in block:
                        immediate[k] += remaining / len(block)
            i = j

        df['flexible_ev_charging'] = flex
        df['immediate_ev_charging'] = immediate

    def _schedule_ev_daily_fallback(self, df: pd.DataFrame, max_rate: float) -> None:
        """Terugval zonder plug-data: per kalenderdag laden in 18:00-07:00 venster."""
        daily_ev = df.groupby('date')['ev_charging'].sum()
        for date, total_ev in daily_ev.items():
            if total_ev <= 0:
                continue
            day_mask = df['date'] == date
            day_data = df[day_mask].copy()

            available_hours = (day_data['hour'] >= 18) | (day_data['hour'] < 7)
            if not available_hours.any():
                df.loc[day_mask, 'flexible_ev_charging'] = day_data['ev_charging']
                continue

            available_data = day_data[available_hours].sort_values('price_kwh')
            remaining_need = total_ev
            for idx, _ in available_data.iterrows():
                if remaining_need <= 0.001:
                    break
                charge_amount = min(max_rate, remaining_need)
                df.at[idx, 'flexible_ev_charging'] = charge_amount
                remaining_need -= charge_amount

            if remaining_need > 0.001:
                remaining_per_hour = remaining_need / len(day_data)
                df.loc[day_mask, 'flexible_ev_charging'] += remaining_per_hour

    def calculate_baseline_costs(self, df: pd.DataFrame) -> pd.DataFrame:
        """Bereken de baseline kosten voor verschillende contractvormen."""
        # Vast contract kosten (zonder saldering)
        df['fixed_cost'] = (
            df['grid_import'] * FIXED_RATE -
            df['grid_export'] * FIXED_FEED_IN_TARIFF
        )

        # Dynamisch contract kosten (zonder saldering) via centrale prijsopbouw:
        #   import = spot*BTW + energiebelasting + inkoopvergoeding
        #   export = spot*BTW + verkoopvergoeding
        df['dynamic_cost'] = (
            df['grid_import'] * dynamic_import_price(df['price_kwh']) -
            df['grid_export'] * dynamic_export_price(df['price_kwh'])
        )
        return df

    def add_rolling_forecasts(self, df: pd.DataFrame) -> pd.DataFrame:
        """Voegt pre-calculated rolling-window variabelen toe voor beslissingslogica."""
        # Vooruitkijkend venster voor prijspercentielen (FORECAST_HORIZON_HOURS uur)
        indexer_price = pd.api.indexers.FixedForwardWindowIndexer(window_size=self.forecast_horizon)

        # Prijsdrempels als configureerbare percentielen van het vooruitkijk-venster.
        # Het algoritme gebruikt uitsluitend deze kolommen; de percentielniveaus
        # komen uit config (geen hardcoded drempels).
        if 'price_kwh' in df.columns:
            roll = df['price_kwh'].rolling(window=indexer_price, min_periods=1)
            df['fwd_cheap'] = roll.quantile(ARBITRAGE_CHEAP_QUANTILE)
            df['fwd_discharge'] = roll.quantile(ARBITRAGE_DISCHARGE_QUANTILE)
            df['fwd_expensive'] = roll.quantile(ARBITRAGE_EXPENSIVE_QUANTILE)

        # Zonne-overschot per uur
        df['excess_solar'] = np.maximum(0, df['pv_production'] - (df['house_consumption'] + df.get('flexible_ev_charging', 0)))

        # Vooruitzicht voor zonne-overschot — gebruikt door arbitrage om
        # batterijruimte te reserveren zodat zonne-energie niet verloren gaat.
        indexer_solar = pd.api.indexers.FixedForwardWindowIndexer(window_size=SOLAR_ORACLE_HORIZON_HOURS)
        df['fwd_excess_solar_8h'] = df['excess_solar'].rolling(window=indexer_solar, min_periods=1).sum()

        return df

    def prepare_simulation_data(self, data_dict: Dict[str, pd.DataFrame]) -> pd.DataFrame:
        """Bereid alle data voor voor de simulatie."""
        energy_df = data_dict['energy'].copy()
        
        if 'presence' in data_dict:
            presence_df = self.preprocess_presence_data(data_dict['presence'].copy())
            if 'total_people_home' in presence_df:
                energy_df['total_people_home'] = presence_df['total_people_home']
                
        energy_df = self.preprocess_energy_data(energy_df)
        if has_ev_charging():
            energy_df = self.process_ev_charging(energy_df)
        else:
            energy_df['flexible_ev_charging'] = 0.0
            energy_df['immediate_ev_charging'] = 0.0
            if 'ev_plugged' in energy_df.columns:
                energy_df['ev_plugged'] = 0
        energy_df = self.calculate_baseline_costs(energy_df)
        
        # In plaats van Scikit-Learn RandomForest models te trainen en per uur te evalueren,
        # gebruiken we vectorized pandas functies voor vooruitkijkende "oracles".
        energy_df = self.add_rolling_forecasts(energy_df)
        
        return energy_df