"""JSON-export voor thermal validatie/kalibratie (machine-leesbaar, CI/agent-vriendelijk)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from thermal.rooms_registry import get_thermal_rooms


def _json_default(obj: Any) -> Any:
    if isinstance(obj, (datetime,)):
        return obj.isoformat()
    if hasattr(obj, "item"):
        try:
            return obj.item()
        except (ValueError, AttributeError):
            pass
    raise TypeError(f"Object niet JSON-serialiseerbaar: {type(obj)!r}")


def write_json(data: Dict[str, Any], path: str | Path) -> Path:
    """Schrijf dict naar JSON (UTF-8, ingesprongen)."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, default=_json_default)
    return out.resolve()


def build_validation_export(
    validation: Dict,
    *,
    days: int,
    artifact: Optional[Dict] = None,
) -> Dict[str, Any]:
    """Maak een platte JSON-structuur zonder grote tijdreeksen."""
    meta = validation.get("meta", {})
    hvac = validation.get("hvac", {})
    rooms = validation.get("rooms", {})
    diag = validation.get("diagnostics", {})

    room_defs = get_thermal_rooms()
    room_export = {}
    for room_id, st in rooms.items():
        label = meta.get("room_labels", {}).get(room_id, room_id)
        entry = {
            "label": label,
            **{k: v for k, v in st.items() if k != "sim_temps"},
        }
        notes = room_defs.get(room_id, {}).get("notes")
        if notes:
            entry["notes"] = notes
        room_export[room_id] = entry
    export = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "days": days,
        "period": {
            "start": meta.get("period_start"),
            "end": meta.get("period_end"),
            "steps": meta.get("period_steps"),
            "total_steps": meta.get("total_steps"),
            "outdoor_temp_coverage": meta.get("outdoor_temp_coverage"),
            "temp_coverage": meta.get("temp_coverage"),
            "min_temp_coverage": meta.get("min_temp_coverage"),
            "overlap_period": meta.get("overlap_period"),
            "data_quality": meta.get("data_quality"),
        },
        "verdict": validation.get("verdict"),
        "hvac": {
            **hvac,
            "notes": {
                "physics": "1R1C-modi + operating-overlay + cap op gemeten outdoor/uur (validatie)",
                "ha_replay": "HA operating + verdeling gemeten kWh (datapipeline-sanity, ~0% verwacht)",
            },
        },
        "rooms": room_export,
        "diagnostics": diag,
        "artifact_metrics": validation.get("artifact_metrics", {}),
    }
    if artifact is not None:
        export["artifact"] = {
            "config_hash": artifact.get("config_hash"),
            "calibration_days": artifact.get("calibration_days"),
            "rooms": artifact.get("rooms"),
        }
    return export


def build_calibration_export(artifact: Dict, *, days: int) -> Dict[str, Any]:
    """JSON-samenvatting na kalibratie."""
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "days": days,
        "config_hash": artifact.get("config_hash"),
        "calibration_days": artifact.get("calibration_days"),
        "rooms": artifact.get("rooms"),
        "metrics": artifact.get("metrics"),
        "outdoor_systems": artifact.get("outdoor_systems"),
    }
