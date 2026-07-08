# Architecture & Developer Notes

This document explains how the simulator works internally, the assumptions baked
into the financial model, the known limitations, and the roadmap. Read this
before making non-trivial changes.

---

## 1. End-to-end data flow

```
Home Assistant  ─┐
(history API     │   data/ha_statistics.py (WebSocket, LTS)
 or LTS)         ├─► data/loader.py ─► data/processor.py ─► simulation/simulator.py ─► analysis/*  ─► simulatie_rapport_<timestamp>.html
energy-charts.info ┘   (fetch+cache)     (clean + oracles)     (battery + €)            (charts+HTML)
```

1. **`main.py`** parses CLI args, updates a few globals, and calls
   `EnergySimulator`.
2. **`data/loader.py`** (`DataLoader`)
   - **History mode** (`HA_DATA_SOURCE = "history"`, default): pulls per-sensor
     history from the HA REST API in 10-day chunks, diffs cumulative daily
     counters, and resamples to 15-minute buckets. Supports `TIME_RESOLUTION_MINUTES`
     of 15 or 60 (hourly aggregates 15-min data). Validates that recorder
     coverage matches the requested window; exits with advice to switch to
     statistics if history is truncated.
   - **Statistics mode** (`HA_DATA_SOURCE = "statistics"`): pulls hourly `change`
     values via WebSocket (`data/ha_statistics.py` →
     `recorder/statistics_during_period`). Requires `TIME_RESOLUTION_MINUTES = 60`.
     EV plug-status is unavailable — processor falls back to 18:00–07:00.
   - **All energy sensors must be cumulative daily counters** (kWh/Wh that reset
     at midnight) — incl. PV. Set `*_ENERGY_FACTOR` per sensor
     (`kWh = delta × FACTOR / 1000`: 1000 for kWh counters, 1 for Wh). Do *not*
     use an instantaneous power sensor (W); diffing it yields garbage.
   - Pulls NL day-ahead spot prices from `api.energy-charts.info` (€/kWh).
   - **Incremental caching** (`_load_incremental`): coverage is derived from the
     date range encoded in each cache filename (`<type>_<start>_<end>.pkl`,
     hour-precision `%Y%m%d%H`; legacy `%Y%m%d` files are still read). On each run
     it consults *all* cache files, fetches only the periods not yet covered, and
     writes each fetched gap as its own pickle. Fetches stop ~1h before now (recent
     data may still be trickling in), so a daily run only tops up the last ~1 day
     instead of refetching a year. The final frame is assembled from all
     overlapping caches (newest wins on overlap) and sliced to the window.
