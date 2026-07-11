"""Programmatische beoordeling thermal-validatie (zelfde metrics als HTML-rapport)."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from thermal.columns import hvac_energy_kwh
from thermal.ventilation import closed_window_mask


@dataclass
class RoomScore:
    room_id: str
    rmse: float
    bias: float
    sim_mean: float
    meas_mean: float
    sim_max: float
    meas_max: float
    sim_range: float
    meas_range: float
    max_hourly_dsim: float


@dataclass
class ValidationScore:
    ok: bool
    issues: List[str]
    rooms: List[RoomScore]
    hvac_replay_err_pct: Optional[float]
    hvac_meas_kwh: float
    avg_rmse: float
    max_rmse: float


def score_validation(
    thermal_df: pd.DataFrame,
    validation: Dict,
    *,
    rooms: Optional[Dict] = None,
    rmse_limit: float = 2.0,
    max_err_limit: float = 6.0,
    max_range_excess: float = 4.0,
    hvac_replay_limit_pct: float = 5.0,
) -> ValidationScore:
    """Beoordeel validatie; ``ok`` als alle ruimtes binnen drempels vallen."""
    from thermal.rooms_registry import get_thermal_rooms

    issues: List[str] = []
    room_scores: List[RoomScore] = []
    sim_temps = validation.get("sim_temps", {})
    room_stats = validation.get("rooms", {})
    rooms = rooms or get_thermal_rooms()

    for room_id, stats in room_stats.items():
        sim_s = sim_temps.get(room_id)
        if sim_s is None:
            continue
        room_cfg = rooms.get(room_id, {})
        closed = closed_window_mask(thermal_df, room_id, room_cfg)
        sim = pd.Series(sim_s).dropna()
        meas_col = f"{room_id}_temp"
        if meas_col not in thermal_df.columns:
            continue
        meas = thermal_df[meas_col].reindex(sim.index)
        closed_aligned = closed.reindex(sim.index).fillna(False)
        m = sim.notna() & meas.notna() & closed_aligned.to_numpy()
        if not m.any():
            issues.append(f"{room_id}: geen overlap sim/meet")
            continue
        s = sim[m].astype(float)
        t = meas[m].astype(float)
        dsim = s.diff().abs()
        rs = RoomScore(
            room_id=room_id,
            rmse=float(stats.get("rmse") or np.nan),
            bias=float(stats.get("bias") or 0),
            sim_mean=float(s.mean()),
            meas_mean=float(t.mean()),
            sim_max=float(s.max()),
            meas_max=float(t.max()),
            sim_range=float(s.max() - s.min()),
            meas_range=float(t.max() - t.min()),
            max_hourly_dsim=float(dsim.max()) if dsim.notna().any() else 0.0,
        )
        room_scores.append(rs)
        if rs.rmse > rmse_limit:
            issues.append(f"{room_id}: RMSE {rs.rmse:.2f}°C > {rmse_limit}")
        if abs(rs.bias) > rmse_limit:
            issues.append(f"{room_id}: bias {rs.bias:+.2f}°C")
        if rs.sim_range - rs.meas_range > max_range_excess:
            issues.append(
                f"{room_id}: sim-bereik {rs.sim_range:.1f}°C vs meet {rs.meas_range:.1f}°C "
                f"(+{rs.sim_range - rs.meas_range:.1f}°C)"
            )
        if rs.sim_max - rs.meas_max > max_err_limit:
            issues.append(
                f"{room_id}: sim-max {rs.sim_max:.1f}°C vs meet-max {rs.meas_max:.1f}°C"
            )

    hvac = validation.get("hvac", {})
    replay_err = hvac.get("ha_replay_error_pct")
    meas_kwh = float(hvac.get("measured_kwh") or 0)
    if replay_err is not None and abs(replay_err) > hvac_replay_limit_pct:
        issues.append(f"HVAC HA-replay {replay_err:+.1f}% (limiet ±{hvac_replay_limit_pct}%)")

    rmse_vals = [r.rmse for r in room_scores if np.isfinite(r.rmse)]
    avg_rmse = float(np.mean(rmse_vals)) if rmse_vals else float("nan")
    max_rmse = float(np.max(rmse_vals)) if rmse_vals else float("nan")

    return ValidationScore(
        ok=len(issues) == 0,
        issues=issues,
        rooms=room_scores,
        hvac_replay_err_pct=replay_err,
        hvac_meas_kwh=meas_kwh,
        avg_rmse=avg_rmse,
        max_rmse=max_rmse,
    )


def energy_kwh_sanity(thermal_df: pd.DataFrame, outdoor_systems: Dict) -> List[str]:
    """Controleer of outdoor kWh/uur realistisch is."""
    issues = []
    for sys_id, cfg in outdoor_systems.items():
        col = hvac_energy_kwh(sys_id)
        if col not in thermal_df.columns:
            continue
        s = pd.to_numeric(thermal_df[col], errors="coerce").fillna(0)
        max_kwh = float(cfg.get("max_elec_kw", 8) or 8) * 1.5
        spikes = int((s > max_kwh).sum())
        if spikes:
            issues.append(f"{col}: {spikes} uren > {max_kwh:.1f} kWh")
        zero_frac = float((s <= 0).mean())
        if zero_frac > 0.95:
            issues.append(f"{col}: {100 * zero_frac:.0f}% uren nul energie")
    return issues


def print_score(score: ValidationScore) -> None:
    print(f"Validatie OK: {score.ok}")
    print(f"  gem. RMSE {score.avg_rmse:.2f}°C · max RMSE {score.max_rmse:.2f}°C · "
          f"HVAC gemeten {score.hvac_meas_kwh:.0f} kWh · replay {score.hvac_replay_err_pct}")
    for r in score.rooms:
        print(
            f"  {r.room_id}: RMSE {r.rmse:.2f}°C · sim {r.sim_mean:.1f}–{r.sim_max:.1f}°C · "
            f"meet {r.meas_mean:.1f}-{r.meas_max:.1f} C | max dsim/uur {r.max_hourly_dsim:.2f} C"
        )
    for issue in score.issues:
        print(f"  ! {issue}")


def main(argv: Optional[List[str]] = None) -> int:
    argv = argv or sys.argv[1:]
    json_path = Path(argv[0] if argv else "365d.json")
    if not json_path.exists():
        print(f"Geen bestand: {json_path}", file=sys.stderr)
        return 1
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    print(f"JSON {json_path}: verdict={payload.get('verdict', {}).get('level')} "
          f"avg_rmse={payload.get('verdict', {}).get('avg_rmse_c')}")
    return 0 if payload.get("verdict", {}).get("level") in ("good", "ok", "fair") else 1


if __name__ == "__main__":
    raise SystemExit(main())
