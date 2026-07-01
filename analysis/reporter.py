"""
Rapportage module voor de thuisbatterij simulator.

Genereert het interactieve HTML-rapport via ``html_reporter.py``.
"""

from datetime import datetime
from typing import Dict, Optional
from pathlib import Path

from analysis.html_reporter import HTMLSimulationReporter


class SimulationReporter:
    """Genereert het interactieve HTML-rapport."""

    def generate_report(self, ranking_df=None, detail: Optional[Dict] = None,
                        output_path: Optional[str] = None) -> Path:
        """Schrijf het HTML-rapport naar ``output_path`` (of een timestamped default)."""
        if output_path is None:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            output_path = f"simulatie_rapport_{timestamp}.html"
        path = Path(output_path)
        HTMLSimulationReporter(str(path)).generate_html_report(
            ranking_df=ranking_df, detail=detail)
        print(f"Rapport gegenereerd: {path.resolve()}")
        return path.resolve()
