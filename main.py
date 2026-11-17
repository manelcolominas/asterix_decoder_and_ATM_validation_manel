from __future__ import annotations

import csv
import gc
import json
import marshal
import math
import os
from pathlib import Path

from enum import Enum, IntEnum
from functools import partial
from operator import attrgetter
from typing import Any


from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor


# Pressió estàndard (hPa) i el marge dins del qual la considerem estàndard
STANDARD_QNH_HPA = 1013.25
STANDARD_QNH_MIN_HPA = 1013.0
STANDARD_QNH_MAX_HPA = 1013.5

# Un missatge ASTERIX: categoria, mida i registres que porta
class AsterixMessage:
    # ESTRATÈGIA (__slots__): en lloc del diccionari intern que Python crea per a cada objecte,
    # li diem exactament quins atributs tindrà. Com que en un fitxer hi ha milions d'objectes
    # (missatges, registres, items, subcamps), això estalvia molta memòria i fa que llegir els
    # atributs sigui una mica més ràpid. Ho fem a totes les classes de dades.
    __slots__ = ("category", "length", "records")

    def __init__(self,category: CategoryMessage,length: int,records: list[DataRecord]):
        """
        Crea un objecte Missatge ASTERIX, que guarda de quina categoria és (CAT021 o CAT048), quant ocupa i tots els registres (avions) que porta a dins.

        Inputs:
            - category: la categoria del missatge (CAT021 o CAT048).
            - length: la mida total del missatge en bytes.
            - records: la llista de registres que conté el missatge.

        Outputs:
            - Res (només omple l'objecte).
        """
        self.category = category
        self.length = length
        self.records = records

    # ESTRATÈGIA (__reduce__): li diem a Python com copiar l'objecte de la manera més directa
    # possible (classe + valors). Fa que copiar-lo o enviar-lo a un altre procés sigui més ràpid.
    def __reduce__(self):
        """
        Explica a Python com 'empaquetar' aquest missatge per poder-lo copiar o enviar a un altre procés (per exemple quan es descodifica en paral·lel).

        Inputs:
            - Cap.

        Outputs:
            - Una tupla amb la classe i les dades necessàries per tornar a crear el missatge.
        """
        return AsterixMessage, (self.category, self.length, self.records)


# Les dues categories que sabem llegir
# MOTIU (IntEnum): com que és un enter, es pot comparar directament amb el primer byte del
# missatge (21 o 48) sense haver de fer cap conversió.
class CategoryMessage(IntEnum):
    CAT021 = 21
    CAT048 = 48


# Un registre: la informació d'un avió dins d'un missatge
class DataRecord:
    __slots__ = ("fspec", "fields")

    def __init__(self,fspec: list[int],fields: list[DataField]):
        """
        Crea un registre: la informació d'un sol avió/blanc dins d'un missatge. Guarda el FSPEC (la 'llista de què hi ha') i els camps ja llegits.

        Inputs:
            - fspec: llista de bits que indica quins Data Items hi ha al registre.
            - fields: llista dels camps (Data Fields) descodificats.

        Outputs:
            - Res (només omple l'objecte).
        """
        self.fspec = fspec
        self.fields = fields

    def __reduce__(self):
        """
        Diu a Python com empaquetar el registre per poder-lo copiar o passar entre processos.

        Inputs:
            - Cap.

        Outputs:
            - Una tupla amb la classe i les dades per reconstruir el registre.
        """
        return DataRecord, (self.fspec, self.fields)


# Un Data Item: un bloc d'informació (posició, altitud...) amb els seus subcamps
class DataItem:
    __slots__ = ("item_type", "content")

    def __init__(self,item_type: DataItemType, content: list[DataItemSubfield]):
        """
        Crea un Data Item: un bloc concret d'informació (per exemple la posició o l'altitud) amb tots els seus subcamps.

        Inputs:
            - item_type: quin Data Item és (per exemple I048/040).
            - content: llista de subcamps amb els valors ja traduïts.

        Outputs:
            - Res (només omple l'objecte).
        """
        self.item_type = item_type
        self.content = content

    def __reduce__(self):
        """
        Diu a Python com empaquetar el Data Item per copiar-lo o enviar-lo a un altre procés.

        Inputs:
            - Cap.

        Outputs:
            - Una tupla amb la classe i les dades per reconstruir-lo.
        """
        return DataItem, (self.item_type, self.content)


# Un Data Item juntament amb el seu tipus de format
class DataField:
    __slots__ = ("item", "field_type")

    def __init__(self,item: DataItem, field_type: DataFieldType):
        """
        Crea un Data Field: embolcalla un Data Item i hi afegeix de quin tipus de format és (fix, estès, repetitiu...).

        Inputs:
            - item: el Data Item descodificat.
            - field_type: el tipus de format del camp.

        Outputs:
            - Res (només omple l'objecte).
        """
        self.item = item
        self.field_type = field_type

    def __reduce__(self):
        """
        Diu a Python com empaquetar el Data Field per copiar-lo o enviar-lo a un altre procés.

        Inputs:
            - Cap.

        Outputs:
            - Una tupla amb la classe i les dades per reconstruir-lo.
        """
        return DataField, (self.item, self.field_type)


# Els diferents formats que pot tenir un Data Item (afecta com sabem quant ocupa)
class DataFieldType(Enum):
    FIXED = "fixed"
    EXTENDED = "extended"
    REPETITIVE = "repetitive"
    COMPOUND = "compound"
    LENGTH_INDICATED= "length_indicated"


# Llista de tots els Data Items que coneixem de CAT021 i CAT048
# MOTIU (str + Enum): cada item és alhora un text ('I048/040'), així es pot escriure tal qual
# al CSV i comparar amb textos, però tenim l'avantatge d'una llista tancada (no hi ha errors de tecleig).
class DataItemType(str, Enum):
    I021_010 = "I021/010"
    I021_040 = "I021/040"
    I021_070 = "I021/070"
    I021_073 = "I021/073"
    I021_080 = "I021/080"
    I021_131 = "I021/131"
    I021_145 = "I021/145"
    I021_170 = "I021/170"
    I021_REF = "I021/REF"

    # Data Items de CAT021 que no ens demanen descodificar (només cal saber quant ocupen per saltar-los)

    I021_161 = "I021/161"
    I021_015 = "I021/015"
    I021_071 = "I021/071"
    I021_130 = "I021/130"
    I021_072 = "I021/072"
    I021_150 = "I021/150"
    I021_151 = "I021/151"
    I021_074 = "I021/074"
    I021_075 = "I021/075"
    I021_076 = "I021/076"
    I021_140 = "I021/140"
    I021_090 = "I021/090"
    I021_210 = "I021/210"
    I021_230 = "I021/230"
    I021_152 = "I021/152"
    I021_200 = "I021/200"
    I021_155 = "I021/155"
    I021_157 = "I021/157"
    I021_160 = "I021/160"
    I021_165 = "I021/165"
    I021_077 = "I021/077"
    I021_020 = "I021/020"
    I021_220 = "I021/220"
    I021_146 = "I021/146"
    I021_148 = "I021/148"
    I021_110 = "I021/110"
    I021_016 = "I021/016"
    I021_008 = "I021/008"
    I021_271 = "I021/271"
    I021_132 = "I021/132"
    I021_250 = "I021/250"
    I021_260 = "I021/260"
    I021_400 = "I021/400"
    I021_295 = "I021/295"
    I021_SPF = "I021/SPF"


    # Data Items de CAT048 que sí que descodifiquem
    I048_010 = "I048/010"
    I048_140 = "I048/140"
    I048_020 = "I048/020"
    I048_040 = "I048/040"
    I048_070 = "I048/070"
    I048_090 = "I048/090"
    I048_130 = "I048/130"
    I048_220 = "I048/220"
    I048_240 = "I048/240"
    I048_250 = "I048/250"
    I048_161 = "I048/161"
    I048_200 = "I048/200"
    I048_170 = "I048/170"
    I048_230 = "I048/230"

    # Data Items de CAT048 que no ens demanen (només els saltem)

    I048_042 = "I048/042"
    I048_210 = "I048/210"
    I048_030 = "I048/030"
    I048_080 = "I048/080"
    I048_100 = "I048/100"
    I048_110 = "I048/110"
    I048_120 = "I048/120"
    I048_260 = "I048/260"
    I048_055 = "I048/055"
    I048_050 = "I048/050"
    I048_065 = "I048/065"
    I048_060 = "I048/060"
    SP_DATA_ITEM = "SP_DATA_ITEM"
    RE_DATA_ITEM = "RE_DATA_ITEM"


# Una columna del CSV es defineix per (categoria, item, nom del subcamp)
CsvColumn = tuple[CategoryMessage | None, DataItemType | None, str]
# Items de CAT021 i CAT048 que volen dir el mateix i comparteixen columna al CSV
COMMON_CSV_DATA_ITEM_PAIRS = (
    (
        (CategoryMessage.CAT021, DataItemType.I021_010),
        (CategoryMessage.CAT048, DataItemType.I048_010),
    ),
)

# Columnes extra del final del CSV amb la posició calculada de l'avió
WGS84_CSV_COLUMNS: tuple[CsvColumn, ...] = (
    (None, None, "LATITUDE"),
    (None, None, "LONGITUDE"),
    (None, None, "HEIGHT"),
)


# Un subcamp: la dada més petita (nom + valor)
class DataItemSubfield:
    __slots__ = ("pos","name", "content")

    def __init__(self, pos: int, name: str, content: Any):
        """
        Crea un subcamp: la peça més petita d'informació (per exemple 'SAC', 'LATITUDE' o 'FLIGHT LEVEL') amb el seu valor.

        Inputs:
            - pos: posició del subcamp, serveix per ordenar les columnes del CSV.
            - name: nom del subcamp.
            - content: el valor ja traduït (número, text, diccionari...).

        Outputs:
            - Res (només omple l'objecte).
        """
        self.pos = pos
        self.name = name # Nom del subcamp, per exemple "SAC", "SIC", "LATITUDE"...
        self.content = content

    def __reduce__(self):
        """
        Diu a Python com empaquetar el subcamp per copiar-lo o enviar-lo a un altre procés.

        Inputs:
            - Cap.

        Outputs:
            - Una tupla amb la classe i les dades per reconstruir-lo.
        """
        return DataItemSubfield, (self.pos, self.name, self.content)


# La 'fitxa' d'un Data Item: quin format té i quant ocupa
class DataItemTypeSpec:
    def __init__(self, field_type: DataFieldType, length: int | None = None, repetition_size: int | None = None, subfield_lengths: tuple[int, ...] = (), max_octets: int | None = None, subfield_formats: tuple[tuple[DataFieldType, int | None], ...] | None = None):
        """
        Guarda la 'fitxa tècnica' d'un Data Item: quin format té i quant ocupa. Serveix per saber quants bytes s'han de llegir (o saltar) per a cada item.

        Inputs:
            - field_type: el format del camp (fix, estès, repetitiu, compost o amb longitud indicada).
            - length: mida en bytes si és fix.
            - repetition_size: mida de cada repetició si és repetitiu.
            - subfield_lengths: mides dels subcamps si és compost.
            - max_octets: màxim d'octets si és estès i té límit.
            - subfield_formats: format de cada subcamp en els compostos més complicats.

        Outputs:
            - Res (només omple l'objecte).
        """
        self.field_type = field_type
        self.length = length
        self.repetition_size = repetition_size
        self.subfield_lengths = subfield_lengths
        self.max_octets = max_octets
        self.subfield_formats = subfield_formats


# Fitxa de cada Data Item: ens diu com saber quants bytes ocupa
# ESTRATÈGIA (diccionari de fitxes): en lloc d'una cadena enorme de if/elif per a cada item,
# posem la informació en un diccionari. Buscar-hi és instantani (no depèn de quants items hi hagi)
# i, a més, separa les DADES de l'estàndard del CODI: afegir un item nou és només afegir una línia.
ITEM_SPECS = {
    # CAT021: items que sí que descodifiquem
    DataItemType.I021_010: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),
    DataItemType.I021_040: DataItemTypeSpec(field_type=DataFieldType.EXTENDED),
    DataItemType.I021_070: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),
    DataItemType.I021_073: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=3),
    DataItemType.I021_080: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=3),
    DataItemType.I021_131: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=8),
    DataItemType.I021_145: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),
    DataItemType.I021_170: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=6),
    DataItemType.I021_REF: DataItemTypeSpec(field_type=DataFieldType.LENGTH_INDICATED),

    # CAT021: items que només saltem
    DataItemType.I021_161: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),
    DataItemType.I021_015: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=1),
    DataItemType.I021_071: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=3),
    DataItemType.I021_130: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=6),
    DataItemType.I021_072: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=3),
    DataItemType.I021_150: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),


    DataItemType.I021_151: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),
    DataItemType.I021_074: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=4),
    DataItemType.I021_075: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=3),
    DataItemType.I021_076: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=4),
    DataItemType.I021_140: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),

    DataItemType.I021_090: DataItemTypeSpec(field_type=DataFieldType.EXTENDED),
    DataItemType.I021_210: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=1),
    DataItemType.I021_230: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),
    DataItemType.I021_152: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),

    DataItemType.I021_200: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=1),
    DataItemType.I021_155: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),
    DataItemType.I021_157: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),
    DataItemType.I021_160: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=4),

    DataItemType.I021_165: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),
    DataItemType.I021_077: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=3),
    DataItemType.I021_020: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=1),
    # DataItemType.I021_220: DataItemTypeSpec(field_type=DataFieldType.EXTENDED),
    DataItemType.I021_220: DataItemTypeSpec(field_type=DataFieldType.COMPOUND, subfield_lengths=(2, 2, 2, 1)),

    DataItemType.I021_146: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),
    DataItemType.I021_148: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),
    # Trajectory Intent: el subcamp 1 (TIS) és estès i el 2 (TID) és repetitiu de 15 bytes cada cop
    DataItemType.I021_110: DataItemTypeSpec(field_type=DataFieldType.COMPOUND,subfield_formats=((DataFieldType.EXTENDED, None),(DataFieldType.REPETITIVE, 15))),
    DataItemType.I021_016: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=1),

    DataItemType.I021_008: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=1),
    # Com a màxim ocupa 2 bytes
    DataItemType.I021_271: DataItemTypeSpec(field_type=DataFieldType.EXTENDED, max_octets=2),
    DataItemType.I021_132: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=1),
    DataItemType.I021_250: DataItemTypeSpec(field_type=DataFieldType.REPETITIVE, repetition_size=8),

    DataItemType.I021_260: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=7),
    DataItemType.I021_400: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=1),
    DataItemType.I021_295: DataItemTypeSpec(field_type=DataFieldType.COMPOUND, subfield_lengths=(1,)*23),
    DataItemType.I021_SPF: DataItemTypeSpec(field_type=DataFieldType.LENGTH_INDICATED),

    # CAT048: items que sí que descodifiquem
    DataItemType.I048_010: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),
    DataItemType.I048_140: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=3),
    DataItemType.I048_020: DataItemTypeSpec(field_type=DataFieldType.EXTENDED),
    DataItemType.I048_040: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=4),
    DataItemType.I048_070: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),
    DataItemType.I048_090: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),

    DataItemType.I048_130: DataItemTypeSpec(field_type=DataFieldType.COMPOUND,subfield_lengths=(1, 1, 1, 1, 1, 1, 1)),
    DataItemType.I048_220: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=3),
    DataItemType.I048_240: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=6),
    DataItemType.I048_250: DataItemTypeSpec(field_type=DataFieldType.REPETITIVE,repetition_size=8),
    DataItemType.I048_161: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),

    DataItemType.I048_170: DataItemTypeSpec(field_type=DataFieldType.EXTENDED),
    DataItemType.I048_200: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=4),
    DataItemType.I048_230: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),

    # CAT048: items que només saltem
    DataItemType.I048_042: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=4),
    
    DataItemType.I048_210: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=4),
    DataItemType.I048_030: DataItemTypeSpec(field_type=DataFieldType.EXTENDED),
    DataItemType.I048_080: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),

    DataItemType.I048_100: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=4),
    DataItemType.I048_110: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),
    # Radial Doppler Speed: el subcamp 1 (CAL) és fix de 2 bytes i el 2 (RDS) és repetitiu de 6 bytes cada cop
    DataItemType.I048_120: DataItemTypeSpec(field_type=DataFieldType.COMPOUND, subfield_formats=((DataFieldType.FIXED, 2),(DataFieldType.REPETITIVE, 6))),
    DataItemType.I048_260: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=7),

    DataItemType.I048_055: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=1),
    DataItemType.I048_050: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),
    DataItemType.I048_065: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=1),
    DataItemType.I048_060: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),

    DataItemType.SP_DATA_ITEM: DataItemTypeSpec(field_type=DataFieldType.LENGTH_INDICATED),
    DataItemType.RE_DATA_ITEM: DataItemTypeSpec(field_type=DataFieldType.LENGTH_INDICATED),
}

