from __future__ import annotations

import zlib
from pathlib import Path

from flight import Flight


AIRCRAFT_SVG_PATH = Path(__file__).resolve().parent / "aircraft_svgs"
AIRCRAFT_MODELS = (
    "737-max-8",
    "747-8",
    "777-300er",
    "787-9",
    "a321neo",
    "a330-900",
    "a350-900",
    "a380",
    "atr72-600",
    "crj900",
    "e195-e2",
)
AIRLINE_CALLSIGN_LIVERIES: dict[str, str] = {
    "AAL": "american",
    "ACA": "air-canada",
    "AFR": "air-france",
    "AFL": "aeroflot",
    "AJA": "ajet",
    "ANA": "ana",
    "ASA": "alaska",
    "BAW": "british-airways",
    "CPA": "cathay-pacific",
    "DAL": "delta",
    "DHK": "dhl",
    "DLH": "lufthansa",
    "EZY": "easyjet",
    "ETD": "etihad",
    "FDX": "fedex",
    "IBE": "iberia",
    "JAL": "jal",
    "KAL": "korean-air",
    "KLM": "klm",
    "LAT": "latam",
    "LAN": "latam",
    "SIA": "singapore-airlines",
    "SVA": "saudia",
    "SWA": "southwest",
    "SWR": "swiss",
    "SXS": "sunexpress",
    "THY": "turkish-airlines",
    "UAL": "united",
    "UAE": "emirates",
    "UPS": "ups",
    "WJA": "westjet",
    "WZZ": "wizz-air",
    "QFA": "qantas",
    "QTR": "qatar-airways",
    "VLG": "vueling",
    "RYR": "ryanair",
    "TAM": "latam",
    "TKJ": "ajet",
}


def aircraft_svg_path(flight: Flight) -> Path:
    """Choose a stable visual model and the matching callsign livery, when known."""
    model_index = zlib.crc32(flight.track_id.encode("utf-8")) % len(AIRCRAFT_MODELS)
    model = AIRCRAFT_MODELS[model_index]
    callsign = (flight.callsign or "").strip().upper()
    livery = AIRLINE_CALLSIGN_LIVERIES.get(callsign[:3], "blueprint")
    asset_path = AIRCRAFT_SVG_PATH / model / f"{livery}.svg"
    if not asset_path.is_file():
        asset_path = AIRCRAFT_SVG_PATH / model / "blueprint.svg"
    if not asset_path.is_file():
        raise FileNotFoundError(f"No hi ha cap icona d'avió per al model {model}: {asset_path}")
    return asset_path
