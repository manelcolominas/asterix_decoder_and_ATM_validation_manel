# ---------------------------------------------------------------------------
# Descodificador ASTERIX i visualitzador de vols - PGTA (UPC)
# Ús d'IA: en el desenvolupament d'aquest codi s'han fet servir eines
# d'intel·ligència artificial (Claude d'Anthropic, GitHub Copilot i Codex
# d'OpenAI) com a suport per escriure, revisar, optimitzar i documentar el
# codi. L'equip del projecte n'ha revisat el resultat.
# ---------------------------------------------------------------------------

"""
Exportació dels missatges ASTERIX descodificats a CSV: quines columnes hi ha, com es mostren els valors
(codis en text, hores, decimals amb coma) i l'escriptura del fitxer. La taula de missatges de la
interfície també fa servir aquestes funcions per mostrar les mateixes files que el CSV.
"""
from __future__ import annotations

import csv
import json
from collections.abc import Iterator
from operator import attrgetter
from pathlib import Path
from typing import Any

from asterix_decoder import (
    AsterixMessage,
    CategoryMessage,
    CsvText,
    DataItem,
    DataItemType,
    DataRecord,
    cat048_position,
)


# Una columna del CSV es defineix per (categoria, item, nom del subcamp)
CsvColumn = tuple[CategoryMessage | None, DataItemType | None, str]
# Items de CAT021 i CAT048 que volen dir el mateix i comparteixen columna al CSV
COMMON_CSV_DATA_ITEM_PAIRS = (
    (
        (CategoryMessage.CAT048, DataItemType.I048_010),
        (CategoryMessage.CAT021, DataItemType.I021_010),
    ),
)

# Columnes extra del final del CSV amb la posició calculada de l'avió
WGS84_CSV_COLUMNS: tuple[CsvColumn, ...] = (
    (None, None, "LATITUDE"),
    (None, None, "LONGITUDE"),
    (None, None, "HEIGHT"),
)


def iter_csv_values(message: AsterixMessage) -> Iterator[tuple[tuple[CategoryMessage, DataItemType, str], int, Any]]:
    """
    Recorre tots els registres d'un missatge i va traient, un per un, tots els valors que han d'anar al CSV.

    Inputs:
        - message: el missatge ASTERIX a recórrer.

    Outputs:
        - Un generador que dona (columna, posició, valor) per a cada dada.
    """
    for record in message.records:
        for field in record.fields:
            yield from iter_item_csv_values(message.category, field.item)


def iter_item_csv_values(category: CategoryMessage, item: DataItem) -> Iterator[tuple[tuple[CategoryMessage, DataItemType, str], int, Any]]:
    """
    Treu tots els valors d'un Data Item per posar-los al CSV. Si un subcamp té més dades a dins (un diccionari), les 'desplega' i en fa columnes separades amb noms com 'SGV.GSS'.

    Inputs:
        - category: la categoria del missatge (CAT021 o CAT048).
        - item: el Data Item del qual es volen treure els valors.

    Outputs:
        - Un generador que dona (columna, posició, valor) per a cada valor.
    """
    for subfield in item.content:
        # (pila en lloc de recursió): fem servir una llista com a 'pila de feina pendent' per
        # desplegar els diccionaris dins de diccionaris. És més ràpid que una funció que es crida a si mateixa.
        # A més, tota la funció és un generador (yield): va donant els valors d'un en un sense crear llistes grans.
        pending = [(subfield.name, subfield.content)]
        while pending:
            name, content = pending.pop()
            if isinstance(content, dict):
                pending.extend((f"{name}.{nested_name}", nested_content) for nested_name, nested_content in reversed(tuple(content.items())))
            else:
                column = (category, item.item_type, name)
                yield column, subfield.pos, content


