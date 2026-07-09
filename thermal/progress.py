"""Gedeelde tqdm-voortgangsbalken voor thermal."""

from __future__ import annotations

from typing import Optional

from tqdm import tqdm

# Vaste postfix-breedte voorkomt jitter door wisselende label-lengte.
POSTFIX_WIDTH = 32

_BAR_FORMAT = (
    "{desc}: {percentage:3.0f}%|{bar}| {n_fmt}/{total_fmt} "
    "[{elapsed}<{remaining}, {rate_fmt}] {postfix}"
)
_BAR_FORMAT_NOTOTAL = (
    "{desc}: |{bar}| {n_fmt} [{elapsed}, {rate_fmt}] {postfix}"
)


def format_postfix(label: str, width: int = POSTFIX_WIDTH) -> str:
    """Truncate/pad postfix zodat alleen het label-deel niet springt."""
    if len(label) > width:
        return label[: width - 1] + "…"
    return label.ljust(width)


class ThermalFetchProgress:
    """Eén tqdm-balk voor alle HA-requests in een thermal-fetch."""

    def __init__(self, total: int, *, period: str):
        self._bar = tqdm(
            total=max(total, 1),
            desc="Thermal HA",
            unit="req",
            dynamic_ncols=True,
            bar_format=_BAR_FORMAT,
        )
        self._bar.set_postfix_str(format_postfix(period), refresh=False)

    def tick(self, label: str) -> None:
        self._bar.set_postfix_str(format_postfix(label), refresh=False)
        self._bar.update(1)

    def close(self) -> None:
        self._bar.close()

    def __enter__(self) -> "ThermalFetchProgress":
        return self

    def __exit__(self, *args) -> None:
        self.close()


class CalibrateEvalProgress:
    """Voortgang per optimizer-evaluatie binnen één ruimte."""

    def __init__(self, label: str):
        short = label if len(label) <= 18 else label[:17] + "…"
        self._bar = tqdm(
            total=None,
            desc=f"  Fit {short:<18}",
            unit="eval",
            dynamic_ncols=True,
            leave=False,
            bar_format=_BAR_FORMAT_NOTOTAL,
        )
        self._bar.set_postfix_str(format_postfix("…"), refresh=False)

    def tick(self, rmse: Optional[float] = None) -> None:
        if rmse is not None:
            self._bar.set_postfix_str(format_postfix(f"RMSE {rmse:.2f} °C"), refresh=False)
        self._bar.update(1)

    def close(self) -> None:
        self._bar.close()

    def __enter__(self) -> "CalibrateEvalProgress":
        return self

    def __exit__(self, *args) -> None:
        self.close()


class CalibrateOverallProgress:
    """Hoofdbalk: één stap per ruimte + presence-profiel."""

    def __init__(self, total: int):
        self._bar = tqdm(
            total=max(total, 1),
            desc="Thermal kalibratie",
            unit="stap",
            dynamic_ncols=True,
            bar_format=_BAR_FORMAT,
        )

    def set_label(self, label: str) -> None:
        self._bar.set_postfix_str(format_postfix(label), refresh=False)

    def advance(self) -> None:
        self._bar.update(1)

    def close(self) -> None:
        self._bar.close()

    def __enter__(self) -> "CalibrateOverallProgress":
        return self

    def __exit__(self, *args) -> None:
        self.close()
