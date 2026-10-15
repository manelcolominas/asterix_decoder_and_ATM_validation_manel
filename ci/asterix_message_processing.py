import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from main import run_app, AsterixMessage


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

if __name__ == "__main__":
    asterix_messages = run_app()
    filtered_messages = filter_asterix_messages_by_coordinates(asterix_messages)

    print(f"Mensajes originales: {len(asterix_messages)}")
    print(f"Mensajes dentro del área: {len(filtered_messages)}")