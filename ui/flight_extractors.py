from __future__ import annotations

import math
from typing import Any

import bootstrap_path  # noqa: F401  (makes `main` importable)
from main import CategoryMessage, DataRecord, calculate_qnh_corrected_altitude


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
