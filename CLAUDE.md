# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A decision-support tool for a Dutch household: it replays a year of real Home
Assistant energy data plus NL day-ahead spot prices to compare (1) fixed vs.
dynamic energy contracts, (2) battery/inverter/PV hardware options (from
`battery_options.csv`), and (3) battery control strategies. Output is a
self-contained interactive HTML report (Chart.js, client-side, no server).

This repo is also an experiment in building a complete tool entirely with an
LLM coding agent — there is no hand-written code. Comments, report UI text,
and many identifiers are in **Dutch**; docs (README, this file,
`docs/ARCHITECTURE.md`) are in English.

Read **`docs/ARCHITECTURE.md`** before making non-trivial changes to the
simulation engine — it documents the LP objectives, financial model,
degradation math, and known limitations/assumptions in detail. Don't
duplicate that content here; this file is oriented at getting productive
quickly.

## Setup & commands

```bash
python3 -m venv venv
venv/bin/pip install -r requirements.txt
cp authconfig.example.py authconfig.py   # HA_URL + HA_TOKEN, gitignored
cp config.example.py config.py           # sensors, tariffs, settings, gitignored
```

Run the full simulation and open the report:

```bash
python main.py                                   # default 365 days
python main.py --days 365 --output out.html --no-open
python main.py --cache-only                       # no HA/network fetch, use data/cache/ only
```

Thermal battery module (optional, see `thermal/SETUP.md`):

```bash
python main.py --thermal-calibrate --force-recalibrate --days 365   # fit drift model (instant; slow part is the HA fetch)
python main.py --thermal-validate --thermal-output validatie.html   # HTML validation report (h=6 RMSE vs persistence per room)
python main.py --thermal                                            # include thermal scenarios in main report (not yet wired up, see thermal/ROADMAP.md)
```

There is **no test suite, linter, or formatter configured** in this repo
(no pytest/tox/pyproject/Makefile). `--thermal-validate` is the closest
thing to a correctness check for the thermal model; there is no equivalent
automated check for the core battery simulation — validate changes there by
running `main.py` and inspecting the report/ranking table output.

Local, gitignored, never commit: `authconfig.py`, `config.py`,
`thermal/rooms.py`, `data/cache/`, `simulatie_rapport_*.html`,
`thermal_*.html`, any `*.csv` except `battery_options.csv`.

`config.py` values are consumed everywhere via `settings.py` (which imports
`config`, applies `config_validate.apply_validated_settings` — clamping and
cross-field validation — and re-exports helpers). **Import `settings`, never
`config`, from application code.**

## Architecture

### Core pipeline (main.py → …)

```
Home Assistant (history API or long-term statistics) ─┐
                                                        ├─► data/loader.py ─► data/processor.py ─► simulation/simulator.py ─► analysis/* ─► simulatie_rapport_<timestamp>.html
energy-charts.info (NL day-ahead spot prices) ─────────┘
```

- **`data/loader.py`** (`DataLoader`) — fetches + incrementally caches HA
  sensor history (REST, 10-day chunks) or long-term statistics (WebSocket,
  hourly only), plus spot prices. Cache files are named
  `<type>_<start>_<end>.pkl` (hour precision); each run fetches only the gap
  not yet covered and stops ~1h before now.
- **`data/processor.py`** (`DataProcessor`) — derives gross
  `house_consumption` from the energy balance (`pv + import − export − ev`,
  clipped at 0), schedules EV charging (`flexible` vs `immediate`), and adds
  forward-looking price/solar "oracles" (perfect-foresight rolling
  quantiles/thresholds — used only by the heuristic strategy, not the LPs).
- **`hardware.py`** — parses `battery_options.csv` into every sensible
  battery × PV combination (`build_hardware_options`).
- **`simulation/simulator.py`** (`EnergySimulator`) — the engine. Three
  battery control strategies (`battery` = heuristic self-consumption,
  `pvopt` = LP self-consumption via grid-point penalties, `combined` = LP
  price arbitrage via `scipy.optimize.linprog`/HiGHS), degradation model,
  and `build_detail_dataset(...)` which runs every strategy × hardware
  option and reduces each to compact JSON-serializable chart data.
- **`analysis/html_reporter.py`** — embeds the detail dataset as JSON and
  renders the single self-contained interactive HTML report;
  `analysis/reporter.py` is a thin wrapper that writes the file.

When adding a new chart to the report: emit its aggregate from `_chartify`
in `simulation/simulator.py`, then add a Chart.js `update*` function in
`_EXPLORER_JS` in `analysis/html_reporter.py`.

### Thermal battery module (`thermal/`, optional)

