"""Drift-model per ruimte: simpel, data-gedreven, verslaat persistence.

Model:
    dT/dt = q0 + a·(T_out − T_room) + b·PV          (natuurlijke drift)
    dT/dt = drift + cooling_rate                      (airco koelen, vlak, ≤0)
    dT/dt = drift + heating_rate                       (airco verwarmen, vlak, ≥0)
    dT/dt = drift + cool_rate_per_kw · P_alloc          (koelen, vermogen-proportioneel, ≤0)
    dT/dt = drift + heat_rate_per_kw · P_alloc          (verwarmen, vermogen-proportioneel, ≥0)

``q0`` is interne warmtewinst (bewoning, gesloten deur, apparatuur) — niet nul
te veronderstellen. ``a`` en ``b`` worden fysisch geforceerd ≥ 0 (buiten kan
een kamer alleen richting buitentemp trekken, PV kan alleen opwarmen, nooit
afkoelen).

Op uurresolutie is de natuurlijke drift voor een goed geïsoleerde kamer vaak
kleiner dan de meetruis (deuren, bewoning, sensorkwantisatie) — een fit op
losse uurwaarden vindt dan vrijwel geen signaal (R² ≈ 0) en de teken van
``a``/``b`` is bij zo'n fit in feite willekeurig. Daarom wordt de drift-fit
gedaan op geaggregeerde vensters (meerdere aaneengesloten HVAC-off uren
tegelijk): per venster de gemiddelde (T_out−T_room) en PV tegen de
gemiddelde uurlijkse ΔT over dat venster. Het venster (uit
``FIT_WINDOW_CANDIDATES_H``) wordt per ruimte gekozen als degene met de beste
R² — in de praktijk meestal 6–24 uur, niet per se het langste beschikbare.

Cooling/heating rates blijven op uurresolutie gefit (daar is het HVAC-effect
zelf groot genoeg t.o.v. de ruis om direct te meten) — maar een vlakke rate
is een historisch gemiddelde over welke combinatie van kamers toevallig
gelijktijdig actief was, en onderschat dus wat één kamer alleen zou kunnen
(relevant voor "wat als ik deze kamer alleen preconditioneer"). Als
``alloc_kw`` (toegewezen vermogen per kamer per uur, uit
``thermal.power_alloc``) wordt meegegeven, wordt er ook een vermogens-
proportionele rate gefit (°C/h per kW); die wordt alleen gebruikt in
``simulate_drift`` als hij een lagere RMSE geeft dan de vlakke rate — per
kamer en modus apart (``cool_uses_power`` / ``heat_uses_power``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Tuple

import numpy as np
import pandas as pd
from scipy.optimize import lsq_linear

# Kandidaat-vensters (uren) voor de geaggregeerde drift-fit, langste eerst.
FIT_WINDOW_CANDIDATES_H: Tuple[int, ...] = (24, 12, 6, 3, 1)
# Minimum aantal geaggregeerde samples om een venster te overwegen.
MIN_FIT_SAMPLES = 100
# Absolute ondergrens (samples) om sowieso nog te proberen te fitten.
MIN_VIABLE_SAMPLES = 48


@dataclass
class DriftParams:
    """Gekalibreerde drift-parameters per ruimte."""
    a: float  # koppeling met buitentemperatuur (1/h)
    b: float  # zoninstraling (K per kWh PV)
    q0: float = 0.0  # interne warmtewinst (K/h, bewoning/apparatuur/gesloten deur)

    cooling_rate: float = 0.0   # temperatuurdaling per uur bij koelen (≤0, vlak)
    heating_rate: float = 0.0   # temperatuurstijging per uur bij verwarmen (≥0, vlak)

    cool_rate_per_kw: float = 0.0  # °C/h per kW toegewezen koelvermogen (≤0)
    heat_rate_per_kw: float = 0.0  # °C/h per kW toegewezen verwarmingsvermogen (≥0)
    cool_uses_power: bool = False  # True als de vermogens-proportionele rate beter fit dan vlak
    heat_uses_power: bool = False

    drift_rmse: float = 0.0   # uurresolutie RMSE van de drift-fit (vergelijkbaar met forecast-RMSE)
    drift_r2: float = 0.0     # R² van de gekozen geaggregeerde fit — betrouwbaarheidsmaat
    fit_window_hours: int = 1  # gekozen aggregatievenster
    n_fit_samples: int = 0     # aantal geaggregeerde samples in het gekozen venster
    n_off: int = 0
    n_cool: int = 0
    n_heat: int = 0


def _windowed_off_samples(
    meas_arr: np.ndarray,
    t_out_arr: np.ndarray,
    pv_arr: np.ndarray,
    off_mask: np.ndarray,
    window_h: int,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Bouw (mean_tdiff, mean_pv, gemiddelde uurlijkse dT) per aaneengesloten off-venster."""
    n = len(meas_arr)
    xs_td, xs_pv, ys = [], [], []
    for i in range(n - window_h):
        if not off_mask[i:i + window_h].all():
            continue
        t0, t1 = meas_arr[i], meas_arr[i + window_h]
        if not (np.isfinite(t0) and np.isfinite(t1)):
            continue
        tdseg = t_out_arr[i:i + window_h] - meas_arr[i:i + window_h]
        pvseg = pv_arr[i:i + window_h]
        if not (np.isfinite(tdseg).all() and np.isfinite(pvseg).all()):
            continue
        xs_td.append(tdseg.mean())
        xs_pv.append(pvseg.mean())
        ys.append((t1 - t0) / window_h)
    return np.array(xs_td), np.array(xs_pv), np.array(ys)


