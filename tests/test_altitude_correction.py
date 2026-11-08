import unittest

from main import (
    AsterixMessage,
    CategoryMessage,
    DataField,
    DataFieldType,
    DataItem,
    DataItemSubfield,
    DataItemType,
    DataRecord,
    calculate_qnh_corrected_altitude,
)
from ui.flight import build_flights


def make_item(item_type: DataItemType, **values: object) -> DataField:
    subfields = [
        DataItemSubfield(pos, name, value)
        for pos, (name, value) in enumerate(values.items())
    ]
    return DataField(DataItem(item_type, subfields), DataFieldType.FIXED)


def make_cat021_record(flight_level: float, qnh_hpa: float) -> DataRecord:
    return DataRecord(
        fspec=[],
        fields=[
            make_item(DataItemType.I021_080, **{"TARGET ADDRESS": "ABC123"}),
            make_item(DataItemType.I021_145, **{"FLIGHT LEVEL": flight_level}),
            make_item(DataItemType.I021_REF, BPS=qnh_hpa),
            make_item(
                DataItemType.I021_131,
                LATITUDE=41.0,
                LONGITUDE=2.0,
            ),
        ],
    )


class TestAltitudeCorrection(unittest.TestCase):
    def test_standard_pressure_range_is_not_corrected(self) -> None:
        for qnh_hpa in (1013.0, 1013.25, 1013.5):
            with self.subTest(qnh_hpa=qnh_hpa):
                record = make_cat021_record(55, qnh_hpa)
                self.assertEqual(
                    calculate_qnh_corrected_altitude(
                        CategoryMessage.CAT021, record
                    ),
                    5500,
                )

    def test_nonstandard_pressure_corrects_only_below_6000_ft(self) -> None:
        below_threshold = make_cat021_record(55, 1012.99)
        at_threshold = make_cat021_record(60, 1000)

        self.assertAlmostEqual(
            calculate_qnh_corrected_altitude(
                CategoryMessage.CAT021, below_threshold
            ),
            5492.2,
        )
        self.assertEqual(
            calculate_qnh_corrected_altitude(
                CategoryMessage.CAT021, at_threshold
            ),
            6000,
        )

    def test_previous_qnh_is_used_after_pressure_switches_to_standard(self) -> None:
        records = [
            make_cat021_record(65, 1000),
            make_cat021_record(55, 1013.25),
            make_cat021_record(54, 1013.25),
        ]
        message = AsterixMessage(CategoryMessage.CAT021, 0, records)

        flights = build_flights([message])

        self.assertEqual(len(flights), 1)
        self.assertEqual(
            [point.altitude for point in flights[0].history],
            [6500, 5102.5, 5002.5],
        )

    def test_previous_qnh_is_cleared_after_climbing_through_6000_ft(self) -> None:
        records = [
            make_cat021_record(65, 1000),
            make_cat021_record(55, 1013.25),
            make_cat021_record(60, 1013.25),
            make_cat021_record(55, 1013.25),
        ]
        message = AsterixMessage(CategoryMessage.CAT021, 0, records)

        flights = build_flights([message])

        self.assertEqual(len(flights), 1)
        self.assertEqual(
            [point.altitude for point in flights[0].history],
            [6500, 5102.5, 6000, 5500],
        )


if __name__ == "__main__":
    unittest.main()
