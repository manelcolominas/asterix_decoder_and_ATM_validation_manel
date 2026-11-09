from __future__ import annotations

from bisect import bisect_right
import math
import sys
import time
import zlib
from collections.abc import Callable
from collections import OrderedDict
from dataclasses import dataclass, replace
from pathlib import Path

from PySide6.QtCore import (
    QAbstractTableModel,
    QElapsedTimer,
    QModelIndex,
    QObject,
    QPointF,
    QRectF,
    QSettings,
    Qt,
    QTimer,
    QThread,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QBrush,
    QCloseEvent,
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPixmap,
    QPen,
    QResizeEvent,
    QShortcut,
    QTransform,
    QWheelEvent,
)
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtSvgWidgets import QGraphicsSvgItem
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QGraphicsEllipseItem,
    QGraphicsItem,
    QGraphicsItemGroup,
    QGraphicsPathItem,
    QGraphicsPixmapItem,
    QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSlider,
    QSplitter,
    QTabWidget,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from flight import Flight, TrackPoint, build_flights
from main import (
    AsterixMessage,
    CategoryMessage,
    CsvColumn,
    DataItemType,
    export_asterix_messages_csv,
    format_asterix_csv_row,
    get_item_values,
    get_asterix_csv_columns,
    get_asterix_csv_header_rows,
    is_inside_region,
    is_cat048_aircraft_report,
    is_cat048_fixed_transponder_report,
    is_cat048_mode_s_report,
    run_pipeline,
)
from project_logging import get_project_logger


COLORS = [
    "#00a6a6",
    "#e76f51",
    "#457b9d",
    "#9b5de5",
    "#f4a261",
    "#2a9d8f",
    "#e63946",
    "#6c757d",
]


MAX_TRACK_GAP_SECONDS = 120.0
MAX_TRACK_SPEED_METERS_PER_SECOND = 400.0
MAX_UNTIMED_TRACK_STEP_METERS = 1_000.0


simulation_logger = get_project_logger("simulation")

class AsterixDecodeWorker(QObject):
    succeeded = Signal(object, object, object, float)
    failed = Signal(str)
    finished = Signal()

    def __init__(self, file_paths: list[Path], filter_to_region: bool) -> None:
        super().__init__()
        self.file_paths = file_paths
        self.filter_to_region = filter_to_region

    @Slot()
    def run(self) -> None:
        start_time = time.perf_counter()
        try:
            messages: list[AsterixMessage] = []
            for file_path in self.file_paths:
                try:
                    messages.extend(run_pipeline(file_path, self.filter_to_region))
                except Exception as error:
                    raise RuntimeError(f"No s'ha pogut descodificar {file_path.name}: {error}") from error

            columns = get_asterix_csv_columns(messages)
            flights = build_flights(messages)
            elapsed_seconds = time.perf_counter() - start_time
            self.succeeded.emit(messages, flights, columns, elapsed_seconds)
        except Exception as error:
            self.failed.emit(str(error))
        finally:
            self.finished.emit()


class AsterixCsvWorker(QObject):
    succeeded = Signal(str)
    failed = Signal(str)
    finished = Signal()

    def __init__(self, messages: list[AsterixMessage], columns: list[CsvColumn], csv_path: Path) -> None:
        super().__init__()
        self.messages = messages
        self.columns = columns
        self.csv_path = csv_path

    @Slot()
    def run(self) -> None:
        try:
            export_asterix_messages_csv(self.messages, self.csv_path, self.columns)
            self.succeeded.emit(self.csv_path.name)
        except Exception as error:
            self.failed.emit(str(error))
        finally:
            self.finished.emit()


class AsterixMessagesTableModel(QAbstractTableModel):
    def __init__(self, messages: list[AsterixMessage], columns: list[CsvColumn], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.messages = messages
        self.columns = columns
        self.header_rows = get_asterix_csv_header_rows(self.columns)
        self._cached_message_row = -1
        self._cached_values: list[object] = []

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.messages) + len(self.header_rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.columns)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> str | None:
        if not index.isValid() or role != Qt.ItemDataRole.DisplayRole:
            return None

        if index.row() < len(self.header_rows):
            return self.header_rows[index.row()][index.column()]

        message_row = index.row() - len(self.header_rows)
        if message_row != self._cached_message_row:
            self._cached_values = format_asterix_csv_row(self.messages[message_row], self.columns)
            self._cached_message_row = message_row

        value = self._cached_values[index.column()]
        return "" if value is None else str(value)


def filter_asterix_messages(
    messages: list[AsterixMessage],
    categories: set[CategoryMessage],
    include_pure_blanc: bool,
    include_fixed_transponder: bool,
) -> list[AsterixMessage]:
    filter_report_type = include_pure_blanc or include_fixed_transponder
    filtered_messages = []

    for message in messages:
        if categories and message.category not in categories:
            continue

        records = message.records
        if filter_report_type:
            if message.category is not CategoryMessage.CAT048:
                continue

            records = []
            for record in message.records:
                report_descriptor = get_item_values(
                    record, DataItemType.I048_020.value
                )
                if report_descriptor is None:
                    continue

                report_type = report_descriptor.get("TYP")
                report_origin = report_descriptor.get("RAB")
                is_pure_blanc = is_cat048_aircraft_report(
                    report_type
                ) and not is_cat048_mode_s_report(report_type)
                is_fixed_transponder = is_cat048_fixed_transponder_report(
                    report_origin
                )
                if (include_pure_blanc and is_pure_blanc) or (
                    include_fixed_transponder and is_fixed_transponder
                ):
                    records.append(record)

        if records or not filter_report_type:
            filtered_messages.append(
                AsterixMessage(message.category, message.length, records)
            )

    return filtered_messages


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
        return QColor("#2563eb")
    if source_category == CategoryMessage.CAT021:
        return QColor("#f97316")
    if flight_count <= len(COLORS):
        return QColor(COLORS[index])
    hue = round(index * 360 / flight_count) % 360
    return QColor.fromHsv(hue, 190, 210)


EARTH_RADIUS_METERS = 6_378_137.0
MAX_MERCATOR_LATITUDE = 85.05112878
WORLD_HALF_WIDTH = math.pi * EARTH_RADIUS_METERS
WORLD_HALF_HEIGHT = EARTH_RADIUS_METERS * math.log(
    math.tan(math.pi / 4 + math.radians(MAX_MERCATOR_LATITUDE) / 2)
)
WORLD_IMAGERY_TILE_URL = (
    "https://server.arcgisonline.com/ArcGIS/rest/services/"
    "World_Imagery/MapServer/tile/{z}/{y}/{x}"
)
WORLD_IMAGERY_ATTRIBUTION = (
    "Imagery © Esri, Vantor, Earthstar Geographics, and the GIS User Community"
)
TILE_SIZE_PIXELS = 256
MAX_TILE_ZOOM = 19
TILE_CACHE_LIMIT = 256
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
        "Velocitat vertical: "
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


@dataclass
class FlightItems:
    trail: QGraphicsPathItem
    live_trail: QGraphicsPathItem
    marker_group: QGraphicsItemGroup
    marker: QGraphicsEllipseItem
    aircraft_icon: QGraphicsSvgItem
    label: QGraphicsSimpleTextItem
    history_signature: list[tuple[float | None, float, float]]
    color: QColor


