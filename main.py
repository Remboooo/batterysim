#!/usr/bin/env python3
"""
Hoofdprogramma voor de thuisbatterij simulator.

Dit script voert de volledige simulatie uit en genereert rapporten.
"""

import argparse
import logging
from datetime import datetime
from typing import Dict
import pandas as pd

from config import (
    BATTERY_CAPACITY_KWH,
    BATTERY_MAX_CHARGE_RATE_KW,
    BATTERY_MAX_DISCHARGE_RATE_KW,
    BATTERY_MIN_SOC_PERCENT,
    BATTERY_ROUND_TRIP_EFFICIENCY,
    BATTERY_DEGRADATION_PER_YEAR,
    FIXED_RATE,
    FIXED_FEED_IN_TARIFF,
    ENERGY_TAX_INCL_VAT,
    PURCHASE_FEE_INCL_VAT,
    FEEDIN_FEE_INCL_VAT,
    VAT_RATE,
    EV_MAX_CHARGE_RATE_KW,
    EV_CHARGE_EFFICIENCY,
    SIMULATION_DAYS,
    PV_CURRENT_WP,
    HARDWARE_CSV,
    INVESTMENT_VAT_RECLAIMABLE
)
from simulation.simulator import EnergySimulator, SimulationResult
from analysis.reporter import SimulationReporter
from hardware import build_hardware_options

# Configureer logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

def run_optimization(simulator: EnergySimulator, days_back: int = 365):
    """Bouw alle simulatiedata op voor het interactieve rapport."""
    logger.info("Data laden en voorbereiden...")
    prepared_data = simulator.load_and_prepare_data(days_back)

    # Hardware-opties (aanschafcombinaties) uit de CSV — vrij aanpasbaar zonder code te wijzigen.
    options = build_hardware_options(HARDWARE_CSV, PV_CURRENT_WP,
                                     vat_reclaimable=INVESTMENT_VAT_RECLAIMABLE)
    logger.info(
        f"Detail-dataset bouwen ({len(options)} hardware-opties uit {HARDWARE_CSV}, "
        f"batterij-opties x 3 strategieën)..."
    )
    detail = simulator.build_detail_dataset(prepared_data, options)
    ranking_df = simulator.detail_to_ranking_df(detail)
    logger.info("Detail-dataset voltooid.")

    # Basis scenario's (standaardconfiguratie) voor de Markdown-samenvatting
    results = simulator.run_scenario_analysis(prepared_data)

    return results, ranking_df, detail

def generate_report(results: Dict[str, SimulationResult], ranking_df: pd.DataFrame,
                    detail: Dict, output_dir: str = "output") -> None:
    """Genereer een rapport van de simulatieresultaten."""
    logger.info("Rapport genereren...")
    reporter = SimulationReporter(output_dir)
    reporter.generate_report(results, ranking_df=ranking_df, detail=detail)
    logger.info("Rapport gegenereerd")

def parse_arguments():
    """Parseer command line argumenten."""
    parser = argparse.ArgumentParser(description="Thuisbatterij Simulator")
    parser.add_argument("--days", type=int, default=SIMULATION_DAYS,
                       help=f"Aantal dagen voor simulatie (standaard: {SIMULATION_DAYS})")
    parser.add_argument("--output", type=str, default="output",
                       help="Output directory voor rapporten (standaard: output)")
    parser.add_argument("--battery-capacity", type=float, default=BATTERY_CAPACITY_KWH,
                       help=f"Batterijcapaciteit in kWh (standaard: {BATTERY_CAPACITY_KWH})")
    parser.add_argument("--battery-charge-rate", type=float, default=BATTERY_MAX_CHARGE_RATE_KW,
                       help=f"Maximaal laadvermogen in kW (standaard: {BATTERY_MAX_CHARGE_RATE_KW})")
    parser.add_argument("--battery-discharge-rate", type=float, default=BATTERY_MAX_DISCHARGE_RATE_KW,
                       help=f"Maximaal ontlaadvermogen in kW (standaard: {BATTERY_MAX_DISCHARGE_RATE_KW})")
    parser.add_argument("--fixed-rate", type=float, default=FIXED_RATE,
                       help=f"Vast tarief in €/kWh (standaard: {FIXED_RATE})")
    parser.add_argument("--run-simulation", action="store_true", default=True,
                       help="Voer de simulatie uit")
    return parser.parse_args()

