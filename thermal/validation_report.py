"""Standalone HTML-validatierapport (fase 1)."""

from __future__ import annotations

import html
import json
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional, Tuple

import pandas as pd


def _esc(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)


def _rmse_class(rmse: Optional[float]) -> str:
    if rmse is None:
        return "na"
    if rmse < 1.0:
        return "good"
    if rmse <= 2.5:
        return "warn"
    return "bad"


def _bias_class(bias: Optional[float]) -> str:
    if bias is None:
        return "na"
    if abs(bias) < 0.3:
        return "good"
    if abs(bias) <= 1.0:
        return "warn"
    return "bad"


def _hvac_err_class(err_pct: Optional[float]) -> str:
    if err_pct is None:
        return "na"
    if abs(err_pct) < 15:
        return "good"
    if abs(err_pct) <= 35:
        return "warn"
    return "bad"


def _verdict_label(rmse_vals: list, hvac_err: Optional[float]) -> Tuple[str, str]:
    """Korte overall-beoordeling voor de samenvatting."""
    finite_rmse = [v for v in rmse_vals if v is not None]
    if not finite_rmse and hvac_err is None:
        return "Onvoldoende data", "warn"
    avg_rmse = sum(finite_rmse) / len(finite_rmse) if finite_rmse else None
    bad_rmse = sum(1 for v in finite_rmse if v is not None and v > 2.5)
    if bad_rmse >= 2 or (avg_rmse is not None and avg_rmse > 2.5):
        rmse_ok = False
    elif avg_rmse is not None and avg_rmse <= 1.5:
        rmse_ok = True
    else:
        rmse_ok = None
    hvac_ok = None if hvac_err is None else abs(hvac_err) < 25
    if rmse_ok is False or hvac_ok is False:
        return "Twijfelachtig — kalibratie of model aanscherpen", "bad"
    if rmse_ok is True and hvac_ok is True:
        return "Redelijk — geschikt als basis voor scenario-vergelijking", "good"
    return "Gemengd — gebruik met voorbehoud, check grafieken", "warn"


