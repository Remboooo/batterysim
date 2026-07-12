"""Kalibratie van het drift-model per ruimte (instant, lineaire regressie)."""

from __future__ import annotations

from typing import Dict, Optional

from thermal.artifacts import save_model
from thermal.model import DriftParams, fit_drift_model
from thermal.power_alloc import allocate_all_rooms
from thermal.rooms_registry import get_outdoor_systems, get_thermal_rooms

# Onder deze R² is het gevonden verband in de aggregatie-fit niet betrouwbaar
# te onderscheiden van ruis — de gerapporteerde a/b/q0 zijn dan laag-vertrouwen.
LOW_CONFIDENCE_R2 = 0.05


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

    alloc_by_room = allocate_all_rooms(thermal_df, rooms, outdoor_systems)

    room_results: Dict[str, Dict] = {}
    metrics: Dict = {"rooms": {}}

    print("Drift-model kalibratie:")
    for room_id, room_cfg in rooms.items():
        label = room_cfg.get("label", room_id)
        params = fit_drift_model(thermal_df, room_id, alloc_kw=alloc_by_room.get(room_id))

        if params is None:
            print(f"  {label}: onvoldoende data")
            room_results[room_id] = {"label": label, "error": "insufficient_data"}
            continue

        room_results[room_id] = {
            "a": params.a,
            "b": params.b,
            "q0": params.q0,
            "cooling_rate": params.cooling_rate,
            "heating_rate": params.heating_rate,
            "cool_rate_per_kw": params.cool_rate_per_kw,
            "heat_rate_per_kw": params.heat_rate_per_kw,
            "cool_uses_power": params.cool_uses_power,
            "heat_uses_power": params.heat_uses_power,
            "drift_rmse": params.drift_rmse,
            "drift_r2": params.drift_r2,
            "fit_window_hours": params.fit_window_hours,
            "n_fit_samples": params.n_fit_samples,
            "n_off": params.n_off,
            "n_cool": params.n_cool,
            "n_heat": params.n_heat,
            "label": label,
            "outdoor_system": room_cfg.get("outdoor_system"),
        }

        metrics["rooms"][room_id] = {
            "drift_rmse": params.drift_rmse,
            "drift_r2": params.drift_r2,
            "cooling_rate": params.cooling_rate,
            "heating_rate": params.heating_rate,
        }

        low_conf = " ⚠️ laag-vertrouwen (R² < %.2f)" % LOW_CONFIDENCE_R2 if params.drift_r2 < LOW_CONFIDENCE_R2 else ""
        cool_kind = f"{params.cool_rate_per_kw:+.3f}°C/h/kW" if params.cool_uses_power else f"{params.cooling_rate:+.3f}°C/h (vlak)"
        heat_kind = f"{params.heat_rate_per_kw:+.3f}°C/h/kW" if params.heat_uses_power else f"{params.heating_rate:+.3f}°C/h (vlak)"
        print(
            f"  {label}: q0={params.q0:+.4f} a={params.a:.4f} b={params.b:.4f} "
            f"cool={cool_kind} heat={heat_kind} "
            f"| venster={params.fit_window_hours}h R²={params.drift_r2:.3f} drift-RMSE={params.drift_rmse:.3f}°C "
            f"(n_fit={params.n_fit_samples} off={params.n_off} cool={params.n_cool} heat={params.n_heat})"
            f"{low_conf}"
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
