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
    calculate_qnh_corrected_altitude,
    is_cat048_fixed_transponder_report,
    is_standard_qnh,
    is_cat048_mode_s_report,
)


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


def get_indicated_altitude(
    category: CategoryMessage,
    item_values: dict[str, dict[str, Any]],
) -> float | None:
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


def get_qnh_hpa(
    category: CategoryMessage,
    item_values: dict[str, dict[str, Any]],
) -> float | None:
    if category == CategoryMessage.CAT021:
        qnh_hpa = item_values.get("I021/REF", {}).get("BPS")
    elif category == CategoryMessage.CAT048:
        qnh_hpa = item_values.get("I048/250", {}).get("BAROMETRIC PRESSURE (mb)")
    else:
        return None
    return qnh_hpa if isinstance(qnh_hpa, (int, float)) else None


def get_altitude(
    category: CategoryMessage,
    record: DataRecord,
    qnh_hpa_override: float | None = None,
) -> float | None:
    indicated_altitude_ft = get_indicated_altitude(
        category, get_item_values(record)
    )
    if indicated_altitude_ft is None:
        return None

    corrected_altitude_ft = calculate_qnh_corrected_altitude(
        category, record, qnh_hpa_override
    )
    if corrected_altitude_ft is not None:
        return corrected_altitude_ft
    return indicated_altitude_ft


def _finite_number(value: Any) -> float | None:
    if isinstance(value, (int, float)) and math.isfinite(value):
        return float(value)
    return None


def get_ground_speed(
    category: CategoryMessage,
    item_values: dict[str, dict[str, Any]],
) -> float | None:
    if category == CategoryMessage.CAT021:
        value = item_values.get("I021/160", {}).get("GROUND SPEED (kt)")
    elif category == CategoryMessage.CAT048:
        value = item_values.get("I048/200", {}).get("CALCULATED GROUNDSPEED")
        value = value * 3600 if isinstance(value, (int, float)) else value
    else:
        return None
    return _finite_number(value)


def get_heading(
    category: CategoryMessage,
    item_values: dict[str, dict[str, Any]],
) -> float | None:
    if category == CategoryMessage.CAT021:
        value = item_values.get("I021/160", {}).get("TRUE TRACK ANGLE (deg)")
    elif category == CategoryMessage.CAT048:
        value = item_values.get("I048/200", {}).get("CALCULATED HEADING")
    else:
        return None
    return _finite_number(value)


def get_vertical_rate(
    category: CategoryMessage,
    item_values: dict[str, dict[str, Any]],
) -> float | None:
    if category == CategoryMessage.CAT021:
        geometric_rate = item_values.get("I021/157", {}).get(
            "GEOMETRIC VERTICAL RATE (ft/min)"
        )
        barometric_rate = item_values.get("I021/155", {}).get(
            "BAROMETRIC VERTICAL RATE (ft/min)"
        )
        value = (
            geometric_rate
            if _finite_number(geometric_rate) is not None
            else barometric_rate
        )
    elif category == CategoryMessage.CAT048:
        mode_s_values = item_values.get("I048/250", {})
        value = mode_s_values.get("INERTIAL VERTICAL VELOCITY (ft/min)")
        if _finite_number(value) is None:
            value = mode_s_values.get("BAROMETRIC ALTITUDE RATE (ft/min)")
    else:
        return None
    return _finite_number(value)


def build_flights(messages: list[AsterixMessage]) -> list[Flight]:
    """Group decoded ASTERIX records into source-specific aircraft tracks.

    CAT021 and CAT048 reports for the same aircraft remain separate so both
    sensor positions can be shown at once. CAT048 slant polar positions are
    converted using the BCN radar location.
    Records without a usable aircraft identity are skipped.
    """
    flights_by_id: dict[tuple[CategoryMessage, str], Flight] = {}
    previous_qnh_by_track: dict[tuple[CategoryMessage, str], float] = {}
    previous_indicated_altitude_by_track: dict[
        tuple[CategoryMessage, str], float
    ] = {}

    for message in messages:
        for record in message.records:
            item_values = get_item_values(record)
            report_descriptor = item_values.get("I048/020", {})
            if (
                message.category == CategoryMessage.CAT048
                and (
                    not is_cat048_mode_s_report(report_descriptor.get("TYP"))
                    or is_cat048_fixed_transponder_report(
                        report_descriptor.get("RAB")
                    )
                )
            ):
                continue

            track_id = get_track_id(message.category, item_values)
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
            indicated_altitude_ft = get_indicated_altitude(
                message.category, item_values
            )
            qnh_hpa = get_qnh_hpa(message.category, item_values)
            previous_qnh_hpa = previous_qnh_by_track.get(source_key)
            qnh_override = None
            if indicated_altitude_ft is not None:
                if qnh_hpa is not None:
                    if is_standard_qnh(qnh_hpa):
                        if indicated_altitude_ft < 6000:
                            qnh_override = previous_qnh_hpa
                    else:
                        previous_qnh_by_track[source_key] = qnh_hpa

            altitude = get_altitude(
                message.category, record, qnh_hpa_override=qnh_override
            )
            ground_speed = get_ground_speed(message.category, item_values)
            heading = get_heading(message.category, item_values)
            vertical_rate = get_vertical_rate(message.category, item_values)
            if indicated_altitude_ft is not None:
                previous_indicated_altitude = (
                    previous_indicated_altitude_by_track.get(source_key)
                )
                if (
                    indicated_altitude_ft >= 6000
                    and previous_indicated_altitude is not None
                    and previous_indicated_altitude < 6000
                    and is_standard_qnh(qnh_hpa)
                ):
                    previous_qnh_by_track.pop(source_key, None)
                previous_indicated_altitude_by_track[source_key] = (
                    indicated_altitude_ft
                )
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
