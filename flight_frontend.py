from __future__ import annotations

import math
from html import escape

import folium
import streamlit as st

import os
import subprocess
import sys
from pathlib import Path

from ci.fligth import Flight, TrackPoint, build_flights
from main import run_app
from ci.asterix_message_processing import filter_asterix_messages_by_coordinates


@st.cache_data(show_spinner="Descodificant les dades ASTERIX...")
def load_flights() -> list[Flight]:
    messages = run_app()
    filtered_messages = filter_asterix_messages_by_coordinates(messages)
    return build_flights(filtered_messages)


def valid_history(flight: Flight) -> list[TrackPoint]:
    return [
        point
        for point in flight.history
        if math.isfinite(point.latitude)
        and math.isfinite(point.longitude)
        and -90 <= point.latitude <= 90
        and -180 <= point.longitude <= 180
    ]


def flight_label(flight: Flight) -> str:
    return f"{flight.callsign or 'Sense indicatiu'} · {flight.track_id}"


def main() -> None:
    st.set_page_config(
        page_title="Seguiment de vols ASTERIX",
        page_icon="✈️",
        layout="wide",
    )
    st.title("Seguiment de vols ASTERIX")
    st.caption("Visualització dels vols i les trajectòries disponibles a les dades.")

    flights = load_flights()
    flights_with_history = []
    for flight in flights:
        points = valid_history(flight)
        if points:
            flights_with_history.append((flight, points))
    flights_with_history.sort(
        key=lambda item: (
            item[0].last_seen is not None,
            item[0].last_seen if item[0].last_seen is not None else 0,
        ),
        reverse=True,
    )
    flight_by_id = {
        flight.track_id: (flight, points)
        for flight, points in flights_with_history
    }
    default_ids = [
        flight.track_id
        for flight, _ in flights_with_history[:10]
    ]

    with st.sidebar:
        st.header("Vols")
        st.metric("Vols amb posició", len(flights_with_history))
        st.caption("Es mostren inicialment els 10 vols més recents.")
        selected_ids = st.multiselect(
            "Mostra trajectòries",
            options=list(flight_by_id),
            default=default_ids,
            format_func=lambda track_id: flight_label(flight_by_id[track_id][0]),
        )

    selected_flights = [flight_by_id[track_id] for track_id in selected_ids]
    point_count = sum(len(points) for _, points in selected_flights)
    metric_columns = st.columns(3)
    metric_columns[0].metric("Vols descodificats", len(flights))
    metric_columns[1].metric("Vols al mapa", len(selected_flights))
    metric_columns[2].metric("Punts de trajectòria", point_count)

    if not selected_flights:
        st.info("No hi ha vols seleccionats amb posicions geogràfiques per mostrar.")
        return

    all_points = [
        point
        for _, points in selected_flights
        for point in points
    ]
    center = [
        sum(point.latitude for point in all_points) / len(all_points),
        sum(point.longitude for point in all_points) / len(all_points),
    ]
    flight_map = folium.Map(
        location=center,
        zoom_start=7,
        control_scale=True,
        tiles="OpenStreetMap",
    )
    colors = [
        "#00a6a6",
        "#e76f51",
        "#457b9d",
        "#9b5de5",
        "#f4a261",
        "#2a9d8f",
        "#e63946",
        "#6c757d",
    ]

    for index, (flight, points) in enumerate(selected_flights):
        color = colors[index % len(colors)]
        coordinates = [(point.latitude, point.longitude) for point in points]
        label = flight_label(flight)

        if len(coordinates) > 1:
            folium.PolyLine(
                coordinates,
                color=color,
                weight=3,
                opacity=0.85,
                tooltip=label,
            ).add_to(flight_map)

        current = flight.position
        if current is not None and math.isfinite(current.latitude) and math.isfinite(current.longitude):
            current_coordinates = (current.latitude, current.longitude)
        else:
            current_coordinates = coordinates[-1]

        altitude = (
            f"<br>Altitud: {current.altitude:.0f} ft"
            if current is not None and current.altitude is not None
            else ""
        )
        popup = (
            f"<strong>{escape(flight.callsign or 'Sense indicatiu')}</strong>"
            f"<br>{escape(flight.track_id)}{altitude}"
        )
        folium.CircleMarker(
            location=current_coordinates,
            radius=7,
            color=color,
            fill=True,
            fill_color=color,
            fill_opacity=0.9,
            tooltip=label,
            popup=folium.Popup(popup, max_width=300),
        ).add_to(flight_map)

    latitudes = [point.latitude for point in all_points]
    longitudes = [point.longitude for point in all_points]
    flight_map.fit_bounds(
        [
            [min(latitudes), min(longitudes)],
            [max(latitudes), max(longitudes)],
        ],
        padding=(24, 24),
    )

    st.components.v1.html(
        flight_map._repr_html_(),
        height=680,
        scrolling=False,
    )


if __name__ == "__main__":
    if os.environ.get("FLIGHT_FRONTEND_STREAMLIT") == "1":
        main()
    else:
        env = os.environ.copy()
        env["FLIGHT_FRONTEND_STREAMLIT"] = "1"

        subprocess.run(
            [
                sys.executable,
                "-m",
                "streamlit",
                "run",
                str(Path(__file__).resolve()),
                "--server.headless=false",
            ],
            env=env,
            check=True,
        )