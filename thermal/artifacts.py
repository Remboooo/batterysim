"""Opslaan en laden van gekalibreerde thermal-artifacts."""

from __future__ import annotations

import hashlib
import json
import pickle
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from settings import CACHE_DIR

ARTIFACT_VERSION = 1
MODEL_FILENAME = "thermal_model.pkl"
PRESENCE_FILENAME = "thermal_presence_profile.pkl"


def _artifact_dir() -> Path:
    d = Path(CACHE_DIR)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _hash_payload(rooms: Dict[str, Any], outdoor_systems: Dict[str, Any]) -> Dict[str, Any]:
    """Alleen HA-relevante velden — notes/filters wijzigen de cache-sleutel niet."""
    slim_rooms = {
        rid: {"entities": cfg.get("entities", {})}
        for rid, cfg in rooms.items()
    }
    slim_outdoor = {
        sid: {k: v for k, v in cfg.items() if k in ("power", "energy", "rooms")}
        for sid, cfg in outdoor_systems.items()
    }
    return {"rooms": slim_rooms, "outdoor_systems": slim_outdoor}


def config_hash(rooms: Dict[str, Any], outdoor_systems: Dict[str, Any]) -> str:
    """Deterministische hash van ruimte-/sensorconfig (HA-entities)."""
    payload = json.dumps(_hash_payload(rooms, outdoor_systems), sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def model_path() -> Path:
    return _artifact_dir() / MODEL_FILENAME


def presence_path() -> Path:
    return _artifact_dir() / PRESENCE_FILENAME


def save_model(artifact: Dict[str, Any]) -> Path:
    path = model_path()
    artifact = dict(artifact)
    artifact.setdefault("version", ARTIFACT_VERSION)
    artifact.setdefault("calibrated_at", datetime.now(timezone.utc).isoformat())
    with open(path, "wb") as f:
        pickle.dump(artifact, f)
    return path


def load_model(*, require_hash: Optional[str] = None, force: bool = False) -> Dict[str, Any]:
    path = model_path()
    if not path.exists():
        raise FileNotFoundError(
            f"Geen thermal model artifact op {path}. Draai eerst: python main.py --thermal-calibrate"
        )
    with open(path, "rb") as f:
        artifact = pickle.load(f)
    if require_hash and not force:
        stored = artifact.get("config_hash")
        if stored and stored != require_hash:
            raise ValueError(
                f"Thermal config gewijzigd (hash {stored} != {require_hash}). "
                "Draai opnieuw: python main.py --thermal-calibrate --force-recalibrate"
            )
    return artifact


def save_presence_profile(profile: Dict[str, Any]) -> Path:
    path = presence_path()
    with open(path, "wb") as f:
        pickle.dump(profile, f)
    return path


def load_presence_profile() -> Dict[str, Any]:
    path = presence_path()
    if not path.exists():
        raise FileNotFoundError(
            f"Geen presence-profiel op {path}. Draai eerst: python main.py --thermal-calibrate"
        )
    with open(path, "rb") as f:
        return pickle.load(f)
