"""Template for simulator configuration.

Copy this file to ``config.py`` and fill in your own sensor IDs, tariffs, and
settings. ``config.py`` is gitignored so your Home Assistant entity names never
land in version control.

Use cumulative daily energy counters (kWh/Wh, reset at midnight) for all
energy sensors. See README.md for details.

Application code imports validated settings via ``settings.py`` — do not add
functions or validation logic here; keep this file constants-only.
"""

from typing import List, Optional, Union

# Batterijconfiguratie (capaciteit en vermogen komen uit battery_options.csv)
BATTERY_MIN_SOC = 0.0   # Ondergrens bruikbare SoC als fractie van nominale capaciteit (0–1)
BATTERY_MAX_SOC = 1.0   # Bovengrens bruikbare SoC als fractie van nominale capaciteit (0–1)
BATTERY_ROUND_TRIP_EFFICIENCY = 0.90  # Roundtrip-efficiëntie (0-1)
BATTERY_DEGRADATION_PER_YEAR = 0.02  # Jaarlijkse degradatie (0-1)
BATTERY_LIFETIME_YEARS = 15  # Kalenderlevensduur: jaren tot einde levensduur door enkel kalenderveroudering
BATTERY_CYCLE_LIFE = 6000  # Cyclus-levensduur: full-equivalent cycli tot einde levensduur
BATTERY_EOL_CAPACITY = 0.80  # Restcapaciteit waarbij de batterij als "op" geldt (einde levensduur)
# Degradatiemodel: kalender- én cyclusveroudering vreten allebei aan hetzelfde
# capaciteitsbudget (van 100% tot BATTERY_EOL_CAPACITY). Het verlies per jaar is de
# som van beide; de effectieve levensduur is 1 / (1/kalender + cycli_per_jaar/cyclus).
# De capaciteit zakt lineair, dus de jaarbesparing schaalt mee (gemiddeld over de
# levensduur op (100% + EOL) / 2). Zo telt snellere slijtage door bijv.
# prijsarbitrage mee in afschrijving en ROI.
# Aanschafkosten komen uit battery_options.csv (incl. omvormer/installatie),
# niet meer uit een vaste €/kWh-schatting.

# Contractconfiguratie
FIXED_RATE = 0.25  # Vast tarief in €/kWh
FIXED_FEED_IN_TARIFF = 0.05  # Terugleververgoeding vast contract in €/kWh
VAT_RATE = 1.21  # BTW tarief (factor, dus 1.21 = 21% BTW)
ENABLE_SALDERING = False  # Salderingsregeling in- of uitschakelen

# Prijsopbouw dynamisch contract (model van bijv. Frank Energie).
#   importprijs = spot * VAT_RATE + ENERGY_TAX_INCL_VAT + PURCHASE_FEE_INCL_VAT
#   exportprijs = spot * VAT_RATE + FEEDIN_FEE_INCL_VAT
# `spot` is de kale beursprijs (excl. BTW). De heffing en vergoedingen hieronder
# zijn vaste bedragen *inclusief* BTW en worden dus NIET nogmaals met VAT_RATE
# vermenigvuldigd. Staan inkoop- en verkoopvergoeding gelijk, dan vallen ze in het
# verschil import-export tegen elkaar weg en blijft alleen de energiebelasting als
# asymmetrie over.
ENERGY_TAX_INCL_VAT = 0.1108    # Energiebelasting (€/kWh, incl. BTW)
PURCHASE_FEE_INCL_VAT = 0.0182  # Inkoopvergoeding leverancier (€/kWh, incl. BTW)
FEEDIN_FEE_INCL_VAT = 0.0182    # Verkoop-/terugleververgoeding (€/kWh, incl. BTW)

# EV configuratie
EV_MAX_CHARGE_RATE_KW = 11.0  # Maximaal laadvermogen EV in kW
EV_CHARGE_EFFICIENCY = 0.90  # Efficiëntie van het laden

