# Battery & Energy Contract Simulator

A decision-support tool that replays a full year of real
[Home Assistant](https://www.home-assistant.io/) energy data to answer three
questions for a Dutch household:

1. **Fixed vs. dynamic contract** — what would you have paid under each tariff?
2. **Which hardware to buy** — put candidate battery/inverter packages and PV
   expansions in [`battery_options.csv`](battery_options.csv); the tool ranks every
   sensible combination.
3. **Which battery strategy** — three control algorithms (from simple
   self-consumption to full price arbitrage) are compared side by side.

The simulator takes historical meter data plus day-ahead spot prices, and
recomputes what the bill *would have been* under different contracts, hardware,
and algorithms — assuming the past year is representative of next year. The
primary deliverable is an **interactive HTML report** you open in a browser.

> **About this project.** This repository is also an experiment in building a
> complete, usable tool **entirely with an LLM coding agent** (Cursor). No code was
> written by hand; everything you see was generated, iterated, and refactored through
> agent prompts. Treat it as a working prototype — useful, but not battle-tested
> production software. See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for design
> details, assumptions, and known limitations.

---

## Home Assistant data

The simulator needs **cumulative daily energy counters** from Home Assistant
(kWh/Wh, reset at midnight). Look up entity IDs in Home Assistant under
*Developer tools → States*, or in your energy dashboard integration settings.

Per sensor, set `*_ENERGY_FACTOR` in `config.py` so hourly deltas become kWh:
`kWh = uur_delta × FACTOR / 1000` — use **1000** for kWh counters, **1** for Wh.

### Required

| Setting | Purpose |
|---------|---------|
| `GRID_IMPORT_SENSOR` | Grid import today |
| `GRID_EXPORT_SENSOR` | Grid export today |

### Optional (enable extra analysis)

| Setting | Purpose | If omitted |
|---------|---------|------------|
| `PV_PRODUCTION_SENSOR` + `PV_CURRENT_WP` | Measured PV production and installed peak (Wp) | No existing PV in the simulation; only hypothetical PV additions from the hardware CSV are modelled (synthetic profile). |
| `EV_CHARGING_SENSOR` | EV energy charged today | EV is excluded from simulation and report charts. |
| `EV_PLUG_STATUS_SENSOR` | Plug-in/out status | Fallback schedule 18:00–07:00 (only when `EV_CHARGING_SENSOR` is set). |
| `EV_PLUGGED_STATUS_VALUES` | HA state strings that mean plugged in | Case-insensitive list; check states in Developer tools. |
| `*_ENERGY_FACTOR` | Unit conversion to kWh (`× FACTOR / 1000`) | `1000` for kWh counters, `1` for Wh counters. |

Set optional sensors to `None` or `""` in [`config.py`](config.py) to skip them.

### Data source: recorder history vs. long-term statistics

By default the simulator reads **recorder history** via the REST API (`HA_DATA_SOURCE = "history"`).
This supports both 15-minute and hourly simulation (`TIME_RESOLUTION_MINUTES = 15` or `60`).

If your Home Assistant recorder keeps only short history (e.g. 10 days), use **long-term statistics** instead:

```python
HA_DATA_SOURCE = "statistics"
TIME_RESOLUTION_MINUTES = 60   # required with statistics
```

| Setting | `history` (default) | `statistics` |
|---------|---------------------|----------------|
| API | REST `/api/history/period` | WebSocket `recorder/statistics_during_period` |
| Retention | Recorder purge period | Permanent (years) |
| Simulation resolution | 15 or 60 min | **60 min only** |
| EV plug-status | Full state history | Not available → fallback 18:00–07:00 schedule |

**Requirements for statistics mode:** sensors must have long-term statistics in Home Assistant
(check *Developer tools → Statistics*). The same cumulative daily counters (`*_today`) work —
HA stores hourly `change` per period.

If `HA_DATA_SOURCE = "history"` but the recorder does not cover the requested period, the tool
exits with an error and suggests switching to `statistics` or reducing `--days`.

**Workaround without statistics:** temporarily increase recorder retention in HA, run once to
fill the cache, then use `--cache-only` on later runs.

---

## What you need

| Requirement | Notes |
|-------------|-------|
| Python 3.10+ | Tested on Windows; should work on macOS/Linux too. |
| Home Assistant | ~1 year of data on required sensors — via recorder history **or** long-term statistics (see above). |
| Internet | First run fetches HA data + NL day-ahead prices from [energy-charts.info](https://api.energy-charts.info). |

You do **not** need a battery installed yet — this tool helps you decide whether
to buy one.

---

## First-time setup

### 1. Clone and create a virtual environment

```powershell
# Windows (PowerShell)
python -m venv venv
venv\Scripts\pip install -r requirements.txt
```

```bash
# macOS / Linux
python3 -m venv venv
venv/bin/pip install -r requirements.txt
```

### 2. Local configuration (credentials + sensors)

Copy the two example files and fill in your own values. Both are gitignored.

```powershell
copy authconfig.example.py authconfig.py   # Windows
copy config.example.py config.py
copy thermal\rooms.example.py thermal\rooms.py
# cp authconfig.example.py authconfig.py   # macOS/Linux
# cp config.example.py config.py
# cp thermal/rooms.example.py thermal/rooms.py
```

**`authconfig.py`** — Home Assistant URL and token:

```python
HA_URL = "https://homeassistant.example.com"   # no trailing slash
HA_TOKEN = "your-long-lived-access-token"
```

Create the token in Home Assistant: *Profile → Security → Long-lived access tokens*.

**`config.py`** — sensors, tariffs, and simulation settings. At minimum, set
`GRID_IMPORT_SENSOR` and `GRID_EXPORT_SENSOR` to your own entity IDs. Configure
PV and EV sensors only if you want them included (see table at the top).

**`thermal/rooms.py`** — only needed for the warmtebatterij module: ClimaControl
room entities, outdoor unit sensors, and buitentemp. Copy from
`thermal/rooms.example.py`; field-by-field documentation lives in that file.

For calibration and validation on a **new house**, follow
[`thermal/SETUP.md`](thermal/SETUP.md) (multi-horizon forecast metrics, cache wipe,
acceptance criteria).

If either file is missing, `main.py` prints a short message and exits — see
*First-time setup* in this README.

### 3. Define hardware options to compare

Edit [`battery_options.csv`](battery_options.csv). The bundled file contains
**example** packages (Dutch webshop links) — replace them with your own candidates.

See [Hardware CSV](#hardware-csv-battery_optionscsv) below for the column format.

### 4. Tune contract pricing (optional)

All energy tariffs live in [`config.py`](config.py) — fixed rate, dynamic import/
export price build-up (VAT, energy tax, supplier fees), and whether purchase VAT on
the battery is reclaimable. Defaults model a typical Dutch dynamic contract (e.g.
Frank Energie); change them to match your supplier.

### 5. Run

```powershell
venv\Scripts\python main.py
```

The report opens in your default browser when the run finishes. The first run
downloads ~1 year of data and caches it in `data/cache/`. Later runs only fetch
missing hours and are much faster.

---

## CLI

```text
python main.py --days 365                           # history window (default: 365)
                --output simulatie_rapport.html     # output file (default: simulatie_rapport_<timestamp>.html)
                --no-open                           # do not open the report in the browser
```

---

## Hardware CSV (`battery_options.csv`)

Each row is one purchasable package. The simulator builds combinations automatically.

| Column | Meaning |
|--------|---------|
| `Vermogen kW` | Inverter power (kW). `0` for a PV-only row. |
| `Opslag kWh` | Battery storage (kWh). `0` for a PV-only row. |
| `PV extra Wp` | Extra PV on top of `PV_CURRENT_WP` in config. `0` for battery-only. |
| `Prijs ex BTW` | Purchase price excl. VAT (€). |
| `Prijs incl BTW` | Purchase price incl. VAT (€). For solar (0% VAT) set equal to ex-BTW. |
| `Extra kosten` | Electrical installation work (€, always incl. VAT; always added to investment). |
| `Wat` | Description shown in the report. |
| `Link` | Product URL (optional — leave empty for no link). |

**Flexible combinations — all of these work:**

| CSV contains | Result |
|--------------|--------|
| Battery rows only | Each battery evaluated; no PV expansion combos. |
| PV rows only | Each PV expansion evaluated as “no battery” (`dynamic` baseline). |
| Both | Every battery × every PV package, plus each alone. |
| Empty `Link` | Name shown as plain text (no hyperlink). |
| Header only (no rows) | Report still runs with fixed/dynamic baselines; ranking table is empty. |

Which price drives ROI is set by `INVESTMENT_VAT_RECLAIMABLE` in `config.py`:
`True` → `Prijs ex BTW`; `False` → `Prijs incl BTW`. `Extra kosten` is always added
in full (incl. VAT, not reclaimable).

Numbers may use Dutch decimals (`3,6`).

---

## What the run produces

Each run writes a single HTML file — by default `simulatie_rapport_<YYYYMMDD_HHMMSS>.html`
in the current directory. It opens in your browser automatically unless you pass
`--no-open`.

The HTML report includes:

- **Purchase recommendation** — highest **annual financial return** (net lifetime
  result ÷ lifetime ÷ investment), degradation-aware.
- **Sortable ROI table** — every hardware × strategy combination.
- **Interactive explorer** — pick hardware + strategy, see KPIs, ROI breakdown,
  monthly/hourly/seasonal charts, and a week-by-week sanity check (price, PV, house
  load, import/export, battery SoC; EV lines only when EV data is configured).

When EV charging is enabled, energy is scheduled per plug-in session. On a
**dynamic** contract energy moves to the cheapest hours in that session; on a
**fixed** contract the car charges immediately on plug-in. Without plug-status data
the tool assumes 18:00–07:00.

---

## Strategies

All strategies assume a **dynamic contract with a home battery** (except the
reference baselines). They differ only in how the battery is controlled.

| Key | Display name | Battery | Idea |
|-----|--------------|---------|------|
| `fixed` | — | no | Reference: fixed tariff, no battery. |
| `dynamic` | — | no | Baseline: dynamic tariff, current PV (if any), no battery (“do nothing”). |
| `battery` | Overschotopslag | yes | Store PV surplus, discharge when needed. No price logic. |
| `pvopt` | Zelfvoorziening | yes | Minimise grid exchange; cheap import for own use OK; never import-to-export. |
| `combined` | Prijsarbitrage | yes | Full cost optimisation (LP, perfect foresight upper bound). |

Battery options run all three strategies; PV-only options run as `dynamic`.

Savings and ROI are always vs. **“niets doen”** (dynamic contract, no battery;
with measured PV if configured, otherwise without).

---

## Configuration reference

Everything tunable lives in [`config.py`](config.py) unless noted.

### Contract & pricing

| Parameter | What it controls |
|-----------|------------------|
| `FIXED_RATE` | Fixed import tariff (€/kWh). |
| `FIXED_FEED_IN_TARIFF` | Fixed feed-in tariff (€/kWh). |
| `VAT_RATE` | VAT multiplier on spot price (default `1.21`). |
| `ENERGY_TAX_INCL_VAT` | Energy tax per kWh (incl. VAT). |
| `PURCHASE_FEE_INCL_VAT` | Supplier purchase fee per kWh (incl. VAT). |
| `FEEDIN_FEE_INCL_VAT` | Supplier feed-in fee per kWh (incl. VAT). |
| `dynamic_import_price()` / `dynamic_export_price()` | Central price formulas used everywhere. |
| `ENABLE_SALDERING` | Defined but **not yet wired** — saldering is always off in calculations today. |

**End-user price per kWh** (dynamic contract), where `spot` is the day-ahead
market price in €/kWh **excl. VAT**:

```
import (€/kWh) = spot × VAT_RATE + ENERGY_TAX_INCL_VAT + PURCHASE_FEE_INCL_VAT
export (€/kWh) = spot × VAT_RATE + FEEDIN_FEE_INCL_VAT
```

Example with defaults (`VAT_RATE = 1.21`, energy tax `0.1108`, purchase fee
`0.0182`, feed-in fee `0.0182`, spot = `0.10` €/kWh):

```
import = 0.10 × 1.21 + 0.1108 + 0.0182 = 0.2490 €/kWh
export = 0.10 × 1.21 + 0.0182         = 0.1392 €/kWh
```

Fixed contract uses `FIXED_RATE` for import and `FIXED_FEED_IN_TARIFF` for export.

### Hardware & investment

| Parameter | What it controls |
|-----------|------------------|
| `HARDWARE_CSV` | Path to hardware options CSV. |
| `PV_CURRENT_WP` | Existing PV array size (Wp); set `0` or `None` without a PV sensor. |
| `PV_YIELD_KWH_PER_KWP_YEAR` | Synthetic PV yield when there is no production sensor. |
| `INVESTMENT_VAT_RECLAIMABLE` | ROI uses ex- or incl.-VAT purchase price. |
| `battery_options.csv` | Candidate packages and prices. |

### Battery & degradation

| Parameter | What it controls |
|-----------|------------------|
| `BATTERY_MIN_SOC`, `BATTERY_MAX_SOC` | Usable SoC window as a fraction of nominal capacity (0–1). Typical safe margins: 0.10 and 0.90. |
| `BATTERY_CYCLE_LIFE`, `BATTERY_EOL_CAPACITY`, `BATTERY_LIFETIME_YEARS` | Degradation model. |
| `BATTERY_ROUND_TRIP_EFFICIENCY` | Round-trip efficiency. |

### EV

| Parameter | What it controls |
|-----------|------------------|
| `EV_MAX_CHARGE_RATE_KW` | Max charge power. |
| `EV_CHARGING_SENSOR` | **Optional** — set `None` or `""` to disable EV entirely. |
| `EV_PLUG_STATUS_SENSOR` | Plug status entity; only used when EV charging is enabled. |
| `EV_PLUGGED_STATUS_VALUES` | State strings that count as plugged in (case-insensitive). |

### Algorithm thresholds

`ARBITRAGE_*` and `SOLAR_ORACLE_HORIZON_HOURS` — used by the heuristic
Overschotopslag path and documented in the report pseudocode. LP strategies
(Zelfvoorziening, Prijsarbitrage) use `scipy.optimize.linprog` instead.

---

## Project layout

```
main.py                  Entry point
config.example.py        Template — copy to config.py (gitignored)
thermal/rooms.example.py Template — copy to thermal/rooms.py (gitignored)
hardware.py              Parse battery_options.csv into combinations
battery_options.csv      Your candidate hardware (editable)
authconfig.example.py    Template — copy to authconfig.py (gitignored)

data/loader.py           Fetch + cache HA history and spot prices
data/processor.py        Clean data, schedule EV charging, price oracles
simulation/simulator.py  Simulation engine + financials + LP optimisers
analysis/html_reporter.py Interactive HTML report
analysis/reporter.py     Wrapper (HTML output)

consumption.py           Standalone helper: hourly consumption profile export
docs/ARCHITECTURE.md     Design deep-dive and caveats
```

Local files you create (never committed): `authconfig.py`, `config.py`, `thermal/rooms.py`.

---

## Publishing / security

**Before pushing to a public GitHub repo:**

1. **Git history may contain secrets.** An earlier commit included a real Home
   Assistant URL and long-lived token in `authconfig.py`. Even though the file is
   now gitignored, the old blobs remain in history. **Rotate your HA token** before
   publishing, then scrub history (see below).

2. **Current tree is sanitized** — only `authconfig.example.py` and
   `config.example.py` are in git; your real `authconfig.py` and `config.py` stay
   local and gitignored.

3. **Generated reports** (`simulatie_rapport_*.html`) and **cache** (`data/cache/`) are gitignored and
   contain your personal energy data — do not commit them.

### Scrubbing git history

Pick one approach:

**Option A — fresh start (simplest, loses history):**

```bash
git checkout --orphan public-main
git add -A
git commit -m "Initial public release"
git branch -M main
# force-push only if you intend to replace remote history
```

**Option B — keep history, remove secrets** with [git-filter-repo](https://github.com/newren/git-filter-repo):

```bash
pip install git-filter-repo
git filter-repo --path authconfig.py --path config.py --invert-paths --force
# then rotate your HA token anyway
```

After either option: verify with `git log -p | findstr /i "HA_TOKEN homeassistant"` (or `grep`) that nothing sensitive remains.

---

## License

Released into the public domain under [The Unlicense](LICENSE.md).
