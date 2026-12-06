# ---------------------------------------------------------------------------
# Descodificador ASTERIX i visualitzador de vols - PGTA (UPC)
# Ús d'IA: en el desenvolupament d'aquest codi s'han fet servir eines
# d'intel·ligència artificial (Claude d'Anthropic, GitHub Copilot i Codex
# d'OpenAI) com a suport per escriure, revisar, optimitzar i documentar el
# codi. L'equip del projecte n'ha revisat el resultat.
# ---------------------------------------------------------------------------

from __future__ import annotations

from dataclasses import dataclass, field

import bootstrap_path  # noqa: F401  (makes `asterix_decoder` and `csv_export` importable)
from asterix_decoder import CategoryMessage


@dataclass
class TrackPoint:
    timestamp: float | None
    latitude: float
    longitude: float
    altitude: float | None = None
    source_category: CategoryMessage | None = None
    ground_speed_kt: float | None = None
    heading_deg: float | None = None
    vertical_rate_ft_min: float | None = None

@dataclass
class Flight:
    track_id: str
    callsign: str | None = None
    position: TrackPoint | None = None
    last_seen: float | None = None
    history: list[TrackPoint] = field(default_factory=list)
    target_id: str | None = None
    source_category: CategoryMessage | None = None