# Tipus de valor 'simples' que van directament a una columna (no cal desplegar-los)
# MOTIU (frozenset): comprovar si un tipus hi és és instantani, i com que mai canvia el fem 'congelat'.
CSV_LEAF_TYPES = frozenset({int, float, str, bool, type(None), list, tuple})
# (attrgetter): fa el mateix que 'lambda s: (s.pos, s.name)' però està fet en C
# i va més ràpid quan s'aplica a milions de subcamps.
SUBFIELD_POS_NAME = attrgetter("pos", "name")
SUBFIELD_CONTENT = attrgetter("content")


def csv_content_shape(content: Any) -> Any:
    """
    Mira la 'forma' d'un valor: si és un diccionari, en treu l'estructura de noms (sense els valors). Serveix per saber si dos items generarien les mateixes columnes.

    Inputs:
        - content: el contingut d'un subcamp.

    Outputs:
        - Una tupla amb l'estructura dels noms, o None si no és un diccionari.
    """
    if isinstance(content, dict):
        return tuple((name, csv_content_shape(value)) for name, value in content.items())
    return None


def csv_item_signature(category: CategoryMessage, item: DataItem) -> tuple:
    """
    Crea una 'empremta' d'un Data Item segons quines columnes generaria. Així, si ja hem vist un item amb la mateixa empremta, no cal tornar-lo a analitzar per buscar columnes noves (va més ràpid).

    Inputs:
        - category: la categoria del missatge.
        - item: el Data Item a analitzar.

    Outputs:
        - Una tupla que identifica l'estructura de l'item.
    """
    content = item.content
    signature = (category, item.item_type, tuple(map(SUBFIELD_POS_NAME, content)))
    if not CSV_LEAF_TYPES.issuperset(map(type, map(SUBFIELD_CONTENT, content))):
        signature += (tuple(csv_content_shape(subfield.content) for subfield in content))
    return signature