# Per a cada categoria, quin Data Item correspon a cada bit del FSPEC (FRN = número de bit)
# MOTIU (diccionari): és la traducció directa de la taula UAP de l'estàndard. Amb un diccionari
# passem del número de bit del FSPEC a l'item en un sol pas.
FRN_MAPS = {
    CategoryMessage.CAT021: {
        1: DataItemType.I021_010,
        2: DataItemType.I021_040,
        3: DataItemType.I021_161,
        4: DataItemType.I021_015,
        5: DataItemType.I021_071,
        6: DataItemType.I021_130,
        7: DataItemType.I021_131,

        8: DataItemType.I021_072,
        9: DataItemType.I021_150,
        10: DataItemType.I021_151,
        11: DataItemType.I021_080,
        12: DataItemType.I021_073,
        13: DataItemType.I021_074,
        14: DataItemType.I021_075,

        15: DataItemType.I021_076,
        16: DataItemType.I021_140,
        17: DataItemType.I021_090,
        18: DataItemType.I021_210,
        19: DataItemType.I021_070,
        20: DataItemType.I021_230,
        21: DataItemType.I021_145,

        22: DataItemType.I021_152,
        23: DataItemType.I021_200,
        24: DataItemType.I021_155,
        25: DataItemType.I021_157,
        26: DataItemType.I021_160,
        27: DataItemType.I021_165,
        28: DataItemType.I021_077,

        29: DataItemType.I021_170,
        30: DataItemType.I021_020,
        31: DataItemType.I021_220,
        32: DataItemType.I021_146,
        33: DataItemType.I021_148,
        34: DataItemType.I021_110,
        35: DataItemType.I021_016,

        36: DataItemType.I021_008,
        37: DataItemType.I021_271,
        38: DataItemType.I021_132,
        39: DataItemType.I021_250,
        40: DataItemType.I021_260,
        41: DataItemType.I021_400,

        42: DataItemType.I021_295,
        48: DataItemType.I021_REF,
        49: DataItemType.I021_SPF,
    },

    CategoryMessage.CAT048: {
        1: DataItemType.I048_010,
        2: DataItemType.I048_140,
        3: DataItemType.I048_020,
        4: DataItemType.I048_040,
        5: DataItemType.I048_070,
        6: DataItemType.I048_090,
        7: DataItemType.I048_130,

        8: DataItemType.I048_220,
        9: DataItemType.I048_240,
        10: DataItemType.I048_250,
        11: DataItemType.I048_161,
        12: DataItemType.I048_042,
        13: DataItemType.I048_200,
        14: DataItemType.I048_170,

        15: DataItemType.I048_210,
        16: DataItemType.I048_030,
        17: DataItemType.I048_080,
        18: DataItemType.I048_100,
        19: DataItemType.I048_110,
        20: DataItemType.I048_120,
        21: DataItemType.I048_230,

        22: DataItemType.I048_260,
        23: DataItemType.I048_055,
        24: DataItemType.I048_050,
        25: DataItemType.I048_065,
        26: DataItemType.I048_060,
        27: DataItemType.SP_DATA_ITEM,
        28: DataItemType.RE_DATA_ITEM,
    }
}

# Els Data Items que ens demanen descodificar; la resta només els saltem
# ESTRATÈGIA CLAU DE VELOCITAT: els items que no ens demanen NO es descodifiquen; només calculem
# quant ocupen per saltar-los. Descodificar és la part més lenta, així que això estalvia molt de temps.
# És un conjunt (set) perquè comprovar si un element hi és és instantani.
ASKED_DATA_ITEMS = {
    DataItemType.I021_010,
    DataItemType.I021_040,
    DataItemType.I021_070,
    DataItemType.I021_073,
    DataItemType.I021_080,
    DataItemType.I021_131,
    DataItemType.I021_145,
    DataItemType.I021_170,
    DataItemType.I021_REF,

    DataItemType.I048_010,
    DataItemType.I048_140,
    DataItemType.I048_020,
    DataItemType.I048_040,
    DataItemType.I048_070,
    DataItemType.I048_090,
    DataItemType.I048_130,
    DataItemType.I048_220,
    DataItemType.I048_240,
    DataItemType.I048_250,
    DataItemType.I048_161,
    DataItemType.I048_200,
    DataItemType.I048_170,
    DataItemType.I048_230,
}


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


def run_pipeline(binary_file_path: Path, filter_to_region: bool = False) -> list[AsterixMessage]:
    """
    Fa tot el procés de cap a peus: llegeix el fitxer, descodifica els missatges, treu els avions que estan a terra (o filtra per la zona de Barcelona si es demana) i afegeix l'altitud corregida amb el QNH.

    Inputs:
        - binary_file_path: ruta del fitxer .ast a llegir.
        - filter_to_region: si és True, només es queden els avions dins la zona d'interès.

    Outputs:
        - La llista de missatges ASTERIX ja processats.
    """
    data = read_asterix_messages_bytes(binary_file_path)
    # Els avions/vehicles que són a terra (CAT021 amb GBS = 1) es treuen només una vegada:
    # si filtrem per zona, el filtre ja els treu ell mateix, així que només cal
    # cridar filter_messages_on_ground quan no filtrem per zona.
    if filter_to_region:
        asterix_messages = decode_asterix_messages_in_region(data)
    else:
        asterix_messages = filter_messages_on_ground(decode_asterix_messages(data))
    add_corrected_altitudes(asterix_messages)
    return asterix_messages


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
        # ESTRATÈGIA (pila en lloc de recursió): fem servir una llista com a 'pila de feina pendent' per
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
# ESTRATÈGIA (attrgetter): fa el mateix que 'lambda s: (s.pos, s.name)' però està fet en C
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


def format_csv_value(value: Any) -> Any:
    """
    Deixa un valor a punt per escriure'l al CSV: els buits es posen com 'N/D', les llistes/diccionaris es passen a text i els decimals es posen amb coma (per a l'Excel en català/castellà).

    Inputs:
        - value: el valor a formatar.

    Outputs:
        - El valor preparat per escriure al CSV.
    """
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


# D'on traiem l'hora de cada registre (item i subcamp), per ordre de preferència.
# CAT021: hora de recepció de la posició (073). CAT048: hora del radar (140).
RECORD_TIME_ITEMS: dict[CategoryMessage, tuple[tuple[str, str], ...]] = {
    CategoryMessage.CAT021: (("I021/073", "TIME OF MESSAGE RECEPTION"),),
    CategoryMessage.CAT048: (("I048/140", "ABSOLUTE TIMESTAMPING"),),
}


def record_time_seconds(category: CategoryMessage, item_values: dict[str, dict[str, Any]]) -> float | None:
    """
    Busca l'hora d'un registre dins dels seus valors (I021/073 per a CAT021 o I048/140 per a CAT048).

    Inputs:
        - category: la categoria del registre.
        - item_values: diccionari amb els valors dels items del registre.

    Outputs:
        - L'hora en segons des de mitjanit, o None si no n'hi ha.
    """
    for item_type, subfield_name in RECORD_TIME_ITEMS.get(category, ()):
        value = item_values.get(item_type, {}).get(subfield_name)
        if isinstance(value, (int, float)):
            return float(value)
    return None


def message_time_seconds(message: AsterixMessage) -> float | None:
    """
    Troba l'hora d'un missatge mirant els seus registres fins que en troba un que tingui hora.

    Inputs:
        - message: el missatge ASTERIX.

    Outputs:
        - L'hora en segons des de mitjanit, o None si cap registre en té.
    """
    for record in message.records:
        item_values = { field.item.item_type.value: {subfield.name: subfield.content for subfield in field.item.content} for field in record.fields }
        value = record_time_seconds(message.category, item_values)
        if value is not None:
            return value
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
                DataItemType.I021_010,
                DataItemType.I021_040,
                DataItemType.I021_070,
                DataItemType.I021_073,
                DataItemType.I021_080,
                DataItemType.I021_131,
                DataItemType.I021_145,
                DataItemType.I021_170,
                DataItemType.I021_REF,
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
            )
        )
    }
    column_positions: dict[tuple[CategoryMessage, DataItemType, str], int] = {}
    column_discovery_order: dict[tuple[CategoryMessage, DataItemType, str], int] = {}
    # ESTRATÈGIA (empremtes): la majoria d'items tenen sempre la mateixa forma. Guardem una 'empremta'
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

    return sorted(normalized_column_positions,key=lambda column: (0 if column[0] is CategoryMessage.CAT021 or (column[0] is None and column[1] is not None) else 1, data_item_order[column[1]], normalized_column_positions[column], normalized_column_discovery_order[column])) + list(WGS84_CSV_COLUMNS)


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
        if message.category is CategoryMessage.CAT021:
            position_values = get_item_values(record, DataItemType.I021_131.value)
            if position_values is not None:
                latitude = position_values.get("LATITUDE")
                longitude = position_values.get("LONGITUDE")

            altitude_values = get_item_values(record, DataItemType.I021_145.value)
            flight_level = (
                altitude_values.get("FLIGHT LEVEL")
                if altitude_values is not None
                else None
            )

            if isinstance(flight_level, (int, float)):
                height_ft = flight_level * 100
        elif message.category is CategoryMessage.CAT048:
            items = {field.item.item_type: field.item for field in record.fields}
            coordinates = cat048_position(items)
            if coordinates is not None:
                latitude, longitude = coordinates

            altitude_values = get_item_values(
                record, DataItemType.I048_090.value
            )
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


def format_asterix_csv_row(message: AsterixMessage, columns: list[CsvColumn]) -> list[Any]:
    """
    Crea una fila del CSV per a un missatge: per a cada columna busca el seu valor, el posa en format llegible i, si no hi és, hi posa 'N/D'.

    Inputs:
        - message: el missatge ASTERIX.
        - columns: la llista de columnes del CSV.

    Outputs:
        - La llista de valors de la fila, en el mateix ordre que les columnes.
    """
    values: dict[tuple[CategoryMessage, DataItemType, str], list[Any]] = {}
    for column, _, value in iter_csv_values(message):
        values.setdefault(column, []).append(value)
    wgs84_values = wgs84_csv_values(message)
    row = []
    for category, item_type, subfield_name in columns:
        if category is None and item_type is None:
            field_values = wgs84_values[subfield_name]
            value = (
                "N/D"
                if not field_values
                else field_values[0]
                if len(field_values) == 1
                else [
                    field_value if field_value is not None else "N/D"
                    for field_value in field_values
                ]
            )
        else:
            assert item_type is not None
            if category is None:
                item_pair = common_csv_item_pair(None, item_type)
                assert item_pair is not None
                source_item_type = next(
                    (
                        pair_item_type
                        for pair_category, pair_item_type in item_pair
                        if pair_category is message.category
                    ),
                    None,
                )
                field_values = (
                    values.get(
                        (message.category, source_item_type, subfield_name), []
                    )
                    if source_item_type is not None
                    else []
                )
            else:
                column = (category, item_type, subfield_name)
                field_values = values.get(column, [])
            field_values = [
                display_value(item_type, subfield_name, field_value)
                for field_value in field_values
            ]
            value = (
                "N/D"
                if not field_values
                else field_values[0]
                if len(field_values) == 1
                else field_values
            )
        row.append(format_csv_value(value))
    return row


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

        for message in asterix_messages:
            writer.writerow(format_asterix_csv_row(message, columns))


def read_asterix_messages_bytes(binary_file_path: Path) -> bytes:
    """
    Llegeix el fitxer binari ASTERIX sencer i en retorna el contingut tal qual.

    Inputs:
        - binary_file_path: ruta del fitxer .ast.

    Outputs:
        - Tots els bytes del fitxer.
    """
    data = binary_file_path.read_bytes()
    return data


def decode_asterix_messages(data: bytes) -> list[AsterixMessage]:
    """
    Descodifica tots els missatges d'un bloc de bytes. Apaga temporalment el 'recollidor d'escombraries' de Python perquè vagi més ràpid i després el torna a engegar.

    Inputs:
        - data: els bytes del fitxer ASTERIX.

    Outputs:
        - La llista de missatges descodificats.
    """
    # ESTRATÈGIA (apagar el 'garbage collector'): Python, de tant en tant, s'atura a buscar objectes que
    # ja no es fan servir. Mentre creem milions d'objectes nous això passa moltíssimes vegades i perd
    # temps sense motiu (no n'hi ha cap per esborrar). L'apaguem mentre descodifiquem i el tornem a
    # engegar al final (el 'finally' assegura que es torna a engegar encara que hi hagi un error).
    gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        return decode_asterix_messages_impl(data)
    finally:
        if gc_was_enabled:
            gc.enable()


def decode_asterix_messages_in_region(data: bytes) -> list[AsterixMessage]:
    """
    Com decode_asterix_messages però, a més, només es queda amb els registres dels avions que són dins la zona d'interès. Recorda quins avions hi ha dins la zona per decidir què fer amb els registres que no porten posició.

    Inputs:
        - data: els bytes del fitxer ASTERIX.

    Outputs:
        - La llista de missatges amb només els registres de dins la zona.
    """
    gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        messages: list[AsterixMessage] = []
        # MOTIU (set): hem de mirar contínuament si un avió és dins la zona; amb un conjunt és instantani.
        aircraft_in_region: set[str] = set()
        # ESTRATÈGIA (variable local): llegir una variable local és més ràpid que una global. Dins de bucles
        # molt repetits copiem les globals que fem servir a variables locals.
        category_by_value = CATEGORY_BY_VALUE
        # MOTIU: la part pesada (descodificar i classificar) es fa en paral·lel, però la decisió final s'ha
        # de prendre aquí, en ordre, perquè depèn del que ha passat abans (si l'avió ja era dins la zona).
        for _, prefiltered, build_record in iter_region_chunks(data):
            for category_value, length, entries in prefiltered:
                records = [
                    build_record(record)
                    for decision, aircraft_id, record in entries
                    if apply_region_decision(
                        decision, aircraft_id, aircraft_in_region
                    )
                ]
                if records:
                    messages.append(
                        AsterixMessage(
                            category_by_value[category_value], length, records
                        )
                    )
        return messages
    finally:
        if gc_was_enabled:
            gc.enable()


def iter_asterix_chunks(data: bytes, chunk_size: int = 1 << 20) -> Iterator[bytes]:
    """
    Talla el fitxer en trossos més petits (sense partir cap missatge pel mig) perquè es puguin processar per separat, fins i tot en paral·lel. Si troba un missatge trencat, s'atura.

    Inputs:
        - data: els bytes del fitxer.
        - chunk_size: mida aproximada de cada tros en bytes.

    Outputs:
        - Un generador que va donant els trossos de bytes.
    """
    data_len = len(data)
    chunk_start = 0
    offset = 0

    # ESTRATÈGIA (tallar sense descodificar): per fer els trossos només llegim la capçalera de cada
    # missatge (3 bytes) i saltem directament al següent. És molt ràpid i assegura que cap missatge
    # queda partit entre dos trossos.
    while offset + MIN_MESSAGE_LENGTH <= data_len:

        # ESTRATÈGIA: ajuntem els 2 bytes de la mida amb un desplaçament de bits; és més ràpid que
        # int.from_bytes per a només 2 bytes.
        length = (data[offset + 1] << 8) | data[offset + 2]

        if length < MIN_MESSAGE_LENGTH or offset + length > data_len:
            # Si la mida no té sentit o el missatge està tallat, parem de llegir aquí.
            break

        offset += length

        if offset - chunk_start >= chunk_size:
            yield data[chunk_start:offset]
            chunk_start = offset

    # Enviem l'últim tros amb els missatges bons; el que quedi després d'`offset` (trencat) s'ignora.
    if chunk_start < offset:
        yield data[chunk_start:offset]


def decode_message_chunk(chunk: bytes) -> list[AsterixMessage]:
    """
    Descodifica tots els missatges d'un tros de bytes, un darrere l'altre. Si un missatge no és de CAT021/CAT048, no es pot llegir o no té registres, se'l salta.

    Inputs:
        - chunk: un tros de bytes amb missatges sencers.

    Outputs:
        - La llista de missatges descodificats d'aquest tros.
    """
    gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        messages: list[AsterixMessage] = []
        offset = 0
        chunk_len = len(chunk)
        while offset + MIN_MESSAGE_LENGTH <= chunk_len:
            length = (chunk[offset + 1] << 8) | chunk[offset + 2]
            if length < MIN_MESSAGE_LENGTH or offset + length > chunk_len:
                # Si la mida no té sentit o el missatge està tallat, parem de llegir aquí.
                break
            end = offset + length
            category = chunk[offset]
            # Les categories que no coneixem se salten sense llegir-les.
            if category in CATEGORY_VALUES:
                # Si retorna None és que hi ha algun item desconegut i no sabem com seguir llegint,
                # així que saltem el missatge. Si el missatge s'ha quedat sense registres tampoc
                # serveix de res i també el descartem.
                message = decode_asterix_message(chunk, offset, end)
                if message is not None and message.records:
                    messages.append(message)
            offset = end
        return messages
    finally:
        if gc_was_enabled:
            gc.enable()


# Possibles decisions del filtre de zona per a cada registre
# MOTIU (números en lloc de textos): són més petits i ràpids de comparar i d'enviar entre processos.
REGION_GROUND = 0
REGION_ALWAYS_KEPT = 1
REGION_INSIDE = 2
REGION_OUTSIDE = 3
REGION_NO_POSITION = 4


