# ---------------------------------------------------------------------------
# Descodificador ASTERIX i visualitzador de vols - PGTA (UPC)
# Ús d'IA: en el desenvolupament d'aquest codi s'han fet servir eines
# d'intel·ligència artificial (Claude d'Anthropic, GitHub Copilot i Codex
# d'OpenAI) com a suport per escriure, revisar, optimitzar i documentar el
# codi. L'equip del projecte n'ha revisat el resultat.
# ---------------------------------------------------------------------------

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import replace

from PySide6.QtCore import QPointF
from PySide6.QtGui import QPainterPath

from constants import (
    EARTH_RADIUS_METERS,
    MAX_TRACK_GAP_SECONDS,
    MAX_TRACK_SPEED_METERS_PER_SECOND,
    MAX_UNTIMED_TRACK_STEP_METERS,
)
from flight import TrackPoint


def track_heading(history: list[TrackPoint]) -> float | None:
    if len(history) < 2:
        return None

    previous, current = history[-2], history[-1]
    latitude1 = math.radians(previous.latitude)
    latitude2 = math.radians(current.latitude)
    longitude_delta = math.radians(current.longitude - previous.longitude)
    if previous.latitude == current.latitude and previous.longitude == current.longitude:
        return None

    y = math.sin(longitude_delta) * math.cos(latitude2)
    x = (math.cos(latitude1) * math.sin(latitude2) - math.sin(latitude1) * math.cos(latitude2) * math.cos(longitude_delta))
    return math.degrees(math.atan2(y, x)) % 360


def estimate_track_motion(
    previous: TrackPoint,
    following: TrackPoint,
) -> tuple[float | None, float | None, float | None]:
    if track_points_discontinuous(previous, following):
        return None, None, None
    if previous.timestamp is None or following.timestamp is None:
        return None, None, None

    elapsed = following.timestamp - previous.timestamp
    if not math.isfinite(elapsed) or elapsed <= 0:
        return None, None, None

    latitude1 = math.radians(previous.latitude)
    latitude2 = math.radians(following.latitude)
    latitude_delta = latitude2 - latitude1
    longitude_delta = math.radians(following.longitude - previous.longitude)
    haversine = (
        math.sin(latitude_delta / 2) ** 2
        + math.cos(latitude1)
        * math.cos(latitude2)
        * math.sin(longitude_delta / 2) ** 2
    )
    distance_meters = 2 * EARTH_RADIUS_METERS * math.asin(
        math.sqrt(min(1.0, haversine))
    )
    ground_speed_kt = distance_meters / elapsed * 3600 / 1852
    heading = track_heading([previous, following])
    vertical_rate = (
        (following.altitude - previous.altitude) * 60 / elapsed
        if previous.altitude is not None and following.altitude is not None
        else None
    )
    return ground_speed_kt, heading, vertical_rate


def with_estimated_track_motion(
    point: TrackPoint,
    previous: TrackPoint,
    following: TrackPoint,
) -> TrackPoint:
    ground_speed, heading, vertical_rate = estimate_track_motion(
        previous, following
    )
    return replace(
        point,
        ground_speed_kt=(
            point.ground_speed_kt
            if point.ground_speed_kt is not None
            else ground_speed
        ),
        heading_deg=(
            point.heading_deg if point.heading_deg is not None else heading
        ),
        vertical_rate_ft_min=(
            point.vertical_rate_ft_min
            if point.vertical_rate_ft_min is not None
            else vertical_rate
        ),
    )


def motion_detail_lines(
    point: TrackPoint,
    fallback: tuple[float | None, float | None, float | None] | None = None,
) -> list[str]:
    fallback = fallback or (None, None, None)
    ground_speed = (
        point.ground_speed_kt
        if point.ground_speed_kt is not None
        else fallback[0]
    )
    heading = (
        point.heading_deg if point.heading_deg is not None else fallback[1]
    )
    vertical_rate = (
        point.vertical_rate_ft_min
        if point.vertical_rate_ft_min is not None
        else fallback[2]
    )
    return [
        "Velocitat sobre el terra: "
        + (f"{ground_speed:.1f} kt" if ground_speed is not None else "No disponible"),
        "Rumb: " + (f"{heading % 360:03.0f}°" if heading is not None else "No disponible"),
        "Velocitat vertical (estimada): "
        + (
            f"{vertical_rate:+.0f} ft/min"
            if vertical_rate is not None
            else "No disponible"
        ),
    ]