# Textos que es mostren al CSV i a la taula en lloc dels codis numèrics (copiats
# tal qual del document CAT048 v1.31). Només canvia el que es veu: per dins el
# valor continua sent un número, perquè els filtres comparen aquests números (TYP, RAB, V, G...).
# Textos que es repeteixen a molts subcamps
NO_YES = {0: "No", 1: "Yes"}
EP_VAL = {
    0: "{0} not populated",
    1: "{0} not populated",
    2: "{0} populated, not available",
    3: "{0} populated, available",
}
# MOTIU (diccionari amb clau (item, subcamp)): trobar el text d'un codi és un sol pas, i així
# el valor intern es queda numèric i el text només es posa a l'hora de mostrar-lo.
CSV_VALUE_LABELS: dict[tuple[DataItemType, str], dict[int, str]] = {
    # I048/020: tipus de detecció
    (DataItemType.I048_020, "TYP"): {
        0: "No detection", 
        1: "Single PSR detection", 
        2: "Single SSR detection", 
        3: "SSR + PSR detection", 
        4: "Single ModeS All-Call", 
        5: "Single ModeS Roll-Call", 
        6: "ModeS All-Call + PSR", 
        7: "ModeS Roll-Call + PSR"},
    (DataItemType.I048_020, "SIM"): {
        0: "Actual target report", 
        1: "Simulated target report"},
    (DataItemType.I048_020, "RDP"): {
        0: "Report from RDP Chain 1",
        1: "Report from RDP Chain 2"},
    (DataItemType.I048_020, "SPI"): {
        0: "Absence of SPI",
        1: "Special Position Identification"},
    (DataItemType.I048_020, "RAB"): {
        0: "Report from aircraft transponder",
        1: "Report from field monitor (fixed transponder)"},
    (DataItemType.I048_020, "TST"): {
        0: "Real target report",
        1: "Test target report"},
    (DataItemType.I048_020, "ERR"): {
        0: "No Extended Range",
        1: "Extended Range present"},
    (DataItemType.I048_020, "XPP"): {
        0: "No X-Pulse present",
        1: "X-Pulse present"},
    (DataItemType.I048_020, "ME"): {
        0: "No military emergency",
        1: "Military emergency"},
    (DataItemType.I048_020, "MI"): {
        0: "No military identification",
        1: "Military identification"},
    (DataItemType.I048_020, "FOE/FRI"): {
        0: "No Mode 4 interrogation",
        1: "Friendly target",
        2: "Unknown target",
        3: "No reply"},
    (DataItemType.I048_020, "ADSB"): {k: v.format("ADSB") for k, v in EP_VAL.items()},
    (DataItemType.I048_020, "SCN"): {k: v.format("SCN") for k, v in EP_VAL.items()},
    (DataItemType.I048_020, "PAI"): {k: v.format("PAI") for k, v in EP_VAL.items()},
    # I048/070: codi Mode 3/A (squawk)
    (DataItemType.I048_070, "V"): {
        0: "Code validated",
        1: "Code not validated"},
    (DataItemType.I048_070, "G"): {
        0: "Default",
        1: "Garbled code"},
    (DataItemType.I048_070, "L"): {
        0: "Mode-3/A code derived from the reply of the transponder",
        1: "Mode-3/A code not extracted during the last scan"},
    # I048/170: estat de la pista
    (DataItemType.I048_170, "CNF"): {
        0: "Confirmed Track",
        1: "Tentative Track"},
    (DataItemType.I048_170, "RAD"): {
        0: "Combined Track",
        1: "PSR Track",
        2: "SSR/Mode S Track",
        3: "Invalid",
    },
    (DataItemType.I048_170, "DOU"): {
        0: "Normal confidence",
        1: "Low confidence in plot to track association",
    },
    (DataItemType.I048_170, "MAH"): {
        0: "No horizontal man. sensed",
        1: "Horizontal man. sensed",
    },
    (DataItemType.I048_170, "CDM"): {
        0: "Maintaining",
        1: "Climbing",
        2: "Descending",
        3: "Unknown",
    },
    (DataItemType.I048_170, "TRE"): {
        0: "Track still alive",
        1: "End of track lifetime (last report for this track)",
    },
    (DataItemType.I048_170, "GHO"): {0: "True target track", 1: "Ghost target track"},
    (DataItemType.I048_170, "SUP"): NO_YES,
    (DataItemType.I048_170, "TCC"): {
        0: "Tracking performed in 'Radar Plane' (no slant range correction nor stereographical projection)",
        1: "Slant range correction and projection to a 2D reference plane tangential to the earth model at the radar site",
    },
    # I048/230: capacitats de comunicació i estat de vol
    (DataItemType.I048_230, "COM"): {
        0: "No communications capability (surveillance only)",
        1: "Comm. A and Comm. B capability",
        2: "Comm. A, Comm. B and Uplink ELM",
        3: "Comm. A, Comm. B, Uplink ELM and Downlink ELM",
        4: "Level 5 Transponder capability",
        5: "Not assigned",
        6: "Not assigned",
        7: "Not assigned",
    },
    (DataItemType.I048_230, "STAT"): {
        0: "No alert, no SPI, aircraft airborne",
        1: "No alert, no SPI, aircraft on ground",
        2: "Alert, no SPI, aircraft airborne",
        3: "Alert, no SPI, aircraft on ground",
        4: "Alert, SPI, aircraft airborne or on ground",
        5: "No alert, SPI, aircraft airborne or on ground",
        6: "Not assigned",
        7: "Unknown",
    },
    (DataItemType.I048_230, "SI"): {0: "SI-Code Capable", 1: "II-Code Capable"},
    (DataItemType.I048_230, "MSSC"): NO_YES,
    (DataItemType.I048_230, "ARC"): {0: "100 ft resolution", 1: "25 ft resolution"},
    (DataItemType.I048_230, "AIC"): NO_YES,
}

# Columnes que són una hora (segons des de mitjanit UTC); es mostren com hh:mm:ss.sss.
CSV_TIME_COLUMNS = frozenset({
    (DataItemType.I021_073, "TIME OF MESSAGE RECEPTION"),
    (DataItemType.I048_140, "ABSOLUTE TIMESTAMPING"),
})


