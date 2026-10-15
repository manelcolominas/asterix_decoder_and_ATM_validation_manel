"""Filtros para mensajes ASTERIX decodificados."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from main import AsterixMessage


def filter_asterix_messages_by_coordinates(
    messages: Iterable[AsterixMessage],
) -> list[AsterixMessage]:
    """Conserva mensajes con algun registro dentro del area indicada.

    Los limites son estrictos: 40.9 < latitud < 41.7 y
    1.5 < longitud < 2.6, en grados decimales WGS-84.
    Lee los campos Latitude y Longitude de I021/131 o I021/130,
    dando prioridad a I021/131 (mayor resolucion).

    Omite registros sin ambas coordenadas, incluidos los CAT048 sin
    conversion previa a coordenadas geograficas. Devuelve los mensajes
    originales completos, sin modificarlos; un mensaje puede contener
    otros registros fuera del area.
    """
    filtered_messages = []
    for message in messages:
        for record in message.records:
            position_items = {
                field.item.item_type: field.item
                for field in record.fields
                if field.item.item_type in ("I021/131", "I021/130")
            }
            position = position_items.get("I021/131")
            if position is None:
                position = position_items.get("I021/130")
            if position is None:
                continue

            coordinates = {
                subfield.name: subfield.content for subfield in position.content
            }
            latitude = coordinates.get("Latitude")
            longitude = coordinates.get("Longitude")
            if latitude is None or longitude is None:
                continue
            if 40.9 < latitude < 41.7 and 1.5 < longitude < 2.6:
                filtered_messages.append(message)
                break

    return filtered_messages
