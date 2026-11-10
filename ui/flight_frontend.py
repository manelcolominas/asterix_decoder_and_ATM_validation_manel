from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication, QMessageBox

from flight_window import FlightWindow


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
