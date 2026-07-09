"""
Hoofdsimulatie-engine voor de thuisbatterij simulator.
Geoptimaliseerd voor hoge prestaties (milliseconden i.p.v. uren) m.b.v. numpy arrays.
"""

import pandas as pd
import numpy as np
from typing import Dict, List, Tuple
from dataclasses import dataclass
import logging

from scipy.optimize import linprog
from scipy import sparse

from settings import (
    BATTERY_MIN_SOC,
    BATTERY_MAX_SOC,
    BATTERY_ROUND_TRIP_EFFICIENCY,
    BATTERY_LIFETIME_YEARS,
    BATTERY_CYCLE_LIFE,
    BATTERY_EOL_CAPACITY,
    PV_CURRENT_WP,
    PV_YIELD_KWH_PER_KWP_YEAR,
    FIXED_RATE,
    FIXED_FEED_IN_TARIFF,
    VAT_RATE,
    ENERGY_TAX_INCL_VAT,
    PURCHASE_FEE_INCL_VAT,
    FEEDIN_FEE_INCL_VAT,
    INVESTMENT_VAT_RECLAIMABLE,
    has_current_pv,
    has_ev_charging,
    dynamic_import_price,
    dynamic_export_price,
    SOLAR_ORACLE_HORIZON_HOURS,
    ARBITRAGE_SOLAR_RESERVE_MAX_FRAC,
    ARBITRAGE_MIN_GRID_CHARGE_KWH,
    energy_per_step,
    time_step_hours,
    TIME_RESOLUTION_MINUTES,
    HA_DATA_SOURCE,
)
from data.loader import DataLoader, price_data_assumptions
from settings import sanitize_energy_kwh
from data.processor import DataProcessor

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

@dataclass
class SimulationResult:
    """Bevat de resultaten van een simulatie."""
    df: pd.DataFrame
    summary: Dict
    config: Dict