def _fit_constrained(t_diff: np.ndarray, pv: np.ndarray, y: np.ndarray) -> Tuple[np.ndarray, float]:
    """Fit [q0, a, b] met a,b ≥ 0 (fysisch: buiten/zon kunnen alleen richting opwarming trekken)."""
    X = np.column_stack([np.ones_like(t_diff), t_diff, pv])
    result = lsq_linear(X, y, bounds=([-np.inf, 0.0, 0.0], [np.inf, np.inf, np.inf]))
    pred = X @ result.x
    ss_res = np.sum((y - pred) ** 2)
    ss_tot = np.sum((y - y.mean()) ** 2)
    r2 = float(1 - ss_res / ss_tot) if ss_tot > 0 else 0.0
    return result.x, r2


def _fit_rate(x: np.ndarray, y: np.ndarray) -> float:
    """Rate (door de oorsprong) die y = rate·x het beste verklaart, of 0 als x overal 0 is."""
    denom = float(np.sum(x ** 2))
    return float(np.sum(x * y) / denom) if denom > 0 else 0.0


def fit_drift_model(
    thermal_df: pd.DataFrame,
    room_id: str,
    *,
    alloc_kw: Optional[pd.Series] = None,
) -> Optional[DriftParams]:
    """Fit drift + HVAC-effect op historische data.

    ``alloc_kw``: optioneel, toegewezen vermogen (kW) per uur voor deze kamer
    (uit ``thermal.power_alloc.allocate_all_rooms``) — indien gegeven wordt
    naast de vlakke cooling/heating rate ook een vermogens-proportionele
    rate gefit, en de beste van de twee (laagste RMSE) gekozen.
    """
    meas = thermal_df.get(f"{room_id}_temp")
    t_out = thermal_df.get("outdoor_temp")
    pv = pd.to_numeric(
        thermal_df.get("pv_production", pd.Series(0, index=thermal_df.index)),
        errors="coerce",
    ).fillna(0.0)

    if meas is None or t_out is None or len(meas) < 48:
        return None

    dT = meas.diff().shift(-1)
    t_diff = t_out - meas

    from thermal.controller import ha_replay_mode
    modes = np.array([ha_replay_mode(thermal_df.iloc[i], room_id) for i in range(len(thermal_df))])

    off_mask = (
        (modes == "off")
        & dT.notna().to_numpy()
        & t_diff.notna().to_numpy()
        & np.isfinite(t_diff.to_numpy())
    )
    n_off = int(off_mask.sum())
    if n_off < MIN_VIABLE_SAMPLES:
        return None

    meas_arr = meas.to_numpy()
    t_out_arr = t_out.to_numpy()
    pv_arr = pv.to_numpy()

    # --- Drift fit: kies per ruimte het aggregatievenster met de beste R² ---
    candidates = []
    for window_h in FIT_WINDOW_CANDIDATES_H:
        td, pvw, y = _windowed_off_samples(meas_arr, t_out_arr, pv_arr, off_mask, window_h)
        if len(td) < MIN_FIT_SAMPLES:
            continue
        coeffs, r2 = _fit_constrained(td, pvw, y)
        candidates.append((r2, window_h, len(td), coeffs))

    if not candidates:
        # Te weinig data voor het kleinste venster op de sample-drempel — val terug op 1h
        # zolang er nog minimaal MIN_VIABLE_SAMPLES samples zijn (zelfde ondergrens als voorheen).
        td, pvw, y = _windowed_off_samples(meas_arr, t_out_arr, pv_arr, off_mask, 1)
        if len(td) < MIN_VIABLE_SAMPLES:
            return None
        coeffs, r2 = _fit_constrained(td, pvw, y)
        candidates = [(r2, 1, len(td), coeffs)]

    r2, fit_window_hours, n_fit_samples, coeffs = max(candidates, key=lambda c: c[0])
    q0, a, b = (float(v) for v in coeffs)

    # --- Uurresolutie RMSE van de drift-fit (voor vergelijkbaarheid met forecast-metrics) ---
    y_hourly = dT[off_mask].to_numpy()
    pred_hourly = q0 + a * t_diff[off_mask].to_numpy() + b * pv[off_mask].to_numpy()
    drift_rmse = float(np.sqrt(np.mean((y_hourly - pred_hourly) ** 2)))

    alloc_kw_arr = alloc_kw.to_numpy() if alloc_kw is not None else None

    # --- Koel-effect (geforceerd ≤ 0), residual t.o.v. de gefitte drift-baseline ---
    cool_mask = (
        (modes == "cool")
        & dT.notna().to_numpy()
        & t_diff.notna().to_numpy()
    )
    cooling_rate = 0.0
    cool_rate_per_kw = 0.0
    cool_uses_power = False
    n_cool = int(cool_mask.sum())
    if n_cool > 24:
        drift_c = q0 + a * t_diff[cool_mask].to_numpy() + b * pv[cool_mask].to_numpy()
        actual_c = dT[cool_mask].to_numpy()
        resid_c = actual_c - drift_c
        cooling_rate = min(0.0, float(np.mean(resid_c)))  # forceer ≤ 0
        if alloc_kw_arr is not None:
            x = alloc_kw_arr[cool_mask]
            cool_rate_per_kw = min(0.0, _fit_rate(x, resid_c))
            rmse_flat = np.sqrt(np.mean((resid_c - cooling_rate) ** 2))
            rmse_power = np.sqrt(np.mean((resid_c - cool_rate_per_kw * x) ** 2))
            cool_uses_power = bool(rmse_power < rmse_flat)

    # --- Verwarmings-effect (geforceerd ≥ 0), residual t.o.v. de gefitte drift-baseline ---
    heat_mask = (
        (modes == "heat")
        & dT.notna().to_numpy()
        & t_diff.notna().to_numpy()
    )
    heating_rate = 0.0
    heat_rate_per_kw = 0.0
    heat_uses_power = False
    n_heat = int(heat_mask.sum())
    if n_heat > 24:
        drift_h = q0 + a * t_diff[heat_mask].to_numpy() + b * pv[heat_mask].to_numpy()
        actual_h = dT[heat_mask].to_numpy()
        resid_h = actual_h - drift_h
        heating_rate = max(0.0, float(np.mean(resid_h)))  # forceer ≥ 0
        if alloc_kw_arr is not None:
            x = alloc_kw_arr[heat_mask]
            heat_rate_per_kw = max(0.0, _fit_rate(x, resid_h))
            rmse_flat = np.sqrt(np.mean((resid_h - heating_rate) ** 2))
            rmse_power = np.sqrt(np.mean((resid_h - heat_rate_per_kw * x) ** 2))
            heat_uses_power = bool(rmse_power < rmse_flat)

    return DriftParams(
        a=a,
        b=b,
        q0=q0,
        cooling_rate=cooling_rate,
        heating_rate=heating_rate,
        cool_rate_per_kw=cool_rate_per_kw,
        heat_rate_per_kw=heat_rate_per_kw,
        cool_uses_power=cool_uses_power,
        heat_uses_power=heat_uses_power,
        drift_rmse=drift_rmse,
        drift_r2=r2,
        fit_window_hours=fit_window_hours,
        n_fit_samples=n_fit_samples,
        n_off=n_off,
        n_cool=n_cool,
        n_heat=n_heat,
    )


