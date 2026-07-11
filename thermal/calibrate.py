"""Kalibratie van het drift-model per ruimte (instant, lineaire regressie)."""

from __future__ import annotations

from typing import Dict, Optional

from thermal.artifacts import save_model
from thermal.model import DriftParams, fit_drift_model
from thermal.rooms_registry import get_outdoor_systems, get_thermal_rooms


def calibrate_all(
    thermal_df,
    *,
    rooms: Optional[Dict] = None,
    outdoor_systems: Optional[Dict] = None,
    calibration_days: int = 365,
) -> Dict:
    """Kalibreer drift-model voor alle ruimtes."""
    rooms = rooms or get_thermal_rooms()
    outdoor_systems = outdoor_systems or get_outdoor_systems()
    
    from thermal.artifacts import config_hash
    cfg_hash = config_hash(rooms, outdoor_systems)
    
    room_results: Dict[str, Dict] = {}
    metrics: Dict = {"rooms": {}}
    
    print("Drift-model kalibratie:")
    for room_id, room_cfg in rooms.items():
        label = room_cfg.get("label", room_id)
        params = fit_drift_model(thermal_df, room_id)
        
        if params is None:
            print(f"  {label}: onvoldoende data")
            room_results[room_id] = {"label": label, "error": "insufficient_data"}
            continue
        
        room_results[room_id] = {
            "a": params.a,
            "b": params.b,
            "cooling_rate": params.cooling_rate,
            "heating_rate": params.heating_rate,
            "drift_rmse": params.drift_rmse,
            "n_off": params.n_off,
            "n_cool": params.n_cool,
            "n_heat": params.n_heat,
            "label": label,
            "outdoor_system": room_cfg.get("outdoor_system"),
        }
        
        metrics["rooms"][room_id] = {
            "drift_rmse": params.drift_rmse,
            "cooling_rate": params.cooling_rate,
            "heating_rate": params.heating_rate,
        }
        
        print(
            f"  {label}: a={params.a:.4f} b={params.b:.4f} "
            f"cool={params.cooling_rate:.3f}°C/h heat={params.heating_rate:.3f}°C/h "
            f"| drift-RMSE={params.drift_rmse:.3f}°C "
            f"(off={params.n_off} cool={params.n_cool} heat={params.n_heat})"
        )
    
    artifact = {
        "config_hash": cfg_hash,
        "calibration_days": calibration_days,
        "rooms": room_results,
        "outdoor_systems": outdoor_systems,
        "metrics": metrics,
        "model_type": "drift",
    }
    save_model(artifact)
    return artifact
