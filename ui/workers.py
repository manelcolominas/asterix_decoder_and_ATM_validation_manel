# ---------------------------------------------------------------------------
# Descodificador ASTERIX i visualitzador de vols - PGTA (UPC)
# Ús d'IA: en el desenvolupament d'aquest codi s'han fet servir eines
# d'intel·ligència artificial (Claude d'Anthropic, GitHub Copilot i Codex
# d'OpenAI) com a suport per escriure, revisar, optimitzar i documentar el
# codi. L'equip del projecte n'ha revisat el resultat.
# ---------------------------------------------------------------------------

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QObject, Signal, Slot

import bootstrap_path  # noqa: F401  (makes `asterix_decoder` and `csv_export` importable)
from flight import build_flights
from asterix_decoder import AsterixMessage, run_pipeline
from csv_export import (
    CsvColumn,
    export_asterix_messages_csv,
    get_asterix_csv_columns,
)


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
