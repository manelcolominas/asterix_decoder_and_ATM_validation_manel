# ---------------------------------------------------------------------------
# Descodificador ASTERIX i visualitzador de vols - PGTA (UPC)
# Ús d'IA: en el desenvolupament d'aquest codi s'han fet servir eines
# d'intel·ligència artificial (Claude d'Anthropic, GitHub Copilot i Codex
# d'OpenAI) com a suport per escriure, revisar, optimitzar i documentar el
# codi. L'equip del projecte n'ha revisat el resultat.
# ---------------------------------------------------------------------------

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtWidgets import QWidget

import bootstrap_path  # noqa: F401  (makes `asterix_decoder` and `csv_export` importable)
from asterix_decoder import (
    AsterixMessage,
    CategoryMessage,
    DataItemType,
    get_item_values,
    is_cat048_fixed_transponder_report,
    is_cat048_pure_blanc_report,
)
from csv_export import (
    CsvColumn,
    format_asterix_csv_row,
    get_asterix_csv_header_rows,
)


class AsterixMessagesTableModel(QAbstractTableModel):
    # Columnes fixes de l'esquerra, abans de les columnes del CSV.
    NUMBER_COLUMN = 0
    CATEGORY_COLUMN = 1
    FIXED_COLUMNS = 2

    def __init__(self, messages: list[AsterixMessage], message_numbers: Sequence[int], columns: list[CsvColumn], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.messages = messages
        # Número de cada missatge (1, 2, 3...) dins de la llista descodificada; es manté encara que
        # els filtres n'amaguin alguns, així sempre se sap quin missatge és.
        self.message_numbers = message_numbers
        self.columns = columns
        self.header_rows = get_asterix_csv_header_rows(self.columns)
        self.cached_message_row = -1
        self.cached_values: list[object] = []

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.messages) + len(self.header_rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.columns) + self.FIXED_COLUMNS

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> str | None:
        if not index.isValid() or role != Qt.ItemDataRole.DisplayRole:
            return None

        column = index.column()
        if index.row() < len(self.header_rows):
            if column == self.NUMBER_COLUMN:
                return "Nº MISSATGE" if index.row() == 0 else ""
            if column == self.CATEGORY_COLUMN:
                return "CAT" if index.row() == 0 else ""
            return self.header_rows[index.row()][column - self.FIXED_COLUMNS]

        message_row = index.row() - len(self.header_rows)
        if column == self.NUMBER_COLUMN:
            return str(self.message_numbers[message_row])
        if column == self.CATEGORY_COLUMN:
            return self.messages[message_row].category.name

        if message_row != self.cached_message_row:
            self.cached_values = format_asterix_csv_row(self.messages[message_row], self.columns)
            self.cached_message_row = message_row

        value = self.cached_values[column - self.FIXED_COLUMNS]
        return "" if value is None else str(value)


def cat048_target_type(record) -> tuple[bool, bool]:
    # (is_pure_blanc, is_fixed_transponder) for a CAT048 record.
    report_descriptor = get_item_values(record, DataItemType.I048_020.value)
    report_type = report_descriptor.get("TYP") if report_descriptor else None
    report_origin = report_descriptor.get("RAB") if report_descriptor else None
    mode_3a_values = get_item_values(record, DataItemType.I048_070.value)
    mode_3a = mode_3a_values.get("MODE 3A") if mode_3a_values else None
    is_pure_blanc = is_cat048_pure_blanc_report(report_type)
    is_fixed_transponder = is_cat048_fixed_transponder_report(
        report_origin, mode_3a
    )
    return is_pure_blanc, is_fixed_transponder


def record_identification(category: CategoryMessage, record) -> str | None:
    if category is CategoryMessage.CAT021:
        item_type, field_name = DataItemType.I021_170, "TARGET IDENTIFICATION"
    elif category is CategoryMessage.CAT048:
        item_type, field_name = DataItemType.I048_240, "AIRCRAFT IDENTIFICATION"
    else:
        return None
    identification = get_item_values(record, item_type.value)
    value = identification.get(field_name) if identification is not None else None
    return value if isinstance(value, str) else None


