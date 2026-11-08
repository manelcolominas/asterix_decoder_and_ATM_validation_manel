import csv
import tempfile
import unittest
from pathlib import Path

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
    export_asterix_messages_csv,
    filter_messages_on_ground,
    get_asterix_csv_columns,
    get_asterix_csv_header_rows,
)
from ui.flight import build_flights


def make_item(item_type: DataItemType, **values: object) -> DataField:
    subfields = [
        DataItemSubfield(pos, name, value)
        for pos, (name, value) in enumerate(values.items())
    ]
    return DataField(DataItem(item_type, subfields), DataFieldType.FIXED)


def make_cat021_record(
    flight_level: float, qnh_hpa: float, ground: bool = False
) -> DataRecord:
    gbs_fields = (
        [
            make_item(
                DataItemType.I021_040,
                **{"GBS": int(ground)},
            )
        ]
        if ground
        else []
    )
    return DataRecord(
        fspec=[],
        fields=[
            make_item(DataItemType.I021_080, **{"TARGET ADDRESS": "ABC123"}),
            *gbs_fields,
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


class TestGroundReportFiltering(unittest.TestCase):
    def test_ground_records_are_removed_but_airborne_records_are_kept(self) -> None:
        ground_message = AsterixMessage(
            CategoryMessage.CAT021,
            0,
            [make_cat021_record(10, 1013.25, ground=True)],
        )
        airborne_message = AsterixMessage(
            CategoryMessage.CAT021,
            0,
            [make_cat021_record(10, 1013.25)],
        )

        filtered = filter_messages_on_ground(
            [ground_message, airborne_message]
        )

        self.assertEqual(len(filtered), 1)
        self.assertIs(filtered[0], airborne_message)

    def test_csv_export_omits_ground_messages(self) -> None:
        messages = [
            AsterixMessage(
                CategoryMessage.CAT021,
                0,
                [make_cat021_record(10, 1013.25, ground=True)],
            ),
            AsterixMessage(
                CategoryMessage.CAT021,
                0,
                [make_cat021_record(20, 1013.25)],
            ),
        ]
        columns = get_asterix_csv_columns(messages)

        with tempfile.TemporaryDirectory() as directory:
            csv_path = Path(directory) / "reports.csv"
            export_asterix_messages_csv(messages, csv_path, columns)
            with csv_path.open(encoding="utf-8-sig", newline="") as csv_file:
                rows = list(csv.reader(csv_file, delimiter=";"))

        self.assertEqual(
            len(rows) - len(get_asterix_csv_header_rows(columns)),
            1,
        )


if __name__ == "__main__":
    unittest.main()
