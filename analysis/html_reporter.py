"""
HTML rapportage module voor de thuisbatterij simulator.

Genereert een volledig interactief, zelfstandig HTML-rapport. De gebruiker kiest
een concrete hardware-optie (aanschafcombinatie uit de CSV) en een strategie; alle
grafieken (Chart.js) en kerncijfers passen zich direct aan. Een ROI-ranglijst
vergelijkt alle opties in één oogopslag.
"""

import html
import json
import pandas as pd
from datetime import datetime
from typing import Dict, Optional
from pathlib import Path

from settings import (
    BATTERY_MIN_SOC,
    BATTERY_MAX_SOC,
    BATTERY_ROUND_TRIP_EFFICIENCY,
    BATTERY_EOL_CAPACITY,
    BATTERY_CYCLE_LIFE,
    BATTERY_LIFETIME_YEARS,
    INVESTMENT_VAT_RECLAIMABLE,
    ENABLE_SALDERING,
    HARDWARE_CSV,
    PV_YIELD_KWH_PER_KWP_YEAR,
    TIME_RESOLUTION_MINUTES,
    FORECAST_HORIZON_HOURS,
    ARBITRAGE_CHEAP_QUANTILE,
    ARBITRAGE_DISCHARGE_QUANTILE,
    ARBITRAGE_EXPENSIVE_QUANTILE,
    ARBITRAGE_SOLAR_RESERVE_MAX_FRAC,
    ARBITRAGE_MIN_GRID_CHARGE_KWH,
    SOLAR_ORACLE_HORIZON_HOURS,
    VAT_RATE,
    ENERGY_TAX_INCL_VAT,
    PURCHASE_FEE_INCL_VAT,
    FEEDIN_FEE_INCL_VAT,
    EV_MAX_CHARGE_RATE_KW,
    FIXED_RATE,
    FIXED_FEED_IN_TARIFF,
    has_ev_charging,
    dynamic_import_price,
    dynamic_export_price,
)

# Korte aanduiding van de prijsbasis voor de investering (afhankelijk van of de BTW
# op de batterij terugvorderbaar is). Zonnepanelen kennen sowieso 0% BTW.
_VAT_BASIS_LABEL = "excl. BTW" if INVESTMENT_VAT_RECLAIMABLE else "incl. BTW"


def _nl_pct(frac: float) -> str:
    """Fractie (0–1) als percentage-string met Nederlandse komma."""
    pct = frac * 100
    if abs(pct - round(pct)) < 1e-9:
        return f"{int(round(pct))}%"
    return f"{pct:.1f}%".replace(".", ",")


def _battery_assumptions_summary() -> str:
    """Korte Nederlandse samenvatting van bruikbare capaciteit en rendement."""
    usable = BATTERY_MAX_SOC - BATTERY_MIN_SOC
    min_pct = _nl_pct(BATTERY_MIN_SOC)
    max_pct = _nl_pct(BATTERY_MAX_SOC)
    usable_pct = _nl_pct(usable)
    eff_pct = _nl_pct(BATTERY_ROUND_TRIP_EFFICIENCY)
    return (
        f"Batterijaannames: bruikbare opslag {usable_pct} van capaciteit "
        f"(SoC tussen {min_pct} en {max_pct}), round-trip-efficiëntie {eff_pct}."
    )


