# ---------------------------------------------------------------------------
# Descodificador ASTERIX i visualitzador de vols - PGTA (UPC)
# Ús d'IA: en el desenvolupament d'aquest codi s'han fet servir eines
# d'intel·ligència artificial (Claude d'Anthropic, GitHub Copilot i Codex
# d'OpenAI) com a suport per escriure, revisar, optimitzar i documentar el
# codi. L'equip del projecte n'ha revisat el resultat.
# ---------------------------------------------------------------------------

from __future__ import annotations

from pathlib import Path


AIRCRAFT_ICON_PATH = (
    Path(__file__).resolve().parent
    / "aircraft_svg"
    / "blueprint.svg"
)


def aircraft_svg_path() -> Path:
    """Return one generic aircraft silhouette for all detection sources."""
    if not AIRCRAFT_ICON_PATH.is_file():
        raise FileNotFoundError(f"No s'ha trobat la icona d'avió: {AIRCRAFT_ICON_PATH}")
    return AIRCRAFT_ICON_PATH
