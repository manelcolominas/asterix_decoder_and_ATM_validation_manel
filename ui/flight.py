# ---------------------------------------------------------------------------
# Descodificador ASTERIX i visualitzador de vols - PGTA (UPC)
# Ús d'IA: en el desenvolupament d'aquest codi s'han fet servir eines
# d'intel·ligència artificial (Claude d'Anthropic, GitHub Copilot i Codex
# d'OpenAI) com a suport per escriure, revisar, optimitzar i documentar el
# codi. L'equip del projecte n'ha revisat el resultat.
# ---------------------------------------------------------------------------

"""Public facade for the flight-tracking logic.

The code lives in:
  - flight_models.py:     TrackPoint, Flight
  - flight_extractors.py: ASTERIX item readers (identity, altitude, speed, ...)
  - flight_builder.py:    build_flights()
"""
from flight_builder import build_flights
from flight_extractors import (
    get_altitude,
    get_ground_speed,
    get_heading,
    get_indicated_altitude,
    get_item_values,
    get_qnh_hpa,
    get_timestamp,
    get_track_id,
    get_vertical_rate,
)
from flight_models import Flight, TrackPoint

__all__ = [
    "Flight",
    "TrackPoint",
    "build_flights",
    "get_altitude",
    "get_ground_speed",
    "get_heading",
    "get_indicated_altitude",
    "get_item_values",
    "get_qnh_hpa",
    "get_timestamp",
    "get_track_id",
    "get_vertical_rate",
]
