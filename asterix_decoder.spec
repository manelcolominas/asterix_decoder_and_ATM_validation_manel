# -*- mode: python ; coding: utf-8 -*-
# ---------------------------------------------------------------------------
# Descodificador ASTERIX i visualitzador de vols - PGTA (UPC)
# Ús d'IA: en el desenvolupament d'aquest codi s'han fet servir eines
# d'intel·ligència artificial (Claude d'Anthropic, GitHub Copilot i Codex
# d'OpenAI) com a suport per escriure, revisar, optimitzar i documentar el
# codi. L'equip del projecte n'ha revisat el resultat.
# ---------------------------------------------------------------------------
# Configuració de PyInstaller per generar l'executable de Windows.
# Ús (des de l'arrel del projecte):  python -m PyInstaller asterix_decoder.spec
# Resultat: dist/AsterixDecoder.exe

a = Analysis(
    ["ui/flight_frontend.py"],
    # L'arrel (asterix_decoder.py, csv_export.py) i ui/ (la resta de mòduls) han de ser importables.
    pathex=[".", "ui"],
    binaries=[],
    # aircraft_assets.py busca la icona a <carpeta del mòdul>/aircraft_svg/blueprint.svg.
    datas=[("ui/aircraft_svg/blueprint.svg", "aircraft_svg")],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "pandas", "PyQt5", "PyQt6"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="AsterixDecoder",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    console=False,  # aplicació de finestra: no s'obre cap consola
    disable_windowed_traceback=False,
)
