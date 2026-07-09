"""Prijsopbouw voor dynamische contracten."""

import config


def dynamic_import_price(spot):
    """All-in importprijs (€/kWh) uit de kale spotprijs (excl. BTW).

    Werkt met floats, numpy-arrays en pandas-Series.
    """
    return (
        spot * config.VAT_RATE
        + config.ENERGY_TAX_INCL_VAT
        + config.PURCHASE_FEE_INCL_VAT
    )


def dynamic_export_price(spot):
    """All-in teruglever-/exportprijs (€/kWh) uit de kale spotprijs (excl. BTW)."""
    return spot * config.VAT_RATE + config.FEEDIN_FEE_INCL_VAT