def _build_guide_section() -> str:
    return """
<section class="guide">
  <h2>Leesgids — wat is dit rapport?</h2>
  <p class="lead">Dit rapport controleert of het <strong>thermische basismodel</strong> de werkelijkheid
     voldoende nabootst <em>voordat</em> je warmtebatterij-scenario's (goedkope uren voorverwarmen)
     in de ROI-simulatie vertrouwt. Het is een sanity check, geen garantie op exacte euro's.</p>

  <div class="guide-grid">
    <div class="guide-card">
      <h3>Wat wordt getest?</h3>
      <p>We spelen je huidige HA-aansturing na (<strong>baseline</strong>) voor energie;
         temperatuurgrafieken gebruiken <strong>HA-replay</strong> (gemeten modi + vermogen → 1R1C).</p>
    </div>
    <div class="guide-card">
      <h3>Wat wordt níet getest?</h3>
      <ul>
        <li>Financiële besparing door verschuiven naar goedkope uren</li>
        <li>Exacte per-ruimte vermogensverdeling op multi-split</li>
        <li>Handmatige overrides of Tado-radiatoren</li>
      </ul>
    </div>
  </div>

  <h3>1. Kamertemperatuur (RMSE &amp; bias)</h3>
  <p>Vergelijking gemeten ClimaControl-temperatuur vs. gesimuleerde 1R1C-temperatuur bij
     dezelfde aansturing.</p>
  <table class="ref-table">
    <tr><th>Meting</th><th>Betekenis</th><th>Groen (goed)</th><th>Oranje (matig)</th><th>Rood (slecht)</th></tr>
    <tr>
      <td><strong>RMSE</strong></td>
      <td>Gemiddelde foutmagnitude (°C). Lager = model volgt meting beter.</td>
      <td>&lt; 1,0 °C</td><td>1,0 – 2,5 °C</td><td>&gt; 2,5 °C</td>
    </tr>
    <tr>
      <td><strong>Bias</strong></td>
      <td>Structurele afwijking: positief = simulatie te warm, negatief = te koud.</td>
      <td>|bias| &lt; 0,3 °C</td><td>0,3 – 1,0 °C</td><td>&gt; 1,0 °C</td>
    </tr>
  </table>
  <p class="hint"><strong>Let op:</strong> RMSE &lt; 1 °C over maanden is ambitieus. Tot ~1,5 °C is
     voor fase 1 vaak acceptabel als de <em>vorm</em> van de grafiek klopt (pieken/dalen op dezelfde
     momenten). Grote bias wijst op verkeerde startcapaciteit, UA of te simplistische COP.</p>

  <h3>2. HVAC-energie (outdoor totaalvermogen)</h3>
  <p>Twee metingen naast elkaar:</p>
  <ul>
    <li><strong>Fysica</strong> — 1R1C + bandmodel + COP; valideert het energiemodel</li>
    <li><strong>HA-replay</strong> — modi uit HA <code>operating</code> + gemeten outdoor-kWh verdeeld;
        moet ~0% fout geven (sanity check datapipeline)</li>
  </ul>
  <table class="ref-table">
    <tr><th>Fout %</th><th>Duiding</th></tr>
    <tr><td class="good-cell">&lt; 15%</td><td>Goed voor fase 1 — energieprofiel bruikbaar voor ROI-volgorde</td></tr>
    <tr><td class="warn-cell">15 – 35%</td><td>Matig — trends ok, absolute kWh onzeker; check vermogensgrafiek</td></tr>
    <tr><td class="bad-cell">&gt; 35%</td><td>Slecht — herkalibreren of vermogensallocatie verbeteren</td></tr>
  </table>
  <p class="hint">Bekende valkuil (opgelost): <code>nominal_kw</code> is het <strong>thermische</strong>
     unit-vermogen (SRK50 = 5 kW koelcapaciteit), niet het elektrische vermogen. Elektrisch ≈ thermisch / COP.
     Indoor <code>_consumption</code> sensors tellen niet op tot outdoor totaal — gebruik altijd outdoor vermogen.</p>

  <h3>3. Grafieken — waar kijk je naar?</h3>
  <div class="guide-grid">
    <div class="guide-card">
      <h4>Temperatuur week</h4>
      <ul>
        <li><span class="swatch meas"></span> grijs = gemeten, <span class="swatch sim"></span> blauw = simulatie</li>
        <li>Curves moeten <strong>parallel</strong> lopen, niet identiek zijn</li>
        <li>Fout bij inschakelen (steile daling/stijging) is normaler dan fout in stilstand</li>
        <li>Constante offset ≈ bias; wild zigzaggen ≈ UA/C te agressief</li>
      </ul>
    </div>
    <div class="guide-card">
      <h4>Outdoor vermogen</h4>
      <ul>
        <li>Referentie voor <em>wanneer</em> het systeem draait — simulatie moet dezelfde uren raken</li>
        <li>Absolute W-hoogte hoeft niet exact; timing wel belangrijk voor arbitrage</li>
        <li>Achter (SCM60) vs. voor (SCM40) apart bekijken</li>
      </ul>
    </div>
  </div>

  <h3>4. Checklist — wat nu?</h3>
  <ol class="checklist">
    <li><strong>Groene totaalbeoordeling?</strong> → Ga door naar <code>python main.py --thermal</code></li>
    <li><strong>Oranje op 1–2 ruimtes?</strong> → Bekijk welke kamer; herkalibreren met <code>--force-recalibrate</code> na config-check</li>
    <li><strong>Rode RMSE op slaapkamer?</strong> → Vaak weinig HVAC-activiteit → weinig signal; langere kalibratieperiode (365 dgn) helpt</li>
    <li><strong>HVAC-fout hoog maar temperaturen ok?</strong> → Vermogensmodel (nominaal kW, multi-split) is de zwakke schakel — verwacht in fase 1</li>
    <li><strong>Alles rood?</strong> → Controleer entity-mapping in <code>thermal/rooms.py</code> en HA-historie-gaten</li>
  </ol>

  <details class="details">
    <summary>Technische achtergrond (optioneel)</summary>
    <ul>
      <li><strong>Model:</strong> 1R1C per ruimte (warmtecapaciteit C, warmteverlies UA), eenvoudige COP-curve</li>
      <li><strong>Kalibratie:</strong> Nelder-Mead fit van C en UA op gemeten temperatuur, baseline-aansturing</li>
      <li><strong>Bandmodel:</strong> koeling/verwarming schema-entities + 1°C hysteresis + aanwezigheid</li>
      <li><strong>Artifact:</strong> <code>data/cache/thermal_model.pkl</code> — hergebruik bij elke simulatie</li>
    </ul>
  </details>
</section>
"""


