"""Orchestratie: kalibratie, validatie en HTML-rapportage voor drift-model."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Optional, Tuple

import numpy as np
import pandas as pd

from settings import THERMAL_CALIBRATION_DAYS
from data.loader import DataLoader
from simulation.simulator import EnergySimulator
from thermal.artifacts import config_hash, load_model
from thermal.calibrate import calibrate_all
from thermal.columns import hvac_power_kw
from thermal.frame_enrich import attach_pv_to_thermal
from thermal.loader import load_thermal_frame
from thermal.rooms_registry import get_outdoor_systems, get_thermal_rooms

logger = logging.getLogger(__name__)


def _hvac_increment(mode: str, j: int, params, alloc_arr: Optional[np.ndarray]) -> float:
    """HVAC-bijdrage (°C/h) op stap j: vermogens-proportioneel als beschikbaar en beter, anders vlak."""
    if mode == "cool":
        if alloc_arr is not None and params.cool_uses_power:
            return params.cool_rate_per_kw * alloc_arr[j]
        return params.cooling_rate
    if mode == "heat":
        if alloc_arr is not None and params.heat_uses_power:
            return params.heat_rate_per_kw * alloc_arr[j]
        return params.heating_rate
    return 0.0


def _date_range(days: int):
    end = datetime.now(tz=timezone.utc).replace(tzinfo=None)
    start = end - timedelta(days=days)
    return start, end


def load_thermal_data(loader: DataLoader, target_index: pd.DatetimeIndex, days: int) -> pd.DataFrame:
    start, end = _date_range(days)
    return load_thermal_frame(loader, start, end, target_index)


def run_calibrate(
    simulator: EnergySimulator,
    days: int = THERMAL_CALIBRATION_DAYS,
    *,
    force: bool = False,
) -> Dict:
    """Kalibreer drift-model voor alle ruimtes (standaard: volledige dataset)."""
    prepared = simulator.load_and_prepare_data(days)
    loader = simulator.data_loader
    thermal_df = attach_pv_to_thermal(load_thermal_data(loader, prepared.index, days), prepared)
    rooms = get_thermal_rooms()
    cfg_hash = config_hash(rooms, get_outdoor_systems())
    
    if not force:
        try:
            existing = load_model(require_hash=cfg_hash)
            if existing.get("model_type") == "drift":
                logger.info("Bestaand drift-model geladen (hash %s)", cfg_hash)
                return existing
        except (FileNotFoundError, ValueError):
            pass
    
    logger.info("Drift-model kalibreren op %d dagen...", days)
    return calibrate_all(thermal_df, rooms=rooms, calibration_days=days)


def run_validate(
    simulator: EnergySimulator,
    days: int = THERMAL_CALIBRATION_DAYS,
    *,
    output_path: Optional[str] = None,
) -> Tuple[Dict, Path]:
    """Valideer drift-model en genereer HTML-rapport (timestamped default pad als output_path leeg is)."""
    from thermal.model import DriftParams, simulate_drift, simulate_open_loop_drift, _drift_per_hour
    from thermal.controller import ha_replay_mode
    from thermal.power_alloc import allocate_all_rooms

    prepared = simulator.load_and_prepare_data(days)
    loader = simulator.data_loader
    thermal_df = attach_pv_to_thermal(load_thermal_data(loader, prepared.index, days), prepared)
    rooms = get_thermal_rooms()
    outdoor_systems = get_outdoor_systems()
    artifact = load_model(require_hash=config_hash(rooms, outdoor_systems))
    alloc_by_room = allocate_all_rooms(thermal_df, rooms, outdoor_systems)

    validation: Dict = {"rooms": {}, "forecast": {}}
    sim_data: Dict = {}

    t_out_arr = thermal_df["outdoor_temp"].to_numpy(dtype=float)
    pv_arr = pd.to_numeric(
        thermal_df.get("pv_production", pd.Series(0, index=thermal_df.index)),
        errors="coerce",
    ).fillna(0.0).to_numpy()

    for room_id in rooms:
        r = artifact["rooms"].get(room_id, {})
        if "a" not in r:
            continue

        params = DriftParams(
            a=r["a"], b=r["b"], q0=r.get("q0", 0.0),
            cooling_rate=r.get("cooling_rate", 0),
            heating_rate=r.get("heating_rate", 0),
            cool_rate_per_kw=r.get("cool_rate_per_kw", 0.0),
            heat_rate_per_kw=r.get("heat_rate_per_kw", 0.0),
            cool_uses_power=r.get("cool_uses_power", False),
            heat_uses_power=r.get("heat_uses_power", False),
        )
        alloc_arr = alloc_by_room[room_id].to_numpy() if room_id in alloc_by_room else None

        modes = np.array([ha_replay_mode(thermal_df.iloc[i], room_id) for i in range(len(thermal_df))])
        meas = thermal_df.get(f"{room_id}_temp")
        meas_arr = meas.to_numpy(dtype=float) if meas is not None else np.full(len(thermal_df), np.nan)

        # --- Rolling h=6 forecast ---
        h = 6
        errors, pers_errors, forecasts = [], [], np.full(len(thermal_df), np.nan)

        for i in range(len(thermal_df) - h):
            if not np.isfinite(meas_arr[i]):
                continue
            if not all(np.isfinite(t_out_arr[j]) and np.isfinite(meas_arr[j]) for j in range(i, i + h + 1)):
                continue

            t = float(meas_arr[i])
            for j in range(i + 1, i + h + 1):
                drift = _drift_per_hour(t, t_out_arr[j], pv_arr[j], params)
                m = modes[j] if j < len(modes) else "off"
                drift += _hvac_increment(m, j, params, alloc_arr)
                t += drift

            forecasts[i + h] = t
            errors.append(t - meas_arr[i + h])
            pers_errors.append(meas_arr[i] - meas_arr[i + h])

        h6_rmse = float(np.sqrt(np.mean(np.array(errors) ** 2))) if errors else float("nan")
        pers_rmse = float(np.sqrt(np.mean(np.array(pers_errors) ** 2))) if pers_errors else float("nan")

        # --- Rolling h=1 forecast ---
        h1_errors = []
        for i in range(len(thermal_df) - 1):
            if not np.isfinite(meas_arr[i]) or not np.isfinite(meas_arr[i + 1]) or not np.isfinite(t_out_arr[i + 1]):
                continue
            drift = _drift_per_hour(meas_arr[i], t_out_arr[i + 1], pv_arr[i + 1], params)
            m = modes[i + 1] if i + 1 < len(modes) else "off"
            drift += _hvac_increment(m, i + 1, params, alloc_arr)
            h1_errors.append((meas_arr[i] + drift) - meas_arr[i + 1])
        h1_rmse = float(np.sqrt(np.mean(np.array(h1_errors) ** 2))) if h1_errors else float("nan")
        
        # --- HVAC-off simulatie (wat als airco uit stond?) ---
        off_temps = simulate_open_loop_drift(thermal_df, room_id, params, hvac_off=True)
        
        validation["rooms"][room_id] = {
            "h6_rmse": h6_rmse, "h1_rmse": h1_rmse,
            "persistence_h6_rmse": pers_rmse,
        }
        
        # --- Chart data (last ~7 days) ---
        last_week = thermal_df.index[-168:] if len(thermal_df) >= 168 else thermal_df.index
        n_lw = len(last_week)
        start_i = len(thermal_df) - n_lw

        power_col = hvac_power_kw(rooms[room_id].get("outdoor_system", "achter"))
        hvac_power_arr = pd.to_numeric(
            thermal_df.get(power_col, pd.Series(0.0, index=thermal_df.index)), errors="coerce",
        ).fillna(0.0).to_numpy()

        sim_data[room_id] = {
            "labels": [str(ts) for ts in last_week],
            "meas": [float(meas_arr[i]) if np.isfinite(meas_arr[i]) else None for i in range(start_i, start_i + n_lw)],
            "forecast": [float(forecasts[i]) if np.isfinite(forecasts[i]) else None for i in range(start_i, start_i + n_lw)],
            "off_sim": [float(off_temps[i]) if np.isfinite(off_temps[i]) else None for i in range(start_i, start_i + n_lw)],
            "pv": [float(pv_arr[i]) for i in range(start_i, start_i + n_lw)],
            "hvac_power": [float(hvac_power_arr[i]) for i in range(start_i, start_i + n_lw)],
        }
    
    if output_path is None:
        timestamp = datetime.now(tz=timezone.utc).astimezone().strftime("%Y%m%d_%H%M%S")
        output_path = f"thermal_validatie_{timestamp}.html"
    html = _generate_html(thermal_df, artifact, validation, sim_data, days)
    html_path = Path(output_path)
    html_path.write_text(html, encoding="utf-8")
    logger.info("Drift-model validatierapport: %s", html_path)

    return validation, html_path


def _room_charts(rooms_cfg: Dict, sim_data: Dict) -> str:
    parts = []
    for rid in sim_data:
        label = (rooms_cfg.get(rid) or {}).get("label", rid)
        parts.append(
            f'<div class="room-chart"><h3>{label}</h3>'
            f'<div class="chart-box"><canvas id="chart_{rid}"></canvas></div></div>'
        )
    return "".join(parts)


def _generate_html(thermal_df, artifact, validation, sim_data, days) -> str:
    import json as _json
    from thermal.calibrate import LOW_CONFIDENCE_R2
    rooms_cfg = artifact.get("rooms", {})
    
    mrows = ""
    for rid, m in validation.get("rooms", {}).items():
        label = rooms_cfg.get(rid, {}).get("label", rid)
        h6 = m.get("h6_rmse", float("nan"))
        h1 = m.get("h1_rmse", float("nan"))
        pers = m.get("persistence_h6_rmse", float("nan"))
        imp = ""
        if isinstance(h6, float) and isinstance(pers, float) and pers > 0:
            pct = (1 - h6 / pers) * 100
            imp = f'{pct:+.0f}%'
            imp = f'<span class="{"good" if pct>0 else "bad"}">{imp}</span>'
        ok = "✅" if isinstance(h6, float) and h6 <= 1.0 else ("⚠️" if isinstance(h6, float) and h6 <= 2.0 else "❌")
        mrows += (
            f"<tr><td>{label}</td>"
            f"<td class='{'good' if isinstance(h6,float) and h6<=1.0 else 'warn' if isinstance(h6,float) and h6<=2.0 else 'bad'}'>{h6:.2f}°C {ok}</td>"
            f"<td>{h1:.2f}°C</td><td>{pers:.2f}°C</td><td>{imp}</td></tr>"
        )
    
    prows = ""
    for rid, r in rooms_cfg.items():
        if "a" not in r:
            continue
        label = r.get("label", rid)
        r2 = r.get("drift_r2", 0.0)
        r2_cls = "good" if r2 >= 0.15 else ("warn" if r2 >= LOW_CONFIDENCE_R2 else "bad")
        cool_txt = (
            f"{r['cool_rate_per_kw']:.4f}/kW" if r.get("cool_uses_power") else f"{r.get('cooling_rate',0):.4f}"
        )
        heat_txt = (
            f"{r['heat_rate_per_kw']:.4f}/kW" if r.get("heat_uses_power") else f"{r.get('heating_rate',0):.4f}"
        )
        prows += (
            f"<tr><td>{label}</td>"
            f"<td>{r.get('q0', 0.0):+.4f}</td><td>{r['a']:.4f}</td><td>{r['b']:.4f}</td>"
            f"<td>{cool_txt}</td><td>{heat_txt}</td>"
            f"<td class='{r2_cls}'>{r2:.3f}</td>"
            f"<td>{r.get('fit_window_hours', 1)}h</td>"
            f"<td>{r.get('drift_rmse',0):.3f}</td>"
            f"<td>{r.get('n_off',0)}</td><td>{r.get('n_cool',0)}</td><td>{r.get('n_heat',0)}</td></tr>"
        )
    
    period_start = str(thermal_df.index[0])[:16] if len(thermal_df) else "?"
    period_end = str(thermal_df.index[-1])[:16] if len(thermal_df) else "?"
    
    return f"""<!DOCTYPE html>
