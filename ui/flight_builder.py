# ---------------------------------------------------------------------------
# Descodificador ASTERIX i visualitzador de vols - PGTA (UPC)
# Ús d'IA: en el desenvolupament d'aquest codi s'han fet servir eines
# d'intel·ligència artificial (Claude d'Anthropic, GitHub Copilot i Codex
# d'OpenAI) com a suport per escriure, revisar, optimitzar i documentar el
# codi. L'equip del projecte n'ha revisat el resultat.
# ---------------------------------------------------------------------------

from __future__ import annotations

import math

import bootstrap_path  # noqa: F401  (makes `asterix_decoder` and `csv_export` importable)
from flight_extractors import (
    get_altitude,
    get_ground_speed,
    get_heading,
    get_item_values,
    get_timestamp,
    get_track_id,
    get_vertical_rate,
)
from flight_models import Flight, TrackPoint
from asterix_decoder import (
    AsterixMessage,
    CategoryMessage,
    cat048_polar_to_wgs84,
    is_cat048_fixed_transponder_report,
    is_cat048_mode_s_report,
)

FIXED_TRANSPONDER_TRACK_ID = "fixed-transponder"
FIXED_TRANSPONDER_CALLSIGN = "TRANSPONDER FIX"


def build_flights(messages: list[AsterixMessage]) -> list[Flight]:
    """Group decoded ASTERIX records into source-specific aircraft tracks.

    CAT021 and CAT048 reports for the same aircraft remain separate so both
    sensor positions can be shown at once. CAT048 slant polar positions are
    converted using the BCN radar location.
    Records without a usable aircraft identity are skipped.
    """
    flights_by_id: dict[tuple[CategoryMessage, str], Flight] = {}

    for message in messages:
        for record in message.records:
            item_values = get_item_values(record)
            report_descriptor = item_values.get("I048/020", {})
            is_fixed_transponder = (
                message.category == CategoryMessage.CAT048
                and is_cat048_fixed_transponder_report(
                    report_descriptor.get("RAB"),
                    item_values.get("I048/070", {}).get("MODE 3A"),
                )
            )
            if (
                message.category == CategoryMessage.CAT048
                and not is_fixed_transponder
                and not is_cat048_mode_s_report(report_descriptor.get("TYP"))
            ):
                continue

            # El transponder fix (field monitor) es mostra com una única traça
            # pròpia, independentment de l'adreça o track number que porti.
            track_id = (
                FIXED_TRANSPONDER_TRACK_ID
                if is_fixed_transponder
                else get_track_id(message.category, item_values)
            )
            if track_id is None:
                continue

            source_key = (message.category, track_id)
            flight = flights_by_id.get(source_key)
            if flight is None:
                flight = Flight(
                    track_id=f"{track_id}:{message.category.name}",
                    target_id=track_id,
                    source_category=message.category,
                )
                flights_by_id[source_key] = flight

            timestamp = get_timestamp(message.category, item_values)
            if timestamp is not None and math.isfinite(timestamp):
                flight.last_seen = (
                    timestamp
                    if flight.last_seen is None
                    else max(flight.last_seen, timestamp)
                )

            latitude = longitude = None
            # La correcció QNH ja la fa el pipeline (add_corrected_altitudes), igual que al CSV.
            altitude = get_altitude(message.category, item_values)
            ground_speed = get_ground_speed(message.category, item_values)
            heading = get_heading(message.category, item_values)
            vertical_rate = get_vertical_rate(message.category, item_values)
            if message.category == CategoryMessage.CAT021:
                position_values = item_values.get("I021/131", {})
                latitude = position_values.get("LATITUDE")
                longitude = position_values.get("LONGITUDE")
            elif message.category == CategoryMessage.CAT048:
                position_values = item_values.get("I048/040", {})
                rho = position_values.get("RHO")
                theta = position_values.get("THETA")
                if isinstance(rho, (int, float)) and isinstance(
                    theta, (int, float)
                ):
                    if altitude is None and flight.position is not None:
                        altitude = flight.position.altitude
                    coordinates = cat048_polar_to_wgs84(rho, theta, altitude)
                    if coordinates is not None:
                        latitude, longitude = coordinates

            if (
                isinstance(latitude, (int, float))
                and isinstance(longitude, (int, float))
            ):
                if altitude is None and flight.position is not None:
                    altitude = flight.position.altitude
                point = TrackPoint(
                    timestamp=timestamp,
                    latitude=latitude,
                    longitude=longitude,
                    altitude=altitude,
                    source_category=message.category,
                    ground_speed_kt=ground_speed,
                    heading_deg=heading,
                    vertical_rate_ft_min=vertical_rate,
                )
                flight.position = point
                flight.history.append(point)

            if message.category == CategoryMessage.CAT021:
                callsign = item_values.get("I021/170", {}).get("TARGET IDENTIFICATION")
            else:
                callsign = item_values.get("I048/240", {}).get("AIRCRAFT IDENTIFICATION")
            if isinstance(callsign, str) and callsign.strip():
                flight.callsign = callsign.strip()
            elif is_fixed_transponder and not flight.callsign:
                flight.callsign = FIXED_TRANSPONDER_CALLSIGN

    for flight in flights_by_id.values():
        flight.history.sort(
            key=lambda point: (
                point.timestamp is None or not math.isfinite(point.timestamp),
                point.timestamp
                if point.timestamp is not None and math.isfinite(point.timestamp)
                else 0,
            )
        )
        if flight.history:
            flight.position = flight.history[-1]

    return list(flights_by_id.values())
