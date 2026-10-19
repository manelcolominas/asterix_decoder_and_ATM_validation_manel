import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from main import AsterixMessage, CategoryMessage, DataRecord
from ci.asterix_message_processing import calculate_qnh_corrected_altitude

@dataclass
class TrackPoint:
    timestamp: float | None
    latitude: float
    longitude: float
    altitude: float | None = None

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
        address = item_values.get("I021/080", {}).get("target_address")
        if isinstance(address, str) and address:
            return f"icao:{address.upper()}"
        callsign = item_values.get("I021/170", {}).get("target_identification")
        if isinstance(callsign, str) and callsign.strip():
            return f"callsign:{callsign.strip().upper()}"

    elif category == CategoryMessage.CAT048:
        address = item_values.get("I048/220", {}).get("Aircraft Address")
        if isinstance(address, int):
            return f"icao:{address:06X}"
        callsign = item_values.get("I048/240", {}).get("Aircraft Identification")
        if isinstance(callsign, str) and callsign.strip():
            return f"callsign:{callsign.strip().upper()}"

        track_number = item_values.get("I048/161", {}).get("Track Number")
        source = item_values.get("I048/010", {})
        sac = source.get("SAC")
        sic = source.get("SIC")
        if isinstance(track_number, int) and isinstance(sac, int) and isinstance(sic, int):
            return f"cat048:{sac:03d}:{sic:03d}:{track_number}"

    return None


def get_timestamp(category: CategoryMessage, item_values: dict[str, dict[str, Any]]) -> float | None:
    if category == CategoryMessage.CAT021:
        value = item_values.get("I021/073", {}).get("Time of Message Reception")
    elif category == CategoryMessage.CAT048:
        value = item_values.get("I048/140", {}).get("Absolute Time Stamping")
    else:
        return None

    if isinstance(value, list) and value:
        value = value[0]
    return float(value) if isinstance(value, (int, float)) else None


def get_altitude(category: CategoryMessage, record: DataRecord) -> float | None:
    corrected_altitude = calculate_qnh_corrected_altitude(category, record)
    if corrected_altitude is not None:
        return corrected_altitude

    item_values = get_item_values(record)
    if category == CategoryMessage.CAT021:
        flight_level = item_values.get("I021/145", {}).get("Flight Level")
    elif category == CategoryMessage.CAT048:
        altitude = item_values.get("I048/090", {})
        if altitude.get("V") != 0 or altitude.get("G") != 0:
            return None
        flight_level = altitude.get("Flight Level")
    else:
        return None

    if isinstance(flight_level, (int, float)):
        return flight_level * 100
    return None


def build_flights(messages: list[AsterixMessage]) -> list[Flight]:
    """Group decoded ASTERIX records by aircraft and retain their known positions.

    CAT021 positions are stored as geographic coordinates. CAT048 polar positions
    are not converted because that requires the radar's geographic location.
    Records without a usable aircraft identity are skipped.
    """
    flights_by_id: dict[str, Flight] = {}

    for message in messages:
        for record in message.records:
            item_values = get_item_values(record)
            track_id = get_track_id(message.category, item_values)
            if track_id is None:
                continue

            flight = flights_by_id.get(track_id)
            if flight is None:
                flight = Flight(track_id=track_id)
                flights_by_id[track_id] = flight

            timestamp = get_timestamp(message.category, item_values)
            if timestamp is not None:
                flight.last_seen = timestamp

            if message.category == CategoryMessage.CAT021:
                position_values = item_values.get("I021/131", {})
                latitude = position_values.get("Latitude")
                longitude = position_values.get("Longitude")
                if isinstance(latitude, (int, float)) and isinstance(longitude, (int, float)):
                    altitude = get_altitude(message.category, record)
                    if altitude is None and flight.position is not None:
                        altitude = flight.position.altitude

                    point = TrackPoint(
                        timestamp=timestamp,
                        latitude=latitude,
                        longitude=longitude,
                        altitude=altitude,
                    )
                    flight.position = point
                    flight.history.append(point)

            if message.category == CategoryMessage.CAT021:
                callsign = item_values.get("I021/170", {}).get("target_identification")
            else:
                callsign = item_values.get("I048/240", {}).get("Aircraft Identification")
            if isinstance(callsign, str) and callsign.strip():
                flight.callsign = callsign.strip()

    return list(flights_by_id.values())
