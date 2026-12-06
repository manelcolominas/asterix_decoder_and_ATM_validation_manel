# ---------------------------------------------------------------------------
# Descodificador ASTERIX i visualitzador de vols - PGTA (UPC)
# Ús d'IA: en el desenvolupament d'aquest codi s'han fet servir eines
# d'intel·ligència artificial (Claude d'Anthropic, GitHub Copilot i Codex
# d'OpenAI) com a suport per escriure, revisar, optimitzar i documentar el
# codi. L'equip del projecte n'ha revisat el resultat.
# ---------------------------------------------------------------------------

from __future__ import annotations

import math


COLORS = [
    "#00a6a6",
    "#e76f51",
    "#457b9d",
    "#9b5de5",
    "#f4a261",
    "#2a9d8f",
    "#e63946",
    "#6c757d",
]


MAX_TRACK_GAP_SECONDS = 120.0
MAX_TRACK_SPEED_METERS_PER_SECOND = 400.0
MAX_UNTIMED_TRACK_STEP_METERS = 1_000.0


# Vista "Centra a l'Aeroport": centre de LEBL i mitja amplada (en metres sobre
# el terreny) prou gran per veure les pistes i els trams finals d'aproximació
# i d'enlairament, però sense arribar al zoom màxim.
BCN_AIRPORT_VIEW_CENTER = (41.2974, 2.0833)  # (latitud, longitud)
BCN_AIRPORT_VIEW_HALF_SIZE_METERS = 7_000.0


EARTH_RADIUS_METERS = 6_378_137.0
MAX_MERCATOR_LATITUDE = 85.05112878
WORLD_HALF_WIDTH = math.pi * EARTH_RADIUS_METERS
WORLD_HALF_HEIGHT = EARTH_RADIUS_METERS * math.log(
    math.tan(math.pi / 4 + math.radians(MAX_MERCATOR_LATITUDE) / 2)
)
WORLD_IMAGERY_TILE_URL = (
    "https://server.arcgisonline.com/ArcGIS/rest/services/"
    "World_Imagery/MapServer/tile/{z}/{y}/{x}"
)
WORLD_IMAGERY_ATTRIBUTION = (
    "Imagery © Esri, Vantor, Earthstar Geographics, and the GIS User Community"
)
TILE_SIZE_PIXELS = 256
MAX_TILE_ZOOM = 19
TILE_CACHE_LIMIT = 256
