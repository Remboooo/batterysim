"""
Rapportage module voor de thuisbatterij simulator.

Deze module is een dunne wrapper rond de HTML-reporter: ze genereert het
interactieve HTML-rapport en schrijft daarnaast een Markdown-samenvatting.
De oude matplotlib-grafiekensuite is vervangen door ``html_reporter.py``.
"""

import pandas as pd
from datetime import datetime
from typing import Dict, Optional
from pathlib import Path

from analysis.html_reporter import HTMLSimulationReporter
from simulation.simulator import SimulationResult


class SimulationReporter:
    """Genereert het HTML-rapport en een Markdown-samenvatting."""

    def __init__(self, output_dir: str = "output"):
        """
        Args:
            output_dir: Directory voor het opslaan van output.
        """
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def generate_report(self, results: Dict[str, SimulationResult],
                        ranking_df: Optional[pd.DataFrame] = None,
                        detail: Optional[Dict] = None,
                        base_filename: str = "simulatie_rapport") -> None:
        """
        Genereer een volledig rapport (HTML + Markdown-samenvatting).

        Args:
            results: Dictionary met simulatieresultaten per scenario.
            ranking_df: Optionele ranglijst van hardware-opties (op ROI).
            detail: Optionele compacte dataset voor de interactieve verkenner.
            base_filename: Basis bestandsnaam voor de output-map.
        """
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        report_dir = self.output_dir / f"{base_filename}_{timestamp}"
        report_dir.mkdir(parents=True, exist_ok=True)

        html_reporter = HTMLSimulationReporter(str(report_dir))
        html_reporter.generate_html_report(results, ranking_df=ranking_df, detail=detail)

        self._generate_summary_report(results, report_dir)

        print(f"Rapport gegenereerd in: {report_dir}")

    def _generate_summary_report(self, results: Dict[str, SimulationResult], report_dir: Path) -> None:
        """Schrijf een samenvattend Markdown-rapport."""
        with open(report_dir / "samenvatting.md", "w", encoding="utf-8") as f:
            f.write("# Thuisbatterij Simulatie Rapport\n\n")
            f.write(f"Gegenereerd op: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n")

            # Algemene configuratie
            f.write("## Configuratie\n\n")
            first_result = next(iter(results.values()))
            config = first_result.config

            f.write(f"- Batterijcapaciteit: {config['battery_capacity_kwh']} kWh\n")
            f.write(f"- Maximaal laadvermogen: {config['battery_max_charge_kw']} kW\n")
            f.write(f"- Maximaal ontlaadvermogen: {config['battery_max_discharge_kw']} kW\n")
            f.write(f"- EV laadvermogen: {config.get('ev_max_charge_kw', 11.0)} kW\n")
            f.write(f"- Vast tarief: €{config.get('fixed_rate', 0.25)}/kWh\n")
            f.write(f"- Terugleververgoeding: €{config.get('fixed_feed_in_tariff', 0.05)}/kWh\n\n")

            # Scenario vergelijking
            f.write("## Scenario Vergelijking\n\n")
            f.write("| Scenario | Totale Kosten (€) | Besparing vs Vast (€) | Besparing vs Dynamisch (€) | Zelfverbruik (%) |\n")
            f.write("|----------|-------------------|-----------------------|---------------------------|------------------|\n")

            for scenario_name, result in results.items():
                summary = result.summary
                f.write(f"| {scenario_name.capitalize()} | {summary['total_scenario_cost_euro']} | "
                        f"{summary['savings_vs_fixed_euro']} ({summary['savings_vs_fixed_percent']}%) | "
                        f"{summary['savings_vs_dynamic_euro']} ({summary['savings_vs_dynamic_percent']}%) | "
                        f"{summary['self_consumption_rate']}% |\n")

            f.write("\n")

            # Beste scenario
            best_scenario = min(results.items(), key=lambda x: x[1].summary['total_scenario_cost_euro'])
            f.write("## Aanbeveling\n\n")
            f.write(f"Het meest kosteneffectieve scenario is **{best_scenario[0].capitalize()}** "
                    f"met totale jaarlijkse kosten van €{best_scenario[1].summary['total_scenario_cost_euro']:.2f}.\n")
            f.write(f"Dit levert een besparing op van €{best_scenario[1].summary['savings_vs_fixed_euro']:.2f} "
                    f"({best_scenario[1].summary['savings_vs_fixed_percent']:.1f}%) ten opzichte van een vast contract.\n\n")

            # Belangrijke inzichten
            f.write("## Belangrijke Inzichten\n\n")

            max_self_consumption = max(r.summary['self_consumption_rate'] for r in results.values())
            best_self_consumption = [name for name, r in results.items() if r.summary['self_consumption_rate'] == max_self_consumption][0]
            f.write(f"- **Zelfverbruik**: Het {best_self_consumption} scenario bereikt het hoogste zelfverbruik "
                    f"van zonne-energie ({max_self_consumption}%).\n")

            min_grid_import = min(r.summary['total_grid_import_kwh'] for r in results.values())
            best_grid_import = [name for name, r in results.items() if r.summary['total_grid_import_kwh'] == min_grid_import][0]
            f.write(f"- **Gridafhankelijkheid**: Het {best_grid_import} scenario minimaliseert de grid import "
                    f"({min_grid_import} kWh).\n")

            if "combined" in results:
                combined_result = results["combined"]
                f.write(f"- **Batterijgebruik**: In het gecombineerde scenario werd de batterij gemiddeld gebruikt "
                        f"tot {combined_result.summary['avg_battery_soc']}% van de capaciteit, met "
                        f"{combined_result.summary['total_battery_cycles']} volledige cycli.\n")
