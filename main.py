from __future__ import annotations

import csv
import gc
import json
import logging
import marshal
import math
import os
import pickle
from pathlib import Path
import time

from enum import Enum, IntEnum
from functools import partial
from operator import attrgetter
from typing import Any


from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor

from project_logging import get_project_logger


logger = get_project_logger("decoding_filtering")

STANDARD_QNH_HPA = 1013.25
STANDARD_QNH_MIN_HPA = 1013.0
STANDARD_QNH_MAX_HPA = 1013.5

class AsterixMessage:
    __slots__ = ("category", "length", "records")

    def __init__(self,category: CategoryMessage,length: int,records: list[DataRecord]):
        self.category = category
        self.length = length
        self.records = records

    def __reduce__(self):
        return AsterixMessage, (self.category, self.length, self.records)


class CategoryMessage(IntEnum):
    CAT021 = 21
    CAT048 = 48


class DataRecord:
    __slots__ = ("fspec", "fields")

    def __init__(self,fspec: list[int],fields: list[DataField]):
        self.fspec = fspec
        self.fields = fields

    def __reduce__(self):
        return DataRecord, (self.fspec, self.fields)


class DataItem:
    __slots__ = ("item_type", "content")

    def __init__(self,item_type: DataItemType, content: list[DataItemSubfield]):
        self.item_type = item_type
        self.content = content

    def __reduce__(self):
        return DataItem, (self.item_type, self.content)


class DataField:
    __slots__ = ("item", "field_type")

    def __init__(self,item: DataItem, field_type: DataFieldType):
        self.item = item
        self.field_type = field_type

    def __reduce__(self):
        return DataField, (self.item, self.field_type)


class DataFieldType(Enum):
    FIXED = "fixed"
    EXTENDED = "extended"
    REPETITIVE = "repetitive"
    COMPOUND = "compound"
    LENGTH_INDICATED= "length_indicated"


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

    # NOT INTERESTING DataItem's for CAT021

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


    # CAT048 DataItem's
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

    # NOT INTERESTING DataItem's for CAT048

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


CsvColumn = tuple[CategoryMessage | None, DataItemType | None, str]
_COMMON_CSV_DATA_ITEM_PAIRS = (
    (
        (CategoryMessage.CAT021, DataItemType.I021_010),
        (CategoryMessage.CAT048, DataItemType.I048_010),
    ),
)
WGS84_CSV_COLUMNS: tuple[CsvColumn, ...] = (
    (None, None, "LATITUDE"),
    (None, None, "LONGITUDE"),
    (None, None, "HEIGHT"),
)


class DataItemSubfield:
    __slots__ = ("pos","name", "content")

    def __init__(self, pos: int, name: str, content: Any):
        self.pos = pos
        self.name = name # Name of the subfield, e.g. "X", "Y", "Z", "SIC", "SAC", etc.
        self.content = content

    def __reduce__(self):
        return DataItemSubfield, (self.pos, self.name, self.content)


class DataItemTypeSpec:
    # For COMPOUND items whose subfields all have a fixed length, use
    # subfield_lengths. When some subfield has a variable length, use
    # subfield_formats instead: one (field_type, size) pair per subfield, where
    # size is the length for FIXED, the repetition size for REPETITIVE and None
    # for EXTENDED.
    def __init__(self, field_type: DataFieldType, length: int | None = None, repetition_size: int | None = None, subfield_lengths: tuple[int, ...] = (), max_octets: int | None = None, subfield_formats: tuple[tuple[DataFieldType, int | None], ...] | None = None):
        self.field_type = field_type
        self.length = length
        self.repetition_size = repetition_size
        self.subfield_lengths = subfield_lengths
        self.max_octets = max_octets
        self.subfield_formats = subfield_formats


ITEM_SPECS = {
    # CAT021 interessants
    DataItemType.I021_010: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),
    DataItemType.I021_040: DataItemTypeSpec(field_type=DataFieldType.EXTENDED),
    DataItemType.I021_070: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),
    DataItemType.I021_073: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=3),
    DataItemType.I021_080: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=3),
    DataItemType.I021_131: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=8),
    DataItemType.I021_145: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),
    DataItemType.I021_170: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=6),
    DataItemType.I021_REF: DataItemTypeSpec(field_type=DataFieldType.LENGTH_INDICATED),

    # CAT021 no interessants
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
    # Trajectory Intent: #1 TIS (extended 1+), #2 TID (repetitive 1 + N*15)
    DataItemType.I021_110: DataItemTypeSpec(
        field_type=DataFieldType.COMPOUND,
        subfield_formats=(
            (DataFieldType.EXTENDED, None),
            (DataFieldType.REPETITIVE, 15),
        ),
    ),
    DataItemType.I021_016: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=1),

    DataItemType.I021_008: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=1),
    # At most 2 octets: CAT021 v2.1 §5.2.40 says the LSB of the first extension
    # is not an FX bit (bits 4/1 are L+W), so FX must not be followed there.
    DataItemType.I021_271: DataItemTypeSpec(field_type=DataFieldType.EXTENDED, max_octets=2),
    DataItemType.I021_132: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=1),
    DataItemType.I021_250: DataItemTypeSpec(field_type=DataFieldType.REPETITIVE, repetition_size=8),

    DataItemType.I021_260: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=7),
    DataItemType.I021_400: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=1),
    DataItemType.I021_295: DataItemTypeSpec(field_type=DataFieldType.COMPOUND, subfield_lengths=(1,)*23),
    DataItemType.I021_SPF: DataItemTypeSpec(field_type=DataFieldType.LENGTH_INDICATED),

    # CAT048 interessants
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

    # CAT048 no interessants
    DataItemType.I048_042: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=4),
    
    DataItemType.I048_210: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=4),
    DataItemType.I048_030: DataItemTypeSpec(field_type=DataFieldType.EXTENDED),
    DataItemType.I048_080: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),

    DataItemType.I048_100: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=4),
    DataItemType.I048_110: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),
    # Radial Doppler Speed: #1 CAL (fixed 2), #2 RDS (repetitive 1 + N*6)
    DataItemType.I048_120: DataItemTypeSpec(
        field_type=DataFieldType.COMPOUND,
        subfield_formats=(
            (DataFieldType.FIXED, 2),
            (DataFieldType.REPETITIVE, 6),
        ),
    ),
    DataItemType.I048_260: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=7),

    DataItemType.I048_055: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=1),
    DataItemType.I048_050: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),
    DataItemType.I048_065: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=1),
    DataItemType.I048_060: DataItemTypeSpec(field_type=DataFieldType.FIXED, length=2),

    DataItemType.SP_DATA_ITEM: DataItemTypeSpec(field_type=DataFieldType.LENGTH_INDICATED),
    DataItemType.RE_DATA_ITEM: DataItemTypeSpec(field_type=DataFieldType.LENGTH_INDICATED),
}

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

