import pytest

from msagen.heights import (
    OBSTACLE_TYPES,
    classify,
    is_tall_building,
    levels,
    parse_ele,
    parse_height,
)


@pytest.mark.parametrize(
    "value, expected",
    [
        ("30", 30.0),
        ("30 m", 30.0),
        ("30m", 30.0),
        ("30,5", 30.5),
        ("100 ft", 30.48),
        ("100ft", 30.48),
        ("100'", 30.48),
        ("10;20", None),
        ("approx 30", None),
        ("-5", None),
        ("0", None),
        ("5000", None),
        (None, None),
        ("", None),
    ],
)
def test_parse_height(value, expected):
    result = parse_height(value)
    if expected is None:
        assert result is None
    else:
        assert result == pytest.approx(expected)


@pytest.mark.parametrize(
    "tags, expected",
    [
        ({"power": "generator", "generator:source": "wind"}, "wind_turbine"),
        ({"power": "tower"}, "power_tower"),
        ({"aerialway": "pylon"}, "aerialway_pylon"),
        ({"man_made": "mast"}, "mast"),
        ({"man_made": "communications_tower"}, "communications_tower"),
        ({"man_made": "tower"}, "tower"),
        ({"man_made": "chimney"}, "chimney"),
        ({"building": "yes"}, "building"),
        ({"power": "generator", "generator:source": "wind", "building": "yes"}, "wind_turbine"),
        ({"building": "no", "height": "80"}, None),
        ({"building:part": "yes", "height": "828"}, "building"),
        ({"building:part": "no", "height": "828"}, None),
        ({"highway": "primary"}, None),
    ],
)
def test_classify(tags, expected):
    assert classify(tags) == expected
    assert expected is None or expected in OBSTACLE_TYPES


def test_building_levels():
    tags = {"building": "yes", "building:levels": "20"}
    assert levels(tags) == 20.0
    assert levels({"building:levels": " 2,5 "}) == 2.5
    for raw in ("0", "-3", "many", "3;4", ""):
        assert levels({"building:levels": raw}) is None
    assert levels({"building": "yes"}) is None
    assert is_tall_building({"building:levels": "9"}, 30, 10) is False
    assert is_tall_building({"building:levels": "10"}, 30, 10) is True
    assert is_tall_building({"height": "31"}, 30, 10) is True
    assert is_tall_building({"height": "29"}, 30, 10) is False


def test_every_obstacle_type_has_a_plausibility_cap():
    from msagen.heights import MAX_HEIGHT_M, OBSTACLE_TYPES

    assert set(MAX_HEIGHT_M) == set(OBSTACLE_TYPES)
    assert MAX_HEIGHT_M["building"] == 830 and MAX_HEIGHT_M["wind_turbine"] == 370 and MAX_HEIGHT_M["aerialway_pylon"] == 220


@pytest.mark.parametrize(
    "value, expected",
    [
        ("8848.86", 8848.86),
        ("8849 m", 8849.0),
        ("29032 ft", 8848.95),
        ("29032", None),  # feet without a unit: far above any summit
        ("-430", -430.0),
        ("-500", -500.0),
        ("9000", 9000.0),
        ("-501", None),
        ("9001", None),
        ("abc", None),
        ("", None),
        (None, None),
    ],
)
def test_parse_ele(value, expected):
    if expected is None:
        assert parse_ele(value) is None
    else:
        assert parse_ele(value) == pytest.approx(expected, abs=0.01)
