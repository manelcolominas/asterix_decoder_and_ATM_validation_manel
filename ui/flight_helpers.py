# ---------------------------------------------------------------------------
# Descodificador ASTERIX i visualitzador de vols - PGTA (UPC)
# Ús d'IA: en el desenvolupament d'aquest codi s'han fet servir eines
# d'intel·ligència artificial (Claude d'Anthropic, GitHub Copilot i Codex
# d'OpenAI) com a suport per escriure, revisar, optimitzar i documentar el
# codi. L'equip del projecte n'ha revisat el resultat.
# ---------------------------------------------------------------------------

from __future__ import annotations

import math
from bisect import bisect_right

from PySide6.QtGui import QColor

import bootstrap_path  # noqa: F401  (makes `asterix_decoder` and `csv_export` importable)
from constants import COLORS
from flight import Flight, TrackPoint
from track_utils import track_points_discontinuous
from asterix_decoder import CategoryMessage, is_inside_region


# Runway centerlines are from OpenStreetMap contributors (ODbL).
BCN_RUNWAY_CENTERLINES = (
    ((2.1037573, 41.3057267), (2.0719314, 41.2948389)),
    ((2.0743423, 41.2822971), (2.1032959, 41.2922249)),
    ((2.0946558, 41.3092834), (2.0848517, 41.2877822)),
)
BCN_AIRPORT_BOUNDS = (41.275, 2.058, 41.317, 2.118)
EARTH_RADIUS_METERS = 6_371_000
BCN_REFERENCE_LATITUDE = math.radians(41.3)


def airport_playback_position_visible(
    point: TrackPoint, heading_deg: float | None
) -> bool:
    """Keep BCN runway, holding-point, and short-final traffic visible."""
    if not (
        math.isfinite(point.latitude)
        and math.isfinite(point.longitude)
        and -90 <= point.latitude <= 90
        and -180 <= point.longitude <= 180
    ):
        return False
    if point.altitude is not None and (
        not math.isfinite(point.altitude)
    ):
        return False
    min_latitude, min_longitude, max_latitude, max_longitude = (
        BCN_AIRPORT_BOUNDS
    )
    if (
        point.altitude is not None
        and point.altitude > 3000
        or not (
            min_latitude <= point.latitude <= max_latitude
            and min_longitude <= point.longitude <= max_longitude
        )
    ):
        return True

    # A més de ~50 kt l'avió vola o fa la carrera d'enlairament/aterratge:
    # mai no és trànsit en rodatge, així que es mostra sempre. Sense aquesta
    # regla, l'aproximació final dins la caixa de l'aeroport quedava oculta
    # fins arribar a pocs metres del llindar (l'altitud no sempre és fiable).
    speed = point.ground_speed_kt
    if speed is not None and math.isfinite(speed) and speed > 50:
        return True

    def local_xy(longitude: float, latitude: float) -> tuple[float, float]:
        return (
            EARTH_RADIUS_METERS
            * math.radians(longitude)
            * math.cos(BCN_REFERENCE_LATITUDE),
            EARTH_RADIUS_METERS * math.radians(latitude),
        )

    aircraft_x, aircraft_y = local_xy(point.longitude, point.latitude)
    if heading_deg is not None and not math.isfinite(heading_deg):
        return False

    for start, end in BCN_RUNWAY_CENTERLINES:
        start_x, start_y = local_xy(*start)
        end_x, end_y = local_xy(*end)
        dx, dy = end_x - start_x, end_y - start_y
        runway_length_squared = dx * dx + dy * dy
        position_fraction = (
            (aircraft_x - start_x) * dx + (aircraft_y - start_y) * dy
        ) / runway_length_squared
        closest_fraction = min(1.0, max(0.0, position_fraction))
        closest_x = start_x + closest_fraction * dx
        closest_y = start_y + closest_fraction * dy
        lateral_distance = math.hypot(
            aircraft_x - closest_x, aircraft_y - closest_y
        )
        runway_heading = math.degrees(math.atan2(dx, dy)) % 360
        heading_difference = (
            abs((heading_deg - runway_heading + 180) % 360 - 180)
            if heading_deg is not None
            else None
        )

        if (
            0 <= position_fraction <= 1
            and lateral_distance <= 80
            and (
                heading_difference is None
                or min(heading_difference, 180 - heading_difference) <= 30
            )
        ):
            return True

        if heading_deg is not None and lateral_distance <= 250:
            nearest_threshold_fraction = (
                0 if position_fraction < 0.5 else 1
            )
            distance_to_threshold = abs(
                position_fraction - nearest_threshold_fraction
            ) * math.sqrt(runway_length_squared)
            speed = point.ground_speed_kt
            low_speed = speed is None or (
                math.isfinite(speed) and 0 <= speed <= 30
            )
            if (
                distance_to_threshold <= 300
                and (point.altitude is None or point.altitude <= 300)
                and low_speed
                and heading_difference is not None
                and min(heading_difference, 180 - heading_difference) <= 20
            ):
                return True

        # Distància perpendicular a la prolongació de l'eix de pista (no al
        # llindar), perquè l'aproximació final segueix l'eix allargat.
        centerline_distance = abs(
            (aircraft_x - start_x) * dy - (aircraft_y - start_y) * dx
        ) / math.sqrt(runway_length_squared)
        if heading_deg is None or centerline_distance > 450:
            continue
        approach_heading = (
            runway_heading
            if position_fraction < 0
            else (runway_heading + 180) % 360
        )
        distance_to_threshold = (
            -position_fraction * math.sqrt(runway_length_squared)
            if position_fraction < 0
            else (position_fraction - 1) * math.sqrt(runway_length_squared)
        )
        approach_heading_difference = abs(
            (heading_deg - approach_heading + 180) % 360 - 180
        )
        if (
            position_fraction < 0 or position_fraction > 1
        ) and distance_to_threshold <= 3000 and approach_heading_difference <= 20:
            return True

    return False


