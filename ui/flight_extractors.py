# ---------------------------------------------------------------------------
# Descodificador ASTERIX i visualitzador de vols - PGTA (UPC)
# Ús d'IA: en el desenvolupament d'aquest codi s'han fet servir eines
# d'intel·ligència artificial (Claude d'Anthropic, GitHub Copilot i Codex
# d'OpenAI) com a suport per escriure, revisar, optimitzar i documentar el
# codi. L'equip del projecte n'ha revisat el resultat.
# ---------------------------------------------------------------------------

from __future__ import annotations

import math
from typing import Any

import bootstrap_path  # noqa: F401  (makes `asterix_decoder` and `csv_export` importable)
from asterix_decoder import (
    CategoryMessage,
    DataRecord,
    CORRECTED_ALTITUDE_SUBFIELDS,
    record_time_seconds,
)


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
        if isinstance(address, str) and address:
            return f"icao:{address.upper()}"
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
    return record_time_seconds(category, item_values)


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
    item_values: dict[str, dict[str, Any]],
) -> float | None:
    """Altitude to plot: the QNH-corrected value computed by the decoding
    pipeline (add_corrected_altitudes, the same one exported to the CSV),
    falling back to the indicated (pressure) altitude when there is none
    (above the transition altitude or with no known QNH)."""
    indicated_altitude_ft = get_indicated_altitude(category, item_values)
    if indicated_altitude_ft is None:
        return None

    target = CORRECTED_ALTITUDE_SUBFIELDS.get(category)
    if target is not None:
        item_type, _, subfield_name = target
        corrected_altitude_ft = item_values.get(item_type.value, {}).get(subfield_name)
        if isinstance(corrected_altitude_ft, (int, float)):
            return float(corrected_altitude_ft)
    return indicated_altitude_ft


def finite_number(value: Any) -> float | None:
    if isinstance(value, (int, float)) and math.isfinite(value):
        return float(value)
    return None


def get_ground_speed(
    category: CategoryMessage,
    item_values: dict[str, dict[str, Any]],
) -> float | None:
    # CAT021: not decoded; the UI estimates it from consecutive positions.
    if category == CategoryMessage.CAT048:
        value = item_values.get("I048/200", {}).get("CALCULATED GROUNDSPEED (kt)")
    else:
        return None
    return finite_number(value)


def get_heading(
    category: CategoryMessage,
    item_values: dict[str, dict[str, Any]],
) -> float | None:
    # CAT021: not decoded; the UI estimates it from consecutive positions.
    if category == CategoryMessage.CAT048:
        value = item_values.get("I048/200", {}).get("CALCULATED HEADING (deg)")
    else:
        return None
    return finite_number(value)


def get_vertical_rate(
    category: CategoryMessage,
    item_values: dict[str, dict[str, Any]],
) -> float | None:
    # CAT021: not decoded; the UI estimates it from consecutive positions.
    if category == CategoryMessage.CAT048:
        mode_s_values = item_values.get("I048/250", {})
        value = mode_s_values.get("INERTIAL VERTICAL VELOCITY (ft/min)")
        if finite_number(value) is None:
            value = mode_s_values.get("BAROMETRIC ALTITUDE RATE (ft/min)")
    else:
        return None
    return finite_number(value)