3. **`data/processor.py`** (`DataProcessor`)
   - Derives **gross** `house_consumption` from the energy balance
     `pv_production + grid_import − grid_export − ev_charging`, clipped at 0 (so it
     includes load met directly behind the meter by PV). This keeps house load
     independent of PV size, which is what makes the PV-expansion simulation valid.
     Also computes PV self-consumption/export and time features.
   - **EV scheduling** (`process_ev_charging`): per plug-in session (a contiguous
     `ev_plugged` window, from the HA plug-status sensor) it takes the session's
     *total* metered EV energy and produces two schedules at up to
     `EV_MAX_CHARGE_RATE_KW`: `flexible_ev_charging` (energy moved to the cheapest
     hours in the window, used by all dynamic-priced scenarios) and
     `immediate_ev_charging` (greedy from plug-in, used by the `fixed` scenario
     where there's no price incentive to wait). Both carry identical per-session
     energy. If plug data is missing it falls back to an 18:00–07:00 window and the
     two schedules are equal. `run_simulation` picks the column by scenario. Plug
     status is fetched via `DataLoader.fetch_ha_state_series` (categorical states,
     hourly forward-filled) and mapped to 0/1 by `plug_state_to_bool` using
     `EV_PLUGGED_STATUS_VALUES` from config.
   - **Price "oracles"** (`add_rolling_forecasts`): forward-looking rolling price
     thresholds over the next `FORECAST_HORIZON_HOURS` (`fwd_cheap`,
     `fwd_discharge`, `fwd_expensive`, computed at the configurable
     `ARBITRAGE_*_QUANTILE` percentiles) and expected excess solar over the next
     `SOLAR_ORACLE_HORIZON_HOURS` (`fwd_excess_solar_8h`). These use
     `FixedForwardWindowIndexer`, i.e. **perfect foresight** of the window.
4. **`simulation/simulator.py`** (`EnergySimulator`) runs the battery loop and
   computes costs (details below).
5. **`hardware.py`** parses `battery_options.csv` (`HARDWARE_CSV` in config) into
   concrete purchase combinations via `build_hardware_options(...)`: every battery
   package alone, every battery package + the PV package, and the PV package on its
   own. Each option carries summed storage/power/PV-extra, a `pv_factor`
   (`(PV_CURRENT_WP + extra) / PV_CURRENT_WP`), and an investment incl. VAT.
6. **`simulation/simulator.py`** exposes `build_detail_dataset(prepared_data, options)`,
   which runs the applicable strategies per option (battery options →
   `battery` + `pvopt` + `combined`; PV-only → `dynamic`, with PV scaled by
   `pv_factor`) and
   reduces each result to compact, JSON-serializable chart data
   (monthly/hourly/seasonal aggregates + KPI summary) via `_chartify`, plus a shared
   full-year `year` block (per-hour labels, week chunks, and the config-independent
   input series: house, price, PV-by-factor, EV, plugged) for the week-by-week
   sanity-check viewer; each config only carries its own full-year SoC/import/export.
   `detail_to_ranking_df(...)` derives the ROI ranking table from that same dataset.
   Savings/ROI are measured against the global "do nothing" baseline (dynamic
   contract, current PV, no battery).
7. **`analysis/html_reporter.py`** embeds that dataset as JSON and builds the
   self-contained interactive `index.html` (Chart.js, client-side). There are no
   server-rendered images. `analysis/reporter.py` writes a single timestamped HTML file.

### Interactive report

The report is driven entirely client-side. A **single flat `hardware` dropdown**
(built from `DETAIL.options`) plus a `strategy` dropdown pick a key into the
embedded `DETAIL.configs` object: `"dynamic"` (the do-nothing baseline),
`"{battery|pvopt|combined}|{option_key}"` for battery options, or `"dynamic|{option_key}"`
for PV-only options. When the selected option has no battery, the strategy dropdown
is disabled. The **ROI ranking table** is built from the embedded ranking rows and
is sortable by clicking any column (investment, savings, payback, cycles/year,
effective lifetime, self-consumption, net lifetime result). Adding a new
chart means: (a) emit its aggregate in `_chartify`, and (b) add a Chart.js
`update*` function in `_EXPLORER_JS`. Data volume scales with the number of CSV
options (battery options × 3 strategies + PV-only + 2 baselines).

---

## 2. Simulation engine (`simulation/simulator.py`)

`run_simulation(prepared_data, scenario, capacity, charge_rate, discharge_rate)`
dispatches the battery. There are three distinct control strategies, matching their
objectives:

**Self-consumption (`battery`) — heuristic, vectorized-input / scalar-loop.** Goal:
cover own consumption (house + EV) as cheaply as possible, no strategic trading.
Per hour with `net_demand = house + ev − pv`:
- soak up PV surplus into the battery (up to inverter power and remaining room);
- discharge to cover any shortfall (always, regardless of price);
- never grid-charges and never sells to the grid.

**Smart self-consumption (`pvopt`) — same LP as arbitrage, penalties at the grid
point.** Goal: minimize grid interaction, but when import/export is unavoidable, do
it at the best price — *without* ever importing in order to re-export. It reuses
`_optimize_arbitrage(..., mode='selfopt')`, which keeps every constraint identical
but swaps the objective to `Σ import·allin_import + Σ export·(Pmax − allin_export)`,
where `allin_export` is the all-in feed-in price (`spot·VAT + feedin fee`) and `Pmax`
is its highest value over the horizon. Both terms are **always ≥ 0** (export penalty
≈ 0 exactly at the price peak). The trick: because import *and*
export both cost penalty, a grid→battery→grid round trip always adds two positive
terms, so it never happens — **arbitrage is structurally excluded without needing
origin tracking / buckets**. What the LP still does: charge cheaply from the grid to
cover *its own* later load (`grid→battery→house`, so unavoidable import lands on the
cheapest hours), hold/shift unavoidable surplus to export on the *dearest* hours, and
cover expensive evening imports from the battery. Curtailment is allowed only when
`allin_export < 0` (otherwise the export penalty would tempt it to throw away sellable
PV). Algebraically the objective equals `(real cost) + Pmax·(total export)`, i.e. a
flat export tax; because the import/export asymmetry (~€0.11) already makes
self-consumption the real-money optimum over export, that tax only reinforces the
right choice and never destroys real value. In practice it lands between the
heuristic and full arbitrage (e.g. ~€297 vs €176 / €309 savings on the 5 kWh option)
at the highest self-consumption rate (~99%), grid-charging for cheap own-use while
keeping battery→grid ≈ 0.

**Price arbitrage (`combined`) — linear-program optimum (`_optimize_arbitrage`).**
Goal: minimize the total energy bill, freely using import *and* export. With
perfect foresight this is the honest "best case", so it is solved exactly as an LP
(`scipy.optimize.linprog`, HiGHS) over the whole horizon rather than with
hand-tuned rules. Per hour decision variables (kWh): grid import, grid export,
charge, discharge, PV curtailment, and SoC. Objective: minimize
`Σ import·allin_import − export·allin_export + charge·wear`, where `wear` is a per-kWh
degradation cost (`battery_investment / (2·BATTERY_CYCLE_LIFE·capacity)`, battery/
inverter price only, excluding standalone PV). The wear term is *only* an
optimization incentive — it makes the LP skip marginal trades that aren't worth the
cycling — and is **not** added to the reported bill (degradation is already
accounted for separately via the effective lifetime). Constraints: an energy balance
(`pv − curtail + import + discharge = load + export + charge`) and SoC dynamics
with round-trip efficiency (`soc_t = soc_{t-1} + charge·√eff − discharge/√eff`),
plus power/capacity bounds. The asymmetric prices (import always dearer than
export) make the optimizer prefer displacing imports, but it *will* sell on price
peaks when forecast solar refills the battery — exactly the case the old heuristic
missed. Grid import/export are capped at a large finite value to stay bounded under
negative prices; curtailment lets it drop PV when the all-in export price is negative.

Efficiency: round-trip `BATTERY_ROUND_TRIP_EFFICIENCY` is split as `sqrt(eff)` per
direction. SoC is tracked in kWh within `[capacity × BATTERY_MIN_SOC, capacity × BATTERY_MAX_SOC]`
(fractions 0–1 of nameplate capacity); cycle count accumulates `0.5 × charge/capacity`
in every strategy (so cycles/year — and thus the degradation lifetime — are
comparable). The `fixed`/`dynamic` baselines use the heuristic loop with no battery.

`build_detail_dataset` repeats this for every hardware option from the CSV (using
its storage as capacity and inverter power as the charge/discharge rate), computing
ROI as `investment / savings_vs_dynamic`, where `investment` is the option's CSV
price on the basis chosen by `INVESTMENT_VAT_RECLAIMABLE` (`True` → `Prijs ex BTW`,
VAT reclaimable; `False` → `Prijs incl BTW`, VAT a real cost) and `savings_vs_dynamic`
is measured against the do-nothing baseline. Solar panels carry 0% VAT, so their
incl/ex prices are equal; the toggle only moves the battery/inverter cost. PV-only
options skip the battery loop (run as `dynamic`) but still scale PV by their
`pv_factor`.

**Degradation (calendar + cycle).** `_chartify` annualizes the cycle count and
models both wear mechanisms as competing draws on the same capacity budget (100% →
`BATTERY_EOL_CAPACITY`, default 80%):

- calendar fade per year = `budget / BATTERY_LIFETIME_YEARS`
- cycle fade per year = `budget × cycles_per_year / BATTERY_CYCLE_LIFE`
- effective lifetime = time to reach EOL = `1 / (1/BATTERY_LIFETIME_YEARS + cycles_per_year/BATTERY_CYCLE_LIFE)`

Capacity is assumed to fade linearly, so usable capacity (and thus annual savings)
averages `(1 + EOL)/2` over the life. Depreciation uses the effective lifetime and
`lifetime_net = savings × eff_life × avg_capacity − investment` captures the
full-life balance. The headline metric and **purchase recommendation** is the option
× strategy with the highest **annual return**
`annual_return_pct = lifetime_net / eff_life / investment × 100` — i.e. the net
lifetime result annualized and normalized on invested capital, so a more expensive
option can't win on a sliver of extra absolute profit. `lifetime_net` remains as a
separate sortable column. Because both wear mechanisms add up, heavy-cycling arbitrage
shortens the effective life (e.g. ~11 yr vs ~13 yr for self-consumption) and is
penalized automatically; lowering `BATTERY_CYCLE_LIFE` (cheaper cells) makes that
effect stronger.

### Financial model (`_calculate_financials`)

All dynamic tariffs come from the central price build-up in `config.py`
(`dynamic_import_price` / `dynamic_export_price`), so changing a fee updates the
financials, both LP objectives and the report pseudocode at once.

- **Fixed:** `import × FIXED_RATE − export × FIXED_FEED_IN_TARIFF`.
- **Dynamic import:** `spot × VAT_RATE + ENERGY_TAX_INCL_VAT + PURCHASE_FEE_INCL_VAT`
  (energiebelasting + inkoopvergoeding are fixed €/kWh amounts already incl. VAT).
- **Dynamic export:** `spot × VAT_RATE + FEEDIN_FEE_INCL_VAT`
  (verkoopvergoeding incl. VAT; no energy tax credited back, saldering off).

`spot` is the bare exchange price (excl. VAT). When the purchase and feed-in fees
are equal they cancel in the import−export difference, leaving the energy tax as the
asymmetry between buying and selling. That asymmetry is *the* reason PV
self-consumption is worth ~€0.11/kWh more than exporting, and it is exactly what the
arbitrage LP weighs when deciding between holding charge (to displace a future
import) and selling on a price peak.

---

## 3. Key assumptions & caveats

These matter when interpreting results — treat outputs as an **optimistic upper
bound**, not a guarantee.

- **Perfect foresight.** Self-consumption uses forward-looking rolling quantiles;
  the smart-self-consumption and arbitrage LPs optimize against the *actual* future
  prices/solar of the whole horizon. A real controller only has *forecasts*, so the
  real-world LP savings will be meaningfully lower — treat the LP figures (and
  especially arbitrage) as a ceiling.
- **Past year ≈ next year.** Prices, consumption, and EV usage are assumed to
  repeat. No price-trend or behavior modeling.
- **Hourly resolution.** Sub-hour battery dynamics, ramp limits, and price
  granularity finer than 1h are not modeled.
- **EV is a fixed (pre-scheduled) load** inside the simulator; it is not
  co-optimized with the battery in the main engine.
- **Degradation is modeled as linear capacity fade** from both calendar and cycle
  aging (additive), down to `BATTERY_EOL_CAPACITY`. Annual savings are scaled by the
  average remaining capacity over the life. This is still a simplification: real
  fade is mildly non-linear, temperature/SoC effects and the hourly impact of a
  smaller battery are not simulated, and the model ignores interest/discounting.

---

## 4. Removed legacy code & remaining helpers

Cleaned up (recoverable via git history if needed):

- **`models/` package (removed)** — an earlier object-oriented strategy design
  (`BatteryModel`, `SelfConsumptionStrategy`, `PriceArbitrageStrategy`,
  `CombinedStrategy`, EV strategies). It was never wired into a run; the live
  engine reimplements the logic inline in `simulator.py` for speed, and the two
  had diverged. When building the deployable controller (roadmap §1–3), grow it
  from the engine rather than resurrecting this stale copy.
- **`analysis/reporter.py` (slimmed)** — reduced to `generate_report` (delegates
  to the HTML reporter). The old matplotlib chart suite was superseded by
  `html_reporter.py` and removed.

Standalone helper that remains (not part of the main pipeline, kept on purpose):

- **`consumption.py`** — dump an hourly consumption profile to CSV.

---

## 5. Roadmap (toward a deployable algorithm)

The end goal is not just analysis but **shippable control logic**:

1. **Forecast-driven control.** Replace perfect-foresight oracles with realistic
   forecasts (price forecast + PV/solar forecast + load forecast) and measure the
   savings gap vs. the oracle to bound the "cost of imperfect information".
2. **Co-optimize EV + battery.** Move EV from a pre-scheduled fixed load into the
   decision loop so battery and car compete/cooperate for cheap energy.
3. **Extract a reusable control layer.** Factor the per-hour decision logic out
   of `simulator.py` into a single strategy module that both the backtest engine
   and a live Home Assistant automation can call — one source of truth for
   control logic. (The old `models/` package was a first attempt at this; it was
   removed because it had diverged from the engine.)
4. **Validation harness.** Backtest the controller on held-out weeks and report
   realized vs. theoretical savings.
5. **Degradation & warranty-cycle accounting** in the ROI math.

---

## 6. Tips for working in this codebase

- Code comments and report text are in **Dutch**; identifiers are mixed
  Dutch/English. Docs (`README.md`, this file) are in English.
- The cache makes iteration fast. To force a refresh, delete the relevant pickle
  in `data/cache/` or set `CACHE_ENABLED = False` in `config.py`.
- `simulatie_rapport_*.html`, `test_*/`, caches, and `authconfig.py` are gitignored — keep
  generated artifacts out of commits.
