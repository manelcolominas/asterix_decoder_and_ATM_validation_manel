# ---------------------------------------------------------------------------
# Descodificador ASTERIX i visualitzador de vols - PGTA (UPC)
# Ús d'IA: en el desenvolupament d'aquest codi s'han fet servir eines
# d'intel·ligència artificial (Claude d'Anthropic, GitHub Copilot i Codex
# d'OpenAI) com a suport per escriure, revisar, optimitzar i documentar el
# codi. L'equip del projecte n'ha revisat el resultat.
# ---------------------------------------------------------------------------

from __future__ import annotations

from pathlib import Path

from asterix_decoder import run_pipeline


def run_app():
    """
    És el punt d'entrada del programa: agafa el fitxer ASTERIX d'exemple i el passa per tot el procés de descodificació.

    Inputs:
        - Cap.

    Outputs:
        - La llista de missatges ASTERIX descodificats.
    """
    # binary_file_path = Path("inputs") / "asterix_radar.ast" # només radar (CAT048)
    # binary_file_path = Path("inputs") / "asterix_adsb.ast" # només ADS-B (CAT021)
    binary_file_path = Path("inputs") / "asterix_combinado.ast" # radar i ADS-B junts (CAT048 + CAT021)
    asterix_messages = run_pipeline(binary_file_path)
    return asterix_messages


# Si executem aquest fitxer directament, arrenca el programa, però necessites tenir la carpeta /inputs amb fitxers Asterix dins de la carpeta del projecte. Si només vols importar les funcions, no s'executa res.
if __name__ == "__main__":
    run_app()
