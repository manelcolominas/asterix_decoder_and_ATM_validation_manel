from __future__ import annotations

import math
from bisect import bisect_right

from PySide6.QtGui import QColor

import bootstrap_path  # noqa: F401  (makes `main` importable)
from constants import COLORS
from flight import Flight, TrackPoint
from track_utils import track_points_discontinuous
from main import CategoryMessage, is_inside_region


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
