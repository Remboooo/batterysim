"""Template voor warmtebatterij-ruimteconfig.

Kopieer dit bestand naar ``thermal/rooms.py`` en vul je eigen Home Assistant
entity-namen in. ``thermal/rooms.py`` is gitignored — net als ``config.py`` komen
je HA-IDs niet in version control.

Kalibratie (C, UA, Q_int) gebeurt automatisch; onderstaande parameters zijn
**vaste aannames** of **HA-mapping**. Zie de commentaren per veld.

Gebruik ``room_key(ha_key)`` voor standaard ClimaControl-naming; overschrijf
``entities`` deels of geheel bij afwijkende namen (bv. zolder/kantoor).
"""

from __future__ import annotations

from typing import Any, Dict

from thermal.room_entities import room_key

# -----------------------------------------------------------------------------
# THERMAL_ROOMS — één dict per ruimte met binnenunit (ClimaControl)
# -----------------------------------------------------------------------------
#
# Sleutel (bv. "woonkamer"): interne ID in code, rapporten en artifact; kies
# korte unieke namen zonder spaties.
#
# Per ruimte:
#
#   label (str)
#       Weergavenaam in HTML/JSON. Vrij te kiezen.
#
#   ha_key (str)
#       Prefix in standaard HA-entities: climate.{ha_key}_schema_koeling, enz.
#       Moet overeenkomen met je ClimaControl/HA-setup tenzij je entities
#       handmatig overschrijft.
#
#   nominal_kw (float)
#       Thermisch nominaal vermogen van de binnenunit in kW (niet elektrisch).
#       Bron: ClimaControl-specificatie of typeplaatje (koel/verwarm vermogen).
#       Gebruikt voor gesimuleerd HVAC-verbruik; niet gekalibreerd.
#
#   cop_nom_cool / cop_nom_heat (float)
#       Nominale COP bij referentie-buitentemp (model: ~35°C koelen, ~7°C verwarmen).
#       Bron: fabrieksspec of geschat; optioneel later per seizoen tunen.
#       Kalibratie past cop_factor_* in artifact aan (standaard 1.0).
#
#   outdoor_system (str)
#       Sleutel uit OUTDOOR_SYSTEMS waar deze binnenunit op hangt (multi-split).
#       Bepaalt welke outdoor-totaalvermogen-sensor voor validatie wordt gebruikt.
#
#   precondition_margin_c (float, optioneel, default 0.5)
#       Alleen arbitrage-strategie: extra marge (°C) boven/onder setpoint bij
#       voorconditioneren op goedkope uren. Hoger = agressiever voorverwarmen.
#
#   off_hysteresis_c (float, optioneel, default 1.0)
#       Bandmodel: uitschakel-hysteresis onder koel-setpoint / boven warm-setpoint.
#       Kan globaal via THERMAL_OFF_HYSTERESIS_C in config.py; per ruimte overschrijft dit.
#
#   entities (dict[str, str])
#       HA entity_id per signaal. Standaard via room_key(ha_key); velden:
#
#         schema_koeling / schema_verwarming — climate.* setpoints koelen/verwarmen
#         klimaat — overkoepelend klimaat-entity
#         climacontrol — ClimaControl climate-entity
#         temperature — kamertemperatuur (°C), kalibratie & validatie
#         set_temperature — actief setpoint
#         outdoor_temperature — buitentemp aan unit (vaak niet gebruikt; zie OUTDOOR_TEMP_SENSOR)
#         operating — bool: unit draait (belangrijk voor HVAC-replay en ventilatiefilter)
#         consumption — ClimaControl cumulatieve kWh-teller (cache: {room}_consumption_cumulative_kwh)
#                       → bij inladen: {room}_consumption_energy_kwh (kWh/uur, verdeelsleutel)
#         current — NIET per kamer gebruiken; outdoor stroom zit op OUTDOOR_SYSTEMS.power/energy
#         aanwezigheid — binary: iemand in ruimte (schema-gates)
#         schema_enable / schema_gepauzeerd — binary: schema aan / gepauzeerd
#
#       Controleer alle namen in HA → Ontwikkelaarshulpmiddelen → Statussen.
#
#   notes (str, optioneel)
#       Alleen documentatie; verschijnt in JSON-export, geen effect op simulatie.
#
#   ventilation_filter (dict, optioneel)
#       Sluit open-raam uren uit van kalibratie/validatie (UA_open is irrelevant
#       als airco toch uit staat). Alleen zinvol bij bekend ventilatiegedrag.
#
#         enabled (bool) — filter aan/uit
#         night_start / night_end (int, uur 0–23) — nachtvenster lokale tijd
#         close_delta_c (float) — |T_kamer − T_buiten| < drempel → ventilatie (HVAC uit)
#         night_delta_c (float) — ruimere drempel 's nachts bij HVAC uit
#
#       Uren met operating=1 worden nooit uitgesloten (airco aan ≈ raam dicht).
#       Drempels afstemmen op je woning; start met defaults en verfijn via JSON
#       (ventilation_frac / closed_window_frac in validatie).
#
# Niet in dit bestand (automatisch gekalibreerd, in thermal_model.pkl):
#   c_kwh_per_k, ua_kw_per_k, q_internal_kw — 1R1C-parameters per ruimte
# -----------------------------------------------------------------------------