def _drift_per_hour(t_room: float, t_out: float, pv_kwh: float, params: DriftParams) -> float:
    """Bereken natuurlijke drift (°C/h), inclusief interne warmtewinst q0."""
    return params.q0 + params.a * (t_out - t_room) + params.b * pv_kwh


def simulate_drift(
    t_start: float,
    t_out_series: np.ndarray,
    pv_series: np.ndarray,
    hvac_modes: np.ndarray,
    params: DriftParams,
    dt_h: float = 1.0,
    *,
    alloc_kw_series: Optional[np.ndarray] = None,
) -> np.ndarray:
    """Simuleer temperatuurverloop met drift-model.

    ``alloc_kw_series``: toegewezen vermogen (kW) per stap voor deze kamer. Als gegeven
    én de gefitte ``cool_uses_power``/``heat_uses_power`` staat aan, wordt de
    vermogens-proportionele rate gebruikt i.p.v. de vlakke rate.
    """
    n = len(t_out_series)
    temps = np.full(n, np.nan)
    t = t_start

    for i in range(n):
        if not np.isfinite(t_out_series[i]):
            continue

        drift = dt_h * _drift_per_hour(t, t_out_series[i], pv_series[i], params)

        mode = hvac_modes[i] if i < len(hvac_modes) else "off"
        power = alloc_kw_series[i] if alloc_kw_series is not None else None
        if mode == "cool":
            if power is not None and params.cool_uses_power:
                drift += dt_h * params.cool_rate_per_kw * power
            else:
                drift += dt_h * params.cooling_rate
        elif mode == "heat":
            if power is not None and params.heat_uses_power:
                drift += dt_h * params.heat_rate_per_kw * power
            else:
                drift += dt_h * params.heating_rate

        t += drift
        temps[i] = t

    return temps