# PV-configuratie
# Huidig PV-vermogen (Wp). Zet op 0 of None als je geen panelen hebt; combineer met
# PV_PRODUCTION_SENSOR = None voor een puur hypothetische PV-analyse uit de CSV.
PV_CURRENT_WP: Optional[float] = 3450
# Jaaropbrengst (kWh/kWp) voor een gesynthetiseerd PV-profiel wanneer er geen
# PV-productiesensor is maar wel PV-opties in de hardware-CSV staan.
PV_YIELD_KWH_PER_KWP_YEAR = 900.0

# Hardware-opties (aanschafcombinaties) worden uit deze CSV ingelezen. Pas de CSV
# aan en draai opnieuw — de code hoeft niet te wijzigen.
HARDWARE_CSV = "battery_options.csv"

# Wordt de BTW over de aanschaf van het batterijsysteem teruggevorderd?
#   True  -> reken met "Prijs ex BTW"   (BTW terugvorderbaar/0%)
#   False -> reken met "Prijs incl BTW" (BTW is een echte kostenpost)
# Geldt voor de batterij/omvormer; voor zonnepanelen is het BTW-tarief sowieso 0%,
# dus daar staat de incl-BTW-prijs in de CSV gelijk aan de ex-BTW-prijs.
INVESTMENT_VAT_RECLAIMABLE = True

# Home Assistant sensoren — verplicht voor de simulatie
# Gebruik cumulatieve dag-energietellers (kWh/Wh, reset om middernacht).
# NB: gebruik NIET een momentaan-vermogenssensor (W) voor PV — differentiëren daarvan
# levert fysisch betekenisloze waarden op.
GRID_IMPORT_SENSOR = "sensor.YOUR_GRID_IMPORT_TODAY"
GRID_EXPORT_SENSOR = "sensor.YOUR_GRID_EXPORT_TODAY"
# Optioneel: None of "" om over te slaan (geen bestaande PV; alleen hypothetische
# toevoegingen uit de hardware-CSV).
PV_PRODUCTION_SENSOR: Optional[str] = "sensor.YOUR_PV_ENERGY_TODAY"
# Optioneel: None of "" als je geen EV hebt — EV-grafieken en -algoritme verdwijnen
# dan uit het rapport.
EV_CHARGING_SENSOR: Optional[str] = "sensor.YOUR_EV_ENERGY_TODAY"
# Optioneel: None of "" — alleen relevant als EV_CHARGING_SENSOR is ingesteld.
EV_PLUG_STATUS_SENSOR: Optional[str] = "sensor.YOUR_EV_PLUG_STATUS"
# Waarden van EV_PLUG_STATUS_SENSOR die als ingeplugd tellen (case-insensitive).
# Controleer de mogelijke states in HA onder Developer tools → States.
EV_PLUGGED_STATUS_VALUES: List[str] = [
    "ev connected",
    "waiting for ev",
    "charging",
]

# Omrekening cumulatieve teller → kWh per uur: kWh = uur_delta × FACTOR / 1000
#   Wh-teller  → FACTOR = 1
#   kWh-teller → FACTOR = 1000
GRID_IMPORT_ENERGY_FACTOR = 1000
GRID_EXPORT_ENERGY_FACTOR = 1000
PV_PRODUCTION_ENERGY_FACTOR = 1
EV_CHARGING_ENERGY_FACTOR = 1000

# Home Assistant databron
#   "history"    = recorder via REST (standaard; ondersteunt 15- en 60-min simulatie)
#   "statistics" = long-term statistics via WebSocket (alleen 60-min simulatie)
HA_DATA_SOURCE = "history"  # "history" | "statistics"
# Max. gat aan het begin van de gevraagde periode bij history-modus (dagen).
HISTORY_COVERAGE_TOLERANCE_DAYS = 2
# Minimaal deel van tijdstappen met echte meetdata bij history-modus (0–1).
HISTORY_COVERAGE_MIN_FRACTION = 0.90