class EnergySimulator:
    """Hoofdsimulatie-engine voor de thuisbatterij simulator."""

    def __init__(self, cache_only: bool = False):
        self.data_loader = DataLoader(cache_only=cache_only)
        self.data_processor = DataProcessor()

    def load_and_prepare_data(self, days_back: int = 365) -> pd.DataFrame:
        """Laad en bereid alle benodigde data voor."""
        data_dict = self.data_loader.load_all_data(days_back)
        return self.data_processor.prepare_simulation_data(data_dict)

    def run_simulation(self, prepared_data: pd.DataFrame, scenario: str,
                      capacity: float, charge_rate: float, discharge_rate: float,
                      wear_cost_per_kwh: float = 0.0,
                      house_col: str = "house_consumption") -> SimulationResult:
        """
        Voer een razendsnelle array-gebaseerde simulatie uit.
        """
        df = prepared_data.copy()
        n = len(df)

        charge_rate_kw = charge_rate
        discharge_rate_kw = discharge_rate
        charge_rate = energy_per_step(charge_rate_kw)
        discharge_rate = energy_per_step(discharge_rate_kw)
        min_grid_charge = ARBITRAGE_MIN_GRID_CHARGE_KWH * time_step_hours()
        
        # Pre-allocate output arrays
        sim_battery_soc = np.zeros(n)
        sim_charge_from_grid = np.zeros(n)
        sim_charge_from_solar = np.zeros(n)
        sim_discharge_to_house = np.zeros(n)
        sim_discharge_to_grid = np.zeros(n)
        # Vast contract: geen prijsprikkel, dus laad de EV direct bij inpluggen.
        # Alle overige scenario's optimaliseren het laden naar de goedkoopste uren.
        ev_col = 'immediate_ev_charging' if scenario == 'fixed' else 'flexible_ev_charging'
        ev_fallback = df.get('flexible_ev_charging', pd.Series(np.zeros(n)))
        sim_ev_charge = df.get(ev_col, ev_fallback).to_numpy()
        
        sim_net_grid_import = np.zeros(n)
        sim_net_grid_export = np.zeros(n)

        # Input arrays
        pv = df['pv_production'].to_numpy()
        if house_col in df.columns:
            house = df[house_col].to_numpy()
        else:
            house = df['house_consumption'].to_numpy()
        prices = df['price_kwh'].to_numpy()
        
        # Oracles/Forecasts — prijsdrempels (configureerbare percentielen, berekend
        # door de processor) en het PV-overschot-vooruitzicht.
        fwd_cheap = df.get('fwd_cheap', pd.Series(np.zeros(n))).to_numpy()
        fwd_expensive = df.get('fwd_expensive', pd.Series(np.zeros(n))).to_numpy()
        fwd_discharge = df.get('fwd_discharge', pd.Series(np.zeros(n))).to_numpy()
        # Solar oracle voor headroom-reservering in arbitrage
        fwd_solar_8h = df.get('fwd_excess_solar_8h', pd.Series(np.zeros(n))).to_numpy()
        
        # Parameters
        min_soc = capacity * BATTERY_MIN_SOC
        max_soc = capacity * BATTERY_MAX_SOC
        # Rond-reis efficiency: bij laden gaat eff_charge * kWh in de batterij,
        # bij ontladen komt eff_discharge * soc_kWh uit de batterij.
        # sqrt(round_trip_eff) per richting is de juiste aanpak.
        eff_charge = np.sqrt(BATTERY_ROUND_TRIP_EFFICIENCY)    # ~0.949
        eff_discharge = np.sqrt(BATTERY_ROUND_TRIP_EFFICIENCY)  # ~0.949
        
        # Simulation Loop (Fast Numpy)
        soc = min_soc  # State of Charge in kWh
        cycle_count = 0.0
        
        is_battery_scenario = scenario in ["battery", "combined", "pvopt"]
        is_arbitrage_enabled = scenario == "combined"

        # LP-strategieën (perfecte vooruitblik):
        #  - 'combined' (Prijsarbitrage): volledige kostenoptimalisatie; export = echte spot,
        #    mag goedkoop uit het net laden om op pieken te verkopen.
        #  - 'pvopt' (Zelfvoorziening): strafpunten op het net-aansluitpunt. Import én
        #    export zijn altijd positieve straf, dus net->batterij->net (arbitrage) gebeurt
        #    nooit; wél onvermijdelijke import zo goedkoop mogelijk en onvermijdelijk
        #    overschot exporteren op de duurste uren.
        # 'battery' (Overschotopslag) en de referentiescenario's gebruiken de heuristische lus.
        arb = None
        if scenario in ("combined", "pvopt") and capacity > 0:
            arb = self._optimize_arbitrage(
                pv, house + sim_ev_charge, prices, capacity,
                charge_rate, discharge_rate, min_soc, max_soc, eff_charge, eff_discharge,
                wear_cost_per_kwh, mode=('selfopt' if scenario == 'pvopt' else 'arbitrage'))
        if arb is not None:
            sim_battery_soc = arb['soc']
            sim_charge_from_grid = arb['c_grid']
            sim_charge_from_solar = arb['c_solar']
            sim_discharge_to_house = arb['d_house']
            sim_discharge_to_grid = arb['d_grid']
            sim_net_grid_import = arb['imp']
            sim_net_grid_export = arb['exp']
            cycle_count = arb['cycles']

        for i in (range(n) if arb is None else range(0)):
            price = prices[i]
            c_grid, c_solar, d_house, d_grid = 0.0, 0.0, 0.0, 0.0
            
            # Netto energievraag (positief = tekort, negatief = overschot)
            # EV-laden is al ingepland door de processor, behandel als vaste last
            net_demand = house[i] + sim_ev_charge[i] - pv[i]
            
            if is_battery_scenario and capacity > 0:
                is_cheap     = price <= fwd_cheap[i]      # Prijs in het goedkope deel van het venster
                is_expensive = price >= fwd_expensive[i]  # Prijs in het dure deel van het venster
                
                # ---------------------------------------------------------------
                # STAP 1: Gebruik zonne-overschot om de batterij te laden (altijd)
                # ---------------------------------------------------------------
                if net_demand < 0:
                    excess = abs(net_demand)
                    room = (max_soc - soc) * (1.0 / eff_charge)  # Hoeveel kWh input er nog bij kan
                    c_solar = min(excess, charge_rate, room)
                    soc += c_solar * eff_charge
                    net_demand += c_solar

                # ---------------------------------------------------------------
                # STAP 2 (Arbitrage only): Laad extra vanuit het net als prijs laag is
                # MAAR reserveer altijd ruimte voor verwacht zonne-overschot de komende 8u.
                # Motivatie: zonne-zelfverbruik spaart altijd minstens €0.13/kWh meer dan
                # export (vanwege energiebelasting + BTW die je bij import betaalt maar bij
                # zelfverbruik niet). Goedkope netstroom verdringt PV alleen als de arbitrage-
                # spread die meerwaarde overtreft, wat zelden het geval is.
                # ---------------------------------------------------------------
                if is_arbitrage_enabled and is_cheap:
                    # Reserveer batterijruimte gelijk aan verwacht PV-overschot
                    # (tot ARBITRAGE_SOLAR_RESERVE_MAX_FRAC van de capaciteit)
                    solar_reserve = min(fwd_solar_8h[i] * eff_charge, capacity * ARBITRAGE_SOLAR_RESERVE_MAX_FRAC)
                    max_soc_grid_target = max_soc - solar_reserve
                    room_for_grid = max(0.0, (max_soc_grid_target - soc) / eff_charge)
                    if room_for_grid > min_grid_charge:  # Vermijd nutteloze microladingen
                        c_grid = min(charge_rate, room_for_grid)
                        soc += c_grid * eff_charge
                        net_demand += c_grid
                
                # ---------------------------------------------------------------
                # STAP 3: Ontlaad batterij als er een tekort is
                # - Altijd bij 'battery' scenario
                # - Bij 'combined' alleen als de prijs hoog is (anders bewaar je voor
                #   duurdere momenten) OF als de prijs toch niet lager wordt
                # ---------------------------------------------------------------
                if net_demand > 0:
                    # Ontlaad als:
                    # - battery-only scenario: altijd
                    # - combined: de prijs is nu hoog (boven mediaan) — spaar capaciteit niet
                    #   op voor een misschien-goedkoper-moment dat al aanwezig is in de oracle
                    should_discharge = (not is_arbitrage_enabled) or (price >= fwd_discharge[i])
                    if should_discharge:
                        avail_from_battery = max(0, soc - min_soc) * eff_discharge
                        d_house = min(net_demand, discharge_rate, avail_from_battery)
                        soc -= d_house / eff_discharge
                        net_demand -= d_house

                # ---------------------------------------------------------------
                # STAP 4 (Arbitrage only): Exporteer batterij-energie naar het grid
                # als de prijs nu hoog is én de batterij vol genoeg is
                # ---------------------------------------------------------------
                if is_arbitrage_enabled and is_expensive and net_demand < 0:
                    # We hebben overschot EN hoge prijs: dump overig PV-overschot
                    # (al verwerkt in net_demand < 0). Geen extra battery discharge
                    # naar grid nodig — dat is zelden rendabel na round-trip verlies.
                    pass
            
            # Balans opmaken
            if net_demand > 0:
                sim_net_grid_import[i] = net_demand
                sim_net_grid_export[i] = 0
            else:
                sim_net_grid_import[i] = 0
                sim_net_grid_export[i] = abs(net_demand)
                
            sim_battery_soc[i] = soc
            sim_charge_from_grid[i] = c_grid
            sim_charge_from_solar[i] = c_solar
            sim_discharge_to_house[i] = d_house
            sim_discharge_to_grid[i] = d_grid
            
            charge_this_step = c_grid + c_solar
            cycle_count += 0.5 * (charge_this_step / capacity) if capacity > 0 else 0
            
        # Zet terug in dataframe
        df['battery_soc'] = sim_battery_soc / capacity if capacity > 0 else 0
        df['battery_charge_from_grid'] = sim_charge_from_grid
        df['battery_charge_from_solar'] = sim_charge_from_solar
        df['battery_discharge_to_house'] = sim_discharge_to_house
        df['battery_discharge_to_grid'] = sim_discharge_to_grid
        df['net_grid_import'] = sim_net_grid_import
        df['net_grid_export'] = sim_net_grid_export
        df['ev_charge_total'] = sim_ev_charge
        
        self.battery_cycle_count = cycle_count
        
        self._calculate_financials(df, scenario)
        
        config_summary = {
            'battery_capacity_kwh': capacity,
            'battery_max_charge_kw': charge_rate_kw,
            'battery_max_discharge_kw': discharge_rate_kw,
            'scenario': scenario
        }
        
        return SimulationResult(df=df, summary=self._calculate_summary_statistics(df, scenario), config=config_summary)

    def _optimize_arbitrage(self, pv, load, prices, capacity, charge_rate,
                            discharge_rate, min_soc, max_soc, eff_charge, eff_discharge,
                            wear_cost_per_kwh=0.0, mode='arbitrage'):
        """
        Optimale batterij-dispatch via lineair programmeren (perfecte vooruitblik).

        Kiest per uur vrij tussen: import, export, batterij laden (uit PV of net),
        ontladen (naar huis of net) en PV-curtailment. Round-trip efficiency en de
        asymmetrie tussen de all-in import- en exportprijs zitten in het model. Beide
        prijzen komen uit de centrale opbouw (settings.dynamic_import_price /
        settings.dynamic_export_price): import = spot*BTW + energiebelasting + inkoopvergoeding,
        export = spot*BTW + verkoopvergoeding. Twee modi bepalen de doelfunctie:

        mode='arbitrage' (Prijsarbitrage): minimaliseer de echte jaarrekening
            som(gi*allin_import - ge*allin_export + ch*wear). Export levert de echte
            all-in terugleververgoeding op, dus de optimizer handelt zodra het loont —
            inclusief goedkoop uit het net laden om op een prijspiek te verkopen.
            `wear_cost_per_kwh` straft marginale handel die de degradatie niet waard is
            (alleen in de afweging, niet in de jaarrekening).

        mode='selfopt' (Zelfvoorziening): strafpunten op het net-aansluitpunt,
            doelfunctie som(gi*allin_import + ge*(Pmax - allin_export)). Import én export
            tellen altijd als positieve straf (export het laagst op de duurste uren), dus
            een net->batterij->net rondje kost altijd twee positieve termen en gebeurt
            nooit: geen arbitrage. Wat wél gebeurt: onvermijdelijke import zo goedkoop
            mogelijk (mag uit het net laden voor eigen verbruik) en onvermijdelijk
            overschot exporteren op de duurste uren. Curtailment is hier alleen toegestaan
            bij negatieve prijs (anders zou de exportheffing verkoopbare PV laten weggooien).

        Beslisvariabelen per uur t (kWh): gi=import, ge=export, ch=laden (AC-zijde),
        di=ontladen (AC-zijde), cu=PV-curtailment, soc=lading (kWh).
        """
        n = len(pv)
        pv = np.asarray(sanitize_energy_kwh(pv), dtype=float)
        load = np.asarray(sanitize_energy_kwh(load), dtype=float)
        prices = np.asarray(prices, dtype=float)
        if np.isnan(prices).any():
            valid = prices[~np.isnan(prices)]
            fill = float(np.median(valid)) if valid.size else 0.0
            logger.warning(
                "%d tijdstappen zonder spotprijs; LP vult aan met mediaan €%.4f/kWh.",
                int(np.isnan(prices).sum()), fill,
            )
            prices = np.where(np.isnan(prices), fill, prices)

        allin_import = dynamic_import_price(prices)
        allin_export = dynamic_export_price(prices)
        GI, GE, CH, DI, CU, SOC = 0, n, 2 * n, 3 * n, 4 * n, 5 * n
        nvars = 6 * n

        c = np.zeros(nvars)
        c[GI:GI + n] = allin_import
        if mode == 'selfopt':
            # Exportheffing: straf = afstand tot de duurste all-in exportprijs van de
            # horizon, altijd >= 0. = echte opbrengst (-allin_export) + vaste heffing Pmax
            # per kWh export -> blokkeert arbitrage, maar laat de timing van onvermijdelijke
            # export naar de duurste uren schuiven.
            pmax = float(np.max(allin_export)) if n else 0.0
            c[GE:GE + n] = pmax - allin_export
            # geen slijtage-term in deze strategie
        else:
            c[GE:GE + n] = -allin_export
            wear = float(wear_cost_per_kwh) if np.isfinite(wear_cost_per_kwh) else 0.0
            c[CH:CH + n] = wear   # slijtagekosten per kWh laden

        # Bounds per variabele
        GRID_CAP = 1e4  # ruime, eindige cap om onbegrensdheid bij negatieve prijzen te voorkomen
        lb = np.zeros(nvars)
        ub = np.empty(nvars)
        ub[GI:GI + n] = GRID_CAP
        ub[GE:GE + n] = GRID_CAP
        ub[CH:CH + n] = charge_rate
        ub[DI:DI + n] = discharge_rate
        if mode == 'selfopt':
            # Curtailment alleen zinvol (en toegestaan) als exporteren netto geld kost
            # (negatieve all-in exportprijs); anders zou de exportheffing de optimizer
            # verleiden verkoopbare PV weg te gooien.
            ub[CU:CU + n] = np.where(allin_export < 0, np.maximum(0.0, pv), 0.0)
        else:
            ub[CU:CU + n] = np.maximum(0.0, pv)
        lb[SOC:SOC + n] = min_soc
        ub[SOC:SOC + n] = max_soc
        bounds = np.stack([lb, ub], axis=1)

        t = np.arange(n)
        rows, cols, data = [], [], []

        def add(r, col_idx, val):
            rows.append(r)
            cols.append(col_idx)
            data.append(val)

        # Energiebalans (n rijen): gi + di - ge - ch - cu = load - pv
        add(t, GI + t, np.ones(n))
        add(t, DI + t, np.ones(n))
        add(t, GE + t, -np.ones(n))
        add(t, CH + t, -np.ones(n))
        add(t, CU + t, -np.ones(n))

        # SoC-dynamiek (n rijen): soc[t] - soc[t-1] - eff_c*ch[t] + di[t]/eff_d = (soc_init bij t=0)
        sr = n + t
        add(sr, SOC + t, np.ones(n))
        add(sr, CH + t, -eff_charge * np.ones(n))
        add(sr, DI + t, (1.0 / eff_discharge) * np.ones(n))
        t1 = np.arange(1, n)
        add(n + t1, SOC + (t1 - 1), -np.ones(n - 1))

        A_eq = sparse.coo_matrix(
            (np.concatenate(data), (np.concatenate(rows), np.concatenate(cols))),
            shape=(2 * n, nvars)).tocsr()
        b_eq = np.zeros(2 * n)
        b_eq[:n] = load - pv
        b_eq[n] = min_soc  # begin-SoC voor de t=0 dynamiek

        res = linprog(c, A_eq=A_eq, b_eq=b_eq, bounds=bounds, method='highs')
        if not res.success:
            logger.warning("Arbitrage-LP niet opgelost (%s); val terug op heuristiek.", res.message)
            return None

        x = res.x
        clip = lambda a: np.maximum(0.0, a)
        gi, ge = clip(x[GI:GI + n]), clip(x[GE:GE + n])
        ch, di = clip(x[CH:CH + n]), clip(x[DI:DI + n])
        cu = clip(x[CU:CU + n])
        soc = np.clip(x[SOC:SOC + n], min_soc, max_soc)

        # Splits puur voor weergave (financiën gebruiken gi/ge rechtstreeks).
        pv_avail_batt = np.maximum(0.0, pv - cu - load)
        c_solar = np.minimum(ch, pv_avail_batt)
        c_grid = ch - c_solar
        d_grid = np.minimum(di, ge)
        d_house = di - d_grid
        cycle_count = 0.5 * ch.sum() / capacity if capacity > 0 else 0.0

        return {
            'soc': soc, 'c_grid': c_grid, 'c_solar': c_solar,
            'd_house': d_house, 'd_grid': d_grid,
            'imp': gi, 'exp': ge, 'cycles': cycle_count,
        }

    def _calculate_financials(self, df: pd.DataFrame, scenario: str) -> None:
        """Financiële berekeningen, inclusief juiste dynamische tarieven met tax en markups."""
        
        # Vast tarief baseline
        df['sim_fixed_cost'] = (df['net_grid_import'] * FIXED_RATE) - (df['net_grid_export'] * FIXED_FEED_IN_TARIFF)
        
        # Dynamische all-in tarieven uit de centrale prijsopbouw:
        #   import = spot*BTW + energiebelasting + inkoopvergoeding
        #   export = spot*BTW + verkoopvergoeding
        all_in_import = dynamic_import_price(df['price_kwh'])
        all_in_export = dynamic_export_price(df['price_kwh'])
        
        df['sim_dynamic_cost'] = (df['net_grid_import'] * all_in_import) - (df['net_grid_export'] * all_in_export)
        
        if scenario == "fixed":
            df['sim_battery_cost'] = df['sim_fixed_cost']
        else:
            df['sim_battery_cost'] = df['sim_dynamic_cost']

    def _calculate_summary_statistics(self, df: pd.DataFrame, scenario: str) -> Dict:
        """Bereken de samenvatting van resultaten."""
        total_pv = df['pv_production'].sum()
        total_grid_export = df['net_grid_export'].sum()
        
        summary = {
            'total_pv_production_kwh': total_pv,
            'total_house_consumption_kwh': df['house_consumption'].sum(),
            'total_ev_charge_simulated_kwh': df['ev_charge_total'].sum(),
            'total_grid_import_kwh': df['net_grid_import'].sum(),
            'total_grid_export_kwh': total_grid_export,
            'self_consumption_rate': (1 - (total_grid_export / total_pv)) * 100 if total_pv > 0 else 0,
            'total_battery_cycles': getattr(self, 'battery_cycle_count', 0),
            'avg_battery_soc': df.get('battery_soc', pd.Series([0])).mean() * 100,
            'total_fixed_cost_euro': df['sim_fixed_cost'].sum(),
            'total_dynamic_cost_euro': df['sim_dynamic_cost'].sum(),
            'total_scenario_cost_euro': df['sim_battery_cost'].sum(),
        }
        
        summary['savings_vs_fixed_euro'] = summary['total_fixed_cost_euro'] - summary['total_scenario_cost_euro']
        summary['savings_vs_dynamic_euro'] = summary['total_dynamic_cost_euro'] - summary['total_scenario_cost_euro']
        summary['savings_vs_fixed_percent'] = (summary['savings_vs_fixed_euro'] / summary['total_fixed_cost_euro'] * 100) if summary['total_fixed_cost_euro'] > 0 else 0
        summary['savings_vs_dynamic_percent'] = (summary['savings_vs_dynamic_euro'] / summary['total_dynamic_cost_euro'] * 100) if summary['total_dynamic_cost_euro'] > 0 else 0
        
        # Round everything
        return {k: round(v, 2) if isinstance(v, float) else v for k, v in summary.items()}

    # -------------------------------------------------------------------------
    # Data voor het interactieve HTML-rapport
    # -------------------------------------------------------------------------

    @staticmethod
    def _synthetic_pv_profile(index: pd.DatetimeIndex, wp: float,
                              yield_kwh_per_kwp: float = PV_YIELD_KWH_PER_KWP_YEAR) -> pd.Series:
        """Eenvoudig NL-achtig uurprofiel voor hypothetische PV (geen meetsensor)."""
        if wp <= 0:
            return pd.Series(0.0, index=index)
        kwp = wp / 1000.0
        annual_kwh = kwp * yield_kwh_per_kwp
        hours = index.hour.to_numpy()
        doy = index.dayofyear.to_numpy()
        daylight = np.maximum(0.0, np.sin((hours - 6) / 12.0 * np.pi))
        seasonal = 0.5 + 0.5 * np.sin((doy - 80) / 365.0 * 2.0 * np.pi)
        weights = daylight * seasonal
        total = weights.sum()
        if total <= 0:
            return pd.Series(0.0, index=index)
        return pd.Series(weights / total * annual_kwh, index=index)

    @staticmethod
    def _apply_pv_oracles(df: pd.DataFrame) -> pd.DataFrame:
        """Herbereken PV-overschot-oracles na wijziging van pv_production."""
        ev = df['flexible_ev_charging'] if 'flexible_ev_charging' in df.columns else 0
        excess = np.maximum(0, df['pv_production'] - (df['house_consumption'] + ev))
        df['excess_solar'] = excess
        indexer_solar = pd.api.indexers.FixedForwardWindowIndexer(window_size=SOLAR_ORACLE_HORIZON_HOURS)
        df['fwd_excess_solar_8h'] = excess.rolling(window=indexer_solar, min_periods=1).sum()
        return df

    @staticmethod
    def _scale_pv_variant(prepared_data: pd.DataFrame, opt: Dict,
                          measured_pv: bool) -> pd.DataFrame:
        """
        Maak een variant van de voorbereide data met (eventueel) andere PV-productie.

        Met gemeten PV: lineair opschalen t.o.v. PV_CURRENT_WP via ``pv_factor``.
        Zonder gemeten PV: synthetisch profiel op basis van ``pv_extra_wp`` uit de CSV.
        """
        pv_extra = float(opt.get('pv_extra_wp', 0) or 0)
        factor = float(opt.get('pv_factor', 1.0) or 1.0)
        if measured_pv:
            if factor == 1.0:
                return prepared_data
            df = prepared_data.copy()
            df['pv_production'] = prepared_data['pv_production'] * factor
        else:
            if pv_extra <= 0:
                return prepared_data
            df = prepared_data.copy()
            df['pv_production'] = EnergySimulator._synthetic_pv_profile(df.index, pv_extra)
        return EnergySimulator._apply_pv_oracles(df)

    @staticmethod
    def _round_list(series: pd.Series, decimals: int = 3) -> List[float]:
        """Maak een afgeronde Python-lijst van een (mogelijk NaN-bevattende) Series."""
        return [round(float(v), decimals) if pd.notna(v) else 0.0 for v in series]

    @staticmethod
    def _week_chunks(index: pd.DatetimeIndex) -> List[Dict]:
        """Deel het jaar op in aaneengesloten weken vanaf het begin."""
        steps_per_week = 7 * 24 * 60 // TIME_RESOLUTION_MINUTES
        weeks = []
        n = len(index)
        i = 0
        while i < n:
            j = min(i + steps_per_week, n)
            start, end = index[i], index[j - 1]
            weeks.append({
                'label': f"{start.strftime('%d %b')} – {end.strftime('%d %b')}",
                'i0': i, 'n': j - i,
            })
            i = j
        return weeks

    @staticmethod
    def _default_week_index(weeks: List[Dict], index: pd.DatetimeIndex) -> int:
        """Kies de week rond ~15 april als startweergave (zoals de oude sanity-check)."""
        target = None
        for k, t in enumerate(index):
            if t.month == 4 and t.day >= 15:
                target = k
                break
        if target is None:
            return 0
        for wi, w in enumerate(weeks):
            if w['i0'] <= target < w['i0'] + w['n']:
                return wi
        return 0

    def _year_block(self, dyn: SimulationResult, fixed: SimulationResult,
                    options: List[Dict], measured_pv: bool, ev_enabled: bool) -> Dict:
        """Gedeelde, configuratie-onafhankelijke jaarreeksen voor de sanity-check viewer."""
        rl = self._round_list
        df = dyn.df
        idx = df.index
        weeks = self._week_chunks(idx)
        # kWh per tijdstap → gemiddeld vermogen (kW) voor de weekgrafiek
        kw_factor = 60.0 / TIME_RESOLUTION_MINUTES
        tlabel_fmt = '%a %d %b %H:%M' if TIME_RESOLUTION_MINUTES < 60 else '%a %d %b %Hu'
        if measured_pv:
            factors = sorted({1.0} | {float(o['pv_factor']) for o in options})
            pv_map = {f"{f:.4f}": rl(df['pv_production'] * f * kw_factor, 2) for f in factors}
        else:
            wp_values = sorted({0} | {int(round(o['pv_extra_wp'])) for o in options})
            pv_map = {
                f"wp{wp}": rl(
                    (self._synthetic_pv_profile(idx, wp) if wp > 0 else pd.Series(0.0, index=idx)) * kw_factor,
                    2,
                )
                for wp in wp_values
            }
        block = {
            'tlabels': [t.strftime(tlabel_fmt) for t in idx],
            'weeks': weeks,
            'default_week': self._default_week_index(weeks, idx),
            'house': rl(df['house_consumption'] * kw_factor, 2),
            'price': rl(df['price_kwh'] * 100, 2),
            'price_fixed_ct': round(FIXED_RATE * 100, 2),
            'pv': pv_map,
            'has_ev': ev_enabled,
            'has_pv': measured_pv or any(float(o.get('pv_extra_wp', 0) or 0) > 0 for o in options),
        }
        if ev_enabled:
            plugged = df['ev_plugged'] if 'ev_plugged' in df.columns else pd.Series(0, index=idx)
            block['plugged'] = [int(bool(v)) for v in plugged]
            block['ev_flex'] = rl(df['ev_charge_total'] * kw_factor, 2)
            block['ev_imm'] = rl(fixed.df['ev_charge_total'] * kw_factor, 2)
        return block

    SEASONS = {'Winter': [12, 1, 2], 'Lente': [3, 4, 5], 'Zomer': [6, 7, 8], 'Herfst': [9, 10, 11]}

    def _chartify(self, result: SimulationResult, baseline_fixed: float,
                  baseline_dyn: float, investment: float, pv_factor: float = 1.0,
                  pv_key: str = "") -> Dict:
        """Verdicht een SimulationResult tot compacte, grafiek-klare data (JSON-serialiseerbaar)."""
        df = result.df
        s = result.summary
        rl = self._round_list

        # Weergegeven prijs per kWh: bij een vast contract is dit het vaste tarief
        # (vlakke lijn), anders de dynamische spotprijs die het algoritme gebruikt.
        is_fixed = result.config.get('scenario') == 'fixed'
        df = df.copy()
        df['display_price'] = FIXED_RATE if is_fixed else df['price_kwh']

        cost = s['total_scenario_cost_euro']
        sav_dyn = round(baseline_dyn - cost, 2)
        sav_fixed = round(baseline_fixed - cost, 2)
        roi = round(investment / sav_dyn, 2) if (investment > 0 and sav_dyn > 0) else None

        # Batterijslijtage: kalender- en cyclusveroudering vreten allebei aan hetzelfde
        # capaciteitsbudget. Het verlies per jaar is de som van beide bijdragen; de
        # effectieve levensduur is de tijd tot de EOL-capaciteit bereikt is. De
        # capaciteit zakt lineair, dus de jaarbesparing schaalt mee met de gemiddelde
        # capaciteit over de levensduur ((100% + EOL) / 2).
        has_battery = float(result.config.get('battery_capacity_kwh', 0) or 0) > 0
        span_days = max(1.0, (df.index[-1] - df.index[0]).total_seconds() / 86400.0)
        cycles_year = float(round(s['total_battery_cycles'] * 365.0 / span_days, 1))
        if has_battery:
            cal_rate = 1.0 / BATTERY_LIFETIME_YEARS                 # capaciteitsbudget/jaar door kalender
            cyc_rate = cycles_year / BATTERY_CYCLE_LIFE             # capaciteitsbudget/jaar door cycli
            total_rate = cal_rate + cyc_rate
            eff_life = round(1.0 / total_rate, 1) if total_rate > 0 else float(BATTERY_LIFETIME_YEARS)
            cycle_share = round(cyc_rate / total_rate * 100.0) if total_rate > 0 else 0
            avg_cap = (1.0 + BATTERY_EOL_CAPACITY) / 2.0           # gem. bruikbare capaciteit over de levensduur
        else:
            eff_life = float(BATTERY_LIFETIME_YEARS)
            cycle_share = 0
            avg_cap = 1.0
        # Netto resultaat over de levensduur: besparing schaalt mee met gem. capaciteit.
        lifetime_net = round(float(sav_dyn) * eff_life * avg_cap - float(investment), 0)

        # Jaarlijks financieel rendement: het netto levensduurresultaat uitgesmeerd over
        # de levensduur, als percentage van de investering. Dit normaliseert op
        # kapitaalinzet, zodat een dure optie die maar marginaal meer oplevert niet wint.
        annual_return_pct = (
            round(lifetime_net / eff_life / investment * 100, 1)
            if (investment > 0 and eff_life > 0) else None
        )

        # Opsplitsing van de dynamische jaarkosten in import-kosten en teruglever-opbrengst
        all_in_import = dynamic_import_price(df['price_kwh'])
        all_in_export = dynamic_export_price(df['price_kwh'])
        imp_cost = float((df['net_grid_import'] * all_in_import).sum())
        exp_rev = float((df['net_grid_export'] * all_in_export).sum())

        summary = {
            'cost': round(cost, 2),
            'sav_dyn': sav_dyn,
            'sav_fixed': sav_fixed,
            'imp_cost': round(imp_cost, 2),
            'exp_rev': round(exp_rev, 2),
            'self_cons': round(s['self_consumption_rate'], 1),
            'grid_import': round(s['total_grid_import_kwh']),
            'grid_export': round(s['total_grid_export_kwh']),
            'cycles': cycles_year,
            'eff_life': eff_life,
            'cycle_share': cycle_share,
            'avg_cap': round(avg_cap * 100),
            'lifetime_net': lifetime_net,
            'annual_return_pct': annual_return_pct,
            'avg_soc': round(s['avg_battery_soc'], 1),
            'investment': round(investment),
            'roi': roi,
        }

        # Maandelijkse sommen
        m = df.resample('ME').agg({
            'pv_production': 'sum', 'house_consumption': 'sum',
            'ev_charge_total': 'sum', 'net_grid_import': 'sum', 'net_grid_export': 'sum'
        })
        monthly = {
            'pv': rl(m['pv_production'], 1), 'house': rl(m['house_consumption'], 1),
            'ev': rl(m['ev_charge_total'], 1), 'imp': rl(m['net_grid_import'], 1),
            'exp': rl(m['net_grid_export'], 1)
        }

        # Gemiddeld uurprofiel
        h = df.groupby(df.index.hour).agg({
            'pv_production': 'mean', 'house_consumption': 'mean', 'ev_charge_total': 'mean',
            'net_grid_import': 'mean', 'net_grid_export': 'mean',
            'display_price': 'mean', 'battery_soc': 'mean'
        }).reindex(range(24)).fillna(0)
        hourly = {
            'pv': rl(h['pv_production']), 'house': rl(h['house_consumption']),
            'ev': rl(h['ev_charge_total']), 'imp': rl(h['net_grid_import']),
            'exp': rl(h['net_grid_export']),
            'price': rl(h['display_price'] * 100, 2),
            'soc': rl(h['battery_soc'] * 100, 1),
        }

        # Seizoensprofielen (gemiddeld uurprofiel per seizoen)
        seasonal = {}
        for name, months in self.SEASONS.items():
            sd = df[df.index.month.isin(months)]
            if sd.empty:
                seasonal[name] = {'pv': [0] * 24, 'house': [0] * 24, 'imp': [0] * 24, 'soc': [0] * 24}
                continue
            hh = sd.groupby(sd.index.hour).agg({
                'pv_production': 'mean', 'house_consumption': 'mean',
                'net_grid_import': 'mean', 'battery_soc': 'mean'
            }).reindex(range(24)).fillna(0)
            seasonal[name] = {
                'pv': rl(hh['pv_production']), 'house': rl(hh['house_consumption']),
                'imp': rl(hh['net_grid_import']), 'soc': rl(hh['battery_soc'] * 100, 1)
            }

        # Sanity-check (volledig jaar). Alleen de strategie-afhankelijke reeksen staan
        # per config; de gedeelde invoer (huis, prijs, PV, ingeplugd, labels) staat in
        # DETAIL.year. is_fixed/pvf vertellen de viewer welke gedeelde reeks te gebruiken.
        week = {
            'soc': rl(df['battery_soc'] * 100, 1),
            'imp': rl(df['net_grid_import'] * (60.0 / TIME_RESOLUTION_MINUTES), 2),
            'exp': rl(df['net_grid_export'] * (60.0 / TIME_RESOLUTION_MINUTES), 2),
            'is_fixed': bool(is_fixed),
            'pvf': pv_key or f"{pv_factor:.4f}",
        }

        return {'summary': summary, 'monthly': monthly, 'hourly': hourly,
                'seasonal': seasonal, 'week': week}

    def _chart_labels(self, df: pd.DataFrame) -> Dict:
        """Gedeelde as-labels (identiek voor alle configuraties op dezelfde data)."""
        m = df.resample('ME').size()
        months = [d.strftime('%b') for d in m.index]
        return {
            'months': months,
            'hours': list(range(24)),
            'seasons': list(self.SEASONS.keys()),
        }

    def build_detail_dataset(self, prepared_data: pd.DataFrame, options: List[Dict]) -> Dict:
        """
        Bouw de compacte dataset voor de interactieve verkenner op basis van de
        concrete hardware-opties (aanschafcombinaties uit de CSV).

        Voor elke optie worden de van toepassing zijnde strategieën doorgerekend:
        - met batterij: 'battery' (Overschotopslag), 'pvopt' (Zelfvoorziening) én 'combined' (Prijsarbitrage)
        - zonder batterij (alleen PV): 'dynamic'

        Sleutels in 'configs':
        - 'fixed' en 'dynamic'        -> referentie (niets doen, huidige PV)
        - '{scenario}|{option_key}'   -> elke doorgerekende hardware-optie

        Besparing/ROI worden altijd vergeleken met "niets doen" (dynamisch contract,
        huidige PV), zodat de ROI de volledige aanschaf (batterij én/of extra PV) dekt.
        """
        measured_pv = has_current_pv()
        ev_enabled = has_ev_charging()
        baseline_pv_key = f"{1.0:.4f}" if measured_pv else "wp0"

        fixed = self.run_simulation(prepared_data, "fixed", 0, 0, 0)
        dynamic = self.run_simulation(prepared_data, "dynamic", 0, 0, 0)
        baseline_fixed = fixed.summary['total_scenario_cost_euro']
        baseline_dyn = dynamic.summary['total_scenario_cost_euro']

        configs: Dict[str, Dict] = {
            'fixed': self._chartify(fixed, baseline_fixed, baseline_dyn, 0.0,
                                    pv_factor=1.0, pv_key=baseline_pv_key),
            'dynamic': self._chartify(dynamic, baseline_fixed, baseline_dyn, 0.0,
                                      pv_factor=1.0, pv_key=baseline_pv_key),
        }
        labels = self._chart_labels(fixed.df)

        for opt in options:
            data = self._scale_pv_variant(prepared_data, opt, measured_pv)
            investment = opt['investment']
            # Slijtagekosten per kWh laden: batterij-investering afgeschreven over de
            # cyclus-levensduur (cycle_count = 0.5*laden/capaciteit, dus levensduur-
            # doorzet = 2*cyclus_levensduur*capaciteit kWh laden). Alleen de batterij/
            # omvormer telt mee, niet losse PV. Stuurt de arbitrage-optimalisatie.
            cap = opt['storage_kwh']
            wear = (0.5 * opt.get('battery_investment', investment) /
                    (cap * BATTERY_CYCLE_LIFE)) if cap > 0 else 0.0
            scenarios = ['battery', 'pvopt', 'combined'] if opt['has_battery'] else ['dynamic']
            for scenario in scenarios:
                res = self.run_simulation(
                    data, scenario,
                    capacity=opt['storage_kwh'],
                    charge_rate=opt['power_kw'],
                    discharge_rate=opt['power_kw'],
                    wear_cost_per_kwh=wear)
                configs[f"{scenario}|{opt['key']}"] = self._chartify(
                    res, baseline_fixed, baseline_dyn, investment,
                    pv_factor=opt['pv_factor'], pv_key=opt['pv_key'])

        has_pv_options = measured_pv or any(float(o.get('pv_extra_wp', 0) or 0) > 0 for o in options)
        period_start = period_end = None
        period_steps = 0
        period_hours = 0.0
        if not prepared_data.empty:
            idx = prepared_data.index
            t0 = pd.Timestamp(idx[0])
            t1 = pd.Timestamp(idx[-1])
            if t0.tzinfo is not None:
                t0 = t0.tz_convert('Europe/Amsterdam')
                t1 = t1.tz_convert('Europe/Amsterdam')
            period_start = t0.strftime('%d-%m-%Y %H:%M')
            period_end = t1.strftime('%d-%m-%Y %H:%M')
            period_steps = len(idx)
            period_hours = period_steps * TIME_RESOLUTION_MINUTES / 60.0
        price_meta = price_data_assumptions(prepared_data.index if not prepared_data.empty else None)
        supplement = getattr(self.data_loader, 'lts_recorder_supplement_hours', {}) or {}
        total_supplement = sum(supplement.values())
        if HA_DATA_SOURCE == 'statistics':
            if total_supplement > 0:
                ha_source_label = 'long-term statistics + recorder-aanvulling'
            else:
                ha_source_label = 'long-term statistics'
        else:
            ha_source_label = 'recorder history'
        return {
            'labels': labels,
            'configs': configs,
            'year': self._year_block(dynamic, fixed, options, measured_pv, ev_enabled),
            'options': options,
            'scenarios': [
                {'key': 'battery', 'label': 'Overschotopslag'},
                {'key': 'pvopt', 'label': 'Zelfvoorziening'},
                {'key': 'combined', 'label': 'Prijsarbitrage'},
            ],
            'assumptions': {
                'min_soc_frac': BATTERY_MIN_SOC,
                'max_soc_frac': BATTERY_MAX_SOC,
                'lifetime_years': BATTERY_LIFETIME_YEARS,
                'cycle_life': BATTERY_CYCLE_LIFE,
                'eol_capacity': round(BATTERY_EOL_CAPACITY * 100),
                'vat_rate': VAT_RATE,
                'energy_tax_incl_vat': ENERGY_TAX_INCL_VAT,
                'purchase_fee_incl_vat': PURCHASE_FEE_INCL_VAT,
                'feedin_fee_incl_vat': FEEDIN_FEE_INCL_VAT,
                'vat_reclaimable': bool(INVESTMENT_VAT_RECLAIMABLE),
                'pv_current_wp': float(PV_CURRENT_WP or 0),
                'has_measured_pv': measured_pv,
                'has_ev': ev_enabled,
                'has_pv': has_pv_options,
                'period_start': period_start,
                'period_end': period_end,
                'period_steps': period_steps,
                'period_hours': period_hours,
                'spot_price_source': 'api.energy-charts.info',
                'spot_price_label': 'NL day-ahead spotprijs',
                'ha_data_source': HA_DATA_SOURCE,
                'ha_data_source_label': ha_source_label,
                'ha_lts_recorder_supplement_hours': supplement,
                **price_meta,
            },
        }

    def append_thermal_configs(
        self,
        detail: Dict,
        thermal_prepared: pd.DataFrame,
        *,
        top_n: int = 3,
    ) -> Dict:
        """
        Voeg thermal-blok A (standalone) en blok C (top-N met profile) toe aan detail.

        ``thermal_prepared`` moet kolommen house_thermal_{baseline,conservative,profile,oracle} bevatten.
        """
        from settings import THERMAL_COMBINED_TOP_N

        top_n = top_n or THERMAL_COMBINED_TOP_N
        configs = detail["configs"]
        dynamic = configs.get("dynamic")
        if dynamic is None:
            return detail
        fixed = configs.get("fixed", dynamic)
        baseline_dyn = dynamic["summary"]["cost"] + dynamic["summary"]["sav_dyn"]
        baseline_fixed = fixed["summary"]["cost"] + fixed["summary"]["sav_fixed"]
        measured_pv = has_current_pv()
        baseline_pv_key = f"{1.0:.4f}" if measured_pv else "wp0"

        tier_labels = {
            "conservative": "Warmtebatterij (conservatief)",
            "profile": "Warmtebatterij (profiel)",
            "oracle": "Warmtebatterij (oracle)",
        }
        for tier in ("conservative", "profile", "oracle"):
            col = f"house_thermal_{tier}"
            if col not in thermal_prepared.columns:
                continue
            data = thermal_prepared.copy()
            res = self.run_simulation(data, "dynamic", 0, 0, 0, house_col=col)
            configs[f"thermal|{tier}"] = self._chartify(
                res, baseline_fixed, baseline_dyn, 0.0,
                pv_factor=1.0, pv_key=baseline_pv_key,
            )

        ranking = self.detail_to_ranking_df(detail)
        if ranking is not None and not ranking.empty:
            top_opts = ranking.sort_values("Annual_Return_Pct", ascending=False).head(top_n)
            opt_by_key = {o["key"]: o for o in detail.get("options", [])}
            for _, row in top_opts.iterrows():
                opt_key = row["OptionKey"]
                scenario = row["ScenarioKey"]
                opt = opt_by_key.get(opt_key)
                if opt is None or scenario == "dynamic":
                    continue
                col = "house_thermal_profile"
                if col not in thermal_prepared.columns:
                    continue
                data = self._scale_pv_variant(thermal_prepared, opt, measured_pv)
                cap = opt["storage_kwh"]
                wear = (0.5 * opt.get("battery_investment", opt["investment"]) /
                        (cap * BATTERY_CYCLE_LIFE)) if cap > 0 else 0.0
                res = self.run_simulation(
                    data, scenario,
                    capacity=opt["storage_kwh"],
                    charge_rate=opt["power_kw"],
                    discharge_rate=opt["power_kw"],
                    wear_cost_per_kwh=wear,
                    house_col=col,
                )
                configs[f"thermal|profile|{scenario}|{opt_key}"] = self._chartify(
                    res, baseline_fixed, baseline_dyn, opt["investment"],
                    pv_factor=opt["pv_factor"], pv_key=opt["pv_key"],
                )
        detail["thermal_tiers"] = list(tier_labels.keys())
        detail["configs"] = configs
        return detail

    def detail_to_ranking_df(self, detail: Dict) -> pd.DataFrame:
        """Leid een ranglijst (alle hardware-opties × strategie) af voor advies/overzicht."""
        opt_by_key = {o['key']: o for o in detail.get('options', [])}
        scen_label = {'battery': 'Overschotopslag', 'pvopt': 'Zelfvoorziening',
                      'combined': 'Prijsarbitrage', 'dynamic': 'Geen batterij',
                      'conservative': 'Warmte (conservatief)', 'profile': 'Warmte (profiel)',
                      'oracle': 'Warmte (oracle)'}
        rows = []
        for key, cfg in detail['configs'].items():
            if key.startswith('thermal|'):
                parts = key.split('|')
                if len(parts) == 2:
                    _, tier = parts
                    s = cfg['summary']
                    rows.append({
                        'OptionKey': f'thermal_{tier}',
                        'ScenarioKey': tier,
                        'Option': scen_label.get(tier, tier),
                        'OptionLinks': [],
                        'Strategy': scen_label.get(tier, tier),
                        'Storage_kWh': 0,
                        'Power_kW': 0,
                        'PV_extra_Wp': 0,
                        'Investment': 0,
                        'Hardware_Investment': 0,
                        'Extra_Costs': 0,
                        'Savings_vs_Dynamic': s['sav_dyn'],
                        'Lifetime_Savings': round(s['lifetime_net'] + s['investment']),
                        'Savings_vs_Fixed': s['sav_fixed'],
                        'ROI_Years': s['roi'] if s['roi'] is not None else 999,
                        'Self_Consumption': s['self_cons'],
                        'Cycles_Year': s['cycles'],
                        'Annual_Return_Pct': s.get('annual_return_pct', 0),
                        'Lifetime_Net': s['lifetime_net'],
                    })
                elif len(parts) >= 4:
                    _, tier, scenario, opt_key = parts[0], parts[1], parts[2], parts[3]
                    opt = opt_by_key.get(opt_key)
                    if opt is None:
                        continue
                    s = cfg['summary']
                    hw = round(opt.get('hardware_investment', s['investment']))
                    extra = round(opt.get('extra_costs', 0))
                    rows.append({
                        'OptionKey': opt_key,
                        'ScenarioKey': f'{scenario}+thermal',
                        'Option': opt['label'] + ' + warmte',
                        'OptionLinks': opt.get('item_links', []),
                        'Strategy': scen_label.get(scenario, scenario) + ' + warmte',
                        'Storage_kWh': opt['storage_kwh'],
                        'Power_kW': opt['power_kw'],
                        'PV_extra_Wp': opt['pv_extra_wp'],
                        'Investment': hw + extra,
                        'Hardware_Investment': hw,
                        'Extra_Costs': extra,
                        'Savings_vs_Dynamic': s['sav_dyn'],
                        'Lifetime_Savings': round(s['lifetime_net'] + s['investment']),
                        'Savings_vs_Fixed': s['sav_fixed'],
                        'ROI_Years': s['roi'] if s['roi'] is not None else 999,
                        'Self_Consumption': s['self_cons'],
                        'Cycles_Year': s['cycles'],
                        'Annual_Return_Pct': s.get('annual_return_pct', 0),
                        'Lifetime_Net': s['lifetime_net'],
                    })
                continue
            if '|' not in key:
                continue
            scenario, opt_key = key.split('|')
            opt = opt_by_key.get(opt_key)
            if opt is None:
                continue
            s = cfg['summary']
            hw = round(opt.get('hardware_investment', s['investment']))
            extra = round(opt.get('extra_costs', 0))
            rows.append({
                'OptionKey': opt_key,
                'ScenarioKey': scenario,
                'Option': opt['label'],
                'OptionLinks': opt.get('item_links', []),
                'Strategy': scen_label.get(scenario, scenario),
                'Storage_kWh': opt['storage_kwh'],
                'Power_kW': opt['power_kw'],
                'PV_extra_Wp': opt['pv_extra_wp'],
                'Investment': hw + extra,
                'Hardware_Investment': hw,
                'Extra_Costs': extra,
                'Savings_vs_Dynamic': s['sav_dyn'],
                'Lifetime_Savings': round(s['lifetime_net'] + s['investment']),
                'Savings_vs_Fixed': s['sav_fixed'],
                'ROI_Years': s['roi'] if s['roi'] is not None else 999,
                'Self_Consumption': s['self_cons'],
                'Cycles_Year': s['cycles'],
                'Eff_Life_Years': s['eff_life'],
                'Lifetime_Net': s['lifetime_net'],
                'Annual_Return_Pct': s['annual_return_pct'] if s['annual_return_pct'] is not None else -999,
            })
        return pd.DataFrame(rows)