def update_config(args):
    """Update de globale configuratievariabelen op basis van command line argumenten."""
    global BATTERY_CAPACITY_KWH, BATTERY_MAX_CHARGE_RATE_KW, BATTERY_MAX_DISCHARGE_RATE_KW, FIXED_RATE

    if args.battery_capacity != BATTERY_CAPACITY_KWH:
        BATTERY_CAPACITY_KWH = args.battery_capacity
        logger.info(f"Batterijcapaciteit ingesteld op {args.battery_capacity} kWh")

    if args.battery_charge_rate != BATTERY_MAX_CHARGE_RATE_KW:
        BATTERY_MAX_CHARGE_RATE_KW = args.battery_charge_rate
        logger.info(f"Maximaal laadvermogen ingesteld op {args.battery_charge_rate} kW")

    if args.battery_discharge_rate != BATTERY_MAX_DISCHARGE_RATE_KW:
        BATTERY_MAX_DISCHARGE_RATE_KW = args.battery_discharge_rate
        logger.info(f"Maximaal ontlaadvermogen ingesteld op {args.battery_discharge_rate} kW")

    if args.fixed_rate != FIXED_RATE:
        FIXED_RATE = args.fixed_rate
        logger.info(f"Vast tarief ingesteld op €{args.fixed_rate}/kWh")

def print_config():
    """Print de huidige configuratie."""
    print("\nHuidige Configuratie:")
    print("=" * 50)
    print(f"Batterij Standaard:")
    print(f"  Capaciteit: {BATTERY_CAPACITY_KWH} kWh")
    print(f"  Max. laadvermogen: {BATTERY_MAX_CHARGE_RATE_KW} kW")
    print(f"  Max. ontlaadvermogen: {BATTERY_MAX_DISCHARGE_RATE_KW} kW")
    print(f"  Rondetapefficiëntie: {BATTERY_ROUND_TRIP_EFFICIENCY * 100}%")

    print(f"\nContract:")
    print(f"  Vast tarief: €{FIXED_RATE}/kWh")
    print(f"  Terugleververgoeding (vast): €{FIXED_FEED_IN_TARIFF}/kWh")
    print(f"  Energiebelasting (incl. BTW): €{ENERGY_TAX_INCL_VAT}/kWh")
    print(f"  Inkoopvergoeding (incl. BTW): €{PURCHASE_FEE_INCL_VAT}/kWh")
    print(f"  Verkoopvergoeding (incl. BTW): €{FEEDIN_FEE_INCL_VAT}/kWh")
    print(f"  BTW tarief: {round((VAT_RATE - 1) * 100)}%")
    _vat_basis = "ex BTW (terugvorderbaar)" if INVESTMENT_VAT_RECLAIMABLE else "incl. BTW (kostenpost)"
    print(f"  Aanschaf batterij: {_vat_basis}")
    print(f"  Salderingsregeling: UIT (Altijd afgeschaft per instructie)")

    print(f"\nSimulatie:")
    print(f"  Aantal dagen: {SIMULATION_DAYS}")
    print("=" * 50 + "\n")

def main():
    """Hoofd functie."""
    args = parse_arguments()
    update_config(args)
    print_config()

    if args.run_simulation:
        simulator = EnergySimulator()
        results, ranking_df, detail = run_optimization(simulator, args.days)
        generate_report(results, ranking_df, detail, args.output)

        print("\nRanglijst hardware-opties (hoogste jaarlijks rendement):")
        print("=" * 90)
        if ranking_df is not None and not ranking_df.empty:
            top = ranking_df.sort_values('Annual_Return_Pct', ascending=False).head(8)
            print(top[['Option', 'Strategy', 'Investment', 'Savings_vs_Dynamic',
                       'ROI_Years', 'Annual_Return_Pct', 'Self_Consumption']].to_string(index=False))
        else:
            print("Geen hardware-opties gevonden (controleer de CSV).")

        print("=" * 90)
        print(f"\nRapport gegenereerd in: {args.output}")

if __name__ == "__main__":
    main()