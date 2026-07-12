# Thermal model — setup voor een nieuw huis

Deze gids beschrijft hoe je het **drift-model** kalibreert en valideert voor
een ander huis met ClimaControl / multi-split en Home Assistant.

Het model is per ruimte een simpel 5-parameter data-gedreven driftmodel
(lineaire regressie, geen fysische 1R1C-simulatie):

```
dT/dt = q0 + a·(T_out−T_room) + b·PV       ← natuurlijke drift (q0 = interne warmtewinst)
dT/dt = drift + cooling_rate (≤0)           ← airco koelen
dT/dt = drift + heating_rate (≥0)           ← airco verwarmen
```

`a` en `b` zijn fysisch geforceerd ≥ 0. De fit gebeurt op **geaggregeerde
HVAC-off vensters** (meerdere aaneengesloten off-uren tegelijk, niet losse
uurwaarden) — op 1-uursresolutie is de natuurlijke drift van een goed
geïsoleerde kamer vaak kleiner dan de meetruis, waardoor een fit op losse
uren geen betrouwbaar signaal vindt (en het teken van `a`/`b` in feite
willekeurig wordt). Per ruimte wordt het vensterlengte (uit een kandidatenlijst,
doorgaans 6–24 uur) gekozen die de beste R² oplevert; die R² staat in het
validatierapport en is de eerste plek om te kijken of een ruimte betrouwbaar
gefit is. Cooling/heating rates blijven wél op uurresolutie gefit (het
HVAC-effect zelf is groot genoeg t.o.v. de ruis).

Het model voorspelt kamertemperatuur **6 uur vooruit** (met bekende
toekomstige buitentemp, HVAC-modus en PV) en gebruikt **open-loop replay**
(periodieke herankering, geen hourly reset) als validatieserie in het
HTML-rapport.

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

---

## Stap 2 — Ruimtes en outdoor units mappen

Bewerk `thermal/rooms.py` (gitignored — zie `thermal/rooms.example.py`).

### Per ruimte (`THERMAL_ROOMS`)

- **`ha_key`**: prefix in HA entity-namen (bv. `woonkamer` → `climate.woonkamer_schema_koeling`)
- **`outdoor_system`**: sleutel uit `OUTDOOR_SYSTEMS` (multi-split)
- **`entities`**: HA entity_id per signaal — **controleer in Developer tools → States**

`nominal_kw`, `cop_nom_*`, `ventilation_filter` en `forecast_optional` zijn
overgebleven velden uit het oude 1R1C-model. Ze worden door het drift-model
niet (meer) gelezen — laat ze staan of verwijder ze naar smaak, ze zijn puur
cosmetisch in `thermal/rooms.py` totdat er weer code op leest.

Kritieke entities:

| Signaal | Gebruik |
|---------|---------|
| `temperature` | Kamertemp (kalibratie + validatie) |
| `operating` | Unit draait echt (niet alleen schema aan) |
| `schema_koeling` / `schema_verwarming` | Setpoints + actief koelen/verwarmen |

### Outdoor units (`OUTDOOR_SYSTEMS`)

Per buitenunit (bv. `achter`, `voor`):

- **`power`**: `sensor.airco_*_totaalvermogen` (eenheid **W**)
- **`energy`**: `sensor.airco_*_totaalverbruik` (eenheid **Wh** — wordt automatisch naar kWh omgezet)
- **`max_elec_kw`**: max. elektrisch vermogen buitenunit

---

## Stap 3 — Cache legen en data ophalen

De raw HA-cache is **per veld** (temperatuur, vermogen, operating, ...), niet één
bestand voor de hele configuratie — elk veld heeft zijn eigen `thermal_ent_*.pkl`.
Een nieuw veld toevoegen (zoals `iu_fan`) of één entity-naam wijzigen forceert dus
alleen een fetch voor dát veld, niet voor alles. Om écht alles opnieuw op te halen:

```powershell
Remove-Item data\cache\thermal_ent_*.pkl -ErrorAction SilentlyContinue
Remove-Item data\cache\thermal_model.pkl -ErrorAction SilentlyContinue
```

