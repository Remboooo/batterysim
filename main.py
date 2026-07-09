#!/usr/bin/env python3
"""
Hoofdprogramma voor de thuisbatterij simulator.

Dit script voert de volledige simulatie uit en genereert het HTML-rapport.
"""

import argparse
import logging
import sys
import webbrowser
from pathlib import Path

from setup_check import require_local_config

require_local_config()

from settings import (
    BATTERY_ROUND_TRIP_EFFICIENCY,
    FIXED_RATE,
    FIXED_FEED_IN_TARIFF,
    ENERGY_TAX_INCL_VAT,
    PURCHASE_FEE_INCL_VAT,
    FEEDIN_FEE_INCL_VAT,
    VAT_RATE,
    SIMULATION_DAYS,
    PV_CURRENT_WP,
    HARDWARE_CSV,
    INVESTMENT_VAT_RECLAIMABLE,
    HA_DATA_SOURCE,
    TIME_RESOLUTION_MINUTES,
    has_current_pv,
    has_ev_charging,
)
from simulation.simulator import EnergySimulator
from analysis.reporter import SimulationReporter
from data.loader import DataFetchError
from hardware import build_hardware_options

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


def run_optimization(simulator: EnergySimulator, days_back: int = 365):
    """Bouw alle simulatiedata op voor het interactieve rapport."""
    logger.info("Data laden en voorbereiden...")
    prepared_data = simulator.load_and_prepare_data(days_back)

    options = build_hardware_options(HARDWARE_CSV, float(PV_CURRENT_WP or 0),
                                     vat_reclaimable=INVESTMENT_VAT_RECLAIMABLE)
    logger.info(
        f"Detail-dataset bouwen ({len(options)} hardware-opties uit {HARDWARE_CSV}, "
        f"batterij-opties x 3 strategieën)..."
    )
    detail = simulator.build_detail_dataset(prepared_data, options)
    ranking_df = simulator.detail_to_ranking_df(detail)
    logger.info("Detail-dataset voltooid.")
    return ranking_df, detail


def generate_report(ranking_df, detail, output_path: str | None = None,
                    open_browser: bool = True) -> Path:
    """Genereer het HTML-rapport en open het optioneel in de browser."""
    logger.info("Rapport genereren...")
    path = SimulationReporter().generate_report(
        ranking_df=ranking_df, detail=detail, output_path=output_path)
    if open_browser:
        webbrowser.open(path.as_uri())
    return path


def parse_arguments():
    parser = argparse.ArgumentParser(description="Thuisbatterij Simulator")
    parser.add_argument("--days", type=int, default=SIMULATION_DAYS,
                        help=f"Aantal dagen voor simulatie (standaard: {SIMULATION_DAYS})")
    parser.add_argument("--output", type=str, default=None,
                        help="Pad naar het HTML-rapport "
                             "(standaard: simulatie_rapport_<timestamp>.html)")
    parser.add_argument("--no-open", action="store_true",
                        help="Open het rapport niet automatisch in de browser")
    parser.add_argument("--cache-only", action="store_true",
                        help="Gebruik alleen gecachte data; haal geen nieuwe data op")
    return parser.parse_args()


def print_config():
    print("\nHuidige Configuratie:")
    print("=" * 50)
    print("Batterij:")
    print(f"  Hardware-opties uit: {HARDWARE_CSV}")
    print(f"  Roundtrip-efficiëntie: {BATTERY_ROUND_TRIP_EFFICIENCY * 100}%")

    print("\nContract:")
    print(f"  Vast tarief: €{FIXED_RATE}/kWh")
    print(f"  Terugleververgoeding (vast): €{FIXED_FEED_IN_TARIFF}/kWh")
    print(f"  Energiebelasting (incl. BTW): €{ENERGY_TAX_INCL_VAT}/kWh")
    print(f"  Inkoopvergoeding (incl. BTW): €{PURCHASE_FEE_INCL_VAT}/kWh")
    print(f"  Verkoopvergoeding (incl. BTW): €{FEEDIN_FEE_INCL_VAT}/kWh")
    print(f"  BTW tarief: {round((VAT_RATE - 1) * 100)}%")
    _vat_basis = "ex BTW (terugvorderbaar)" if INVESTMENT_VAT_RECLAIMABLE else "incl. BTW (kostenpost)"
    print(f"  Aanschaf batterij: {_vat_basis}")
    print("  Salderingsregeling: UIT")

    print("\nData:")
    _source_label = (
        "long-term statistics (uur)"
        if HA_DATA_SOURCE == "statistics"
        else "recorder history"
    )
    _resolution_label = (
        f"{TIME_RESOLUTION_MINUTES} min"
        if TIME_RESOLUTION_MINUTES == 15
        else "60 min (uur)"
    )
    print(f"  HA-databron: {_source_label}")
    print(f"  Tijdresolutie: {_resolution_label}")
    print(f"  PV: {'gemeten (' + str(int(PV_CURRENT_WP or 0)) + ' Wp)' if has_current_pv() else 'geen / hypothetisch uit CSV'}")
    print(f"  EV: {'ingeschakeld' if has_ev_charging() else 'uitgeschakeld'}")
    print(f"  Simulatieperiode: {SIMULATION_DAYS} dagen")
    print("=" * 50 + "\n")


def validate_runtime_config() -> None:
    """Extra controle vóór de simulatie (settings valideert al bij import)."""
    if HA_DATA_SOURCE == "statistics" and TIME_RESOLUTION_MINUTES != 60:
        print(
            "Fout: HA_DATA_SOURCE='statistics' vereist TIME_RESOLUTION_MINUTES=60.\n"
            "Long-term statistics zijn alleen op uurbasis beschikbaar voor periodes van ~1 jaar.\n"
            "Zet TIME_RESOLUTION_MINUTES op 60, of gebruik HA_DATA_SOURCE='history' "
            "voor kwartiersimulatie."
        )
        sys.exit(1)


def main():
    args = parse_arguments()
    validate_runtime_config()
    print_config()

    try:
        simulator = EnergySimulator(cache_only=args.cache_only)
        ranking_df, detail = run_optimization(simulator, args.days)
        report_path = generate_report(
            ranking_df, detail, output_path=args.output, open_browser=not args.no_open)
    except ValueError as e:
        logger.error("%s", e)
        sys.exit(1)
    except DataFetchError as e:
        logger.error("Data ophalen mislukt: %s", e)
        sys.exit(1)

    print("\nRanglijst hardware-opties (hoogste jaarlijks rendement):")
    print("=" * 90)
    if ranking_df is not None and not ranking_df.empty:
        top = ranking_df.sort_values('Annual_Return_Pct', ascending=False).head(8)
        print(top[['Option', 'Strategy', 'Investment', 'Savings_vs_Dynamic',
                   'ROI_Years', 'Annual_Return_Pct', 'Self_Consumption']].to_string(index=False))
    else:
        print("Geen hardware-opties gevonden (controleer de CSV).")
    print("=" * 90)
    print(f"\nRapport: {report_path}")


if __name__ == "__main__":
    main()
