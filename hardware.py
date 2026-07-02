"""
Hardware-opties inladen uit een CSV en omzetten naar concrete aanschafcombinaties.

De CSV beschrijft daadwerkelijk verkrijgbare pakketten. Elke regel levert een of
meer "aspecten":
  - een batterij-aspect  (Vermogen kW > 0 of Opslag kWh > 0)
  - een PV-aspect        (PV extra Wp > 0)

Uit deze regels worden alle zinnige combinaties opgebouwd: elk batterijpakket op
zichzelf, elk PV-pakket op zichzelf, en elke batterij + PV combinatie. Een regel
die zelf al batterij én PV bevat wordt als compleet pakket behandeld (niet nog
eens met iets anders gecombineerd).

Het bestand kan vrij aangepast worden; de code hoeft niet te wijzigen.
"""

import csv
from dataclasses import dataclass, field
from itertools import product
from pathlib import Path
from typing import List, Dict


@dataclass
class HardwareItem:
    """Eén regel uit de CSV."""
    power_kw: float
    storage_kwh: float
    pv_extra_wp: float
    price_ex_vat: float
    price_incl_vat: float
    extra_costs: float  # installatie-aanpassing, altijd incl. BTW (niet terugvorderbaar)
    description: str
    link: str = ""

    @property
    def has_battery(self) -> bool:
        return self.storage_kwh > 0 or self.power_kw > 0

    @property
    def has_pv(self) -> bool:
        return self.pv_extra_wp > 0


def _num(value: str) -> float:
    """Parse een getal in Europese notatie ('3,6' -> 3.6, '1.250,00' -> 1250.0)."""
    s = str(value).strip().replace(' ', '')
    if not s:
        return 0.0
    if ',' in s:
        s = s.replace('.', '').replace(',', '.')
    return float(s)


# Toegestane kolomnamen (case-insensitief, flexibel) -> veldnaam
_COLUMN_ALIASES = {
    'vermogen kw': 'power_kw',
    'opslag kwh': 'storage_kwh',
    'pv extra wp': 'pv_extra_wp',
    'prijs ex btw': 'price_ex_vat',
    'prijs incl btw': 'price_incl_vat',
    'extra kosten': 'extra_costs',
    'wat': 'description',
    'link': 'link',
}


def parse_hardware_csv(csv_path: str) -> List[HardwareItem]:
    """Lees de CSV en geef de losse hardware-regels terug."""
    path = Path(csv_path)
    if not path.exists():
        raise FileNotFoundError(f"Hardware-CSV niet gevonden: {path}")

    items: List[HardwareItem] = []
    with open(path, newline='', encoding='utf-8-sig') as f:
        reader = csv.DictReader(f)
        # Map de werkelijke kolomkoppen naar onze veldnamen
        field_map = {}
        for col in reader.fieldnames or []:
            key = col.strip().lower()
            if key in _COLUMN_ALIASES:
                field_map[col] = _COLUMN_ALIASES[key]

        for row in reader:
            vals = {field_map.get(k, k): v for k, v in row.items()}
            price_ex = _num(vals.get('price_ex_vat', 0))
            # Ontbreekt de incl-BTW-kolom (of is hij leeg), val terug op de ex-prijs.
            price_incl_raw = str(vals.get('price_incl_vat', '')).strip()
            price_incl = _num(price_incl_raw) if price_incl_raw else price_ex
            items.append(HardwareItem(
                power_kw=_num(vals.get('power_kw', 0)),
                storage_kwh=_num(vals.get('storage_kwh', 0)),
                pv_extra_wp=_num(vals.get('pv_extra_wp', 0)),
                price_ex_vat=price_ex,
                price_incl_vat=price_incl,
                extra_costs=_num(vals.get('extra_costs', 0)),
                description=str(vals.get('description', '')).strip(),
                link=str(vals.get('link', '')).strip(),
            ))
    return items


