# ---------------------------------------------------------------------------
# Descodificador ASTERIX i visualitzador de vols - PGTA (UPC)
# Ús d'IA: en el desenvolupament d'aquest codi s'han fet servir eines
# d'intel·ligència artificial (Claude d'Anthropic, GitHub Copilot i Codex
# d'OpenAI) com a suport per escriure, revisar, optimitzar i documentar el
# codi. L'equip del projecte n'ha revisat el resultat.
# ---------------------------------------------------------------------------

from __future__ import annotations

import math
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, QUrl, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QResizeEvent,
    QTransform,
    QWheelEvent,
)
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsItemGroup,
    QGraphicsPathItem,
    QGraphicsPixmapItem,
    QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView,
)

import bootstrap_path  # noqa: F401  (makes `asterix_decoder` and `csv_export` importable)
from aircraft_assets import aircraft_svg_path
from constants import (
    BCN_AIRPORT_VIEW_CENTER,
    BCN_AIRPORT_VIEW_HALF_SIZE_METERS,
    EARTH_RADIUS_METERS,
    MAX_MERCATOR_LATITUDE,
    MAX_TILE_ZOOM,
    TILE_CACHE_LIMIT,
    TILE_SIZE_PIXELS,
    WORLD_HALF_HEIGHT,
    WORLD_HALF_WIDTH,
    WORLD_IMAGERY_ATTRIBUTION,
    WORLD_IMAGERY_TILE_URL,
)
from flight import Flight, TrackPoint
from flight_helpers import flight_color, flight_label, flight_label_track_ids
from track_utils import (
    append_track_points,
    estimate_track_motion,
    make_track_path,
    motion_detail_lines,
    track_heading,
    track_points_discontinuous,
    track_signature,
)