def filter_asterix_messages(
    messages: list[AsterixMessage],
    categories: set[CategoryMessage],
    show_pure_blanc: bool = False,
    show_fixed_transponder: bool = False,
    hide_pure_blanc: bool = False,
    hide_fixed_transponder: bool = False,
    target_identification: str = "",
) -> list[AsterixMessage]:
    return filter_numbered_asterix_messages(
        messages,
        categories,
        show_pure_blanc,
        show_fixed_transponder,
        hide_pure_blanc,
        hide_fixed_transponder,
        target_identification,
    )[0]


def filter_numbered_asterix_messages(
    messages: list[AsterixMessage],
    categories: set[CategoryMessage],
    show_pure_blanc: bool = False,
    show_fixed_transponder: bool = False,
    hide_pure_blanc: bool = False,
    hide_fixed_transponder: bool = False,
    target_identification: str = "",
) -> tuple[list[AsterixMessage], Sequence[int]]:
    # Same as filter_asterix_messages, but also returns the number (1, 2, 3...)
    # that each kept message has in the original list.
    # Category filter: keeps whole messages of the selected categories (all
    # when none is selected). The target type filters only apply to CAT048
    # messages: "show" keeps only the selected types (OR between them) and
    # "hide" drops them; "show" also leaves out every non-CAT048 message, and
    # "hide" never removes CAT021 messages. Pure
    # blanc works on whole messages (any record with TYP 0-3); fixed
    # transponder works record by record.
    show_types = show_pure_blanc or show_fixed_transponder
    hide_types = hide_pure_blanc or hide_fixed_transponder
    filter_target_type = show_types or hide_types
    target_identification = target_identification.strip().casefold()
    filter_target_identification = bool(target_identification)
    filter_records = filter_target_type or filter_target_identification
    if not categories and not filter_records:
        # No filters: every message is kept with its own number.
        return messages, range(1, len(messages) + 1)

    filtered_messages = []
    message_numbers = []

    for number, message in enumerate(messages, start=1):
        if categories and message.category not in categories:
            continue
        # Els tipus de blanc (blanc pur, transponedor fix) només existeixen a CAT048:
        # si es demana mostrar-ne algun, els missatges d'altres categories no hi surten.
        if show_types and message.category is not CategoryMessage.CAT048:
            continue

        if not filter_records:
            filtered_messages.append(message)
            message_numbers.append(number)
            continue

        type_applies = (
            filter_target_type and message.category is CategoryMessage.CAT048
        )
        # Blanc pur es decideix per missatge sencer: un missatge CAT048 és blanc pur si
        # algun dels seus registres té TYP = 0, 1, 2 o 3. "Mostra" el manté complet i
        # "Elimina" el treu complet, així els dos filtres són complementaris.
        message_is_pure_blanc = (
            type_applies
            and (show_pure_blanc or hide_pure_blanc)
            and any(cat048_target_type(record)[0] for record in message.records)
        )
        if hide_pure_blanc and message_is_pure_blanc:
            continue

        records = []
        for record in message.records:
            if filter_target_identification:
                value = record_identification(message.category, record)
                if value is None or target_identification not in value.casefold():
                    continue

            if type_applies:
                is_fixed_transponder = cat048_target_type(record)[1]
                if show_types and not (
                    (show_pure_blanc and message_is_pure_blanc)
                    or (show_fixed_transponder and is_fixed_transponder)
                ):
                    continue
                if hide_fixed_transponder and is_fixed_transponder:
                    continue
            records.append(record)

        if len(records) == len(message.records):
            filtered_messages.append(message)
            message_numbers.append(number)
        elif records:
            filtered_messages.append(
                AsterixMessage(message.category, message.length, records)
            )
            message_numbers.append(number)

    return filtered_messages, message_numbers