def build_hardware_options(csv_path: str, pv_current_wp: float,
                           vat_reclaimable: bool = True) -> List[Dict]:
    """
    Bouw alle aanschafcombinaties uit de CSV.

    Args:
        csv_path: pad naar de hardware-CSV.
        pv_current_wp: huidig PV-vermogen (Wp), om de schaalfactor te bepalen.
        vat_reclaimable: True -> reken met de ex-BTW-prijs (BTW terugvorderbaar),
            False -> reken met de incl-BTW-prijs (BTW is een echte kostenpost).
            Voor zonnepanelen is het BTW-tarief 0%, dus daar zijn beide prijzen gelijk.

    Returns:
        Lijst met option-dicts, elk:
          key, label, power_kw, storage_kwh, pv_extra_wp, pv_factor,
          price_ex_vat, price_incl_vat, extra_costs, investment (hardware op BTW-basis
          + extra kosten incl. BTW), battery_investment (batterij/omvormer-deel op dezelfde
          BTW-basis als hardware, gebruikt voor de slijtagekosten; zonder extra kosten),
    """
    items = parse_hardware_csv(csv_path)

    battery_only = [it for it in items if it.has_battery and not it.has_pv]
    pv_only = [it for it in items if it.has_pv and not it.has_battery]
    combined_pkgs = [it for it in items if it.has_battery and it.has_pv]

    options: List[Dict] = []

    def price_of(it: HardwareItem) -> float:
        """Prijs die de ROI stuurt: ex of incl BTW, afhankelijk van de configuratie."""
        return it.price_ex_vat if vat_reclaimable else it.price_incl_vat

    def make_option(chosen: List[HardwareItem]) -> Dict:
        power = sum(it.power_kw for it in chosen)
        storage = sum(it.storage_kwh for it in chosen)
        pv_extra = sum(it.pv_extra_wp for it in chosen)
        price_ex = sum(it.price_ex_vat for it in chosen)
        price_incl = sum(it.price_incl_vat for it in chosen)
        extra_costs = sum(it.extra_costs for it in chosen)
        hardware_investment = sum(price_of(it) for it in chosen)
        # Extra kosten (installatie) zijn altijd incl. BTW en niet terugvorderbaar.
        investment = hardware_investment + extra_costs
        # Alleen de batterij-/omvormerpakketten dragen bij aan de slijtagekosten;
        # losse PV-panelen en installatiekosten degraderen niet door batterijcycli.
        battery_price = sum(price_of(it) for it in chosen if it.has_battery)
        label = " + ".join(it.description for it in chosen)
        if pv_current_wp and pv_current_wp > 0:
            pv_factor = (pv_current_wp + pv_extra) / pv_current_wp
            pv_key = f"{pv_factor:.4f}"
        else:
            pv_factor = 1.0
            pv_key = f"wp{int(round(pv_extra))}"
        return {
            'power_kw': round(power, 3),
            'storage_kwh': round(storage, 3),
            'pv_extra_wp': round(pv_extra, 1),
            'pv_factor': round(pv_factor, 6),
            'pv_key': pv_key,
            'price_ex_vat': round(price_ex, 2),
            'price_incl_vat': round(price_incl, 2),
            'extra_costs': round(extra_costs, 2),
            'hardware_investment': round(hardware_investment, 2),
            'investment': round(investment, 2),
            'battery_investment': round(battery_price, 2),
            'has_battery': storage > 0 or power > 0,
            'label': label,
            'items': [it.description for it in chosen],
            # Per onderdeel een (naam, webshop-URL) paar, zodat het rapport de
            # losse pakketten naar hun productpagina kan linken.
            'item_links': [{'name': it.description, 'url': it.link} for it in chosen],
        }

    # Batterijpakketten, eventueel met elk PV-pakket erbij (en zonder).
    for b, p in product(battery_only, [None] + pv_only):
        chosen = [b] + ([p] if p else [])
        options.append(make_option(chosen))

    # PV-pakketten op zichzelf (zonder batterij).
    for p in pv_only:
        options.append(make_option([p]))

    # Complete pakketten (batterij + PV in één regel) op zichzelf.
    for c in combined_pkgs:
        options.append(make_option([c]))

    # Geef elke optie een stabiele sleutel.
    for i, opt in enumerate(options):
        opt['key'] = f"hw{i}"

    return options