INTERESTING_DATA_ITEMS = {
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
    # binary_file_path = Path("inputs") / "asterix_radar.ast" # cat048
    # binary_file_path = Path("inputs") / "asterix_adsb.ast" # cat021
    binary_file_path = Path("inputs") / "asterix_combinado.ast" # cat048 + cat021
    logger.info("Running pipeline for file: %s", binary_file_path)
    asterix_messages = run_pipeline(binary_file_path)
    return asterix_messages


def run_pipeline(
    binary_file_path: Path, filter_to_region: bool = False
) -> list[AsterixMessage]:
    logger.info(
        "Inici de descodificació: fitxer=%s, filtre_regió=%s",
        binary_file_path,
        filter_to_region,
    )
    data = read_asterix_messages_bytes(binary_file_path)
    logger.info("Fitxer llegit: %d bytes", len(data))
    # Records of aircraft/vehicles on the ground (CAT021 GBS=1) are discarded
    # exactly once: the region filter already drops them before they can update
    # the region state, so only the unfiltered path needs filter_messages_on_ground.
    if filter_to_region:
        asterix_messages = decode_asterix_messages_in_region(data)
    else:
        asterix_messages = filter_messages_on_ground(decode_asterix_messages(data))
    add_corrected_altitudes(asterix_messages)
    logger.info(
        "Fi de descodificació: %d missatges resultants",
        len(asterix_messages),
    )
    return asterix_messages


def iter_csv_values(message: AsterixMessage) -> Iterator[tuple[tuple[CategoryMessage, DataItemType, str], int, Any]]:
    for record in message.records:
        for field in record.fields:
            yield from _iter_item_csv_values(message.category, field.item)


def _iter_item_csv_values(category: CategoryMessage, item: DataItem) -> Iterator[tuple[tuple[CategoryMessage, DataItemType, str], int, Any]]:
    for subfield in item.content:
        pending = [(subfield.name, subfield.content)]
        while pending:
            name, content = pending.pop()
            if isinstance(content, dict):
                pending.extend(
                    (f"{name}.{nested_name}", nested_content)
                    for nested_name, nested_content in reversed(tuple(content.items()))
                )
            else:
                column = (category, item.item_type, name)
                yield column, subfield.pos, content


# Contents that never expand into nested columns (only dicts do).
_CSV_LEAF_TYPES = frozenset({int, float, str, bool, type(None), list, tuple})
_SUBFIELD_POS_NAME = attrgetter("pos", "name")
_SUBFIELD_CONTENT = attrgetter("content")


def _csv_content_shape(content: Any) -> Any:
    # The part of a content that decides its CSV columns: the (nested) keys of
    # a dict; None for any other value.
    if isinstance(content, dict):
        return tuple(
            (name, _csv_content_shape(value)) for name, value in content.items()
        )
    return None


def _csv_item_signature(category: CategoryMessage, item: DataItem) -> tuple:
    # Two items with the same signature produce exactly the same CSV columns at
    # the same positions. Built with attrgetter/map so the per-subfield work
    # runs in C; the dict shapes are only computed when there is a dict.
    content = item.content
    signature = (category, item.item_type, tuple(map(_SUBFIELD_POS_NAME, content)))
    if not _CSV_LEAF_TYPES.issuperset(map(type, map(_SUBFIELD_CONTENT, content))):
        signature += (
            tuple(_csv_content_shape(subfield.content) for subfield in content),
        )
    return signature


# Text shown in the CSV / messages table for coded subfield values, taken
# literally from CAT048 v1.31. Only the display changes: the decoded content
# stays numeric because the filters compare those numbers (TYP, RAB, V, G...).
_NO_YES = {0: "No", 1: "Yes"}
_EP_VAL = {
    0: "{0} not populated",
    1: "{0} not populated",
    2: "{0} populated, not available",
    3: "{0} populated, available",
}
CSV_VALUE_LABELS: dict[tuple[DataItemType, str], dict[int, str]] = {
    # I048/020 Target Report Descriptor
    (DataItemType.I048_020, "TYP"): {
        0: "No detection",
        1: "Single PSR detection",
        2: "Single SSR detection",
        3: "SSR + PSR detection",
        4: "Single ModeS All-Call",
        5: "Single ModeS Roll-Call",
        6: "ModeS All-Call + PSR",
        7: "ModeS Roll-Call + PSR",
    },
    (DataItemType.I048_020, "SIM"): {0: "Actual target report", 1: "Simulated target report"},
    (DataItemType.I048_020, "RDP"): {0: "Report from RDP Chain 1", 1: "Report from RDP Chain 2"},
    (DataItemType.I048_020, "SPI"): {0: "Absence of SPI", 1: "Special Position Identification"},
    (DataItemType.I048_020, "RAB"): {
        0: "Report from aircraft transponder",
        1: "Report from field monitor (fixed transponder)",
    },
    (DataItemType.I048_020, "TST"): {0: "Real target report", 1: "Test target report"},
    (DataItemType.I048_020, "ERR"): {0: "No Extended Range", 1: "Extended Range present"},
    (DataItemType.I048_020, "XPP"): {0: "No X-Pulse present", 1: "X-Pulse present"},
    (DataItemType.I048_020, "ME"): {0: "No military emergency", 1: "Military emergency"},
    (DataItemType.I048_020, "MI"): {0: "No military identification", 1: "Military identification"},
    (DataItemType.I048_020, "FOE/FRI"): {
        0: "No Mode 4 interrogation",
        1: "Friendly target",
        2: "Unknown target",
        3: "No reply",
    },
    (DataItemType.I048_020, "ADSB"): {k: v.format("ADSB") for k, v in _EP_VAL.items()},
    (DataItemType.I048_020, "SCN"): {k: v.format("SCN") for k, v in _EP_VAL.items()},
    (DataItemType.I048_020, "PAI"): {k: v.format("PAI") for k, v in _EP_VAL.items()},
    # I048/070 Mode-3/A Code in Octal Representation
    (DataItemType.I048_070, "V"): {0: "Code validated", 1: "Code not validated"},
    (DataItemType.I048_070, "G"): {0: "Default", 1: "Garbled code"},
    (DataItemType.I048_070, "L"): {
        0: "Mode-3/A code derived from the reply of the transponder",
        1: "Mode-3/A code not extracted during the last scan",
    },
    # I048/170 Track Status
    (DataItemType.I048_170, "CNF"): {0: "Confirmed Track", 1: "Tentative Track"},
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
    (DataItemType.I048_170, "SUP"): _NO_YES,
    (DataItemType.I048_170, "TCC"): {
        0: "Tracking performed in 'Radar Plane' (no slant range correction nor stereographical projection)",
        1: "Slant range correction and projection to a 2D reference plane tangential to the earth model at the radar site",
    },
    # I048/230 Communications/ACAS Capability and Flight Status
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
    (DataItemType.I048_230, "MSSC"): _NO_YES,
    (DataItemType.I048_230, "ARC"): {0: "100 ft resolution", 1: "25 ft resolution"},
    (DataItemType.I048_230, "AIC"): _NO_YES,
}

# Time-of-day columns (seconds since midnight UTC), shown as hh:mm:ss.sss.
CSV_TIME_COLUMNS = frozenset({
    (DataItemType.I021_073, "TIME OF MESSAGE RECEPTION"),
    (DataItemType.I048_140, "ABSOLUTE TIMESTAMPING"),
})


def format_time_of_day(seconds: float) -> str:
    total_ms = round(seconds * 1000)
    hours, rest = divmod(total_ms, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    secs, millis = divmod(rest, 1000)
    return f"{hours % 24:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


def _display_value(item_type: DataItemType, subfield_name: str, value: Any) -> Any:
    # Value as shown to the user: coded values as their text, times as hh:mm:ss.
    labels = CSV_VALUE_LABELS.get((item_type, subfield_name))
    if labels is not None and isinstance(value, int):
        return labels.get(value, value)
    if (item_type, subfield_name) in CSV_TIME_COLUMNS and isinstance(value, (int, float)):
        return format_time_of_day(value)
    return value


def _format_csv_value(value: Any) -> Any:
    if value is None or value == "":
        return "N/D"
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, float):
        return str(value).replace(".", ",")
    return value


def _common_csv_item_pair(
    category: CategoryMessage | None,
    item_type: DataItemType | None,
) -> tuple[
    tuple[CategoryMessage, DataItemType],
    tuple[CategoryMessage, DataItemType],
] | None:
    for pair in _COMMON_CSV_DATA_ITEM_PAIRS:
        is_common_marker = category is None and any(
            pair_item_type is item_type for _, pair_item_type in pair
        )
        if (category, item_type) in pair or is_common_marker:
            return pair
    return None


# Items that carry the time of a record, in order of preference, with the
# subfield holding it. CAT021: time of reception of the position (073).
RECORD_TIME_ITEMS: dict[CategoryMessage, tuple[tuple[str, str], ...]] = {
    CategoryMessage.CAT021: (
        ("I021/073", "TIME OF MESSAGE RECEPTION"),
    ),
    CategoryMessage.CAT048: (
        ("I048/140", "ABSOLUTE TIMESTAMPING"),
    ),
}


def record_time_seconds(
    category: CategoryMessage, item_values: dict[str, dict[str, Any]]
) -> float | None:
    # item_values: {item type value: {subfield name: content}} of one record.
    for item_type, subfield_name in RECORD_TIME_ITEMS.get(category, ()):
        value = item_values.get(item_type, {}).get(subfield_name)
        if isinstance(value, (int, float)):
            return float(value)
    return None


def _message_time_seconds(message: AsterixMessage) -> float | None:
    for record in message.records:
        item_values = {
            field.item.item_type.value: {
                subfield.name: subfield.content for subfield in field.item.content
            }
            for field in record.fields
        }
        value = record_time_seconds(message.category, item_values)
        if value is not None:
            return value
    return None


def get_asterix_csv_columns(
    asterix_messages: list[AsterixMessage],
) -> list[CsvColumn]:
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
    # Most items repeat the same structure millions of times. An item with an
    # already seen signature only yields columns that are already known, at the
    # same positions, so skipping it changes neither the columns nor their
    # discovery order.
    seen_signatures: set[tuple] = set()
    for message in asterix_messages:
        category = message.category
        for record in message.records:
            for field in record.fields:
                item = field.item
                signature = _csv_item_signature(category, item)
                if signature in seen_signatures:
                    continue
                seen_signatures.add(signature)
                for column, position, _ in _iter_item_csv_values(category, item):
                    if column not in column_discovery_order:
                        column_discovery_order[column] = len(column_discovery_order)
                    column_positions[column] = min(position, column_positions.get(column, position))

    normalized_column_positions: dict[
        tuple[CategoryMessage | None, DataItemType | None, str], int
    ] = {}
    normalized_column_discovery_order: dict[
        tuple[CategoryMessage | None, DataItemType | None, str], int
    ] = {}
    for column, position in column_positions.items():
        category, item_type, subfield_name = column
        item_pair = _common_csv_item_pair(category, item_type)
        if item_pair is not None and all(
            (pair_category, pair_item_type, subfield_name) in column_positions
            for pair_category, pair_item_type in item_pair
        ):
            column = (None, item_pair[0][1], subfield_name)
        normalized_column_positions[column] = min(
            position, normalized_column_positions.get(column, position)
        )
        normalized_column_discovery_order.setdefault(
            column, column_discovery_order[
                (category, item_type, subfield_name)
            ]
        )

    return sorted(
        normalized_column_positions,
        key=lambda column: (
            0
            if column[0] is CategoryMessage.CAT021
            or (column[0] is None and column[1] is not None)
            else 1,
            data_item_order[column[1]],
            normalized_column_positions[column],
            normalized_column_discovery_order[column],
        ),
    ) + list(WGS84_CSV_COLUMNS)


def get_asterix_csv_header_rows(
    columns: list[CsvColumn],
) -> list[list[str]]:
    category_headers = []
    item_type_headers = []
    for category, item_type, _ in columns:
        if category is not None:
            category_headers.append(category.name)
            item_type_headers.append(
                item_type.value if item_type is not None else ""
            )
        elif item_type is None:
            category_headers.append("WGS84")
            item_type_headers.append("")
        else:
            item_pair = _common_csv_item_pair(None, item_type)
            assert item_pair is not None
            category_headers.append(
                "/".join(pair_category.name for pair_category, _ in item_pair)
            )
            item_type_headers.append(
                " / ".join(pair_item_type.value for _, pair_item_type in item_pair)
            )
    return [
        category_headers,
        item_type_headers,
        [subfield_name for _, _, subfield_name in columns],
    ]


def _wgs84_csv_values(message: AsterixMessage) -> dict[str, list[Any]]:
    values = {column[2]: [] for column in WGS84_CSV_COLUMNS}
    for record in message.records:
        latitude = longitude = height_ft = None
        if message.category is CategoryMessage.CAT021:
            position_values = get_item_values(
                record, DataItemType.I021_131.value
            )
            if position_values is not None:
                latitude = position_values.get("LATITUDE")
                longitude = position_values.get("LONGITUDE")

            altitude_values = get_item_values(
                record, DataItemType.I021_145.value
            )
            flight_level = (
                altitude_values.get("FLIGHT LEVEL")
                if altitude_values is not None
                else None
            )
            if isinstance(flight_level, (int, float)):
                height_ft = flight_level * 100
        elif message.category is CategoryMessage.CAT048:
            items = {field.item.item_type: field.item for field in record.fields}
            coordinates = _cat048_position(items)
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


def format_asterix_csv_row(
    message: AsterixMessage,
    columns: list[CsvColumn],
) -> list[Any]:
    values: dict[tuple[CategoryMessage, DataItemType, str], list[Any]] = {}
    for column, _, value in iter_csv_values(message):
        values.setdefault(column, []).append(value)
    wgs84_values = _wgs84_csv_values(message)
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
                item_pair = _common_csv_item_pair(None, item_type)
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
                _display_value(item_type, subfield_name, field_value)
                for field_value in field_values
            ]
            value = (
                "N/D"
                if not field_values
                else field_values[0]
                if len(field_values) == 1
                else field_values
            )
        row.append(_format_csv_value(value))
    return row


def export_asterix_messages_csv(
    asterix_messages: list[AsterixMessage],
    csv_path: Path,
    columns: list[CsvColumn] | None = None,
) -> None:
    # The messages come from run_pipeline, which already removed the GBS=1 records.
    if columns is None:
        columns = get_asterix_csv_columns(asterix_messages)
    with csv_path.open("w", newline="", encoding="utf-8-sig") as csv_file:
        writer = csv.writer(csv_file, delimiter=";")
        writer.writerows(get_asterix_csv_header_rows(columns))

        for message in asterix_messages:
            writer.writerow(format_asterix_csv_row(message, columns))

def read_asterix_messages_bytes(binary_file_path: Path) -> bytes:
    data = binary_file_path.read_bytes()
    return data


def decode_asterix_messages(data: bytes) -> list[AsterixMessage]:
    # Decoding allocates millions of long-lived, acyclic objects. The cyclic GC
    # would repeatedly re-scan them without freeing anything, so pause it here
    # and restore the caller's previous state afterwards.
    gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        return decode_asterix_messages_impl(data)
    finally:
        if gc_was_enabled:
            gc.enable()


def decode_asterix_messages_in_region(data: bytes) -> list[AsterixMessage]:
    gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        messages: list[AsterixMessage] = []
        aircraft_in_region: set[str] = set()
        chunk_count = 0
        decoded_message_count = 0
        if logger.isEnabledFor(logging.DEBUG):
            # Slow path, only for debugging: every record is sent back to the
            # main process so that filter_messages_to_region can log each one.
            for chunk in iter_decoded_chunks(data):
                chunk_count += 1
                decoded_message_count += len(chunk)
                filtered_chunk = filter_messages_to_region(
                    chunk, aircraft_in_region
                )
                messages.extend(filtered_chunk)
                logger.debug(
                    "Bloc %d: %d missatges descodificats, %d conservats",
                    chunk_count,
                    len(chunk),
                    len(filtered_chunk),
                )
        else:
            # The workers already dropped the records whose fate does not
            # depend on the region state (prefilter_region_messages); here the
            # rest are applied in file order, so the result is the same as
            # filter_messages_to_region.
            category_by_value = _CATEGORY_BY_VALUE
            for chunk_message_count, prefiltered, build_record in iter_region_chunks(data):
                chunk_count += 1
                decoded_message_count += chunk_message_count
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

        logger.info(
            "Filtratge completat: %d blocs, %d missatges descodificats, "
            "%d conservats",
            chunk_count,
            decoded_message_count,
            len(messages),
        )
        return messages
    finally:
        if gc_was_enabled:
            gc.enable()