def valid_history(flight: Flight, filter_to_region: bool = False) -> list[TrackPoint]:
    return [
        point
        for point in flight.history
        if math.isfinite(point.latitude)
        and math.isfinite(point.longitude)
        and -90 <= point.latitude <= 90
        and -180 <= point.longitude <= 180
        and (point.latitude != 0 or point.longitude != 0)
        and (not filter_to_region or is_inside_region(point.latitude, point.longitude))
    ]


def flight_is_active(
    playback_points: list[tuple[int, TrackPoint]],
    frame: float,
    frame_indices: list[int] | None = None,
) -> bool:
    """Un vol és actiu si el frame cau dins d'un tram continu de la seva traça.

    Abans només es comprovava primer_frame <= frame <= últim_frame; si el vol
    deixava de ser detectat (límit de cobertura/regió) i reapareixia més tard,
    la icona es quedava congelada a l'últim punt durant tot el forat.
    """
    if not playback_points:
        return False
    if not playback_points[0][0] <= frame <= playback_points[-1][0]:
        return False
    indices = (
        frame_indices
        if frame_indices is not None
        else [item[0] for item in playback_points]
    )
    return playback_segment(playback_points, indices, frame) is not None


def playback_segment(
    playback_points: list[tuple[int, TrackPoint]],
    frame_indices: list[int],
    position: float,
) -> tuple[int, TrackPoint | None, int | None] | None:
    """Retorna (índex del punt previ, punt següent, frame següent) o None si el
    vol no té posició vàlida en aquest instant (forat de detecció)."""
    point_index = bisect_right(frame_indices, position)
    if point_index == 0:
        return None
    previous_frame, previous = playback_points[point_index - 1]
    if point_index >= len(playback_points):
        # Just a l'últim punt: es mostra només en aquell frame exacte.
        return (point_index, None, None) if position <= previous_frame + 1 else None
    next_frame, following = playback_points[point_index]
    if track_points_discontinuous(previous, following):
        # Forat de detecció: la icona desapareix en lloc de quedar-se aturada.
        # Es manté només el frame en què es veu l'últim punt del tram.
        return (point_index, None, None) if position < previous_frame + 1 else None
    return (point_index, following, next_frame)


def flight_source_label(flight: Flight) -> str:
    if flight.source_category == CategoryMessage.CAT021:
        return "ADS-B"
    if flight.source_category == CategoryMessage.CAT048:
        return "Radar"
    return "Desconegut"


def flight_source_visible(
    flight: Flight, show_adsb: bool, show_radar: bool
) -> bool:
    if flight.source_category == CategoryMessage.CAT021:
        return show_adsb
    if flight.source_category == CategoryMessage.CAT048:
        return show_radar
    return True


def flight_label(flight: Flight) -> str:
    return (
        f"{flight.callsign or 'Sense indicatiu'} · "
        f"{flight.target_id or flight.track_id}"
    )


def flight_label_track_ids(
    flights: list[tuple[Flight, list[TrackPoint]]],
    visible_ids: set[str] | None = None,
) -> set[str]:
    preferred_tracks: dict[str, tuple[int, str]] = {}
    for flight, history in flights:
        if not history or (
            visible_ids is not None and flight.track_id not in visible_ids
        ):
            continue

        identity = flight.target_id
        if not identity and flight.callsign:
            identity = f"callsign:{flight.callsign.strip().upper()}"
        identity = identity or flight.track_id
        priority = 0 if flight.source_category == CategoryMessage.CAT021 else 1
        current = preferred_tracks.get(identity)
        if current is None or priority < current[0]:
            preferred_tracks[identity] = (priority, flight.track_id)

    return {track_id for _, track_id in preferred_tracks.values()}


def format_utc(timestamp: float) -> str:
    seconds = int(timestamp) % 86_400
    hours, remainder = divmod(seconds, 3_600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d} UTC"


def flight_color(
    index: int,
    flight_count: int,
    source_category: CategoryMessage | None = None,
) -> QColor:
    if source_category == CategoryMessage.CAT048:
        return QColor("#007BFF")
    if source_category == CategoryMessage.CAT021:
        return QColor("#FF6D00")
    if flight_count <= len(COLORS):
        return QColor(COLORS[index])
    hue = round(index * 360 / flight_count) % 360
    return QColor.fromHsv(hue, 190, 210)
