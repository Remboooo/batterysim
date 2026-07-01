"""Controleer of lokale configuratiebestanden aanwezig zijn."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
README = ROOT / "README.md"


def require_local_config() -> None:
    """Stop het programma met een duidelijke melding als setup-bestanden ontbreken."""
    missing: list[str] = []
    steps: list[str] = []

    if not (ROOT / "authconfig.py").is_file():
        missing.append("authconfig.py")
        steps.append("  copy authconfig.example.py authconfig.py   # Windows")
        steps.append("  # cp authconfig.example.py authconfig.py   # macOS/Linux")

    if not (ROOT / "config.py").is_file():
        missing.append("config.py")
        steps.append("  copy config.example.py config.py           # Windows")
        steps.append("  # cp config.example.py config.py           # macOS/Linux")

    if not missing:
        return

    print("Ontbrekende configuratiebestanden:", ", ".join(missing))
    print()
    print("Maak ze aan vanuit de voorbeelden in deze map:")
    for step in steps:
        print(step)
    print()
    print("Vul daarna je eigen waarden in (HA-token, sensoren, tarieven).")
    print("Zie README.md, sectie 'First-time setup'.")
    if README.is_file():
        print(f"  {README}")
    sys.exit(1)