class FlightMap(QGraphicsView):
    aircraftSelected = Signal(str)
    coordinateChanged = Signal(float, float)
    basemapStatusChanged = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.map_scene = QGraphicsScene(self)
        self.setScene(self.map_scene)
        self.setMinimumSize(500, 400)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setBackgroundBrush(QColor("#cfe5f2"))
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._flight_items: dict[str, FlightItems] = {}
        self._svg_renderers: dict[Path, QSvgRenderer] = {}
        self._satellite_mode = True
        self._tile_group = QGraphicsItemGroup()
        self._tile_group.setZValue(-10)
        self.map_scene.addItem(self._tile_group)
        self._tile_cache: OrderedDict[tuple[int, int, int], QPixmap] = OrderedDict()
        self._tile_items: dict[tuple[int, int, int], QGraphicsPixmapItem] = {}
        self._tile_requests: dict[QNetworkReply, tuple[int, int, int]] = {}
        self._desired_tiles: set[tuple[int, int, int]] = set()
        self._tile_errors: dict[tuple[int, int, int], str] = {}
        self._network = QNetworkAccessManager(self)
        self._tile_status = (f"{WORLD_IMAGERY_ATTRIBUTION} · Carregant imatges satel·litals...")
        self._selected_aircraft: str | None = None
        self._labels_visible = True
        self._label_track_ids: set[str] = set()
        # Les finestres pare gestionen l'arrossegament de fitxers.
        self.setAcceptDrops(False)
        self.viewport().setAcceptDrops(False)
        self.map_scene.setSceneRect(QRectF(-WORLD_HALF_WIDTH,-WORLD_HALF_HEIGHT,WORLD_HALF_WIDTH * 2,WORLD_HALF_HEIGHT * 2))
        self.fit_to_flights()

    @staticmethod
    def project(longitude: float, latitude: float) -> QPointF:
        latitude = max(-MAX_MERCATOR_LATITUDE, min(MAX_MERCATOR_LATITUDE, latitude))
        x = EARTH_RADIUS_METERS * math.radians(longitude)
        y = -EARTH_RADIUS_METERS * math.log(math.tan(math.pi / 4 + math.radians(latitude) / 2))
        return QPointF(x, y)

    def _refresh_satellite_tiles(self) -> None:
        if (not self._satellite_mode or not self.viewport().width() or not self.viewport().height()):
            return

        visible_rect = self.mapToScene(self.viewport().rect()).boundingRect()
        scale = max(abs(self.transform().m11()), 1e-12)
        zoom = min(
            MAX_TILE_ZOOM,
            max(
                0,
                round(
                    math.log2(
                        2 * WORLD_HALF_WIDTH * scale / TILE_SIZE_PIXELS
                    )
                ),
            ),
        )
        tile_count = 1 << zoom
        tile_size = 2 * WORLD_HALF_WIDTH / tile_count
        min_x = max(
            0,
            math.floor((visible_rect.left() + WORLD_HALF_WIDTH) / tile_size) - 1,
        )
        max_x = min(
            tile_count - 1,
            math.floor((visible_rect.right() + WORLD_HALF_WIDTH) / tile_size) + 1,
        )
        min_y = max(
            0,
            math.floor((visible_rect.top() + WORLD_HALF_HEIGHT) / tile_size) - 1,
        )
        max_y = min(
            tile_count - 1,
            math.floor((visible_rect.bottom() + WORLD_HALF_HEIGHT) / tile_size) + 1,
        )

        desired_tiles = {
            (zoom, tile_x, tile_y)
            for tile_x in range(min_x, max_x + 1)
            for tile_y in range(min_y, max_y + 1)
        }
        self._desired_tiles = desired_tiles

        for key in self._tile_items.keys() - desired_tiles:
            self._tile_group.removeFromGroup(self._tile_items.pop(key))

        for key in desired_tiles:
            if key in self._tile_items:
                continue
            pixmap = self._tile_cache.get(key)
            if pixmap is not None:
                self._tile_cache.move_to_end(key)
                self._add_tile_item(key, pixmap)
            elif (
                key not in self._tile_requests.values()
                and key not in self._tile_errors
            ):
                self._request_tile(key)
        self._update_tile_status()

    def _request_tile(self, key: tuple[int, int, int]) -> None:
        zoom, tile_x, tile_y = key
        url = WORLD_IMAGERY_TILE_URL.format(z=zoom, x=tile_x, y=tile_y)
        request = QNetworkRequest(QUrl(url))
        request.setHeader(
            QNetworkRequest.KnownHeaders.UserAgentHeader,
            "ASTERIX-Decoder-ATM-Validation/1.0",
        )
        reply = self._network.get(request)
        self._tile_requests[reply] = key
        reply.finished.connect(lambda reply=reply: self._finish_tile_request(reply))

    def _update_tile_status(self) -> None:
        if not self._satellite_mode:
            return
        errors = [
            error
            for key, error in self._tile_errors.items()
            if key in self._desired_tiles
        ]
        if errors:
            self._tile_status = (
                f"{WORLD_IMAGERY_ATTRIBUTION} · No s'han pogut carregar "
                f"alguns tiles: {errors[0]}"
            )
        elif any(key not in self._tile_cache for key in self._desired_tiles):
            self._tile_status = (
                f"{WORLD_IMAGERY_ATTRIBUTION} · Carregant imatges satel·litals..."
            )
        else:
            self._tile_status = WORLD_IMAGERY_ATTRIBUTION
        self.basemapStatusChanged.emit(self._tile_status)

    def _finish_tile_request(self, reply: QNetworkReply) -> None:
        key = self._tile_requests.pop(reply, None)
        if key is None:
            reply.deleteLater()
            return

        status = reply.attribute(
            QNetworkRequest.Attribute.HttpStatusCodeAttribute
        )
        if reply.error() != QNetworkReply.NetworkError.NoError:
            self._tile_errors[key] = (
                f"HTTP {status}" if status else reply.errorString()
            )
            self._update_tile_status()
            reply.deleteLater()
            return

        pixmap = QPixmap()
        if not pixmap.loadFromData(reply.readAll()):
            self._tile_errors[key] = "el proveïdor ha retornat una imatge no vàlida"
            self._update_tile_status()
            reply.deleteLater()
            return

        self._tile_errors.pop(key, None)
        self._tile_cache[key] = pixmap
        self._tile_cache.move_to_end(key)
        while len(self._tile_cache) > TILE_CACHE_LIMIT:
            self._tile_cache.popitem(last=False)
        if self._satellite_mode and key in self._desired_tiles:
            self._add_tile_item(key, pixmap)
        self._update_tile_status()
        reply.deleteLater()

    def _add_tile_item(self, key: tuple[int, int, int], pixmap: QPixmap) -> None:
        zoom, tile_x, tile_y = key
        tile_size = 2 * WORLD_HALF_WIDTH / (1 << zoom)
        tile_item = QGraphicsPixmapItem(pixmap)
        tile_item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        tile_item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        tile_item.setTransform(
            QTransform.fromScale(
                tile_size / pixmap.width(),
                tile_size / pixmap.height(),
            )
        )
        tile_item.setPos(
            -WORLD_HALF_WIDTH + tile_x * tile_size,
            -WORLD_HALF_HEIGHT + tile_y * tile_size,
        )
        self._tile_group.addToGroup(tile_item)
        self._tile_items[key] = tile_item

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if hasattr(self, "_satellite_mode"):
            self._refresh_satellite_tiles()

    def scrollContentsBy(self, dx: int, dy: int) -> None:
        super().scrollContentsBy(dx, dy)
        self._refresh_satellite_tiles()

    @staticmethod
    def _current_position(flight: Flight, history: list[TrackPoint]) -> TrackPoint:
        current = flight.position
        if (
            current is None
            or not math.isfinite(current.latitude)
            or not math.isfinite(current.longitude)
            or not -90 <= current.latitude <= 90
            or not -180 <= current.longitude <= 180
        ):
            return history[-1]
        return current

    def create_flight_items(self, flight: Flight, history: list[TrackPoint], color: QColor, playback: bool) -> FlightItems:
        path = make_track_path(history, self.project)
        trail_pen = QPen(color, 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        trail_pen.setCosmetic(True)
        trail = self.map_scene.addPath(path, trail_pen)
        trail.setZValue(1)
        live_trail = self.map_scene.addPath(QPainterPath(), trail_pen)
        live_trail.setZValue(1.1)

        marker_group = QGraphicsItemGroup()
        marker_group.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
        marker_group.setZValue(3)
        marker = QGraphicsEllipseItem(-6, -6, 12, 12, marker_group)
        marker.setBrush(QBrush(color))
        marker.setPen(QPen(QColor("#ffffff"), 1.5))
        if flight.source_category == CategoryMessage.CAT048:
            marker.setPos(-4, 0)
        elif flight.source_category == CategoryMessage.CAT021:
            marker.setPos(4, 0)
        svg_path = aircraft_svg_path(flight)
        renderer = self._svg_renderers.get(svg_path)
        if renderer is None:
            renderer = QSvgRenderer(str(svg_path))
            if not renderer.isValid():
                raise ValueError(f"No s'ha pogut carregar la icona d'avió: {svg_path}")
            self._svg_renderers[svg_path] = renderer
        aircraft_icon = QGraphicsSvgItem(marker_group)
        aircraft_icon.setSharedRenderer(renderer)
        icon_bounds = aircraft_icon.boundingRect()
        if icon_bounds.isEmpty():
            raise ValueError(f"La icona d'avió no té dimensions vàlides: {svg_path}")
        # Mida de l'avió
        icon_scale = 45 / icon_bounds.height()
        aircraft_icon.setScale(icon_scale)
        aircraft_icon.setTransformOriginPoint(icon_bounds.center())
        aircraft_icon.setPos(
            -icon_bounds.center().x(),
            -icon_bounds.center().y(),
        )
        label = QGraphicsSimpleTextItem(marker_group)
        label.setBrush(QBrush(QColor("#FFFFFF")))
        label.setFont(QFont("Arial", 9, QFont.Weight.DemiBold))
        label.setPos(9, -9)
        label.setVisible(self._labels_visible)
        self.map_scene.addItem(marker_group)

        items = FlightItems(
            trail=trail,
            live_trail=live_trail,
            marker_group=marker_group,
            marker=marker,
            aircraft_icon=aircraft_icon,
            label=label,
            history_signature=track_signature(history),
            color=color,
        )
        self.update_flight_items(items, flight, history, playback)
        return items

    def update_flight_items(self, items: FlightItems, flight: Flight, history: list[TrackPoint], playback: bool) -> None:
        current = history[-1] if playback else self._current_position(flight, history)
        items.marker_group.setPos(self.project(current.longitude, current.latitude))
        heading = track_heading(history)
        if heading is not None:
            items.aircraft_icon.setRotation(heading)
        items.label.setText(flight_label(flight))
        details = [flight_label(flight)]
        if current.altitude is not None:
            details.append(f"Altitud: {round(current.altitude)} ft")
        fallback_motion = (
            estimate_track_motion(history[-2], history[-1])
            if len(history) >= 2
            else None
        )
        details.extend(motion_detail_lines(current, fallback_motion))
        details.append(f"{current.latitude:.5f}°, {current.longitude:.5f}°")
        items.marker_group.setToolTip("\n".join(details))
        items.marker_group.setData(0, flight.track_id)
        items.trail.setData(0, flight.track_id)
        items.live_trail.setData(0, flight.track_id)
        items.marker.setPen(
            QPen(
                QColor("#facc15") if flight.track_id == self._selected_aircraft else QColor("#ffffff"),
                3 if flight.track_id == self._selected_aircraft else 1.5,
            )
        )

    def set_flights(self,flights: list[tuple[Flight, list[TrackPoint]]], visible_ids: set[str] | None = None, fit: bool = False,playback: bool = False) -> None:
        self._label_track_ids = flight_label_track_ids(flights, visible_ids)
        flight_ids = {flight.track_id for flight, _ in flights}
        for removed_id in self._flight_items.keys() - flight_ids:
            items = self._flight_items.pop(removed_id)
            self.map_scene.removeItem(items.trail)
            self.map_scene.removeItem(items.live_trail)
            self.map_scene.removeItem(items.marker_group)

        for index, (flight, history) in enumerate(flights):
            track_id = flight.track_id
            items = self._flight_items.get(track_id)
            if not history:
                if items is not None:
                    items.trail.setVisible(False)
                    items.live_trail.setVisible(False)
                    items.marker_group.setVisible(False)
                continue
            color = flight_color(index, len(flights), flight.source_category)
            if items is None or items.color != color:
                if items is not None:
                    self.map_scene.removeItem(items.trail)
                    self.map_scene.removeItem(items.live_trail)
                    self.map_scene.removeItem(items.marker_group)
                items = self.create_flight_items(
                    flight,
                    history,
                    color,
                    playback,
                )
                self._flight_items[track_id] = items
            elif playback and len(history) >= len(items.history_signature):
                if len(history) > len(items.history_signature):
                    new_points = history[len(items.history_signature) :]
                    path = items.trail.path()
                    append_track_points(
                        path,
                        items.history_signature[-1]
                        if items.history_signature
                        else None,
                        new_points,
                        self.project,
                    )
                    items.history_signature.extend(track_signature(new_points))
                    items.trail.setPath(path)
            else:
                signature = track_signature(history)
                if items.history_signature != signature:
                    path = make_track_path(history, self.project)
                    items.history_signature = signature
                    items.trail.setPath(path)
            self.update_flight_items(items, flight, history, playback)
            visible = visible_ids is None or track_id in visible_ids
            items.trail.setVisible(visible)
            items.live_trail.setVisible(visible)
            items.marker_group.setVisible(visible)
            items.label.setVisible(
                self._labels_visible and track_id in self._label_track_ids
            )

        if self._selected_aircraft not in flight_ids:
            self._selected_aircraft = None
        if fit:
            self.fit_to_flights(visible_ids)

    def select_aircraft(self, track_id: str | None) -> None:
        self._selected_aircraft = track_id
        for flight_id, items in self._flight_items.items():
            selected = flight_id == track_id
            items.marker.setPen(
                QPen(QColor("#facc15") if selected else QColor("#ffffff"), 3 if selected else 1.5)
            )

    @property
    def selected_aircraft(self) -> str | None:
        return self._selected_aircraft

    def set_labels_visible(self, visible: bool) -> None:
        self._labels_visible = visible
        for track_id, items in self._flight_items.items():
            items.label.setVisible(
                visible and track_id in self._label_track_ids
            )

    def center_on_aircraft(self, track_id: str) -> bool:
        items = self._flight_items.get(track_id)
        if items is None or not items.marker_group.isVisible():
            return False
        # Si el zoom és massa llunyà, apropa fins a un nivell on es vegi l'entorn.
        minimum_scale = 0.005
        current_scale = self.transform().m11()
        if current_scale < minimum_scale:
            factor = minimum_scale / current_scale
            self.scale(factor, factor)
        self.centerOn(items.marker_group.pos())
        self._refresh_satellite_tiles()
        return True

    def update_playback_positions(
        self,
        positions: dict[str, tuple[TrackPoint, float | None]],
    ) -> None:
        for track_id, items in self._flight_items.items():
            if track_id not in positions:
                items.trail.setVisible(False)
                items.live_trail.setVisible(False)
                items.marker_group.setVisible(False)

        for track_id, (point, heading) in positions.items():
            items = self._flight_items.get(track_id)
            if items is None or not items.marker_group.isVisible():
                continue
            live_path = QPainterPath()
            if items.history_signature:
                timestamp, longitude, latitude = items.history_signature[-1]
                previous = TrackPoint(
                    timestamp=timestamp,
                    longitude=longitude,
                    latitude=latitude,
                )
                if not track_points_discontinuous(previous, point):
                    live_path.moveTo(self.project(longitude, latitude))
                    live_path.lineTo(
                        self.project(point.longitude, point.latitude)
                    )
            items.live_trail.setPath(live_path)
            items.marker_group.setPos(self.project(point.longitude, point.latitude))
            if heading is not None:
                items.aircraft_icon.setRotation(heading)
            details = [items.label.text()]
            if point.altitude is not None:
                details.append(f"Altitud: {round(point.altitude)} ft")
            details.extend(
                motion_detail_lines(point, (None, heading, None))
            )
            details.append(f"{point.latitude:.5f}°, {point.longitude:.5f}°")
            items.marker_group.setToolTip("\n".join(details))

    def fit_to_flights(self, visible_ids: set[str] | None = None, history_points: list[TrackPoint] | None = None) -> None:
        points = (
            [(point.longitude, point.latitude) for point in history_points]
            if history_points is not None
            else [
                (longitude, latitude)
                for track_id, items in self._flight_items.items()
                if visible_ids is None or track_id in visible_ids
                for _, longitude, latitude in items.history_signature
            ]
        )
        if points:
            projected = [
                self.project(longitude, latitude)
                for longitude, latitude in points
            ]
            min_x = min(point.x() for point in projected)
            max_x = max(point.x() for point in projected)
            min_y = min(point.y() for point in projected)
            max_y = max(point.y() for point in projected)
            rect = QRectF(
                min_x,
                min_y,
                max(max_x - min_x, 20_000),
                max(max_y - min_y, 20_000),
            )
            horizontal_margin = max(rect.width() * 0.12, 20_000)
            vertical_margin = max(rect.height() * 0.12, 20_000)
            rect.adjust(
                -horizontal_margin,
                -vertical_margin,
                horizontal_margin,
                vertical_margin,
            )
        else:
            north_west = self.project(-12, 48)
            south_east = self.project(15, 34)
            rect = QRectF(north_west, south_east).normalized()
        self.fitInView(rect, Qt.AspectRatioMode.KeepAspectRatio)
        self._refresh_satellite_tiles()

    def zoom_in(self) -> None:
        self._zoom(1.25)

    def zoom_out(self) -> None:
        self._zoom(0.8)

    def _zoom(self, factor: float) -> None:
        current_scale = self.transform().m11()
        if (factor > 1 and current_scale >= 0.05) or (factor < 1 and current_scale <= 0.000002):
            return
        self.scale(factor, factor)
        self._refresh_satellite_tiles()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            item = self.itemAt(event.position().toPoint())
            while item is not None and item.data(0) is None:
                item = item.parentItem()
            if item is not None:
                track_id = item.data(0)
                if isinstance(track_id, str):
                    self.select_aircraft(track_id)
                    self.aircraftSelected.emit(track_id)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        point = self.mapToScene(event.position().toPoint())
        longitude = math.degrees(point.x() / EARTH_RADIUS_METERS)
        mercator_y = max(
            -math.pi,
            min(math.pi, -point.y() / EARTH_RADIUS_METERS),
        )
        latitude = math.degrees(2 * math.atan(math.exp(mercator_y)) - math.pi / 2)
        self.coordinateChanged.emit(latitude, longitude)
        super().mouseMoveEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta().y()
        if delta == 0:
            super().wheelEvent(event)
            return
        factor = 1.25 if delta > 0 else 0.8
        self._zoom(factor)
        event.accept()


class FlightWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Seguiment de vols ASTERIX")
        self.resize(1440, 900)

        self.flights_with_history: list[tuple[Flight, list[TrackPoint]]] = []
        self.asterix_messages: list[AsterixMessage] = []
        self.asterix_columns: list[CsvColumn] = []
        self._selected_file_names: list[str] = []
        self._filter_to_region = False
        self._decode_thread: QThread | None = None
        self._decode_worker: AsterixDecodeWorker | None = None
        self._csv_thread: QThread | None = None
        self._csv_worker: AsterixCsvWorker | None = None
        self.flight_by_id: dict[str, tuple[Flight, list[TrackPoint]]] = {}
        self.playback_points: dict[str, list[tuple[int, TrackPoint]]] = {}
        self.playback_frame_indices: dict[str, list[int]] = {}
        self.timeline_timestamps: list[float | None] = []
        self.current_frame = 0

        ###### DEBUG FLIGHTS
        self._debug_track_ids = {
            "icao:4CA739:CAT021",
            "icao:4D2242:CAT021",
            "icao:4D2265:CAT021",
        }
        self._debug_last_frame = None
        #####

        self.playback_position = 0.0
        self.playback_start_position = 0.0
        self.playback_speed = 1
        self.playback_clock = QElapsedTimer()
        self.simulation_end_frame: int | None = None
        self.simulation_duration_seconds = 14_400
        self.playback_speed_options = (
            ("1×", 1),
            ("10×", 10),
            ("20×", 20),
            ("90×", 90),
            ("180×", 180),
            ("360×", 360),
        )
        self.total_flights = 0
        self._current_positions: dict[str, tuple[TrackPoint, float | None]] = {}
        self._flight_visibility: dict[str, bool] = {}
        self._settings = QSettings("ASTERIX", "FlightTracker")
        self.setAcceptDrops(True)
        self.playback_timer = QTimer(self)
        self.playback_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.playback_timer.setInterval(16)
        self.playback_timer.timeout.connect(self.advance_frame)

        central_widget = QWidget()
        layout = QHBoxLayout(central_widget)
        layout.setContentsMargins(0, 0, 0, 0)

        sidebar = QWidget()
        sidebar.setMinimumWidth(280)
        sidebar_layout = QVBoxLayout(sidebar)

        title = QLabel("Seguiment de vols ASTERIX")
        title.setStyleSheet("font-size: 20px; font-weight: 600;")
        sidebar_layout.addWidget(title)
        aircraft_note = QLabel(
            "Tria o arrossega fitxers ASTERIX a la finestra. La companyia "
            "s'infereix de l'indicatiu quan es reconeix. El model de l'avió "
            "és només visual: aquestes dades no l'identifiquen. En CAT048 "
            "només es mostren informes amb resposta SSR/Mode S."
        )
        aircraft_note.setWordWrap(True)
        sidebar_layout.addWidget(aircraft_note)

        self.choose_file_button = QPushButton("Tria fitxers per descodificar…")
        self.choose_file_button.setToolTip(
            "Ctrl+O · També pots arrossegar fitxers a la finestra"
        )
        self.choose_file_button.clicked.connect(self.choose_file)
        sidebar_layout.addWidget(self.choose_file_button)
        self.selected_file_label = QLabel("Cap fitxer seleccionat")
        self.selected_file_label.setWordWrap(True)
        sidebar_layout.addWidget(self.selected_file_label)
        self.busy_bar = QProgressBar()
        self.busy_bar.setRange(0, 0)
        self.busy_bar.setTextVisible(False)
        self.busy_bar.setMaximumHeight(8)
        self.busy_bar.hide()
        sidebar_layout.addWidget(self.busy_bar)
        self.position_count = QLabel()
        sidebar_layout.addWidget(self.position_count)

        self.flight_filter = QLineEdit()
        self.flight_filter.setPlaceholderText("Cerca per indicatiu o ICAO…  (Ctrl+F)")
        self.flight_filter.setClearButtonEnabled(True)
        self.flight_filter.setAcceptDrops(False)
        self.flight_filter.textChanged.connect(self.apply_flight_filter)
        sidebar_layout.addWidget(self.flight_filter)

        self.flight_list = QListWidget()
        self.flight_list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.flight_list.setToolTip(
            "Marca o desmarca els vols que vols veure al mapa.\n"
            "Doble clic per centrar el mapa sobre el vol."
        )
        self.flight_list.itemChanged.connect(self.update_map)
        self.flight_list.currentItemChanged.connect(self.select_map_flight)
        self.flight_list.itemDoubleClicked.connect(self.center_on_list_item)
        sidebar_layout.addWidget(self.flight_list, 1)

        selection_row = QHBoxLayout()
        self.select_all_button = QPushButton("Marca els visibles")
        self.select_all_button.setToolTip(
            "Marca tots els vols de la llista (respecta el filtre de cerca)"
        )
        self.select_all_button.clicked.connect(self.select_all_flights)
        selection_row.addWidget(self.select_all_button)
        self.clear_selection_button = QPushButton("Desmarca els visibles")
        self.clear_selection_button.setToolTip(
            "Desmarca tots els vols de la llista (respecta el filtre de cerca)"
        )
        self.clear_selection_button.clicked.connect(self.clear_selection)
        selection_row.addWidget(self.clear_selection_button)
        sidebar_layout.addLayout(selection_row)

        self.details_label = QLabel()
        self.details_label.setWordWrap(True)
        self.details_label.setTextFormat(Qt.TextFormat.PlainText)
        self.details_label.setStyleSheet(
            "padding: 6px; border: 1px solid palette(mid); border-radius: 4px;"
        )
        sidebar_layout.addWidget(self.details_label)

        self.show_messages_button = QPushButton("Mostra missatges ASTERIX")
        self.show_messages_button.setEnabled(False)
        self.show_messages_button.clicked.connect(self.show_asterix_messages)
        sidebar_layout.addWidget(self.show_messages_button)

        self.metrics = QLabel()
        self.metrics.setStyleSheet("font-size: 14px; line-height: 1.5;")
        sidebar_layout.addWidget(self.metrics)

        self.map_view = FlightMap()
        self.map_view.aircraftSelected.connect(self.select_list_flight)
        self.map_view.coordinateChanged.connect(self.show_coordinates)
        self.basemap_status_label = QLabel(
            f"{WORLD_IMAGERY_ATTRIBUTION} · Carregant imatges satel·litals..."
        )
        self.basemap_status_label.setStyleSheet("font-size: 10px;")
        self.map_view.basemapStatusChanged.connect(self.basemap_status_label.setText)
        map_panel = QWidget()
        map_layout = QVBoxLayout(map_panel)
        controls = QHBoxLayout()
        zoom_in = QPushButton("Apropa")
        zoom_in.setToolTip("+")
        zoom_in.clicked.connect(self.map_view.zoom_in)
        controls.addWidget(zoom_in)
        zoom_out = QPushButton("Allunya")
        zoom_out.setToolTip("-")
        zoom_out.clicked.connect(self.map_view.zoom_out)
        controls.addWidget(zoom_out)
        fit_map = QPushButton("Ajusta als vols")
        fit_map.setToolTip("F")
        fit_map.clicked.connect(self.fit_map)
        controls.addWidget(fit_map)
        self.labels_checkbox = QCheckBox("Mostra etiquetes")
        self.labels_checkbox.setChecked(True)
        self.labels_checkbox.toggled.connect(self.map_view.set_labels_visible)
        controls.addWidget(self.labels_checkbox)
        self.radar_checkbox = QCheckBox("Radar")
        self.radar_checkbox.setChecked(True)
        self.radar_checkbox.setToolTip(
            "Mostra o amaga els vols detectats pel radar"
        )
        self.radar_checkbox.toggled.connect(self.update_map)
        controls.addWidget(self.radar_checkbox)
        self.adsb_checkbox = QCheckBox("ADS-B")
        self.adsb_checkbox.setChecked(True)
        self.adsb_checkbox.setToolTip(
            "Mostra o amaga els vols rebuts per ADS-B"
        )
        self.adsb_checkbox.toggled.connect(self.update_map)
        controls.addWidget(self.adsb_checkbox)
        controls.addStretch(1)
        source_legend = QLabel(
            '<span style="color:#2563eb">● Radar</span>&nbsp;&nbsp;'
            '<span style="color:#f97316">● ADS-B</span>'
        )
        source_legend.setTextFormat(Qt.TextFormat.RichText)
        controls.addWidget(source_legend)
        map_layout.addLayout(controls)
        map_layout.addWidget(self.map_view, 1)

        playback_controls = QHBoxLayout()
        self.previous_frame_button = QPushButton("<<")
        self.previous_frame_button.setToolTip(
            "Enrere 10 s (←) · Maj: 1 min · Ctrl: 5 min"
        )
        self.previous_frame_button.clicked.connect(self.step_backward)
        playback_controls.addWidget(self.previous_frame_button)
        self.play_button = QPushButton("▶ Reprodueix")
        self.play_button.setToolTip("Espai")
        self.play_button.setMinimumWidth(120)
        self.play_button.clicked.connect(self.toggle_playback)
        playback_controls.addWidget(self.play_button)
        self.reset_playback_button = QPushButton("Reinicia")
        self.reset_playback_button.setToolTip(
            "Atura la simulació i torna al primer fotograma"
        )
        self.reset_playback_button.clicked.connect(self.reset_playback)
        playback_controls.addWidget(self.reset_playback_button)
        self.next_frame_button = QPushButton(">>")
        self.next_frame_button.setToolTip(
            "Endavant 10 s (→) · Maj: 1 min · Ctrl: 5 min"
        )
        self.next_frame_button.clicked.connect(self.step_forward)
        playback_controls.addWidget(self.next_frame_button)
        playback_controls.addWidget(QLabel("Velocitat:"))
        self.playback_speed_combo = QComboBox()
        for label, _speed in self.playback_speed_options:
            self.playback_speed_combo.addItem(label)
        self.playback_speed_combo.setCurrentIndex(0)
        self.playback_speed_combo.currentIndexChanged.connect(
            self.set_playback_speed
        )
        self.set_playback_speed(self.playback_speed_combo.currentIndex())
        playback_controls.addWidget(self.playback_speed_combo)
        self.timeline_slider = QSlider(Qt.Orientation.Horizontal)
        self.timeline_slider.setRange(0, 0)
        self.timeline_slider.valueChanged.connect(self.set_playback_frame)
        playback_controls.addWidget(self.timeline_slider, 1)
        self.timeline_label = QLabel("Sense dades de reproducció")
        self.timeline_label.setMinimumWidth(190)
        playback_controls.addWidget(self.timeline_label)
        map_layout.addLayout(playback_controls)

        self.content_tabs = QTabWidget()
        self.content_tabs.addTab(map_panel, "Mapa")

        messages_panel = QWidget()
        messages_layout = QVBoxLayout(messages_panel)
        filters_layout = QHBoxLayout()
        filters_layout.addWidget(
            QLabel("Categoria ASTERIX (cap selecció: totes):")
        )
        self.asterix_category_filters = {
            category: QCheckBox(category.name)
            for category in (CategoryMessage.CAT021, CategoryMessage.CAT048)
        }
        for checkbox in self.asterix_category_filters.values():
            checkbox.toggled.connect(self._refresh_asterix_messages_view)
            filters_layout.addWidget(checkbox)

        filters_layout.addWidget(
            QLabel("Tipus d'objectiu (cap selecció: tots):")
        )
        self.asterix_report_type_filters = {
            "pure_blanc": QCheckBox("Blanc pur"),
            "fixed_transponder": QCheckBox("Transponder fix"),
        }
        for checkbox in self.asterix_report_type_filters.values():
            checkbox.toggled.connect(self._refresh_asterix_messages_view)
            filters_layout.addWidget(checkbox)
        filters_layout.addStretch(1)
        self.export_csv_button = QPushButton("Exporta missatges CSV…")
        self.export_csv_button.setToolTip("Ctrl+E")
        self.export_csv_button.setEnabled(False)
        self.export_csv_button.clicked.connect(self.export_csv)
        filters_layout.addWidget(self.export_csv_button)
        messages_layout.addLayout(filters_layout)

        self.asterix_messages_count = QLabel()
        messages_layout.addWidget(self.asterix_messages_count)
        self.asterix_table = QTableView()
        self.asterix_table.verticalHeader().hide()
        self.asterix_table.setAlternatingRowColors(True)
        self.asterix_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Interactive
        )
        self.asterix_table.horizontalHeader().setDefaultSectionSize(140)
        messages_layout.addWidget(self.asterix_table)
        self.asterix_table_model: AsterixMessagesTableModel | None = None
        self._refresh_asterix_messages_view()
        self.content_tabs.addTab(messages_panel, "Missatges ASTERIX")

        # Barra d'estat: coordenades a l'esquerra, atribució del mapa a la dreta.
        self.coordinates_label = QLabel(
            "Arrossega per desplaçar · Roda del ratolí per fer zoom · "
            "Doble clic a un vol de la llista per centrar-lo"
        )
        self.statusBar().addWidget(self.coordinates_label, 1)
        self.statusBar().addPermanentWidget(self.basemap_status_label)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(sidebar)
        splitter.addWidget(self.content_tabs)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setChildrenCollapsible(False)
        splitter.setSizes([340, 1100])
        layout.addWidget(splitter)
        self.setCentralWidget(central_widget)

        self._setup_shortcuts()
        self.set_flights([])

    def _setup_shortcuts(self) -> None:
        bindings = (
            ("Ctrl+O", self.choose_file),
            ("Ctrl+E", self.export_csv),
            ("Ctrl+F", self.focus_flight_filter),
            ("Space", self.toggle_playback),
            ("Left", self.step_backward),
            ("Shift+Left", self.step_backward),
            ("Ctrl+Left", self.step_backward),
            ("Right", self.step_forward),
            ("Shift+Right", self.step_forward),
            ("Ctrl+Right", self.step_forward),
            ("+", self.map_view.zoom_in),
            ("=", self.map_view.zoom_in),
            ("-", self.map_view.zoom_out),
            ("F", self.fit_map),
        )
        for key, slot in bindings:
            QShortcut(QKeySequence(key), self).activated.connect(slot)

    def focus_flight_filter(self) -> None:
        self.flight_filter.setFocus()
        self.flight_filter.selectAll()

    def _is_busy(self) -> bool:
        return self._decode_thread is not None or self._csv_thread is not None

    def _set_busy(self, busy: bool) -> None:
        self.choose_file_button.setEnabled(not busy)
        self.busy_bar.setVisible(busy)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls() and not self._is_busy():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        paths = [
            url.toLocalFile()
            for url in event.mimeData().urls()
            if url.isLocalFile()
        ]
        if not paths:
            super().dropEvent(event)
            return
        event.acceptProposedAction()
        self.load_files(paths)

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._is_busy():
            QMessageBox.information(
                self,
                "Operació en curs",
                "Espera que acabi la descodificació o l'exportació abans de "
                "tancar l'aplicació.",
            )
            event.ignore()
            return
        super().closeEvent(event)

    def choose_file(self) -> None:
        if self._is_busy():
            return

        file_names, _ = QFileDialog.getOpenFileNames(
            self,
            "Tria un o més fitxers ASTERIX",
            self._settings.value("last_dir", "", type=str),
            "Fitxers ASTERIX (*.ast);;Tots els fitxers (*)",
        )
        if not file_names:
            return
        self._settings.setValue("last_dir", str(Path(file_names[0]).parent))
        self.load_files(file_names)

    def load_files(self, file_names: list[str]) -> None:
        if self._is_busy():
            return

        question = QMessageBox(self)
        question.setIcon(QMessageBox.Icon.Question)
        question.setWindowTitle("Opcions de descodificació")
        question.setText(
            "Vols descodificar tots els missatges ASTERIX o només els dels "
            "avions mentre són dins la regió desitjada (40,9°–41,7° N, "
            "1,5°–2,6° E)? Els missatges se saltaran quan surtin de la regió "
            "i es reprendran quan hi tornin a entrar."
        )
        all_messages_button = question.addButton(
            "Tots els missatges", QMessageBox.ButtonRole.YesRole
        )
        region_button = question.addButton(
            "Només avions dins la regió", QMessageBox.ButtonRole.NoRole
        )
        question.addButton("Cancel·la", QMessageBox.ButtonRole.RejectRole)
        question.exec()
        if question.clickedButton() not in (all_messages_button, region_button):
            return
        filter_to_region = question.clickedButton() is region_button
        self._filter_to_region = filter_to_region

        file_paths = [Path(file_name) for file_name in file_names]
        self._selected_file_names = [path.name for path in file_paths]
        self.selected_file_label.setText(
            f"Descodificant {len(file_paths)} fitxer(s): "
            + ", ".join(self._selected_file_names)
        )
        self.asterix_messages = []
        self.asterix_columns = []
        self._refresh_asterix_messages_view()
        self.show_messages_button.setEnabled(False)
        self.export_csv_button.setEnabled(False)
        self.set_flights([])
        if self._filter_to_region:
            self.position_count.setText(
                "Descodificant missatges ASTERIX de la regió..."
            )
        else:
            self.position_count.setText("Descodificant missatges ASTERIX...")
        self._set_busy(True)

        thread = QThread(self)
        worker = AsterixDecodeWorker(file_paths, filter_to_region)
        worker.moveToThread(thread)
        worker.succeeded.connect(self._on_decode_success)
        worker.failed.connect(self._on_decode_failure)
        worker.finished.connect(thread.quit)
        thread.started.connect(worker.run)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_decode_thread_finished)
        thread.finished.connect(thread.deleteLater)
        self._decode_thread = thread
        self._decode_worker = worker
        thread.start()

    @Slot(object, object, object, float)
    def _on_decode_success(
        self,
        messages: list[AsterixMessage],
        flights: list[Flight],
        columns: list[CsvColumn],
        elapsed_seconds: float,
    ) -> None:
        self.asterix_messages = messages
        self.asterix_columns = columns
        self._refresh_asterix_messages_view()
        self.selected_file_label.setText(", ".join(self._selected_file_names))
        self.show_messages_button.setEnabled(bool(messages))
        self.set_flights(flights)
        self.position_count.setText(
            f"Missatges descodificats: {len(messages)}\n"
            f"Vols amb posició: {len(self.flights_with_history)}"
        )
        if not messages:
            if self._filter_to_region:
                self.position_count.setText(
                    "No s'han trobat avions amb missatges dins la regió "
                    "desitjada als fitxers seleccionats."
                )
            else:
                self.position_count.setText(
                    "No s'han trobat missatges ASTERIX als fitxers seleccionats."
                )
        QMessageBox.information(
            self,
            "Descodificació completada",
            f"Temps de descodificació: {elapsed_seconds:.3f} segons\n"
            f"Missatges descodificats: {len(messages)}",
        )

    @Slot(str)
    def _on_decode_failure(self, error: str) -> None:
        self.position_count.setText("No s'han pogut descodificar els fitxers.")
        QMessageBox.critical(
            self,
            "Error en descodificar els fitxers",
            error,
        )

    @Slot()
    def _on_decode_thread_finished(self) -> None:
        self._decode_thread = None
        self._decode_worker = None
        self._set_busy(False)

    def show_asterix_messages(self) -> None:
        if not self.asterix_messages or not self.asterix_columns:
            return

        self.content_tabs.setCurrentIndex(1)

    def _refresh_asterix_messages_view(self) -> None:
        messages = self._filtered_asterix_messages()
        self.asterix_messages_count.setText(
            f"Missatges mostrats: {len(messages)} / {len(self.asterix_messages)}"
        )
        model = AsterixMessagesTableModel(
            messages, self.asterix_columns, self.asterix_table
        )
        self.asterix_table.setModel(model)
        if self.asterix_table_model is not None:
            self.asterix_table_model.deleteLater()
        self.asterix_table_model = model
        self.export_csv_button.setEnabled(
            bool(messages) and self._csv_thread is None
        )

    def _filtered_asterix_messages(self) -> list[AsterixMessage]:
        categories = {
            category
            for category, checkbox in self.asterix_category_filters.items()
            if checkbox.isChecked()
        }
        return filter_asterix_messages(
            self.asterix_messages,
            categories,
            self.asterix_report_type_filters["pure_blanc"].isChecked(),
            self.asterix_report_type_filters["fixed_transponder"].isChecked(),
        )

    def export_csv(self) -> None:
        messages = self._filtered_asterix_messages()
        if not messages:
            return

        default_file_name = (
            f"{Path(self._selected_file_names[0]).stem}"
            "_missatges_decodificats.csv"
        )
        file_name, _ = QFileDialog.getSaveFileName(
            self,
            "Exporta els missatges ASTERIX a CSV",
            default_file_name,
            "Fitxers CSV (*.csv);;Tots els fitxers (*)",
        )
        if not file_name:
            return

        file_path = Path(file_name)
        if not file_path.suffix:
            file_path = file_path.with_suffix(".csv")

        self.export_csv_button.setEnabled(False)
        self._set_busy(True)
        thread = QThread(self)
        worker = AsterixCsvWorker(
            messages, self.asterix_columns, file_path
        )
        worker.moveToThread(thread)
        worker.succeeded.connect(self._on_csv_export_success)
        worker.failed.connect(self._on_csv_export_failure)
        worker.finished.connect(thread.quit)
        thread.started.connect(worker.run)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_csv_thread_finished)
        thread.finished.connect(thread.deleteLater)
        self._csv_thread = thread
        self._csv_worker = worker
        thread.start()

    @Slot(str)
    def _on_csv_export_success(self, file_name: str) -> None:
        QMessageBox.information(
            self,
            "Exportació completada",
            f"S'han exportat els missatges ASTERIX a {file_name}.",
        )

    @Slot(str)
    def _on_csv_export_failure(self, error: str) -> None:
        QMessageBox.critical(
            self,
            "Error en exportar els missatges ASTERIX",
            error,
        )

    @Slot()
    def _on_csv_thread_finished(self) -> None:
        self._csv_thread = None
        self._csv_worker = None
        self._set_busy(False)
        self.export_csv_button.setEnabled(
            bool(self._filtered_asterix_messages())
        )

    def set_flights(self, flights: list[Flight]) -> None:
        self.playback_timer.stop()
        self.play_button.setText("▶ Reprodueix")
        self.flights_with_history = [
            (flight, points)
            for flight in flights
            if (points := valid_history(flight, self._filter_to_region))
        ]
        self.flights_with_history.sort(
            key=lambda item: (
                item[0].last_seen is not None,
                item[0].last_seen if item[0].last_seen is not None else 0,
            ),
            reverse=True,
        )
        self.flight_by_id = {
            flight.track_id: (flight, points)
            for flight, points in self.flights_with_history
        }
        timestamp_frames: dict[float, int] = {}
        for _, points in self.flights_with_history:
            for point in points:
                timestamp = point.timestamp
                if timestamp is not None and math.isfinite(timestamp):
                    timestamp_frames.setdefault(timestamp, -1)
        for frame, timestamp in enumerate(sorted(timestamp_frames)):
            timestamp_frames[timestamp] = frame

        frame_count = len(timestamp_frames)
        self.playback_points = {}
        next_untimed_frame = frame_count
        untimed_count = 0
        for flight, points in self.flights_with_history:
            timed_points: list[tuple[int, TrackPoint]] = []
            for point in points:
                timestamp = point.timestamp
                if timestamp is not None and math.isfinite(timestamp):
                    timed_points.append((timestamp_frames[timestamp], point))
                else:
                    timed_points.append((next_untimed_frame, point))
                    next_untimed_frame += 1
                    untimed_count += 1
            self.playback_points[flight.track_id] = sorted(
                timed_points, key=lambda item: item[0]
            )

        self.timeline_timestamps = sorted(timestamp_frames)
        if frame_count == 0:
            frame_count = sum(len(points) for _, points in self.flights_with_history)
            self.timeline_timestamps = [None] * frame_count
            next_frame = 0
            for flight, points in self.flights_with_history:
                self.playback_points[flight.track_id] = [
                    (next_frame + index, point)
                    for index, point in enumerate(points)
                ]
                next_frame += len(points)
        else:
            frame_count += untimed_count
            self.timeline_timestamps.extend([None] * untimed_count)

        self.playback_frame_indices = {
            track_id: [frame for frame, _ in points]
            for track_id, points in self.playback_points.items()
        }
        self.simulation_end_frame = None
        if frame_count:
            self.simulation_end_frame = frame_count
            self.timeline_timestamps.append(None)
            frame_count += 1

        self.current_frame = 0
        self.playback_position = 0.0
        self.playback_start_position = 0.0
        max_frame = max(frame_count - 1, 0)
        self.timeline_slider.blockSignals(True)
        self.timeline_slider.setRange(0, max_frame)
        self.timeline_slider.setValue(0)
        self.timeline_slider.blockSignals(False)
        self.set_playback_speed(self.playback_speed_combo.currentIndex())
        self.update_playback_controls()
        self.total_flights = len(flights)
        self._flight_visibility = {
            flight.track_id: True for flight, _ in self.flights_with_history
        }
        self.flight_list.blockSignals(True)
        try:
            self.flight_list.clear()
        finally:
            self.flight_list.blockSignals(False)
        self.position_count.setText(
            f"Vols amb posició: {len(self.flights_with_history)}"
        )

        has_flights = bool(self.flights_with_history)
        self.flight_filter.setEnabled(has_flights)
        self.select_all_button.setEnabled(has_flights)
        self.clear_selection_button.setEnabled(has_flights)
        self.update_map(fit=True)

    def selected_flights(self) -> list[tuple[Flight, list[TrackPoint]]]:
        selected_ids = {
            self.flight_list.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(self.flight_list.count())
            if self.flight_list.item(index).checkState() == Qt.CheckState.Checked
        }
        return [
            self.flight_by_id[track_id]
            for track_id in self.flight_by_id
            if track_id in selected_ids
            and flight_source_visible(
                self.flight_by_id[track_id][0],
                self.adsb_checkbox.isChecked(),
                self.radar_checkbox.isChecked(),
            )
        ]

    def update_map(self, *_args: object, fit: bool = False) -> None:
        selected = self.selected_flights()
        point_count = sum(len(points) for _, points in selected)
        self.metrics.setText(
            f"Vols descodificats: {self.total_flights}\n"
            f"Vols al mapa: {len(selected)}\n"
            f"Punts de trajectòria: {point_count}\n"
            f"Missatges ASTERIX: {len(self.asterix_messages)}"
        )
        self.render_playback_frame(fit=fit)

    def render_playback_frame(self, fit: bool = False) -> None:
        active_flights = [
            flight
            for flight, _ in self.flights_with_history
            if flight_source_visible(
                flight,
                self.adsb_checkbox.isChecked(),
                self.radar_checkbox.isChecked(),
            )
            and flight_is_active(
                self.playback_points.get(flight.track_id, []),
                self.current_frame,
                self.playback_frame_indices.get(flight.track_id, []),
            )
        ]
        self._sync_flight_list(active_flights)
        selected_ids = {flight.track_id for flight, _ in self.selected_flights()}
        visible_flights: list[tuple[Flight, list[TrackPoint]]] = []
        for flight, _ in self.flights_with_history:
            points = self.playback_points.get(flight.track_id, [])
            frame_indices = self.playback_frame_indices.get(flight.track_id, [])
            is_active = flight_is_active(
                points, self.current_frame, frame_indices
            )
            point_count = bisect_right(frame_indices, self.current_frame)
            visible_points = (
                [point for _, point in points[:point_count]]
                if is_active
                else []
            )
            visible_flights.append((flight, visible_points))
        self.map_view.set_flights(
            visible_flights,
            visible_ids=selected_ids,
            playback=True,
        )
        if fit:
            history_points = [
                point
                for flight, points in self.selected_flights()
                for point in points
            ]
            self.map_view.fit_to_flights(selected_ids, history_points)
        self.update_playback_markers()
        self.update_timeline_label()

    def _sync_flight_list(self, active_flights: list[Flight]) -> None:
        for index in range(self.flight_list.count()):
            item = self.flight_list.item(index)
            track_id = item.data(Qt.ItemDataRole.UserRole)
            self._flight_visibility[track_id] = (
                item.checkState() == Qt.CheckState.Checked
            )

        active_ids = [flight.track_id for flight in active_flights]
        current_ids = [
            self.flight_list.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(self.flight_list.count())
        ]
        if current_ids == active_ids:
            self.apply_flight_filter(self.flight_filter.text())
            return

        selected_id = (
            self.flight_list.currentItem().data(Qt.ItemDataRole.UserRole)
            if self.flight_list.currentItem() is not None
            else None
        )
        self.flight_list.blockSignals(True)
        try:
            self.flight_list.clear()
            selected_item = None
            for flight in active_flights:
                item = QListWidgetItem(flight_label(flight))
                item.setData(Qt.ItemDataRole.UserRole, flight.track_id)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(
                    Qt.CheckState.Checked
                    if self._flight_visibility.get(flight.track_id, True)
                    else Qt.CheckState.Unchecked
                )
                self.flight_list.addItem(item)
                if flight.track_id == selected_id:
                    selected_item = item
            self.apply_flight_filter(self.flight_filter.text())
            self.flight_list.setCurrentItem(selected_item)
        finally:
            self.flight_list.blockSignals(False)

        if selected_id is not None and selected_id not in active_ids:
            self.map_view.select_aircraft(None)


    def update_playback_markers(self) -> None:
        positions: dict[str, tuple[TrackPoint, float | None]] = {}
        for track_id, points in self.playback_points.items():
            frame_indices = self.playback_frame_indices[track_id]
            if not flight_is_active(
                points, self.playback_position, frame_indices
            ):
                continue

            segment = playback_segment(
                points, frame_indices, self.playback_position
            )
            if segment is None:
                continue
            point_index = segment[0]

            previous_frame, previous = points[point_index - 1]
            heading = None
            if point_index < len(points):
                next_frame, following = points[point_index]
                if next_frame > previous_frame and not track_points_discontinuous(
                    previous,
                    following,
                ):
                    fraction = (self.playback_position - previous_frame) / (
                        next_frame - previous_frame
                    )
                    point = interpolate_track_point(
                        previous,
                        following,
                        fraction,
                    )
                    point = with_estimated_track_motion(
                        point, previous, following
                    )
                    heading = (
                        point.heading_deg
                        if point.heading_deg is not None
                        else track_heading([previous, following])
                    )
                else:
                    point = with_estimated_track_motion(
                        previous, previous, following
                    )
            else:
                if point_index > 1:
                    preceding = points[point_index - 2][1]
                    point = with_estimated_track_motion(
                        previous, preceding, previous
                    )
                else:
                    point = previous

            if heading is None and point_index > 1:
                preceding = points[point_index - 2][1]
                if not track_points_discontinuous(preceding, previous):
                    heading = (
                        point.heading_deg
                        if point.heading_deg is not None
                        else track_heading([preceding, previous])
                    )
            positions[track_id] = (point, heading)


        debug_start_seconds = 4 * 3600 + 40 * 60  # 04:40:00
        debug_end_seconds = 4 * 3600 + 50 * 60    # 04:50:00

        debug_timestamp = (
            self.timeline_timestamps[self.current_frame]
            if self.current_frame < len(self.timeline_timestamps)
            else None
        )

        if debug_timestamp is not None:
            debug_time_seconds = int(debug_timestamp) % 86_400
            debug_time_label = format_utc(debug_timestamp)

            if (
                debug_start_seconds <= debug_time_seconds <= debug_end_seconds
                and self.current_frame != self._debug_last_frame
            ):
                for track_id in self._debug_track_ids:
                    position_data = positions.get(track_id)
                    if position_data is None:
                        simulation_logger.debug(
                            f"[SIM] hora={debug_time_label} "
                            f"frame={self.current_frame} {track_id}: sense posició"
                        )
                        continue

                    point, heading = position_data
                    track_points = self.playback_points.get(track_id, [])
                    point_index = bisect_right(
                        self.playback_frame_indices.get(track_id, []),
                        self.playback_position,
                    )
                    previous = (
                        track_points[point_index - 1][1] if point_index else None
                    )
                    following = (
                        track_points[point_index][1]
                        if point_index < len(track_points)
                        else None
                    )

                    previous_source = (
                        previous.source_category.name
                        if previous and previous.source_category
                        else "?"
                    )
                    following_source = (
                        following.source_category.name
                        if following and following.source_category
                        else "?"
                    )

                    simulation_logger.debug(
                        f"[SIM] hora={debug_time_label} "
                        f"frame={self.current_frame} "
                        f"playback={self.playback_position:.2f} {track_id} "
                        f"lat={point.latitude:.6f} lon={point.longitude:.6f} "
                        f"alt={point.altitude} heading={heading}° "
                        f"fonts={previous_source}->{following_source}"
                    )

                self._debug_last_frame = self.current_frame
        self.map_view.update_playback_positions(positions)
        self._current_positions = positions
        self.update_selection_details()

    def update_timeline_label(self) -> None:
        if not self.timeline_timestamps:
            self.timeline_label.setText("Sense dades de reproducció")
            return
        if self.current_frame == self.simulation_end_frame:
            self.timeline_label.setText("Fi de simulació")
            return
        timestamp = (
            self.timeline_timestamps[self.current_frame]
            if self.current_frame < len(self.timeline_timestamps)
            else None
        )
        if timestamp is None:
            self.timeline_label.setText(
                f"Punt {self.current_frame + 1}/{len(self.timeline_timestamps)}"
            )
            return
        seconds = int(timestamp) % 86_400
        hours, remainder = divmod(seconds, 3_600)
        minutes, seconds = divmod(remainder, 60)
        self.timeline_label.setText(
            f"{hours:02d}:{minutes:02d}:{seconds:02d} UTC "
            f"({self.current_frame + 1}/{len(self.timeline_timestamps)})"
        )

    def set_playback_frame(self, frame: int) -> None:
        self.current_frame = frame
        self.playback_position = float(frame)
        if self.playback_timer.isActive():
            # Si l'usuari salta mentre es reprodueix, el rellotge continua des d'aquí.
            self.playback_start_position = self.playback_position
            self.playback_clock.restart()
        self.render_playback_frame()

    def update_playback_controls(self) -> None:
        is_playing = self.playback_timer.isActive()
        has_frames = bool(self.timeline_timestamps)
        self.timeline_slider.setEnabled(has_frames)
        self.previous_frame_button.setEnabled(has_frames)
        self.next_frame_button.setEnabled(has_frames)
        self.playback_speed_combo.setEnabled(has_frames)
        self.play_button.setEnabled(has_frames)
        self.reset_playback_button.setEnabled(has_frames)
        self.play_button.setText("⏸ Pausa" if is_playing else "▶ Reprodueix")

    def set_playback_speed(self, index: int) -> None:
        was_playing = self.playback_timer.isActive()
        if was_playing:
            self._update_playback_position()
        self.playback_speed = self.playback_speed_options[index][1]
        if was_playing and self.playback_timer.isActive():
            self.playback_start_position = self.playback_position
            self.playback_clock.restart()

    def toggle_playback(self) -> None:
        if not self.timeline_timestamps:
            return
        if self.playback_timer.isActive():
            self._update_playback_position()
            self.playback_timer.stop()
            self.update_playback_controls()
            return
        if self.current_frame >= self.timeline_slider.maximum():
            self.playback_position = 0.0
            self.current_frame = 0
            self.timeline_slider.blockSignals(True)
            self.timeline_slider.setValue(0)
            self.timeline_slider.blockSignals(False)
        self.render_playback_frame()
        self.playback_start_position = self.playback_position
        self.playback_clock.start()
        self.playback_timer.start()
        simulation_logger.info(
            "Inici de simulació: frame=%d, total_frames=%d, vols=%d, velocitat=%dx",
            self.current_frame,
            self.timeline_slider.maximum() + 1,
            self.total_flights,
            self.playback_speed,
        )
        self.update_playback_controls()

    def reset_playback(self) -> None:
        if not self.timeline_timestamps:
            return
        self.playback_timer.stop()
        self.playback_position = 0.0
        self.playback_start_position = 0.0
        self.current_frame = 0
        self.timeline_slider.blockSignals(True)
        self.timeline_slider.setValue(0)
        self.timeline_slider.blockSignals(False)
        self.render_playback_frame()
        self.update_playback_controls()

    def advance_frame(self) -> None:
        self._update_playback_position()

    def _update_playback_position(self) -> None:
        max_frame = self.timeline_slider.maximum()
        duration_ms = self.simulation_duration_seconds * 1000 / self.playback_speed
        elapsed_ms = self.playback_clock.elapsed()
        self.playback_position = min(
            max_frame,
            self.playback_start_position
            + elapsed_ms * max_frame / duration_ms,
        )
        frame = int(self.playback_position)
        frame_changed = frame != self.current_frame
        self.current_frame = frame
        if frame_changed:
            self.timeline_slider.blockSignals(True)
            self.timeline_slider.setValue(frame)
            self.timeline_slider.blockSignals(False)
            self.render_playback_frame()
        else:
            self.update_playback_markers()
        if self.playback_position >= max_frame:
            self.playback_timer.stop()
            self.playback_position = float(max_frame)
            self.current_frame = max_frame
            self.timeline_slider.blockSignals(True)
            self.timeline_slider.setValue(max_frame)
            self.timeline_slider.blockSignals(False)
            if not frame_changed:
                self.render_playback_frame()
            self.update_playback_controls()

    @staticmethod
    def _seek_duration_seconds() -> int:
        modifiers = QApplication.keyboardModifiers()
        if bool(modifiers & Qt.KeyboardModifier.ControlModifier):
            return 300
        if bool(modifiers & Qt.KeyboardModifier.ShiftModifier):
            return 60
        return 10

    def _seek_playback(self, direction: int) -> None:
        if not self.timeline_timestamps:
            return
        if self.playback_timer.isActive():
            self._update_playback_position()

        max_frame = self.timeline_slider.maximum()
        frame_delta = max(
            1,
            round(
                max_frame
                * self._seek_duration_seconds()
                / self.simulation_duration_seconds
            ),
        )
        target_frame = min(
            max(self.current_frame + direction * frame_delta, 0),
            max_frame,
        )
        self.timeline_slider.setValue(target_frame)

    def step_backward(self) -> None:
        self._seek_playback(-1)

    def step_forward(self) -> None:
        self._seek_playback(1)

    def fit_map(self) -> None:
        selected = self.selected_flights()
        selected_ids = {flight.track_id for flight, _ in selected}
        history_points = [point for _, points in selected for point in points]
        self.map_view.fit_to_flights(selected_ids, history_points)

    def select_map_flight(self, current: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        track_id = current.data(Qt.ItemDataRole.UserRole) if current is not None else None
        self.map_view.select_aircraft(track_id)
        self.update_selection_details()

    def select_list_flight(self, track_id: str) -> None:
        for index in range(self.flight_list.count()):
            item = self.flight_list.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == track_id:
                self.flight_list.setCurrentItem(item)
                return

    def show_coordinates(self, latitude: float, longitude: float) -> None:
        lat_direction = "N" if latitude >= 0 else "S"
        lon_direction = "E" if longitude >= 0 else "W"
        self.coordinates_label.setText(
            f"Latitud: {abs(latitude):.4f}° {lat_direction}  ·  "
            f"Longitud: {abs(longitude):.4f}° {lon_direction}  ·  "
            "Mercator"
        )

    def _set_visible_check_state(self, state: Qt.CheckState) -> None:
        self.flight_list.blockSignals(True)
        try:
            for index in range(self.flight_list.count()):
                item = self.flight_list.item(index)
                if not item.isHidden():
                    item.setCheckState(state)
        finally:
            self.flight_list.blockSignals(False)
        self.update_map()

    def select_all_flights(self) -> None:
        self._set_visible_check_state(Qt.CheckState.Checked)

    def clear_selection(self) -> None:
        self._set_visible_check_state(Qt.CheckState.Unchecked)

    def apply_flight_filter(self, text: str) -> None:
        needle = text.strip().lower()
        for index in range(self.flight_list.count()):
            item = self.flight_list.item(index)
            item.setHidden(bool(needle) and needle not in item.text().lower())

    def center_on_list_item(self, item: QListWidgetItem) -> None:
        track_id = item.data(Qt.ItemDataRole.UserRole)
        if item.checkState() != Qt.CheckState.Checked:
            item.setCheckState(Qt.CheckState.Checked)
        self.map_view.select_aircraft(track_id)
        if not self.map_view.center_on_aircraft(track_id):
            self.statusBar().showMessage(
                "Aquest vol no és actiu en l'instant actual de la reproducció.",
                4000,
            )
        self.update_selection_details()

    def update_selection_details(self) -> None:
        track_id = self.map_view.selected_aircraft
        entry = self.flight_by_id.get(track_id) if track_id else None
        if entry is None:
            self.details_label.setText(
                "Selecciona un vol (a la llista o al mapa) per veure'n el detall."
            )
            return

        flight, points = entry
        lines = [
            flight.callsign or "Sense indicatiu",
            flight.target_id or flight.track_id,
            flight_source_label(flight),
        ]
        playback_points = self.playback_points.get(track_id, [])
        is_active = flight_is_active(
            playback_points,
            self.current_frame,
            self.playback_frame_indices.get(track_id, []),
        )
        position = self._current_positions.get(track_id)
        if not is_active or position is None:
            lines.append("No actiu en l'instant actual")
        else:
            point = position[0]
            lines.append(f"Posició: {point.latitude:.5f}°, {point.longitude:.5f}°")
            if point.altitude is not None:
                lines.append(
                    f"Altitud: {round(point.altitude)} ft "
                    f"(FL{round(point.altitude / 100):03d})"
                )
            if point.timestamp is not None:
                lines.append(f"Hora: {format_utc(point.timestamp)}")
            lines.extend(
                motion_detail_lines(point, (None, position[1], None))
            )
        lines.append(f"Punts de trajectòria: {len(points)}")
        self.details_label.setText("\n".join(lines))


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("Seguiment de vols ASTERIX")
    try:
        window = FlightWindow()
    except (OSError, ValueError) as error:
        QMessageBox.critical(
            None,
            "Error en carregar el mapa",
            f"No s'ha pogut llegir la cartografia local:\n{error}",
        )
        return 1
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())