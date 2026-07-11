# Thermal model — setup voor een nieuw huis

Deze gids beschrijft hoe je het **1R1C warmtepomp-model** kalibreert en valideert
voor een ander huis met ClimaControl / multi-split en Home Assistant.

Het model voorspelt kamertemperatuur **6 uur vooruit** (met bekende toekomstige
buitentemp, HVAC-vermogen en PV) en gebruikt **open-loop replay** als
validatieserie in het HTML-rapport.

---

## Vereisten

- Home Assistant met **minimaal 1 jaar** recorder history (liefst 365 dagen)
- ClimaControl of vergelijkbare integratie per ruimte (climate + consumption + operating)
- Outdoor units met **totaalvermogen** (W) en **totaalverbruik** (Wh) sensoren
- Buitentemperatuur-sensor (globaal of per unit)
- Optioneel maar aanbevolen: **PV-productie** sensor (kWh/Wh) voor zonwinst in het model
- Python-venv van dit project + `config.py` en `authconfig.py` (HA URL + token)

---

## Stap 1 — Configuratie kopiëren

```powershell
copy config.example.py config.py
copy authconfig.example.py authconfig.py
copy thermal\rooms.example.py thermal\rooms.py
```

In `config.py`:

| Instelling | Waarde |
|------------|--------|
| `ENABLE_THERMAL_BATTERY` | `True` als je thermal in rapport wilt |
| `THERMAL_CALIBRATION_DAYS` | `365` (match `SIMULATION_DAYS`) |
| `TIME_RESOLUTION_MINUTES` | `60` (thermal pipeline is uur-gebaseerd) |
| `PV_PRODUCTION_SENSOR` | entity van zonnepanelen (of `None`) |
| `OUTDOOR_TEMP_SENSOR` | globale buitentemp entity |
| `THERMAL_ROOMS` | `None` (laadt uit `thermal/rooms.py`) |
| `THERMAL_REPLAY_BOUNDED` | `True` (realistische max. ΔT/uur bij replay) |
| `THERMAL_Q_SMOOTH_HOURS` | `3` (gladstrijken sparse consumption) |

---

## Stap 2 — Ruimtes en outdoor units mappen

Bewerk `thermal/rooms.py` (niet in git — zie `thermal/rooms.example.py`).

### Per ruimte (`THERMAL_ROOMS`)

- **`ha_key`**: prefix in HA entity-namen (bv. `woonkamer` → `climate.woonkamer_schema_koeling`)
- **`nominal_kw`**: thermisch nominaal vermogen binnenunit (kW, van typeplaatje)
- **`cop_nom_cool` / `cop_nom_heat`**: nominale COP (fabrieksspec, ~4.0 koelen)
- **`outdoor_system`**: sleutel uit `OUTDOOR_SYSTEMS` (multi-split)
- **`entities`**: HA entity_id per signaal — **controleer in Developer tools → States**
- **`ventilation_filter`** (optioneel): uitsluit open-raam uren uit kalibratie/validatie
- **`q_solar_hint`** (optioneel): startwaarde zonwinst voor zolder/uitbouw (kW per kWh PV)
- **`forecast_optional`**: `True` voor ruimtes waar 1R1C niet past (bv. zolder onder dak)

Kritieke entities:

| Signaal | Gebruik |
|---------|---------|
| `temperature` | Kamertemp (kalibratie + validatie) |
| `operating` | Unit draait echt (niet alleen schema aan) |
| `consumption` | ClimaControl cumulatieve kWh (verdeelsleutel) |
| `schema_koeling` / `schema_verwarming` | Setpoints + actief koelen/verwarmen |

### Outdoor units (`OUTDOOR_SYSTEMS`)

Per buitenunit (bv. `achter`, `voor`):

- **`power`**: `sensor.airco_*_totaalvermogen` (eenheid **W**)
- **`energy`**: `sensor.airco_*_totaalverbruik` (eenheid **Wh** — wordt automatisch naar kWh omgezet)
- **`max_elec_kw`**: max. elektrisch vermogen buitenunit

---

## Stap 3 — Cache legen en data ophalen

Bij entity-wijzigingen of na grote pipeline-updates:

```powershell
Remove-Item data\cache\thermal_ha_*.pkl -ErrorAction SilentlyContinue
Remove-Item data\cache\thermal_model.pkl -ErrorAction SilentlyContinue
```

Eerste run haalt ~365 dagen HA-data op (15–30 min afhankelijk van aantal ruimtes).

---

## Stap 4 — Kalibreren

```powershell
python main.py --thermal-calibrate --force-recalibrate --days 365
```

