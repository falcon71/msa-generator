from msagen import smoke


def test_scenarios_declared():
    assert [s.name for s in smoke.RESOLUTION_SECTORS] == [
        "Mont Blanc", "Everest", "Aconcagua", "Colorado Rockies", "Denali",
    ]
    assert [(s.lat, s.lon) for s in smoke.RESOLUTION_SECTORS] == [
        (45, 6), (27, 86), (-33, -70), (39, -106), (63, -152),
    ]
    assert smoke.CHECK_SECTORS == {
        "Dubai": (25, 55),
        "Horns Rev": (55, 7),
        "open water": (0, -30),
        "GLO-30 gap": (40, 44),
        "reduced width": (70, 20),
        "antimeridian east": (65, -180),
        "antimeridian west": (65, 179),
    }
    assert smoke.END_TO_END_REGION == (45, 50, 5, 10)
    assert smoke.EXTRACT_URLS == (
        "https://download.geofabrik.de/asia/gcc-states-latest.osm.pbf",
        "https://download.geofabrik.de/europe/denmark-latest.osm.pbf",
    )
