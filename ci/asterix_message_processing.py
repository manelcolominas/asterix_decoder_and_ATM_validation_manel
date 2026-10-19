import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from main import run_app, AsterixMessage, DataRecord, CategoryMessage


def filter_asterix_messages_by_coordinates(messages: list[AsterixMessage]) -> list[AsterixMessage]:
    """Filtra mensajes con algún registro dentro del área indicada.

    Límites estrictos: 40.9 <latitud < 41.7 y 1.5 < longitud < 2.6.
    Devuelve los mensajes originales completos, sin modificarlos.
    Omite registros sin coordenadas geográficas.
    """
    filtered_messages = []

    for message in messages:
        for record in message.records:
            position_items = {
                field.item.item_type: field.item
                for field in record.fields
                if field.item.item_type in ("I021/131", "I021/130")
            }

            # Prioriza la posición de mayor resolución.
            position = position_items.get("I021/131")
            if position is None:
                position = position_items.get("I021/130")
            if position is None:
                continue

            coordinates = {
                subfield.name: subfield.content
                for subfield in position.content
            }
            latitude = coordinates.get("Latitude")
            longitude = coordinates.get("Longitude")

            if latitude is None or longitude is None:
                continue

            if 40.9 < latitude < 41.7 and 1.5 < longitude < 2.6:
                filtered_messages.append(message)
                break

    return filtered_messages

def get_item_values(record: DataRecord, item_type: str) -> dict[str, Any] | None:
    for field in record.fields:
        if field.item.item_type.value == item_type:
            return {subfield.name: subfield.content for subfield in field.item.content}
    return None

def calculate_qnh_corrected_altitude(category: CategoryMessage,record: DataRecord) -> float | None:
    if category == CategoryMessage.CAT021:
        altitude_data = get_item_values(record, "I021/145")
        pressure_data = get_item_values(record, "I021/REF")

        if altitude_data is None or pressure_data is None:
            return None

        flight_level = altitude_data.get("Flight Level")
        qnh_hpa = pressure_data.get("BPS")

    elif category == CategoryMessage.CAT048:
        altitude_data = get_item_values(record, "I048/090")
        pressure_data = get_item_values(record, "I048/250")

        if altitude_data is None or pressure_data is None:
            return None

        # No aplicar la correcció si el flight level no és vàlid o és garbled.
        if altitude_data.get("V") != 0 or altitude_data.get("G") != 0:
            return None

        flight_level = altitude_data.get("Flight Level")
        qnh_hpa = pressure_data.get("Barometric Pressure (mb)")

    else:
        return None

    if not isinstance(flight_level, (int, float)):
        return None
    if not isinstance(qnh_hpa, (int, float)):
        return None

    pressure_altitude_ft = flight_level * 100
    return pressure_altitude_ft + (qnh_hpa - 1013.25) * 27


if __name__ == "__main__":
    asterix_messages = run_app()
    filtered_messages = filter_asterix_messages_by_coordinates(asterix_messages)

    print(f"Mensajes originales: {len(asterix_messages)}")
    print(f"Mensajes dentro del área: {len(filtered_messages)}")