def classify_region_record(category: CategoryMessage, record: DataRecord) -> tuple[int, str | None]:
    """
    Mira un registre i decideix on és l'avió: a terra, dins la zona, fora de la zona, sense posició o si s'ha de quedar sempre. També en treu un identificador de l'avió.

    Inputs:
        - category: la categoria del registre.
        - record: el registre a classificar.

    Outputs:
        - Una tupla (decisió, identificador de l'avió o None).
    """
    if is_cat021_ground_record(category, record):
        return REGION_GROUND, None

    identity_types = (CAT021_REGION_IDENTITY_ITEMS if category == CategoryMessage.CAT021 else CAT048_REGION_IDENTITY_ITEMS)
    identity_items = {field.item.item_type: field.item for field in record.fields if field.item.item_type in identity_types}

    aircraft_id = region_aircraft_id(category, identity_items)

    coordinates = None
    if category == CategoryMessage.CAT021:
        position = identity_items.get(DataItemType.I021_131)
        if position is not None:
            values = {field.name: field.content for field in position.content}
            latitude = values.get("LATITUDE")
            longitude = values.get("LONGITUDE")
            if isinstance(latitude, (int, float)) and isinstance(longitude, (int, float)):
                coordinates = (latitude, longitude)

    elif category == CategoryMessage.CAT048:
        coordinates = cat048_position(identity_items)

    if coordinates is None:
        decision = (REGION_ALWAYS_KEPT if category == CategoryMessage.CAT048 else REGION_NO_POSITION)
    elif is_inside_region(*coordinates):
        decision = REGION_INSIDE
    else:
        decision = REGION_OUTSIDE
    return decision, aircraft_id


def apply_region_decision(decision: int, aircraft_id: str | None, aircraft_in_region: set[str]) -> bool:
    """
    Aplica la decisió de classify_region_record: diu si el registre es queda o no, i actualitza la llista d'avions que ara mateix són dins la zona.

    Inputs:
        - decision: la decisió presa (dins, fora, sense posició...).
        - aircraft_id: l'identificador de l'avió (o None).
        - aircraft_in_region: conjunt d'avions que són dins la zona (es modifica).

    Outputs:
        - True si el registre s'ha de quedar, False si s'ha de descartar.
    """
    if decision == REGION_INSIDE:
        if aircraft_id is not None:
            aircraft_in_region.add(aircraft_id)
        return True
    if decision == REGION_OUTSIDE:
        if aircraft_id is not None:
            aircraft_in_region.discard(aircraft_id)
        return False
    if decision == REGION_NO_POSITION:
        return aircraft_id in aircraft_in_region
    return decision == REGION_ALWAYS_KEPT


def is_cat021_ground_record(category: CategoryMessage, record: DataRecord) -> bool:
    """
    Comprova si un registre CAT021 és d'un avió o vehicle a terra (bit GBS = 1 de l'item I021/040).

    Inputs:
        - category: la categoria del registre.
        - record: el registre a comprovar.

    Outputs:
        - True si és a terra, False en cas contrari.
    """
    if category is not CategoryMessage.CAT021:
        return False
    return any(field.item.item_type is DataItemType.I021_040 and any(subfield.name == "GBS" and subfield.content == 1 for subfield in field.item.content) for field in record.fields)


def filter_messages_on_ground(messages: list[AsterixMessage]) -> list[AsterixMessage]:
    """
    Treu tots els registres d'avions/vehicles que són a terra. Si un missatge es queda sense cap registre, també s'elimina.

    Inputs:
        - messages: la llista de missatges.

    Outputs:
        - La llista de missatges sense els registres de terra.
    """
    filtered_messages: list[AsterixMessage] = []

    for message in messages:
        records = [record for record in message.records if not is_cat021_ground_record(message.category, record)]
        if len(records) == len(message.records):
            filtered_messages.append(message)
        elif records:
            filtered_messages.append(AsterixMessage(message.category, message.length, records))

    return filtered_messages


# A partir d'aquesta mida (2 MB) val la pena descodificar en paral·lel
# MOTIU: engegar processos té un cost fix. Per a fitxers petits és més ràpid fer-ho tot en un sol
# procés; només a partir de 2 MB surt a compte repartir la feina.
PARALLEL_MIN_BYTES = 2 << 20