def format_time_of_day(seconds: float) -> str:
    """
    Converteix un temps en segons des de mitjanit en un format llegible hh:mm:ss.mmm.

    Inputs:
        - seconds: segons des de mitjanit (UTC).

    Outputs:
        - Un text amb l'hora, per exemple '08:15:30.250'.
    """
    total_ms = round(seconds * 1000)
    hours, rest = divmod(total_ms, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    secs, millis = divmod(rest, 1000)
    return f"{hours % 24:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


def display_value(item_type: DataItemType, subfield_name: str, value: Any) -> Any:
    """
    Prepara un valor perquè l'usuari l'entengui: si és un codi (per exemple TYP = 5) el canvia pel seu significat en text, i si és una hora la posa en format hh:mm:ss.

    Inputs:
        - item_type: el Data Item d'on ve el valor.
        - subfield_name: el nom del subcamp.
        - value: el valor original.

    Outputs:
        - El valor tal com s'ha de mostrar (text o el mateix valor si no cal canviar-lo).
    """
    # Valor tal com el veu l'usuari: els codis passen a text i les hores a hh:mm:ss.
    labels = CSV_VALUE_LABELS.get((item_type, subfield_name))
    if labels is not None and isinstance(value, int):
        return labels.get(value, value)
    
    if (item_type, subfield_name) in CSV_TIME_COLUMNS and isinstance(value, (int, float)):
        return format_time_of_day(value)
    return value


# I048/250: si l'avió envia el BDS però el bit d'estat del valor és 0, el valor no és vàlid.
# Es distingeix del cas en què el BDS no s'ha enviat (llavors no hi ha valor i surt 'N/D').
BDS_NOT_VALID = CsvText("NO VÀLID")


def is_bds_value_column(item_type: DataItemType | None, subfield_name: str) -> bool:
    """Diu si la columna és un valor d'un BDS de l'I048/250 (no el REP ni els bits d'estat)."""
    return item_type is DataItemType.I048_250 and subfield_name != "REP" and not subfield_name.endswith("STATUS")


def format_csv_value(value: Any) -> Any:
    """
    Deixa un valor a punt per escriure'l al CSV: els buits es posen com 'N/D', les llistes/diccionaris es passen a text i els decimals es posen amb coma (per a l'Excel en català/castellà).

    Inputs:
        - value: el valor a formatar.

    Outputs:
        - El valor preparat per escriure al CSV.
    """
    if isinstance(value, CsvText):
        return str(value)
    if value is None or value == "":
        return "N/D"
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, float):
        return str(value).replace(".", ",")
    return value


def common_csv_item_pair(category: CategoryMessage | None, item_type: DataItemType | None ) -> tuple[tuple[CategoryMessage, DataItemType], tuple[CategoryMessage, DataItemType]] | None:
    """
    Comprova si un Data Item forma part d'una parella que comparteix columna al CSV (per exemple I021/010 i I048/010, que tots dos són SAC/SIC).

    Inputs:
        - category: la categoria (o None si ja és una columna comuna).
        - item_type: el Data Item a comprovar.

    Outputs:
        - La parella d'items si n'hi ha, o None si no en forma part.
    """
    for pair in COMMON_CSV_DATA_ITEM_PAIRS:
        is_common_marker = category is None and any(pair_item_type is item_type for _, pair_item_type in pair)
        if (category, item_type) in pair or is_common_marker:
            return pair
    return None


