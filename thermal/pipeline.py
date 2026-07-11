"""Orchestratie: kalibratie, validatie en thermal simulatie."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Optional, Tuple

import pandas as pd

from settings import THERMAL_CALIBRATION_DAYS
from data.loader import DataLoader
from simulation.simulator import EnergySimulator
from thermal.artifacts import config_hash, load_model, load_presence_profile
from thermal.calibrate import calibrate_all
from thermal.frame_enrich import attach_pv_to_thermal
from thermal.loader import load_thermal_frame
from thermal.profile import build_thermal_profiles
from thermal.rooms_registry import get_outdoor_systems, get_thermal_rooms
from thermal.json_report import build_calibration_export, build_validation_export, write_json
from thermal.validate import validate_thermal
from thermal.validation_report import generate_validation_report

logger = logging.getLogger(__name__)


def _date_range(days: int):
    end = datetime.now(tz=timezone.utc).replace(tzinfo=None)
    start = end - timedelta(days=days)
    return start, end


def load_thermal_data(
    loader: DataLoader,
    target_index: pd.DatetimeIndex,
    days: int,
) -> pd.DataFrame:
    start, end = _date_range(days)
    return load_thermal_frame(loader, start, end, target_index)


def run_calibrate(
    simulator: EnergySimulator,
    days: int = THERMAL_CALIBRATION_DAYS,
    *,
    force: bool = False,
    json_path: Optional[str] = None,
) -> Dict:
    prepared = simulator.load_and_prepare_data(days)
    loader = simulator.data_loader
    thermal_df = attach_pv_to_thermal(load_thermal_data(loader, prepared.index, days), prepared)
    rooms = get_thermal_rooms()
    cfg_hash = config_hash(rooms, get_outdoor_systems())
    if not force:
        try:
            existing = load_model(require_hash=cfg_hash)
            logger.info("Bestaand thermal model geladen (hash %s)", cfg_hash)
            return existing
        except FileNotFoundError:
            pass
    logger.info("Thermal model kalibreren op %d dagen...", days)
    artifact = calibrate_all(thermal_df, rooms=rooms, calibration_days=days)
    if json_path:
        payload = build_calibration_export(artifact, days=days)
        path = write_json(payload, json_path)
        logger.info("Kalibratie-JSON: %s", path)
    return artifact


def run_validate(
    simulator: EnergySimulator,
    days: int = THERMAL_CALIBRATION_DAYS,
    *,
    output_path: Optional[str] = None,
    json_path: Optional[str] = None,
    write_html: bool = True,
    open_browser: bool = False,
) -> Tuple[Dict, Optional[Path], Optional[Path]]:
    prepared = simulator.load_and_prepare_data(days)
    loader = simulator.data_loader
    thermal_df = attach_pv_to_thermal(load_thermal_data(loader, prepared.index, days), prepared)
    rooms = get_thermal_rooms()
    cfg_hash = config_hash(rooms, get_outdoor_systems())
    artifact = load_model(require_hash=cfg_hash)
    validation = validate_thermal(thermal_df, artifact, prepared=prepared)

    html_path = None
    if write_html:
        html_path = generate_validation_report(thermal_df, validation, output_path=output_path)
        logger.info("Validatierapport: %s", html_path)
        if open_browser:
            import webbrowser
            webbrowser.open(html_path.resolve().as_uri())

    json_out = None
    if json_path:
        payload = build_validation_export(validation, days=days, artifact=artifact)
        json_out = write_json(payload, json_path)
        logger.info("Validatie-JSON: %s", json_out)

    return validation, html_path, json_out


def prepare_with_thermal(
    simulator: EnergySimulator,
    days: int,
) -> Tuple[pd.DataFrame, pd.DataFrame, Dict]:
    """Laad prepared data met thermal profile kolommen."""
    prepared = simulator.load_and_prepare_data(days)
    thermal_df = load_thermal_data(simulator.data_loader, prepared.index, days)
    rooms = get_thermal_rooms()
    artifact = load_model(require_hash=config_hash(rooms, get_outdoor_systems()))
    try:
        presence = load_presence_profile()
    except FileNotFoundError:
        presence = None
    enriched = build_thermal_profiles(prepared, thermal_df, artifact, presence_profile=presence)
    return enriched, thermal_df, artifact
