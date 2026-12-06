# ---------------------------------------------------------------------------
# Descodificador ASTERIX i visualitzador de vols - PGTA (UPC)
# Ús d'IA: en el desenvolupament d'aquest codi s'han fet servir eines
# d'intel·ligència artificial (Claude d'Anthropic, GitHub Copilot i Codex
# d'OpenAI) com a suport per escriure, revisar, optimitzar i documentar el
# codi. L'equip del projecte n'ha revisat el resultat.
# ---------------------------------------------------------------------------

from __future__ import annotations

import multiprocessing
import os
import signal
import sys

# A l'.exe sense consola, sys.stdout i sys.stderr són None i l'aplicació es tancava sola als pocs
# segons. Els redirigim a 'devnull' perquè qualsevol escriptura no la faci caure.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")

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
    # Necessari a l'.exe (PyInstaller): la descodificació en paral·lel crea processos fills que
    # tornen a executar aquest fitxer; freeze_support() fa que facin la feina en lloc d'obrir
    # una altra finestra. Fora de l'.exe no fa res.
    multiprocessing.freeze_support()
    raise SystemExit(main())