def get_asterix_csv_columns(asterix_messages: list[AsterixMessage]) -> list[CsvColumn]:
    """
    Decideix quines columnes tindrà el CSV i en quin ordre. Mira tots els missatges, apunta totes les dades que apareixen, junta les columnes comunes (com SAC/SIC) i al final hi afegeix latitud, longitud i alçada.

    Inputs:
        - asterix_messages: tots els missatges descodificats.

    Outputs:
        - La llista ordenada de columnes (categoria, item, nom del subcamp).
    """
    data_item_order = {
        item_type: index
        for index, item_type in enumerate(
            (
                DataItemType.I048_010,
                DataItemType.I048_140,
                DataItemType.I048_020,
                DataItemType.I048_040,
                DataItemType.I048_070,
                DataItemType.I048_090,
                DataItemType.I048_130,
                DataItemType.I048_170,
                DataItemType.I048_220,
                DataItemType.I048_240,
                DataItemType.I048_250,
                DataItemType.I048_161,
                DataItemType.I048_200,
                DataItemType.I048_230,
                DataItemType.I021_010,
                DataItemType.I021_040,
                DataItemType.I021_070,
                DataItemType.I021_073,
                DataItemType.I021_080,
                DataItemType.I021_131,
                DataItemType.I021_145,
                DataItemType.I021_170,
                DataItemType.I021_REF,
            )
        )
    }
    column_positions: dict[tuple[CategoryMessage, DataItemType, str], int] = {}
    column_discovery_order: dict[tuple[CategoryMessage, DataItemType, str], int] = {}
    # (empremtes): la majoria d'items tenen sempre la mateixa forma. Guardem una 'empremta'
    # de cada forma ja vista i, si es repeteix, no tornem a mirar quines columnes genera. Així no cal
    # recórrer milions d'items sencers per construir les columnes del CSV.
    seen_signatures: set[tuple] = set()
    for message in asterix_messages:
        category = message.category
        for record in message.records:
            for field in record.fields:
                item = field.item
                signature = csv_item_signature(category, item)
                if signature in seen_signatures:
                    continue
                seen_signatures.add(signature)
                for column, position, _ in iter_item_csv_values(category, item):
                    if column not in column_discovery_order:
                        column_discovery_order[column] = len(column_discovery_order)
                    column_positions[column] = min(position, column_positions.get(column, position))

    normalized_column_positions: dict[ tuple[CategoryMessage | None, DataItemType | None, str], int] = {}
    normalized_column_discovery_order: dict[tuple[CategoryMessage | None, DataItemType | None, str], int] = {}
    for column, position in column_positions.items():
        category, item_type, subfield_name = column
        item_pair = common_csv_item_pair(category, item_type)
        if item_pair is not None and all((pair_category, pair_item_type, subfield_name) in column_positions for pair_category, pair_item_type in item_pair):
            column = (None, item_pair[0][1], subfield_name)
        normalized_column_positions[column] = min(position, normalized_column_positions.get(column, position))
        normalized_column_discovery_order.setdefault(column, column_discovery_order[(category, item_type, subfield_name)])

    # Ordre dels blocs: columnes comunes (SAC/SIC), després CAT048 i després CAT021.
    category_order = {None: 0, CategoryMessage.CAT048: 1, CategoryMessage.CAT021: 2}
    return sorted(normalized_column_positions,key=lambda column: (category_order[column[0]], data_item_order[column[1]], normalized_column_positions[column], normalized_column_discovery_order[column])) + list(WGS84_CSV_COLUMNS)


def get_asterix_csv_header_rows(columns: list[CsvColumn]) -> list[list[str]]:
    """
    Construeix les tres files de capçalera del CSV: la categoria, el Data Item i el nom del subcamp.

    Inputs:
        - columns: la llista de columnes del CSV.

    Outputs:
        - Una llista amb les tres files de capçalera.
    """
    category_headers = []
    item_type_headers = []
    for category, item_type, _ in columns:
        if category is not None:
            category_headers.append(category.name)
            item_type_headers.append(item_type.value if item_type is not None else "")
        elif item_type is None:
            category_headers.append("WGS84")
            item_type_headers.append("")
        else:
            item_pair = common_csv_item_pair(None, item_type)
            assert item_pair is not None
            category_headers.append("/".join(pair_category.name for pair_category, _ in item_pair))
            item_type_headers.append(" / ".join(pair_item_type.value for _, pair_item_type in item_pair))
    return [category_headers, item_type_headers, [subfield_name for _, _, subfield_name in columns]]