# Simulatieconfiguratie
SIMULATION_DAYS = 365  # Aantal dagen voor simulatie
# Tijdresolutie van de simulatie en energieprijzen: 60 = uurprijzen, 15 = kwartierprijzen.
# Verbruiksdata wordt altijd per kwartier gecachet; bij 60 min wordt die teruggeaggregeerd.
# Uur- en kwartierprijzen hebben elk een eigen prijscache, zodat wisselen tussen 60 en 15
# de bestaande cache van de andere resolutie laat staan.
TIME_RESOLUTION_MINUTES = 60  # 60 of 15
FORECAST_HORIZON_HOURS = 24  # Voorspellingshorizon in uren (venster voor prijspercentielen)
CACHE_ENABLED = True  # Of caching ingeschakeld moet zijn
CACHE_DIR = "data/cache"  # Directory voor cachebestanden

# Batterijstrategie — drempels voor de prijsarbitrage ("combined") strategie.
# Alle waarden zijn configureerbaar; het algoritme bevat geen hardcoded drempels.
# De prijsdrempels zijn percentielen (0-1) van het FORECAST_HORIZON_HOURS-venster.
ARBITRAGE_CHEAP_QUANTILE = 0.25       # Prijs in dit laagste deel van het venster => laden uit net
ARBITRAGE_DISCHARGE_QUANTILE = 0.50   # Ontlaad alleen als de prijs hier bovenuit komt (anders bewaren)
ARBITRAGE_EXPENSIVE_QUANTILE = 0.75   # Prijs in dit hoogste deel van het venster => "duur"
ARBITRAGE_SOLAR_RESERVE_MAX_FRAC = 0.50  # Max. deel van de capaciteit dat voor verwacht PV-overschot wordt vrijgehouden
ARBITRAGE_MIN_GRID_CHARGE_KWH = 0.05  # Minimale netlading per uur bij 60-min resolutie (schaalt automatisch mee)
SOLAR_ORACLE_HORIZON_HOURS = 8        # Vooruitkijk-venster (uren) voor PV-overschot-reservering

# Warmtebatterij-module (optioneel; zie thermal/)
ENABLE_THERMAL_BATTERY = False
THERMAL_CALIBRATION_DAYS = 365  # zelfde als SIMULATION_DAYS; HA-data wordt gecachet in data/cache/
THERMAL_OFF_HYSTERESIS_C = 1.0
THERMAL_PRESENCE_THRESHOLD = 0.7
THERMAL_PRESENCE_HORIZON_HOURS = 6
THERMAL_COMBINED_TOP_N = 3
# Fractie van nominaal thermisch vermogen bij temperatuursimulatie (fallback zonder fan_mode)
THERMAL_TEMP_MODULATION_FRAC = 0.35
# Max. temperatuurverandering per uur in simulatie (realistische traagheid kamertemp)
THERMAL_MAX_TEMP_STEP_C_PER_H = 1.0
# Bij replay/kalibratie met gemeten Q: cap op max ΔT/uur voorkomt divergentie bij te lage C
THERMAL_REPLAY_BOUNDED = True
# ClimaControl fan_mode → max. modulatiefractie (auto, 1–4)
THERMAL_FAN_FRAC = {
    "auto": 0.70,
    "1": 0.35,
    "2": 0.50,
    "3": 0.70,
    "4": 1.00,
}
# Regeltijd setpoint-fout in regelmodel (uren)
THERMAL_MODULATION_TAU_H = 2.0
# Minimaal relatief vermogen bij operating + kleine regelfout
THERMAL_Q_IDLE_FRAC = 0.08
# Gladstrijken gemeten Q (uren, rolling mean bij operating) — vermindert sparse-consumption pieken
THERMAL_Q_SMOOTH_HOURS = 3
# Anker-stap bij kalibratie rolling forecast (uren) — groter = sneller, iets ruwer
THERMAL_FORECAST_ANCHOR_STRIDE = 6
# None = ruimtedefinities uit thermal/rooms.py (kopieer thermal/rooms.example.py)
THERMAL_ROOMS = None