def iter_asterix_chunks(data: bytes, chunk_size: int = 1 << 20) -> Iterator[bytes]:
    # Splits the file into contiguous chunks of roughly chunk_size bytes, always
    # cut at message boundaries. Sending a few big bytes objects to the workers is
    # much cheaper than pickling one bytes object per message.

    data_len = len(data)
    chunk_start = 0
    offset = 0

    while offset + MIN_MESSAGE_LENGTH <= data_len:

        length = (data[offset + 1] << 8) | data[offset + 2]

        if length < MIN_MESSAGE_LENGTH or offset + length > data_len:
            # Longitud invàlida o missatge truncat: s'ignora i s'atura la lectura.
            logger.warning(
                "Lectura aturada a l'octet %d de %d: el missatge indica una "
                "longitud de %d octets, que no és vàlida o supera el final "
                "del fitxer. Es descarten els %d octets restants.",
                offset,
                data_len,
                length,
                data_len - offset,
            )
            break

        offset += length

        if offset - chunk_start >= chunk_size:
            yield data[chunk_start:offset]
            chunk_start = offset

    # Només els missatges vàlids; el que queda a partir de `offset` s'ignora.
    if chunk_start < offset:
        yield data[chunk_start:offset]


def decode_message_chunk(chunk: bytes) -> list[AsterixMessage]:
    gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        messages: list[AsterixMessage] = []
        skipped_categories: dict[int, int] = {}
        offset = 0
        chunk_len = len(chunk)
        while offset + MIN_MESSAGE_LENGTH <= chunk_len:
            length = (chunk[offset + 1] << 8) | chunk[offset + 2]
            if length < MIN_MESSAGE_LENGTH or offset + length > chunk_len:
                # Longitud invàlida o missatge truncat: s'ignora i s'atura la lectura.
                break
            end = offset + length
            category = chunk[offset]
            if category in CATEGORY_VALUES:
                try:
                    message = decode_asterix_message(chunk, offset, end)
                    # A message left without records (its first record was
                    # discarded, already logged) carries no data: drop it.
                    if message.records:
                        messages.append(message)
                except IndexError:
                    # A wrong item length made the decoder read past the end
                    # of the chunk: skip this message and keep going.
                    logger.warning(
                        "CAT%03d: missatge a l'octet %d descartat; la lectura "
                        "dels items supera el final de les dades.",
                        category,
                        offset,
                    )
                except ValueError as error:
                    # An FRN or subfield without a definition: the length of
                    # the item is unknown, so the rest of the message cannot be
                    # read. Skip this message and keep going.
                    logger.warning(
                        "CAT%03d: missatge a l'octet %d descartat; %s",
                        category,
                        offset,
                        error,
                    )
            else:
                skipped_categories[category] = skipped_categories.get(category, 0) + 1
            offset = end
        # One summary line per chunk instead of one line per skipped message.
        for category, count in sorted(skipped_categories.items()):
            logger.warning(
                "CAT%03d: %d missatges ignorats; categoria no suportada.",
                category,
                count,
            )
        return messages
    finally:
        if gc_was_enabled:
            gc.enable()


# Region decision of one record (see classify_region_record). Only INSIDE,
# OUTSIDE and NO_POSITION depend on / change the region state.
REGION_GROUND = 0        # CAT021 GBS=1: discarded, region state unchanged
REGION_ALWAYS_KEPT = 1   # CAT048 without position (e.g. track end): kept, unchanged
REGION_INSIDE = 2        # position inside the region: kept, aircraft enters it
REGION_OUTSIDE = 3       # position outside the region: discarded, aircraft leaves it
REGION_NO_POSITION = 4   # no position: kept only if its aircraft is in the region
REGION_NO_FLIGHT_LEVEL = 5  # FLIGHT LEVEL missing (NULL): discarded, state unchanged


def classify_region_record(
    category: CategoryMessage, record: DataRecord
) -> tuple[int, str | None, bool, Any]:
    # Part of the region filter that only looks at the record itself, so it can
    # run in the decoding workers. Returns
    #   (decision, aircraft_id, is_fixed_transponder, report_type)
    # where the last two are only used for the log messages.
    if is_cat021_ground_record(category, record):
        return REGION_GROUND, None, False, None
    if not has_flight_level(category, record):
        return REGION_NO_FLIGHT_LEVEL, None, False, None

    identity_types = (
        CAT021_REGION_IDENTITY_ITEMS
        if category == CategoryMessage.CAT021
        else CAT048_REGION_IDENTITY_ITEMS
    )
    identity_items = {
        field.item.item_type: field.item
        for field in record.fields
        if field.item.item_type in identity_types
    }

    is_fixed_transponder = False
    report_type = None
    if category == CategoryMessage.CAT048:
        report_descriptor = identity_items.get(DataItemType.I048_020)
        report_type = (
            next(
                (
                    field.content
                    for field in report_descriptor.content
                    if field.name == "TYP"
                ),
                None,
            )
            if report_descriptor is not None
            else None
        )
        report_origin = (
            next(
                (
                    field.content
                    for field in report_descriptor.content
                    if field.name == "RAB"
                ),
                None,
            )
            if report_descriptor is not None
            else None
        )
        mode_3a_item = identity_items.get(DataItemType.I048_070)
        mode_3a = (
            next(
                (
                    field.content
                    for field in mode_3a_item.content
                    if field.name == "MODE 3A"
                ),
                None,
            )
            if mode_3a_item is not None
            else None
        )
        is_fixed_transponder = is_cat048_fixed_transponder_report(
            report_origin, mode_3a
        )

    aircraft_id = _region_aircraft_id(category, identity_items)

    # WGS-84 position of this record, if it has one.
    coordinates = None
    if category == CategoryMessage.CAT021:
        position = identity_items.get(DataItemType.I021_131)
        if position is not None:
            values = {field.name: field.content for field in position.content}
            latitude = values.get("LATITUDE")
            longitude = values.get("LONGITUDE")
            if isinstance(latitude, (int, float)) and isinstance(
                longitude, (int, float)
            ):
                coordinates = (latitude, longitude)
    elif category == CategoryMessage.CAT048:
        coordinates = _cat048_position(identity_items)

    if coordinates is None:
        # CAT048 records without I048/040 (all TYP = 0, track-end messages
        # with TRE = 1) cannot be located, so they are always kept, whatever
        # the report type. Any CAT048 report type is kept if it is inside.
        decision = (
            REGION_ALWAYS_KEPT
            if category == CategoryMessage.CAT048
            else REGION_NO_POSITION
        )
    elif is_inside_region(*coordinates):
        decision = REGION_INSIDE
    else:
        decision = REGION_OUTSIDE
    return decision, aircraft_id, is_fixed_transponder, report_type


def apply_region_decision(
    decision: int, aircraft_id: str | None, aircraft_in_region: set[str]
) -> bool:
    # Part of the region filter that depends on the previous records: updates
    # aircraft_in_region and says whether the record is kept. Records must be
    # applied in file order.
    # A record with a position is kept only if that position is inside the
    # region (records outside it must not reach the CSV). A record without a
    # position is kept if its aircraft was inside the region at its last known
    # position.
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


def filter_messages_to_region(
    messages: list[AsterixMessage], aircraft_in_region: set[str]
) -> list[AsterixMessage]:
    # Whole region filter in one process, with one DEBUG line per record.
    # decode_asterix_messages_in_region only uses it when DEBUG is enabled;
    # otherwise the stateless part runs in the workers (prefilter_region_messages).
    filtered_messages: list[AsterixMessage] = []
    kept_record_count = 0
    discarded_record_count = 0

    for message in messages:
        filtered_records: list[DataRecord] = []

        for record_number, record in enumerate(message.records, start=1):
            decision, aircraft_id, is_fixed_transponder, report_type = (
                classify_region_record(message.category, record)
            )
            if decision == REGION_GROUND:
                logger.debug(
                    "DESCARTAT CAT021, registre %d: GBS indica aeronau "
                    "o vehicle a terra.",
                    record_number,
                )
                discarded_record_count += 1
                continue
            if decision == REGION_NO_FLIGHT_LEVEL:
                logger.debug(
                    "DESCARTAT CAT%d, registre %d: FLIGHT LEVEL és NULL.",
                    message.category,
                    record_number,
                )
                discarded_record_count += 1
                continue

            keep_record = apply_region_decision(
                decision, aircraft_id, aircraft_in_region
            )

            if keep_record:
                if decision == REGION_ALWAYS_KEPT:
                    reason = (
                        f"CAT048 sense posició (tipus d'informe {report_type})"
                    )
                elif decision == REGION_NO_POSITION:
                    reason = "sense posició; l'aeronau era dins la regió"
                elif is_fixed_transponder:
                    reason = "transponder fix dins la regió"
                else:
                    reason = "la posició és dins la regió"

                logger.debug(
                    "CONSERVAT CAT%d, registre %d: %s; identificador=%s.",
                    message.category,
                    record_number,
                    reason,
                    aircraft_id,
                )
                filtered_records.append(record)
                kept_record_count += 1
            else:
                logger.debug(
                    "DESCARTAT CAT%d, registre %d: fora de la regió; "
                    "identificador=%s.",
                    message.category,
                    record_number,
                    aircraft_id,
                )
                discarded_record_count += 1

        if filtered_records:
            message.records = filtered_records
            filtered_messages.append(message)
        else:
            logger.debug(
                "DESCARTAT missatge CAT%d: no contenia cap registre conservat.",
                message.category,
            )

    logger.debug(
        "Filtratge de bloc: %d missatges d'entrada, %d de sortida, "
        "%d registres conservats, %d descartats",
        len(messages),
        len(filtered_messages),
        kept_record_count,
        discarded_record_count,
    )

    return filtered_messages


def is_cat021_ground_record(
    category: CategoryMessage, record: DataRecord
) -> bool:
    if category is not CategoryMessage.CAT021:
        return False

    return any(
        field.item.item_type is DataItemType.I021_040
        and any(
            subfield.name == "GBS" and subfield.content == 1
            for subfield in field.item.content
        )
        for field in record.fields
    )


_FLIGHT_LEVEL_ITEMS = {
    CategoryMessage.CAT021: DataItemType.I021_145,
    CategoryMessage.CAT048: DataItemType.I048_090,
}


def has_flight_level(category: CategoryMessage, record: DataRecord) -> bool:
    # False when the record has no numeric FLIGHT LEVEL (item I021/145 or
    # I048/090 missing): those records show FLIGHT LEVEL = NULL and are discarded.
    item_type = _FLIGHT_LEVEL_ITEMS.get(category)
    if item_type is None:
        return True
    return any(
        field.item.item_type is item_type
        and any(
            subfield.name == "FLIGHT LEVEL"
            and isinstance(subfield.content, (int, float))
            for subfield in field.item.content
        )
        for field in record.fields
    )


