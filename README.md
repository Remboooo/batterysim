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

The simulator takes historical meter data (grid import/export, PV production, EV
charging) plus day-ahead spot prices, and recomputes what the bill *would have
been* under different contracts, hardware, and algorithms — assuming the past year
is representative of next year. The primary deliverable is an **interactive HTML
report** you open in a browser.

> **About this project.** This repository is also an experiment in building a
> complete, usable tool **entirely with an LLM coding agent** (Cursor). No code was
> written by hand; everything you see was generated, iterated, and refactored through
> agent prompts. Treat it as a working prototype — useful, but not battle-tested
> production software. See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for design
> details, assumptions, and known limitations.

---

## What you need

| Requirement | Notes |
|-------------|-------|
| Python 3.10+ | Tested on Windows; should work on macOS/Linux too. |
| Home Assistant | With at least ~1 year of history on your energy sensors. |
| Internet | First run fetches HA history + NL day-ahead prices from [energy-charts.info](https://api.energy-charts.info). |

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

### 2. Home Assistant credentials

```powershell
copy authconfig.example.py authconfig.py   # Windows
# cp authconfig.example.py authconfig.py   # macOS/Linux
```

Edit `authconfig.py`:

```python
HA_URL = "https://homeassistant.example.com"   # no trailing slash
HA_TOKEN = "your-long-lived-access-token"
```

Create the token in Home Assistant: *Profile → Security → Long-lived access tokens*.

`authconfig.py` is gitignored and never committed.

### 3. Point the simulator at your sensors

Edit [`config.py`](config.py). At minimum, set these five entity IDs to your own
**cumulative daily energy counters** (kWh/Wh, reset at midnight):

| Setting | Purpose |
|---------|---------|
| `GRID_IMPORT_SENSOR` | Grid import today |
| `GRID_EXPORT_SENSOR` | Grid export today |
| `PV_PRODUCTION_SENSOR` | PV production today (Wh counter, **not** instantaneous W) |
| `EV_CHARGING_SENSOR` | EV energy charged today |
| `EV_PLUG_STATUS_SENSOR` | EV plug status (optional — see below) |

Not sure which entities you have? Run the helper:

```powershell
venv\Scripts\python find_sensors.py
```

### 4. Define hardware options to compare

Edit [`battery_options.csv`](battery_options.csv). The bundled file contains
**example** packages (Dutch webshop links) — replace them with your own candidates.

See [Hardware CSV](#hardware-csv-battery_optionscsv) below for the column format.

### 5. Tune contract pricing (optional)

All energy tariffs live in [`config.py`](config.py) — fixed rate, dynamic import/
export price build-up (VAT, energy tax, supplier fees), and whether purchase VAT on
the battery is reclaimable. Defaults model a typical Dutch dynamic contract (e.g.
Frank Energie); change them to match your supplier.

### 6. Run

```powershell
venv\Scripts\python main.py
```

Open the generated `output/simulatie_rapport_<timestamp>/index.html` in your browser.

The first run downloads ~1 year of data and caches it in `data/cache/`. Later runs
only fetch missing hours and are much faster.

---

## Useful CLI flags

```text
python main.py --days 365                 # history window to simulate
                --output output           # report destination
                --battery-capacity 5.0    # default battery size for Markdown summary only
                --battery-charge-rate 2.4 # default inverter power (kW)
                --fixed-rate 0.25         # fixed-contract import tariff (€/kWh)
```

> The interactive report evaluates hardware from `battery_options.csv`, not from
> the `--battery-*` flags. Those flags only affect the short Markdown summary.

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
`True` → `Prijs ex BTW`; `False` → `Prijs incl BTW`.

Numbers may use Dutch decimals (`3,6`).

---

## What the run produces

Each run creates `output/simulatie_rapport_<YYYYMMDD_HHMMSS>/`:

| File | Description |
|------|-------------|
| `index.html` | **Main interactive report** — open in a browser. |
| `samenvatting.md` | Short Markdown summary. |

The HTML report includes:

- **Purchase recommendation** — highest **annual financial return** (net lifetime
  result ÷ lifetime ÷ investment), degradation-aware.
- **Sortable ROI table** — every hardware × strategy combination.
- **Interactive explorer** — pick hardware + strategy, see KPIs, ROI breakdown,
  monthly/hourly/seasonal charts, and a week-by-week sanity check (price, PV, house
  load, import/export, battery SoC, EV charging, plug-in window).

EV charging is scheduled per plug-in session. On a **dynamic** contract energy
moves to the cheapest hours in that session; on a **fixed** contract the car charges
immediately on plug-in. Without plug-status data the tool assumes 18:00–07:00.

---

## Strategies

All strategies assume a **dynamic contract with a home battery** (except the
reference baselines). They differ only in how the battery is controlled.

| Key | Display name | Battery | Idea |
|-----|--------------|---------|------|
| `fixed` | — | no | Reference: fixed tariff, no battery. |
| `dynamic` | — | no | Baseline: dynamic tariff, current PV, no battery (“do nothing”). |
| `battery` | Overschotopslag | yes | Store PV surplus, discharge when needed. No price logic. |
| `pvopt` | Zelfvoorziening | yes | Minimise grid exchange; cheap import for own use OK; never import-to-export. |
| `combined` | Prijsarbitrage | yes | Full cost optimisation (LP, perfect foresight upper bound). |

Battery options run all three strategies; PV-only options run as `dynamic`.

Savings and ROI are always vs. **“niets doen”** (dynamic contract, current PV, no
battery).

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

### Hardware & investment

| Parameter | What it controls |
|-----------|------------------|
| `HARDWARE_CSV` | Path to hardware options CSV. |
| `PV_CURRENT_WP` | Existing PV array size (Wp) for scaling extra panels. |
| `INVESTMENT_VAT_RECLAIMABLE` | ROI uses ex- or incl.-VAT purchase price. |
| `battery_options.csv` | Candidate packages and prices. |

### Battery & degradation

| Parameter | What it controls |
|-----------|------------------|
| `BATTERY_*` | Default size/power for Markdown summary; CSV overrides in report. |
| `BATTERY_CYCLE_LIFE`, `BATTERY_EOL_CAPACITY`, `BATTERY_LIFETIME_YEARS` | Degradation model. |
| `BATTERY_ROUND_TRIP_EFFICIENCY` | Round-trip efficiency. |

### EV

| Parameter | What it controls |
|-----------|------------------|
| `EV_MAX_CHARGE_RATE_KW` | Max charge power. |
| `EV_PLUG_STATUS_SENSOR` | Plug status entity; **leave empty** to skip (fallback schedule). |

### Home Assistant sensors

| Parameter | Required? | Used by simulation? |
|-----------|-----------|---------------------|
| `GRID_IMPORT_SENSOR` | **Yes** | Yes |
| `GRID_EXPORT_SENSOR` | **Yes** | Yes |
| `PV_PRODUCTION_SENSOR` | **Yes** | Yes |
| `EV_CHARGING_SENSOR` | **Yes** | Yes |
| `EV_PLUG_STATUS_SENSOR` | Recommended | Yes (better EV scheduling) |
| `PRESENCE_GLOBAL_SENSOR` | No — leave `""` to skip | No (fetched only if set) |
| `PERSON_1_SENSOR`, `PERSON_2_SENSOR` | No — leave `""` to skip | No |
| `WEATHER_SENSOR` | No — leave `""` to skip | No |

Presence and weather are optional extras; the core simulation does not depend on
them. Empty sensor IDs are not fetched.

### Algorithm thresholds

`ARBITRAGE_*` and `SOLAR_ORACLE_HORIZON_HOURS` — used by the heuristic
Overschotopslag path and documented in the report pseudocode. LP strategies
(Zelfvoorziening, Prijsarbitrage) use `scipy.optimize.linprog` instead.

---

## Project layout

```
main.py                  Entry point
config.py                All parameters and sensor IDs
hardware.py              Parse battery_options.csv into combinations
battery_options.csv      Your candidate hardware (editable)
authconfig.py            HA credentials (gitignored — create from example)

data/loader.py           Fetch + cache HA history and spot prices
data/processor.py        Clean data, schedule EV charging, price oracles
simulation/simulator.py  Simulation engine + financials + LP optimisers
analysis/html_reporter.py Interactive HTML report
analysis/reporter.py     Wrapper (HTML + Markdown)

find_sensors.py          List HA entities to find sensor IDs
consumption.py           Standalone helper: hourly consumption profile export
inspect_cache.py         Peek into a cached pickle
docs/ARCHITECTURE.md     Design deep-dive and caveats
```

---

## Publishing / security

**Before pushing to a public GitHub repo:**

1. **Git history may contain secrets.** An earlier commit included a real Home
   Assistant URL and long-lived token in `authconfig.py`. Even though the file is
   now gitignored, the old blobs remain in history. **Rotate your HA token** before
   publishing, then scrub history (see below).

2. **Current tree is sanitized** — `config.py` uses placeholder sensor IDs; real
   credentials belong only in local `authconfig.py`.

3. **Generated output** (`output/`) and **cache** (`data/cache/`) are gitignored and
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
git filter-repo --path authconfig.py --invert-paths --force
# then rotate your HA token anyway
```

After either option: verify with `git log -p | findstr /i "HA_TOKEN homeassistant"` (or `grep`) that nothing sensitive remains.

---

## License

No license file is included yet. If you fork this, treat it as source-available
prototype code until a license is added.