Eerste run haalt ~365 dagen HA-data op voor alle velden tegelijk (kan een paar uur
duren, afhankelijk van hoe druk je HA-instantie de geschiedenis-API kan bedienen —
sommige sensoren rapporteren elke 30–60s en een jaar daarvan opvragen is zwaar).
Latere runs — inclusief na het toevoegen van een nieuw veld — hergebruiken alles
wat al gecached is en halen alleen op wat nog ontbreekt.

---

## Stap 4 — Kalibreren

```powershell
python main.py --thermal-calibrate --force-recalibrate --days 365
```

De fit zelf is een lineaire regressie per ruimte en duurt milliseconden; de
tijd gaat vooral naar het (eventueel) ophalen van HA-data in stap 3. Output:
`data/cache/thermal_model.pkl`.

Gekalibreerde parameters per ruimte: **q0** (interne warmtewinst, °C/h),
**a** (koppeling met buitentemp), **b** (zoninstraling per kWh PV),
**cooling_rate**/**heating_rate** (°C/h bij actieve airco), plus **drift_r2**
(betrouwbaarheid van de gekozen fit — kijk hier eerst als een ruimte er
vreemd uitziet), **fit_window_hours** (gekozen aggregatievenster),
`drift_rmse` en de aantal-uren-per-modus (`n_off`, `n_cool`, `n_heat`).
De terminal-output waarschuwt als `drift_r2` onder `LOW_CONFIDENCE_R2`
(0.05, zie `thermal/calibrate.py`) zit — neem die ruimte's parameters dan
met een korrel zout.

---

## Stap 5 — Valideren

```powershell
python main.py --thermal-validate --thermal-output validatie.html
```

Genereert een HTML-rapport met **h=6 forecast** en **HVAC-off simulatie**
per ruimte (laatste ~7 dagen), plus een metrics-tabel (h=6 RMSE, h=1 RMSE,
persistence-RMSE) over de volledige periode. `main.py` print ook een
samenvatting per ruimte naar de terminal, inclusief procentuele verbetering
t.o.v. persistence ("temperatuur blijft gelijk").

### Doelen (acceptatie)

| Metric | Doel | Betekenis |
|--------|------|-----------|
| **h=6 RMSE** | ≤ 1.5°C | 6-uur voorspelling vanuit gemeten start |
| **h=6 vs persistence** | verbetering (positief %) | Beter dan “temp blijft gelijk” |

Voorbeeldresultaat (referentiehuis, jul 2026):

| Ruimte | h=6 RMSE | vs Persistence |
|--------|----------|-----------------|
| woonkamer | 0.90°C | +9% |
| slaapkamer_groot | 0.45°C | +21% |
| babykamer | 0.84°C | −1% |
| slaapkamer_klein | 0.47°C | +4% |
| kantoor_zolder | 1.43°C | +10% |

---

## Stap 6 — Acceptatiecriteria

Het model is **bruikbaar voor scenario-vergelijking** als:

1. De meeste ruimtes h=6 RMSE ≤ 1.5°C halen en persistence verslaan
2. De primaire ruimte (bv. woonkamer) duidelijk beter is dan persistence
3. Geen outdoor kWh-spike warnings (>1000× fout) tijdens kalibratie
4. Het HTML-rapport er visueel redelijk uitziet (h=6-lijn volgt de gemeten
   temperatuur, HVAC-off-lijn wijkt in de juiste richting af)

Een enkele ruimte die persistence net niet verslaat (zoals babykamer
hierboven) is geen blokkade — dat wijst vaak op te weinig trainingsdata of
een ruimte die zich anders gedraagt dan het lineaire model aanneemt.

---

## Veelvoorkomende problemen

### Kamertemp begint pas halverwege het jaar

ClimaControl-sensoren zijn later geïnstalleerd. Kalibratie gebruikt automatisch
de overlap-periode (eerste gemeenschappelijke kamertemp).

### `Filter … interval-kWh spikes`

Meestal **Wh vs kWh** op outdoor energy sensor. Controleer in HA dat
`sensor.airco_*_totaalverbruik` unit `Wh` heeft; de pipeline converteert dit.

### Open-loop divergeert (30°C+ drift)

Het drift-model herankert elke 72 uur (`simulate_open_loop_drift`,
`reanchor_hours`) op de gemeten temperatuur, dus fouten stapelen zich niet
onbeperkt op. Blijft de divergentie groot, controleer dan eerst de
buitentemp-dekking en of `cooling_rate`/`heating_rate` niet toevallig 0 zijn
gebleven (te weinig cool/heat-uren in de trainingsdata, zie `n_cool`/`n_heat`
in het validatierapport).

### Tail-gat bij herhaalde runs

Normaal: `Cache: tail-gat overgeslagen` — geen HA-fetch voor laatste ~1–6 uur.

---

## Bestanden (referentie)

| Pad | Rol |
|-----|------|
| `thermal/rooms.py` | HA entity mapping (gitignored) |
| `thermal/loader.py` | HA-data ophalen + cachen (raw) |
| `thermal/transform.py` | Raw HA-cache → intern datamodel (kWh/kW) |
| `thermal/model.py` | `DriftParams`, `fit_drift_model`, drift-simulatie |
| `thermal/calibrate.py` | Kalibratie per ruimte (instant, lineaire regressie) |
| `thermal/pipeline.py` | Orchestratie: kalibreren, valideren, HTML-rapport |
| `thermal/controller.py` | `ha_replay_mode` — HVAC-modus-inferentie uit HA-schema |
| `thermal/power_alloc.py` | Vermogensverdeling over gelijktijdig actieve kamers (`operating` > `iu_fan` > schema) |
| `data/cache/thermal_ent_*.pkl` | Raw HA-cache, één bestand per veld |
| `data/cache/thermal_model.pkl` | Gekalibreerd artifact |

---

## Mogelijke toekomstige verbeteringen

Onderzocht maar (nog) niet gebouwd — zie `thermal/ROADMAP.md` voor de volledige
analyse:

- **Vertrouwens-gewogen `consumption`-interpolatie.** `{room}_consumption` is een
  cumulatieve teller die alleen bij ronde energie-drempels (x.2/x.5/x.8/x.0 kWh)
  update — lineair interpoleren tussen die updates (reset-bij-turn-on uitgezonderd)
  gaf bij een eerste check een systematische onderschatting en wisselende
  correlatie met het gemeten totaalvermogen (0.86 / 0.28 / **−0.33** over drie
  kamers). Vermoedelijke oorzaak: gedurende lange, schaars-bijgewerkte periodes
  worden korte, krachtige bursts uitgesmeerd over de hele periode. Een
  vertrouwens-bewuste variant — alleen interpoleren wanneer opeenvolgende updates
  dicht bij elkaar liggen (= hoog vermogen, van nature fijnmazig), terugvallen op
  `nominal_kw` tijdens lange, schaarse gaten — is niet geprobeerd.
- **`iu_fan`-waarde als verdeelgewicht.** De ventilatorstand zelf (i.p.v. alleen
  aan/uit) leek een logische verdeelsleutel tussen gelijktijdig actieve kamers op
  hetzelfde buitensysteem, maar bleek bij minuutresolutie niet monotoon met
  vermogen te correleren (fan=3 had de laagste mediaan, zelfs 0W) — vermoedelijk
  vertraging tussen ventilator-commando en compressor-respons, of een
  "naloop-ventilatie" stand na het bereiken van de setpoint. Zou bij
  uur-gemiddelde resolutie (i.p.v. per-minuut) mogelijk wel bruikbaar zijn.
- **`{room}_klimaat` in de pipeline opnemen.** Al gemapt in
  `room_entities.py::room_key()` maar nog niet gefetcht — de eigenlijke
  regel-hendel voor een toekomstige controller (zie `ROADMAP.md` fase 5), en een
  schoner "was er echt heat/cool gecommandeerd"-signaal dan uit schema-state
  afgeleid.

---

## Checklist nieuw huis

- [ ] `thermal/rooms.py` aangemaakt uit example
- [ ] Alle `entities` in HA gecontroleerd (States)
- [ ] Outdoor power (W) + energy (Wh) per buitenunit
- [ ] `OUTDOOR_TEMP_SENSOR` dekt kalibratieperiode
- [ ] PV sensor ingevuld (indien aanwezig)
- [ ] Cache gewiped, kalibratie gedraaid
- [ ] `python main.py --thermal-validate` → meeste ruimtes h=6 RMSE ≤ 1.5°C en beter dan persistence
- [ ] HTML-rapport visueel gecontroleerd (h=6-lijn volgt meting)