A per-room **drift model** (not physical 1R1C — a data-driven linear fit;
an earlier 1R1C/2R2C attempt is archived on the `thermal-1r1c-2r2c-archive`
branch, see `thermal/DEAD_ENDS.md`), calibrated against HA climate data,
intended to model thermal pre-conditioning (running AC ahead of price
spikes) as an additional "battery". Gated by `ENABLE_THERMAL_BATTERY` /
`--thermal`; requires a per-house `thermal/rooms.py` (gitignored, copy from
`thermal/rooms.example.py`) and a calibrated artifact in
`data/cache/thermal_model.pkl`. **The `--thermal` report-integration path is
not yet wired up** (calls a function that doesn't exist) — `--thermal-calibrate`
and `--thermal-validate` are the two working entry points today; see
`thermal/ROADMAP.md` for the plan to close that gap.

- **`thermal/rooms_registry.py`** — loads room/outdoor-unit config from
  `thermal/rooms.py` (or `settings.THERMAL_ROOMS`).
- **`thermal/loader.py`** — fetches HA history with **one cache file per
  fetched field** (`data/cache/thermal_ent_*.pkl`), not one file per whole
  config — adding a tracked entity only fetches that entity, not a full
  refetch. `fetch_ha_numeric_series` reconstructs held-value signals
  (HA's recorder is log-on-change) at fine resolution *before* averaging to
  the target resolution — averaging sparse samples directly first, then
  patching gaps, fabricates readings during genuinely idle stretches (see
  `thermal/DEAD_ENDS.md`).
- **`thermal/model.py`** — the drift model: `dT/dt = q0 + a·(T_out−T_room)
  + b·PV` (`q0` = internal heat gain, not assumed zero), plus a
  `cooling_rate`/`heating_rate` term, fit either as a flat rate or
  power-proportional (°C/h per kW allocated, from `thermal/power_alloc.py`)
  — whichever gives lower RMSE. `a`/`b` are fit on aggregated (6–24h)
  windows, not raw hourly samples — natural drift is smaller than hourly
  noise for a well-insulated room (`fit_drift_model`).
- **`thermal/power_alloc.py`** — splits an outdoor unit's measured total
  power across simultaneously-active rooms on that system, weighted by
  `nominal_kw`. "Active" comes from a three-tier cascade —
  `operating` (most precise, only from 2026-04-16) > `iu_fan` (full dataset
  coverage, gate only, not a weight) > schema (always available, coarsest)
  — each tier falls back to the next when it has no data for that hour.
- **`thermal/calibrate.py`** — multi-room calibration entry point
  (`calibrate_all`), hashed via `thermal/artifacts.py` (`config_hash` over
  HA entity mapping) so a config change forces recalibration of the model
  (not a refetch — that's per-field now, see `loader.py` above).
- **`thermal/controller.py`** — just `ha_replay_mode` (schema-based
  cool/heat/off classification from HA, validated against raw power).
- **`thermal/pipeline.py`** — orchestrates calibrate/validate and generates
  the standalone thermal validation HTML report (`run_calibrate`,
  `run_validate`, invoked from `main.py`'s `--thermal-*` flags).

`thermal/SETUP.md` is the authoritative walkthrough for onboarding a new
house (room/entity mapping, calibration, acceptance criteria — h=6 RMSE ≤
1.5°C etc.) and lists investigated-but-not-built future improvements.
`thermal/ROADMAP.md` is the plan from here to a deployed controller.
`thermal/DEAD_ENDS.md` is worth reading before re-investigating something
that looks like a bug — several things that looked like sensor or data
problems turned out to be resampling/diagnosis mistakes, documented there
so they don't get re-litigated from scratch.

### Financial model

All dynamic tariffs flow through one place — `dynamic_import_price()` /
`dynamic_export_price()` in `pricing.py` (config: `VAT_RATE`,
`ENERGY_TAX_INCL_VAT`, `PURCHASE_FEE_INCL_VAT`, `FEEDIN_FEE_INCL_VAT`) — so
changing a fee updates the simulator, both LP objectives, and the report
pseudocode simultaneously. See `docs/ARCHITECTURE.md` §2 for the exact LP
objectives, degradation math, and why `pvopt` structurally excludes
grid-to-grid arbitrage without needing origin tracking.

### Data source modes

`HA_DATA_SOURCE` is `"history"` (REST, supports 15 or 60 min resolution) or
`"statistics"` (WebSocket long-term statistics, 60 min only, permanent
retention but no EV plug-status — falls back to an 18:00–07:00 schedule).
All energy sensors must be **cumulative daily counters** (kWh/Wh reset at
midnight), never instantaneous power — diffing power sensors yields
garbage. `*_ENERGY_FACTOR` in `config.py` converts raw units to kWh.