def generate_validation_report(
    thermal_df: pd.DataFrame,
    validation: Dict,
    *,
    output_path: Optional[str] = None,
) -> Path:
    """Genereer thermal_validatie_<timestamp>.html."""
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = Path(output_path or f"thermal_validatie_{ts}.html")

    room_stats = validation.get("rooms", {})
    hvac = validation.get("hvac", {})
    sim_temps = validation.get("sim_temps", {})
    meta = validation.get("meta", {})
    room_labels = meta.get("room_labels", {})
    cal_metrics = validation.get("artifact_metrics", {}).get("rooms", {})
    control_stats = validation.get("rooms_control", {})

    # Laatste week mét gemeten én gesimuleerde temperatuur
    sample = thermal_df.iloc[-168:]
    for room_id, t_sim in validation.get("sim_temps", {}).items():
        meas = thermal_df.get(f"{room_id}_temp")
        if meas is None:
            continue
        ok = t_sim.notna() & meas.notna()
        if ok.any():
            last_ok = ok[ok].index[-168:]
            if len(last_ok) >= 24:
                sample = thermal_df.loc[last_ok[0]:last_ok[-1]].iloc[-168:]
                break

    cov_pct = meta.get("outdoor_temp_coverage")
    cov_warn = ""
    if cov_pct is not None and cov_pct < 0.9:
        cov_warn = (
            f"<p class='hint'><strong>Data-dekking:</strong> buitentemp beschikbaar voor "
            f"{100 * cov_pct:.0f}% van de periode ({meta.get('period_steps', 0)} van "
            f"{meta.get('total_steps', 0)} uur gebruikt). "
            f"Verwijder oude <code>data/cache/thermal_1h_*.pkl</code> en haal opnieuw op "
            f"als de grafiek leeg of ongecorreleerd lijkt.</p>"
        )

    chart_data = {"labels": [t.isoformat() for t in sample.index]}
    for room_id, t_sim in sim_temps.items():
        chart_data[f"{room_id}_sim"] = t_sim.reindex(sample.index).tolist()
        meas = thermal_df.get(f"{room_id}_temp")
        if meas is not None:
            chart_data[f"{room_id}_meas"] = meas.reindex(sample.index).tolist()

    for sys_id in ["achter", "voor"]:
        pk = f"hvac_power_{sys_id}"
        if pk in sample.columns:
            chart_data[pk] = sample[pk].fillna(0).tolist()

    rmse_vals = [st.get("rmse") for st in room_stats.values()]
    physics_err = hvac.get("physics_error_pct", hvac.get("error_pct"))
    replay_err = hvac.get("ha_replay_error_pct")
    verdict_text, verdict_cls = _verdict_label(rmse_vals, physics_err)
    diagnostics = validation.get("diagnostics", {})

    rows_html = ""
    for room_id, st in room_stats.items():
        label = html.escape(room_labels.get(room_id, room_id))
        rmse = st.get("rmse")
        rmse_s = f"{rmse:.2f}" if rmse is not None else "—"
        bias = st.get("bias")
        bias_s = f"{bias:+.2f}" if bias is not None else "—"
        mae = st.get("mae")
        mae_s = f"{mae:.2f}" if mae is not None else "—"
        cal_rmse = cal_metrics.get(room_id, {}).get("rmse")
        cal_s = f"{cal_rmse:.2f}" if cal_rmse is not None else "—"
        ctrl = control_stats.get(room_id, {})
        ctrl_rmse = ctrl.get("rmse")
        ctrl_s = f"{ctrl_rmse:.2f}" if ctrl_rmse is not None else "—"
        rows_html += (
            f"<tr>"
            f"<td>{label}<br><span class='room-id'>{html.escape(room_id)}</span></td>"
            f"<td class='{_rmse_class(rmse)}'>{rmse_s}</td>"
            f"<td class='{_rmse_class(ctrl_rmse)}'>{ctrl_s}</td>"
            f"<td class='{_bias_class(bias)}'>{bias_s}</td>"
            f"<td>{mae_s}</td>"
            f"<td>{cal_s}</td>"
            f"<td>{st.get('n', 0)}</td>"
            f"</tr>"
        )

    hvac_err_s = f"{physics_err:+.1f}%" if physics_err is not None else "—"
    replay_err_s = f"{replay_err:+.1f}%" if replay_err is not None else "—"
    outdoor_on = diagnostics.get("outdoor_on_frac")
    outdoor_on_s = f"{100 * outdoor_on:.0f}%" if outdoor_on is not None else "—"

    diag_rows = ""
    for room_id, d in diagnostics.items():
        if room_id == "outdoor_on_frac" or not isinstance(d, dict):
            continue
        label = html.escape(room_labels.get(room_id, room_id))
        sg = d.get("sim_on_given_gates")
        sg_s = f"{100 * sg:.0f}%" if sg is not None else "—"
        diag_rows += (
            f"<tr><td>{label}</td>"
            f"<td>{100 * d.get('gates_open_frac', 0):.0f}%</td>"
            f"<td>{100 * d.get('sim_on_frac', 0):.0f}%</td>"
            f"<td>{100 * d.get('operating_frac', 0):.0f}%</td>"
            f"<td>{sg_s}</td></tr>"
        )
    period = ""
    if meta.get("period_start") and meta.get("period_end"):
        period = (
            f"<p class='period'>Periode: <strong>{html.escape(meta['period_start'])}</strong> t/m "
            f"<strong>{html.escape(meta['period_end'])}</strong> "
            f"({meta.get('period_steps', 0)} uur-stappen)</p>"
        )

    guide = _build_guide_section()

    html_doc = f"""<!DOCTYPE html>
<html lang="nl">
<head>
<meta charset="utf-8"/>
<title>Thermal validatie</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
<style>
:root {{
  --good: #2e7d32; --good-bg: #e8f5e9;
  --warn: #ef6c00; --warn-bg: #fff3e0;
  --bad: #c62828; --bad-bg: #ffebee;
  --muted: #666;
}}
body {{ font-family: system-ui, sans-serif; margin: 1.5rem; max-width: 960px; line-height: 1.55; color: #222; }}
h1 {{ margin-bottom: 0.25rem; }}
.lead {{ font-size: 1.05rem; color: #444; }}
.period {{ color: var(--muted); font-size: 0.92rem; }}
.verdict {{
  padding: 1rem 1.25rem; border-radius: 8px; margin: 1.25rem 0; font-weight: 600;
  border-left: 5px solid #ccc;
}}
.verdict.good {{ background: var(--good-bg); border-color: var(--good); color: var(--good); }}
.verdict.warn {{ background: var(--warn-bg); border-color: var(--warn); color: #bf360c; }}
.verdict.bad {{ background: var(--bad-bg); border-color: var(--bad); color: var(--bad); }}
.guide {{ background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 10px; padding: 1.25rem 1.5rem; margin: 1.5rem 0; }}
.guide h3 {{ margin-top: 1.25rem; }}
.guide h3:first-of-type {{ margin-top: 0.5rem; }}
.guide-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 1rem; margin: 0.75rem 0; }}
@media (max-width: 700px) {{ .guide-grid {{ grid-template-columns: 1fr; }} }}
.guide-card {{ background: #fff; border: 1px solid #e8edf2; border-radius: 8px; padding: 0.9rem 1rem; }}
.guide-card h3, .guide-card h4 {{ margin: 0 0 0.5rem; font-size: 1rem; }}
.guide-card ul {{ margin: 0.4rem 0 0; padding-left: 1.2rem; }}
.hint {{ font-size: 0.9rem; color: #555; background: #fff; border-left: 3px solid #90caf9; padding: 0.6rem 0.9rem; margin: 0.75rem 0; }}
.checklist {{ margin: 0.5rem 0; padding-left: 1.4rem; }}
.checklist li {{ margin: 0.35rem 0; }}
.details {{ margin-top: 1rem; }}
.details summary {{ cursor: pointer; font-weight: 600; }}
.ref-table, .results-table {{ border-collapse: collapse; width: 100%; font-size: 0.92rem; margin: 0.75rem 0; }}
.ref-table th, .ref-table td, .results-table th, .results-table td {{
  border: 1px solid #ddd; padding: 0.45rem 0.65rem; text-align: left;
}}
.ref-table th, .results-table th {{ background: #f0f4f8; }}
.good-cell {{ background: var(--good-bg); }}
.warn-cell {{ background: var(--warn-bg); }}
.bad-cell {{ background: var(--bad-bg); }}
.results-table td.good {{ background: var(--good-bg); font-weight: 600; }}
.results-table td.warn {{ background: var(--warn-bg); font-weight: 600; }}
.results-table td.bad {{ background: var(--bad-bg); font-weight: 600; color: var(--bad); }}
.room-id {{ font-size: 0.78rem; color: var(--muted); }}
.chart-box {{ max-width: 900px; margin: 1.5rem 0; height: 320px; }}
.chart-caption {{ font-size: 0.88rem; color: var(--muted); margin: -0.75rem 0 1rem; }}
.swatch {{ display: inline-block; width: 12px; height: 12px; border-radius: 2px; vertical-align: middle; margin-right: 2px; }}
.swatch.meas {{ background: #888; }}
.swatch.sim {{ background: #06c; }}
strong.good {{ color: var(--good); }}
strong.warn {{ color: #bf360c; }}
strong.bad {{ color: var(--bad); }}
</style>
</head>
<body>
<h1>Warmtebatterij — validatie (fase 1)</h1>
<p>Gegenereerd: {datetime.now().strftime("%d-%m-%Y %H:%M")}</p>
{period}
{cov_warn}

<div class="verdict {verdict_cls}">Totaalbeoordeling: {html.escape(verdict_text)}</div>

{guide}

<h2>Resultaten — kamertemperatuur (HA-replay → 1R1C)</h2>
<p class="chart-caption">Blauw = 1R1C met gemeten HVAC-modes/vermogen. Kolom <em>Bandmodel</em> = oude
   aansturing op gesimuleerde temp (vaak slechter). Kleuren volgen drempels uit de leesgids.</p>
<table class="results-table">
<tr>
  <th>Ruimte</th><th>RMSE replay (°C)</th><th>RMSE bandmodel</th><th>Bias (°C)</th><th>MAE (°C)</th>
  <th>Kalibratie RMSE</th><th>N</th>
</tr>
{rows_html}
</table>

<h2>Resultaten — HVAC-energie (totaal periode)</h2>
<p>Gemeten outdoor: <strong>{hvac.get('measured_kwh', 0):.0f}</strong> kWh</p>
<table class="results-table">
<tr><th>Meting</th><th>kWh</th><th>Fout vs gemeten</th></tr>
<tr>
  <td>Fysica (1R1C + COP)</td>
  <td><strong>{hvac.get('physics_kwh', hvac.get('simulated_kwh', 0)):.0f}</strong></td>
  <td class="{_hvac_err_class(physics_err)}"><strong>{hvac_err_s}</strong></td>
</tr>
<tr>
  <td>HA-replay (datapipeline)</td>
  <td><strong>{hvac.get('ha_replay_kwh', 0):.0f}</strong></td>
  <td class="{_hvac_err_class(replay_err)}"><strong>{replay_err_s}</strong></td>
</tr>
</table>
<p class="hint">Outdoor aan (vermogen &gt; 50 W): <strong>{outdoor_on_s}</strong> van de uren.
   HA-replay ≈ 0% bevestigt entity-mapping en integratie; fysica-fout wijst op model/aansturing.</p>

<h2>Diagnostiek — aan/uit per ruimte</h2>
<table class="results-table">
<tr><th>Ruimte</th><th>Gates open</th><th>Sim aan</th><th>HA operating</th><th>Sim aan | gates</th></tr>
{diag_rows}
</table>
<p class="hint">Grote kloof tussen <em>operating</em> en <em>sim aan</em> → bandmodel of aanwezigheid-gating;
   lage <em>gates open</em> → schema gepauzeerd of aanwezigheidssensor.</p>

<h2>Grafiek — temperatuur (laatste week met data)</h2>
<p class="chart-caption">Visuele check: lopen gemeten (grijs) en replay-simulatie (blauw) parallel?</p>
<div class="chart-box"><canvas id="tempChart"></canvas></div>

<h2>Grafiek — outdoor vermogen (laatste week)</h2>
<p class="chart-caption">Wanneer draait achter (SCM60) vs. voor (SCM40)? Simulatie moet dezelfde
   actieve uren raken; piekhoogte mag afwijken.</p>
<div class="chart-box"><canvas id="powerChart"></canvas></div>

<script>
const DATA = {_esc(chart_data)};
const ctx1 = document.getElementById('tempChart');
const datasets = [];
for (const key of Object.keys(DATA)) {{
  if (key.endsWith('_meas')) {{
    datasets.push({{ label: key.replace('_meas','')+' (gemeten)', data: DATA[key],
      borderColor: '#888', tension: 0.1, pointRadius: 0 }});
  }}
  if (key.endsWith('_sim')) {{
    datasets.push({{ label: key.replace('_sim','')+' (sim)', data: DATA[key],
      borderColor: '#06c', tension: 0.1, pointRadius: 0, borderDash: [4,3] }});
  }}
}}
new Chart(ctx1, {{ type: 'line', data: {{ labels: DATA.labels, datasets }},
  options: {{
    plugins: {{ legend: {{ position: 'bottom', labels: {{ boxWidth: 10, font: {{ size: 10 }} }} }} }},
    scales: {{ x: {{ display: false }}, y: {{ title: {{ display: true, text: '°C' }} }} }}
  }}
}});

const ctx2 = document.getElementById('powerChart');
const pds = [];
for (const key of ['hvac_power_achter', 'hvac_power_voor']) {{
  if (DATA[key]) {{
    const lbl = key.includes('achter') ? 'Achter SCM60 (W)' : 'Voor SCM40 (W)';
    pds.push({{ label: lbl, data: DATA[key], tension: 0.1, pointRadius: 0 }});
  }}
}}
new Chart(ctx2, {{ type: 'line', data: {{ labels: DATA.labels, datasets: pds }},
  options: {{
    plugins: {{ legend: {{ position: 'bottom' }} }},
    scales: {{ x: {{ display: false }}, y: {{ title: {{ display: true, text: 'W' }} }} }}
  }}
}});
</script>
</body>
</html>"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html_doc, encoding="utf-8")
    return path.resolve()