def simulate_open_loop_drift(
    thermal_df: pd.DataFrame,
    room_id: str,
    params: DriftParams,
    *,
    hvac_off: bool = False,
    reanchor_hours: int = 72,
    alloc_kw: Optional[pd.Series] = None,
) -> np.ndarray:
    """Open-loop simulatie met periodieke herankering."""
    from thermal.controller import ha_replay_mode

    n = len(thermal_df)
    t_out = thermal_df["outdoor_temp"].to_numpy(dtype=float)
    pv = pd.to_numeric(
        thermal_df.get("pv_production", pd.Series(0, index=thermal_df.index)),
        errors="coerce",
    ).fillna(0.0).to_numpy()
    meas = thermal_df.get(f"{room_id}_temp")
    meas_arr = meas.to_numpy(dtype=float) if meas is not None else np.full(n, np.nan)
    alloc_arr = alloc_kw.to_numpy() if alloc_kw is not None else None

    modes = np.array(["off"] * n) if hvac_off else np.array([
        ha_replay_mode(thermal_df.iloc[i], room_id) for i in range(n)
    ])

    temps = np.full(n, np.nan)
    i = 0

    while i < n:
        while i < n and not (np.isfinite(t_out[i]) and np.isfinite(meas_arr[i])):
            i += 1
        if i >= n:
            break

        end = min(i + reanchor_hours, n)
        seg = simulate_drift(
            float(meas_arr[i]), t_out[i:end], pv[i:end], modes[i:end], params,
            alloc_kw_series=alloc_arr[i:end] if alloc_arr is not None else None,
        )
        for j in range(len(seg)):
            if np.isfinite(seg[j]):
                temps[i + j] = seg[j]

        i = end

    return temps