Duurt ~90 min (5 ruimtes × Nelder-Mead, 300 iteraties). Output: `data/cache/thermal_model.pkl`.

Gekalibreerde parameters per ruimte: **C**, **UA**, **Q_intern**, **Q_zon** (PV),
**COP-factor koelen**.

---

## Stap 5 — Valideren

```powershell
python main.py --thermal-validate --thermal-json validatie.json
```

Opent een HTML-rapport met **open-loop** temperatuurgrafieken (geen hourly reset).

### Snelle metrics-check (acceptatie)

```powershell
python -m thermal.debug_validate 365
```

**Doel: `Forecast validatie OK: True`**

| Metric | Doel | Betekenis |
|--------|------|-----------|
| **h=6 RMSE** | ≤ 1.5°C | 6-uur voorspelling vanuit gemeten start |
| **h=6 skill** | ≤ 0.90 | Beter dan “temp blijft gelijk” |
| **Open-loop RMSE** | ≤ 3.0°C | Jaarintegratie zonder hourly reset |
| **One-step RMSE** | diagnostisch | Mag laag zijn; mag **niet** de enige goede metric zijn |

Voorbeeldresultaat (referentiehuis, jul 2026):

| Ruimte | Open-loop | h=6 | Opmerking |
|--------|-----------|-----|-----------|
| woonkamer | 1.4°C | 1.0°C | primaire ruimte |
| slaapkamer_klein | 1.4°C | 0.8°C | |
| slaapkamer_voor | 2.6°C | 0.5°C | |
| slaapkamer_groot | 2.5°C | 0.6°C | ventilation_filter aan (open raam) |
| kantoor_zolder | 2.5°C | 1.7°C | `forecast_optional=True` |

---

## Stap 6 — Acceptatiecriteria

Het model is **bruikbaar voor scenario-vergelijking** als:

1. `Forecast validatie OK: True` in `debug_validate`
2. Woonkamer h=6 RMSE ≤ 1.5°C
3. Geen outdoor kWh-spike warnings (>1000× fout)
4. Open-loop grafiek visueel redelijk (geen 30°C+ drift)

Ruimtes met `forecast_optional: True` (typisch zolder) tellen niet mee voor pass/fail
maar verschijnen wel in het rapport.

---

## Veelvoorkomende problemen

### Kamertemp begint pas halverwege het jaar

ClimaControl-sensoren zijn later geïnstalleerd. Kalibratie gebruikt automatisch
de overlap-periode (eerste gemeenschappelijke kamertemp).

### `Filter … interval-kWh spikes`

Meestal **Wh vs kWh** op outdoor energy sensor. Controleer in HA dat
`sensor.airco_*_totaalverbruik` unit `Wh` heeft; de pipeline converteert dit.

### One-step goed, open-loop slecht

Typisch te optimistische oude validatie of te lage thermische massa (C).
Gebruik altijd forecast-metrics; herkalibreer na pipeline-wijzigingen.
`THERMAL_REPLAY_BOUNDED = True` voorkomt divergentie.

### Open raam / ventilatie (slaapkamer)

Zet `ventilation_filter.enabled: True` en stem `close_delta_c` / `night_delta_c` af
op je woning. Validatie en kalibratie gebruiken alleen “raam dicht”-uren.

### Tail-gat bij herhaalde runs

Normaal: `Cache: tail-gat overgeslagen` — geen HA-fetch voor laatste ~1–6 uur.

---

## Bestanden (referentie)

| Pad | Rol |
|-----|------|
| `thermal/rooms.py` | HA entity mapping (gitignored) |
| `thermal/forecast_sim.py` | Open-loop + rolling h-step simulatie |
| `thermal/forecast_metrics.py` | Doelen en pass/fail |
| `thermal/calibrate.py` | Multi-horizon kalibratie |
| `thermal/ventilation.py` | Open-raam detectie |
| `data/cache/thermal_ha_*.pkl` | Raw HA-cache |
| `data/cache/thermal_model.pkl` | Gekalibreerd artifact |

---

## Checklist nieuw huis

- [ ] `thermal/rooms.py` aangemaakt uit example
- [ ] Alle `entities` in HA gecontroleerd (States)
- [ ] Outdoor power (W) + energy (Wh) per buitenunit
- [ ] `OUTDOOR_TEMP_SENSOR` dekt kalibratieperiode
- [ ] PV sensor ingevuld (indien aanwezig)
- [ ] `ventilation_filter` voor kamers met open raam (optioneel)
- [ ] Cache gewiped, kalibratie gedraaid (~90 min)
- [ ] `python -m thermal.debug_validate 365` → **Forecast validatie OK: True**
- [ ] HTML-rapport visueel gecontroleerd (open-loop grafiek)
