from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtWidgets import QWidget

import bootstrap_path  # noqa: F401  (makes `main` importable)
from main import (
    AsterixMessage,
    CategoryMessage,
    CsvColumn,
    DataItemType,
    format_asterix_csv_row,
    get_asterix_csv_header_rows,
    get_item_values,
    is_cat048_aircraft_report,
    is_cat048_fixed_transponder_report,
    is_cat048_mode_s_report,
)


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
        return 0 if parent.isValid() else len(self.columns) + 1

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> str | None:
        if not index.isValid() or role != Qt.ItemDataRole.DisplayRole:
            return None

        if index.row() < len(self.header_rows):
            if index.column() == 0:
                return "CAT" if index.row() == 0 else ""
            return self.header_rows[index.row()][index.column() - 1]

        message_row = index.row() - len(self.header_rows)
        if index.column() == 0:
            return self.messages[message_row].category.name

        if message_row != self._cached_message_row:
            self._cached_values = format_asterix_csv_row(self.messages[message_row], self.columns)
            self._cached_message_row = message_row

        value = self._cached_values[index.column() - 1]
        return "" if value is None else str(value)


def _cat048_target_type(record) -> tuple[bool, bool]:
    # (is_pure_blanc, is_fixed_transponder) for a CAT048 record.
    report_descriptor = get_item_values(record, DataItemType.I048_020.value)
    report_type = report_descriptor.get("TYP") if report_descriptor else None
    report_origin = report_descriptor.get("RAB") if report_descriptor else None
    mode_3a_values = get_item_values(record, DataItemType.I048_070.value)
    mode_3a = mode_3a_values.get("MODE 3A") if mode_3a_values else None
    is_pure_blanc = is_cat048_aircraft_report(
        report_type
    ) and not is_cat048_mode_s_report(report_type)
    is_fixed_transponder = is_cat048_fixed_transponder_report(
        report_origin, mode_3a
    )
    return is_pure_blanc, is_fixed_transponder


def _record_identification(category: CategoryMessage, record) -> str | None:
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
    # Category filter: keeps whole messages of the selected categories (all
    # when none is selected). The target type filters only apply to CAT048
    # records: "show" keeps only the selected types (OR between them) and
    # "hide" drops them; CAT021 records are never affected by them.
    show_types = show_pure_blanc or show_fixed_transponder
    hide_types = hide_pure_blanc or hide_fixed_transponder
    filter_target_type = show_types or hide_types
    target_identification = target_identification.strip().casefold()
    filter_target_identification = bool(target_identification)
    filter_records = filter_target_type or filter_target_identification
    filtered_messages = []

    for message in messages:
        if categories and message.category not in categories:
            continue

        if not filter_records:
            filtered_messages.append(message)
            continue

        type_applies = (
            filter_target_type and message.category is CategoryMessage.CAT048
        )
        records = []
        for record in message.records:
            if filter_target_identification:
                value = _record_identification(message.category, record)
                if value is None or target_identification not in value.casefold():
                    continue

            if type_applies:
                is_pure_blanc, is_fixed_transponder = _cat048_target_type(record)
                if show_types and not (
                    (show_pure_blanc and is_pure_blanc)
                    or (show_fixed_transponder and is_fixed_transponder)
                ):
                    continue
                if (hide_pure_blanc and is_pure_blanc) or (
                    hide_fixed_transponder and is_fixed_transponder
                ):
                    continue
            records.append(record)

        if len(records) == len(message.records):
            filtered_messages.append(message)
        elif records:
            filtered_messages.append(
                AsterixMessage(message.category, message.length, records)
            )

    return filtered_messages
