from __future__ import annotations

from pathlib import Path


AIRCRAFT_ICON_PATH = (
    Path(__file__).resolve().parent
    / "aircraft_svgs"
    / "737-max-8"
    / "blueprint.svg"
)


def aircraft_svg_path() -> Path:
    """Return one generic aircraft silhouette for all detection sources."""
    if not AIRCRAFT_ICON_PATH.is_file():
        raise FileNotFoundError(f"No s'ha trobat la icona d'avió: {AIRCRAFT_ICON_PATH}")
    return AIRCRAFT_ICON_PATH
