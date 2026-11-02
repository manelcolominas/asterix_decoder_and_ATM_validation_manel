from __future__ import annotations

import json
import math
import sys
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from PySide6.QtWebEngineWidgets import QWebEngineView

from fligth import Flight, TrackPoint, build_flights
from main import run_pipeline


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


def load_flights(file_path: Path) -> list[Flight]:
    messages = run_pipeline(file_path)
    return build_flights(messages)


def valid_history(flight: Flight) -> list[TrackPoint]:
    return [
        point
        for point in flight.history
        if math.isfinite(point.latitude)
        and math.isfinite(point.longitude)
        and -90 <= point.latitude <= 90
        and -180 <= point.longitude <= 180
    ]


def flight_label(flight: Flight) -> str:
    return f"{flight.callsign or 'Sense indicatiu'} · {flight.track_id}"


def map_html(selected_flights: list[tuple[Flight, list[TrackPoint]]]) -> str:
    flights_data = []
    all_points = []
    for index, (flight, points) in enumerate(selected_flights):
        color = COLORS[index % len(COLORS)]
        coordinates = [[point.latitude, point.longitude] for point in points]
        all_points.extend(points)

        current = flight.position
        if (
            current is not None
            and math.isfinite(current.latitude)
            and math.isfinite(current.longitude)
            and -90 <= current.latitude <= 90
            and -180 <= current.longitude <= 180
        ):
            current_coordinates = [current.latitude, current.longitude]
        else:
            current_coordinates = coordinates[-1]

        flights_data.append(
            {
                "callsign": flight.callsign or "Sense indicatiu",
                "track_id": flight.track_id,
                "altitude": current.altitude if current is not None else None,
                "color": color,
                "coordinates": coordinates,
                "current": current_coordinates,
            }
        )

    center = [
        sum(point.latitude for point in all_points) / len(all_points),
        sum(point.longitude for point in all_points) / len(all_points),
    ] if all_points else [41.3874, 2.1686]
    bounds = [
        [min(point.latitude for point in all_points), min(point.longitude for point in all_points)],
        [max(point.latitude for point in all_points), max(point.longitude for point in all_points)],
    ] if all_points else None
    flights_json = json.dumps(flights_data, ensure_ascii=False).replace("<", "\\u003c")
    bounds_json = json.dumps(bounds)
    center_json = json.dumps(center)

    return f"""<!doctype html>
<html lang="ca">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
  <style>
    html, body, #map {{ height: 100%; margin: 0; }}
    .empty {{ padding: 1rem; color: #475569; font: 14px sans-serif; }}
  </style>
</head>
<body>
  <div id="map"></div>
  <script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
  <script>
    const flights = {flights_json};
    const bounds = {bounds_json};
    const map = L.map('map').setView({center_json}, 7);
    L.tileLayer('https://tile.openstreetmap.org/{{z}}/{{x}}/{{y}}.png', {{
      maxZoom: 19,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
    }}).addTo(map);

    function tooltipContent(text) {{
      const content = document.createElement('span');
      content.textContent = text;
      return content;
    }}

    for (const flight of flights) {{
      const label = `${{flight.callsign}} · ${{flight.track_id}}`;
      if (flight.coordinates.length > 1) {{
        L.polyline(flight.coordinates, {{
          color: flight.color,
          weight: 3,
          opacity: 0.85
        }}).addTo(map).bindTooltip(tooltipContent(label));
      }}

      const popup = document.createElement('div');
      const callsign = document.createElement('strong');
      callsign.textContent = flight.callsign;
      popup.append(callsign, document.createElement('br'));
      popup.append(document.createTextNode(flight.track_id));
      if (flight.altitude !== null) {{
        popup.append(document.createElement('br'));
        popup.append(document.createTextNode(`Altitud: ${{Math.round(flight.altitude)}} ft`));
      }}

      L.circleMarker(flight.current, {{
        radius: 7,
        color: flight.color,
        fillColor: flight.color,
        fillOpacity: 0.9
      }}).addTo(map)
        .bindTooltip(tooltipContent(label))
        .bindPopup(popup, {{ maxWidth: 300 }});
    }}

    if (bounds) {{
      map.fitBounds(bounds, {{ padding: [24, 24] }});
    }} else {{
      const message = document.createElement('div');
      message.className = 'empty';
      message.textContent = 'Selecciona vols per mostrar-ne les trajectòries.';
      message.style.cssText = 'position:fixed;top:1rem;left:1rem;z-index:1000;background:white;';
      document.body.append(message);
    }}
  </script>
</body>
</html>"""


class FlightWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Seguiment de vols ASTERIX")
        self.resize(1440, 900)

        self.flights_with_history: list[tuple[Flight, list[TrackPoint]]] = []
        self.flight_by_id: dict[str, tuple[Flight, list[TrackPoint]]] = {}
        self.total_flights = 0

        central_widget = QWidget()
        layout = QHBoxLayout(central_widget)
        layout.setContentsMargins(0, 0, 0, 0)

        sidebar = QWidget()
        sidebar.setMinimumWidth(280)
        sidebar.setMaximumWidth(360)
        sidebar_layout = QVBoxLayout(sidebar)

        title = QLabel("Seguiment de vols ASTERIX")
        title.setStyleSheet("font-size: 20px; font-weight: 600;")
        sidebar_layout.addWidget(title)
        sidebar_layout.addWidget(
            QLabel("Tria un fitxer ASTERIX per visualitzar els vols i les trajectòries.")
        )

        choose_file = QPushButton("Tria un fitxer per descodificar")
        choose_file.clicked.connect(self.choose_file)
        sidebar_layout.addWidget(choose_file)
        self.selected_file_label = QLabel("Cap fitxer seleccionat")
        self.selected_file_label.setWordWrap(True)
        sidebar_layout.addWidget(self.selected_file_label)
        self.position_count = QLabel()
        sidebar_layout.addWidget(self.position_count)
        sidebar_layout.addWidget(QLabel("Es mostren inicialment els 10 vols més recents."))

        self.flight_list = QListWidget()
        self.flight_list.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self.flight_list.itemChanged.connect(self.update_map)
        sidebar_layout.addWidget(self.flight_list, 1)

        select_latest = QPushButton("Selecciona els 10 més recents")
        select_latest.clicked.connect(self.select_latest)
        sidebar_layout.addWidget(select_latest)
        clear_selection = QPushButton("Esborra la selecció")
        clear_selection.clicked.connect(self.clear_selection)
        sidebar_layout.addWidget(clear_selection)

        self.metrics = QLabel()
        self.metrics.setStyleSheet("font-size: 14px; line-height: 1.5;")
        sidebar_layout.addWidget(self.metrics)

        self.map_view = QWebEngineView()
        self.map_view.setMinimumSize(500, 400)
        layout.addWidget(sidebar)
        layout.addWidget(self.map_view, 1)
        layout.setStretch(1, 1)
        self.setCentralWidget(central_widget)

        self.set_flights([])

    def choose_file(self) -> None:
        file_name, _ = QFileDialog.getOpenFileName(
            self,
            "Tria un fitxer ASTERIX",
            "",
            "Fitxers ASTERIX (*.ast);;Tots els fitxers (*)",
        )
        if not file_name:
            return

        file_path = Path(file_name)
        try:
            flights = load_flights(file_path)
        except (OSError, ValueError, IndexError) as error:
            QMessageBox.critical(
                self,
                "Error en descodificar el fitxer",
                f"No s'ha pogut descodificar {file_path.name}:\n{error}",
            )
            return

        self.selected_file_label.setText(file_path.name)
        self.set_flights(flights)

    def set_flights(self, flights: list[Flight]) -> None:
        self.flights_with_history = [
            (flight, points)
            for flight in flights
            if (points := valid_history(flight))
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
        self.total_flights = len(flights)
        self.position_count.setText(
            f"Vols amb posició: {len(self.flights_with_history)}"
        )

        self.flight_list.blockSignals(True)
        try:
            self.flight_list.clear()
            for index, (flight, _) in enumerate(self.flights_with_history):
                item = QListWidgetItem(flight_label(flight))
                item.setData(Qt.ItemDataRole.UserRole, flight.track_id)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(
                    Qt.CheckState.Checked if index < 10 else Qt.CheckState.Unchecked
                )
                self.flight_list.addItem(item)
        finally:
            self.flight_list.blockSignals(False)
        self.update_map()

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
        ]

    def update_map(self, *_args: object) -> None:
        selected = self.selected_flights()
        point_count = sum(len(points) for _, points in selected)
        self.metrics.setText(
            f"Vols descodificats: {self.total_flights}\n"
            f"Vols al mapa: {len(selected)}\n"
            f"Punts de trajectòria: {point_count}"
        )
        self.map_view.setHtml(
            map_html(selected),
            QUrl("https://www.openstreetmap.org/"),
        )

    def select_latest(self) -> None:
        self.flight_list.blockSignals(True)
        try:
            for index in range(self.flight_list.count()):
                item = self.flight_list.item(index)
                item.setCheckState(
                    Qt.CheckState.Checked if index < 10 else Qt.CheckState.Unchecked
                )
        finally:
            self.flight_list.blockSignals(False)
        self.update_map()

    def clear_selection(self) -> None:
        self.flight_list.blockSignals(True)
        try:
            for index in range(self.flight_list.count()):
                self.flight_list.item(index).setCheckState(Qt.CheckState.Unchecked)
        finally:
            self.flight_list.blockSignals(False)
        self.update_map()


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("Seguiment de vols ASTERIX")
    window = FlightWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