def chunk_size_for(data_len: int) -> int:
    """
    Calcula quina mida han de tenir els trossos del fitxer segons quants nuclis té l'ordinador, perquè la feina es reparteixi bé.

    Inputs:
        - data_len: la mida total de les dades en bytes.

    Outputs:
        - La mida recomanada de cada tros en bytes.
    """
    # ESTRATÈGIA (repartiment de feina): fem uns 4 trossos per nucli perquè, si un nucli acaba abans,
    # pugui agafar-ne un altre i cap es quedi sense fer res. Els límits (256 KB - 4 MB) eviten trossos
    # massa petits (massa cost d'enviament) o massa grans (mal repartiment).
    workers = os.cpu_count() or 1
    return max(1 << 18, min(4 << 20, data_len // (workers * 4)))


# Taules per passar ràpidament d'un valor (número o text) al seu tipus
# ESTRATÈGIA (diccionaris inversos): passar d'un valor al seu Enum amb un diccionari és més ràpid
# que fer servir el constructor de l'Enum (CategoryMessage(21)) milions de vegades.
CATEGORY_BY_VALUE = {category.value: category for category in CategoryMessage}
ITEM_TYPE_BY_VALUE = {item_type.value: item_type for item_type in DataItemType}
FIELD_TYPE_BY_VALUE = {field_type.value: field_type for field_type in DataFieldType}


# ESTRATÈGIA (enviar dades simples entre processos): els processos no comparteixen memòria, així que
# els resultats s'han de copiar. En lloc d'enviar els objectes (lent), els convertim en tuples i
# llistes simples i els empaquetem amb 'marshal', que és el format més ràpid de Python per a dades
# simples. Al procés principal es tornen a construir els objectes.
def encode_record(record: DataRecord) -> tuple:
    """
    Converteix un registre en tuples i llistes simples perquè es pugui enviar molt ràpid entre processos.

    Inputs:
        - record: el registre a convertir.

    Outputs:
        - Una tupla amb el registre en format simple.
    """
    return (record.fspec,[(field.item.item_type.value,field.field_type.value, [(s.pos, s.name, s.content) for s in field.item.content])for field in record.fields])


def rebuild_record(encoded: tuple) -> DataRecord:
    """
    Fa el contrari d'encode_record: torna a construir el registre a partir del format simple.

    Inputs:
        - encoded: el registre en format simple.

    Outputs:
        - El DataRecord reconstruït.
    """
    item_type_by_value = ITEM_TYPE_BY_VALUE
    field_type_by_value = FIELD_TYPE_BY_VALUE
    fspec, fields = encoded
    return DataRecord(fspec,[DataField( DataItem(item_type_by_value[item_type], [DataItemSubfield(pos, name, content) for pos, name, content in subfields]), field_type_by_value[field_type] ) for item_type, field_type, subfields in fields])


def encode_messages(messages: list[AsterixMessage]) -> list[tuple]:
    """
    Converteix una llista de missatges al format simple per poder-los enviar entre processos.

    Inputs:
        - messages: la llista de missatges.

    Outputs:
        - Una llista de tuples amb els missatges en format simple.
    """
    return [(message.category.value, message.length, [encode_record(record) for record in message.records] ) for message in messages]


def rebuild_messages(encoded: list[tuple]) -> list[AsterixMessage]:
    """
    Torna a construir els missatges a partir del format simple.

    Inputs:
        - encoded: la llista de missatges en format simple.

    Outputs:
        - La llista d'AsterixMessage reconstruïda.
    """
    category_by_value = CATEGORY_BY_VALUE
    return [AsterixMessage(category_by_value[category], length,[rebuild_record(record) for record in records]) for category, length, records in encoded ]


def decode_message_chunk_for_transfer(chunk: bytes) -> bytes:
    """
    S'executa en els processos de treball: descodifica un tros i el retorna empaquetat en bytes perquè arribi ràpid al procés principal.

    Inputs:
        - chunk: un tros de bytes amb missatges.

    Outputs:
        - Els missatges descodificats empaquetats en bytes.
    """
    # Això s'executa dins dels processos de treball (en paral·lel).
    gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        messages = decode_message_chunk(chunk)
        return marshal.dumps(encode_messages(messages))
    finally:
        if gc_was_enabled:
            gc.enable()


def load_message_chunk_from_transfer(payload: bytes) -> list[AsterixMessage]:
    """
    Desempaqueta els bytes que envia un procés de treball i en torna a fer missatges.

    Inputs:
        - payload: els bytes empaquetats.

    Outputs:
        - La llista de missatges.
    """
    return rebuild_messages(marshal.loads(payload))


def iter_decoded_chunks(data: bytes) -> Iterator[list[AsterixMessage]]:
    """
    Descodifica el fitxer per trossos. Si el fitxer és petit ho fa tot seguit; si és gran, reparteix la feina entre diversos processos perquè vagi més ràpid.

    Inputs:
        - data: els bytes del fitxer.

    Outputs:
        - Un generador que va donant la llista de missatges de cada tros.
    """
    if len(data) < PARALLEL_MIN_BYTES:
        for chunk in iter_asterix_chunks(data):
            yield decode_message_chunk(chunk)
        return

    # ESTRATÈGIA (paral·lelisme): cada tros es descodifica en un procés diferent, aprofitant tots els
    # nuclis de l'ordinador. Fem servir processos i no fils (threads) perquè en Python els fils no poden
    # executar codi Python a la vegada. 'executor.map' retorna els resultats en el mateix ordre que els
    # trossos, així els missatges no es desordenen.
    with ProcessPoolExecutor() as executor:
        payloads = executor.map(decode_message_chunk_for_transfer, iter_asterix_chunks(data, chunk_size_for(len(data))))
        for payload in payloads:
            yield load_message_chunk_from_transfer(payload)


def prefilter_region_messages(messages: list[AsterixMessage]) -> list[tuple]:
    """
    Fa una primera passada del filtre de zona: classifica cada registre i ja descarta els que segur que no calen. La decisió final es pren després, en ordre, perquè depèn dels avions que hi ha dins la zona.

    Inputs:
        - messages: la llista de missatges d'un tros.

    Outputs:
        - Una llista amb (categoria, mida, entrades) per a cada missatge que té alguna cosa útil.
    """
    prefiltered = []
    for message in messages:
        category = message.category
        entries = []
        for record in message.records:
            decision, aircraft_id = classify_region_record(category, record)
            if decision == REGION_INSIDE or decision == REGION_ALWAYS_KEPT:
                entries.append((decision, aircraft_id, record))
            elif aircraft_id is None:
                continue
            elif decision == REGION_OUTSIDE:
                entries.append((decision, aircraft_id, None))
            elif decision == REGION_NO_POSITION:
                entries.append((decision, aircraft_id, record))
        if entries:
            prefiltered.append((category.value, message.length, entries))
    return prefiltered


def decode_region_chunk_for_transfer(chunk: bytes) -> tuple[int, bytes]:
    """
    S'executa en els processos de treball: descodifica un tros, hi aplica el prefiltre de zona i ho empaqueta en bytes per enviar-ho al procés principal.

    Inputs:
        - chunk: un tros de bytes amb missatges.

    Outputs:
        - Una tupla (nombre de missatges, dades empaquetades).
    """
    gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        messages = decode_message_chunk(chunk)
        prefiltered = prefilter_region_messages(messages)
        encoded = [(category_value, length, [(decision, aircraft_id, None if record is None else encode_record(record)) for decision, aircraft_id, record in entries]) for category_value, length, entries in prefiltered ]
        return len(messages), marshal.dumps(encoded)
    finally:
        if gc_was_enabled:
            gc.enable()


# MOTIU: així el codi que fa servir els registres és el mateix tant si venen d'un altre procés
# (s'han de reconstruir amb rebuild_record) com si no (es fan servir tal qual amb keep_record).
def keep_record(record: DataRecord) -> DataRecord:
    """
    No fa res: retorna el registre tal qual. Es fa servir quan no cal reconstruir el registre (perquè no ha passat per un altre procés).

    Inputs:
        - record: un registre.

    Outputs:
        - El mateix registre.
    """
    return record


def iter_region_chunks(data: bytes) -> Iterator[tuple[int, list[tuple], Any]]:
    """
    Com iter_decoded_chunks però per al filtre de zona: descodifica per trossos (en paral·lel si el fitxer és gran) i prefiltra cada tros.

    Inputs:
        - data: els bytes del fitxer.

    Outputs:
        - Un generador que dona (nombre de missatges, entrades prefiltrades, funció per reconstruir registres).
    """
    if len(data) < PARALLEL_MIN_BYTES:
        for chunk in iter_asterix_chunks(data):
            messages = decode_message_chunk(chunk)
            yield len(messages), prefilter_region_messages(messages), keep_record
        return

    with ProcessPoolExecutor() as executor:
        payloads = executor.map(decode_region_chunk_for_transfer, iter_asterix_chunks(data, chunk_size_for(len(data))))
        for message_count, blob in payloads:
            yield message_count, marshal.loads(blob), rebuild_record


def decode_asterix_messages_impl(data: bytes) -> list[AsterixMessage]:
    """
    Junta en una sola llista tots els missatges que van sortint de cada tros.

    Inputs:
        - data: els bytes del fitxer.

    Outputs:
        - La llista completa de missatges descodificats.
    """
    return [message for chunk in iter_decoded_chunks(data) for message in chunk]


# Els números de categoria que sabem llegir (21 i 48)
# Conjunt congelat: comprovar si una categoria hi és és instantani.
CATEGORY_VALUES = frozenset(CategoryMessage._value2member_map_)

# Tot missatge ASTERIX comença amb 3 bytes: la categoria (1 byte) i la mida (2 bytes).
# La mida ja inclou aquests 3 bytes, així que un missatge mai pot fer menys de 3.
MIN_MESSAGE_LENGTH = 3


def decode_asterix_message(data: bytes, start: int = 0, end: int | None = None) -> AsterixMessage | None:
    """
    Descodifica un sol missatge ASTERIX: llegeix la capçalera (categoria i mida) i després tots els seus registres.

    Inputs:
        - data: els bytes on hi ha el missatge.
        - start: on comença el missatge.
        - end: on acaba el missatge (si no es dona, es calcula amb la mida).

    Outputs:
        - L'AsterixMessage descodificat, o None si no es pot llegir.
    """
    if start + MIN_MESSAGE_LENGTH > len(data) or data[start] not in CATEGORY_VALUES:
        return None
    length = (data[start + 1] << 8) | data[start + 2]
    if end is None:
        end = start + length
    end = min(end, len(data))

    category = CATEGORY_BY_VALUE[data[start]]
    records = decode_records_message(category, data, start + 3, end)
    if records is None:
        return None

    return AsterixMessage(category, length, records)


# Per a cada byte possible (0-255), els seus 7 primers bits ja separats (l'últim és el FX)
# ESTRATÈGIA (taula precalculada): en lloc de separar els bits de cada byte cada vegada, ho fem
# una sola vegada per als 256 bytes possibles. Després només cal consultar FSPEC_BITS[byte].
FSPEC_BITS = tuple(tuple((octet >> bit) & 1 for bit in range(7, 0, -1)) for octet in range(256))

# Aquí guardem les taules de get_dispatch perquè només es facin una vegada
# ESTRATÈGIA (memòria cau / cache): una cosa cara de calcular es calcula una vegada i es guarda.
DISPATCH_CACHE: dict = {}


def get_dispatch(category: CategoryMessage) -> tuple[tuple[tuple, ...], ...]:
    """
    Retorna la 'taula de consulta' d'una categoria, que diu què s'ha de fer per a cada bit del FSPEC. La primera vegada la crea i després la guarda per no haver-la de tornar a fer.

    Inputs:
        - category: la categoria (CAT021 o CAT048).

    Outputs:
        - La taula de consulta de la categoria.
    """
    table = DISPATCH_CACHE.get(category)
    if table is None:
        table = build_fspec_dispatch(category)
        DISPATCH_CACHE[category] = table
    return table


def build_fspec_dispatch(category: CategoryMessage) -> tuple[tuple[tuple, ...], ...]:
    """
    Prepara per endavant una taula que, per a cada possible byte del FSPEC, diu directament quins Data Items hi ha i com llegir-los. Així no cal calcular-ho cada vegada i la lectura va molt més ràpida.

    Inputs:
        - category: la categoria (CAT021 o CAT048).

    Outputs:
        - Una taula (tupla de tuples) amb la informació de cada item per a cada byte del FSPEC.
    """
    frn_map = FRN_MAPS.get(category, {})
    item_decoders = ITEM_DECODERS.get(category, {})

    entries: dict[int, tuple | None] = {}
    for frn, item_type in frn_map.items():
        spec = ITEM_SPECS.get(item_type)
        if spec is None:
            continue

        field_type = spec.field_type
        fixed_length = None
        end_fn = None
        end_param = None

        if field_type is DataFieldType.FIXED:
            fixed_length = spec.length
        elif field_type is DataFieldType.EXTENDED:
            end_fn, end_param = extended_item_end, spec.max_octets
        elif field_type is DataFieldType.REPETITIVE:
            end_fn, end_param = repetitive_item_end, spec.repetition_size
        elif field_type is DataFieldType.COMPOUND:
            if spec.subfield_formats is not None:
                end_fn = compound_variable_item_end
                end_param = (item_type, compound_subfield_end_fns(spec.subfield_formats))
            else:
                end_fn = compound_item_end
                end_param = (item_type, compound_octet_tables(spec.subfield_lengths))
        elif field_type is DataFieldType.LENGTH_INDICATED:
            end_fn = length_indicated_item_end
        else:
            continue

        decode_fn = None
        if item_type in ASKED_DATA_ITEMS:
            decode_fn = item_decoders.get(item_type, None)

        entries[frn] = (item_type, field_type, fixed_length, end_fn, end_param, decode_fn)

    # ESTRATÈGIA CLAU (taula de consulta del FSPEC): per a cada byte del FSPEC i cada valor possible
    # (0-255) guardem directament la llista d'items que hi ha i com llegir-los. Així, per a cada
    # registre, en lloc de mirar bit a bit i buscar a diversos diccionaris, fem una sola consulta.
    # Fem servir tuples (no llistes) perquè no canvien i són més ràpides i lleugeres.
    # Els FRN sense definició es marquen amb -1 per saber que el missatge no es pot llegir.
    max_frn = max(frn_map, default=0)
    octet_count = (max_frn + 6) // 7

    table = []
    for k in range(octet_count):
        per_octet = []
        for octet in range(256):
            row = []
            for pos, bit in enumerate(FSPEC_BITS[octet], start=1):
                if bit:
                    frn = k * 7 + pos
                    entry = entries.get(frn)
                    if entry is None:
                        entry = (None, None, None, -1, (category, frn), None)
                    row.append(entry)
            per_octet.append(tuple(row))
        table.append(tuple(per_octet))
    return tuple(table)


def decode_records_message(category: CategoryMessage, data: bytes, offset: int = 0, end: int | None = None) -> list[DataRecord] | None:
    """
    Llegeix tots els registres d'un missatge: per a cada registre llegeix el FSPEC per saber quins items hi ha, i després els va llegint (o saltant si no s'han demanat) un per un.

    Inputs:
        - category: la categoria del missatge.
        - data: els bytes.
        - offset: on comencen els registres.
        - end: on acaba el missatge.

    Outputs:
        - La llista de registres, o None si hi ha algun item desconegut i no es pot continuar.
    """
    if end is None or end > len(data):
        end = len(data)

    records: list[DataRecord] = []
    # Copiem a variables locals el que fem servir dins del bucle (és més ràpid que buscar-ho a fora).
    dispatch = get_dispatch(category)
    dispatch_len = len(dispatch)
    fspec_bits = FSPEC_BITS

    while offset < end:
        fspec: list[int] = []
        present: tuple = ()
        k = 0
        while True:
            if offset >= end:
                return records
            fspec_octet = data[offset]
            offset += 1
            fspec += fspec_bits[fspec_octet]
            if k < dispatch_len:
                present += dispatch[k][fspec_octet]
            elif fspec_octet & 0xFE:
                return None
            k += 1
            if not fspec_octet & 1:
                break

        fields: list[DataField] = []
        # ESTRATÈGIA: guardem el mètode 'append' en una variable per no haver-lo de buscar cada vegada.
        append_field = fields.append
        for _, field_type, fixed_length, end_fn, end_param, decode_fn in present:
            # ESTRATÈGIA (camí ràpid): la majoria d'items són de mida fixa; en aquest cas només sumem la mida
            # sense cridar cap funció. Per als altres formats cridem la funció que sap on acaben.
            if fixed_length is not None:
                item_end = offset + fixed_length
            else:
                item_end = end_fn(data, offset, end, end_param)
                if item_end == -1:
                    return None
            if item_end > end:
                return records
            # Només descodifiquem si l'item ens l'han demanat; si no, simplement el saltem (molt més ràpid).
            if decode_fn is not None:
                append_field(DataField(decode_fn(data[offset:item_end]), field_type))
            offset = item_end
        records.append(DataRecord(fspec, fields))

    return records


def extended_item_end(data: bytes, offset: int, end: int, max_octets: int | None) -> int:
    """
    Troba on acaba un Data Item de longitud variable (estès): va llegint bytes mentre l'últim bit (FX) diu que n'hi ha més.

    Inputs:
        - data: els bytes.
        - offset: on comença l'item.
        - end: on acaba el missatge.
        - max_octets: màxim de bytes que pot tenir (o None si no hi ha límit).

    Outputs:
        - La posició on acaba l'item (si passa de 'end', vol dir que està tallat).
    """
    limit = offset + max_octets if max_octets else -1
    while offset < end:
        octet = data[offset]
        offset += 1
        if not octet & 1 or offset == limit:
            return offset
    return end + 1


def repetitive_item_end(data: bytes, offset: int, end: int, repetition_size: int) -> int:
    """
    Troba on acaba un Data Item repetitiu: el primer byte diu quantes repeticions hi ha, i es multiplica per la mida de cadascuna.

    Inputs:
        - data: els bytes.
        - offset: on comença l'item.
        - end: on acaba el missatge.
        - repetition_size: mida en bytes de cada repetició.

    Outputs:
        - La posició on acaba l'item.
    """
    if offset >= end:
        return end + 1
    return offset + 1 + data[offset] * repetition_size


# ESTRATÈGIA (taula precalculada): igual que amb el FSPEC, calculem per endavant quant ocupen els
# subcamps per a cada byte de presència possible, i després només cal consultar la taula.
def compound_octet_tables(subfield_lengths: tuple[int, ...]) -> tuple[tuple[int, ...], ...]:
    """
    Prepara unes taules que, per a cada byte de presència d'un item compost, diuen quants bytes ocupen els subcamps marcats. Serveix per anar més ràpid després.

    Inputs:
        - subfield_lengths: la mida de cada subcamp de l'item compost.

    Outputs:
        - Una taula per a cada byte de presència (-1 si hi ha algun subcamp no definit).
    """
    tables = []
    for k in range((len(subfield_lengths) + 6) // 7):
        lengths = subfield_lengths[k * 7:k * 7 + 7]
        row = []
        for octet in range(256):
            bits = FSPEC_BITS[octet]
            if any(bits[len(lengths):]):
                row.append(-1)
            else:
                row.append(sum(length for length, bit in zip(lengths, bits) if bit))
        tables.append(tuple(row))
    return tuple(tables)


def compound_item_end(data: bytes, offset: int, end: int, param: tuple[DataItemType, tuple[tuple[int, ...], ...]]) -> int:
    """
    Troba on acaba un Data Item compost (amb subcamps de mida fixa): llegeix els bytes de presència i suma la mida dels subcamps que hi són.

    Inputs:
        - data: els bytes.
        - offset: on comença l'item.
        - end: on acaba el missatge.
        - param: l'item i les taules preparades per compound_octet_tables.

    Outputs:
        - La posició on acaba l'item, o -1 si hi ha un subcamp desconegut.
    """
    _, octet_tables = param
    content_length = 0
    k = 0
    while offset < end:
        octet = data[offset]
        offset += 1
        # Si hi ha més bytes de presència dels que coneixem, només poden portar el bit FX (si no, és un error).
        length = octet_tables[k][octet] if k < len(octet_tables) else (-1 if octet & 0xFE else 0)
        if length == -1:
            return -1
        content_length += length
        k += 1
        if not octet & 1:
            return offset + content_length
    # Els bytes de presència s'han sortit del missatge: està tallat.
    return end + 1


def length_indicated_item_end(data: bytes, offset: int, end: int, param: None) -> int:
    """
    Troba on acaba un Data Item que diu la seva pròpia mida al primer byte (com el REF o el SP).

    Inputs:
        - data: els bytes.
        - offset: on comença l'item.
        - end: on acaba el missatge.
        - param: no es fa servir.

    Outputs:
        - La posició on acaba l'item, o -1 si la mida és 0 (no vàlida).
    """
    if offset >= end:
        return end + 1
    length = data[offset]
    if length == 0:
        return -1
    return offset + length


def fixed_item_end(data: bytes, offset: int, end: int, length: int) -> int:
    """
    Troba on acaba un Data Item de mida fixa: simplement suma la seva mida.

    Inputs:
        - data: els bytes (no es fan servir).
        - offset: on comença l'item.
        - end: on acaba el missatge (no es fa servir).
        - length: mida de l'item en bytes.

    Outputs:
        - La posició on acaba l'item.
    """
    return offset + length


# Quina funció fem servir per saber on acaba cada tipus de subcamp
# MOTIU (diccionari de funcions): triem la funció a fer servir segons el format sense haver de fer
# if/elif; a Python les funcions es poden guardar en un diccionari com qualsevol altre valor.
SUBFIELD_END_FNS = {
    DataFieldType.FIXED: fixed_item_end,
    DataFieldType.EXTENDED: extended_item_end,
    DataFieldType.REPETITIVE: repetitive_item_end,
}


def compound_subfield_end_fns(subfield_formats: tuple[tuple[DataFieldType, int | None], ...]) -> tuple[tuple[Any, int | None], ...]:
    """
    Per a cada subcamp d'un item compost 'complicat', tria quina funció s'ha de fer servir per saber on acaba (fix, estès o repetitiu).

    Inputs:
        - subfield_formats: el format i la mida de cada subcamp.

    Outputs:
        - Una tupla de parelles (funció, paràmetre), una per subcamp.
    """
    # Per a cada subcamp, una parella (funció, paràmetre) que ens diu on acaba.
    return tuple((SUBFIELD_END_FNS[field_type], size) for field_type, size in subfield_formats)


def compound_variable_item_end(data: bytes, offset: int, end: int, param: tuple[DataItemType, tuple[tuple[Any, int | None], ...]]) -> int:
    """
    Troba on acaba un Data Item compost on els subcamps poden tenir mida variable: llegeix quins subcamps hi són i va saltant-los un per un.

    Inputs:
        - data: els bytes.
        - offset: on comença l'item.
        - end: on acaba el missatge.
        - param: l'item i les funcions de cada subcamp.

    Outputs:
        - La posició on acaba l'item, o -1 si hi ha un subcamp desconegut.
    """
    _, subfield_end_fns = param
    present: list[int] = []
    while True:
        if offset >= end:
            return end + 1
        octet = data[offset]
        offset += 1
        present += FSPEC_BITS[octet]
        if not octet & 1:
            break

    for index, bit in enumerate(present):
        if not bit:
            continue
        if index >= len(subfield_end_fns):
            # Subcamp que no coneixem: no sabem quant ocupa, així que no podem seguir.
            return -1
        end_fn, end_param = subfield_end_fns[index]
        offset = end_fn(data, offset, end, end_param)
        if offset > end:
            return offset
    return offset

######################
######################  CAT021

# Taula de lletres de 6 bits que fan servir els callsigns (cada número és una lletra)
# ESTRATÈGIA: per convertir els números de 6 bits en lletres només cal mirar la posició dins
# d'aquest text (molt més ràpid que fer una cadena d'if o calcular el caràcter).
IA5_6BIT_CHARACTERS = (
    "?ABCDEFGHIJKLMNO"
    "PQRSTUVWXYZ?????"
    " ???????????????"
    "0123456789??????"
)

def decode_data_item_I021_010(item_type: DataItemType, data: bytes) -> DataItem:
    """
    Llegeix l'I021/010: diu de quina estació ve la dada (SAC = codi de la zona, SIC = codi del sistema).

    Inputs:
        - item_type: el tipus d'item (I021/010).
        - data: els 2 bytes de l'item.

    Outputs:
        - Un DataItem amb els subcamps SAC i SIC.
    """
    sac = data[0]  # SAC: codi de la zona (1 byte)
    sic = data[1]  # SIC: codi del sistema/radar (1 byte)
    return DataItem(item_type, [DataItemSubfield(pos=0, name="SAC", content=sac),DataItemSubfield(pos=1, name="SIC", content=sic)])

def decode_data_item_I021_040(item_type: DataItemType, data: bytes) -> DataItem:
    """
    Llegeix l'I021/040: explica com és la dada que envia l'avió (tipus de transmissor, si és simulada, si és de test, si l'avió és a terra (GBS)...). Pot tenir extensions, i les va llegint mentre el bit FX ho indiqui.

    Inputs:
        - item_type: el tipus d'item (I021/040).
        - data: els bytes de l'item.

    Outputs:
        - Un DataItem amb tots els indicadors (ATP, ARC, RC, RAB, GBS, SIM...).
    """
    idx = 0
    octet = data[idx]
    idx += 1

    subfields = [
        DataItemSubfield(pos=0, name="ATP", content=(octet >> 5) & 0b111),
        DataItemSubfield(pos=1, name="ARC", content=(octet >> 3) & 0b11),
        DataItemSubfield(pos=2, name="RC", content=(octet >> 2) & 0b1),
        DataItemSubfield(pos=3, name="RAB", content=(octet >> 1) & 0b1),
    ]

    fx = octet & 0b1
    pos = len(subfields)

    extent_index = 1
    while fx == 1:
        octet = data[idx]
        idx += 1

        if extent_index == 1:
            extent_subfields = (
                ("DCR", (octet >> 7) & 0b1),
                ("GBS", (octet >> 6) & 0b1),
                ("SIM", (octet >> 5) & 0b1),
                ("TST", (octet >> 4) & 0b1),
                ("SAA", (octet >> 3) & 0b1),
                ("CL", (octet >> 1) & 0b11),
            )
        elif extent_index == 2:
            # Segona extensió: condicions d'error (els bits 8 i 7 no s'utilitzen)
            extent_subfields = (
                ("SPARE", (octet >> 6) & 0b1),
                ("IPC", (octet >> 5) & 0b1),
                ("NOGO", (octet >> 4) & 0b1),
                ("CPR", (octet >> 3) & 0b1),
                ("LDPJ", (octet >> 2) & 0b1),
                ("RCF", (octet >> 1) & 0b1),
            )
        else:
            # Si hi ha més extensions que no coneixem, les guardem tal qual (el byte sense traduir)
            extent_subfields = (("RAW_OCTET", octet),)

        subfields.extend(DataItemSubfield(pos=pos + index, name=name, content=value) for index, (name, value) in enumerate(extent_subfields))
        pos += len(extent_subfields)
        fx = octet & 0b1
        extent_index += 1

    return DataItem(item_type, subfields)

def decode_data_item_I021_070(item_type: DataItemType, data: bytes) -> DataItem:
    """
    Llegeix l'I021/070: el codi Mode 3/A (el 'squawk' de 4 xifres) en format octal.

    Inputs:
        - item_type: el tipus d'item (I021/070).
        - data: els 2 bytes de l'item.

    Outputs:
        - Un DataItem amb el codi Mode 3/A com a text (per exemple '7000').
    """
    value = int.from_bytes(data[0:2], "big")
    mode3a_octal = format(value & 0x0FFF, '04o')

    return DataItem(item_type, [DataItemSubfield(pos=0, name="MODE 3A", content=mode3a_octal)])

def decode_data_item_I021_073(item_type: DataItemType, data: bytes) -> DataItem:
    """
    Llegeix l'I021/073: l'hora en què s'ha rebut la posició de l'avió, en segons des de mitjanit.

    Inputs:
        - item_type: el tipus d'item (I021/073).
        - data: els 3 bytes de l'item.

    Outputs:
        - Un DataItem amb l'hora de recepció en segons.
    """
    # Hora de recepció de la posició: 3 bytes que formen un número sense signe
    value = int.from_bytes(data[0:3], "big")
    # Cada unitat val 1/128 s, així que dividim per 128 per tenir segons des de mitjanit (UTC)
    time_of_message_reception = value / 128.0
    return DataItem(item_type, [DataItemSubfield(pos=0, name="TIME OF MESSAGE RECEPTION", content=time_of_message_reception)])

def decode_data_item_I021_080(item_type: DataItemType, data: bytes) -> DataItem:
    """
    Llegeix l'I021/080: l'adreça ICAO de l'avió, un codi únic de 24 bits per a cada avió (com una matrícula electrònica).

    Inputs:
        - item_type: el tipus d'item (I021/080).
        - data: els 3 bytes de l'item.

    Outputs:
        - Un DataItem amb l'adreça en hexadecimal (per exemple '3C6586').
    """
    # Adreça de 24 bits. La mostrem en hexadecimal, que és com s'escriuen normalment les adreces ICAO.
    target_address = int.from_bytes(data[0:3], "big")
    return DataItem(item_type, [DataItemSubfield(pos=0, name="TARGET ADDRESS", content=f"{target_address:06X}")])

def decode_data_item_I021_131(item_type: DataItemType, data: bytes) -> DataItem:
    """
    Llegeix l'I021/131: la posició de l'avió en latitud i longitud amb alta precisió.

    Inputs:
        - item_type: el tipus d'item (I021/131).
        - data: els 8 bytes de l'item.

    Outputs:
        - Un DataItem amb la latitud i la longitud en graus.
    """
    latitude_raw = int.from_bytes(data[0:4], byteorder="big", signed=True)

    longitude_raw = int.from_bytes(data[4:8], byteorder="big",signed=True)

    lsb = 180.0 / (2 ** 30)

    latitude = latitude_raw * lsb
    longitude = longitude_raw * lsb

    return DataItem(item_type,[DataItemSubfield(pos=0,name="LATITUDE",content=latitude),DataItemSubfield(pos=4,name="LONGITUDE",content=longitude)])


def decode_data_item_I021_145(item_type: DataItemType, data: bytes) -> DataItem:
    """
    Llegeix l'I021/145: el nivell de vol (Flight Level) de l'avió.

    Inputs:
        - item_type: el tipus d'item (I021/145).
        - data: els 2 bytes de l'item.

    Outputs:
        - Un DataItem amb el nivell de vol (FL).
    """
    value = int.from_bytes(data[0:2], "big", signed=True)
    flight_level = value / 4.0
    return DataItem(item_type, [DataItemSubfield(pos=0, name="FLIGHT LEVEL", content=flight_level)])


def decode_data_item_I021_170(item_type: DataItemType, data: bytes) -> DataItem:
    """
    Llegeix l'I021/170: l'indicatiu de l'avió (el 'callsign', per exemple 'VLG1234'), de fins a 8 caràcters.

    Inputs:
        - item_type: el tipus d'item (I021/170).
        - data: els 6 bytes de l'item.

    Outputs:
        - Un DataItem amb l'indicatiu com a text.
    """
    # Són 8 lletres de 6 bits cadascuna; la primera lletra és la de més a l'esquerra
    value = int.from_bytes(data[0:6], "big")
    characters = "".join(IA5_6BIT_CHARACTERS[(value >> shift) & 0b111111] for shift in range(42, -1, -6))
    # Les posicions que sobren s'omplen amb espais, així que els traiem del final
    target_identification = characters.rstrip(" ")
    return DataItem(item_type, [DataItemSubfield(pos=0, name="TARGET IDENTIFICATION", content=target_identification)])


def decode_data_item_I021_REF(item_type: DataItemType, data: bytes) -> DataItem:
    """
    Llegeix l'I021/REF (camp d'extensió reservat). Li afegeix uns zeros al final per evitar errors si les dades venen curtes, i si al final no quadra el deixa buit.

    Inputs:
        - item_type: el tipus d'item (I021/REF).
        - data: els bytes de l'item.

    Outputs:
        - Un DataItem amb els subcamps del REF (o buit si no es pot llegir bé).
    """
    subfields, offset = decode_ref_subfields(data + REF_PADDING)
    if offset > len(data):
        return DataItem(item_type, [])
    return DataItem(item_type, subfields)


# Zeros que afegim al final del REF: és més llarg que tots els subcamps junts, així no ens
# sortim mai de les dades encara que vinguin curtes.
# ESTRATÈGIA (farciment): així no cal comprovar a cada pas si ens sortim de les dades. Al final
# es mira una sola vegada si hem llegit més del compte (i llavors es descarta).
REF_PADDING = bytes(64)


def decode_ref_subfields(data: bytes) -> tuple[list[DataItemSubfield], int]:
    """
    Fa la feina de veritat de l'I021/REF: mira quins subcamps hi ha (BPS, SelH, NAV, GAO, SGV, STA, TNH, MES) i els va llegint un per un. El més important per al projecte és el BPS, que és la pressió barimètrica (QNH) que porta l'avió.

    Inputs:
        - data: els bytes del REF (amb zeros afegits al final).

    Outputs:
        - Una tupla (llista de subcamps, posició on s'ha acabat de llegir).
    """
    subfields = []
    items_indicator = data[1]

    offset = 2

    # Bit 8 - BPS: pressió barimètrica (QNH)
    if items_indicator & 0b10000000:
        value = int.from_bytes(data[offset:offset + 2], byteorder="big")

        # El BPS es compta a partir de 800 hPa, en passos de 0,1 hPa.
        bps = 800 + (value & 0x0FFF) * 0.1

        subfields.append(DataItemSubfield(pos=0,name="BPS",content=bps))

        offset += 2

    # Bit 7 - SelH: rumb seleccionat pel pilot
    if items_indicator & 0b01000000:
        value = int.from_bytes(data[offset:offset + 2], byteorder="big")

        hrd = (value >> 11) & 0b1
        stat = (value >> 10) & 0b1
        selected_heading = (value & 0x03FF) * 0.703125

        subfields.append(DataItemSubfield(pos=1,name="SELH", content={"HRD": hrd,"STAT": stat,"SELECTED HEADING": selected_heading}))

        offset += 2

    # Bit 6 - NAV: mode de navegació (pilot automàtic, etc.)
    if items_indicator & 0b00100000:
        value = data[offset]

        ap = (value >> 7) & 0b1
        vn = (value >> 6) & 0b1
        ah = (value >> 5) & 0b1
        am = (value >> 4) & 0b1
        mfm_ep = (value >> 3) & 0b1
        mfm_val = (value >> 2) & 0b1

        subfields.append(DataItemSubfield(pos=2,name="NAV",content={"AP": ap,"VN": vn,"AH": ah,"AM": am,"MFM_EP": mfm_ep,"MFM_VAL": mfm_val}))

        offset += 1

    # Bit 5 - GAO: on està posada l'antena GPS dins l'avió
    if items_indicator & 0b00010000:
        value = data[offset]

        # Desplaçament lateral (bits 8 a 6): el bit 8 diu el costat (0 esquerra, 1 dreta) i els
        # bits 7-6 la distància en passos de 2 m. Si és '000' vol dir que no hi ha dada;
        # si és '100' vol dir 0 m.
        lateral_direction = (value >> 7) & 0b1
        lateral_magnitude = (value >> 5) & 0b11
        if lateral_direction == 0 and lateral_magnitude == 0:
            lateral, lateral_status = None, "NO DATA"
        else:
            lateral, lateral_status = lateral_magnitude * 2, "VALID"

        # Desplaçament longitudinal (bits 5 a 1): 0 = no hi ha dada, 1 = el sensor ja l'ha
        # corregit, i a partir de 2 la distància és (N - 1) * 2 m (de 2 m a 60 m).
        longitudinal_raw = value & 0b00011111
        if longitudinal_raw == 0:
            longitudinal, longitudinal_status = None, "NO DATA"
        elif longitudinal_raw == 1:
            longitudinal, longitudinal_status = None, "APPLIED BY SENSOR"
        else:
            longitudinal, longitudinal_status = (longitudinal_raw - 1) * 2, "VALID"

        subfields.append(DataItemSubfield(pos=3,name="GAO",content={"LATERAL DIRECTION": lateral_direction,"LATERAL": lateral,"LATERAL STATUS": lateral_status,"LONGITUDINAL": longitudinal,"LONGITUDINAL STATUS": longitudinal_status}))

        offset += 1

    # Bit 4 - SGV: velocitat i direcció quan l'avió és a terra
    if items_indicator & 0b00001000:

        value = int.from_bytes(data[offset:offset + 2], byteorder="big")

        stp = (value >> 15) & 0b1
        hts = (value >> 14) & 0b1
        htt = (value >> 13) & 0b1
        hrd = (value >> 12) & 0b1
        gss = ((value >> 1) & 0x07FF) * 0.125
        fx = value & 0b1

        sgv_content = {"STP": stp, "HTS": hts, "HTT": htt, "HRD": hrd, "GSS": gss, "FX": fx }

        offset += 2

        # Primera extensió del SGV
        if fx == 1:
            extension = data[offset]

            hgt = ((extension >> 1) & 0x7F) * 2.8125
            extension_fx = extension & 0b1

            sgv_content["HGT"] = hgt
            sgv_content["Extension FX"] = extension_fx

            offset += 1

            # No hi ha més extensions definides, però si FX = 1 n'hi ha igualment: les saltem
            # perquè els següents subcamps del REF es llegeixin des del lloc correcte.
            while extension_fx:
                extension = data[offset]
                offset += 1
                sgv_content["UNDEFINED EXTENSIONS"] = sgv_content.get("UNDEFINED EXTENSIONS", 0) + 1
                extension_fx = extension & 0b1

        subfields.append(DataItemSubfield(pos=4, name="SGV",content=sgv_content))

    # Bit 3 - STA: estat de l'avió
    if items_indicator & 0b00000100:

        value = data[offset]

        es = (value >> 7) & 0b1
        uat = (value >> 6) & 0b1
        rce_ep = (value >> 5) & 0b1
        rce_val = (value >> 3) & 0b11  # bits 5 i 4
        rrl_ep = (value >> 2) & 0b1    # bit 3
        rrl_val = (value >> 1) & 0b1
        fx = value & 0b1

        sta_content = {"ES": es, "UAT": uat, "RCE_EP": rce_ep, "RCE_VAL": rce_val, "RRL_EP": rrl_ep, "RRL_VAL": rrl_val, "FX": fx }

        offset += 1

        # Primera extensió del STA
        if fx == 1:
            extension = data[offset]

            ps3_ep = (extension >> 7) & 0b1
            ps3_val = (extension >> 4) & 0b111
            tpw_ep = (extension >> 3) & 0b1
            tpw_val = (extension >> 1) & 0b11
            extension_fx = extension & 0b1

            sta_content["PS3_EP"] = ps3_ep
            sta_content["PS3_VAL"] = ps3_val
            sta_content["TPW_EP"] = tpw_ep
            sta_content["TPW_VAL"] = tpw_val
            sta_content["EXTENSION 1 FX"] = extension_fx

            offset += 1

            # Segona extensió del STA
            if extension_fx == 1:
                extension_2 = data[offset]

                tsi_ep = (extension_2 >> 7) & 0b1
                tsi_val = (extension_2 >> 5) & 0b11
                muo_ep = (extension_2 >> 4) & 0b1
                muo_val = (extension_2 >> 3) & 0b1
                rwc_ep = (extension_2 >> 2) & 0b1
                rwc_val = (extension_2 >> 1) & 0b1
                extension_2_fx = extension_2 & 0b1

                sta_content["TSI_EP"] = tsi_ep
                sta_content["TSI_VAL"] = tsi_val
                sta_content["MUO_EP"] = muo_ep
                sta_content["MUO_VAL"] = muo_val
                sta_content["RWC_EP"] = rwc_ep
                sta_content["RWC_VAL"] = rwc_val
                sta_content["EXTENSION 2 FX"] = extension_2_fx

                offset += 1

                # Tercera extensió del STA
                if extension_2_fx == 1:
                    extension_3 = data[offset]

                    daa_ep = (extension_3 >> 7) & 0b1
                    daa_val = (extension_3 >> 5) & 0b11
                    df17ca_ep = (extension_3 >> 4) & 0b1
                    df17ca_val = (extension_3 >> 1) & 0b111
                    extension_3_fx = extension_3 & 0b1

                    sta_content["DAA_EP"] = daa_ep
                    sta_content["DAA_VAL"] = daa_val
                    sta_content["DF17CA_EP"] = df17ca_ep
                    sta_content["DF17CA_VAL"] = df17ca_val
                    sta_content["EXTENSION 3 FX"] = extension_3_fx

                    offset += 1

                    # Quarta extensió del STA
                    if extension_3_fx == 1:
                        extension_4 = data[offset]

                        svh_ep = (extension_4 >> 7) & 0b1
                        svh_val = (extension_4 >> 5) & 0b11
                        catc_ep = (extension_4 >> 4) & 0b1
                        catc_val = (extension_4 >> 1) & 0b111
                        extension_4_fx = extension_4 & 0b1

                        sta_content["SVH_EP"] = svh_ep
                        sta_content["SVH_VAL"] = svh_val
                        sta_content["CATC_EP"] = catc_ep
                        sta_content["CATC_VAL"] = catc_val
                        sta_content["EXTENSION 4 FX"] = extension_4_fx

                        offset += 1

                        # Cinquena extensió del STA
                        if extension_4_fx == 1:
                            extension_5 = data[offset]

                            tao_ep = (extension_5 >> 7) & 0b1
                            tao_val = (extension_5 >> 2) & 0b11111
                            extension_5_fx = extension_5 & 0b1

                            sta_content["TAO_EP"] = tao_ep
                            sta_content["TAO_VAL"] = tao_val
                            sta_content["EXTENSION 5 FX"] = extension_5_fx

                            offset += 1

                            # No hi ha més extensions definides, però si FX = 1 les saltem igualment
                            # perquè el TNH i el MES es llegeixin des del lloc correcte.
                            while extension_5_fx:
                                extension = data[offset]
                                offset += 1
                                sta_content["UNDEFINED EXTENSIONS"] = sta_content.get("UNDEFINED EXTENSIONS", 0) + 1
                                extension_5_fx = extension & 0b1

        subfields.append(DataItemSubfield(pos=5, name="STA",content=sta_content))

    # Bit 2 - TNH: rumb respecte al nord geogràfic
    if items_indicator & 0b00000010:
        value = int.from_bytes(data[offset:offset + 2], byteorder="big")

        true_north_heading = value * (360.0 / (2 ** 16))

        subfields.append(DataItemSubfield(pos=6,name="TNH",content=true_north_heading))

        offset += 2

    # Bit 1 - MES: dades militars
    if items_indicator & 0b00000001:

        # Primer byte: diu quins subcamps del MES hi ha
        primary = data[offset]

        sum_present = (primary >> 7) & 0b1
        pno_present = (primary >> 6) & 0b1
        em1_present = (primary >> 5) & 0b1
        xp_present = (primary >> 4) & 0b1
        fom_present = (primary >> 3) & 0b1
        m2_present = (primary >> 2) & 0b1
        fx = primary & 0b1

        mes_content = {"SUM": sum_present, "PNO": pno_present, "EM1": em1_present, "XP": xp_present, "FOM": fom_present, "M2": m2_present, "FX": fx }

        offset += 1


        while fx:
            extension = data[offset]
            offset += 1
            if extension & 0xFE:
                mes_content["UNDEFINED SUBFIELDS"] = 1
            fx = extension & 0b1


        if sum_present == 1:
            value = data[offset]

            m5 = (value >> 7) & 0b1
            id_flag = (value >> 6) & 0b1
            da = (value >> 5) & 0b1
            m1 = (value >> 4) & 0b1
            m2 = (value >> 3) & 0b1
            m3 = (value >> 2) & 0b1
            mc = (value >> 1) & 0b1
            po = value & 0b1

            mes_content["SUM_CONTENT"] = {"M5": m5, "ID": id_flag, "DA": da, "M1": m1, "M2": m2, "M3": m3, "MC": mc, "PO": po}

            offset += 1


        if pno_present == 1:
            value = int.from_bytes(data[offset:offset + 4],byteorder="big")

            pin = (value >> 16) & 0x3FFF
            national_origin = value & 0x07FF

            mes_content["PNO_CONTENT"] = {"PIN": pin,"NATIONAL ORIGIN": national_origin}

            offset += 4

        # Subcamp 3 - codi Mode 1 estès
        if em1_present == 1:
            value = int.from_bytes(data[offset:offset + 2],byteorder="big")

            v = (value >> 15) & 0b1
            l = (value >> 13) & 0b1

            mode_1 = value & 0x0FFF

            a = (mode_1 >> 9) & 0b111
            b = (mode_1 >> 6) & 0b111
            c = (mode_1 >> 3) & 0b111
            d = mode_1 & 0b111

            code = f"{a}{b}{c}{d}"

            mes_content["EM1_CONTENT"] = {"V": v, "L": l, "Code": code}

            offset += 2

        # Subcamp 4 - presència del pols X
        if xp_present == 1:
            value = data[offset]

            xp = (value >> 5) & 0b1
            x5 = (value >> 4) & 0b1
            xc = (value >> 3) & 0b1
            x3 = (value >> 2) & 0b1
            x2 = (value >> 1) & 0b1
            x1 = value & 0b1

            mes_content["XP_CONTENT"] = {"XP": xp, "X5": x5,"XC": xc,"X3": x3,"X2": x2,"X1": x1}

            offset += 1

        # Subcamp 5 - figura de mèrit (qualitat)
        if fom_present == 1:
            value = data[offset]

            fom = value & 0b00011111

            mes_content["FOM_CONTENT"] = {"FOM": fom}

            offset += 1

        # Subcamp 6 - codi Mode 2
        if m2_present == 1:
            value = int.from_bytes(data[offset:offset + 2], byteorder="big")

            v = (value >> 15) & 0b1
            l = (value >> 13) & 0b1

            mode_2 = value & 0x0FFF

            a = (mode_2 >> 9) & 0b111
            b = (mode_2 >> 6) & 0b111
            c = (mode_2 >> 3) & 0b111
            d = mode_2 & 0b111

            code = f"{a}{b}{c}{d}"

            mes_content["M2_CONTENT"] = {"V": v, "L": l, "Code": code }

            offset += 2

        subfields.append(DataItemSubfield(pos=7, name="MES", content=mes_content))

    return subfields, offset

######################  CAT048
######################  CAT048
def decode_data_item_I048_010(item_type: DataItemType, data: bytes) -> DataItem:
    """
    Llegeix l'I048/010: diu de quin radar ve la dada (SAC = codi de la zona, SIC = codi del radar).

    Inputs:
        - item_type: el tipus d'item (I048/010).
        - data: els 2 bytes de l'item.

    Outputs:
        - Un DataItem amb els subcamps SAC i SIC.
    """
    sac = data[0] # SAC: codi de la zona (1 byte)
    sic = data[1] # SIC: codi del sistema/radar (1 byte)
    return DataItem(item_type, [DataItemSubfield(pos=0, name="SAC", content=sac), DataItemSubfield(pos=1, name="SIC", content=sic)])

def decode_data_item_I048_140(item_type: DataItemType, data: bytes) -> DataItem:
    """
    Llegeix l'I048/140: l'hora de la detecció del radar, en segons des de mitjanit.

    Inputs:
        - item_type: el tipus d'item (I048/140).
        - data: els 3 bytes de l'item.

    Outputs:
        - Un DataItem amb l'hora en segons.
    """
    # Hora del dia: 3 bytes que formen un número sense signe
    value = int.from_bytes(data[0:3], "big")
    # Cada unitat val 1/128 s, així que dividim per 128 per tenir segons des de mitjanit (UTC)
    absolute_time_stamping = value / 128
    return DataItem(item_type, [DataItemSubfield(pos=0, name="ABSOLUTE TIMESTAMPING", content=absolute_time_stamping)])

def decode_data_item_I048_020(item_type: DataItemType, data: bytes) -> DataItem:
    """
    Llegeix l'I048/020: explica quin tipus de detecció és (radar primari, secundari, Mode S...), si és simulada, de test, si ve d'un transponedor fix... Pot tenir extensions i les va llegint mentre el bit FX ho indiqui.

    Inputs:
        - item_type: el tipus d'item (I048/020).
        - data: els bytes de l'item.

    Outputs:
        - Un DataItem amb tots els indicadors (TYP, SIM, RDP, SPI, RAB...).
    """
    idx = 0
    octet = data[idx]
    idx += 1

    subfields = [
        DataItemSubfield(pos=0, name="TYP", content=(octet >> 5) & 0b111),
        DataItemSubfield(pos=1, name="SIM", content=(octet >> 4) & 0b1),
        DataItemSubfield(pos=2, name="RDP", content=(octet >> 3) & 0b1),
        DataItemSubfield(pos=3, name="SPI", content=(octet >> 2) & 0b1),
        DataItemSubfield(pos=4, name="RAB", content=(octet >> 1) & 0b1)
    ]

    fx = octet & 0b1
    pos = len(subfields)

    extent_index = 1
    while fx == 1:
        octet = data[idx]
        idx += 1

        if extent_index == 1:
            extent_subfields = (
                ("TST", (octet >> 7) & 0b1),
                ("ERR", (octet >> 6) & 0b1),
                ("XPP", (octet >> 5) & 0b1),
                ("ME", (octet >> 4) & 0b1),
                ("MI", (octet >> 3) & 0b1),
                ("FOE/FRI", (octet >> 1) & 0b11)
            )

        elif extent_index == 2:
            extent_subfields = (
                ("ADSB", (octet >> 6) & 0b11),
                ("SCN", (octet >> 4) & 0b11),
                ("PAI", (octet >> 2) & 0b11),
                ("SPARE", (octet >> 1) & 0b1)
            )

        else:
            # Si hi ha més extensions que no coneixem, les guardem tal qual (el byte sense traduir)
            extent_subfields = (("RAW_OCTET", octet),)

        subfields.extend(DataItemSubfield(pos=pos + index, name=name, content=value) for index, (name, value) in enumerate(extent_subfields))
        pos += len(extent_subfields)
        fx = octet & 0b1
        extent_index += 1

    return DataItem(item_type, subfields)

def decode_data_item_I048_040(item_type: DataItemType, data: bytes) -> DataItem:
    """
    Llegeix l'I048/040: la posició de l'avió vista des del radar, és a dir, a quina distància (RHO, en milles nàutiques) i en quina direcció (THETA, en graus) es troba.

    Inputs:
        - item_type: el tipus d'item (I048/040).
        - data: els 4 bytes de l'item.

    Outputs:
        - Un DataItem amb RHO i THETA.
    """

    rho_raw = int.from_bytes(data[0:2], byteorder="big")
    theta_raw = int.from_bytes(data[2:4], byteorder="big")

    rho_nm = rho_raw / 256
    theta_deg = theta_raw * 360 / 65536

    return DataItem(item_type, [DataItemSubfield(pos=0, name="RHO", content=rho_nm), DataItemSubfield(pos=1, name="THETA", content=theta_deg)])
    
def decode_data_item_I048_070(item_type: DataItemType, data: bytes) -> DataItem:
    """
    Llegeix l'I048/070: el codi Mode 3/A (squawk) i uns indicadors que diuen si és vàlid (V), si està 'garbled' (G) o si no s'ha pogut extreure (L).

    Inputs:
        - item_type: el tipus d'item (I048/070).
        - data: els 2 bytes de l'item.

    Outputs:
        - Un DataItem amb V, G, L i el codi Mode 3/A en octal.
    """
    # Codi Mode 3/A (squawk) en octal
    value = int.from_bytes(data[0:2], "big")
    # Bit 16: V (0 = vàlid, 1 = no vàlid)
    v = (value >> 15) & 1
    # Bit 15: G (0 = normal, 1 = 'garbled', és a dir, la resposta arriba barrejada)
    g = (value >> 14) & 1
    # Bit 14: L (0 = codi tret de la resposta, 1 = no s'ha pogut treure en aquesta volta)
    l = (value >> 13) & 1
    # Bits 12 a 1: el codi Mode 3/A (12 bits)
    mode3a_code = value & 0xFFF
    # El passem a text en octal de 4 xifres (per exemple '7000')
    mode3a_octal = format(mode3a_code, '04o')

    return DataItem(item_type, [
        DataItemSubfield(pos=0, name="V", content=v),
        DataItemSubfield(pos=1, name="G", content=g),
        DataItemSubfield(pos=2, name="L", content=l),
        DataItemSubfield(pos=3, name="MODE 3A", content=mode3a_octal)
    ])

def decode_data_item_I048_090(item_type: DataItemType, data: bytes) -> DataItem:
    """
    Llegeix l'I048/090: el nivell de vol (Mode C) que dona el radar, amb els indicadors de validesa (V) i garbled (G). Pot ser negatiu.

    Inputs:
        - item_type: el tipus d'item (I048/090).
        - data: els 2 bytes de l'item.

    Outputs:
        - Un DataItem amb V, G i el nivell de vol.
    """
    # Nivell de vol: ajuntem els 2 bytes en un sol número de 16 bits
    value = int.from_bytes(data[0:2], "big")
    # Bit 16: V (0 = vàlid, 1 = no vàlid)
    v = (value >> 15) & 1
    # Bit 15: G (0 = normal, 1 = 'garbled', és a dir, la resposta arriba barrejada)
    g = (value >> 14) & 1
    # Bits 14 a 1: el nivell de vol (pot ser negatiu)
    fl = value & 0x3FFF
    # Si el bit 14 és 1, el número és negatiu
    if fl >= 0x2000:
        fl = fl - 0x4000
    # Cada unitat val 1/4 de FL, així que dividim per 4
    flight_level = fl / 4
    return DataItem(item_type, [DataItemSubfield(pos=0, name="V", content=v),DataItemSubfield(pos=1, name="G", content=g),DataItemSubfield(pos=2, name="FLIGHT LEVEL", content=flight_level)])

def twos_complement(value: int, bits: int) -> int:
    """
    Converteix un número llegit en binari a número amb signe (complement a 2). Serveix per als valors que poden ser negatius.

    Inputs:
        - value: el número llegit tal qual.
        - bits: quants bits ocupa el número.

    Outputs:
        - El número amb el signe correcte (positiu o negatiu).
    """
    # Si el bit de més a l'esquerra és 1, el número és negatiu i li restem 2^bits
    if value >= 1 << (bits - 1):
        value -= 1 << bits
    return value

def decode_data_item_I048_130(item_type: DataItemType, data: bytes) -> DataItem:
    """
    Llegeix l'I048/130: informació extra sobre la qualitat de la detecció del radar (nombre de respostes, potència del senyal, diferències entre radar primari i secundari...). Només hi ha els subcamps que estan marcats.

    Inputs:
        - item_type: el tipus d'item (I048/130).
        - data: els bytes de l'item.

    Outputs:
        - Un DataItem amb els subcamps presents (SRL, SRR, SAM, PRL, PAM, RPD, APD).
    """
    idx = 0
    primary = data[idx]
    idx += 1

    # El byte de presència es pot allargar (FX), però a les extensions no hi ha res definit: les saltem
    octet = primary
    while octet & 0b1:
        octet = data[idx]
        idx += 1

    # pos = número del subcamp, així cada subcamp va sempre a la mateixa columna del CSV.
    subfields = []

    # Subcamp 1: amplada angular de la detecció SSR (en graus)
    if (primary >> 7) & 0b1:
        subfields.append((1, "SRL (deg)", data[idx] * 360 / 2**13))
        idx += 1
    # Subcamp 2: quantes respostes SSR s'han rebut
    if (primary >> 6) & 0b1:
        subfields.append((2, "SRR", data[idx]))
        idx += 1
    # Subcamp 3: potència de la resposta SSR (dBm, pot ser negativa)
    if (primary >> 5) & 0b1:
        subfields.append((3, "SAM (dBm)", twos_complement(data[idx], 8)))
        idx += 1
    # Subcamp 4: amplada angular de la detecció del radar primari (en graus)
    if (primary >> 4) & 0b1:
        subfields.append((4, "PRL (deg)", data[idx] * 360 / 2**13))
        idx += 1
    # Subcamp 5: potència de la detecció del radar primari (dBm, pot ser negativa)
    if (primary >> 3) & 0b1:
        subfields.append((5, "PAM (dBm)", twos_complement(data[idx], 8)))
        idx += 1
    # Subcamp 6: diferència de distància entre el radar primari i el secundari (NM)
    if (primary >> 2) & 0b1:
        subfields.append((6, "RPD (NM)", twos_complement(data[idx], 8) / 256))
        idx += 1
    # Subcamp 7: diferència d'angle entre el radar primari i el secundari (graus)
    if (primary >> 1) & 0b1:
        subfields.append((7, "APD (deg)", twos_complement(data[idx], 8) * 360 / 2**14))
        idx += 1

    return DataItem(item_type, [DataItemSubfield(pos=pos, name=name, content=value) for pos, name, value in subfields])

def decode_data_item_I048_220(item_type: DataItemType, data: bytes) -> DataItem:
    """
    Llegeix l'I048/220: l'adreça ICAO de l'avió (codi únic de 24 bits).

    Inputs:
        - item_type: el tipus d'item (I048/220).
        - data: els 3 bytes de l'item.

    Outputs:
        - Un DataItem amb l'adreça en hexadecimal.
    """
    # Adreça ICAO de 24 bits, en hexadecimal com a l'I021/080.
    aircraft_address = int.from_bytes(data[0:3],byteorder="big")

    return DataItem(item_type,[DataItemSubfield(pos=0, name="AIRCRAFT ADDRESS", content=f"{aircraft_address:06X}")])


def decode_data_item_I048_240(item_type: DataItemType, data: bytes) -> DataItem:
    """
    Llegeix l'I048/240: l'indicatiu de l'avió (callsign) de fins a 8 caràcters.

    Inputs:
        - item_type: el tipus d'item (I048/240).
        - data: els 6 bytes de l'item.

    Outputs:
        - Un DataItem amb l'indicatiu com a text.
    """
    value = int.from_bytes(data[0:6], "big")
    characters = "".join(IA5_6BIT_CHARACTERS[(value >> shift) & 0b111111] for shift in range(42, -1, -6))
    aircraft_id = characters.rstrip(" ")

    return DataItem(item_type,[DataItemSubfield(pos=0, name="AIRCRAFT IDENTIFICATION", content=aircraft_id)])

def decode_bds_40(bds_data: int) -> list[DataItemSubfield]:
    """
    Llegeix el registre BDS 4,0 del Mode S: l'altitud que el pilot ha seleccionat (MCP/FCU i FMS), la pressió barimètrica (QNH) i els modes del pilot automàtic. Si un valor no està disponible, es posa None.

    Inputs:
        - bds_data: els 56 bits del registre com a número enter.

    Outputs:
        - Una llista de subcamps amb els valors del BDS 4,0.
    """
    subfields = []

    # Els bits es compten de l'1 al 56 començant per l'esquerra (el bit n està a la posició 56 - n).
    mcp_fcu_alt_status = (bds_data >> 55) & 0x1  # Bit 1
    mcp_fcu_alt_raw = (bds_data >> 43) & 0x0FFF  # Bits 2-13
    fms_alt_status = (bds_data >> 42) & 0x1  # Bit 14
    fms_alt_raw = (bds_data >> 30) & 0x0FFF  # Bits 15-26
    baro_pressure_status = (bds_data >> 29) & 0x1  # Bit 27
    baro_pressure_raw = (bds_data >> 17) & 0x0FFF  # Bits 28-39

    mode_status = (bds_data >> 8) & 0x1  # Bit 48
    vnav_mode = (bds_data >> 7) & 0x1  # Bit 49
    alt_hold_mode = (bds_data >> 6) & 0x1  # Bit 50
    approach_mode = (bds_data >> 5) & 0x1  # Bit 51

    target_alt_source_status = (bds_data >> 2) & 0x1  # Bit 54
    target_alt_source = bds_data & 0x3  # Bits 55-56

    # Si el bit d'estat és 0, el valor no és vàlid i hi posem None (igual que al BDS 5,0 i 6,0).
    mcp_fcu_alt_ft = bds_value(mcp_fcu_alt_status, mcp_fcu_alt_raw * 16)
    fms_alt_ft = bds_value(fms_alt_status, fms_alt_raw * 16)
    baro_pressure_mb = bds_value(baro_pressure_status, 800 + baro_pressure_raw * 0.1)

    target_alt_source_map = {0: "N/D", 1: "AIRCRAFT ALTITUDE", 2: "FCU/MCP SELECTED", 3: "FMS SELECTED"}

    # Cada estat va just abans del seu valor, així al CSV queden en columnes seguides.
    return bds_subfields((
        ("MCP/FCU ALT STATUS", mcp_fcu_alt_status),
        ("MCP/FCU SELECTED ALTITUDE (ft)", mcp_fcu_alt_ft),
        ("FMS ALT STATUS", fms_alt_status),
        ("FMS SELECTED ALTITUDE (ft)", fms_alt_ft),
        ("BAROMETRIC PRESSURE STATUS", baro_pressure_status),
        ("BAROMETRIC PRESSURE (mb)", baro_pressure_mb),
        ("MODE INFO STATUS", mode_status),
        ("VNAV MODE", vnav_mode),
        ("ALT HOLD MODE", alt_hold_mode),
        ("APPROACH MODE", approach_mode),
        ("TARGET ALT SOURCE STATUS", target_alt_source_status),
        ("TARGET ALT SOURCE", target_alt_source_map[target_alt_source]),
    ))


def bds_subfields(values: tuple[tuple[str, Any], ...]) -> list[DataItemSubfield]:
    """
    Converteix una llista de parelles (nom, valor) en subcamps, numerant-los en ordre perquè sempre vagin a la mateixa columna del CSV.

    Inputs:
        - values: les parelles (nom, valor).

    Outputs:
        - Una llista de DataItemSubfield.
    """
    # pos = ordre dins del registre. L'I048/250 hi suma un número segons el BDS perquè
    # cada dada vagi sempre a la mateixa columna del CSV.
    return [
        DataItemSubfield(pos=index, name=name, content=value)
        for index, (name, value) in enumerate(values)
    ]

def bds_field(bds_data: int, first_bit: int, last_bit: int) -> int:
    """
    Treu un tros de bits d'un registre BDS. Els bits es compten de l'1 al 56 començant per l'esquerra, igual que al document de l'ICAO.

    Inputs:
        - bds_data: els 56 bits del registre.
        - first_bit: el primer bit del tros.
        - last_bit: l'últim bit del tros.

    Outputs:
        - El número que formen aquests bits.
    """
    # Els 56 bits del registre es compten de l'1 al 56 des de l'esquerra (com al document ICAO 9871).
    return (bds_data >> (56 - last_bit)) & ((1 << (last_bit - first_bit + 1)) - 1)


def bds_signed_field(bds_data: int, sign_bit: int, last_bit: int) -> int:
    """
    Com bds_field, però per a valors que poden ser negatius (el primer bit és el signe).

    Inputs:
        - bds_data: els 56 bits del registre.
        - sign_bit: el bit del signe.
        - last_bit: l'últim bit del valor.

    Outputs:
        - El número amb signe.
    """
    # Primer bit = signe i la resta = valor; ho llegim tot junt com a número amb signe
    # (Doc 9871 §A.2.2.2).
    return twos_complement(
        bds_field(bds_data, sign_bit, last_bit), last_bit - sign_bit + 1
    )


def bds_value(status: int, value: float) -> float | None:
    """
    Retorna el valor només si el bit d'estat diu que és vàlid; si no, retorna None.

    Inputs:
        - status: el bit d'estat (1 = disponible, 0 = no disponible).
        - value: el valor ja calculat.

    Outputs:
        - El valor, o None si no està disponible.
    """
    # Si l'estat és 0, vol dir que la dada no està disponible.
    return value if status else None


def decode_bds_50(bds_data: int) -> list[DataItemSubfield]:
    """
    Llegeix el registre BDS 5,0 del Mode S: informació del rumb i del gir de l'avió (angle d'alabeig, rumb, velocitat respecte a terra, velocitat de gir i velocitat aerodinàmica).

    Inputs:
        - bds_data: els 56 bits del registre com a número enter.

    Outputs:
        - Una llista de subcamps amb els valors del BDS 5,0.
    """
    # BDS 5,0 - informació de rumb i gir (Doc 9871, taula A-2-80).
    roll_angle_status = bds_field(bds_data, 1, 1)
    roll_angle_raw = bds_signed_field(bds_data, 2, 11)

    track_angle_status = bds_field(bds_data, 12, 12)
    track_angle_raw = bds_signed_field(bds_data, 13, 23)

    ground_speed_status = bds_field(bds_data, 24, 24)
    ground_speed_raw = bds_field(bds_data, 25, 34)

    track_rate_status = bds_field(bds_data, 35, 35)
    track_rate_raw = bds_signed_field(bds_data, 36, 45)

    true_airspeed_status = bds_field(bds_data, 46, 46)
    true_airspeed_raw = bds_field(bds_data, 47, 56)

    roll_angle_deg = bds_value(roll_angle_status, roll_angle_raw * (45 / 256))
    # Pot ser negatiu: va de -180 a +180 graus (per exemple 315 graus es veu com -45).
    track_angle_deg = bds_value(track_angle_status, track_angle_raw * (90 / 512))
    ground_speed_kt = bds_value(ground_speed_status, ground_speed_raw * 2)
    track_rate_degs = bds_value(track_rate_status, track_rate_raw * (8 / 256))
    true_airspeed_kt = bds_value(true_airspeed_status, true_airspeed_raw * 2)

    return bds_subfields((
        ("ROLL ANGLE STATUS", roll_angle_status),
        ("ROLL ANGLE (deg)", roll_angle_deg),
        ("TRACK ANGLE STATUS", track_angle_status),
        ("TRUE TRACK ANGLE (deg)", track_angle_deg),
        ("GROUND SPEED STATUS", ground_speed_status),
        ("GROUND SPEED (kt)", ground_speed_kt),
        ("TRACK RATE STATUS", track_rate_status),
        ("TRACK ANGLE RATE (deg/s)", track_rate_degs),
        ("TRUE AIRSPEED STATUS", true_airspeed_status),
        ("TRUE AIRSPEED (kt)", true_airspeed_kt),
    ))

def decode_bds_60(bds_data: int) -> list[DataItemSubfield]:
    """
    Llegeix el registre BDS 6,0 del Mode S: el rumb magnètic, la velocitat indicada (IAS), el número de Mach i la velocitat vertical (baromètrica i inercial).

    Inputs:
        - bds_data: els 56 bits del registre com a número enter.

    Outputs:
        - Una llista de subcamps amb els valors del BDS 6,0.
    """
    # BDS 6,0 - informació de rumb i velocitat (Doc 9871, taula A-2-96).
    heading_status = bds_field(bds_data, 1, 1)
    heading_raw = bds_signed_field(bds_data, 2, 12)

    ias_status = bds_field(bds_data, 13, 13)
    ias_raw = bds_field(bds_data, 14, 23)

    mach_status = bds_field(bds_data, 24, 24)
    mach_raw = bds_field(bds_data, 25, 34)

    baro_alt_rate_status = bds_field(bds_data, 35, 35)
    baro_alt_rate_raw = bds_signed_field(bds_data, 36, 45)

    inertial_vert_vel_status = bds_field(bds_data, 46, 46)
    inertial_vert_vel_raw = bds_signed_field(bds_data, 47, 56)

    # Pot ser negatiu: va de -180 a +180 graus (per exemple 315 graus es veu com -45).
    heading_deg = bds_value(heading_status, heading_raw * (90 / 512))
    ias_kt = bds_value(ias_status, ias_raw)
    mach_val = bds_value(mach_status, mach_raw * (2.048 / 512))
    baro_alt_rate_ftmin = bds_value(baro_alt_rate_status, baro_alt_rate_raw * 32)
    inertial_vert_vel_ftmin = bds_value(
        inertial_vert_vel_status, inertial_vert_vel_raw * 32
    )

    return bds_subfields((
        ("HEADING STATUS", heading_status),
        ("MAGNETIC HEADING (deg)", heading_deg),
        ("IAS STATUS", ias_status),
        ("INDICATED AIRSPEED (kt)", ias_kt),
        ("MACH STATUS", mach_status),
        ("MACH", mach_val),
        ("BAROMETRIC ALTITUDE RATE STATUS", baro_alt_rate_status),
        ("BAROMETRIC ALTITUDE RATE (ft/min)", baro_alt_rate_ftmin),
        ("INERTIAL VERTICAL VELOCITY STATUS", inertial_vert_vel_status),
        ("INERTIAL VERTICAL VELOCITY (ft/min)", inertial_vert_vel_ftmin),
    ))

def decode_data_item_I048_250(item_type: DataItemType, data: bytes) -> DataItem:
    """
    Llegeix l'I048/250: les dades Mode S que l'avió envia en registres BDS. Mira quants registres hi ha i descodifica els que interessen (4,0, 5,0 i 6,0); la resta els salta.

    Inputs:
        - item_type: el tipus d'item (I048/250).
        - data: els bytes de l'item.

    Outputs:
        - Un DataItem amb REP (nombre de registres) i els valors dels BDS descodificats.
    """
    if not data:
        return DataItem(item_type, [DataItemSubfield(pos=0, name="REP", content=0)])

    rep = data[0]
    subfields = [DataItemSubfield(pos=0, name="REP", content=rep)]

    offset = 1

    for i in range(rep):
        bds_data_raw = data[offset:offset + 7]
        bds_code = data[offset + 7]

        bds1 = (bds_code >> 4) & 0x0F
        bds2 = bds_code & 0x0F

        if bds1 in (4, 5, 6) and bds2 == 0:
            bds_data = int.from_bytes(bds_data_raw, byteorder="big")

            if bds1 == 4:
                bds_subfields = decode_bds_40(bds_data)
            elif bds1 == 5:
                bds_subfields = decode_bds_50(bds_data)
            else:  # si no és 4 ni 5, és el BDS 6,0
                bds_subfields = decode_bds_60(bds_data)

            # Cada BDS té les seves columnes: el 4,0 a partir de la 400, el 5,0 de la 500 i el 6,0 de la 600.
            for subfield in bds_subfields:
                # ESTRATÈGIA: sumant 400/500/600 segons el BDS, cada dada té sempre la mateixa posició i per tant
                # la mateixa columna al CSV, vingui en l'ordre que vingui.
                subfield.pos += bds1 * 100
                subfields.append(subfield)

        offset += 8

    return DataItem(item_type, subfields)

def decode_data_item_I048_161(item_type: DataItemType, data: bytes) -> DataItem:
    """
    Llegeix l'I048/161: el número de pista (track number) que el radar assigna a cada avió per seguir-lo.

    Inputs:
        - item_type: el tipus d'item (I048/161).
        - data: els 2 bytes de l'item.

    Outputs:
        - Un DataItem amb el número de pista.
    """
    value = int.from_bytes(data[0:2],byteorder="big")

    track_number = value & 0x0FFF

    return DataItem(item_type,[DataItemSubfield(pos=0, name="TRACK NUMBER", content=track_number)])

def decode_data_item_I048_200(item_type: DataItemType, data: bytes) -> DataItem:
    """
    Llegeix l'I048/200: la velocitat respecte a terra (en nusos) i el rumb (en graus) que ha calculat el radar.

    Inputs:
        - item_type: el tipus d'item (I048/200).
        - data: els 4 bytes de l'item.

    Outputs:
        - Un DataItem amb la velocitat i el rumb calculats.
    """
    groundspeed_raw = int.from_bytes(data[0:2], byteorder="big")
    heading_raw = int.from_bytes(data[2:4], byteorder="big")

    groundspeed_kt = groundspeed_raw / 16384.0 * 3600


    heading_deg = heading_raw * 360.0 / 65536.0

    return DataItem(item_type, [DataItemSubfield(pos=0, name="CALCULATED GROUNDSPEED (kt)", content=groundspeed_kt),DataItemSubfield(pos=1, name="CALCULATED HEADING (deg)", content=heading_deg)])

def decode_data_item_I048_170(item_type: DataItemType, data: bytes) -> DataItem:
    """
    Llegeix l'I048/170: l'estat de la pista de l'avió (si està confirmada, quin radar la segueix, si està pujant o baixant, si és l'última detecció...). Pot tenir extensions.

    Inputs:
        - item_type: el tipus d'item (I048/170).
        - data: els bytes de l'item.

    Outputs:
        - Un DataItem amb els indicadors (CNF, RAD, DOU, MAH, CDM, TRE, GHO...).
    """
    idx = 0
    octet = data[idx]
    idx += 1

    subfields = [
        DataItemSubfield(pos=0, name="CNF", content=(octet >> 7) & 0b1),
        DataItemSubfield(pos=1, name="RAD", content=(octet >> 5) & 0b11),
        DataItemSubfield(pos=2, name="DOU", content=(octet >> 4) & 0b1),
        DataItemSubfield(pos=3, name="MAH", content=(octet >> 3) & 0b1),
        DataItemSubfield(pos=4, name="CDM", content=(octet >> 1) & 0b11)
    ]

    fx = octet & 0b1
    pos = len(subfields)

    extent_index = 1
    while fx == 1:
        octet = data[idx]
        idx += 1

        if extent_index == 1:
            # els bits 4 a 2 no s'utilitzen
            extent_subfields = (
                ("TRE", (octet >> 7) & 0b1),
                ("GHO", (octet >> 6) & 0b1),
                ("SUP", (octet >> 5) & 0b1),
                ("TCC", (octet >> 4) & 0b1),
            )
        else:
            # Si hi ha més extensions que no coneixem, les guardem tal qual (el byte sense traduir)
            extent_subfields = (("RAW OCTET", octet),)

        subfields.extend(
            DataItemSubfield(pos=pos + index, name=name, content=value)
            for index, (name, value) in enumerate(extent_subfields)
        )

        pos += len(extent_subfields)
        fx = octet & 0b1
        extent_index += 1

    return DataItem(item_type, subfields)

def decode_data_item_I048_230(item_type: DataItemType, data: bytes) -> DataItem:
    """
    Llegeix l'I048/230: les capacitats de comunicació del transponedor de l'avió i el seu estat de vol (si té alerta, si és a terra o en vol...).

    Inputs:
        - item_type: el tipus d'item (I048/230).
        - data: els 2 bytes de l'item.

    Outputs:
        - Un DataItem amb COM, STAT, SI, MSSC, ARC, AIC, B1A i B1B.
    """
    value = int.from_bytes(data[0:2], byteorder="big")

    com = (value >> 13) & 0b111
    stat = (value >> 10) & 0b111
    si = (value >> 9) & 0b1
    mssc = (value >> 7) & 0b1
    arc = (value >> 6) & 0b1
    aic = (value >> 5) & 0b1
    b1a = (value >> 4) & 0b1
    b1b = value & 0b1111

    values = (("COM", com), ("STAT", stat), ("SI", si), ("MSSC", mssc), ("ARC", arc), ("AIC", aic), ("B1A", b1a), ("B1B", b1b))

    return DataItem(item_type, [DataItemSubfield(pos=pos, name=name, content=value) for pos, (name, value) in enumerate(values)])

def get_item_values(record: DataRecord, item_type: str) -> dict[str, Any] | None:
    """
    Busca un Data Item concret dins d'un registre i en retorna els valors en un diccionari fàcil de consultar.

    Inputs:
        - record: el registre on buscar.
        - item_type: el codi de l'item com a text (per exemple 'I048/090').

    Outputs:
        - Un diccionari {nom del subcamp: valor}, o None si l'item no hi és.
    """
    for field in record.fields:
        if field.item.item_type.value == item_type:
            return {subfield.name: subfield.content for subfield in field.item.content}
    return None


def is_inside_region(latitude: float, longitude: float) -> bool:
    """
    Comprova si una posició cau dins la zona d'interès (un rectangle al voltant de Barcelona).

    Inputs:
        - latitude: latitud en graus.
        - longitude: longitud en graus.

    Outputs:
        - True si és dins la zona, False si és fora.
    """
    return 40.9 < latitude < 41.7 and 1.5 < longitude < 2.6


def is_cat048_aircraft_report(report_type: object) -> bool:
    """
    Comprova si el tipus de detecció (TYP de l'I048/020) correspon a un avió de veritat (valors de l'1 al 7).

    Inputs:
        - report_type: el valor de TYP.

    Outputs:
        - True si és una detecció d'avió, False en cas contrari.
    """
    return isinstance(report_type, int) and 1 <= report_type <= 7


# Codi que fa servir el transponedor fix de terra del radar
CAT048_FIXED_TRANSPONDER_MODE_3A = "7777"


def is_cat048_fixed_transponder_report(report_origin: object, mode_3a: object = None) -> bool:
    """
    Comprova si la detecció ve d'un transponedor fix de terra (el que fa servir el radar per comprovar que funciona bé). Es detecta pel bit RAB = 1 o pel codi Mode 3/A 7777.

    Inputs:
        - report_origin: el valor de RAB.
        - mode_3a: el codi Mode 3/A (opcional).

    Outputs:
        - True si és un transponedor fix, False en cas contrari.
    """
    # El transponedor fix de terra pot venir marcat amb RAB = 1 a l'I048/020, però a les
    # dades del radar de Barcelona ve amb RAB = 0 i el codi Mode 3/A 7777 (I048/070).
    # Per això n'hi ha prou amb qualsevol de les dues coses per reconèixer-lo.
    return report_origin == 1 or mode_3a == CAT048_FIXED_TRANSPONDER_MODE_3A


def is_cat048_mode_s_report(report_type: object) -> bool:
    """
    Comprova si el tipus de detecció (TYP) és de Mode S (valors del 4 al 7).

    Inputs:
        - report_type: el valor de TYP.

    Outputs:
        - True si és Mode S, False en cas contrari.
    """
    return isinstance(report_type, int) and 4 <= report_type <= 7


# Posició i alçada del radar de Barcelona
RADAR_BCN_LATITUDE = 41 + 18 / 60 + 2.5284 / 3600
RADAR_BCN_LONGITUDE = 2 + 6 / 60 + 7.4095 / 3600
RADAR_BCN_ALTITUDE_METERS = 2.007 + 25.25
EARTH_RADIUS_METERS = 6_371_000  # radi de la Terra que fem servir a les transparències de classe

# Mides de la Terra segons el model WGS-84 (les mateixes que fa servir GeoUtils.cs d'EUROCONTROL).
WGS84_A = 6378137.0
WGS84_B = 6356752.3142
WGS84_E2 = 0.00669437999013
GEO_ALMOST_ZERO = 1e-10
GEO_REQUIRED_PRECISION = 1e-8


def radar_bcn_geocentric_frame() -> tuple[float, tuple, tuple]:
    """
    Calcula una sola vegada les dades fixes del radar de Barcelona que calen per passar de coordenades del radar a coordenades de la Terra: on és el radar respecte al centre de la Terra (translació) i com està orientat (rotació).

    Inputs:
        - Cap.

    Outputs:
        - Una tupla (radi de la Terra, translació, rotació).
    """
    lat = math.radians(RADAR_BCN_LATITUDE)
    lon = math.radians(RADAR_BCN_LONGITUDE)
    h = RADAR_BCN_ALTITUDE_METERS
    sin_lat, cos_lat = math.sin(lat), math.cos(lat)
    sin_lon, cos_lon = math.sin(lon), math.cos(lon)

    earth_radius = EARTH_RADIUS_METERS
    nu = WGS84_A / math.sqrt(1 - WGS84_E2 * sin_lat**2)

    translation = (
        (nu + h) * cos_lat * cos_lon,
        (nu + h) * cos_lat * sin_lon,
        (nu * (1 - WGS84_E2) + h) * sin_lat,
    )

    rotation = (
        (-sin_lon, cos_lon, 0.0),
        (-sin_lat * cos_lon, -sin_lat * sin_lon, cos_lat),
        (cos_lat * cos_lon, cos_lat * sin_lon, sin_lat),
    )

    return earth_radius, translation, rotation


# Ho calculem una sola vegada en arrencar, perquè el radar no es mou
# ESTRATÈGIA: senos, cosinus i matrius del radar es calculen una sola vegada en lloc de fer-ho per
# a cada detecció (que en són milions).
RADAR_BCN_EARTH_RADIUS, RADAR_BCN_TRANSLATION, RADAR_BCN_ROTATION = (radar_bcn_geocentric_frame())


def geocentric_to_geodesic(x: float, y: float, z: float) -> tuple[float, float, float]:
    """
    Converteix un punt en coordenades X, Y, Z (respecte al centre de la Terra) a latitud, longitud i alçada. Ho fa per aproximacions successives fins que el resultat és prou precís.

    Inputs:
        - x, y, z: les coordenades geocèntriques en metres.

    Outputs:
        - Una tupla (latitud en radians, longitud en radians, alçada en metres).
    """
    if abs(x) < GEO_ALMOST_ZERO and abs(y) < GEO_ALMOST_ZERO:
        if abs(z) < GEO_ALMOST_ZERO:
            latitude = math.pi / 2.0
        else:
            latitude = (math.pi / 2.0) * ((z / abs(z)) + 0.5)
        return latitude, 0.0, abs(z) - WGS84_B

    d_xy = math.sqrt(x * x + y * y)
    latitude = math.atan((z / d_xy) / (1 - (WGS84_A * WGS84_E2) / math.sqrt(d_xy * d_xy + z * z)))

    nu = WGS84_A / math.sqrt(1 - WGS84_E2 * math.sin(latitude) ** 2)
    height = d_xy / math.cos(latitude) - nu

    latitude_over = -0.1 if latitude >= 0 else 0.1
    loop_count = 0
    while (abs(latitude - latitude_over) > GEO_REQUIRED_PRECISION and loop_count < 50):

        loop_count += 1
        latitude_over = latitude
        latitude = math.atan((z * (1 + height / nu)) / (d_xy * ((1 - WGS84_E2) + height / nu)))
        nu = WGS84_A / math.sqrt(1 - WGS84_E2 * math.sin(latitude) ** 2)
        height = d_xy / math.cos(latitude) - nu

    return latitude, math.atan2(y, x), height


def cat048_polar_to_wgs84_with_height(rho_nm: float, theta_degrees: float, altitude_ft: float | None = None ) -> tuple[float, float, float] | None:
    """
    Passa la posició que dona el radar (distància i angle) a latitud, longitud i alçada reals. Primer calcula l'angle d'elevació amb l'altitud de l'avió, després ho passa a coordenades X/Y/Z i finalment a coordenades geogràfiques.

    Inputs:
        - rho_nm: distància al radar en milles nàutiques.
        - theta_degrees: angle (azimut) en graus.
        - altitude_ft: altitud de l'avió en peus (si no se sap, es fa servir l'alçada del radar).

    Outputs:
        - Una tupla (latitud, longitud, alçada en metres), o None si les dades no són vàlides.
    """
    if (not math.isfinite(rho_nm) or rho_nm < 0 or not math.isfinite(theta_degrees) or (altitude_ft is not None and not math.isfinite(altitude_ft))):
        return None

    rho = rho_nm * 1852.0
    target_height = (RADAR_BCN_ALTITUDE_METERS if altitude_ft is None else altitude_ft * 0.3048)

    radar_height = RADAR_BCN_ALTITUDE_METERS
    earth_radius = RADAR_BCN_EARTH_RADIUS

    # Pas 1: calculem l'angle d'elevació (cap amunt) amb què el radar veu l'avió
    if rho < GEO_ALMOST_ZERO:
        elevation = 0.0
    else:
        sine = (
            2 * earth_radius * (target_height - radar_height)
            + target_height * target_height
            - radar_height * radar_height
            - rho * rho
        ) / (2 * rho * (earth_radius + radar_height))

        elevation = math.asin(sine) if -1.0 < sine < 1.0 else math.pi / 2.0

    # Pas 2: passem distància + angles a coordenades X, Y, Z centrades al radar
    azimuth = math.radians(theta_degrees)
    local = (
        rho * math.cos(elevation) * math.sin(azimuth),
        rho * math.cos(elevation) * math.cos(azimuth),
        rho * math.sin(elevation))

    # Pas 3: passem aquestes coordenades a X, Y, Z centrades a la Terra (girar + desplaçar)
    rotation = RADAR_BCN_ROTATION
    translation = RADAR_BCN_TRANSLATION
    x, y, z = (
        rotation[0][i] * local[0]
        + rotation[1][i] * local[1]
        + rotation[2][i] * local[2]
        + translation[i]
        for i in range(3)
    )

    latitude, longitude, height = geocentric_to_geodesic(x, y, z)
    return math.degrees(latitude), math.degrees(longitude), height


def cat048_polar_to_wgs84(rho_nm: float, theta_degrees: float, altitude_ft: float | None = None ) -> tuple[float, float] | None:
    """
    Igual que cat048_polar_to_wgs84_with_height però només retorna la latitud i la longitud.

    Inputs:
        - rho_nm: distància al radar en milles nàutiques.
        - theta_degrees: angle (azimut) en graus.
        - altitude_ft: altitud de l'avió en peus (opcional).

    Outputs:
        - Una tupla (latitud, longitud) en graus, o None si les dades no són vàlides.
    """
    result = cat048_polar_to_wgs84_with_height(rho_nm, theta_degrees, altitude_ft)
    if result is None:
        return None
    return result[0], result[1]


def cat048_position(items: dict[DataItemType, DataItem]) -> tuple[float, float] | None:
    """
    Calcula la latitud i longitud d'un registre CAT048 fent servir la posició del radar (I048/040) i, si és vàlida, l'altitud (I048/090).

    Inputs:
        - items: diccionari amb els Data Items del registre.

    Outputs:
        - Una tupla (latitud, longitud), o None si no hi ha posició.
    """
    position = items.get(DataItemType.I048_040)
    if position is None:
        return None
    values = {field.name: field.content for field in position.content}
    rho = values.get("RHO")
    theta = values.get("THETA")
    if not isinstance(rho, (int, float)) or not isinstance(theta, (int, float)):
        return None

    altitude_ft = None
    altitude = items.get(DataItemType.I048_090)
    if altitude is not None:
        altitude_values = {field.name: field.content for field in altitude.content}

        flight_level = altitude_values.get("FLIGHT LEVEL")
        if (altitude_values.get("V") == 0 and altitude_values.get("G") == 0 and isinstance(flight_level, (int, float))):
            altitude_ft = flight_level * 100

    return cat048_polar_to_wgs84(rho, theta, altitude_ft)


# Items que necessitem per saber qui és l'avió i on és (CAT021)
# ESTRATÈGIA: per classificar un registre només ens interessen uns quants items, així només posem
# aquests al diccionari en lloc de tots.
CAT021_REGION_IDENTITY_ITEMS = frozenset(
    {
        DataItemType.I021_080,
        DataItemType.I021_131,
        DataItemType.I021_170,
    }
)

# Items que necessitem per saber qui és l'avió i on és (CAT048)
CAT048_REGION_IDENTITY_ITEMS = frozenset(
    {
        DataItemType.I048_040,
        DataItemType.I048_090,
        DataItemType.I048_020,
        DataItemType.I048_070,
        DataItemType.I048_010,
        DataItemType.I048_161,
        DataItemType.I048_220,
        DataItemType.I048_240,
    }
)


def region_aircraft_id(category: CategoryMessage, items: dict[DataItemType, DataItem]) -> str | None:
    """
    Busca una manera d'identificar l'avió: primer prova l'adreça ICAO, després el callsign i, per a CAT048, com a última opció fa servir el radar (SAC/SIC) + el número de pista.

    Inputs:
        - category: la categoria del registre.
        - items: diccionari amb els Data Items del registre.

    Outputs:
        - Un text que identifica l'avió (per exemple 'icao:3C6586'), o None si no es pot identificar.
    """
    if category == CategoryMessage.CAT021:
        address_item = items.get(DataItemType.I021_080)
        address_name = "TARGET ADDRESS"
        callsign_item = items.get(DataItemType.I021_170)
        callsign_name = "TARGET IDENTIFICATION"
    else:
        address_item = items.get(DataItemType.I048_220)
        address_name = "AIRCRAFT ADDRESS"
        callsign_item = items.get(DataItemType.I048_240)
        callsign_name = "AIRCRAFT IDENTIFICATION"

    address = (next((field.content for field in address_item.content if field.name == address_name), None) if address_item is not None else None)
    
    if isinstance(address, str) and address:
        return f"icao:{address.upper()}"

    callsign = (next((field.content for field in callsign_item.content if field.name == callsign_name), None) if callsign_item is not None else None)

    if isinstance(callsign, str) and callsign.strip():
        return f"callsign:{callsign.strip().upper()}"
    if category == CategoryMessage.CAT048:
        track_number_item = items.get(DataItemType.I048_161)
        source_item = items.get(DataItemType.I048_010)
        track_number = (next((field.content for field in track_number_item.content if field.name == "TRACK NUMBER"), None) if track_number_item is not None else None)

        source_values = ({field.name: field.content for field in source_item.content} if source_item is not None else {})
        sac = source_values.get("SAC")
        sic = source_values.get("SIC")

        if (isinstance(track_number, int) and isinstance(sac, int) and isinstance(sic, int)):
            return f"cat048:{sac:03d}:{sic:03d}:{track_number}"
    return None


def calculate_qnh_corrected_altitude(category: CategoryMessage, record: DataRecord, qnh_hpa_override: float | None = None ) -> float | None:
    """
    Calcula l'altitud corregida amb el QNH d'un sol registre. Per sota de 6000 ft, si la pressió no és l'estàndard (1013,25 hPa), suma 30 ft per cada hPa de diferència; per sobre es deixa igual.

    Inputs:
        - category: la categoria del registre.
        - record: el registre.
        - qnh_hpa_override: un QNH per fer servir en lloc del que porta el registre (opcional).

    Outputs:
        - L'altitud corregida en peus, o None si falten dades.
    """
    if category == CategoryMessage.CAT021:
        altitude_data = get_item_values(record, "I021/145")
        pressure_data = get_item_values(record, "I021/REF")

        if altitude_data is None or pressure_data is None:
            return None

        flight_level = altitude_data.get("FLIGHT LEVEL")
        qnh_hpa = pressure_data.get("BPS")

    elif category == CategoryMessage.CAT048:
        altitude_data = get_item_values(record, "I048/090")
        pressure_data = get_item_values(record, "I048/250")

        if altitude_data is None or pressure_data is None:
            return None

        # Si el nivell de vol no és vàlid o està 'garbled', no el corregim.
        if altitude_data.get("V") != 0 or altitude_data.get("G") != 0:
            return None

        flight_level = altitude_data.get("FLIGHT LEVEL")
        qnh_hpa = pressure_data.get("BAROMETRIC PRESSURE (mb)")

    else:
        return None

    if qnh_hpa_override is not None:
        qnh_hpa = qnh_hpa_override

    if not isinstance(flight_level, (int, float)):
        return None
    if not isinstance(qnh_hpa, (int, float)):
        return None

    pressure_altitude_ft = flight_level * 100
    if pressure_altitude_ft >= 6000:
        return pressure_altitude_ft
    if is_standard_qnh(qnh_hpa):
        return pressure_altitude_ft
    return pressure_altitude_ft + (qnh_hpa - STANDARD_QNH_HPA) * 30


def is_standard_qnh(qnh_hpa: float | None) -> bool:
    """
    Comprova si un QNH és pràcticament l'estàndard (entre 1013,0 i 1013,5 hPa), cas en què no cal corregir l'altitud.

    Inputs:
        - qnh_hpa: el valor de QNH en hPa.

    Outputs:
        - True si és l'estàndard, False en cas contrari.
    """
    return (qnh_hpa is not None and math.isfinite(qnh_hpa) and STANDARD_QNH_MIN_HPA <= qnh_hpa <= STANDARD_QNH_MAX_HPA)


# Per sobre d'aquesta altitud no es corregeix amb el QNH
TRANSITION_ALTITUDE_FT = 6000

# On afegim l'altitud corregida: (item, posició, nom del subcamp nou)
CORRECTED_ALTITUDE_SUBFIELDS = {
    CategoryMessage.CAT021: (DataItemType.I021_145, 1, "CORRECTED ALTITUDE (ft)"),
    CategoryMessage.CAT048: (DataItemType.I048_090, 3, "MODE C CORRECTED (ft)"),
}


def record_qnh_hpa(category: CategoryMessage, items: dict[DataItemType, DataItem]) -> float | None:
    """
    Busca el QNH (pressió barimètrica) dins d'un registre: el BPS de l'I021/REF per a CAT021 o el del BDS 4,0 (I048/250) per a CAT048.

    Inputs:
        - category: la categoria del registre.
        - items: diccionari amb els Data Items del registre.

    Outputs:
        - El QNH en hPa, o None si no n'hi ha o no és vàlid.
    """
    if category is CategoryMessage.CAT021:
        item, name = items.get(DataItemType.I021_REF), "BPS"
    else:
        item, name = items.get(DataItemType.I048_250), "BAROMETRIC PRESSURE (mb)"
    if item is None:
        return None
    value = next((s.content for s in item.content if s.name == name), None)
    return value if isinstance(value, (int, float)) and math.isfinite(value) else None


def add_corrected_altitudes(messages: list[AsterixMessage]) -> None:
    """
    Afegeix a cada registre un nou subcamp amb l'altitud corregida pel QNH. Recorda l'últim QNH conegut de cada avió per poder corregir també els registres que no porten pressió. Per sobre de 6000 ft es deixa l'altitud sense corregir.

    Inputs:
        - messages: la llista de missatges (es modifica directament).

    Outputs:
        - Res (afegeix el subcamp dins dels missatges).
    """
    # MOTIU (diccionaris per avió): no tots els registres porten el QNH. Guardem l'últim conegut de cada
    # avió (clau = categoria + identificador) per poder corregir també els registres que no en porten.
    last_qnh: dict[tuple[CategoryMessage, str], float] = {}
    last_local_qnh: dict[tuple[CategoryMessage, str], float] = {}
    for message in messages:
        target = CORRECTED_ALTITUDE_SUBFIELDS.get(message.category)
        if target is None:
            continue
        altitude_type, pos, name = target
        for record in message.records:
            items = {field.item.item_type: field.item for field in record.fields}
            altitude_item = items.get(altitude_type)
            if altitude_item is None:
                continue
            values = {s.name: s.content for s in altitude_item.content}
            flight_level = values.get("FLIGHT LEVEL")
            corrected = None
            valid = isinstance(flight_level, (int, float)) and (message.category is not CategoryMessage.CAT048 or (values.get("V") == 0 and values.get("G") == 0))
            
            if valid:
                aircraft_id = region_aircraft_id(message.category, items)
                key = (message.category, aircraft_id) if aircraft_id else None
                qnh = record_qnh_hpa(message.category, items)
                if key is not None:
                    if qnh is not None:
                        last_qnh[key] = qnh
                    else:
                        qnh = last_qnh.get(key)

                altitude_ft = flight_level * 100
                if altitude_ft >= TRANSITION_ALTITUDE_FT:
                    if key is not None:
                        last_local_qnh.pop(key, None)
                    corrected = altitude_ft
                elif qnh is not None and not is_standard_qnh(qnh):
                    if key is not None:
                        last_local_qnh[key] = qnh
                    corrected = altitude_ft + (qnh - STANDARD_QNH_HPA) * 30
                elif qnh is not None:
                    local_qnh = last_local_qnh.get(key) if key is not None else None
                    corrected = (altitude_ft + (local_qnh - STANDARD_QNH_HPA) * 30 if local_qnh is not None else altitude_ft)
            if corrected is not None:
                corrected = round(corrected, 2)
            altitude_item.content.append(DataItemSubfield(pos=pos, name=name, content=corrected))

######################  Taula de funcions de descodificació

# Cada funció de descodificació necessita saber el seu tipus d'item. Amb partial li
# deixem posat per endavant, així després només cal cridar decoder(data).
# ESTRATÈGIA (diccionari de funcions): cada item té la seva funció de descodificació i la trobem
# amb una sola consulta. A més, es guarda dins la taula del FSPEC, així que ni tan sols cal buscar-la.
CAT021_ITEM_DECODERS = {
    DataItemType.I021_010: partial(decode_data_item_I021_010, DataItemType.I021_010),
    DataItemType.I021_040: partial(decode_data_item_I021_040, DataItemType.I021_040),
    DataItemType.I021_070: partial(decode_data_item_I021_070, DataItemType.I021_070),
    DataItemType.I021_073: partial(decode_data_item_I021_073, DataItemType.I021_073),
    DataItemType.I021_080: partial(decode_data_item_I021_080, DataItemType.I021_080),
    DataItemType.I021_131: partial(decode_data_item_I021_131, DataItemType.I021_131),
    DataItemType.I021_145: partial(decode_data_item_I021_145, DataItemType.I021_145),
    DataItemType.I021_170: partial(decode_data_item_I021_170, DataItemType.I021_170),
    DataItemType.I021_REF: partial(decode_data_item_I021_REF, DataItemType.I021_REF),
}

# El mateix per a CAT048
CAT048_ITEM_DECODERS = {
    DataItemType.I048_010: partial(decode_data_item_I048_010, DataItemType.I048_010),
    DataItemType.I048_140: partial(decode_data_item_I048_140, DataItemType.I048_140),
    DataItemType.I048_020: partial(decode_data_item_I048_020, DataItemType.I048_020),
    DataItemType.I048_040: partial(decode_data_item_I048_040, DataItemType.I048_040),
    DataItemType.I048_070: partial(decode_data_item_I048_070, DataItemType.I048_070),
    DataItemType.I048_090: partial(decode_data_item_I048_090, DataItemType.I048_090),
    DataItemType.I048_130: partial(decode_data_item_I048_130, DataItemType.I048_130),
    DataItemType.I048_220: partial(decode_data_item_I048_220, DataItemType.I048_220),
    DataItemType.I048_240: partial(decode_data_item_I048_240, DataItemType.I048_240),
    DataItemType.I048_250: partial(decode_data_item_I048_250, DataItemType.I048_250),
    DataItemType.I048_161: partial(decode_data_item_I048_161, DataItemType.I048_161),
    DataItemType.I048_200: partial(decode_data_item_I048_200, DataItemType.I048_200),
    DataItemType.I048_170: partial(decode_data_item_I048_170, DataItemType.I048_170),
    DataItemType.I048_230: partial(decode_data_item_I048_230, DataItemType.I048_230),
}

# Totes les funcions de descodificació, agrupades per categoria
ITEM_DECODERS = {
    CategoryMessage.CAT021: CAT021_ITEM_DECODERS,
    CategoryMessage.CAT048: CAT048_ITEM_DECODERS,
}


# Si executem aquest fitxer directament, arrenca el programa, però necessites tenir la carpeta /inputs amb fitxers Asterix dins de la carpeta del projecte. Si només vols importar les funcions, no s'executa res.
if __name__ == "__main__":
    run_app()