def track_signature(
    history: list[TrackPoint],
) -> list[tuple[float | None, float, float]]:
    return [
        (point.timestamp, point.longitude, point.latitude)
        for point in history
    ]


def track_gap_exceeded(
    previous_timestamp: float | None,
    timestamp: float | None,
) -> bool:
    if previous_timestamp is None or timestamp is None:
        return False
    elapsed = timestamp - previous_timestamp
    return elapsed < 0 or elapsed > MAX_TRACK_GAP_SECONDS


def track_points_discontinuous(
    previous: TrackPoint,
    following: TrackPoint,
) -> bool:
    if track_gap_exceeded(previous.timestamp, following.timestamp):
        return True

    latitude1 = math.radians(previous.latitude)
    latitude2 = math.radians(following.latitude)
    latitude_delta = latitude2 - latitude1
    longitude_delta = math.radians(following.longitude - previous.longitude)
    haversine = (
        math.sin(latitude_delta / 2) ** 2
        + math.cos(latitude1)
        * math.cos(latitude2)
        * math.sin(longitude_delta / 2) ** 2
    )
    distance = 2 * EARTH_RADIUS_METERS * math.asin(
        math.sqrt(min(1.0, haversine))
    )

    if not math.isfinite(distance):
        return True
    if previous.timestamp is None or following.timestamp is None:
        return distance > MAX_UNTIMED_TRACK_STEP_METERS
    elapsed = following.timestamp - previous.timestamp
    if not math.isfinite(elapsed) or elapsed <= 0:
        return distance > MAX_UNTIMED_TRACK_STEP_METERS
    return distance / elapsed > MAX_TRACK_SPEED_METERS_PER_SECOND


def interpolate_track_point(
    previous: TrackPoint,
    following: TrackPoint,
    fraction: float,
) -> TrackPoint:
    if track_points_discontinuous(previous, following):
        return previous
    if (
        previous.heading_deg is not None
        and following.heading_deg is not None
    ):
        heading_delta = (
            following.heading_deg - previous.heading_deg + 180
        ) % 360 - 180
        heading = (previous.heading_deg + fraction * heading_delta) % 360
    else:
        heading = previous.heading_deg
    return TrackPoint(
        timestamp=(
            previous.timestamp
            + fraction * (following.timestamp - previous.timestamp)
            if previous.timestamp is not None
            and following.timestamp is not None
            else previous.timestamp
        ),
        latitude=previous.latitude
        + fraction * (following.latitude - previous.latitude),
        longitude=previous.longitude
        + fraction * (following.longitude - previous.longitude),
        altitude=(
            previous.altitude
            + fraction * (following.altitude - previous.altitude)
            if previous.altitude is not None
            and following.altitude is not None
            else previous.altitude
        ),
        ground_speed_kt=(
            previous.ground_speed_kt
            + fraction * (following.ground_speed_kt - previous.ground_speed_kt)
            if previous.ground_speed_kt is not None
            and following.ground_speed_kt is not None
            else previous.ground_speed_kt
        ),
        heading_deg=heading,
        vertical_rate_ft_min=(
            previous.vertical_rate_ft_min
            + fraction
            * (following.vertical_rate_ft_min - previous.vertical_rate_ft_min)
            if previous.vertical_rate_ft_min is not None
            and following.vertical_rate_ft_min is not None
            else previous.vertical_rate_ft_min
        ),
    )


def append_track_points(path, previous, points, project):
    for point in points:
        position = project(point.longitude, point.latitude)
        if not (math.isfinite(position.x()) and math.isfinite(position.y())):
            continue
        previous_point = (
            TrackPoint(timestamp=previous[0], longitude=previous[1], latitude=previous[2])
            if previous is not None else None
        )
        # elementCount()==0 evita el moveTo(0,0) implícit de Qt
        if (path.elementCount() == 0 or previous_point is None
                or track_points_discontinuous(previous_point, point)):
            path.moveTo(position)
        else:
            path.lineTo(position)
        previous = (point.timestamp, point.longitude, point.latitude)

def make_track_path(
    history: list[TrackPoint],
    project: Callable[[float, float], QPointF],
) -> QPainterPath:
    path = QPainterPath()
    if history:
        first = history[0]
        path.moveTo(project(first.longitude, first.latitude))
        append_track_points(
            path,
            (first.timestamp, first.longitude, first.latitude),
            history[1:],
            project,
        )
    return path
