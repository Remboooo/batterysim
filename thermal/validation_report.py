"""Standalone HTML-validatierapport (fase 1)."""

from __future__ import annotations

import html
import json
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional, Tuple

import pandas as pd

from thermal.columns import hvac_power_kw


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


def _build_data_quality_section(meta: Dict) -> str:
    """HTML-tabel met sensordekking en overgeslagen uren."""
    dq = meta.get("data_quality")
    if not dq:
        return ""
    total = dq.get("total_steps", 0)
    room_labels = meta.get("room_labels", {})
    global_vs = dq.get("global", {}).get("valid_steps", {})
    all_vs = dq.get("all_rooms_valid", {})
    rows = ""
    for room_id, room_dq in dq.get("rooms", {}).items():
        label = html.escape(room_labels.get(room_id, room_id))
        vs = room_dq.get("valid_steps", {})
        temp = room_dq.get("columns", {}).get("temp", {})
        temp_cov = temp.get("coverage")
        temp_s = f"{100 * temp_cov:.0f}%" if temp_cov is not None else "—"
        first = temp.get("first") or "—"
        rows += (
            f"<tr><td>{label}<br><span class='room-id'>{html.escape(room_id)}</span></td>"
            f"<td>{temp_s}</td><td>{first}</td>"
            f"<td>{vs.get('n', 0)}</td><td>{vs.get('ignored', 0)}</td>"
            f"<td>{100 * vs.get('frac', 0):.0f}%</td></tr>"
        )
    global_ignored = global_vs.get("ignored", 0)
    all_ignored = all_vs.get("ignored", 0)
    return f"""
<section class="data-quality">
  <h2>Datadekking — overgeslagen uren</h2>
  <p class="hint">Een uur telt alleen mee als <strong>buitentemp</strong>, <strong>kamertemp</strong>,
     <strong>operating</strong> en (bij actief schema) <strong>setpoints</strong> bekend zijn.
     Ontbrekende buitentemp geldt voor <em>alle</em> ruimtes; ontbrekende kamertemp alleen voor die ruimte.</p>
  <p class="hint">Globaal: {global_vs.get('n', 0)}/{total} uren met buitentemp
     ({global_ignored} overgeslagen).
     Alle ruimtes tegelijk volledig: {all_vs.get('n', 0)}/{total} uren
     ({all_ignored} overgeslagen).</p>
  <table class="results-table">
    <tr>
      <th>Ruimte</th><th>Temp-dekking</th><th>Eerste meting</th>
      <th>Bruikbare uren</th><th>Overgeslagen</th><th>Fractie</th>
    </tr>
    {rows}
  </table>
</section>
"""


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
      <h4>Temperatuur per ruimte</h4>
      <ul>
        <li>Elke ruimte heeft een <strong>eigen grafiek</strong> (laatste week met data)</li>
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
    <li><strong>Rode RMSE op slaapkamer?</strong> → Vaak weinig HVAC-activiteit; bij <em>slaapkamer groot</em> ook variabel raam (open = veel hoger UA, vooral 's nachts)</li>
    <li><strong>HVAC-fout hoog maar temperaturen ok?</strong> → Vermogensmodel (nominaal kW, multi-split) is de zwakke schakel — verwacht in fase 1</li>
    <li><strong>Alles rood?</strong> → Controleer entity-mapping in <code>thermal/rooms.py</code> (zie <code>thermal/rooms.example.py</code>) en HA-historie-gaten</li>
  </ol>

  <details class="details">
    <summary>Technische achtergrond (optioneel)</summary>
    <ul>
      <li><strong>Model:</strong> 1R1C per ruimte (C, UA, interne warmte Q<sub>int</sub>), eenvoudige COP-curve</li>
      <li><strong>Beperking:</strong> één UA per ruimte — open raam (bv. slaapkamer groot 's nachts) wordt bij kalibratie/validatie gefilterd waar mogelijk</li>
      <li><strong>Kalibratie:</strong> Nelder-Mead fit van C, UA en Q<sub>int</sub> op gemeten temperatuur, baseline-aansturing</li>
      <li><strong>Bandmodel:</strong> koeling/verwarming schema-entities + 1°C hysteresis + aanwezigheid</li>
      <li><strong>Artifact:</strong> <code>data/cache/thermal_model.pkl</code> — hergebruik bij elke simulatie</li>
    </ul>
  </details>
</section>
"""


def _chart_sample_for_room(
    thermal_df: pd.DataFrame,
    room_id: str,
    t_sim: pd.Series,
    *,
    max_hours: int = 168,
) -> pd.DataFrame:
    """Laatste week met zowel gemeten als gesimuleerde temperatuur voor één ruimte."""
    meas = thermal_df.get(f"{room_id}_temp")
    if meas is None:
        return thermal_df.iloc[-max_hours:]
    ok = t_sim.notna() & meas.notna()
    if not ok.any():
        return thermal_df.iloc[-max_hours:]
    idx = ok[ok].index
    if len(idx) <= max_hours:
        return thermal_df.loc[idx[0]:idx[-1]]
    tail = idx[-max_hours:]
    return thermal_df.loc[tail[0]:tail[-1]]


def _build_room_chart_sections(
    thermal_df: pd.DataFrame,
    sim_temps: Dict,
    room_stats: Dict,
    room_labels: Dict,
) -> Tuple[str, Dict]:
    """HTML-blokken + Chart.js-data per ruimte."""
    sections: list[str] = []
    charts: Dict[str, Dict] = {}
    for room_id, t_sim in sim_temps.items():
        sample = _chart_sample_for_room(thermal_df, room_id, t_sim)
        meas = thermal_df.get(f"{room_id}_temp")
        label = html.escape(room_labels.get(room_id, room_id))
        st = room_stats.get(room_id, {})
        rmse = st.get("rmse")
        bias = st.get("bias")
        meta_bits = []
        if rmse is not None:
            meta_bits.append(f"RMSE {rmse:.2f}°C")
        if bias is not None:
            meta_bits.append(f"bias {bias:+.2f}°C")
        meta_s = " · ".join(meta_bits) if meta_bits else ""
        canvas_id = f"tempChart_{room_id}"
        charts[room_id] = {
            "labels": [t.isoformat() for t in sample.index],
            "meas": meas.reindex(sample.index).tolist() if meas is not None else [],
            "sim": t_sim.reindex(sample.index).tolist(),
            "label": room_labels.get(room_id, room_id),
        }
        sections.append(
            f"<div class='room-chart'>"
            f"<h3>{label} <span class='room-id'>{html.escape(room_id)}</span></h3>"
            f"<p class='chart-caption'>{meta_s}</p>"
            f"<div class='chart-box'><canvas id='{canvas_id}'></canvas></div>"
            f"</div>"
        )
    return "\n".join(sections), charts


def _power_chart_sample(thermal_df: pd.DataFrame, *, max_hours: int = 168) -> pd.DataFrame:
    """Laatste week met outdoor-vermogen."""
    cols = [c for c in (hvac_power_kw("achter"), hvac_power_kw("voor")) if c in thermal_df.columns]
    if not cols:
        return thermal_df.iloc[-max_hours:]
    mask = thermal_df[cols].fillna(0).abs().sum(axis=1) > 0
    if mask.any():
        idx = mask[mask].index
        tail = idx[-max_hours:] if len(idx) > max_hours else idx
        return thermal_df.loc[tail[0]:tail[-1]]
    return thermal_df.iloc[-max_hours:]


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
    # Per-ruimte temperatuurgrafieken (eigen weekvenster)
    room_charts_html, room_charts = _build_room_chart_sections(
        thermal_df, sim_temps, room_stats, room_labels,
    )
    power_sample = _power_chart_sample(thermal_df)
    power_chart = {
        "labels": [t.isoformat() for t in power_sample.index],
    }
    for sys_id in ["achter", "voor"]:
        pk = hvac_power_kw(sys_id)
        if pk in power_sample.columns:
            power_chart[pk] = power_sample[pk].fillna(0).tolist()
    cov_pct = meta.get("outdoor_temp_coverage")
    min_room_cov = meta.get("min_temp_coverage")
    overlap = meta.get("overlap_period") or {}
    data_quality_html = _build_data_quality_section(meta)
    cov_warn = (
        "<p class='hint'>Uren met ontbrekende sensordata worden niet meegenomen "
        "in kalibratie, simulatie of RMSE.</p>"
    )
    if cov_pct is not None and cov_pct < 0.99:
        cov_warn += (
            f"<p class='hint'><strong>Buitentemp:</strong> beschikbaar voor "
            f"{100 * cov_pct:.0f}% van de periode — ontbrekende uren gelden voor alle ruimtes.</p>"
        )
    if min_room_cov is not None and min_room_cov < 0.99:
        cov_warn += (
            f"<p class='hint'><strong>Kamertemperatuur:</strong> minimaal "
            f"{100 * min_room_cov:.0f}% dekking in HA-historie"
            + (f" (overlap alle ruimtes vanaf {overlap.get('start', '?')})" if overlap.get("start") else "")
            + ". Vóór installatie ClimaControl (okt 2025) is dit normaal.</p>"
        )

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
        ignored = st.get("ignored_steps")
        ignored_s = str(ignored) if ignored is not None else "—"
        rows_html += (
            f"<tr>"
            f"<td>{label}<br><span class='room-id'>{html.escape(room_id)}</span></td>"
            f"<td class='{_rmse_class(rmse)}'>{rmse_s}</td>"
            f"<td class='{_bias_class(bias)}'>{bias_s}</td>"
            f"<td>{mae_s}</td>"
            f"<td>{cal_s}</td>"
            f"<td>{st.get('n', 0)}</td>"
            f"<td>{ignored_s}</td>"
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
.room-chart {{ margin: 1.5rem 0 2rem; padding-top: 0.5rem; border-top: 1px solid #e8edf2; }}
.room-chart h3 {{ margin: 0 0 0.25rem; font-size: 1.05rem; }}
.chart-box {{ max-width: 900px; margin: 0.75rem 0 0; height: 280px; }}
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
{data_quality_html}

<div class="verdict {verdict_cls}">Totaalbeoordeling: {html.escape(verdict_text)}</div>

{guide}

<h2>Resultaten — kamertemperatuur (bandmodel)</h2>
<p class="chart-caption">Blauw = 1R1C met gemeten HVAC-warmte (outdoor kWh × consumption-verdeling × COP).
   Grijs = gemeten ClimaControl-temp. Geen modulatie-schatting — alleen HA-data.</p>
<table class="results-table">
<tr>
  <th>Ruimte</th><th>RMSE (°C)</th><th>Bias (°C)</th><th>MAE (°C)</th>
  <th>Kalibratie RMSE</th><th>N (bruikbaar)</th><th>Overgeslagen</th>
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

<h2>Grafieken — temperatuur per ruimte</h2>
<p class="chart-caption">Laatste ~7 dagen met zowel gemeten als gesimuleerde temperatuur.
   Visuele check: lopen grijs en blauw parallel?</p>
{room_charts_html}

<h2>Grafiek — outdoor vermogen</h2>
<p class="chart-caption">Wanneer draait achter (SCM60) vs. voor (SCM40)?</p>
<div class="chart-box"><canvas id="powerChart"></canvas></div>

<script>
const ROOM_CHARTS = {_esc(room_charts)};
const POWER_DATA = {_esc(power_chart)};

for (const [roomId, data] of Object.entries(ROOM_CHARTS)) {{
  const canvas = document.getElementById('tempChart_' + roomId);
  if (!canvas) continue;
  new Chart(canvas, {{
    type: 'line',
    data: {{
      labels: data.labels,
      datasets: [
        {{ label: 'Gemeten', data: data.meas, borderColor: '#888', tension: 0.25, pointRadius: 0, spanGaps: false }},
        {{ label: 'Simulatie', data: data.sim, borderColor: '#06c', tension: 0.25, pointRadius: 0, borderDash: [4, 3], spanGaps: false }},
      ],
    }},
    options: {{
      plugins: {{
        title: {{ display: false }},
        legend: {{ position: 'bottom', labels: {{ boxWidth: 10 }} }},
      }},
      scales: {{
        x: {{ display: false }},
        y: {{ title: {{ display: true, text: '°C' }} }},
      }},
    }},
  }});
}}

const ctx2 = document.getElementById('powerChart');
const pds = [];
for (const key of ['hvac_power_kw_achter', 'hvac_power_kw_voor']) {{
  if (POWER_DATA[key]) {{
    const lbl = key.includes('achter') ? 'Achter SCM60 (W)' : 'Voor SCM40 (W)';
    pds.push({{ label: lbl, data: POWER_DATA[key], tension: 0.1, pointRadius: 0 }});
  }}
}}
if (ctx2 && pds.length) {{
  new Chart(ctx2, {{ type: 'line', data: {{ labels: POWER_DATA.labels, datasets: pds }},
    options: {{
      plugins: {{ legend: {{ position: 'bottom' }} }},
      scales: {{ x: {{ display: false }}, y: {{ title: {{ display: true, text: 'W' }} }} }}
    }}
  }});
}}
</script>
</body>
</html>"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html_doc, encoding="utf-8")
    return path.resolve()