def subfield_values(item: DataItem | None) -> dict[str, Any] | None:
    """Retorna {nom del subcamp: valor} d'un Data Item, o None si l'item no hi és."""
    if item is None:
        return None
    return {subfield.name: subfield.content for subfield in item.content}


def wgs84_csv_values(message: AsterixMessage) -> dict[str, list[Any]]:
    """
    Calcula la latitud, longitud i alçada de cada registre d'un missatge. Per a CAT021 les agafa directament, i per a CAT048 les calcula a partir de la distància i l'angle del radar. Si l'alçada passa de 6000 ft no es posa.

    Inputs:
        - message: el missatge ASTERIX.

    Outputs:
        - Un diccionari amb les llistes de 'LATITUDE', 'LONGITUDE' i 'HEIGHT'.
    """
    values = {column[2]: [] for column in WGS84_CSV_COLUMNS}
    for record in message.records:
        latitude = longitude = height_ft = None
        # Un sol recorregut del registre per trobar tots els items que calen (abans se'n feien diversos).
        items = {field.item.item_type: field.item for field in record.fields}
        if message.category is CategoryMessage.CAT021:
            position_values = subfield_values(items.get(DataItemType.I021_131))
            if position_values is not None:
                latitude = position_values.get("LATITUDE")
                longitude = position_values.get("LONGITUDE")

            altitude_values = subfield_values(items.get(DataItemType.I021_145))
            flight_level = (
                altitude_values.get("FLIGHT LEVEL")
                if altitude_values is not None
                else None
            )

            if isinstance(flight_level, (int, float)):
                height_ft = flight_level * 100
        elif message.category is CategoryMessage.CAT048:
            coordinates = cat048_position(items)
            if coordinates is not None:
                latitude, longitude = coordinates

            altitude_values = subfield_values(items.get(DataItemType.I048_090))
            flight_level = (
                altitude_values.get("FLIGHT LEVEL")
                if altitude_values is not None
                else None
            )
            if (
                altitude_values is not None
                and altitude_values.get("V") == 0
                and altitude_values.get("G") == 0
                and isinstance(flight_level, (int, float))
            ):
                height_ft = flight_level * 100

        if height_ft is not None and height_ft > 6000:
            height_ft = None
        values["LATITUDE"].append(latitude)
        values["LONGITUDE"].append(longitude)
        values["HEIGHT"].append(height_ft)
    return values


# Marca interna de 'casella encara buida' (no pot ser None perquè None és un valor vàlid).
_UNSET = object()