THERMAL_ROOMS: Dict[str, Dict[str, Any]] = {
    "woonkamer": {
        "label": "Woonkamer",
        "ha_key": "woonkamer",
        "nominal_kw": 5.0,
        "cop_nom_cool": 3.70,
        "cop_nom_heat": 3.72,
        "outdoor_system": "achter",
        "precondition_margin_c": 0.5,
        "off_hysteresis_c": 1.0,
        "entities": room_key("woonkamer"),
    },
    "slaapkamer_groot": {
        "label": "Slaapkamer groot",
        "ha_key": "slaapkamer_groot",
        "nominal_kw": 2.0,
        "cop_nom_cool": 4.55,
        "cop_nom_heat": 4.58,
        "outdoor_system": "achter",
        "precondition_margin_c": 0.5,
        "off_hysteresis_c": 1.0,
        "entities": room_key("slaapkamer_groot"),
        "notes": (
            "Raam vaak open, vooral 's nachts → effectief UA veel hoger dan bij dicht raam. "
            "Uitzondering: warme zomernachten met airco aan en raam dicht."
        ),
        "ventilation_filter": {
            "enabled": True,
            "night_start": 21,
            "night_end": 8,
            "close_delta_c": 2.5,
            "night_delta_c": 5.0,
        },
    },
    "slaapkamer_klein": {
        "label": "Babykamer",
        "ha_key": "slaapkamer_klein",
        "nominal_kw": 2.0,
        "cop_nom_cool": 4.55,
        "cop_nom_heat": 4.58,
        "outdoor_system": "achter",
        "precondition_margin_c": 0.5,
        "off_hysteresis_c": 1.0,
        "entities": room_key("slaapkamer_klein"),
    },
    "slaapkamer_voor": {
        "label": "Slaapkamer",
        "ha_key": "slaapkamer_voor",
        "nominal_kw": 2.0,
        "cop_nom_cool": 4.55,
        "cop_nom_heat": 4.58,
        "outdoor_system": "voor",
        "precondition_margin_c": 0.5,
        "off_hysteresis_c": 1.0,
        "entities": room_key("slaapkamer_voor"),
    },
    "kantoor_zolder": {
        "label": "Kantoor / zolder",
        "ha_key": "zolder",
        "nominal_kw": 2.5,
        "cop_nom_cool": 4.03,
        "cop_nom_heat": 4.32,
        "outdoor_system": "voor",
        "precondition_margin_c": 0.5,
        "off_hysteresis_c": 1.0,
        "q_solar_hint": 0.8,
        "forecast_optional": True,
        "entities": {
            **room_key("zolder"),
            "climacontrol": "climate.climacontrol_kantoor_zolder_climate",
            "temperature": "sensor.climacontrol_kantoor_zolder_sensor_temperature",
            "set_temperature": "sensor.climacontrol_kantoor_zolder_set_temperature",
            "outdoor_temperature": "sensor.climacontrol_kantoor_zolder_outdoor_temperature",
            "operating": "sensor.climacontrol_kantoor_zolder_operating",
            "iu_fan": "sensor.climacontrol_kantoor_zolder_iu_fan",
            "consumption": "sensor.climacontrol_kantoor_zolder_consumption",
            "current": "sensor.climacontrol_kantoor_zolder_current",
        },
    },
}

# -----------------------------------------------------------------------------
# OUTDOOR_SYSTEMS — multi-split buitenunits (ground truth HVAC-energie)
# -----------------------------------------------------------------------------
#
# Sleutel (bv. "achter"): interne ID; moet overeenkomen met outdoor_system per ruimte.
#
# Per systeem:
#   label (str) — weergavenaam
#   power (str) — HA sensor momentaan totaalvermogen outdoor (W); cache: hvac_power_w_{id}
#   energy (str) — HA cumulatieve energieteller (meestal Wh; wordt bij inladen → kWh)
#                  → bij inladen: hvac_energy_kwh_{id} (kWh/uur), hvac_power_kw_{id} (kW)
#   max_elec_kw (float) — max elektrisch vermogen outdoor unit (cap bij verdeling)
#   rooms (list[str]) — sleutels uit THERMAL_ROOMS op deze buitenunit
#
# Bepaling max_elec_kw: typeplaat / datasheet outdoor unit.
# -----------------------------------------------------------------------------

OUTDOOR_SYSTEMS: Dict[str, Dict[str, Any]] = {
    "achter": {
        "label": "SCM60 (zuid)",
        "power": "sensor.YOUR_AC_OUTDOOR_BACK_POWER",
        "energy": "sensor.YOUR_AC_OUTDOOR_BACK_ENERGY",
        "max_elec_kw": 5.8,
        "rooms": ["woonkamer", "slaapkamer_groot", "slaapkamer_klein"],
    },
    "voor": {
        "label": "SCM40 (noord)",
        "power": "sensor.YOUR_AC_OUTDOOR_FRONT_POWER",
        "energy": "sensor.airco_voor_totaalverbruik",
        "max_elec_kw": 4.0,
        "rooms": ["slaapkamer_voor", "kantoor_zolder"],
    },
}

# -----------------------------------------------------------------------------
# OUTDOOR_TEMP_SENSOR — globale buitentemperatuur voor 1R1C-model
# -----------------------------------------------------------------------------
# Één betrouwbare buitentemp (°C) voor alle ruimtes. Geen kalibratie.
# Kies een sensor die het hele jaar door data heeft (geen grote gaten in HA-historie).
# -----------------------------------------------------------------------------

OUTDOOR_TEMP_SENSOR = "sensor.YOUR_OUTDOOR_TEMPERATURE"
