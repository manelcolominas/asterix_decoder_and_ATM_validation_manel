# ---------------------------------------------------------------------------
# Descodificador ASTERIX i visualitzador de vols - PGTA (UPC)
# Ús d'IA: en el desenvolupament d'aquest codi s'han fet servir eines
# d'intel·ligència artificial (Claude d'Anthropic, GitHub Copilot i Codex
# d'OpenAI) com a suport per escriure, revisar, optimitzar i documentar el
# codi. L'equip del projecte n'ha revisat el resultat.
# ---------------------------------------------------------------------------

from __future__ import annotations

import math
import re
from bisect import bisect_right
from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import QElapsedTimer, QSettings, QThread, QTimer, Qt, Slot
from PySide6.QtGui import (
    QCloseEvent,
    QDragEnterEvent,
    QDropEvent,
    QKeySequence,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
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

import bootstrap_path  # noqa: F401  (makes `asterix_decoder` and `csv_export` importable)
from constants import WORLD_IMAGERY_ATTRIBUTION
from flight import Flight, TrackPoint
from flight_helpers import (
    airport_playback_position_visible,
    flight_is_active,
    flight_label,
    flight_source_visible,
    format_utc,
    playback_segment,
    valid_history,
)
from column_selection_dialog import ColumnSelectionDialog
from flight_map import FlightMap
from messages_table import (
    AsterixMessagesTableModel,
    filter_numbered_asterix_messages,
)
from track_utils import (
    interpolate_track_point,
    motion_detail_lines,
    track_heading,
    track_points_discontinuous,
    with_estimated_track_motion,
)
from workers import AsterixCsvWorker, AsterixDecodeWorker
from asterix_decoder import AsterixMessage, CategoryMessage
from csv_export import CsvColumn


class FlightWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Descodificador de missatges ASTERIX i visualitzador de vols")
        self.resize(1440, 900)

        self.flights_with_history: list[tuple[Flight, list[TrackPoint]]] = []
        self.asterix_messages: list[AsterixMessage] = []
        self.asterix_columns: list[CsvColumn] = []
        # Columnes que l'usuari ha desmarcat al diàleg d'exportació (es recorden entre exportacions).
        self.csv_excluded_columns: set[CsvColumn] = set()
        self.selected_file_names: list[str] = []
        self.filter_to_region = False
        self.decode_thread: QThread | None = None
        self.decode_worker: AsterixDecodeWorker | None = None
        self.csv_thread: QThread | None = None
        self.csv_worker: AsterixCsvWorker | None = None
        self.flight_by_id: dict[str, tuple[Flight, list[TrackPoint]]] = {}
        self.playback_points: dict[str, list[tuple[int, TrackPoint]]] = {}
        self.playback_frame_indices: dict[str, list[int]] = {}
        self.timeline_timestamps: list[float | None] = []
        self.current_frame = 0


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
        self.current_positions: dict[str, tuple[TrackPoint, float | None]] = {}
        self.flight_visibility: dict[str, bool] = {}
        self.settings = QSettings("ASTERIX", "FlightTracker")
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

        title = QLabel("Descodificador de missatges ASTERIX i visualitzador de vols")
        title.setStyleSheet("font-size: 20px; font-weight: 600;")
        title.setWordWrap(True)
        sidebar_layout.addWidget(title)
        aircraft_note = QLabel(
            "Tria o arrossega fitxers ASTERIX a la finestra. De CAT048 "
            "només es mostren els plots Mode S i el transponder fix."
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
        airport_button = QPushButton("Centra a l'Aeroport")
        airport_button.setToolTip(
            "Centra la càmera sobre l'aeroport de Barcelona per seguir "
            "els enlairaments i els aterratges"
        )
        airport_button.clicked.connect(self.map_view.center_on_airport)
        controls.addWidget(airport_button)
        self.labels_checkbox = QCheckBox("Mostra etiquetes")
        self.labels_checkbox.setChecked(True)
        self.labels_checkbox.toggled.connect(self.map_view.set_labels_visible)
        controls.addWidget(self.labels_checkbox)
        self.trails_checkbox = QCheckBox("Mostra trajectòries")
        self.trails_checkbox.setChecked(True)
        self.trails_checkbox.setToolTip(
            "Mostra o amaga les trajectòries dels avions"
        )
        self.trails_checkbox.toggled.connect(self.map_view.set_trails_visible)
        controls.addWidget(self.trails_checkbox)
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
            '<span style="color:#007BFF">● Radar</span>&nbsp;&nbsp;'
            '<span style="color:#FF6D00">● ADS-B</span>'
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
        for label, speed in self.playback_speed_options:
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
            checkbox.toggled.connect(self.refresh_asterix_messages_view)
            filters_layout.addWidget(checkbox)

        target_type_layout = QHBoxLayout()
        target_type_layout.addWidget(
            QLabel("Tipus d'objectiu CAT048 (cap selecció: tots):")
        )
        self.asterix_report_type_filters = {
            "show_pure_blanc": QCheckBox("Mostra blancs purs"),
            "show_fixed_transponder": QCheckBox("Mostra transponder fix"),
            "hide_pure_blanc": QCheckBox("Elimina blancs purs"),
            "hide_fixed_transponder": QCheckBox("Elimina transponder fix"),
        }
        # "Mostra X" i "Elimina X" són excloents entre si.
        opposite_filters = {
            "show_pure_blanc": "hide_pure_blanc",
            "hide_pure_blanc": "show_pure_blanc",
            "show_fixed_transponder": "hide_fixed_transponder",
            "hide_fixed_transponder": "show_fixed_transponder",
        }
        # Condició exacta de cada filtre (es mostra en passar el ratolí per sobre).
        pure_blanc_condition = (
            "Blanc pur: missatge CAT048 amb algun registre amb I048/020 TYP = 0, 1, 2 o 3\n"
            "(No detection, Single PSR, Single SSR, SSR + PSR), és a dir, sense Mode S."
        )
        fixed_transponder_condition = (
            "Transponder fix: registre CAT048 amb I048/020 RAB = 1 (Report from field monitor)\n"
            "o amb codi Mode 3/A (I048/070) = 7777."
        )
        tooltips = {
            "show_pure_blanc": f"{pure_blanc_condition}\nMostra només aquests missatges (només CAT048).",
            "hide_pure_blanc": f"{pure_blanc_condition}\nElimina aquests missatges; el CAT021 no es veu afectat.",
            "show_fixed_transponder": f"{fixed_transponder_condition}\nMostra només aquests registres (només CAT048).",
            "hide_fixed_transponder": f"{fixed_transponder_condition}\nElimina aquests registres; el CAT021 no es veu afectat.",
        }
        for key, checkbox in self.asterix_report_type_filters.items():
            checkbox.setToolTip(tooltips[key])
            checkbox.toggled.connect(
                lambda checked, opposite=opposite_filters[key]: (
                    self.on_target_type_filter_toggled(checked, opposite)
                )
            )
            target_type_layout.addWidget(checkbox)
        target_type_layout.addStretch(1)
        filters_layout.addWidget(QLabel("Target Identification:"))
        self.asterix_target_identification_filter = QLineEdit()
        self.asterix_target_identification_filter.setPlaceholderText(
            "Filtra per identificació…"
        )
        self.asterix_target_identification_filter.setClearButtonEnabled(True)
        self.asterix_target_identification_filter.textChanged.connect(
            self.refresh_asterix_messages_view
        )
        filters_layout.addWidget(self.asterix_target_identification_filter)
        filters_layout.addStretch(1)
        self.export_csv_button = QPushButton("Exporta missatges CSV…")
        self.export_csv_button.setToolTip("Ctrl+E")
        self.export_csv_button.setEnabled(False)
        self.export_csv_button.clicked.connect(self.export_csv)
        filters_layout.addWidget(self.export_csv_button)
        messages_layout.addLayout(filters_layout)
        messages_layout.addLayout(target_type_layout)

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
        self.refresh_asterix_messages_view()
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

        self.setup_shortcuts()
        self.set_flights([])

    def setup_shortcuts(self) -> None:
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

    def is_busy(self) -> bool:
        return self.decode_thread is not None or self.csv_thread is not None

    def set_busy(self, busy: bool) -> None:
        self.choose_file_button.setEnabled(not busy)
        self.busy_bar.setVisible(busy)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls() and not self.is_busy():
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
        if self.is_busy():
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
        if self.is_busy():
            return

        file_names, _ = QFileDialog.getOpenFileNames(
            self,
            "Tria un o més fitxers ASTERIX",
            self.settings.value("last_dir", "", type=str),
            "Fitxers ASTERIX (*.ast);;Tots els fitxers (*)",
        )
        if not file_names:
            return
        self.settings.setValue("last_dir", str(Path(file_names[0]).parent))
        self.load_files(file_names)

    def load_files(self, file_names: list[str]) -> None:
        if self.is_busy():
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
        self.filter_to_region = filter_to_region

        file_paths = [Path(file_name) for file_name in file_names]
        self.selected_file_names = [path.name for path in file_paths]
        self.selected_file_label.setText(
            f"Descodificant {len(file_paths)} fitxer(s): "
            + ", ".join(self.selected_file_names)
        )
        self.asterix_messages = []
        self.asterix_columns = []
        self.refresh_asterix_messages_view()
        self.show_messages_button.setEnabled(False)
        self.export_csv_button.setEnabled(False)
        self.set_flights([])
        if self.filter_to_region:
            self.position_count.setText(
                "Descodificant missatges ASTERIX de la regió..."
            )
        else:
            self.position_count.setText("Descodificant missatges ASTERIX...")
        self.set_busy(True)

        thread = QThread(self)
        worker = AsterixDecodeWorker(file_paths, filter_to_region)
        worker.moveToThread(thread)
        worker.succeeded.connect(self.on_decode_success)
        worker.failed.connect(self.on_decode_failure)
        worker.finished.connect(thread.quit)
        thread.started.connect(worker.run)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self.on_decode_thread_finished)
        thread.finished.connect(thread.deleteLater)
        self.decode_thread = thread
        self.decode_worker = worker
        thread.start()

    @Slot(object, object, object, float)
    def on_decode_success(
        self,
        messages: list[AsterixMessage],
        flights: list[Flight],
        columns: list[CsvColumn],
        elapsed_seconds: float,
    ) -> None:
        self.asterix_messages = messages
        self.asterix_columns = columns
        self.refresh_asterix_messages_view()
        self.selected_file_label.setText(", ".join(self.selected_file_names))
        self.show_messages_button.setEnabled(bool(messages))
        self.set_flights(flights)
        self.position_count.setText(
            f"Missatges descodificats: {len(messages)}\n"
            f"Vols amb posició: {len(self.flights_with_history)}"
        )
        if not messages:
            if self.filter_to_region:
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
    def on_decode_failure(self, error: str) -> None:
        self.position_count.setText("No s'han pogut descodificar els fitxers.")
        QMessageBox.critical(
            self,
            "Error en descodificar els fitxers",
            error,
        )

    @Slot()
    def on_decode_thread_finished(self) -> None:
        self.decode_thread = None
        self.decode_worker = None
        self.set_busy(False)

    def show_asterix_messages(self) -> None:
        if not self.asterix_messages or not self.asterix_columns:
            return

        self.content_tabs.setCurrentIndex(1)

    def refresh_asterix_messages_view(self) -> None:
        messages, message_numbers = self.filtered_numbered_asterix_messages()
        # Els filtres de tipus de blanc treballen per registre (un missatge pot portar
        # diversos registres), així que també es mostra el recompte de registres: és el
        # que quadra exactament entre "Mostra" i "Elimina".
        shown_records = sum(len(message.records) for message in messages)
        total_records = sum(len(message.records) for message in self.asterix_messages)
        self.asterix_messages_count.setText(
            f"Missatges mostrats: {len(messages)} / {len(self.asterix_messages)}"
            f"  ·  Registres: {shown_records} / {total_records}"
        )
        model = AsterixMessagesTableModel(
            messages, message_numbers, self.asterix_columns, self.asterix_table
        )
        self.asterix_table.setModel(model)
        if self.asterix_table_model is not None:
            self.asterix_table_model.deleteLater()
        self.asterix_table_model = model
        self.export_csv_button.setEnabled(
            bool(messages) and self.csv_thread is None
        )

    def filtered_asterix_messages(self) -> list[AsterixMessage]:
        return self.filtered_numbered_asterix_messages()[0]

    def filtered_numbered_asterix_messages(
        self,
    ) -> tuple[list[AsterixMessage], Sequence[int]]:
        categories = {
            category
            for category, checkbox in self.asterix_category_filters.items()
            if checkbox.isChecked()
        }
        type_filters = self.asterix_report_type_filters
        return filter_numbered_asterix_messages(
            self.asterix_messages,
            categories,
            show_pure_blanc=type_filters["show_pure_blanc"].isChecked(),
            show_fixed_transponder=type_filters["show_fixed_transponder"].isChecked(),
            hide_pure_blanc=type_filters["hide_pure_blanc"].isChecked(),
            hide_fixed_transponder=type_filters["hide_fixed_transponder"].isChecked(),
            target_identification=self.asterix_target_identification_filter.text(),
        )

    def on_target_type_filter_toggled(self, checked: bool, opposite: str) -> None:
        if checked:
            opposite_checkbox = self.asterix_report_type_filters[opposite]
            opposite_checkbox.blockSignals(True)
            opposite_checkbox.setChecked(False)
            opposite_checkbox.blockSignals(False)
        self.refresh_asterix_messages_view()

    def csv_filters_suffix(self) -> str:
        """Retorna un sufix per al nom del CSV amb els filtres aplicats."""
        parts: list[str] = []
        if self.filter_to_region:
            parts.append("regio")
        parts.extend(
            category.name
            for category, checkbox in self.asterix_category_filters.items()
            if checkbox.isChecked()
        )
        type_labels = {
            "show_pure_blanc": "nomes-blancs-purs",
            "show_fixed_transponder": "nomes-transponder-fix",
            "hide_pure_blanc": "sense-blancs-purs",
            "hide_fixed_transponder": "sense-transponder-fix",
        }
        parts.extend(
            label
            for key, label in type_labels.items()
            if self.asterix_report_type_filters[key].isChecked()
        )
        target_identification = re.sub(
            r"[^A-Za-z0-9-]+",
            "-",
            self.asterix_target_identification_filter.text().strip(),
        ).strip("-")
        if target_identification:
            parts.append(f"TI-{target_identification}")
        return "".join(f"_{part}" for part in parts)

    def export_csv(self) -> None:
        messages = self.filtered_asterix_messages()
        if not messages:
            return

        # Només les columnes de les categories marcades al filtre (les comunes i les WGS84,
        # que tenen categoria None, es mantenen sempre). Sense cap categoria marcada, totes.
        categories = {
            category
            for category, checkbox in self.asterix_category_filters.items()
            if checkbox.isChecked()
        }
        available_columns = [
            column
            for column in self.asterix_columns
            if not categories or column[0] is None or column[0] in categories
        ]

        # L'usuari tria quins Data Items / columnes s'exporten. Es recorda per a la propera vegada.
        dialog = ColumnSelectionDialog(
            available_columns, self.csv_excluded_columns, self
        )
        if dialog.exec() != ColumnSelectionDialog.DialogCode.Accepted:
            return
        columns = dialog.selected_columns()
        # Només actualitzem les columnes que es mostraven al diàleg; les d'altres categories
        # amagades pel filtre conserven l'estat que tenien.
        self.csv_excluded_columns = (
            self.csv_excluded_columns - set(available_columns)
        ) | dialog.excluded_columns()

        default_file_name = (
            f"{Path(self.selected_file_names[0]).stem}"
            f"_missatges_decodificats{self.csv_filters_suffix()}.csv"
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
        self.set_busy(True)
        thread = QThread(self)
        worker = AsterixCsvWorker(
            messages, columns, file_path
        )
        worker.moveToThread(thread)
        worker.succeeded.connect(self.on_csv_export_success)
        worker.failed.connect(self.on_csv_export_failure)
        worker.finished.connect(thread.quit)
        thread.started.connect(worker.run)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self.on_csv_thread_finished)
        thread.finished.connect(thread.deleteLater)
        self.csv_thread = thread
        self.csv_worker = worker
        thread.start()

    @Slot(str)
    def on_csv_export_success(self, file_name: str) -> None:
        QMessageBox.information(
            self,
            "Exportació completada",
            f"S'han exportat els missatges ASTERIX a {file_name}.",
        )

    @Slot(str)
    def on_csv_export_failure(self, error: str) -> None:
        QMessageBox.critical(
            self,
            "Error en exportar els missatges ASTERIX",
            error,
        )

    @Slot()
    def on_csv_thread_finished(self) -> None:
        self.csv_thread = None
        self.csv_worker = None
        self.set_busy(False)
        self.export_csv_button.setEnabled(
            bool(self.filtered_asterix_messages())
        )

    def set_flights(self, flights: list[Flight]) -> None:
        self.playback_timer.stop()
        self.play_button.setText("▶ Reprodueix")
        self.flights_with_history = [
            (flight, points)
            for flight in flights
            if (points := valid_history(flight, self.filter_to_region))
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
        self.flight_visibility = {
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

    def update_map(self, *args: object, fit: bool = False) -> None:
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
        self.sync_flight_list(active_flights)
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
        self.update_playback_markers()
        visible_active_flights = [
            flight
            for flight in active_flights
            if flight.track_id in self.current_positions
        ]
        self.sync_flight_list(visible_active_flights)
        self.update_selection_details()
        selected = self.selected_flights()
        point_count = sum(len(points) for _, points in selected)
        self.metrics.setText(
            f"Vols descodificats: {self.total_flights}\n"
            f"Vols al mapa: {len(selected)}\n"
            f"Punts de trajectòria: {point_count}\n"
            f"Missatges ASTERIX: {len(self.asterix_messages)}"
        )
        if fit:
            visible_selected = self.selected_flights()
            visible_selected_ids = {
                flight.track_id for flight, _ in visible_selected
            }
            history_points = [
                point
                for flight, points in visible_selected
                for point in points
            ]
            self.map_view.fit_to_flights(
                visible_selected_ids, history_points
            )
        self.update_timeline_label()

    def sync_flight_list(self, active_flights: list[Flight]) -> None:
        for index in range(self.flight_list.count()):
            item = self.flight_list.item(index)
            track_id = item.data(Qt.ItemDataRole.UserRole)
            self.flight_visibility[track_id] = (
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
                    if self.flight_visibility.get(flight.track_id, True)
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
            if not airport_playback_position_visible(point, heading):
                continue
            positions[track_id] = (point, heading)

        self.map_view.update_playback_positions(positions)
        self.current_positions = positions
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
            self.update_playback_position()
        self.playback_speed = self.playback_speed_options[index][1]
        if was_playing and self.playback_timer.isActive():
            self.playback_start_position = self.playback_position
            self.playback_clock.restart()

    def toggle_playback(self) -> None:
        if not self.timeline_timestamps:
            return
        if self.playback_timer.isActive():
            self.update_playback_position()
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
        self.update_playback_position()

    def update_playback_position(self) -> None:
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
    def seek_duration_seconds() -> int:
        modifiers = QApplication.keyboardModifiers()
        if bool(modifiers & Qt.KeyboardModifier.ControlModifier):
            return 300
        if bool(modifiers & Qt.KeyboardModifier.ShiftModifier):
            return 60
        return 10

    def seek_playback(self, direction: int) -> None:
        if not self.timeline_timestamps:
            return
        if self.playback_timer.isActive():
            self.update_playback_position()

        max_frame = self.timeline_slider.maximum()
        frame_delta = max(
            1,
            round(
                max_frame
                * self.seek_duration_seconds()
                / self.simulation_duration_seconds
            ),
        )
        target_frame = min(
            max(self.current_frame + direction * frame_delta, 0),
            max_frame,
        )
        self.timeline_slider.setValue(target_frame)

    def step_backward(self) -> None:
        self.seek_playback(-1)

    def step_forward(self) -> None:
        self.seek_playback(1)

    def fit_map(self) -> None:
        self.fit_to_selected_flights()

    def fit_to_selected_flights(self) -> None:
        selected = self.selected_flights()
        selected_ids = {flight.track_id for flight, _ in selected}
        history_points = [point for _, points in selected for point in points]
        self.map_view.fit_to_flights(selected_ids, history_points)

    def select_map_flight(self, current: QListWidgetItem | None, previous: QListWidgetItem | None) -> None:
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

    def set_visible_check_state(self, state: Qt.CheckState) -> None:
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
        self.set_visible_check_state(Qt.CheckState.Checked)

    def clear_selection(self) -> None:
        self.set_visible_check_state(Qt.CheckState.Unchecked)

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
        ]
        playback_points = self.playback_points.get(track_id, [])
        is_active = flight_is_active(
            playback_points,
            self.current_frame,
            self.playback_frame_indices.get(track_id, []),
        )
        position = self.current_positions.get(track_id)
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