class CsvRowPlan:
    """
    'Pla' precalculat per omplir les files del CSV ràpidament. Es calcula una sola vegada per a una llista de columnes i després es reutilitza per a tots els missatges.

    MOTIU: abans, per a cada fila es recorrien totes les columnes (unes 90) i per a cadascuna es buscava la
    parella comuna, es feien llistes intermèdies, etc. Amb mig milió de missatges això eren desenes de
    milions d'operacions repetides. Ara cada valor del missatge va directament a la seva columna amb una
    sola consulta a un diccionari, i les columnes buides ja venen omplertes amb 'N/D'.
    """

    def __init__(self, columns: list[CsvColumn]) -> None:
        self.columns = columns
        self.column_count = len(columns)
        # Per a cada categoria: (item, subcamp) -> índexs de les columnes on va aquest valor.
        self.column_indexes: dict[CategoryMessage, dict[tuple[DataItemType, str], tuple[int, ...]]] = {
            category: {} for category in CategoryMessage
        }
        # Per a cada columna: el diccionari de textos dels codis (o None) i si és una hora.
        self.column_labels: list[dict[int, str] | None] = []
        self.column_is_time: list[bool] = []
        # Text per a un valor None (subcamp present però sense valor), o None per deixar 'N/D'.
        self.column_none_text: list[CsvText | None] = []
        self.wgs84_indexes: dict[str, int] = {}
        for index, (category, item_type, subfield_name) in enumerate(columns):
            self.column_labels.append(CSV_VALUE_LABELS.get((item_type, subfield_name)) if item_type is not None else None)
            self.column_is_time.append((item_type, subfield_name) in CSV_TIME_COLUMNS)
            self.column_none_text.append(BDS_NOT_VALID if is_bds_value_column(item_type, subfield_name) else None)
            if category is None and item_type is None:
                self.wgs84_indexes[subfield_name] = index
                continue
            if category is None:
                item_pair = common_csv_item_pair(None, item_type)
                assert item_pair is not None
                sources = item_pair
            else:
                sources = ((category, item_type),)
            for source_category, source_item_type in sources:
                indexes = self.column_indexes[source_category]
                key = (source_item_type, subfield_name)
                indexes[key] = indexes.get(key, ()) + (index,)

    def display(self, index: int, value: Any) -> Any:
        """Igual que display_value, però amb les dades de la columna ja precalculades."""
        if value is None:
            return self.column_none_text[index]
        labels = self.column_labels[index]
        if labels is not None and isinstance(value, int):
            return labels.get(value, value)
        if self.column_is_time[index] and isinstance(value, (int, float)):
            return format_time_of_day(value)
        return value

    @staticmethod
    def iter_leaves(item: DataItem) -> Iterator[tuple[str, Any]]:
        """Dona (nom, valor) de cada subcamp, desplegant els diccionaris igual que iter_item_csv_values."""
        for subfield in item.content:
            content = subfield.content
            if not isinstance(content, dict):
                yield subfield.name, content
                continue
            pending = [(subfield.name, content)]
            while pending:
                name, nested = pending.pop()
                if isinstance(nested, dict):
                    pending.extend((f"{name}.{nested_name}", nested_content) for nested_name, nested_content in reversed(tuple(nested.items())))
                else:
                    yield name, nested

    def format_row(self, message: AsterixMessage) -> list[Any]:
        """Crea la fila del CSV d'un missatge (mateix resultat que format_asterix_csv_row)."""
        records = message.records
        row: list[Any] | None = None
        if len(records) == 1:
            row = self.format_single_record_row(message.category, records[0])
        if row is None:
            row = self.format_multi_record_row(message)

        if self.wgs84_indexes and records:
            wgs84_values = wgs84_csv_values(message)
            for subfield_name, index in self.wgs84_indexes.items():
                field_values = wgs84_values[subfield_name]
                if len(field_values) == 1:
                    row[index] = format_csv_value(field_values[0])
                else:
                    row[index] = format_csv_value([field_value if field_value is not None else "N/D" for field_value in field_values])
        return row

    def format_single_record_row(self, category: CategoryMessage, record: DataRecord) -> list[Any] | None:
        """
        Camí ràpid per al cas habitual (un sol registre): cada valor s'escriu directament a la seva casella.
        Retorna None si una mateixa columna rep més d'un valor, i llavors es fa servir el camí general.
        """
        column_indexes = self.column_indexes[category]
        column_labels = self.column_labels
        column_is_time = self.column_is_time
        row: list[Any] = [_UNSET] * self.column_count
        for field in record.fields:
            item = field.item
            item_type = item.item_type
            for subfield in item.content:
                value = subfield.content
                if type(value) is dict:
                    return None
                indexes = column_indexes.get((item_type, subfield.name))
                if indexes is None:
                    continue
                for index in indexes:
                    if row[index] is not _UNSET:
                        return None
                    # Igual que format_csv_value(display(index, value)), però sense crides a funcions.
                    value_type = type(value)
                    if value_type is int:
                        labels = column_labels[index]
                        if labels is not None:
                            row[index] = labels.get(value, value)
                        elif column_is_time[index]:
                            row[index] = format_time_of_day(value)
                        else:
                            row[index] = value
                    elif value_type is str:
                        row[index] = value if value else "N/D"
                    elif value_type is float:
                        if column_is_time[index]:
                            row[index] = format_time_of_day(value)
                        else:
                            row[index] = str(value).replace(".", ",")
                    else:
                        row[index] = format_csv_value(self.display(index, value))
        return ["N/D" if value is _UNSET else value for value in row]

    def format_multi_record_row(self, message: AsterixMessage) -> list[Any]:
        """Camí general: agrupa els valors de tots els registres per columna."""
        column_indexes = self.column_indexes[message.category]
        collected: dict[int, list[Any]] = {}
        for record in message.records:
            for field in record.fields:
                item = field.item
                item_type = item.item_type
                for name, value in self.iter_leaves(item):
                    indexes = column_indexes.get((item_type, name))
                    if indexes is None:
                        continue
                    for index in indexes:
                        values = collected.get(index)
                        if values is None:
                            collected[index] = [value]
                        else:
                            values.append(value)

        row: list[Any] = ["N/D"] * self.column_count
        display = self.display
        for index, values in collected.items():
            if len(values) == 1:
                row[index] = format_csv_value(display(index, values[0]))
            else:
                row[index] = format_csv_value([display(index, value) for value in values])
        return row