class HTMLSimulationReporter:
    """Genereert het interactieve HTML-rapport uit simulatieresultaten."""

    def __init__(self, output_path: str):
        self.output_path = Path(output_path)

    def generate_html_report(self, ranking_df: Optional[pd.DataFrame] = None,
                             detail: Optional[Dict] = None) -> None:
        """Genereert het volledige HTML rapport."""
        html_content = self._create_html_content(ranking_df, detail)
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.output_path, "w", encoding='utf-8') as f:
            f.write(html_content)

    # -------------------------------------------------------------------------
    # Interactieve verkenner (controls + canvases)
    # -------------------------------------------------------------------------

    def _build_explorer_section(self, detail: Dict, best_key: str = "", best_scenario: str = "combined") -> str:
        """Bouwt de HTML voor de interactieve verkenner."""
        has_meas = detail.get('assumptions', {}).get('has_measured_pv', True)
        pv_note = "huidige PV" if has_meas else "geen bestaande PV"
        hw_opts = [
            '<optgroup label="Referentie (geen aanschaf)">',
            f'<option value="dynamic">Niets doen — dynamisch contract ({pv_note})</option>',
            f'<option value="fixed">Niets doen — vast contract ({pv_note})</option>',
            '</optgroup>',
            '<optgroup label="Hardware-opties">',
        ]
        for o in detail.get('options', []):
            sel = ' selected' if o['key'] == best_key else ''
            hw_opts.append(
                f'<option value="{o["key"]}"{sel}>{html.escape(o["label"])} '
                f'(€{o["investment"]:.0f} {_VAT_BASIS_LABEL})</option>'
            )
        hw_opts.append('</optgroup>')
        thermal_tiers = detail.get('thermal_tiers') or []
        if thermal_tiers:
            tier_labels = {
                'conservative': 'Warmtebatterij — conservatief',
                'profile': 'Warmtebatterij — profiel (standaard ROI)',
                'oracle': 'Warmtebatterij — oracle (plafond)',
            }
            hw_opts.append('<optgroup label="Warmtebatterij (geen extra investering)">')
            for tier in thermal_tiers:
                hw_opts.append(
                    f'<option value="thermal:{tier}">{html.escape(tier_labels.get(tier, tier))}</option>'
                )
            hw_opts.append('</optgroup>')
        strat_opts = ''.join(
            f'<option value="{s["key"]}"{" selected" if s["key"] == best_scenario else ""}>{s["label"]}</option>'
            for s in detail['scenarios']
        )
        season_opts = ''.join(
            f'<option value="{s}"{" selected" if s == "Zomer" else ""}>{s}</option>'
            for s in detail['labels']['seasons']
        )

        return f"""
<div class="section" id="explorer">
    <h2>🔎 Interactieve Verkenner</h2>
    <p>Kies een hardware-optie (samengesteld uit <code>battery_options.csv</code>) en — voor
       opties mét batterij — een strategie. Alle kerncijfers en grafieken passen zich direct aan.</p>
    <div class="controls">
        <label>Hardware-optie<br><select id="hwSel">{''.join(hw_opts)}</select></label>
        <label>Strategie<br><select id="stratSel">{strat_opts}</select></label>
    </div>
    <p id="batNote" class="insight" style="display:none;">
        Deze optie heeft geen batterij — de strategie is niet van toepassing; getoond wordt het
        resultaat van een dynamisch contract met de gekozen PV.
    </p>

    <div class="kpi-grid" id="kpis"></div>
    <div id="roiBreak" class="roi-break"></div>

    <div class="chart-wrap"><canvas id="comparisonChart"></canvas></div>
    <div class="chart-wrap"><canvas id="monthlyChart"></canvas></div>
    <div class="chart-wrap"><canvas id="hourlyChart"></canvas></div>
    <div class="chart-wrap">
        <h3 style="margin:0 0 8px;">Seizoensprofiel:&nbsp;
            <select id="seasonSel">{season_opts}</select>
        </h3>
        <canvas id="seasonalChart"></canvas>
    </div>
    <div class="chart-wrap">
        <h3 style="margin:0 0 8px;">Sanity check — week:&nbsp;
            <button id="weekPrev" type="button" class="week-nav" title="Vorige week">◀</button>
            <select id="weekSel"></select>
            <button id="weekNext" type="button" class="week-nav" title="Volgende week">▶</button>
        </h3>
        <canvas id="weekChart"></canvas>
    </div>
</div>
"""

    # JavaScript voor de verkenner (gewone string i.v.m. JS-accolades).
    _EXPLORER_JS = """
<script>
const L   = DETAIL.labels;
const CFG = DETAIL.configs;
const OPTS = DETAIL.options;
const YEAR = DETAIL.year;
let curWeek = (YEAR && YEAR.default_week) || 0;
const COLORS = {
    pv:'#F9A825', house:'#FF7043', ev:'#43A047',
    imp:'#3949AB', exp:'#4FC3F7', price:'#8E24AA', soc:'#1A237E'
};
const NAMES = {battery:'Overschotopslag', pvopt:'Zelfvoorziening', combined:'Prijsarbitrage'};

function $(id){ return document.getElementById(id); }
function optByKey(k){ return OPTS.find(o => o.key === k); }
function isReference(hk){ return hk === 'dynamic' || hk === 'fixed'; }
function isThermal(hk){ return hk.startsWith('thermal:'); }

function cfgFor(){
    const hk = $('hwSel').value;
    if(isReference(hk)) return CFG[hk];
    if(isThermal(hk)) return CFG['thermal|' + hk.split(':')[1]];
    const o = optByKey(hk);
    if(!o) return CFG['dynamic'];
    if(o.has_battery) return CFG[$('stratSel').value + '|' + hk];
    return CFG['dynamic|' + hk];
}

let charts = {};
function ds(label, data, color, axis){
    return {label, data, borderColor:color, backgroundColor:color,
            borderWidth:2, pointRadius:0, tension:0.25, yAxisID: axis || 'y'};
}
function drawLine(id, labels, datasets, opts){
    if(charts[id]) charts[id].destroy();
    charts[id] = new Chart($(id).getContext('2d'), {type:'line', data:{labels, datasets}, options: opts});
}
const baseOpts = (title, yTitle, extra) => Object.assign({
    responsive:true, interaction:{mode:'index', intersect:false},
    plugins:{ title:{display:true, text:title, font:{size:15}}, legend:{position:'top'} },
    scales:{ y:{title:{display:true, text:yTitle}} }
}, extra || {});

function euro(v){ return '€' + (Math.round(v)).toLocaleString('nl-NL'); }

function updateKPIs(cfg){
    const s = cfg.summary;
    const roi = (s.roi === null) ? '—' : s.roi.toFixed(1) + ' jr';
    const cards = [
        ['Jaarkosten', '€' + s.cost.toFixed(0)],
        ['Besparing vs niets doen', '€' + s.sav_dyn.toFixed(0)],
        ['Besparing vs Vast', '€' + s.sav_fixed.toFixed(0)],
    ];
    if(DETAIL.assumptions.has_pv) cards.push(['Zelfverbruik PV', s.self_cons.toFixed(1) + '%']);
    cards.push(
        ['Grid Import', s.grid_import + ' kWh'],
        ['Grid Export', s.grid_export + ' kWh'],
        ['Investering', '€' + s.investment],
        ['Terugverdientijd', roi],
        ['Cycli/jaar', s.cycles.toFixed(0)],
        ['Verwachte levensduur', s.eff_life.toFixed(1) + ' jr' + (s.cycle_share >= 50 ? ' ⚠' : '')],
        ['Resultaat over levensduur', (s.lifetime_net < 0 ? '−€' : '€') + Math.abs(s.lifetime_net).toLocaleString('nl-NL')],
    );
    $('kpis').innerHTML = cards.map(c =>
        '<div class="kpi"><div class="kpi-val">' + c[1] + '</div><div class="kpi-lbl">' + c[0] + '</div></div>'
    ).join('');
}

function updateRoiBreakdown(){
    const box = $('roiBreak');
    const hk = $('hwSel').value;
    if(isReference(hk) || isThermal(hk)){ box.style.display = 'none'; return; }
    const o = optByKey(hk);
    const cfg = cfgFor();
    if(!o || !cfg){ box.style.display = 'none'; return; }
    box.style.display = 'block';

    const base = CFG['dynamic'].summary;     // niets doen, huidige PV
    const s = cfg.summary;
    const life = DETAIL.assumptions.lifetime_years;
    const cycleLife = DETAIL.assumptions.cycle_life;
    const eol = DETAIL.assumptions.eol_capacity;   // restcapaciteit bij einde levensduur (%)
    const budget = 100 - eol;                // capaciteitsbudget tot EOL (%)
    const calFade = budget / life;           // kalenderveroudering %/jaar
    const cycFade = budget * s.cycles / cycleLife; // cyclische veroudering %/jaar
    const effLife = s.eff_life;              // tijd tot EOL: 1/(1/kalender + cycli/cyclus)
    const avgCap = s.avg_cap;                // gem. capaciteit over levensduur (%)
    const invest = s.investment;
    const vatBasis = DETAIL.assumptions.vat_reclaimable ? 'excl. BTW, BTW terugvorderbaar' : 'incl. BTW';
    const grossSav = s.sav_dyn;              // besparing in jaar 1 (volle capaciteit)
    const avgSav = grossSav * avgCap / 100;  // gem. besparing over levensduur (capaciteit zakt)
    const deprec = invest / effLife;         // afschrijving over de effectieve levensduur
    const netAnnual = avgSav - deprec;
    const payback = (s.roi === null) ? null : s.roi;
    const lifeNet = s.lifetime_net;          // gem. besparing × effectieve levensduur − aanschaf

    const sign = v => (v < 0 ? '−' + euro(Math.abs(v)) : euro(v));
    const row = (label, val, cls) =>
        '<tr class="' + (cls || '') + '"><td>' + label + '</td><td style="text-align:right;">' + val + '</td></tr>';

    const specs = [];
    if(o.storage_kwh > 0) specs.push(o.storage_kwh.toFixed(2).replace('.', ',') + ' kWh opslag');
    if(o.power_kw > 0)    specs.push(o.power_kw.toFixed(1).replace('.', ',') + ' kW omvormer');
    if(o.pv_extra_wp > 0) specs.push('+' + o.pv_extra_wp + ' Wp PV');

    box.innerHTML =
        '<h3>ROI-opbouw — ' + o.label + (o.has_battery ? ' · ' + NAMES[$('stratSel').value] : '') + '</h3>' +
        '<p class="roi-note">' + specs.join(' · ') + '</p>' +
        '<table class="roi-table">' +
            row('Aanschaf hardware (' + vatBasis + ')', '−' + euro(invest), 'sep') +
            '<tr class="grp"><td colspan="2">Jaarlijkse energiekosten (dynamisch contract)</td></tr>' +
            row('&nbsp;&nbsp;Importkosten (verbruik uit net)', sign(-s.imp_cost)) +
            row('&nbsp;&nbsp;Teruglever-opbrengst (export)', sign(s.exp_rev)) +
            row('&nbsp;&nbsp;<strong>Netto energiekosten — deze optie</strong>', sign(-s.cost), 'sub') +
            row('&nbsp;&nbsp;Netto energiekosten — niets doen', sign(-base.cost)) +
            row('<strong>Jaarlijkse besparing t.o.v. niets doen</strong>', sign(grossSav), 'sep') +
            (o.has_battery ?
                '<tr class="grp"><td colspan="2">Batterijslijtage & levensduur (degradatie naar ' + eol + '% capaciteit)</td></tr>' +
                row('&nbsp;&nbsp;Cycli per jaar', s.cycles.toFixed(0)) +
                row('&nbsp;&nbsp;Kalenderveroudering', calFade.toFixed(1).replace('.', ',') + '%/jaar') +
                row('&nbsp;&nbsp;Cyclische veroudering (' + s.cycles.toFixed(0) + ' / ' + cycleLife.toLocaleString('nl-NL') + ' cycli)',
                    cycFade.toFixed(1).replace('.', ',') + '%/jaar') +
                row('&nbsp;&nbsp;Aandeel slijtage door cycli', s.cycle_share + '%' + (s.cycle_share >= 50 ? ' ⚠' : '')) +
                row('&nbsp;&nbsp;<strong>Effectieve levensduur</strong> (tijd tot ' + eol + '% capaciteit)',
                    '<strong>' + effLife.toFixed(1) + ' jaar</strong>', 'sub')
                : '') +
            '<tr class="grp"><td colspan="2">Afschrijving & terugverdientijd</td></tr>' +
            (o.has_battery ?
                row('&nbsp;&nbsp;Gem. besparing over levensduur (capaciteit zakt naar ' + eol + '%, gem. ' + avgCap + '%)', sign(avgSav))
                : '') +
            row('&nbsp;&nbsp;Afschrijving (' + euro(invest) + ' / ' + effLife.toFixed(1) + ' jaar effectief)', '−' + euro(deprec)) +
            row('&nbsp;&nbsp;<strong>Netto jaarlijks voordeel</strong> (gem. besparing − afschrijving)', sign(netAnnual), 'sub') +
            row('<strong>Eenvoudige terugverdientijd</strong> (' + euro(invest) + ' / ' + euro(grossSav) + ', jaar 1)',
                payback === null ? 'n.v.t.' : payback.toFixed(1) + ' jaar', 'sep') +
            row('<strong>Netto resultaat over levensduur</strong> (gem. besparing × ' + effLife.toFixed(1) + ' jr − aanschaf)', sign(lifeNet), 'sub') +
        '</table>' +
        '<p class="roi-note">Degradatiemodel: kalender- én cyclusveroudering vreten samen aan het capaciteitsbudget ' +
        '(tot ' + eol + '% restcapaciteit). De capaciteit zakt lineair, dus de jaarbesparing schaalt mee. ' +
        'Prijsarbitrage cyclet meer en verkort daardoor de levensduur. Lineaire afschrijving, exclusief rente. ' +
        'Een positief resultaat over levensduur betekent winst.</p>';
}

function updateComparison(){
    const hk = $('hwSel').value;
    const labels = ['Niets doen (dyn.)'], cost = [CFG['dynamic'].summary.cost], sav = [0];
    if(hk === 'fixed'){
        labels.push('Vast contract'); cost.push(CFG['fixed'].summary.cost); sav.push(CFG['fixed'].summary.sav_dyn);
    } else if(!isReference(hk)){
        const o = optByKey(hk);
        if(o.has_battery){
            ['battery','pvopt','combined'].forEach(sc => {
                const c = CFG[sc + '|' + hk];
                if(c){ labels.push(NAMES[sc]); cost.push(c.summary.cost); sav.push(c.summary.sav_dyn); }
            });
        } else {
            const c = CFG['dynamic|' + hk];
            if(c){ labels.push('Alleen extra PV'); cost.push(c.summary.cost); sav.push(c.summary.sav_dyn); }
        }
    }
    if(charts.cmp) charts.cmp.destroy();
    charts.cmp = new Chart($('comparisonChart').getContext('2d'), {
        type:'bar',
        data:{ labels, datasets:[
            {label:'Jaarkosten (€)', data:cost, backgroundColor:'#5b8fb0', yAxisID:'y'},
            {label:'Besparing vs niets doen (€)', data:sav, backgroundColor:'#43A047', yAxisID:'y1'},
        ]},
        options:{ responsive:true,
            plugins:{ title:{display:true, text:'Kosten & besparing voor de gekozen hardware', font:{size:15}} },
            scales:{ y:{title:{display:true, text:'Jaarkosten (€)'}},
                     y1:{position:'right', grid:{drawOnChartArea:false}, title:{display:true, text:'Besparing (€)'}} } }
    });
}

function updateMonthly(cfg){
    const m = cfg.monthly;
    const datasets = [ds('Huisverbruik', m.house, COLORS.house)];
    if(DETAIL.assumptions.has_pv) datasets.unshift(ds('PV Productie', m.pv, COLORS.pv));
    if(DETAIL.assumptions.has_ev) datasets.push(ds('EV Laden', m.ev, COLORS.ev));
    datasets.push(ds('Grid Import', m.imp, COLORS.imp), ds('Grid Export', m.exp, COLORS.exp));
    drawLine('monthlyChart', L.months, datasets,
        baseOpts('Maandelijkse energiestromen', 'Energie (kWh)'));
}

function updateHourly(cfg){
    const h = cfg.hourly;
    const soc = ds('Batterij SoC (%)', h.soc, COLORS.soc, 'y1'); soc.borderDash = [6,4];
    const datasets = [];
    if(DETAIL.assumptions.has_pv) datasets.push(ds('PV', h.pv, COLORS.pv));
    datasets.push(ds('Huisverbruik', h.house, COLORS.house));
    if(DETAIL.assumptions.has_ev) datasets.push(ds('EV', h.ev, COLORS.ev));
    datasets.push(ds('Grid Import', h.imp, COLORS.imp), ds('Grid Export', h.exp, COLORS.exp),
        ds('Prijs (ct/kWh)', h.price, COLORS.price, 'y1'), soc);
    drawLine('hourlyChart', L.hours, datasets,
        baseOpts('Gemiddeld uurprofiel (per uur van de dag)', 'Vermogen (kW)', {
        scales:{ y:{title:{display:true, text:'Vermogen (kW)'}},
                 y1:{position:'right', min:0, grid:{drawOnChartArea:false}, title:{display:true, text:'Prijs (ct) / SoC (%)'}} }
    }));
}

function updateSeasonal(cfg){
    const season = $('seasonSel').value;
    const sd = cfg.seasonal[season];
    const soc = ds('Batterij SoC (%)', sd.soc, COLORS.soc, 'y1'); soc.borderDash = [6,4];
    const datasets = [ds('Huisverbruik', sd.house, COLORS.house)];
    if(DETAIL.assumptions.has_pv) datasets.unshift(ds('PV', sd.pv, COLORS.pv));
    datasets.push(ds('Grid Import', sd.imp, COLORS.imp), soc);
    drawLine('seasonalChart', L.hours, datasets,
        baseOpts('Uurprofiel — ' + season, 'Vermogen (kW)', {
        scales:{ y:{title:{display:true, text:'Vermogen (kW)'}},
                 y1:{position:'right', min:0, max:105, grid:{drawOnChartArea:false}, title:{display:true, text:'SoC (%)'}} }
    }));
}

function updateWeek(cfg){
    const w = cfg.week;
    const wk = YEAR.weeks[curWeek] || YEAR.weeks[0];
    const a = wk.i0, b = wk.i0 + wk.n;
    const sl = arr => arr.slice(a, b);

    const priceFull = w.is_fixed ? YEAR.price.map(() => YEAR.price_fixed_ct) : YEAR.price;
    const pvFull = DETAIL.assumptions.has_pv
        ? (YEAR.pv[w.pvf] || YEAR.pv[Object.keys(YEAR.pv)[0]] || [])
        : null;
    const evFull = DETAIL.assumptions.has_ev ? (w.is_fixed ? YEAR.ev_imm : YEAR.ev_flex) : null;

    const datasets = [];
    if(DETAIL.assumptions.has_ev && YEAR.plugged){
        const plug = sl(YEAR.plugged);
        if(plug.some(p => p)){
            datasets.push({
                label:'EV ingeplugd', data: plug.map(p => p ? 100 : 0),
                yAxisID:'y1', stepped:true, fill:'origin',
                backgroundColor:'rgba(67,160,71,0.12)', borderWidth:0, pointRadius:0, order:99
            });
        }
    }
    if(DETAIL.assumptions.has_ev && evFull){
        const ev = ds('EV Laden (kW)', sl(evFull), COLORS.ev);
        ev.stepped = true; ev.fill = true; ev.backgroundColor = 'rgba(67,160,71,0.30)';
        datasets.push(ev);
    }
    if(DETAIL.assumptions.has_pv && pvFull){
        datasets.push(ds('PV Opwek (kW)', sl(pvFull), COLORS.pv));
    }
    datasets.push(ds('Huisverbruik (kW)', sl(YEAR.house), COLORS.house));
    datasets.push(ds('Grid Import (kW)', sl(w.imp), COLORS.imp));
    datasets.push(ds('Grid Export (kW)', sl(w.exp), COLORS.exp));
    const price = ds('Prijs (ct/kWh)', sl(priceFull), COLORS.price, 'y1'); price.stepped = true;
    const soc   = ds('Batterij SoC (%)', sl(w.soc), COLORS.soc, 'y1'); soc.borderDash = [6,4];
    datasets.push(price, soc);

    const sel = $('weekSel'); if(sel) sel.value = curWeek;
    drawLine('weekChart', sl(YEAR.tlabels), datasets,
        baseOpts('Sanity check — week ' + (curWeek + 1) + '/' + YEAR.weeks.length + ' (' + wk.label + ')', 'Vermogen (kW)', {
            scales:{ x:{ticks:{maxTicksLimit:14, autoSkip:true}},
                     y:{title:{display:true, text:'Vermogen (kW)'}, beginAtZero:true},
                     y1:{position:'right', min:0, max:110, grid:{drawOnChartArea:false}, title:{display:true, text:'Prijs (ct) / SoC (%)'}} }
        }));
}

function setWeek(i){
    curWeek = Math.max(0, Math.min(YEAR.weeks.length - 1, i));
    keepScroll(() => updateWeek(currentCfg()));
}

function refreshAll(){
    const hk = $('hwSel').value;
    const ref = isReference(hk);
    const thermal = isThermal(hk);
    const o = (ref || thermal) ? null : optByKey(hk);
    const hasBattery = !!(o && o.has_battery);
    $('stratSel').disabled = !hasBattery || thermal;
    $('batNote').style.display = (!ref && !thermal && o && !hasBattery) ? 'block' : 'none';
    const cfg = cfgFor() || CFG['dynamic'];
    updateKPIs(cfg);
    updateRoiBreakdown();
    updateComparison();
    updateMonthly(cfg);
    updateHourly(cfg);
    updateSeasonal(cfg);
    updateWeek(cfg);
}

function openExplorerFromRank(optionKey, scenarioKey){
    const hw = $('hwSel');
    if(!hw) return;
    if(optionKey && optionKey.startsWith('thermal_')){
        hw.value = 'thermal:' + optionKey.replace('thermal_', '');
    } else {
        hw.value = optionKey;
    }
    const strat = $('stratSel');
    if(strat && scenarioKey && scenarioKey !== 'dynamic' && !scenarioKey.endsWith('+thermal')
       && !['conservative','profile','oracle'].includes(scenarioKey)){
        strat.value = scenarioKey.replace('+thermal', '');
    }
    refreshAll();
    const explorer = $('explorer');
    if(explorer) explorer.scrollIntoView({behavior:'smooth', block:'start'});
}
window.openExplorerFromRank = openExplorerFromRank;

function currentCfg(){ return cfgFor() || CFG['dynamic']; }

// Behoud de scrollpositie: het herbouwen van grafieken/HTML verandert kort de
// paginahoogte, waardoor de browser anders zou verspringen.
function keepScroll(fn){
    const y = window.scrollY;
    fn();
    window.scrollTo(0, y);
    requestAnimationFrame(() => window.scrollTo(0, y));
}
['hwSel','stratSel'].forEach(id => $(id).addEventListener('change', () => keepScroll(refreshAll)));
$('seasonSel').addEventListener('change', () => keepScroll(() => updateSeasonal(currentCfg())));

// Sanity-check week-navigator (dropdown + vorige/volgende)
(function initWeeks(){
    const sel = $('weekSel');
    if(!sel || !YEAR || !YEAR.weeks) return;
    sel.innerHTML = YEAR.weeks.map((w, i) =>
        '<option value="' + i + '">' + (i + 1) + '. ' + w.label + '</option>').join('');
    sel.value = curWeek;
    sel.addEventListener('change', () => setWeek(+sel.value));
    $('weekPrev').addEventListener('click', () => setWeek(curWeek - 1));
    $('weekNext').addEventListener('click', () => setWeek(curWeek + 1));
})();

refreshAll();
</script>
"""

    # -------------------------------------------------------------------------
    # ROI-ranglijst van alle hardware-opties
    # -------------------------------------------------------------------------

    def _build_ranking_section(self, ranking_df: Optional[pd.DataFrame]) -> str:
        if ranking_df is None or ranking_df.empty:
            return ""
        rows = ranking_df.to_dict(orient='records')
        data_json = json.dumps(rows)
        return f"""
<div class="section" id="ranking-section">
    <div class="rank-body">
    <div class="rank-intro">
    <h2>📊 ROI-ranglijst — alle hardware-opties</h2>
    <p>Elke rij is een combinatie van een hardware-optie en strategie, beoordeeld t.o.v.
       "niets doen" (dynamisch contract, huidige PV). Klik op een kolomkop om te sorteren,
       of op een rij om die combinatie in de interactieve verkenner te openen.
       Standaard gesorteerd op jaarlijks rendement. Klik op een hardware-optie om de
       webshop-pagina te openen.</p>
    </div>
    <div class="rank-scroll">
        <table class="rank-table" id="rankTable">
            <thead><tr id="rankHead"></tr></thead>
            <tbody id="rankBody"></tbody>
        </table>
    </div>
    <p class="roi-note">Levensduur = effectieve jaren tot {int(BATTERY_EOL_CAPACITY * 100)}% restcapaciteit (kalender- + cyclusveroudering).
       Terugverdientijd is eenvoudig (jaar 1, volle capaciteit); het resultaat over de levensduur
       verrekent de capaciteitsdaling.</p>
    <p class="roi-note">{html.escape(_battery_assumptions_summary())}</p>
    </div>
</div>

<script>
const RANKING = {data_json};
const STRAT_COLOR = {{
    'Overschotopslag':'#3682c8',
    'Zelfvoorziening':'#7e57c2',
    'Prijsarbitrage':'#41b98c',
    'Geen batterij':'#969696',
    'Warmte (conservatief)':'#e65100',
    'Warmte (profiel)':'#ef6c00',
    'Warmte (oracle)':'#ff9800'
}};
const RANK_COLS = [
    {{key:'Option',              label:'Hardware-optie',  type:'text',  dir:'asc'}},
    {{key:'Strategy',            label:'Strategie',       type:'strat', dir:'asc'}},
    {{key:'Investment',          label:'Investering',     type:'eur',   dir:'asc'}},
    {{key:'Hardware_Investment', label:'= Hardwarekosten', type:'eur',   dir:'asc'}},
    {{key:'Extra_Costs',         label:'+ Extra kosten',  type:'eur',   dir:'asc'}},
    {{key:'Savings_vs_Dynamic',  label:'Besparing',       sub:'per jaar', type:'eur', dir:'desc'}},
    {{key:'Lifetime_Savings',    label:'Besparing',       sub:'levensduur', type:'eur', dir:'desc'}},
    {{key:'ROI_Years',           label:'Terugverdientijd',type:'years', dir:'asc'}},
    {{key:'Cycles_Year',         label:'Cycli/jaar',      type:'int',   dir:'asc'}},
    {{key:'Eff_Life_Years',      label:'Levensduur',      type:'years', dir:'desc'}},
    {{key:'Self_Consumption',     label:'Zelfverbruik PV', type:'pct',   dir:'desc'}},
    {{key:'Lifetime_Net',        label:'Resultaat',       sub:'levensduur', type:'eur', dir:'desc'}},
    {{key:'Annual_Return_Pct',   label:'Rendement',       sub:'per jaar', type:'ret', dir:'desc'}},
];
let rankSort = {{ col: 12, dir: 'desc' }};   // standaard: Rendement/jaar aflopend
const bestMetric = Math.max.apply(null, RANKING.map(r => r.Annual_Return_Pct));

function rankFmt(v, type){{
    if(type === 'eur')   return (v < 0 ? '−€' : '€') + Math.abs(Math.round(v)).toLocaleString('nl-NL');
    if(type === 'years') return (v >= 900) ? 'n.v.t.' : v.toFixed(1).replace('.', ',') + ' jr';
    if(type === 'int')   return Math.round(v).toString();
    if(type === 'pct')   return v.toFixed(1).replace('.', ',') + '%';
    if(type === 'ret')   return (v <= -900) ? 'n.v.t.' : v.toFixed(1).replace('.', ',') + '%';
    return v;
}}

function esc(s){{
    return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}}

// Render de hardware-optie als '+'-gescheiden lijst, met elk onderdeel gelinkt aan
// zijn webshop-URL (indien aanwezig). Valt terug op de platte labeltekst.
function optionLinks(r){{
    const parts = r.OptionLinks;
    if(!parts || !parts.length) return esc(r.Option);
    return parts.map(p => p.url
        ? '<a href="' + esc(p.url) + '" target="_blank" rel="noopener">' + esc(p.name) + '</a>'
        : esc(p.name)
    ).join(' + ');
}}

function rankThLabel(c, arrow){{
    if(c.sub) return '<span class="rank-th-main">' + c.label + arrow + '</span>'
        + '<span class="rank-th-sub">' + c.sub + '</span>';
    return c.label + arrow;
}}

function buildRanking(){{
    const head = document.getElementById('rankHead');
    head.innerHTML = RANK_COLS.map((c, i) => {{
        const arrow = (i === rankSort.col) ? (rankSort.dir === 'asc' ? ' ▲' : ' ▼') : '';
        const align = (c.type === 'text' || c.type === 'strat') ? 'left' : 'right';
        const cls = c.sub ? 'rank-th-has-sub' : '';
        const classAttr = cls ? ' class="' + cls + '"' : '';
        return '<th' + classAttr + ' style="text-align:' + align + ';cursor:pointer;" onclick="sortRanking(' + i + ')">'
             + rankThLabel(c, arrow) + '</th>';
    }}).join('');

    const col = RANK_COLS[rankSort.col];
    const asc = rankSort.dir === 'asc';
    const rows = RANKING.slice().sort((a, b) => {{
        let x = a[col.key], y = b[col.key];
        if(col.type === 'text' || col.type === 'strat'){{
            return asc ? String(x).localeCompare(y) : String(y).localeCompare(x);
        }}
        return asc ? x - y : y - x;
    }});

    document.getElementById('rankBody').innerHTML = rows.map(r => {{
        const isBest = (r.Annual_Return_Pct === bestMetric);
        const tds = RANK_COLS.map(c => {{
            if(c.type === 'strat'){{
                const col = STRAT_COLOR[r.Strategy] || '#888';
                return '<td><span class="strat-dot" style="background:' + col + '"></span>' + r.Strategy + '</td>';
            }}
            if(c.key === 'Option'){{
                return '<td style="text-align:left">' + optionLinks(r) + '</td>';
            }}
            const align = (c.type === 'text') ? 'left' : 'right';
            return '<td style="text-align:' + align + '">' + rankFmt(r[c.key], c.type) + '</td>';
        }}).join('');
        return '<tr class="' + (isBest ? 'rank-best ' : '') + 'rank-row"'
            + ' data-option-key="' + esc(r.OptionKey) + '" data-scenario-key="' + esc(r.ScenarioKey) + '">'
            + tds + '</tr>';
    }}).join('');
}}

function initRankRowClicks(){{
    const body = document.getElementById('rankBody');
    if(!body || body.dataset.clickInit) return;
    body.dataset.clickInit = '1';
    body.addEventListener('click', function(e){{
        if(e.target.closest('a')) return;
        const tr = e.target.closest('tr.rank-row');
        if(!tr || !window.openExplorerFromRank) return;
        openExplorerFromRank(tr.getAttribute('data-option-key'), tr.getAttribute('data-scenario-key'));
    }});
}}

function sortRanking(i){{
    if(rankSort.col === i){{
        rankSort.dir = (rankSort.dir === 'asc') ? 'desc' : 'asc';
    }} else {{
        rankSort.col = i;
        rankSort.dir = RANK_COLS[i].dir;
    }}
    buildRanking();
}}
buildRanking();
initRankRowClicks();
</script>
"""

    # -------------------------------------------------------------------------
    # Modelaanames & configuratie (context voor de resultaten)
    # -------------------------------------------------------------------------

    def _build_assumptions_section(self, detail: Optional[Dict]) -> str:
        """Blok met configureerbare aannames die nog niet in prijs- of strategie-uitleg staan."""
        assumptions = (detail or {}).get('assumptions', {})
        has_meas_pv = assumptions.get('has_measured_pv', True)
        pv_wp = int(assumptions.get('pv_current_wp', 0) or 0)
        period_start = assumptions.get('period_start')
        period_end = assumptions.get('period_end')
        period_hours = assumptions.get('period_hours')
        saldering = "aan" if ENABLE_SALDERING else "uit"
        vat_basis = (
            '"Prijs ex BTW" (BTW terugvorderbaar op batterij/omvormer)'
            if INVESTMENT_VAT_RECLAIMABLE
            else '"Prijs incl BTW" (BTW is een echte kostenpost)'
        )

        period_line = "periode uit opgehaalde energiedata"
        if period_start and period_end:
            hours_note = ""
            if period_hours:
                hours_note = f", {period_hours:,.0f} uur".replace(',', '.')
            period_line = f"{period_start} – {period_end}{hours_note}"

        price_res_label = assumptions.get('price_resolution_label', '')
        price_res_line = price_res_label or f"{TIME_RESOLUTION_MINUTES} min (config)"
        pre_warning = assumptions.get('pre_quarter_hour_warning')
        price_note = ""
        if pre_warning:
            price_note = (
                f"\nlet op         = uurprijzen vóór 01-10-2025 ({pre_warning['from']} t/m "
                f"{pre_warning['until']}) worden per kwartier herhaald"
            )

        simulation_formula = f"""tijdstap        = {TIME_RESOLUTION_MINUTES} minuten
prijsresolutie  = {price_res_line}{price_note}

simulatieperiode = {period_line}
saldering        = {saldering}     # ENABLE_SALDERING
                              # import en export worden apart gewaardeerd"""

        hardware_formula = f"""hardware_csv  = {HARDWARE_CSV}
                              # HARDWARE_CSV — kandidaatcombinaties en aanschafprijzen

per optie:
  investering = som hardware (ex of incl BTW) + som extra kosten (altijd incl. BTW)
  extra kosten = installatie-aanpassing; BTW niet terugvorderbaar, altijd volledig mee
  prijsbasis hardware = {vat_basis}
                # INVESTMENT_VAT_RECLAIMABLE; zonnepanelen: BTW 0% (incl = ex)
  capaciteit  = opslag uit CSV (kWh) — per gekozen hardware-optie
  vermogen    = omvormervermogen uit CSV (kW) — max laden én ontladen"""

        if has_meas_pv and pv_wp > 0:
            pv_formula = f"""huidige_pv_wp = {pv_wp} Wp          # PV_CURRENT_WP

pv_gemeten(u) = uurlijkse PV-opwek uit energiedata (kWh)

pv_optie(u)   = pv_gemeten(u) × (pv_extra_wp + huidige_pv_wp) / huidige_pv_wp
              # lineaire opschaling bij extra panelen uit de CSV"""
            pv_note = (
                "Gemeten PV-profiel uit Home Assistant; extra Wp uit de hardware-CSV "
                "worden lineair opgeschaald."
            )
        else:
            pv_formula = f"""pv_yield      = {PV_YIELD_KWH_PER_KWP_YEAR:g} kWh/kWp/jaar
                              # PV_YIELD_KWH_PER_KWP_YEAR

pv_synthetisch(u) = gewicht(u) × (pv_extra_wp / 1000) × pv_yield / som(gewicht)
                  # NL-achtig uur-/seizoensprofiel; geen meetsensor"""
            pv_note = (
                "Geen gemeten PV: hypothetische opties krijgen een gesynthetisch "
                "jaarprofiel op basis van de extra Wp uit de CSV."
            )

        eol_pct = int(BATTERY_EOL_CAPACITY * 100)
        degradation_formula = f"""eol_capaciteit = {BATTERY_EOL_CAPACITY:g}          # BATTERY_EOL_CAPACITY ({eol_pct}% restcapaciteit)
budget         = 1 − eol_capaciteit       # capaciteitsverlies tot einde levensduur

cycli_per_jaar = 0.5 × som(laden) / capaciteit × (365 / simulatiedagen)
               # full-equivalent cycli; vergelijkbaar tussen strategieën

kalender_fade  = budget / {BATTERY_LIFETIME_YEARS:g}              # BATTERY_LIFETIME_YEARS
cyclus_fade    = budget × cycli_per_jaar / {BATTERY_CYCLE_LIFE:g}   # BATTERY_CYCLE_LIFE

effectieve_levensduur = 1 / (1/{BATTERY_LIFETIME_YEARS:g} + cycli_per_jaar/{BATTERY_CYCLE_LIFE:g})
gem_capaciteit        = (1 + eol_capaciteit) / 2   # lineair dalend over de levensduur

jaarbesparing_gem  = jaar1_besparing × gem_capaciteit
lifetime_net       = jaarbesparing_gem × effectieve_levensduur − investering
rendement_per_jaar = lifetime_net / effectieve_levensduur / investering × 100%"""

        forecast_formula = f"""FORECAST_HORIZON_HOURS = {FORECAST_HORIZON_HOURS:g}
                              # rollend vooruitzicht voor prijspercentielen

fwd_cheap(u)     = percentiel(spot[u : u+{FORECAST_HORIZON_HOURS:g}], {ARBITRAGE_CHEAP_QUANTILE:g})
                   # ARBITRAGE_CHEAP_QUANTILE — goedkoop → netladen (heuristiek)

fwd_discharge(u) = percentiel(spot[u : u+{FORECAST_HORIZON_HOURS:g}], {ARBITRAGE_DISCHARGE_QUANTILE:g})
                   # ARBITRAGE_DISCHARGE_QUANTILE — ontlaad naar huis

fwd_expensive(u) = percentiel(spot[u : u+{FORECAST_HORIZON_HOURS:g}], {ARBITRAGE_EXPENSIVE_QUANTILE:g})
                   # ARBITRAGE_EXPENSIVE_QUANTILE — duur uur

fwd_excess_solar(u) = som(max(0, pv − last) over [u : u+{SOLAR_ORACLE_HORIZON_HOURS:g}])
                      # SOLAR_ORACLE_HORIZON_HOURS — verwacht PV-overschot

# Alleen bij de heuristische fallback (Overschotopslag / LP mislukt):
solar_reserve_max = capaciteit × {ARBITRAGE_SOLAR_RESERVE_MAX_FRAC:g}   # ARBITRAGE_SOLAR_RESERVE_MAX_FRAC
min_net_lading    = {ARBITRAGE_MIN_GRID_CHARGE_KWH:g} kWh/uur           # ARBITRAGE_MIN_GRID_CHARGE_KWH"""

        blocks = [
            ("Simulatieperiode & tijdstap",
             "Op welke tijdschaal en over welke periode de energiebalans wordt doorgerekend.",
             simulation_formula),
            ("Hardware & investering",
             "Hoe aanschafcombinaties en prijzen uit de CSV in de ROI komen.",
             hardware_formula),
            ("PV-profiel",
             pv_note,
             pv_formula),
            ("Batterijslijtage & levensduur",
             "Degradatiemodel achter levensduur, gemiddelde capaciteit en het resultaat over de levensduur. "
             "Zie ook de ROI-opbouw in de verkenner.",
             degradation_formula),
            ("Vooruitblik & prijsdrempels",
             "Prijs- en PV-orakels voor de heuristische Overschotopslag en als LP-fallback. "
             "Zelfvoorziening en Prijsarbitrage gebruiken perfecte vooruitblik (lineaire optimalisatie).",
             forecast_formula),
        ]

        cards = []
        for title, intro, formula in blocks:
            cards.append(f"""
                <div class="scenario-card">
                    <h4>{html.escape(title)}</h4>
                    <p>{html.escape(intro)}</p>
                    <details class="algo-details">
                        <summary>Toon formules</summary>
                        <pre class="price-formula">{html.escape(formula)}</pre>
                    </details>
                </div>""")

        return f"""
                    <div class="explainer-block" id="modelaanames">
                        <h3>Modelaanames &amp; configuratie</h3>
                        <p>Waarden komen uit je lokale <code>config.py</code> tenzij ze per hardware-optie
                           uit <code>{html.escape(HARDWARE_CSV)}</code> komen. 
                           Contractprijzen en batterijstrategieën staan in de volgende secties.</p>
                        <div class="assumptions-stack">
                            {''.join(cards)}
                        </div>
                    </div>"""

    # -------------------------------------------------------------------------
    # Contracten & prijsopbouw
    # -------------------------------------------------------------------------

    def _build_pricing_section(self) -> str:
        """Toon de prijsformules van het vaste en dynamische referentiecontract."""
        vat = f"{VAT_RATE:g}"
        vat_pct = round((VAT_RATE - 1) * 100)
        eb = f"{ENERGY_TAX_INCL_VAT:.4f}"
        inkoop = f"{PURCHASE_FEE_INCL_VAT:.4f}"
        verkoop = f"{FEEDIN_FEE_INCL_VAT:.4f}"
        fixed_imp = f"{FIXED_RATE:.4f}"
        fixed_exp = f"{FIXED_FEED_IN_TARIFF:.4f}"

        spot_example = 0.10
        ex_imp = dynamic_import_price(spot_example)
        ex_exp = dynamic_export_price(spot_example)

        fixed_formula = f"""importprijs  = {fixed_imp} €/kWh     # FIXED_RATE
exportprijs = {fixed_exp} €/kWh     # FIXED_FEED_IN_TARIFF

uurkosten = import × importprijs − export × exportprijs"""

        dynamic_formula = f"""spot(u)     = beursprijs uur u (€/kWh, excl. BTW)

importprijs(u) = spot(u) × {vat} + {eb} + {inkoop}
               = spot(u) × {vat} + energiebelasting + inkoopvergoeding
               # BTW-factor VAT_RATE ({vat_pct}%); heffingen incl. BTW, niet nogmaals × BTW

exportprijs(u) = spot(u) × {vat} + {verkoop}
               = spot(u) × {vat} + verkoopvergoeding
               # geen energiebelasting op teruglevering

uurkosten(u) = import(u) × importprijs(u) − export(u) × exportprijs(u)"""

        return f"""
            <div class="explainer-block" id="pricing">
                <h3>Contracten &amp; prijsopbouw</h3>
                <p>De simulatie rekent met twee referentiecontracten. Alle energiekosten in dit
                   rapport volgen onderstaande formules (waarden uit <code>config.py</code>).
                   <strong>Saldering is uitgeschakeld</strong> — import en export worden apart
                   gewaardeerd.</p>
                <div style="display:flex; gap:16px; flex-wrap:wrap;">
                    <div class="scenario-card" style="border-left:4px solid #5b8fb0;">
                        <h4>Vast contract</h4>
                        <p>Vlak tarief, onafhankelijk van het uur. Gebruikt als referentie
                           (<em>niets doen — vast</em>) en voor het EV-laadschema bij vast tarief.</p>
                        <details class="algo-details">
                            <summary>Toon formules</summary>
                            <pre class="price-formula">{html.escape(fixed_formula)}</pre>
                        </details>
                    </div>
                    <div class="scenario-card" style="border-left:4px solid #8E24AA;">
                        <h4>Dynamisch contract</h4>
                        <p>Uurprijzen op basis van de NL day-ahead spot (excl. BTW, via
                           energy-charts.info). Gebruikt als baseline
                           (<em>niets doen — dynamisch</em>) en voor alle batterijstrategieën.</p>
                        <details class="algo-details">
                            <summary>Toon formules</summary>
                            <pre class="price-formula">{html.escape(dynamic_formula)}</pre>
                        </details>
                    </div>
                </div>
                <p class="insight"><strong>Rekenvoorbeeld dynamisch</strong> bij spot = €{spot_example:.2f}/kWh:
                   import = {spot_example:.2f} × {vat} + {eb} + {inkoop} =
                   <strong>€{ex_imp:.4f}/kWh</strong> &nbsp;|&nbsp;
                   export = {spot_example:.2f} × {vat} + {verkoop} =
                   <strong>€{ex_exp:.4f}/kWh</strong>.
                   Het verschil komt vooral door de energiebelasting op import.</p>
            </div>
        """

    # -------------------------------------------------------------------------
    # Batterijstrategieën (uitleg + pseudocode)
    # -------------------------------------------------------------------------

    def _build_battery_strategies_section(self, baseline_pv: str) -> str:
        """Uitleg en pseudocode van de drie batterijstrategieën (en optioneel EV)."""
        eff = BATTERY_ROUND_TRIP_EFFICIENCY
        min_soc = BATTERY_MIN_SOC
        max_soc = BATTERY_MAX_SOC
        vat = f"{VAT_RATE:g}"
        eb = f"{ENERGY_TAX_INCL_VAT:g}"
        inkoop = f"{PURCHASE_FEE_INCL_VAT:g}"
        verkoop = f"{FEEDIN_FEE_INCL_VAT:g}"
        cyc_life = f"{BATTERY_CYCLE_LIFE:g}"
        ev_rate = f"{EV_MAX_CHARGE_RATE_KW:g}"
        fixed_rate = f"{FIXED_RATE:g}"

        battery_code = f"""PARAMETERS (uit de gekozen hardware-optie)
  capaciteit   = opslag van de batterij (kWh)
  vermogen     = omvormervermogen (kW)        # geldt voor laden én ontladen

CONSTANTEN (uit config.py)
  min_soc_frac = {min_soc:g}                         # BATTERY_MIN_SOC
  max_soc_frac = {max_soc:g}                         # BATTERY_MAX_SOC
  rendement    = {eff:g}                        # BATTERY_ROUND_TRIP_EFFICIENCY (round-trip)
                                            # per richting: wortel(rendement)

min_soc = capaciteit * min_soc_frac
max_soc = capaciteit * max_soc_frac
soc     = min_soc
voor elk uur:
    netto = huisverbruik + ev_laden - pv_opwek

    # 1) PV-overschot opslaan
    als netto < 0:
        overschot = -netto
        laad      = min(overschot, vermogen, vrije_ruimte(soc, max_soc))
        soc       = soc + laad * wortel(rendement)

    # 2) Tekort dekken uit de batterij
    als netto > 0:
        beschikbaar = (soc - min_soc) * wortel(rendement)
        ontlaad     = min(netto, vermogen, beschikbaar)
        soc         = soc - ontlaad / wortel(rendement)

    rest -> import van / export naar het net

# Geen enkele prijsdrempel: deze strategie reageert puur op PV-overschot."""

        arbitrage_code = f"""DOEL: minimaliseer de totale energiekosten over de hele periode.
      Dit is een lineaire optimalisatie met perfecte vooruitblik (geen vuistregels):
      de optimizer kiest vrij tussen import, export, laden en ontladen.

PARAMETERS (uit de gekozen hardware-optie)
  capaciteit = opslag van de batterij (kWh)
  vermogen   = omvormervermogen (kW)              # max laden én ontladen per uur

CONSTANTEN (uit config.py)
  min_soc_frac   = {min_soc:g}                            # BATTERY_MIN_SOC
  max_soc_frac   = {max_soc:g}                            # BATTERY_MAX_SOC
  rendement      = {eff:g}                           # BATTERY_ROUND_TRIP_EFFICIENCY (per richting: wortel)
  importprijs(u) = spot(u) * {vat} + {eb} + {inkoop}   # spot*BTW + energiebelasting + inkoopvergoeding
  exportprijs(u) = spot(u) * {vat} + {verkoop}         # spot*BTW + verkoopvergoeding (geen energiebelasting)
  slijtagekost   = batterijprijs / (2 * {cyc_life} * capaciteit)   # EUR/kWh laden (BATTERY_CYCLE_LIFE)
                                                  # batterijprijs = batterij/omvormer-aanschaf (zonder losse PV),
                                                  # op dezelfde BTW-basis als de investering (INVESTMENT_VAT_RECLAIMABLE)

BESLISSINGEN per uur u (in kWh, alle >= 0 tenzij anders):
  import(u), export(u)
  laad(u)    in [0, vermogen]                     # uit net of PV
  ontlaad(u) in [0, vermogen]                     # naar huis of net
  curtail(u) in [0, pv(u)]                         # PV bewust niet benutten (bij negatieve prijs)
  soc(u)     in [capaciteit*min_soc_frac, capaciteit*max_soc_frac]

MINIMALISEER  som over alle uren u van:
    import(u) * importprijs(u)  -  export(u) * exportprijs(u)  +  laad(u) * slijtagekost

ONDER VOORWAARDEN, voor elk uur u:
    # 1) energiebalans op de meter
    pv(u) - curtail(u) + import(u) + ontlaad(u) = huis(u) + ev(u) + export(u) + laad(u)
    # 2) batterijdynamiek met round-trip rendement
    soc(u) = soc(u-1) + laad(u)*wortel(rendement) - ontlaad(u)/wortel(rendement)

# Wat hier vanzelf uit volgt (geen aparte regels nodig):
#  - goedkoop bijladen uit het net, ontladen om dure import te vermijden
#  - VERKOPEN op een prijspiek als de zon de batterij daarna toch weer vult
#  - nooit een transactie waarbij round-trip-verlies + slijtage de winst opeet
# Omdat import altijd duurder is dan export (energiebelasting + BTW), is import
# vermijden meestal waardevoller dan terugleveren; verkopen gebeurt alleen als
# de opgeslagen energie geen duurder uur meer hoeft te dekken.
# De slijtagekost telt alleen mee in deze afweging (niet in de jaarrekening); de
# batterijdegradatie wordt verder verrekend via de effectieve levensduur."""

        pvopt_code = f"""DOEL: minimaliseer net-uitwisseling; is import/export onvermijdelijk,
      doe het dan tegen de gunstigste prijs — maar importeer NOOIT puur om later te
      kunnen exporteren. De truc: tel strafpunten op het NET-AANSLUITPUNT, en laat
      zowel import als export ALTIJD positieve strafpunten opleveren.

PARAMETERS (uit de gekozen hardware-optie)
  capaciteit = opslag van de batterij (kWh)
  vermogen   = omvormervermogen (kW)

CONSTANTEN (uit config.py)
  min_soc_frac   = {min_soc:g}                            # BATTERY_MIN_SOC
  max_soc_frac   = {max_soc:g}                            # BATTERY_MAX_SOC
  rendement      = {eff:g}                           # BATTERY_ROUND_TRIP_EFFICIENCY (per richting: wortel)
  importprijs(u) = spot(u) * {vat} + {eb} + {inkoop}   # spot*BTW + energiebelasting + inkoopvergoeding
  exportprijs(u) = spot(u) * {vat} + {verkoop}         # spot*BTW + verkoopvergoeding
  Pmax           = hoogste exportprijs in de periode

BESLISSINGEN per uur u (in kWh, alle >= 0):
  import(u), export(u)
  laad(u)    in [0, vermogen]                      # uit PV of net (net mag, voor eigen verbruik)
  ontlaad(u) in [0, vermogen]
  curtail(u) in [0, pv(u)] alleen als exportprijs(u) < 0   # anders verkoop je geen PV weg
  soc(u)     in [capaciteit*min_soc_frac, capaciteit*max_soc_frac]

MINIMALISEER  som over alle uren u van:
    import(u) * importprijs(u)  +  export(u) * (Pmax - exportprijs(u))
    #            ^positieve straf                  ^positieve straf, het laagst op de
    #                                               duurste uren (Pmax - exportprijs ≈ 0 op de piek)

ONDER VOORWAARDEN, voor elk uur u (identiek aan Prijsarbitrage):
    pv(u) - curtail(u) + import(u) + ontlaad(u) = huis(u) + ev(u) + export(u) + laad(u)
    soc(u) = soc(u-1) + laad(u)*wortel(rendement) - ontlaad(u)/wortel(rendement)

# Omdat zowel import als export ALTIJD positief straffen:
#  - kost een net -> batterij -> net rondje altijd twee positieve termen -> gebeurt
#    NOOIT: arbitrage is structureel uitgesloten (geen buckets nodig);
#  - wordt onvermijdelijke import zo goedkoop mogelijk gedaan (mag goedkoop uit het
#    net laden voor EIGEN verbruik, net -> batterij -> huis);
#  - wordt onvermijdelijk overschot geëxporteerd op de DUURSTE uren (laagste straf).
# Verschil met Prijsarbitrage: die beloont export met de echte all-in exportprijs en
# handelt dus zodra het loont (incl. net inkopen om te verkopen); hier verkoop je nooit door."""

        ev_code = f"""PARAMETERS (uit config.py)
  max_vermogen = {ev_rate} kW                  # EV_MAX_CHARGE_RATE_KW
  vast_tarief  = EUR {fixed_rate}/kWh              # FIXED_RATE (alleen relevant bij vast contract)

# Een "sessie" = een aaneengesloten venster waarin de stekker erin zit
# (mag over middernacht lopen). De totale benodigde energie per sessie komt
# uit de gemeten laaddata en is gelijk in alle scenario's.

bepaal alle sessies uit het ingeplugd-signaal (ev_plugged)
voor elke sessie:
    behoefte = som van de gemeten EV-energie in die sessie

    ALS dynamisch contract:
        # prijsoptimalisatie loont -> laad in de goedkoopste uren
        sorteer de uren van de sessie op prijs (laag -> hoog)
        vul ze in die volgorde tot max_vermogen, totdat de behoefte gedekt is

    ALS vast contract:
        # geen prijsprikkel -> niet wachten, gewoon direct laden
        laad chronologisch vanaf het inpluggen op max_vermogen,
        totdat de behoefte gedekt is

# Zonder ev_plugged-data: terugval op laden in het venster 18:00-07:00
# (goedkoopste uren eerst); beide schema's zijn dan gelijk."""

        ev_section = ""
        ev_strategy_note = ""
        if has_ev_charging():
            ev_strategy_note = """
                <p>EV-laden wordt als een <strong>vast, vooraf ingepland schema</strong> meegenomen in de
                   energiebalans. De batterijstrategie stuurt alleen de thuisbatterij aan en optimaliseert
                   niet mee voor het opladen van de auto.</p>"""
            ev_section = f"""
            <div class="explainer-block" id="ev-charging">
                <h3>EV-laadplanning</h3>
                <p>Het laden van de auto staat los van de batterijstrategieën: per laadsessie
                   wordt de gemeten energiebehoefte over de uren van die sessie verdeeld.
                   Bij een <strong>dynamisch contract</strong> verschuift het laden naar de
                   goedkoopste uren; bij een <strong>vast contract</strong> wordt direct bij
                   het inpluggen geladen. De totale energie per sessie is in alle scenario's gelijk.</p>
                <p class="insight"><strong>Aannames:</strong> we gaan ervan uit dat de thuisbatterij
                   <strong>te klein is om de laadkosten van de EV merkbaar te beïnvloeden</strong>
                   — eventuele besparing op EV-laden door een grotere batterij valt buiten deze analyse.
                   Daarnaast nemen we aan dat de laadpaal <strong>goed load-balanced</strong> is
                   (eigen groep/beveiliging), zodat het batterij-algoritme geen rekening hoeft te houden
                   met gelijktijdige piekbelasting van omvormer en laadpaal.</p>
                <div class="algo-card" style="border-left:4px solid #F9A825;">
                    <details class="algo-details">
                        <summary>Toon pseudocode</summary>
                        <pre class="algo">{html.escape(ev_code)}</pre>
                    </details>
                </div>
            </div>"""

        strategies_html = f"""
            <div class="explainer-block" id="strategies">
                <h3>De drie batterijstrategieën</h3>
                <p>Alle drie gaan uit van een <strong>dynamisch contract mét thuisbatterij</strong>
                   en verschillen alleen in hoe de batterij wordt aangestuurd.
                   <strong>Overschotopslag</strong> volgt een eenvoudige uur-voor-uur vuistregel;
                   <strong>Zelfvoorziening</strong> en <strong>Prijsarbitrage</strong> lossen een
                   lineaire kostenoptimalisatie op (perfecte vooruitblik). Pseudocode en parameters
                   komen rechtstreeks uit <code>config.py</code>.</p>{ev_strategy_note}
                <p class="insight">Alle besparingen en terugverdientijden worden vergeleken met
                   <strong>"niets doen"</strong>: een dynamisch contract met {baseline_pv} en geen batterij.
                   Saldering is uitgeschakeld conform de wet (2027).</p>
                <p class="insight">{html.escape(_battery_assumptions_summary())}</p>
            <div class="algo-card" style="border-left:4px solid steelblue;">
                <h4>🔋 Overschotopslag</h4>
                <p>Slaat overdag zonne-overschot op voor gebruik later op de dag — puur op
                   energiebalans, <strong>zonder prijslogica</strong>. Maximaliseert eigen verbruik
                   van zonne-energie; <strong>hoger zelfverbruik</strong> betekent minder
                   afhankelijkheid van het net.</p>
                <details class="algo-details">
                    <summary>Toon pseudocode</summary>
                    <pre class="algo">{html.escape(battery_code)}</pre>
                </details>
            </div>
            <div class="algo-card" style="border-left:4px solid #7e57c2;">
                <h4>🔆 Zelfvoorziening</h4>
                <p>Minimaliseert net-uitwisseling via strafpunten op het net-aansluitpunt:
                   import én export tellen altijd positief. Doet <strong>onvermijdelijke import
                   zo goedkoop mogelijk</strong> (mag uit het net laden voor eigen verbruik) en
                   verkoopt <strong>onvermijdelijk overschot op de duurste uren</strong> — maar
                   importeert <strong>nooit om te kunnen verkopen</strong> (geen arbitrage).</p>
                <details class="algo-details">
                    <summary>Toon pseudocode</summary>
                    <pre class="algo">{html.escape(pvopt_code)}</pre>
                </details>
            </div>
            <div class="algo-card" style="border-left:4px solid mediumseagreen;">
                <h4>💹 Prijsarbitrage</h4>
                <p>Volledig kosten-geoptimaliseerd: kiest vrij tussen import, export, laden en
                   ontladen om de jaarrekening te minimaliseren. Mag ook <strong>goedkoop uit het
                   net laden</strong> om op prijspieken te verkopen — <strong>financieel optimaal</strong>
                   onder perfecte vooruitblik (bovengrens van wat haalbaar is).</p>
                <details class="algo-details">
                    <summary>Toon pseudocode</summary>
                    <pre class="algo">{html.escape(arbitrage_code)}</pre>
                </details>
            </div>
            </div>
        """

        return strategies_html + ev_section

    def _build_explanation_section(self, baseline_pv: str, detail: Optional[Dict] = None) -> str:
        """Bundel aannames, prijsopbouw, strategieën en algoritme onder één uitklapbare kop."""
        ev_note = " en hoe EV-laden wordt ingepland" if has_ev_charging() else ""
        return f"""
        <div class="section" id="uitleg">
            <details class="explainer-details">
                <summary class="explainer-summary">
                    <span class="explainer-title">Uitleg, aannames en configuratie</span>
                    <span class="explainer-tagline">Hoe contracten worden geprijsd, hoe de drie batterijstrategieën werken{ev_note}, 
                    en overige modelparameters (uit <code>config.py</code>).</span>
                </summary>
                <div class="explainer-body">
                    {self._build_pricing_section()}
                    {self._build_battery_strategies_section(baseline_pv)}
                    {self._build_assumptions_section(detail)}
                </div>
            </details>
        </div>
        """

    # -------------------------------------------------------------------------
    # Volledige pagina
    # -------------------------------------------------------------------------

    @staticmethod
    def _build_price_resolution_warning(detail: Optional[Dict]) -> str:
        """Waarschuwing als kwartiermodus data vóór 1 oktober 2025 bevat."""
        assumptions = (detail or {}).get('assumptions', {})
        warning = assumptions.get('pre_quarter_hour_warning')
        if not warning:
            return ""

        since = assumptions.get('quarter_hour_prices_since', '01-10-2025')
        return f"""
    <div class="price-warning">
        <strong>Let op — beperkte prijsgranulariteit in deel van de simulatieperiode</strong>
        <p>De simulatie gebruikt <strong>kwartierprijzen</strong>, maar voor de periode
           <strong>{html.escape(warning['from'])}</strong> t/m
           <strong>{html.escape(warning['until'])}</strong> zijn alleen
           <strong>uurprijzen</strong> beschikbaar (day-ahead kwartierproducten bestaan pas
           sinds leveringsdag <strong>{html.escape(since)}</strong>).
           Voor die oudere data wordt het uurprijsniveau per kwartier herhaald.</p>
    </div>"""

    @staticmethod
    def _build_report_meta(detail: Optional[Dict]) -> str:
        """Kopregel met bronnen en simulatieperiode."""
        generated = datetime.now().strftime('%Y-%m-%d %H:%M')
        spot_url = 'https://api.energy-charts.info/'
        assumptions = (detail or {}).get('assumptions', {})
        spot_label = assumptions.get('spot_price_label', 'NL day-ahead spotprijs')
        ha_source_label = assumptions.get('ha_data_source_label', 'recorder history')
        price_res_label = assumptions.get('price_resolution_label')
        period_start = assumptions.get('period_start')
        period_end = assumptions.get('period_end')
        period_hours = assumptions.get('period_hours')

        period_html = ""
        if period_start and period_end:
            hours_note = ""
            if period_hours:
                hours_note = f" ({period_hours:,.0f} uur)".replace(',', '.')
            period_html = (
                f"Periode: <strong>{html.escape(period_start)}</strong> – "
                f"<strong>{html.escape(period_end)}</strong>{hours_note}"
            )

        price_res_html = ""
        if price_res_label:
            price_res_html = f"Prijzen: <strong>{html.escape(price_res_label)}</strong>"

        parts = [
            f"Gegenereerd op {generated}",
            f"Energiedata: Home Assistant (<strong>{html.escape(ha_source_label)}</strong>)",
            f'Spotprijzen: <a href="{spot_url}" target="_blank" rel="noopener">'
            f'energy-charts.info</a> ({html.escape(spot_label)})',
            price_res_html,
            period_html,
        ]
        return ' &nbsp;|&nbsp; '.join(p for p in parts if p)

    def _build_thermal_section(self, detail: Optional[Dict]) -> str:
        """Vergelijking warmtebatterij-scenario's (blok A)."""
        if not detail or not detail.get("thermal_tiers"):
            return ""
        configs = detail.get("configs", {})
        tier_labels = {
            "conservative": "Conservatief",
            "profile": "Profiel (standaard ROI)",
            "oracle": "Oracle (plafond)",
        }
        rows = []
        base = configs.get("dynamic", {}).get("summary", {})
        base_cost = base.get("cost", 0)
        for tier in detail["thermal_tiers"]:
            cfg = configs.get(f"thermal|{tier}")
            if not cfg:
                continue
            s = cfg["summary"]
            rows.append(
                f"<tr><td>{html.escape(tier_labels.get(tier, tier))}</td>"
                f"<td style='text-align:right'>€{s.get('cost', 0):.0f}</td>"
                f"<td style='text-align:right'>€{s.get('sav_dyn', 0):.2f}</td>"
                f"<td style='text-align:right'>{s.get('self_cons', 0):.1f}%</td></tr>"
            )
        if not rows:
            return ""
        return f"""
<div class="section" id="thermal-section">
    <h2>🌡️ Warmtebatterij — scenariovergelijking</h2>
    <p>Geen extra investering: alleen slim voorconditioneren via bestaande airco's.
       Besparing t.o.v. niets doen (dynamisch contract, huidige PV): referentie €{base_cost:.0f}/jaar.</p>
    <table class="rank-table" style="width:auto">
        <thead><tr>
            <th>Scenario</th><th style="text-align:right">Jaarkosten</th>
            <th style="text-align:right">Besparing/jaar</th><th style="text-align:right">Zelfverbruik PV</th>
        </tr></thead>
        <tbody>{''.join(rows)}</tbody>
    </table>
    <p class="roi-note">Profiel gebruikt het getrainde aanwezigheidsprofiel; oracle is het theoretische plafond.
       Gecombineerde batterij+warmte rijen staan in de ROI-ranglijst (top-N hardware × profiel).</p>
</div>"""

    def _create_html_content(self, ranking_df: Optional[pd.DataFrame],
                             detail: Optional[Dict]) -> str:
        """Bouwt de volledige HTML pagina."""

        has_meas_pv = detail.get('assumptions', {}).get('has_measured_pv', True) if detail else True
        baseline_pv = "de huidige PV" if has_meas_pv else "geen bestaande PV (alleen hypothetische PV uit de CSV)"

        # Aankoopadvies: hoogste jaarlijks rendement (genormaliseerd op investering,
        # degradatie-bewust). Zo wint een dure optie niet alleen door iets meer absolute
        # winst over de levensduur.
        best_key = ""
        best_scenario = "combined"
        recommendation = ""
        if ranking_df is not None and not ranking_df.empty:
            best = ranking_df.sort_values('Annual_Return_Pct', ascending=False).iloc[0]
            best_key = best['OptionKey']
            best_scenario = best['ScenarioKey'] if best['ScenarioKey'] in ('battery', 'pvopt', 'combined') else 'combined'
            payback = f"{best['ROI_Years']:.1f} jaar" if best['ROI_Years'] < 900 else "verdient zich niet terug"
            cyc_note = " (versneld door cycling)" if (best['Cycles_Year'] > 0 and best.get('Eff_Life_Years', 99) < 14) else ""
            ret = best['Annual_Return_Pct']
            ret_str = f"{ret:.1f}%/jaar".replace('.', ',') if ret > -900 else "n.v.t."
            best_links = best['OptionLinks'] if isinstance(best.get('OptionLinks'), list) else []
            if best_links:
                option_html = " + ".join(
                    f'<a href="{html.escape(p["url"])}" target="_blank" rel="noopener">{html.escape(p["name"])}</a>'
                    if p.get('url') else html.escape(p['name'])
                    for p in best_links
                )
            else:
                option_html = html.escape(str(best['Option']))
            recommendation = f"""
                <div class="recommendation">
                    <h3>🏆 Aankoopadvies — Hoogste jaarlijks rendement</h3>
                    <p>Genormaliseerd op de investering (en rekening houdend met batterijslijtage)
                       levert deze aanschaf het hoogste jaarlijkse rendement op:</p>
                    <ul>
                        <li>Hardware: <strong>{option_html}</strong></li>
                        <li>Strategie: <strong>{best['Strategy']}</strong></li>
                    </ul>
                    <p>Rendement/jaar: <strong>{ret_str}</strong> &nbsp;|&nbsp;
                       Investering ({_VAT_BASIS_LABEL}): <strong>€{best['Investment']:.0f}</strong> &nbsp;|&nbsp;
                       Jaarlijkse besparing: <strong>€{best['Savings_vs_Dynamic']:.2f}</strong> &nbsp;|&nbsp;
                       Terugverdientijd: <strong>{payback}</strong></p>
                    <p>Cycli/jaar: <strong>{best['Cycles_Year']:.0f}</strong> &nbsp;|&nbsp;
                       Effectieve levensduur: <strong>{best.get('Eff_Life_Years', 0):.1f} jaar{cyc_note}</strong> &nbsp;|&nbsp;
                       Netto over levensduur: <strong>€{best['Lifetime_Net']:.0f}</strong></p>
                </div>"""

        ranking_section = self._build_ranking_section(ranking_df)
        thermal_section = self._build_thermal_section(detail)
        explanation_section = self._build_explanation_section(baseline_pv, detail)
        report_meta = self._build_report_meta(detail)
        price_warning = self._build_price_resolution_warning(detail)

        explorer_section = data_script = explorer_js = ""
        if detail is not None and detail.get('configs'):
            explorer_section = self._build_explorer_section(detail, best_key, best_scenario)
            data_script = f"<script>const DETAIL = {json.dumps(detail)};</script>"
            explorer_js = self._EXPLORER_JS

        css = """
        body { font-family:'Segoe UI', Tahoma, Verdana, sans-serif; line-height:1.6; color:#333;
               max-width:1200px; margin:0 auto; padding:20px; background:#f4f6f8; }
        h1, h2, h3 { color:#2c3e50; }
        .report-meta { color:#666; font-size:0.82rem; line-height:1.5; margin-top:-8px; }
        .section { background:white; border-radius:8px; padding:24px; margin-bottom:28px;
                   box-shadow:0 4px 10px rgba(0,0,0,0.06); }
        .chart-wrap { background:#fff; border:1px solid #eee; border-radius:8px; padding:12px;
                      margin:18px 0; }
        .scenario-card { flex:1; min-width:220px; background:#f8f9fa; padding:16px;
                         border-radius:8px; border-left:4px solid #ccc; }
        .scenario-card h3, .scenario-card h4 { margin-top:0; font-size:1rem; }
        .algo-card h3, .algo-card h4 { margin-top:0; font-size:1rem; }
        .explainer-details { margin:0; }
        .explainer-summary { cursor:pointer; list-style:none; display:block; padding:4px 0 8px; }
        .explainer-summary::-webkit-details-marker { display:none; }
        .explainer-title { display:block; font-size:1.5rem; font-weight:700; color:#2c3e50;
                            margin-bottom:6px; }
        .explainer-title::before { content:'▸ '; font-size:0.85em; color:#5b8fb0; }
        .explainer-details[open] .explainer-title::before { content:'▾ '; }
        .explainer-tagline { display:block; font-size:0.95rem; font-weight:400; color:#5a6a7a;
                             line-height:1.5; max-width:900px; }
        .explainer-body { padding-top:8px; border-top:1px solid #e8edf2; margin-top:8px; }
        .explainer-block { margin-bottom:32px; }
        .explainer-block:last-child { margin-bottom:0; }
        .explainer-block > h3 { margin-top:0; color:#2c3e50; }
        .recommendation { background:#e8f5e9; padding:20px; border-left:5px solid #4caf50;
                          margin:20px 0; border-radius:4px; }
        .price-warning { background:#fff8e1; padding:14px 18px; border-left:5px solid #ff9800;
                         margin:16px 0; border-radius:4px; font-size:0.92rem; }
        .price-warning p { margin:8px 0 0; }
        .insight { background:#e3f2fd; padding:14px 18px; border-radius:4px;
                   border-left:4px solid #2196f3; margin:12px 0; }
        .controls { display:flex; gap:20px; flex-wrap:wrap; align-items:flex-end;
                    position:sticky; top:0; z-index:50; background:#fff;
                    margin:0 -24px 18px; padding:14px 24px;
                    border-bottom:1px solid #e3eaf2; box-shadow:0 4px 8px rgba(0,0,0,0.05); }
        .controls select { padding:8px 12px; border-radius:6px; border:1px solid #bbb;
                           font-size:0.95rem; background:#fff; min-width:220px; }
        .controls select:disabled { background:#eee; color:#999; }
        .controls label { font-weight:600; color:#2c3e50; }
        #weekSel { padding:5px 10px; border-radius:6px; border:1px solid #bbb; font-size:0.9rem;
                   background:#fff; min-width:170px; }
        .week-nav { padding:5px 11px; border-radius:6px; border:1px solid #bbb; background:#fff;
                    cursor:pointer; font-size:0.9rem; line-height:1; }
        .week-nav:hover { background:#eef4fb; }
        .kpi-grid { display:grid; grid-template-columns:repeat(auto-fit, minmax(150px, 1fr));
                    gap:12px; margin:16px 0; }
        .kpi { background:linear-gradient(135deg,#f7fbff,#eef4fb); border:1px solid #e3eaf2;
               border-radius:8px; padding:14px 16px; text-align:center; }
        .kpi-val { font-size:1.35rem; font-weight:700; color:#1a3b5d; }
        .kpi-lbl { font-size:0.8rem; color:#6b7886; margin-top:4px; }
        .roi-break { background:#f7fbf8; border:1px solid #d7e9dd; border-radius:8px;
                     padding:16px 20px; margin:16px 0; }
        .roi-break h3 { margin:0 0 10px; }
        .roi-table { width:100%; border-collapse:collapse; }
        .roi-table td { padding:6px 10px; border-bottom:1px solid #eef2ee; }
        .roi-table tr.grp td { background:#eef5f0; font-weight:600; color:#2c3e50; }
        .roi-table tr.sub td { border-bottom:1px solid #cde0d4; }
        .roi-table tr.sep td { border-top:2px solid #bcd6c5; font-weight:600; }
        .roi-note { font-size:0.82rem; color:#6b7886; margin:6px 0; }
        #ranking-section { width:fit-content; max-width:96vw; overflow:hidden;
                           box-sizing:border-box;
                           position:relative; left:50%; transform:translateX(-50%); }
        .rank-body { display:grid; grid-template-columns:minmax(0, max-content);
                     width:max-content; max-width:100%; }
        #ranking-section .rank-intro,
        #ranking-section .roi-note { grid-column:1; width:0; min-width:100%;
                                     box-sizing:border-box; overflow-wrap:break-word; }
        .rank-scroll { grid-column:1; min-width:0; max-width:100%;
                       overflow-x:auto; -webkit-overflow-scrolling:touch; }
        .rank-table { border-collapse:collapse; font-size:0.9rem; }
        .rank-table th { padding:8px 10px; background:#2c3e50; color:#fff; position:sticky; top:0;
                         white-space:nowrap; user-select:none; vertical-align:bottom; }
        .rank-table th.rank-th-has-sub { white-space:normal !important; line-height:1; padding-bottom:6px; }
        .rank-table .rank-th-main { display:block; font-weight:600; line-height:1.1; }
        .rank-table .rank-th-sub { display:block; font-size:0.68rem; font-weight:300; font-style:italic;
            opacity:0.78; line-height:1.1; margin:0; padding:0; }
        .rank-table th:hover { background:#3a5067; }
        .rank-table td { padding:6px 10px; border-bottom:1px solid #eef2ee; white-space:nowrap; }
        .rank-table tbody tr.rank-row { cursor:pointer; }
        .rank-table tbody tr:nth-child(even) { background:#f7faf8; }
        .rank-table tbody tr:hover { background:#eef5fb; }
        .rank-table tr.rank-best { background:#fff6da !important; font-weight:600; }
        .rank-table tr.rank-best td:first-child::before { content:'🏆 '; }
        .strat-dot { display:inline-block; width:9px; height:9px; border-radius:50%;
                     margin-right:6px; vertical-align:middle; }
        .algo-card { background:#f8f9fa; padding:16px 18px; border-radius:8px;
                     border-left:4px solid #ccc; margin:16px 0; }
        .algo-card h3 { margin-top:0; }
        .algo-details { margin-top:8px; }
        .algo-details > summary { cursor:pointer; font-weight:600; color:#2c3e50;
                     padding:8px 12px; background:#eef2f5; border-radius:6px;
                     list-style:none; display:inline-block; user-select:none; }
        .algo-details > summary::before { content:'\\25B8  '; }
        .algo-details[open] > summary::before { content:'\\25BE  '; }
        .algo-details > summary::-webkit-details-marker { display:none; }
        pre.algo { background:#1e272e; color:#e7eef3; padding:16px 18px; border-radius:6px;
                   overflow-x:auto; font-family:'Consolas','SF Mono',Menlo,monospace;
                   font-size:0.82rem; line-height:1.5; white-space:pre; }
        pre.price-formula { background:#f4f6f8; color:#2c3e50; padding:12px 14px;
                            border-radius:6px; border:1px solid #dde3ea; margin:10px 0 0;
                            overflow-x:auto; font-family:'Consolas','SF Mono',Menlo,monospace;
                            font-size:0.82rem; line-height:1.5; white-space:pre; }
        .assumptions-stack { display:flex; flex-direction:column; gap:16px; margin-top:12px; }
        .assumptions-stack .scenario-card { width:100%; box-sizing:border-box; }
        """

        return f"""<!DOCTYPE html>
<html lang="nl">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Thuisbatterij Simulatie Rapport</title>
    <style>{css}</style>
    <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.3/dist/chart.umd.min.js"></script>
    <script>if (window.Chart) {{ Chart.defaults.animation = false; Chart.defaults.animations = false; }}</script>
</head>
<body>
    <h1>Thuisbatterij Simulatie &amp; Investeringsadvies</h1>
    <p class="report-meta">{report_meta}</p>

    {price_warning}

    {recommendation}
    {ranking_section}
    {thermal_section}
    {explanation_section}
    {explorer_section}

    {data_script}
    {explorer_js}
</body>
</html>
"""
