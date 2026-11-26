from __future__ import annotations

import signal
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from flight_window import FlightWindow


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("Descodificador de missatges ASTERIX i visualitzador de vols")
    try:
        window = FlightWindow()
    except (OSError, ValueError) as error:
        QMessageBox.critical(None, "Error en carregar el mapa", f"No s'ha pogut llegir la cartografia local:\n{error}")
        return 1
    window.show()

    # Ctrl+C a la terminal: tanquem l'aplicació de manera neta en lloc de llançar un
    # KeyboardInterrupt dins del codi que s'estigui executant (per exemple, un moviment del ratolí).
    signal.signal(signal.SIGINT, lambda *_: app.quit())
    # Mentre Qt espera esdeveniments, Python no pot atendre la senyal; aquest temporitzador
    # li torna el control cada 200 ms perquè la pugui processar.
    signal_timer = QTimer()
    signal_timer.timeout.connect(lambda: None)
    signal_timer.start(200)

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