# Últim pla fet servir: la taula de la interfície demana les files d'una en una amb les mateixes
# columnes, així no cal refer el pla per a cada fila.
_LAST_CSV_ROW_PLAN: CsvRowPlan | None = None


def get_csv_row_plan(columns: list[CsvColumn]) -> CsvRowPlan:
    """
    Retorna el pla de files per a aquestes columnes, reutilitzant l'últim si és la mateixa llista.

    Inputs:
        - columns: la llista de columnes del CSV.

    Outputs:
        - El CsvRowPlan corresponent.
    """
    global _LAST_CSV_ROW_PLAN
    if _LAST_CSV_ROW_PLAN is None or _LAST_CSV_ROW_PLAN.columns is not columns:
        _LAST_CSV_ROW_PLAN = CsvRowPlan(columns)
    return _LAST_CSV_ROW_PLAN


def format_asterix_csv_row(message: AsterixMessage, columns: list[CsvColumn]) -> list[Any]:
    """
    Crea una fila del CSV per a un missatge: per a cada columna busca el seu valor, el posa en format llegible i, si no hi és, hi posa 'N/D'.

    Inputs:
        - message: el missatge ASTERIX.
        - columns: la llista de columnes del CSV.

    Outputs:
        - La llista de valors de la fila, en el mateix ordre que les columnes.
    """
    return get_csv_row_plan(columns).format_row(message)


def export_asterix_messages_csv(asterix_messages: list[AsterixMessage], csv_path: Path, columns: list[CsvColumn] | None = None) -> None:
    """
    Guarda tots els missatges en un fitxer CSV (separat per ';'), amb les capçaleres i una fila per missatge.

    Inputs:
        - asterix_messages: els missatges a exportar.
        - csv_path: on es guardarà el fitxer.
        - columns: les columnes a fer servir (si no es donen, es calculen).

    Outputs:
        - Res (escriu el fitxer al disc).
    """
    if columns is None:
        columns = get_asterix_csv_columns(asterix_messages)
    # MOTIU: 'utf-8-sig' afegeix una marca al principi perquè l'Excel llegeixi bé els accents, i fem
    # servir ';' com a separador perquè la coma ja la fem servir per als decimals.
    with csv_path.open("w", newline="", encoding="utf-8-sig") as csv_file:
        writer = csv.writer(csv_file, delimiter=";")
        writer.writerows(get_asterix_csv_header_rows(columns))
        # El pla de columnes es calcula una sola vegada i es reutilitza per a totes les files.
        format_row = CsvRowPlan(columns).format_row
        writer.writerows(map(format_row, asterix_messages))