@dataclass
class FlightItems:
    trail: QGraphicsPathItem
    live_trail: QGraphicsPathItem
    marker_group: QGraphicsItemGroup
    aircraft_icon: QGraphicsPixmapItem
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
        self.flight_items: dict[str, FlightItems] = {}
        self.svg_renderers: dict[Path, QSvgRenderer] = {}
        self.satellite_mode = True
        self.tile_group = QGraphicsItemGroup()
        self.tile_group.setZValue(-10)
        self.map_scene.addItem(self.tile_group)
        self.tile_cache: OrderedDict[tuple[int, int, int], QPixmap] = OrderedDict()
        self.tile_items: dict[tuple[int, int, int], QGraphicsPixmapItem] = {}
        self.tile_requests: dict[QNetworkReply, tuple[int, int, int]] = {}
        self.desired_tiles: set[tuple[int, int, int]] = set()
        self.tile_errors: dict[tuple[int, int, int], str] = {}
        self.network = QNetworkAccessManager(self)
        self.tile_status = (f"{WORLD_IMAGERY_ATTRIBUTION} · Carregant imatges satel·litals...")
        self.selected_aircraft: str | None = None
        self.labels_visible = True
        self.trails_visible = True
        self.label_track_ids: set[str] = set()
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

    def refresh_satellite_tiles(self) -> None:
        if (not self.satellite_mode or not self.viewport().width() or not self.viewport().height()):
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
        self.desired_tiles = desired_tiles

        for key in self.tile_items.keys() - desired_tiles:
            self.tile_group.removeFromGroup(self.tile_items.pop(key))

        for key in desired_tiles:
            if key in self.tile_items:
                continue
            pixmap = self.tile_cache.get(key)
            if pixmap is not None:
                self.tile_cache.move_to_end(key)
                self.add_tile_item(key, pixmap)
            elif (
                key not in self.tile_requests.values()
                and key not in self.tile_errors
            ):
                self.request_tile(key)
        self.update_tile_status()

    def request_tile(self, key: tuple[int, int, int]) -> None:
        zoom, tile_x, tile_y = key
        url = WORLD_IMAGERY_TILE_URL.format(z=zoom, x=tile_x, y=tile_y)
        request = QNetworkRequest(QUrl(url))
        request.setHeader(
            QNetworkRequest.KnownHeaders.UserAgentHeader,
            "ASTERIX-Decoder-ATM-Validation/1.0",
        )
        reply = self.network.get(request)
        self.tile_requests[reply] = key
        reply.finished.connect(lambda reply=reply: self.finish_tile_request(reply))

    def update_tile_status(self) -> None:
        if not self.satellite_mode:
            return
        errors = [
            error
            for key, error in self.tile_errors.items()
            if key in self.desired_tiles
        ]
        if errors:
            self.tile_status = (
                f"{WORLD_IMAGERY_ATTRIBUTION} · No s'han pogut carregar "
                f"alguns tiles: {errors[0]}"
            )
        elif any(key not in self.tile_cache for key in self.desired_tiles):
            self.tile_status = (
                f"{WORLD_IMAGERY_ATTRIBUTION} · Carregant imatges satel·litals..."
            )
        else:
            self.tile_status = WORLD_IMAGERY_ATTRIBUTION
        self.basemapStatusChanged.emit(self.tile_status)

    def finish_tile_request(self, reply: QNetworkReply) -> None:
        key = self.tile_requests.pop(reply, None)
        if key is None:
            reply.deleteLater()
            return

        status = reply.attribute(
            QNetworkRequest.Attribute.HttpStatusCodeAttribute
        )
        if reply.error() != QNetworkReply.NetworkError.NoError:
            self.tile_errors[key] = (
                f"HTTP {status}" if status else reply.errorString()
            )
            self.update_tile_status()
            reply.deleteLater()
            return

        pixmap = QPixmap()
        if not pixmap.loadFromData(reply.readAll()):
            self.tile_errors[key] = "el proveïdor ha retornat una imatge no vàlida"
            self.update_tile_status()
            reply.deleteLater()
            return

        self.tile_errors.pop(key, None)
        self.tile_cache[key] = pixmap
        self.tile_cache.move_to_end(key)
        while len(self.tile_cache) > TILE_CACHE_LIMIT:
            self.tile_cache.popitem(last=False)
        if self.satellite_mode and key in self.desired_tiles:
            self.add_tile_item(key, pixmap)
        self.update_tile_status()
        reply.deleteLater()

    def add_tile_item(self, key: tuple[int, int, int], pixmap: QPixmap) -> None:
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
        self.tile_group.addToGroup(tile_item)
        self.tile_items[key] = tile_item

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if hasattr(self, "satellite_mode"):
            self.refresh_satellite_tiles()

    def scrollContentsBy(self, dx: int, dy: int) -> None:
        super().scrollContentsBy(dx, dy)
        self.refresh_satellite_tiles()

    @staticmethod
    def current_position(flight: Flight, history: list[TrackPoint]) -> TrackPoint:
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
        svg_path = aircraft_svg_path()
        renderer = self.svg_renderers.get(svg_path)
        if renderer is None:
            renderer = QSvgRenderer(str(svg_path))
            if not renderer.isValid():
                raise ValueError(f"No s'ha pogut carregar la icona d'avió: {svg_path}")
            self.svg_renderers[svg_path] = renderer
        source_size = renderer.defaultSize()
        if source_size.isEmpty():
            raise ValueError(f"La icona d'avió no té dimensions vàlides: {svg_path}")
        icon_height = 90
        icon_size = QSize(
            round(icon_height * source_size.width() / source_size.height()),
            icon_height,
        )
        icon_pixmap = QPixmap(icon_size)
        icon_pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(icon_pixmap)
        renderer.render(
            painter,
            QRectF(0, 0, icon_size.width(), icon_size.height()),
        )
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        painter.fillRect(icon_pixmap.rect(), color)
        painter.end()
        aircraft_icon = QGraphicsPixmapItem(icon_pixmap, marker_group)
        aircraft_icon.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        icon_bounds = aircraft_icon.boundingRect()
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
        label.setVisible(self.labels_visible)
        self.map_scene.addItem(marker_group)

        items = FlightItems(
            trail=trail,
            live_trail=live_trail,
            marker_group=marker_group,
            aircraft_icon=aircraft_icon,
            label=label,
            history_signature=track_signature(history),
            color=color,
        )
        self.update_flight_items(items, flight, history, playback)
        return items

    def update_flight_items(self, items: FlightItems, flight: Flight, history: list[TrackPoint], playback: bool) -> None:
        current = history[-1] if playback else self.current_position(flight, history)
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

    def set_flights(self,flights: list[tuple[Flight, list[TrackPoint]]], visible_ids: set[str] | None = None, fit: bool = False,playback: bool = False) -> None:
        self.label_track_ids = flight_label_track_ids(flights, visible_ids)
        flight_ids = {flight.track_id for flight, _ in flights}
        for removed_id in self.flight_items.keys() - flight_ids:
            items = self.flight_items.pop(removed_id)
            self.map_scene.removeItem(items.trail)
            self.map_scene.removeItem(items.live_trail)
            self.map_scene.removeItem(items.marker_group)

        for index, (flight, history) in enumerate(flights):
            track_id = flight.track_id
            items = self.flight_items.get(track_id)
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
                self.flight_items[track_id] = items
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
            items.trail.setVisible(visible and self.trails_visible)
            items.live_trail.setVisible(visible and self.trails_visible)
            items.marker_group.setVisible(visible)
            items.label.setVisible(
                self.labels_visible and track_id in self.label_track_ids
            )

        if self.selected_aircraft not in flight_ids:
            self.selected_aircraft = None
        if fit:
            self.fit_to_flights(visible_ids)

    def select_aircraft(self, track_id: str | None) -> None:
        self.selected_aircraft = track_id

    def set_labels_visible(self, visible: bool) -> None:
        self.labels_visible = visible
        for track_id, items in self.flight_items.items():
            items.label.setVisible(
                visible and track_id in self.label_track_ids
            )

    def set_trails_visible(self, visible: bool) -> None:
        self.trails_visible = visible
        for items in self.flight_items.values():
            trails_visible = visible and items.marker_group.isVisible()
            items.trail.setVisible(trails_visible)
            items.live_trail.setVisible(trails_visible)

    def center_on_aircraft(self, track_id: str) -> bool:
        items = self.flight_items.get(track_id)
        if items is None or not items.marker_group.isVisible():
            return False
        # Si el zoom és massa llunyà, apropa fins a un nivell on es vegi l'entorn.
        minimum_scale = 0.005
        current_scale = self.transform().m11()
        if current_scale < minimum_scale:
            factor = minimum_scale / current_scale
            self.scale(factor, factor)
        self.centerOn(items.marker_group.pos())
        self.refresh_satellite_tiles()
        return True

    def update_playback_positions(
        self,
        positions: dict[str, tuple[TrackPoint, float | None]],
    ) -> None:
        for track_id, items in self.flight_items.items():
            if track_id not in positions:
                items.trail.setVisible(False)
                items.live_trail.setVisible(False)
                items.marker_group.setVisible(False)

        for track_id, (point, heading) in positions.items():
            items = self.flight_items.get(track_id)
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
                for track_id, items in self.flight_items.items()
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
        self.refresh_satellite_tiles()

    def center_on_airport(self) -> None:
        """Centra la càmera sobre l'aeroport de BCN amb un zoom proper."""
        latitude, longitude = BCN_AIRPORT_VIEW_CENTER
        center = self.project(longitude, latitude)
        # Mercator amplia les distàncies en un factor 1/cos(latitud).
        half_size = BCN_AIRPORT_VIEW_HALF_SIZE_METERS / math.cos(
            math.radians(latitude)
        )
        rect = QRectF(
            center.x() - half_size,
            center.y() - half_size,
            2 * half_size,
            2 * half_size,
        )
        self.fitInView(rect, Qt.AspectRatioMode.KeepAspectRatio)
        self.refresh_satellite_tiles()

    def zoom_in(self) -> None:
        self.zoom(1.25)

    def zoom_out(self) -> None:
        self.zoom(0.8)

    def zoom(self, factor: float) -> None:
        current_scale = self.transform().m11()
        if (factor > 1 and current_scale >= 0.05) or (factor < 1 and current_scale <= 0.000002):
            return
        self.scale(factor, factor)
        self.refresh_satellite_tiles()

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
        self.zoom(factor)
        event.accept()
