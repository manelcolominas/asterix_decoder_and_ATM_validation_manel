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


def filter_asterix_messages(
    messages: list[AsterixMessage],
    categories: set[CategoryMessage],
    include_pure_blanc: bool,
    include_fixed_transponder: bool,
    target_identification: str = "",
) -> list[AsterixMessage]:
    filter_report_type = include_pure_blanc or include_fixed_transponder
    target_identification = target_identification.strip().casefold()
    filter_target_identification = bool(target_identification)
    filtered_messages = []

    for message in messages:
        if categories and message.category not in categories:
            continue

        records = message.records
        if filter_report_type or filter_target_identification:
            if filter_report_type and message.category is not CategoryMessage.CAT048:
                continue

            records = []
            for record in message.records:
                if filter_target_identification:
                    if message.category is CategoryMessage.CAT021:
                        item_type = DataItemType.I021_170
                        field_name = "TARGET IDENTIFICATION"
                    elif message.category is CategoryMessage.CAT048:
                        item_type = DataItemType.I048_240
                        field_name = "AIRCRAFT IDENTIFICATION"
                    else:
                        continue

                    identification = get_item_values(
                        record, item_type.value
                    )
                    value = (
                        identification.get(field_name)
                        if identification is not None
                        else None
                    )
                    if (
                        not isinstance(value, str)
                        or target_identification not in value.casefold()
                    ):
                        continue

                if filter_report_type:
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
                    mode_3a_values = get_item_values(
                        record, DataItemType.I048_070.value
                    )
                    is_fixed_transponder = is_cat048_fixed_transponder_report(
                        report_origin,
                        mode_3a_values.get("MODE 3A")
                        if mode_3a_values is not None
                        else None,
                    )
                    if not (
                        (include_pure_blanc and is_pure_blanc)
                        or (
                            include_fixed_transponder
                            and is_fixed_transponder
                        )
                    ):
                        continue
                records.append(record)

        if records or not (filter_report_type or filter_target_identification):
            filtered_messages.append(
                AsterixMessage(message.category, message.length, records)
            )

    return filtered_messages