def filter_messages_on_ground(
    messages: list[AsterixMessage],
) -> list[AsterixMessage]:
    # Discards the CAT021 records on the ground (GBS=1) and the records
    # without FLIGHT LEVEL.
    filtered_messages: list[AsterixMessage] = []
    discarded_record_count = 0
    no_flight_level_count = 0

    for message in messages:
        records = []
        for record in message.records:
            if is_cat021_ground_record(message.category, record):
                continue
            if not has_flight_level(message.category, record):
                no_flight_level_count += 1
                continue
            records.append(record)
        discarded_record_count += len(message.records) - len(records)
        if len(records) == len(message.records):
            filtered_messages.append(message)
        elif records:
            filtered_messages.append(
                AsterixMessage(message.category, message.length, records)
            )

    if discarded_record_count:
        logger.info(
            "Filtratge GBS / FLIGHT LEVEL completat: %d registres d'aeronau o "
            "vehicle a terra i %d registres amb FLIGHT LEVEL NULL descartats",
            discarded_record_count - no_flight_level_count,
            no_flight_level_count,
        )
    return filtered_messages


# Below this size, starting the worker processes costs more than it saves.
PARALLEL_MIN_BYTES = 2 << 20


def _chunk_size_for(data_len: int) -> int:
    # About 4 chunks per worker (to balance the load), between 256 KiB and 4 MiB.
    workers = os.cpu_count() or 1
    return max(1 << 18, min(4 << 20, data_len // (workers * 4)))


# Decoded messages are sent from the workers to the main process as nested
# tuples of plain values (str/int/float/list/dict...) serialised with marshal,
# and rebuilt into the real objects in the main process. Pickling the objects
# directly calls __reduce__ in Python for every one of the millions of objects
# and was several times slower than the decoding itself.
_CATEGORY_BY_VALUE = {category.value: category for category in CategoryMessage}
_ITEM_TYPE_BY_VALUE = {item_type.value: item_type for item_type in DataItemType}
_FIELD_TYPE_BY_VALUE = {field_type.value: field_type for field_type in DataFieldType}


def _encode_record(record: DataRecord) -> tuple:
    return (
        record.fspec,
        [
            (
                field.item.item_type.value,
                field.field_type.value,
                [(s.pos, s.name, s.content) for s in field.item.content],
            )
            for field in record.fields
        ],
    )


def _rebuild_record(encoded: tuple) -> DataRecord:
    item_type_by_value = _ITEM_TYPE_BY_VALUE
    field_type_by_value = _FIELD_TYPE_BY_VALUE
    fspec, fields = encoded
    return DataRecord(
        fspec,
        [
            DataField(
                DataItem(
                    item_type_by_value[item_type],
                    [DataItemSubfield(pos, name, content) for pos, name, content in subfields],
                ),
                field_type_by_value[field_type],
            )
            for item_type, field_type, subfields in fields
        ],
    )


def _encode_messages(messages: list[AsterixMessage]) -> list[tuple]:
    return [
        (
            message.category.value,
            message.length,
            [_encode_record(record) for record in message.records],
        )
        for message in messages
    ]


def _rebuild_messages(encoded: list[tuple]) -> list[AsterixMessage]:
    category_by_value = _CATEGORY_BY_VALUE
    return [
        AsterixMessage(
            category_by_value[category],
            length,
            [_rebuild_record(record) for record in records],
        )
        for category, length, records in encoded
    ]


def decode_message_chunk_for_transfer(chunk: bytes) -> tuple[bytes, bytes]:
    # Runs in the worker processes.
    gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        messages = decode_message_chunk(chunk)
        try:
            return b"M", marshal.dumps(_encode_messages(messages))
        except ValueError:
            # Some content is not marshal-able: fall back to pickling the objects.
            return b"P", pickle.dumps(messages, protocol=pickle.HIGHEST_PROTOCOL)
    finally:
        if gc_was_enabled:
            gc.enable()


def load_message_chunk_from_transfer(payload: tuple[bytes, bytes]) -> list[AsterixMessage]:
    kind, blob = payload
    if kind == b"P":
        return pickle.loads(blob)
    return _rebuild_messages(marshal.loads(blob))


def iter_decoded_chunks(data: bytes) -> Iterator[list[AsterixMessage]]:
    # Yields the decoded messages of each chunk, in file order.
    if len(data) < PARALLEL_MIN_BYTES:
        for chunk in iter_asterix_chunks(data):
            yield decode_message_chunk(chunk)
        return

    with ProcessPoolExecutor() as executor:
        payloads = executor.map(
            decode_message_chunk_for_transfer,
            iter_asterix_chunks(data, _chunk_size_for(len(data))),
        )
        for payload in payloads:
            yield load_message_chunk_from_transfer(payload)


# Region filter split between the workers and the main process. Only ~13 % of
# the records survive the region filter, so dropping the others in the workers
# avoids sending and rebuilding most of the decoded objects. A prefiltered
# chunk is a list of (category value, message length, entries), one per message
# that still has entries, with one (decision, aircraft_id, record) entry per
# record whose fate depends on the region state (in file order):
# - REGION_INSIDE: the record, to keep it and mark its aircraft as inside.
# - REGION_OUTSIDE: record None; only its aircraft_id matters, to mark the
#   aircraft as outside (the record itself is always discarded).
# - REGION_NO_POSITION: the record, kept if its aircraft is inside by then.
# - REGION_ALWAYS_KEPT: the record (CAT048 without position), always kept.
# Ground records, and outside or position-less records without
# an aircraft_id, never change the state nor reach the result: they are dropped.

def prefilter_region_messages(messages: list[AsterixMessage]) -> list[tuple]:
    prefiltered = []
    for message in messages:
        category = message.category
        entries = []
        for record in message.records:
            decision, aircraft_id, _, _ = classify_region_record(category, record)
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


def decode_region_chunk_for_transfer(chunk: bytes) -> tuple[int, bytes, bytes]:
    # Runs in the worker processes. Returns (decoded message count, kind, blob).
    gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        messages = decode_message_chunk(chunk)
        prefiltered = prefilter_region_messages(messages)
        try:
            encoded = [
                (
                    category_value,
                    length,
                    [
                        (
                            decision,
                            aircraft_id,
                            None if record is None else _encode_record(record),
                        )
                        for decision, aircraft_id, record in entries
                    ],
                )
                for category_value, length, entries in prefiltered
            ]
            return len(messages), b"M", marshal.dumps(encoded)
        except ValueError:
            # Some content is not marshal-able: fall back to pickling the objects.
            return (
                len(messages),
                b"P",
                pickle.dumps(prefiltered, protocol=pickle.HIGHEST_PROTOCOL),
            )
    finally:
        if gc_was_enabled:
            gc.enable()


def _keep_record(record: DataRecord) -> DataRecord:
    return record


def iter_region_chunks(data: bytes) -> Iterator[tuple[int, list[tuple], Any]]:
    # Yields (decoded message count, prefiltered chunk, build_record) for each
    # chunk, in file order. build_record turns an entry's record into the
    # DataRecord (it is only called for the records that are kept).
    if len(data) < PARALLEL_MIN_BYTES:
        for chunk in iter_asterix_chunks(data):
            messages = decode_message_chunk(chunk)
            yield len(messages), prefilter_region_messages(messages), _keep_record
        return

    with ProcessPoolExecutor() as executor:
        payloads = executor.map(
            decode_region_chunk_for_transfer,
            iter_asterix_chunks(data, _chunk_size_for(len(data))),
        )
        for message_count, kind, blob in payloads:
            if kind == b"P":
                yield message_count, pickle.loads(blob), _keep_record
            else:
                yield message_count, marshal.loads(blob), _rebuild_record


def decode_asterix_messages_impl(data: bytes) -> list[AsterixMessage]:
    return [message for chunk in iter_decoded_chunks(data) for message in chunk]


CATEGORY_VALUES = frozenset(CategoryMessage._value2member_map_)

# Capçalera d'un missatge ASTERIX: CAT (1 octet) + LEN (2 octets). LEN inclou la capçalera.
MIN_MESSAGE_LENGTH = 3


def decode_asterix_message(
    data: bytes,
    start: int = 0,
    end: int | None = None,
) -> AsterixMessage:
    # Decodes the message that starts at data[start]. Working with offsets into
    # the original buffer avoids copying every message and its payload.
    length = (data[start + 1] << 8) | data[start + 2]
    if end is None:
        end = start + length

    category = CategoryMessage(data[start])
    records = decode_records_message(category, data, start + 3, end)

    return AsterixMessage(category, length, records)


# Lookup table: for every possible FSPEC octet, its 7 presence bits.
FSPEC_BITS = tuple(tuple((octet >> bit) & 1 for bit in range(7, 0, -1)) for octet in range(256))

# Per-category dispatch cache, see build_fspec_dispatch().
DISPATCH_CACHE: dict = {}


def get_dispatch(category: CategoryMessage) -> tuple[tuple[tuple, ...], ...]:
    table = DISPATCH_CACHE.get(category)
    if table is None:
        table = build_fspec_dispatch(category)
        DISPATCH_CACHE[category] = table
    return table


def _undefined_frn_end(data: bytes, offset: int, param: tuple[CategoryMessage, int]) -> int:
    category, frn = param
    raise ValueError(
        f"{category.name}: l'FRN {frn} no té cap definició a FRN_MAPS/ITEM_SPECS; "
        "no es pot saber la longitud del camp ni descodificar la resta del registre"
    )


def build_fspec_dispatch(category: CategoryMessage) -> tuple[tuple[tuple, ...], ...]:
    # table[k][octet] is the tuple of field entries announced by the k-th FSPEC
    # octet when it has that value, in FRN order. Each entry is
    #   (item_type, field_type, fixed_length, end_fn, end_param, decode_fn)
    # - fixed_length is set for FIXED items; otherwise end_fn(data, offset, end_param)
    #   returns where the item ends.
    # - decode_fn is None for items we skip, so they are never sliced nor decoded.
    # An FRN without a definition maps to an entry whose end_fn raises a
    # ValueError naming the category and the FRN (see _undefined_frn_end).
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
                end_param = (
                    item_type,
                    compound_subfield_end_fns(spec.subfield_formats),
                )
            else:
                end_fn = compound_item_end
                end_param = (item_type, compound_octet_tables(spec.subfield_lengths))
        elif field_type is DataFieldType.LENGTH_INDICATED:
            end_fn = length_indicated_item_end
        else:
            continue

        decode_fn = None
        if item_type in INTERESTING_DATA_ITEMS:
            decode_fn = item_decoders.get(item_type, None)

        entries[frn] = (item_type, field_type, fixed_length, end_fn, end_param, decode_fn)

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
                        entry = (None, None, None, _undefined_frn_end, (category, frn), None)
                    row.append(entry)
            per_octet.append(tuple(row))
        table.append(tuple(per_octet))
    return tuple(table)


def decode_records_message(
    category: CategoryMessage,
    data: bytes,
    offset: int = 0,
    end: int | None = None,
) -> list[DataRecord]:
    if end is None:
        end = len(data)

    records: list[DataRecord] = []
    dispatch = get_dispatch(category)
    dispatch_len = len(dispatch)
    fspec_bits = FSPEC_BITS

    while offset < end:
        # FSPEC: collect the presence bits and the entries of the fields present.
        fspec: list[int] = []
        present: tuple = ()
        k = 0
        while True:
            fspec_octet = data[offset]
            offset += 1
            fspec += fspec_bits[fspec_octet]
            if k < dispatch_len:
                present += dispatch[k][fspec_octet]
            elif fspec_octet & 0xFE:
                # Presence bits beyond the UAP: the length of those items is
                # unknown, so the record cannot be read.
                raise ValueError(
                    f"{category.name}: l'octet {k + 1} de l'FSPEC indica "
                    f"FRN més enllà de l'UAP (FRN > {dispatch_len * 7}); "
                    "no es pot descodificar la resta del registre"
                )
            k += 1
            if not fspec_octet & 1:
                break

        fields: list[DataField] = []
        append_field = fields.append
        for _, field_type, fixed_length, end_fn, end_param, decode_fn in present:
            if fixed_length is not None:
                item_end = offset + fixed_length
            else:
                item_end = end_fn(data, offset, end_param)
            # Items without a decoder (not interesting) are skipped, never sliced.
            if decode_fn is not None:
                append_field(DataField(decode_fn(data[offset:item_end]), field_type))
            offset = item_end
        if offset > end:
            _log_record_overrun(category, len(records) + 1, offset, end)
            break
        records.append(DataRecord(fspec, fields))

    return records


def _log_record_overrun(
    category: CategoryMessage, record_number: int, offset: int, end: int
) -> None:
    logger.warning(
        "%s, registre %d: els items llegits acaben a l'octet %d però el "
        "missatge acaba a l'octet %d (%d octets de més). Alguna longitud "
        "d'item no quadra amb les dades; es descarta el registre i la resta "
        "del missatge.",
        category.name,
        record_number,
        offset,
        end,
        offset - end,
    )


# Variable-length items: each function returns the offset where the item that
# starts at data[offset] ends.

def extended_item_end(data: bytes, offset: int, max_octets: int | None) -> int:
    limit = offset + max_octets if max_octets else -1
    while True:
        octet = data[offset]
        offset += 1
        if not octet & 1 or offset == limit:
            return offset


def repetitive_item_end(data: bytes, offset: int, repetition_size: int) -> int:
    return offset + 1 + data[offset] * repetition_size


_UNDEFINED_SUBFIELD = -1


def compound_octet_tables(subfield_lengths: tuple[int, ...]) -> tuple[tuple[int, ...], ...]:
    # tables[k][octet] = total length of the subfields flagged by the k-th
    # primary-subfield octet, or _UNDEFINED_SUBFIELD when that octet flags a
    # subfield without a known length (the item length cannot be known).
    tables = []
    for k in range((len(subfield_lengths) + 6) // 7):
        lengths = subfield_lengths[k * 7:k * 7 + 7]
        row = []
        for octet in range(256):
            bits = FSPEC_BITS[octet]
            if any(bits[len(lengths):]):
                row.append(_UNDEFINED_SUBFIELD)
            else:
                row.append(sum(length for length, bit in zip(lengths, bits) if bit))
        tables.append(tuple(row))
    return tuple(tables)


def compound_item_end(
    data: bytes,
    offset: int,
    param: tuple[DataItemType, tuple[tuple[int, ...], ...]],
) -> int:
    item_type, octet_tables = param
    content_length = 0
    k = 0
    while True:
        octet = data[offset]
        offset += 1
        # Octets past the defined ones may only carry the FX bit.
        length = octet_tables[k][octet] if k < len(octet_tables) else (
            _UNDEFINED_SUBFIELD if octet & 0xFE else 0
        )
        if length == _UNDEFINED_SUBFIELD:
            first = k * 7 + 1
            raise ValueError(
                f"{item_type.value}: l'octet {k + 1} del subcamp primari indica "
                f"subcamps sense definició (#{first}-#{first + 6}); "
                "no es pot saber la longitud de l'item"
            )
        content_length += length
        k += 1
        if not octet & 1:
            return offset + content_length


def length_indicated_item_end(data: bytes, offset: int, _param: None) -> int:
    length = data[offset]
    if length == 0:
        # LEN includes its own octet, so 0 is invalid: the item length is
        # unknown and every following item would be read from a wrong offset.
        raise ValueError(
            "camp amb longitud indicada (REF/SPF) amb LEN=0; no es pot "
            "saber la longitud del camp ni descodificar la resta del registre"
        )
    return offset + length


def fixed_item_end(data: bytes, offset: int, length: int) -> int:
    return offset + length


_SUBFIELD_END_FNS = {
    DataFieldType.FIXED: fixed_item_end,
    DataFieldType.EXTENDED: extended_item_end,
    DataFieldType.REPETITIVE: repetitive_item_end,
}


def compound_subfield_end_fns(
    subfield_formats: tuple[tuple[DataFieldType, int | None], ...],
) -> tuple[tuple[Any, int | None], ...]:
    # One (end_fn, param) pair per subfield; end_fn(data, offset, param) -> end offset.
    return tuple(
        (_SUBFIELD_END_FNS[field_type], size)
        for field_type, size in subfield_formats
    )


def compound_variable_item_end(
    data: bytes,
    offset: int,
    param: tuple[DataItemType, tuple[tuple[Any, int | None], ...]],
) -> int:
    # Compound item whose subfields may have variable length: read the primary
    # subfield (with FX), then walk every present subfield in order.
    item_type, subfield_end_fns = param
    present: list[int] = []
    while True:
        octet = data[offset]
        offset += 1
        present += FSPEC_BITS[octet]
        if not octet & 1:
            break

    for index, bit in enumerate(present):
        if not bit:
            continue
        if index >= len(subfield_end_fns):
            raise ValueError(
                f"{item_type.value}: el subcamp #{index + 1} no té cap definició; "
                "no es pot saber la longitud de l'item"
            )
        end_fn, end_param = subfield_end_fns[index]
        offset = end_fn(data, offset, end_param)
    return offset

######################
######################  CAT021

# 6-bit subset of IA-5 (ICAO Annex 10 Vol. IV Table 3-8, reproduced in Doc 9871 Table C-4),
# indexed by the 6-bit code: 1-26 = A-Z, 32 = SPACE, 48-57 = 0-9.
# Codes not defined in the table are shown as "?".
IA5_6BIT_CHARACTERS = (
    "?ABCDEFGHIJKLMNO"
    "PQRSTUVWXYZ?????"
    " ???????????????"
    "0123456789??????"
)

def decode_data_item_I021_010(item_type: DataItemType, data: bytes) -> DataItem:
    sac = data[0]  # System Area Code (SAC): 1 octet
    sic = data[1]  # System Identification Code (SIC): 1 octet
    return DataItem(item_type, [DataItemSubfield(pos=0, name="SAC", content=sac),DataItemSubfield(pos=1, name="SIC", content=sic)])

def decode_data_item_I021_040(item_type: DataItemType, data: bytes) -> DataItem:
    """
        Type and characteristics of the data as transmitted by a system.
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
            # Error Conditions (CAT021 v2.1: bits 8/7 spare)
            extent_subfields = (
                ("SPARE", (octet >> 6) & 0b1),
                ("IPC", (octet >> 5) & 0b1),
                ("NOGO", (octet >> 4) & 0b1),
                ("CPR", (octet >> 3) & 0b1),
                ("LDPJ", (octet >> 2) & 0b1),
                ("RCF", (octet >> 1) & 0b1),
            )
        else:
            # preserve unknown further extents as raw octet values
            extent_subfields = (("RAW_OCTET", octet),)

        subfields.extend(
            DataItemSubfield(pos=pos + index, name=name, content=value)
            for index, (name, value) in enumerate(extent_subfields)
        )
        pos += len(extent_subfields)
        fx = octet & 0b1
        extent_index += 1

    return DataItem(item_type, subfields)

def decode_data_item_I021_070(item_type: DataItemType, data: bytes) -> DataItem:
    value = int.from_bytes(data[0:2], "big")

    # CAT021 v2.1: bits 16-13 are spare (unlike I048/070, there are no V/G/L
    # bits). Bits 12-1: Mode-3/A code, 4 octal digits.
    mode3a_octal = format(value & 0x0FFF, '04o')

    return DataItem(item_type, [DataItemSubfield(pos=0, name="MODE 3A", content=mode3a_octal)])

def decode_data_item_I021_073(item_type: DataItemType, data: bytes) -> DataItem:
    # Time of Message Reception for Position: 3 octets forming an unsigned integer
    value = int.from_bytes(data[0:3], "big")
    # LSB = 1/128 s -> convert to seconds since midnight (UTC)
    time_of_message_reception = value / 128.0
    return DataItem(item_type, [DataItemSubfield(pos=0, name="TIME OF MESSAGE RECEPTION", content=time_of_message_reception)])

def decode_data_item_I021_080(item_type: DataItemType, data: bytes) -> DataItem:
    """
        Target address (emitter identifier) assigned uniquely to each target.
    """
    # 24-bit address, A23 to A0. Shown in hexadecimal, as ICAO addresses are usually written.
    target_address = int.from_bytes(data[0:3], "big")
    return DataItem(item_type, [DataItemSubfield(pos=0, name="TARGET ADDRESS", content=f"{target_address:06X}")])

def decode_data_item_I021_131(item_type: DataItemType, data: bytes) -> DataItem:
    latitude_raw = int.from_bytes(data[0:4], byteorder="big", signed=True)

    longitude_raw = int.from_bytes(data[4:8], byteorder="big",signed=True)

    lsb = 180.0 / (2 ** 30)

    latitude = latitude_raw * lsb
    longitude = longitude_raw * lsb

    return DataItem(item_type,[DataItemSubfield(pos=0,name="LATITUDE",content=latitude),DataItemSubfield(pos=4,name="LONGITUDE",content=longitude)])


def decode_data_item_I021_145(item_type: DataItemType, data: bytes) -> DataItem:
    value = int.from_bytes(data[0:2], "big", signed=True)
    flight_level = value / 4.0
    return DataItem(item_type, [DataItemSubfield(pos=0, name="FLIGHT LEVEL", content=flight_level)])


def decode_data_item_I021_170(item_type: DataItemType, data: bytes) -> DataItem:
    """
        Target (aircraft or vehicle) identification in 8 characters, as reported by the target.
    """
    # 8 characters of 6 bits each (bits 48-1), first character in the most significant bits
    value = int.from_bytes(data[0:6], "big")
    characters = "".join(IA5_6BIT_CHARACTERS[(value >> shift) & 0b111111] for shift in range(42, -1, -6))
    # Unused character spaces at the end are filled with SPACE codes
    target_identification = characters.rstrip(" ")
    return DataItem(item_type, [DataItemSubfield(pos=0, name="TARGET IDENTIFICATION", content=target_identification)])

def decode_data_item_I021_REF(item_type: DataItemType, data: bytes) -> DataItem:
    # `data` is exactly the REF (its first octet is its total length, LEN).
    # Every read advances `offset`, so if the final offset does not exceed LEN
    # all the reads stayed inside the REF. If it does, the Items Indicator
    # announces more content than LEN holds: the REF is inconsistent and is
    # dropped, but the rest of the record is kept.
    try:
        subfields, offset = _decode_ref_subfields(data)
    except IndexError:
        subfields, offset = [], None
    if offset is None or offset > len(data):
        logger.warning(
            "I021/REF: el contingut indicat no cap en la longitud del camp "
            "(LEN=%d); es descarta el REF d'aquest registre.",
            data[0] if data else 0,
        )
        return DataItem(item_type, [])
    return DataItem(item_type, subfields)


def _decode_ref_subfields(data: bytes) -> tuple[list[DataItemSubfield], int]:
    subfields = []

    # First octet (data[0]) is LEN, checked by the caller.

    # Second octet: Items Indicator
    items_indicator = data[1]

    offset = 2

    # Bit 8 - BPS: Barometric Pressure Setting
    if items_indicator & 0b10000000:
        value = int.from_bytes(data[offset:offset + 2], byteorder="big")

        # BPS es codifica respecte a 800 hPa (LSB = 0.1 hPa).
        bps = 800 + (value & 0x0FFF) * 0.1

        subfields.append(DataItemSubfield(pos=0,name="BPS",content=bps))

        offset += 2

    # Bit 7 - SelH: Selected Heading
    if items_indicator & 0b01000000:
        value = int.from_bytes(data[offset:offset + 2], byteorder="big")

        hrd = (value >> 11) & 0b1
        stat = (value >> 10) & 0b1
        selected_heading = (value & 0x03FF) * 0.703125

        subfields.append(DataItemSubfield(pos=1,name="SELH", content={"HRD": hrd,"STAT": stat,"SELECTED HEADING": selected_heading}))

        offset += 2

    # Bit 6 - NAV: Navigation Mode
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

    # Bit 5 - GAO: GPS Antenna Offset
    if items_indicator & 0b00010000:
        value = data[offset]

        # Bits 8/6, coded as in DO-260B: bit 8 = direction (0 left, 1 right),
        # bits 7/6 = magnitude in steps of 2 m. Left with magnitude 0 (000)
        # means no data; right with magnitude 0 (100) means 0 m.
        lateral_direction = (value >> 7) & 0b1
        lateral_magnitude = (value >> 5) & 0b11
        if lateral_direction == 0 and lateral_magnitude == 0:
            lateral, lateral_status = None, "NO DATA"
        else:
            lateral, lateral_status = lateral_magnitude * 2, "VALID"

        # Bits 5/1, coded as in DO-260B: 0 = no data, 1 = offset already
        # applied by the sensor, N >= 2 = (N - 1) * 2 m (2 m to 60 m).
        longitudinal_raw = value & 0b00011111
        if longitudinal_raw == 0:
            longitudinal, longitudinal_status = None, "NO DATA"
        elif longitudinal_raw == 1:
            longitudinal, longitudinal_status = None, "APPLIED BY SENSOR"
        else:
            longitudinal, longitudinal_status = (longitudinal_raw - 1) * 2, "VALID"

        subfields.append(DataItemSubfield(pos=3,name="GAO",content={"LATERAL DIRECTION": lateral_direction,"LATERAL": lateral,"LATERAL STATUS": lateral_status,"LONGITUDINAL": longitudinal,"LONGITUDINAL STATUS": longitudinal_status}))

        offset += 1

    # Bit 4 - SGV: Surface Ground Vector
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

        # First extension of SGV
        if fx == 1:
            extension = data[offset]

            hgt = ((extension >> 1) & 0x7F) * 2.8125
            extension_fx = extension & 0b1

            sgv_content["HGT"] = hgt
            sgv_content["Extension FX"] = extension_fx

            offset += 1

            # No further extensions are defined, but if FX=1 they are still
            # part of SGV: consume them so the next REF items stay aligned.
            while extension_fx:
                extension = data[offset]
                offset += 1
                sgv_content["UNDEFINED EXTENSIONS"] = sgv_content.get("UNDEFINED EXTENSIONS", 0) + 1
                extension_fx = extension & 0b1

        subfields.append(DataItemSubfield(pos=4, name="SGV",content=sgv_content))

    # Bit 3 - STA: Aircraft Status
    if items_indicator & 0b00000100:

        value = data[offset]

        es = (value >> 7) & 0b1
        uat = (value >> 6) & 0b1
        rce_ep = (value >> 5) & 0b1
        rce_val = (value >> 3) & 0b11  # bits 5/4
        rrl_ep = (value >> 2) & 0b1    # bit 3
        rrl_val = (value >> 1) & 0b1
        fx = value & 0b1

        sta_content = {"ES": es, "UAT": uat, "RCE_EP": rce_ep, "RCE_VAL": rce_val, "RRL_EP": rrl_ep, "RRL_VAL": rrl_val, "FX": fx }

        offset += 1

        # First extension of STA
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

            # Second extension of STA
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

                # Third extension of STA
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

                    # Fourth extension of STA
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

                        # Fifth extension of STA
                        if extension_4_fx == 1:
                            extension_5 = data[offset]

                            tao_ep = (extension_5 >> 7) & 0b1
                            tao_val = (extension_5 >> 2) & 0b11111
                            extension_5_fx = extension_5 & 0b1

                            sta_content["TAO_EP"] = tao_ep
                            sta_content["TAO_VAL"] = tao_val
                            sta_content["EXTENSION 5 FX"] = extension_5_fx

                            offset += 1

                            # No further extensions are defined, but if FX=1 they are
                            # still part of STA: consume them so TNH/MES stay aligned.
                            while extension_5_fx:
                                extension = data[offset]
                                offset += 1
                                sta_content["UNDEFINED EXTENSIONS"] = sta_content.get("UNDEFINED EXTENSIONS", 0) + 1
                                extension_5_fx = extension & 0b1

        subfields.append(DataItemSubfield(pos=5, name="STA",content=sta_content))

    # Bit 2 - TNH: True North Heading
    if items_indicator & 0b00000010:
        value = int.from_bytes(data[offset:offset + 2], byteorder="big")

        true_north_heading = value * (360.0 / (2 ** 16))

        subfields.append(DataItemSubfield(pos=6,name="TNH",content=true_north_heading))

        offset += 2

    # Bit 1 - MES: Military Extended Squitter
    if items_indicator & 0b00000001:

        # Primary Subfield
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

        # The primary subfield may continue (FX=1). No subfields are defined
        # beyond #6, so the extension octets are only consumed; their data
        # would follow subfields #1-#6 and, MES being the last REF item, is
        # simply left unread.
        while fx:
            extension = data[offset]
            offset += 1
            if extension & 0xFE:
                mes_content["UNDEFINED SUBFIELDS"] = 1
            fx = extension & 0b1

        # Subfield #1 - Mode 5 Summary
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

        # Subfield #2 - Mode 5 PIN / National Origin
        if pno_present == 1:
            value = int.from_bytes(data[offset:offset + 4],byteorder="big")

            pin = (value >> 16) & 0x3FFF
            national_origin = value & 0x07FF

            mes_content["PNO_CONTENT"] = {"PIN": pin,"NATIONAL ORIGIN": national_origin}

            offset += 4

        # Subfield #3 - Extended Mode 1 Code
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

        # Subfield #4 - X Pulse Presence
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

        # Subfield #5 - Figure of Merit
        if fom_present == 1:
            value = data[offset]

            fom = value & 0b00011111

            mes_content["FOM_CONTENT"] = {"FOM": fom}

            offset += 1

        # Subfield #6 - Mode 2 Code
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
        Identification of the radar station from which the data is received.
    """
    sac = data[0] # System Area Code (SAC): 1 octet
    sic = data[1] # System Identification Code (SIC): 1 octet
    return DataItem(item_type, [DataItemSubfield(pos=0, name="SAC", content=sac), DataItemSubfield(pos=1, name="SIC", content=sic)])

def decode_data_item_I048_140(item_type: DataItemType, data: bytes) -> DataItem:
    # Time of Day: 3 octets que formen un enter sense signe
    value = int.from_bytes(data[0:3], "big")
    # LSB = 1/128 s -> passem a segons des de mitjanit (UTC)
    absolute_time_stamping = value / 128
    return DataItem(item_type, [DataItemSubfield(pos=0, name="ABSOLUTE TIMESTAMPING", content=absolute_time_stamping)])

def decode_data_item_I048_020(item_type: DataItemType, data: bytes) -> DataItem:
    """
        Type and properties of the target report.
    """
    idx = 0
    octet = data[idx]
    idx += 1

    subfields = [
        DataItemSubfield(pos=0, name="TYP", content=(octet >> 5) & 0b111),
        DataItemSubfield(pos=1, name="SIM", content=(octet >> 4) & 0b1),
        DataItemSubfield(pos=2, name="RDP", content=(octet >> 3) & 0b1),
        DataItemSubfield(pos=3, name="SPI", content=(octet >> 2) & 0b1),
        DataItemSubfield(pos=4, name="RAB", content=(octet >> 1) & 0b1),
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
                ("FOE/FRI", (octet >> 1) & 0b11),
            )
        elif extent_index == 2:
            extent_subfields = (
                ("ADSB", (octet >> 6) & 0b11),
                ("SCN", (octet >> 4) & 0b11),
                ("PAI", (octet >> 2) & 0b11),
                ("SPARE", (octet >> 1) & 0b1),
            )
        else:
            # preserve unknown further extents as raw octet values
            extent_subfields = (("RAW_OCTET", octet),)

        subfields.extend(DataItemSubfield(pos=pos + index, name=name, content=value) for index, (name, value) in enumerate(extent_subfields))
        pos += len(extent_subfields)
        fx = octet & 0b1
        extent_index += 1

    return DataItem(item_type, subfields)

def decode_data_item_I048_040(item_type: DataItemType, data: bytes) -> DataItem:

    rho_raw = int.from_bytes(data[0:2], byteorder="big")
    theta_raw = int.from_bytes(data[2:4], byteorder="big")

    rho_nm = rho_raw / 256
    theta_deg = theta_raw * 360 / 65536

    return DataItem(item_type, [DataItemSubfield(pos=0, name="RHO", content=rho_nm), DataItemSubfield(pos=1, name="THETA", content=theta_deg)])
    
def decode_data_item_I048_070(item_type: DataItemType, data: bytes) -> DataItem:
    # Mode-3/A Code in Octal Representation
    value = int.from_bytes(data[0:2], "big")
    # Bit 16: V (0 = validat, 1 = no validat)
    v = (value >> 15) & 1
    # Bit 15: G (0 = per defecte, 1 = garbled)
    g = (value >> 14) & 1
    # Bit 14: L (0 = mode-3/A derived, 1 = not extracted)
    l = (value >> 13) & 1
    # Bits 12-1: Mode-3/A code in octal representation (12 bits)
    mode3a_code = value & 0xFFF
    # Convert to octal string representation (4 digits)
    mode3a_octal = format(mode3a_code, '04o')

    return DataItem(item_type, [
        DataItemSubfield(pos=0, name="V", content=v),
        DataItemSubfield(pos=1, name="G", content=g),
        DataItemSubfield(pos=2, name="L", content=l),
        DataItemSubfield(pos=3, name="MODE 3A", content=mode3a_octal)
    ])

def decode_data_item_I048_090(item_type: DataItemType, data: bytes) -> DataItem:
    # Flight Level: ajuntem els 2 octets en un sol numero de 16 bits
    value = int.from_bytes(data[0:2], "big")
    # Bit 16: V (0 = validat, 1 = no validat)
    v = (value >> 15) & 1
    # Bit 15: G (0 = per defecte, 1 = garbled)
    g = (value >> 14) & 1
    # Bits 14-1: Flight Level en complement a 2
    fl = value & 0x3FFF
    # Si el bit 14 es 1, el numero es negatiu
    if fl >= 0x2000:
        fl = fl - 0x4000
    # LSB = 1/4 FL
    flight_level = fl / 4
    return DataItem(item_type, [DataItemSubfield(pos=0, name="V", content=v),DataItemSubfield(pos=1, name="G", content=g),DataItemSubfield(pos=2, name="FLIGHT LEVEL", content=flight_level)])

def twos_complement(value: int, bits: int) -> int:
    # Negative values are coded in two's complement form
    if value >= 1 << (bits - 1):
        value -= 1 << bits
    return value

def decode_data_item_I048_130(item_type: DataItemType, data: bytes) -> DataItem:
    """
        Additional information on the quality of the target report.
    """
    idx = 0
    primary = data[idx]
    idx += 1

    # Primary subfield may extend into next octets (FX); no subfields are defined there
    octet = primary
    while octet & 0b1:
        octet = data[idx]
        idx += 1

    # pos = subfield number, so each subfield always gets the same CSV column.
    subfields = []

    # Subfield #1: SSR plot runlength, LSB = 360/2^13 dg
    if (primary >> 7) & 0b1:
        subfields.append((1, "SRL (deg)", data[idx] * 360 / 2**13))
        idx += 1
    # Subfield #2: Number of received replies for (M)SSR, LSB = 1
    if (primary >> 6) & 0b1:
        subfields.append((2, "SRR", data[idx]))
        idx += 1
    # Subfield #3: Amplitude of (M)SSR reply, LSB = 1 dBm (two's complement)
    if (primary >> 5) & 0b1:
        subfields.append((3, "SAM (dBm)", twos_complement(data[idx], 8)))
        idx += 1
    # Subfield #4: Primary plot runlength, LSB = 360/2^13 dg
    if (primary >> 4) & 0b1:
        subfields.append((4, "PRL (deg)", data[idx] * 360 / 2**13))
        idx += 1
    # Subfield #5: Amplitude of primary plot, LSB = 1 dBm (two's complement)
    if (primary >> 3) & 0b1:
        subfields.append((5, "PAM (dBm)", twos_complement(data[idx], 8)))
        idx += 1
    # Subfield #6: Difference in range between PSR and SSR plot, LSB = 1/256 NM (two's complement)
    if (primary >> 2) & 0b1:
        subfields.append((6, "RPD (NM)", twos_complement(data[idx], 8) / 256))
        idx += 1
    # Subfield #7: Difference in azimuth between PSR and SSR plot, LSB = 360/2^14 dg (two's complement)
    if (primary >> 1) & 0b1:
        subfields.append((7, "APD (deg)", twos_complement(data[idx], 8) * 360 / 2**14))
        idx += 1

    return DataItem(item_type, [DataItemSubfield(pos=pos, name=name, content=value) for pos, name, value in subfields])

def decode_data_item_I048_220(item_type: DataItemType, data: bytes) -> DataItem:
    # 24-bit ICAO address, shown in hexadecimal like I021/080.
    aircraft_address = int.from_bytes(data[0:3],byteorder="big")

    return DataItem(item_type,[DataItemSubfield(pos=0, name="AIRCRAFT ADDRESS", content=f"{aircraft_address:06X}")])


def decode_data_item_I048_240(item_type: DataItemType, data: bytes) -> DataItem:
    value = int.from_bytes(data[0:6], "big")
    characters = "".join(IA5_6BIT_CHARACTERS[(value >> shift) & 0b111111] for shift in range(42, -1, -6))
    aircraft_id = characters.rstrip(" ")

    return DataItem(item_type,[DataItemSubfield(pos=0, name="AIRCRAFT IDENTIFICATION", content=aircraft_id)])

def decode_bds_40(bds_data: int) -> list[DataItemSubfield]:
    subfields = []

    # Bits numerats 1..56 des del MSB: el bit n està a la posició 56 - n.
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

    # Sense el bit d'estat, el valor no és vàlid (None), com a BDS 5,0 i 6,0.
    mcp_fcu_alt_ft = _bds_value(mcp_fcu_alt_status, mcp_fcu_alt_raw * 16)
    fms_alt_ft = _bds_value(fms_alt_status, fms_alt_raw * 16)
    baro_pressure_mb = _bds_value(
        baro_pressure_status, 800 + baro_pressure_raw * 0.1
    )

    target_alt_source_map = {0: "UNKNOWN", 1: "AIRCRAFT ALTITUDE", 2: "FCU/MCP SELECTED", 3: "FMS SELECTED"}

    # Each status goes right before the value it qualifies (contiguous CSV columns).
    return _bds_subfields((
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


def _bds_subfields(values: tuple[tuple[str, Any], ...]) -> list[DataItemSubfield]:
    # pos = index inside the register; I048/250 adds a per-register offset so
    # every BDS field always gets the same CSV column, in this order.
    return [
        DataItemSubfield(pos=index, name=name, content=value)
        for index, (name, value) in enumerate(values)
    ]

def _bds_field(bds_data: int, first_bit: int, last_bit: int) -> int:
    # Bits of the 56-bit MB field, numbered 1..56 from the MSB (ICAO Doc 9871).
    return (bds_data >> (56 - last_bit)) & ((1 << (last_bit - first_bit + 1)) - 1)


def _bds_signed_field(bds_data: int, sign_bit: int, last_bit: int) -> int:
    # Sign bit followed by the magnitude, coded together in two's complement
    # (Doc 9871 §A.2.2.2).
    return twos_complement(
        _bds_field(bds_data, sign_bit, last_bit), last_bit - sign_bit + 1
    )


def _bds_value(status: int, value: float) -> float | None:
    # STATUS = 0 means the parameter is not available.
    return value if status else None


def decode_bds_50(bds_data: int) -> list[DataItemSubfield]:
    # BDS 5,0 - Track and turn report (Doc 9871 Table A-2-80).
    roll_angle_status = _bds_field(bds_data, 1, 1)
    roll_angle_raw = _bds_signed_field(bds_data, 2, 11)

    track_angle_status = _bds_field(bds_data, 12, 12)
    track_angle_raw = _bds_signed_field(bds_data, 13, 23)

    ground_speed_status = _bds_field(bds_data, 24, 24)
    ground_speed_raw = _bds_field(bds_data, 25, 34)

    track_rate_status = _bds_field(bds_data, 35, 35)
    track_rate_raw = _bds_signed_field(bds_data, 36, 45)

    true_airspeed_status = _bds_field(bds_data, 46, 46)
    true_airspeed_raw = _bds_field(bds_data, 47, 56)

    roll_angle_deg = _bds_value(roll_angle_status, roll_angle_raw * (45 / 256))
    # Coded in two's complement, range [-180, +180) (e.g. 315 = -45).
    track_angle_deg = _bds_value(track_angle_status, track_angle_raw * (90 / 512))
    ground_speed_kt = _bds_value(ground_speed_status, ground_speed_raw * 2)
    track_rate_degs = _bds_value(track_rate_status, track_rate_raw * (8 / 256))
    true_airspeed_kt = _bds_value(true_airspeed_status, true_airspeed_raw * 2)

    return _bds_subfields((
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
    # BDS 6,0 - Heading and speed report (Doc 9871 Table A-2-96).
    heading_status = _bds_field(bds_data, 1, 1)
    heading_raw = _bds_signed_field(bds_data, 2, 12)

    ias_status = _bds_field(bds_data, 13, 13)
    ias_raw = _bds_field(bds_data, 14, 23)

    mach_status = _bds_field(bds_data, 24, 24)
    mach_raw = _bds_field(bds_data, 25, 34)

    baro_alt_rate_status = _bds_field(bds_data, 35, 35)
    baro_alt_rate_raw = _bds_signed_field(bds_data, 36, 45)

    inertial_vert_vel_status = _bds_field(bds_data, 46, 46)
    inertial_vert_vel_raw = _bds_signed_field(bds_data, 47, 56)

    # Coded in two's complement, range [-180, +180) (e.g. 315 = -45).
    heading_deg = _bds_value(heading_status, heading_raw * (90 / 512))
    ias_kt = _bds_value(ias_status, ias_raw)
    mach_val = _bds_value(mach_status, mach_raw * (2.048 / 512))
    baro_alt_rate_ftmin = _bds_value(baro_alt_rate_status, baro_alt_rate_raw * 32)
    inertial_vert_vel_ftmin = _bds_value(
        inertial_vert_vel_status, inertial_vert_vel_raw * 32
    )

    return _bds_subfields((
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
            else:  # bds1 == 6
                bds_subfields = decode_bds_60(bds_data)

            # Fixed column per field: BDS 4,0 -> 400+, 5,0 -> 500+, 6,0 -> 600+.
            for subfield in bds_subfields:
                subfield.pos += bds1 * 100
                subfields.append(subfield)

        offset += 8

    return DataItem(item_type, subfields)

def decode_data_item_I048_161(item_type: DataItemType, data: bytes) -> DataItem:
    value = int.from_bytes(data[0:2],byteorder="big")

    track_number = value & 0x0FFF

    return DataItem(item_type,[DataItemSubfield(pos=0, name="TRACK NUMBER", content=track_number)])

def decode_data_item_I048_200(item_type: DataItemType, data: bytes) -> DataItem:
    groundspeed_raw = int.from_bytes(data[0:2], byteorder="big")
    heading_raw = int.from_bytes(data[2:4], byteorder="big")

    # Calculated Groundspeed: LSB = 2^-14 NM/s ≈ 0.22 kt; shown in kt
    groundspeed_kt = groundspeed_raw / 16384.0 * 3600

    # Calculated Heading: LSB = 360°/2^16 ≈ 0.0055°
    heading_deg = heading_raw * 360.0 / 65536.0

    return DataItem(item_type, [DataItemSubfield(pos=0, name="CALCULATED GROUNDSPEED (kt)", content=groundspeed_kt),DataItemSubfield(pos=1, name="CALCULATED HEADING (deg)", content=heading_deg)])

def decode_data_item_I048_170(item_type: DataItemType, data: bytes) -> DataItem:
    """
        Status of monoradar track (PSR and/or SSR updated).
    """

    idx = 0
    octet = data[idx]
    idx += 1

    subfields = [
        DataItemSubfield(pos=0, name="CNF", content=(octet >> 7) & 0b1),
        DataItemSubfield(pos=1, name="RAD", content=(octet >> 5) & 0b11),
        DataItemSubfield(pos=2, name="DOU", content=(octet >> 4) & 0b1),
        DataItemSubfield(pos=3, name="MAH", content=(octet >> 3) & 0b1),
        DataItemSubfield(pos=4, name="CDM", content=(octet >> 1) & 0b11),
    ]
    fx = octet & 0b1
    pos = len(subfields)

    extent_index = 1
    while fx == 1:
        octet = data[idx]
        idx += 1

        if extent_index == 1:
            # bits 4/2 spare
            extent_subfields = (
                ("TRE", (octet >> 7) & 0b1),
                ("GHO", (octet >> 6) & 0b1),
                ("SUP", (octet >> 5) & 0b1),
                ("TCC", (octet >> 4) & 0b1),
            )
        else:
            # preserve unknown further extents as raw octet values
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
    for field in record.fields:
        if field.item.item_type.value == item_type:
            return {subfield.name: subfield.content for subfield in field.item.content}
    return None


def is_inside_region(latitude: float, longitude: float) -> bool:
    return 40.9 < latitude < 41.7 and 1.5 < longitude < 2.6


def is_cat048_aircraft_report(report_type: object) -> bool:
    return isinstance(report_type, int) and 1 <= report_type <= 7


CAT048_FIXED_TRANSPONDER_MODE_3A = "7777"


def is_cat048_fixed_transponder_report(
    report_origin: object, mode_3a: object = None
) -> bool:
    # The field monitor (fixed transponder) may come with RAB = 1 in I048/020,
    # but the BCN radar data flags it with RAB = 0 and the reserved Mode 3/A
    # code 7777 (I048/070), so either of the two identifies it.
    return report_origin == 1 or mode_3a == CAT048_FIXED_TRANSPONDER_MODE_3A


def is_cat048_mode_s_report(report_type: object) -> bool:
    return isinstance(report_type, int) and 4 <= report_type <= 7


RADAR_BCN_LATITUDE = 41 + 18 / 60 + 2.5284 / 3600
RADAR_BCN_LONGITUDE = 2 + 6 / 60 + 7.4095 / 3600
RADAR_BCN_ALTITUDE_METERS = 2.007 + 25.25
EARTH_RADIUS_METERS = 6_371_000  # Rt indicated by the course slides

# WGS-84 ellipsoid, as in the EUROCONTROL GeoUtils.cs (A, B, E2).
WGS84_A = 6378137.0
WGS84_B = 6356752.3142
WGS84_E2 = 0.00669437999013
_GEO_ALMOST_ZERO = 1e-10
_GEO_REQUIRED_PRECISION = 1e-8


def _radar_bcn_geocentric_frame() -> tuple[float, tuple, tuple]:
    # Constants of the BCN radar used by every conversion (GeoUtils:
    # CalculateEarthRadius, CalculateTranslationMatrix, CalculateRotationMatrix).
    lat = math.radians(RADAR_BCN_LATITUDE)
    lon = math.radians(RADAR_BCN_LONGITUDE)
    h = RADAR_BCN_ALTITUDE_METERS
    sin_lat, cos_lat = math.sin(lat), math.cos(lat)
    sin_lon, cos_lon = math.sin(lon), math.cos(lon)
    # Earth radius for CalculateElevation: the course specifies Rt = 6371 km
    # (GeoUtils.CalculateEarthRadius would use the meridian radius of curvature).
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


_RADAR_BCN_EARTH_RADIUS, _RADAR_BCN_TRANSLATION, _RADAR_BCN_ROTATION = (
    _radar_bcn_geocentric_frame()
)


def _geocentric_to_geodesic(
    x: float, y: float, z: float
) -> tuple[float, float, float]:
    # GeoUtils.change_geocentric2geodesic: returns (lat rad, lon rad, h m).
    if abs(x) < _GEO_ALMOST_ZERO and abs(y) < _GEO_ALMOST_ZERO:
        if abs(z) < _GEO_ALMOST_ZERO:
            latitude = math.pi / 2.0
        else:
            latitude = (math.pi / 2.0) * ((z / abs(z)) + 0.5)
        return latitude, 0.0, abs(z) - WGS84_B

    d_xy = math.sqrt(x * x + y * y)
    latitude = math.atan(
        (z / d_xy) / (1 - (WGS84_A * WGS84_E2) / math.sqrt(d_xy * d_xy + z * z))
    )
    nu = WGS84_A / math.sqrt(1 - WGS84_E2 * math.sin(latitude) ** 2)
    height = d_xy / math.cos(latitude) - nu

    latitude_over = -0.1 if latitude >= 0 else 0.1
    loop_count = 0
    while (
        abs(latitude - latitude_over) > _GEO_REQUIRED_PRECISION
        and loop_count < 50
    ):
        loop_count += 1
        latitude_over = latitude
        latitude = math.atan(
            (z * (1 + height / nu)) / (d_xy * ((1 - WGS84_E2) + height / nu))
        )
        nu = WGS84_A / math.sqrt(1 - WGS84_E2 * math.sin(latitude) ** 2)
        height = d_xy / math.cos(latitude) - nu
    return latitude, math.atan2(y, x), height


def cat048_polar_to_wgs84_with_height(
    rho_nm: float,
    theta_degrees: float,
    altitude_ft: float | None = None,
) -> tuple[float, float, float] | None:
    """Convert a CAT048 polar position (I048/040) to WGS-84 (lat, lon deg, h m).

    Follows the EUROCONTROL GeoUtils.cs chain:
    radar spherical (CalculateElevation) -> radar cartesian (SR7)
    -> geocentric (SR10) -> geodesic (SR18).
    Without a valid target altitude, assumes it is at the radar antenna height.
    """
    if (
        not math.isfinite(rho_nm)
        or rho_nm < 0
        or not math.isfinite(theta_degrees)
        or (altitude_ft is not None and not math.isfinite(altitude_ft))
    ):
        return None

    rho = rho_nm * 1852.0
    target_height = (
        RADAR_BCN_ALTITUDE_METERS if altitude_ft is None else altitude_ft * 0.3048
    )
    radar_height = RADAR_BCN_ALTITUDE_METERS
    earth_radius = _RADAR_BCN_EARTH_RADIUS

    # GeoUtils.CalculateElevation
    if rho < _GEO_ALMOST_ZERO:
        elevation = 0.0
    else:
        sine = (
            2 * earth_radius * (target_height - radar_height)
            + target_height * target_height
            - radar_height * radar_height
            - rho * rho
        ) / (2 * rho * (earth_radius + radar_height))
        elevation = math.asin(sine) if -1.0 < sine < 1.0 else math.pi / 2.0

    # GeoUtils.change_radar_spherical2radar_cartesian
    azimuth = math.radians(theta_degrees)
    local = (
        rho * math.cos(elevation) * math.sin(azimuth),
        rho * math.cos(elevation) * math.cos(azimuth),
        rho * math.sin(elevation),
    )

    # GeoUtils.change_radar_cartesian2geocentric: R^T * local + T
    rotation = _RADAR_BCN_ROTATION
    translation = _RADAR_BCN_TRANSLATION
    x, y, z = (
        rotation[0][i] * local[0]
        + rotation[1][i] * local[1]
        + rotation[2][i] * local[2]
        + translation[i]
        for i in range(3)
    )

    latitude, longitude, height = _geocentric_to_geodesic(x, y, z)
    return math.degrees(latitude), math.degrees(longitude), height


def cat048_polar_to_wgs84(
    rho_nm: float,
    theta_degrees: float,
    altitude_ft: float | None = None,
) -> tuple[float, float] | None:
    """Same as cat048_polar_to_wgs84_with_height, returning only (lat, lon)."""
    result = cat048_polar_to_wgs84_with_height(rho_nm, theta_degrees, altitude_ft)
    if result is None:
        return None
    return result[0], result[1]


def _cat048_position(
    items: dict[DataItemType, DataItem],
) -> tuple[float, float] | None:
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
        altitude_values = {
            field.name: field.content for field in altitude.content
        }
        flight_level = altitude_values.get("FLIGHT LEVEL")
        if (
            altitude_values.get("V") == 0
            and altitude_values.get("G") == 0
            and isinstance(flight_level, (int, float))
        ):
            altitude_ft = flight_level * 100

    return cat048_polar_to_wgs84(rho, theta, altitude_ft)


CAT021_REGION_IDENTITY_ITEMS = frozenset(
    {
        DataItemType.I021_080,
        DataItemType.I021_131,
        DataItemType.I021_170,
    }
)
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


def _region_aircraft_id(
    category: CategoryMessage,
    items: dict[DataItemType, DataItem],
) -> str | None:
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

    address = (
        next(
            (field.content for field in address_item.content if field.name == address_name),
            None,
        )
        if address_item is not None
        else None
    )
    if isinstance(address, str) and address:
        return f"icao:{address.upper()}"

    callsign = (
        next(
            (field.content for field in callsign_item.content if field.name == callsign_name),
            None,
        )
        if callsign_item is not None
        else None
    )
    if isinstance(callsign, str) and callsign.strip():
        return f"callsign:{callsign.strip().upper()}"
    if category == CategoryMessage.CAT048:
        track_number_item = items.get(DataItemType.I048_161)
        source_item = items.get(DataItemType.I048_010)
        track_number = (
            next(
                (
                    field.content
                    for field in track_number_item.content
                    if field.name == "TRACK NUMBER"
                ),
                None,
            )
            if track_number_item is not None
            else None
        )
        source_values = (
            {field.name: field.content for field in source_item.content}
            if source_item is not None
            else {}
        )
        sac = source_values.get("SAC")
        sic = source_values.get("SIC")
        if (
            isinstance(track_number, int)
            and isinstance(sac, int)
            and isinstance(sic, int)
        ):
            return f"cat048:{sac:03d}:{sic:03d}:{track_number}"
    return None


def calculate_qnh_corrected_altitude(
    category: CategoryMessage,
    record: DataRecord,
    qnh_hpa_override: float | None = None,
) -> float | None:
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

        # No aplicar la correcció si el flight level no és vàlid o és garbled.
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
    return (
        qnh_hpa is not None
        and math.isfinite(qnh_hpa)
        and STANDARD_QNH_MIN_HPA <= qnh_hpa <= STANDARD_QNH_MAX_HPA
    )


TRANSITION_ALTITUDE_FT = 6000

# Where the corrected altitude is added: next to the flight level it corrects.
CORRECTED_ALTITUDE_SUBFIELDS = {
    CategoryMessage.CAT021: (DataItemType.I021_145, 1, "CORRECTED ALTITUDE (ft)"),
    CategoryMessage.CAT048: (DataItemType.I048_090, 3, "MODE C CORRECTED (ft)"),
}


def _record_qnh_hpa(category: CategoryMessage, items: dict[DataItemType, DataItem]) -> float | None:
    if category is CategoryMessage.CAT021:
        item, name = items.get(DataItemType.I021_REF), "BPS"
    else:
        item, name = items.get(DataItemType.I048_250), "BAROMETRIC PRESSURE (mb)"
    if item is None:
        return None
    value = next((s.content for s in item.content if s.name == name), None)
    return value if isinstance(value, (int, float)) and math.isfinite(value) else None


def add_corrected_altitudes(messages: list[AsterixMessage]) -> None:
    # QNH correction of the Mode C / flight level (project statement):
    #   real altitude = Mode C + (QNH - 1013.25) * 30 ft, only below the
    #   transition altitude (6000 ft); 1013-1013.5 hPa counts as standard.
    # The BP is not in every record (CAT048: only with BDS 4,0), so the last BP
    # of each aircraft is reused. If the aircraft switches to standard before
    # 6000 ft, the previous (local) BP keeps being used until 6000 ft.
    # Messages must be in file order. None (N/D) when no BP is known yet.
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
            valid = isinstance(flight_level, (int, float)) and (
                message.category is not CategoryMessage.CAT048
                or (values.get("V") == 0 and values.get("G") == 0)
            )
            if valid:
                aircraft_id = _region_aircraft_id(message.category, items)
                key = (message.category, aircraft_id) if aircraft_id else None
                qnh = _record_qnh_hpa(message.category, items)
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
                    corrected = (
                        altitude_ft + (local_qnh - STANDARD_QNH_HPA) * 30
                        if local_qnh is not None
                        else altitude_ft
                    )
            if corrected is not None:
                corrected = round(corrected, 2)
            altitude_item.content.append(DataItemSubfield(pos=pos, name=name, content=corrected))

######################  Item decoder lookup

# The CAT021 decoders also receive their item type, bound here with partial so
# every decoder can be called as decoder(data).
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

ITEM_DECODERS = {
    CategoryMessage.CAT021: CAT021_ITEM_DECODERS,
    CategoryMessage.CAT048: CAT048_ITEM_DECODERS,
}


if __name__ == "__main__":
    start_time =  time.perf_counter()
    run_app()
    end_time =  time.perf_counter()
    logger.info("Temps d'execució: %.3f segons", end_time - start_time)