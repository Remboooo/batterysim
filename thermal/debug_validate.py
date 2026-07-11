"""Snelle thermal-validatie voor debug-loop (metrics + energie-sanity)."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from setup_check import require_local_config

require_local_config()

from data.loader import DataLoader
from settings import SIMULATION_DAYS
from simulation.simulator import EnergySimulator
from thermal.artifacts import load_model
from thermal.columns import hvac_energy_kwh
from thermal.eval_validation import energy_kwh_sanity, print_score, score_validation
from thermal.forecast_metrics import print_forecast_score, score_forecast_validation
from thermal.frame_enrich import attach_pv_to_thermal
from thermal.pipeline import load_thermal_data
from thermal.rooms_registry import get_outdoor_systems, get_thermal_rooms
from thermal.validate import validate_thermal


def run_debug(days: int | None = None, json_out: Path | None = None) -> int:
    days = days or SIMULATION_DAYS
    simulator = EnergySimulator()
    prepared = simulator.load_and_prepare_data(days)
    rooms = get_thermal_rooms()
    outdoor = get_outdoor_systems()
    print(f"Laden thermal data ({days}d, {len(prepared.index)} uur)...")
    thermal_df = attach_pv_to_thermal(
        load_thermal_data(simulator.data_loader, prepared.index, days),
        prepared,
    )

    total_kwh = 0.0
    for sys_id in outdoor:
        col = hvac_energy_kwh(sys_id)
        if col in thermal_df.columns:
            s = pd.to_numeric(thermal_df[col], errors="coerce").fillna(0)
            sys_kwh = float(s.sum())
            total_kwh += sys_kwh
            spikes = int((s > float(outdoor[sys_id].get("max_elec_kw", 8) * 1.5)).sum())
            print(f"  {col}: {sys_kwh:.0f} kWh/jaar · {spikes} spike-uren")
    print(f"  totaal outdoor: {total_kwh:.0f} kWh")
    for issue in energy_kwh_sanity(thermal_df, outdoor):
        print(f"  ! energie: {issue}")

    artifact = load_model()
    if artifact is None:
        print("Geen thermal_model.pkl — eerst --thermal-calibrate")
        return 2

    validation = validate_thermal(thermal_df, artifact, prepared=prepared)
    score = score_validation(thermal_df, validation)
    print_score(score)
    fc = score_forecast_validation(validation.get("forecast", {}))
    print_forecast_score(fc)

    if json_out:
        payload = {
            "generated_at": datetime.now(tz=timezone.utc).isoformat(),
            "days": days,
            "score_ok": score.ok,
            "issues": score.issues,
            "validation": validation,
        }
        json_out.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
        print(f"Debug-JSON: {json_out}")

    return 0 if fc.ok else 1


def main(argv: list[str] | None = None) -> int:
    argv = argv or sys.argv[1:]
    days = int(argv[0]) if argv else None
    json_path = Path(argv[1]) if len(argv) > 1 else None
    return run_debug(days=days, json_out=json_path)


if __name__ == "__main__":
    raise SystemExit(main())
