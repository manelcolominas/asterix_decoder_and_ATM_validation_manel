import math
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from main import (
    AsterixMessage,
    CategoryMessage,
    DataRecord,
    cat048_polar_to_wgs84,
    is_cat048_aircraft_report,
)

@dataclass
class TrackPoint:
    timestamp: float | None
    latitude: float
    longitude: float
    altitude: float | None = None
    source_category: CategoryMessage | None = None

@dataclass
class Flight:
    track_id: str
    callsign: str | None = None
    position: TrackPoint | None = None
    last_seen: float | None = None
    history: list[TrackPoint] = field(default_factory=list)


def get_item_values(record: DataRecord) -> dict[str, dict[str, Any]]:
    return {
        field.item.item_type.value: {
            subfield.name: subfield.content
            for subfield in field.item.content
        }
        for field in record.fields
    }


def get_track_id(category: CategoryMessage, item_values: dict[str, dict[str, Any]]) -> str | None:
    if category == CategoryMessage.CAT021:
        address = item_values.get("I021/080", {}).get("TARGET ADDRESS")
        if isinstance(address, str) and address:
            return f"icao:{address.upper()}"
        callsign = item_values.get("I021/170", {}).get("TARGET IDENTIFICATION")
        if isinstance(callsign, str) and callsign.strip():
            return f"callsign:{callsign.strip().upper()}"

    elif category == CategoryMessage.CAT048:
        address = item_values.get("I048/220", {}).get("AIRCRAFT ADDRESS")
        if isinstance(address, int):
            return f"icao:{address:06X}"
        callsign = item_values.get("I048/240", {}).get("AIRCRAFT IDENTIFICATION")
        if isinstance(callsign, str) and callsign.strip():
            return f"callsign:{callsign.strip().upper()}"

        track_number = item_values.get("I048/161", {}).get("TRACK NUMBER")
        source = item_values.get("I048/010", {})
        sac = source.get("SAC")
        sic = source.get("SIC")
        if isinstance(track_number, int) and isinstance(sac, int) and isinstance(sic, int):
            return f"cat048:{sac:03d}:{sic:03d}:{track_number}"

    return None


def get_timestamp(category: CategoryMessage, item_values: dict[str, dict[str, Any]]) -> float | None:
    if category == CategoryMessage.CAT021:
        value = item_values.get("I021/073", {}).get("TIME OF MESSAGE RECEPTION")
    elif category == CategoryMessage.CAT048:
        value = item_values.get("I048/140", {}).get("ABSOLUTE TIMESTAMPING")
    else:
        return None

    if isinstance(value, list) and value:
        value = value[0]
    return float(value) if isinstance(value, (int, float)) else None


def get_altitude(category: CategoryMessage, record: DataRecord) -> float | None:

    item_values = get_item_values(record)
    if category == CategoryMessage.CAT021:
        flight_level = item_values.get("I021/145", {}).get("FLIGHT LEVEL")
    elif category == CategoryMessage.CAT048:
        altitude = item_values.get("I048/090", {})
        if altitude.get("V") != 0 or altitude.get("G") != 0:
            return None
        flight_level = altitude.get("FLIGHT LEVEL")
    else:
        return None

    if isinstance(flight_level, (int, float)):
        return flight_level * 100
    return None


def build_flights(messages: list[AsterixMessage]) -> list[Flight]:
    """Group decoded ASTERIX records by aircraft and retain their known positions.

    Prefer CAT021 positions for an aircraft when available, otherwise use
    CAT048 slant polar positions converted using the BCN radar location.
    Records without a usable aircraft identity are skipped.
    """
    flights_by_id: dict[str, Flight] = {}

    for message in messages:
        for record in message.records:
            item_values = get_item_values(record)
            if (
                message.category == CategoryMessage.CAT048
                and not is_cat048_aircraft_report(
                    item_values.get("I048/020", {}).get("TYP")
                )
            ):
                continue

            track_id = get_track_id(message.category, item_values)
            if track_id is None:
                continue

            flight = flights_by_id.get(track_id)
            if flight is None:
                flight = Flight(track_id=track_id)
                flights_by_id[track_id] = flight

            timestamp = get_timestamp(message.category, item_values)
            if timestamp is not None and math.isfinite(timestamp):
                flight.last_seen = (
                    timestamp
                    if flight.last_seen is None
                    else max(flight.last_seen, timestamp)
                )

            latitude = longitude = None
            altitude = get_altitude(message.category, record)
            if message.category == CategoryMessage.CAT021:
                position_values = item_values.get(
                    "I021/131"
                ) or item_values.get("I021/130", {})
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
                )
                flight.position = point
                flight.history.append(point)

            if message.category == CategoryMessage.CAT021:
                callsign = item_values.get("I021/170", {}).get("TARGET IDENTIFICATION")
            else:
                callsign = item_values.get("I048/240", {}).get("AIRCRAFT IDENTIFICATION")
            if isinstance(callsign, str) and callsign.strip():
                flight.callsign = callsign.strip()

    for flight in flights_by_id.values():
        cat021_positions = [
            point
            for point in flight.history
            if point.source_category == CategoryMessage.CAT021
            and math.isfinite(point.latitude)
            and math.isfinite(point.longitude)
            and -90 <= point.latitude <= 90
            and -180 <= point.longitude <= 180
        ]
        if cat021_positions:
            flight.history = cat021_positions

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
