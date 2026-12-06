# ---------------------------------------------------------------------------
# Descodificador ASTERIX i visualitzador de vols - PGTA (UPC)
# Ús d'IA: en el desenvolupament d'aquest codi s'han fet servir eines
# d'intel·ligència artificial (Claude d'Anthropic, GitHub Copilot i Codex
# d'OpenAI) com a suport per escriure, revisar, optimitzar i documentar el
# codi. L'equip del projecte n'ha revisat el resultat.
# ---------------------------------------------------------------------------

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

import bootstrap_path  # noqa: F401  (makes `csv_export` importable)
from csv_export import CsvColumn, get_asterix_csv_header_rows


class ColumnSelectionDialog(QDialog):
    """
    Diàleg per triar quins Data Items (i quins subcamps de cada un) s'exporten al CSV.
    Cada Data Item és una branca de l'arbre i els seus subcamps (les columnes) en són les fulles;
    marcar o desmarcar el Data Item marca o desmarca totes les seves columnes.
    """

    COLUMN_ROLE = Qt.ItemDataRole.UserRole

    def __init__(self, columns: list[CsvColumn], excluded_columns: set[CsvColumn], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Columnes a exportar")
        self.resize(520, 640)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Tria els Data Items i les columnes que vols exportar al CSV:"))

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Data Item / columna", "Categoria"])
        self.tree.setColumnWidth(0, 340)
        layout.addWidget(self.tree, 1)

        # Agrupem les columnes pel seu Data Item, mantenint l'ordre del CSV.
        category_headers, item_headers, subfield_names = get_asterix_csv_header_rows(columns)
        groups: dict[tuple[str, str], QTreeWidgetItem] = {}
        self.column_items: list[QTreeWidgetItem] = []
        for column, category_label, item_label, subfield_name in zip(columns, category_headers, item_headers, subfield_names):
            key = (category_label, item_label)
            group = groups.get(key)
            if group is None:
                group = QTreeWidgetItem(self.tree, [item_label or "Posició calculada", category_label])
                group.setFlags(group.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsAutoTristate)
                groups[key] = group
            child = QTreeWidgetItem(group, [subfield_name, ""])
            child.setFlags(child.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            child.setCheckState(0, Qt.CheckState.Unchecked if column in excluded_columns else Qt.CheckState.Checked)
            child.setData(0, self.COLUMN_ROLE, column)
            self.column_items.append(child)

        buttons_row = QHBoxLayout()
        select_all = QPushButton("Marca-ho tot")
        select_all.clicked.connect(lambda: self.set_all(Qt.CheckState.Checked))
        select_none = QPushButton("Desmarca-ho tot")
        select_none.clicked.connect(lambda: self.set_all(Qt.CheckState.Unchecked))
        expand = QPushButton("Desplega")
        expand.clicked.connect(self.tree.expandAll)
        collapse = QPushButton("Plega")
        collapse.clicked.connect(self.tree.collapseAll)
        for button in (select_all, select_none, expand, collapse):
            buttons_row.addWidget(button)
        buttons_row.addStretch(1)
        layout.addLayout(buttons_row)

        self.selection_label = QLabel()
        layout.addWidget(self.selection_label)

        self.dialog_buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.dialog_buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Exporta")
        self.dialog_buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancel·la")
        self.dialog_buttons.accepted.connect(self.accept)
        self.dialog_buttons.rejected.connect(self.reject)
        layout.addWidget(self.dialog_buttons)

        self.tree.itemChanged.connect(self.update_selection_label)
        self.update_selection_label()

    def set_all(self, state: Qt.CheckState) -> None:
        for index in range(self.tree.topLevelItemCount()):
            self.tree.topLevelItem(index).setCheckState(0, state)

    def update_selection_label(self, *_: object) -> None:
        selected = sum(item.checkState(0) == Qt.CheckState.Checked for item in self.column_items)
        self.selection_label.setText(f"Columnes seleccionades: {selected} / {len(self.column_items)}")
        # Sense cap columna no té sentit exportar.
        self.dialog_buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(selected > 0)

    def selected_columns(self) -> list[CsvColumn]:
        """Les columnes marcades, en el mateix ordre que al CSV."""
        return [item.data(0, self.COLUMN_ROLE) for item in self.column_items if item.checkState(0) == Qt.CheckState.Checked]

    def excluded_columns(self) -> set[CsvColumn]:
        """Les columnes desmarcades (per recordar-les a la propera exportació)."""
        return {item.data(0, self.COLUMN_ROLE) for item in self.column_items if item.checkState(0) != Qt.CheckState.Checked}