<html lang="nl"><head><meta charset="utf-8"/><title>Drift-model Validatie</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
<style>
:root{{--good:#2e7d32;--good-bg:#e8f5e9;--warn:#ef6c00;--warn-bg:#fff3e0;--bad:#c62828;--bad-bg:#ffebee;--muted:#666}}
body{{font-family:system-ui,sans-serif;margin:1.5rem;max-width:1100px;line-height:1.55;color:#222}}
h1{{margin-bottom:.25rem}}h2{{margin-top:2rem;border-bottom:2px solid #e0e0e0;padding-bottom:.25rem}}
.guide{{background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:1.25rem 1.5rem;margin:1.5rem 0}}
table{{border-collapse:collapse;width:100%;font-size:.92rem;margin:.75rem 0}}
th,td{{border:1px solid #ddd;padding:.45rem .65rem;text-align:left}}
th{{background:#f0f4f8}}
.good{{background:var(--good-bg);font-weight:600}}.warn{{background:var(--warn-bg)}}.bad{{background:var(--bad-bg);color:var(--bad)}}
.room-chart{{margin:1.5rem 0 2rem;padding-top:.5rem;border-top:1px solid #e8edf2}}
.chart-box{{max-width:950px;margin:.75rem 0 0;height:300px}}
.chart-caption{{font-size:.88rem;color:var(--muted)}}
.swatch{{display:inline-block;width:12px;height:12px;border-radius:2px;vertical-align:middle;margin-right:2px}}
.swatch.meas{{background:#888}}.swatch.forecast{{background:#06c}}.swatch.off{{background:#c60}}
.swatch.pv{{background:#e8a33d}}.swatch.hvacpower{{background:#7b3fa0}}
</style></head><body>
<h1>📈 Drift-model — Validatie</h1>
<p>Gegenereerd: {pd.Timestamp.now().strftime('%d-%m-%Y %H:%M')}</p>
<p class="period">Periode: <strong>{period_start}</strong> t/m <strong>{period_end}</strong> ({len(thermal_df)} uur, {days} dagen)</p>

<section class="guide"><h2>📖 Model</h2>
<pre style="background:#f5f5f5;padding:.75rem;border-radius:4px">
dT/dt = q0 + a·(T<sub>out</sub>−T<sub>room</sub>) + b·PV        ← drift (q0 = interne warmtewinst)
dT/dt = drift + cooling_rate (≤0)                  ← airco koelen
dT/dt = drift + heating_rate (≥0)                  ← airco verwarmen
</pre>
<p><strong>5 parameters per ruimte.</strong> <code>a</code> en <code>b</code> zijn fysisch
geforceerd ≥ 0; <code>q0</code> mag vrij zijn (kan negatief zijn bij bv. constante
mechanische afzuiging). Gefit op geaggregeerde HVAC-off vensters (het venster met
de beste R² per ruimte, meestal 6–24 uur — op losse uurwaarden is de natuurlijke
drift voor een goed geïsoleerde kamer vaak kleiner dan de meetruis). Een lage R²
(rood/oranje in de tabel hieronder) betekent dat er voor die ruimte weinig
betrouwbaar signaal is gevonden — neem <code>a</code>/<code>b</code>/<code>q0</code>
dan met een korrel zout.</p>
<p><strong>Cooling/heating rate.</strong> Per kamer wordt zowel een vlakke rate
(°C/h, historisch gemiddelde ongeacht hoeveel andere kamers tegelijk op hetzelfde
buitensysteem draaiden) als een vermogens-proportionele rate (°C/h per kW
toegewezen vermogen — zie <code>thermal.power_alloc</code>) gefit; de tabel
gebruikt per kamer/modus welke van de twee de laagste RMSE geeft ("/kW" in de
tabel = vermogens-proportioneel gekozen). De vermogens-variant is fysisch
zuiverder (extrapoleert naar "deze kamer alleen, vol vermogen"), de vlakke
variant is een fallback voor wanneer er te weinig signaal in het vermogen zit.</p>
<p><strong>Grafieken:</strong></p>
<ul>
<li><span class="swatch meas"></span> <strong>Grijs</strong> = gemeten temperatuur</li>
<li><span class="swatch forecast"></span> <strong>Blauw</strong> = h=6 forecast (6u vooruit gesimuleerd vanuit gemeten start)</li>
<li><span class="swatch off"></span> <strong>Oranje</strong> = HVAC-off simulatie (wat als airco uit stond? — zou ≥ blauw moeten zijn bij koelen)</li>
</ul>
</section>

<h2>📊 Forecast Metrics</h2>
<table>
<tr><th>Ruimte</th><th>h=6 RMSE</th><th>h=1 RMSE</th><th>Persistence h=6</th><th>vs Persistence</th></tr>
{mrows}</table>

<h2>🔧 Parameters</h2>
<table>
<tr><th>Ruimte</th><th>q0 (intern)</th><th>a (T<sub>out</sub>)</th><th>b (PV)</th><th>cool (°C/h, /kW=vermogen-proportioneel)</th><th>heat (°C/h, /kW=vermogen-proportioneel)</th><th>fit R²</th><th>venster</th><th>drift RMSE</th><th>n<sub>off</sub></th><th>n<sub>cool</sub></th><th>n<sub>heat</sub></th></tr>
{prows}</table>

<h2>📈 Temperatuur per Ruimte (laatste ~7 dagen)</h2>
<p class="chart-caption">
<span class="swatch meas"></span> gemeten ·
<span class="swatch forecast"></span> h=6 forecast ·
<span class="swatch off"></span> HVAC-off (zou ≥ forecast moeten zijn bij koelen, ≤ bij verwarmen) ·
<span class="swatch pv"></span> PV-productie (rechteras, kWh/uur) ·
<span class="swatch hvacpower"></span> buitenunit vermogen (rechteras, kW — gedeeld met andere ruimtes op dezelfde unit)
</p>
{_room_charts(rooms_cfg, sim_data)}

<script>
const SIM_DATA = {_json.dumps(sim_data, default=str)};

// Verticale lijn op de dichtstbijzijnde x-positie bij hover (i.p.v. pixel-perfect op de lijn).
const crosshairPlugin = {{
    id: 'crosshair',
    afterDraw(chart) {{
        const active = chart.getActiveElements();
        if (!active || !active.length) return;
        const x = active[0].element.x;
        const {{top, bottom}} = chart.chartArea;
        const ctx = chart.ctx;
        ctx.save();
        ctx.beginPath();
        ctx.moveTo(x, top);
        ctx.lineTo(x, bottom);
        ctx.lineWidth = 1;
        ctx.strokeStyle = 'rgba(0,0,0,0.35)';
        ctx.setLineDash([4, 4]);
        ctx.stroke();
        ctx.restore();
    }}
}};
Chart.register(crosshairPlugin);

for (const [rid, data] of Object.entries(SIM_DATA)) {{
    const canvas = document.getElementById('chart_' + rid);
    if (!canvas) continue;
    new Chart(canvas, {{type:'line',
        data:{{labels:data.labels, datasets:[
            {{label:'Gemeten',data:data.meas,borderColor:'#888',tension:0.25,pointRadius:0,spanGaps:false,yAxisID:'y'}},
            {{label:'h=6 forecast',data:data.forecast,borderColor:'#06c',tension:0.25,pointRadius:0,borderDash:[4,3],spanGaps:false,yAxisID:'y'}},
            {{label:'HVAC-off',data:data.off_sim,borderColor:'#c60',tension:0.25,pointRadius:0,borderDash:[2,4],spanGaps:false,yAxisID:'y'}},
            {{label:'PV productie',data:data.pv,borderColor:'#e8a33d',backgroundColor:'rgba(232,163,61,0.15)',
              fill:true,tension:0.15,pointRadius:0,borderWidth:1,spanGaps:false,yAxisID:'y1'}},
            {{label:'Buitenunit vermogen',data:data.hvac_power,borderColor:'#7b3fa0',tension:0.15,pointRadius:0,
              borderWidth:1.25,spanGaps:false,yAxisID:'y1'}},
        ]}},
        options:{{
            interaction:{{mode:'index',intersect:false}},
            plugins:{{
                legend:{{position:'bottom',labels:{{boxWidth:10}}}},
                tooltip:{{mode:'index',intersect:false}},
            }},
            scales:{{
                x:{{display:false}},
                y:{{position:'left',title:{{display:true,text:'°C'}}}},
                y1:{{position:'right',title:{{display:true,text:'kW'}},grid:{{drawOnChartArea:false}},beginAtZero:true}},
            }},
        }}
    }});
}}
</script></body></html>"""
