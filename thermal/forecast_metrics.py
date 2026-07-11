"""Doelen en beoordeling multi-horizon thermal voorspelling."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

import numpy as np

# Standaard doelen — open-loop en h=6 zijn leidend voor bruikbaarheid.
DEFAULT_HORIZONS = (1, 3, 6, 12, 24)
DEFAULT_TARGETS = {
    "open_loop_rmse_c": 3.0,
    "horizon_6_rmse_c": 1.5,
    "horizon_6_skill_max": 0.90,  # model moet ≥15% beter dan "temp blijft gelijk"
    "horizon_6_spike_frac_2c_max": 0.08,
    "one_step_rmse_c": 1.0,  # diagnostisch; mag niet de enige goede metric zijn
    "lag_hours_abs_max": 1.0,  # |best_lag| > 1 ⇒ voorspelt vooral "geen verandering"
    "open_loop_max_err_c": 10.0,
}


@dataclass
class ForecastTargets:
    open_loop_rmse_c: float = 3.0
    horizon_6_rmse_c: float = 1.5
    horizon_6_skill_max: float = 0.90
    horizon_6_spike_frac_2c_max: float = 0.08
    one_step_rmse_c: float = 1.0
    lag_hours_abs_max: float = 1.0
    open_loop_max_err_c: float = 10.0


@dataclass
class RoomForecastScore:
    room_id: str
    open_loop_rmse: float
    one_step_rmse: float
    horizon_rmse: Dict[int, float]
    horizon_skill: Dict[int, float]
    horizon_spike_2c: Dict[int, float]
    best_lag_h: float
    issues: List[str] = field(default_factory=list)


@dataclass
class ForecastValidationScore:
    ok: bool
    issues: List[str]
    rooms: List[RoomForecastScore]
    primary_horizon: int = 6


def score_room_forecast(room_id: str, metrics: Dict, targets: ForecastTargets) -> RoomForecastScore:
    issues: List[str] = []
    ol = metrics.get("open_loop", {})
    os_ = metrics.get("one_step", {})
    horizons = metrics.get("horizons", {})
    lag = metrics.get("lag", {})

    ol_rmse = float(metrics.get("open_loop_rmse", ol.get("rmse", np.nan)))
    os_rmse = float(metrics.get("one_step_rmse", os_.get("rmse", np.nan)))
    h_rmse: Dict[int, float] = {}
    h_skill: Dict[int, float] = {}
    h_spike: Dict[int, float] = {}

    for key, st in horizons.items():
        h = int(key)
        h_rmse[h] = float(st.get("rmse", np.nan))
        h_skill[h] = float(st.get("skill_vs_persistence", np.nan))
        h_spike[h] = float(st.get("spike_frac_2c", np.nan))

    if np.isfinite(ol_rmse) and ol_rmse > targets.open_loop_rmse_c:
        issues.append(f"open-loop RMSE {ol_rmse:.2f}°C > {targets.open_loop_rmse_c}")
    ol_max = float(ol.get("max_err", np.nan))
    if np.isfinite(ol_max) and ol_max > targets.open_loop_max_err_c:
        issues.append(f"open-loop max fout {ol_max:.1f}°C > {targets.open_loop_max_err_c}")

    h6 = horizons.get("6", {})
    h6_rmse = float(h6.get("rmse", np.nan))
    h6_skill = float(h6.get("skill_vs_persistence", np.nan))
    h6_spike = float(h6.get("spike_frac_2c", np.nan))
    if np.isfinite(h6_rmse) and h6_rmse > targets.horizon_6_rmse_c:
        issues.append(f"h=6 RMSE {h6_rmse:.2f}°C > {targets.horizon_6_rmse_c}")
        if np.isfinite(h6_skill) and h6_skill > targets.horizon_6_skill_max:
            issues.append(
                f"h=6 skill {h6_skill:.2f} - model niet beter dan 'temp constant' "
                f"(doel <={targets.horizon_6_skill_max})"
            )
    if np.isfinite(h6_spike) and h6_spike > targets.horizon_6_spike_frac_2c_max:
        issues.append(f"h=6 spike-rate >2°C: {100 * h6_spike:.1f}%")

    best_lag = float(lag.get("best_lag_h", np.nan))
    if np.isfinite(best_lag) and abs(best_lag) > targets.lag_hours_abs_max:
        issues.append(
            f"sim lijkt {abs(best_lag):.0f}u achter te lopen (best_lag={best_lag:+.0f})"
        )

    if np.isfinite(os_rmse) and os_rmse <= targets.one_step_rmse_c:
        if np.isfinite(ol_rmse) and ol_rmse > targets.open_loop_rmse_c * 1.5:
            issues.append(
                f"one-step ({os_rmse:.2f}°C) goed maar open-loop ({ol_rmse:.2f}°C) slecht — "
                "metrics waren te optimistisch"
            )

    return RoomForecastScore(
        room_id=room_id,
        open_loop_rmse=ol_rmse,
        one_step_rmse=os_rmse,
        horizon_rmse=h_rmse,
        horizon_skill=h_skill,
        horizon_spike_2c=h_spike,
        best_lag_h=best_lag,
        issues=issues,
    )


def score_forecast_validation(
    room_metrics: Dict[str, Dict],
    *,
    targets: Optional[ForecastTargets] = None,
    rooms: Optional[Dict] = None,
) -> ForecastValidationScore:
    from thermal.rooms_registry import get_thermal_rooms

    targets = targets or ForecastTargets()
    rooms = rooms or get_thermal_rooms()
    scored: List[RoomForecastScore] = []
    all_issues: List[str] = []
    for room_id, m in room_metrics.items():
        rs = score_room_forecast(room_id, m, targets)
        scored.append(rs)
        optional = bool((rooms.get(room_id) or {}).get("forecast_optional"))
        for issue in rs.issues:
            if optional:
                continue
            all_issues.append(f"{room_id}: {issue}")
    return ForecastValidationScore(ok=len(all_issues) == 0, issues=all_issues, rooms=scored)


def print_forecast_score(score: ForecastValidationScore) -> None:
    print(f"Forecast validatie OK: {score.ok}")
    for r in score.rooms:
        h6 = r.horizon_rmse.get(6, float("nan"))
        sk6 = r.horizon_skill.get(6, float("nan"))
        print(
            f"  {r.room_id}: open-loop {r.open_loop_rmse:.2f}°C · one-step {r.one_step_rmse:.2f}°C · "
            f"h=6 {h6:.2f}°C (skill {sk6:.2f}) · lag {r.best_lag_h:+.0f}u"
        )
    for issue in score.issues:
        print(f"  ! {issue}")
