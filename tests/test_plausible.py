import math
import time

import pytest

from msagen.plausible import Building, doubt_height, doubt_peak, judge_buildings, judge_turbine

MISFIT = "height does not fit the floors"
UNSUPPORTED = "tall building without support"
FLOORS = "implausible floor count"

LAT, LON = 25.2, 55.3
M_PER_DEG = math.radians(1) * 6_371_000


def building(
    height=None, levels=None, notable=False, north_m=0.0, east_m=0.0, lat=LAT, lon=LON,
    named=False, part=False,
):
    """A building `north_m` and `east_m` meters away from (lat, lon)."""
    return Building(
        height, levels, notable,
        lat + north_m / M_PER_DEG,
        lon + east_m / (M_PER_DEG * math.cos(math.radians(lat))),
        named,
        part,
    )


def judge(*buildings, meters_per_level=3.0):
    """(height to use, doubt) per building."""
    return [(v.height_m, v.doubt) for v in judge_buildings(buildings, meters_per_level)]


def support(*buildings):
    """The support of the first building."""
    return judge_buildings(buildings, 3.0)[0].support


# --- one building alone ---------------------------------------------------


@pytest.mark.parametrize(
    "height, levels, notable, expected",
    [
        # height and floors fit
        (462.0, 87, False, (462.0, None)),
        (176.0, 80, False, (176.0, None)),  # 2.2 m per floor
        (160.6, 73, False, (160.6, None)),  # again 2.2 m, which the division misses by a hair
        (160.5, 73, False, (None, UNSUPPORTED)),  # just below
        (400.0, 50, False, (400.0, None)),  # 8.0 m per floor
        (650.0, 100, False, (650.0, None)),  # 6.5 m per floor above 400 m
        # too large for the floors, but not when read as feet
        (654.0, 42, True, (pytest.approx(199.3392), MISFIT)),
        (800.0, 100, False, (pytest.approx(243.84), MISFIT)),  # the floors support it
        (161.0, 10, True, (pytest.approx(49.0728), MISFIT)),  # ten floors are no cathedral
        (875.0, 120, False, (pytest.approx(266.7), MISFIT)),  # 2.2 m per floor in feet
        (787.0, 30, False, (pytest.approx(239.8776), MISFIT)),  # 8.0 m per floor in feet
        # too large for the floors even in feet: the floors replace the height
        (788.0, 30, False, (90.0, MISFIT)),
        (600.0, 2, False, (6.0, MISFIT)),
        (900.0, 130, True, (390.0, MISFIT)),
        (900.0, 130, False, (None, MISFIT)),  # nor do the floors stand by themselves
        (401.0, 60, False, (180.0, MISFIT)),  # above 6.5 m per floor above 400 m
        (401.0, 9, True, (27.0, MISFIT)),  # no cathedral is that tall
        (161.0, 1, False, (3.0, MISFIT)),
        # cathedrals
        (161.0, 1, True, (161.0, None)),
        (400.0, 9, True, (400.0, None)),
        # too small for the floors: judged by the height alone
        (200.0, 100, False, (None, UNSUPPORTED)),
        (200.0, 100, True, (200.0, None)),
        # height only
        (157.0, None, True, (157.0, None)),
        (800.0, None, False, (None, UNSUPPORTED)),
        (150.0, None, False, (None, UNSUPPORTED)),
        (149.0, None, False, (149.0, None)),
        # floors only
        (None, 45, False, (135.0, None)),
        (None, 60, False, (180.0, None)),
        (None, 61, False, (None, FLOORS)),
        (None, 233, False, (None, FLOORS)),
        (None, 163, True, (489.0, None)),
        # no building has more than 170 floors: such a count says nothing
        (500.0, 170, False, (500.0, None)),
        (500.0, 171, False, (None, UNSUPPORTED)),
        (500.0, 199, False, (None, UNSUPPORTED)),
        (500.0, 199, True, (500.0, None)),
        (None, 170, True, (510.0, None)),
        (None, 171, True, (None, FLOORS)),
        (149.0, 199, False, (149.0, None)),
        # never judged below 150 m, whatever the floors say
        (149.0, 2, False, (149.0, None)),
        (149.0, 100, False, (149.0, None)),
        (None, None, False, (None, None)),
    ],
)
def test_building_alone(height, levels, notable, expected):
    assert judge(building(height, levels, notable)) == [expected]


@pytest.mark.parametrize(
    "height, levels, named, part, expected",
    [
        (634.0, None, False, True, (634.0, None)),  # a part of a tower
        (634.0, None, False, False, (None, UNSUPPORTED)),
        (314.0, None, True, False, (314.0, None)),
        (314.0, None, False, True, (314.0, None)),
        (400.0, None, True, False, (400.0, None)),  # wrong, but nothing tells
        (400.1, None, True, False, (None, UNSUPPORTED)),
        (800.0, None, True, False, (None, UNSUPPORTED)),
        (300.0, 199, True, False, (300.0, None)),
        (500.0, 199, True, False, (None, UNSUPPORTED)),
        (None, 100, True, False, (300.0, None)),
        (None, 134, True, False, (None, FLOORS)),  # 402 m
        (None, 163, False, True, (489.0, None)),
        (None, 199, True, True, (None, FLOORS)),
        # neither a name nor being a part saves a height its floors contradict
        (600.0, 2, True, True, (6.0, MISFIT)),
        (161.0, 1, True, True, (3.0, MISFIT)),
        (900.0, 130, True, False, (390.0, MISFIT)),
        (900.0, 130, False, True, (390.0, MISFIT)),
    ],
)
def test_name_and_part_support_a_building(height, levels, named, part, expected):
    assert judge(building(height, levels, named=named, part=part)) == [expected]


@pytest.mark.parametrize(
    "tags, expected",
    [
        (dict(height=300.0, levels=80), "strong"),
        (dict(height=300.0, notable=True), "strong"),
        (dict(height=300.0, part=True), "strong"),
        (dict(levels=60), "strong"),
        (dict(height=654.0, levels=42), "strong"),  # fits in feet
        (dict(height=161.0, levels=1, notable=True), "strong"),  # a cathedral
        (dict(height=300.0, named=True), "weak"),
        # a height from the floors is no number to mistake for the ground elevation
        (dict(levels=61, named=True), "strong"),
        (dict(height=900.0, levels=130, named=True), "strong"),
        # a name takes nothing away from a better ground
        (dict(height=300.0, levels=80, named=True), "strong"),
        (dict(height=300.0, notable=True, named=True), "strong"),
        (dict(height=300.0, part=True, named=True), "strong"),
        # not judged, or not used
        (dict(height=149.0, named=True), None),
        (dict(height=149.0, notable=True), None),
        (dict(height=600.0, levels=2, named=True), None),
        (dict(height=800.0, named=True), None),
        (dict(height=800.0), None),
        (dict(), None),
    ],
)
def test_what_supports_a_building(tags, expected):
    assert support(building(**tags)) == expected


def test_support_by_a_neighbor_is_weak_for_a_tagged_height_only():
    tower = building(400.0, 100, east_m=50)
    assert support(building(200.0), tower) == "weak"
    assert support(building(None, 100), tower) == "strong"  # the height comes from the floors
    assert support(building(200.0, 50), tower) == "strong"


def test_meters_per_level_sets_the_height_of_the_floors():
    assert judge(building(None, 45), building(600.0, 2), meters_per_level=4.0) == [
        (180.0, None), (8.0, MISFIT),
    ]
    # 50 and 55 floors stand by themselves, but not for more than 400 m
    assert judge(building(None, 50), meters_per_level=8.0) == [(400.0, None)]
    assert judge(building(None, 55), meters_per_level=8.0) == [(None, FLOORS)]


# --- neighbors ------------------------------------------------------------


def test_height_only_part_beside_its_notable_outline():
    assert judge(building(828.0), building(None, 163, True, east_m=50)) == [
        (828.0, None), (489.0, None),
    ]


def test_villa_row_does_not_vouch_for_itself():
    row = [building(600.0, 2, east_m=20 * i) for i in range(5)]
    assert judge(*row) == [(6.0, MISFIT)] * 5


def test_supported_neighbor_carries_a_height_only_building():
    assert judge(building(200.0), building(180.0, 45, north_m=400)) == [
        (200.0, None), (180.0, None),
    ]


def test_unsupported_buildings_do_not_carry_each_other():
    assert judge(building(200.0), building(180.0, north_m=400)) == [(None, UNSUPPORTED)] * 2


def test_support_is_not_handed_on():
    # The middle one stands only by its neighbor, so it carries nobody itself.
    supported = building(180.0, 45)
    middle = building(200.0, north_m=800)
    far = building(200.0, north_m=1600)
    assert judge(supported, middle, far) == [
        (180.0, None), (200.0, None), (None, UNSUPPORTED),
    ]


@pytest.mark.parametrize(
    "neighbor, kept",
    [
        (dict(height=100.0, levels=30), True),  # exactly half
        (dict(height=99.0, levels=30), False),  # less than half
        (dict(height=100.0), False),  # below 150 m and unjudged, yet without support
        (dict(height=100.0, notable=True), True),
        (dict(levels=40), True),
        (dict(height=140.0, levels=2), False),  # its floors say 6 m
        (dict(height=140.0, levels=100), False),  # too small for its floors
        (dict(height=654.0, levels=42, notable=True), True),  # 199 m, read as feet
        (dict(height=100.0, named=True), True),
        (dict(height=100.0, part=True), True),
        (dict(height=99.0, part=True), False),
        (dict(height=401.0, named=True), False),  # a name is not enough for that
        (dict(height=500.0, levels=171), False),
    ],
)
def test_who_supports_a_200_m_building(neighbor, kept):
    result = judge(building(200.0), building(**neighbor, east_m=100))[0]
    assert result == ((200.0, None) if kept else (None, UNSUPPORTED))


def test_lowered_neighbor_supports_only_by_its_lowered_height():
    in_feet = building(654.0, 42, True, east_m=100)  # 199.3 m
    assert judge(building(398.0), in_feet)[0] == (398.0, None)
    assert judge(building(399.0), in_feet)[0] == (None, UNSUPPORTED)
    by_floors = building(800.0, 30, True, east_m=100)  # 90 m
    assert judge(building(180.0), by_floors)[0] == (180.0, None)
    assert judge(building(181.0), by_floors)[0] == (None, UNSUPPORTED)


def test_height_beyond_any_building_supports_nobody():
    assert judge(building(300.0), building(890.0, None, True, east_m=50))[0] == (None, UNSUPPORTED)
    assert judge(building(300.0), building(None, 5000, True, east_m=50))[0] == (None, UNSUPPORTED)


def test_lowest_and_highest_supporters():
    assert judge(building(150.0), building(75.0, 25, east_m=50))[0] == (150.0, None)
    assert judge(building(800.0), building(830.0, None, True, east_m=50))[0] == (800.0, None)


@pytest.mark.parametrize("height, distance, kept", [
    (450.0, 300, False), (450.0, 101, False), (450.0, 99, True), (400.0, 999, True), (400.0, 1001, False),
])
def test_reach_of_support(height, distance, kept):
    result = judge(building(height), building(400.0, 100, east_m=distance))[0]
    assert result == ((height, None) if kept else (None, UNSUPPORTED))


def test_neighbor_supports_a_floor_count_up_to_400_m():
    tower = building(400.0, 100, east_m=50)
    assert judge(building(None, 100), tower)[0] == (300.0, None)
    assert judge(building(None, 133), tower)[0] == (399.0, None)
    assert judge(building(None, 134), tower)[0] == (None, FLOORS)  # 402 m
    assert judge(building(None, 233), tower)[0] == (None, FLOORS)
    assert judge(building(900.0, 130), tower)[0] == (390.0, MISFIT)
    assert judge(building(None, 100), tower, meters_per_level=4.0)[0] == (400.0, None)
    assert judge(building(None, 101), tower, meters_per_level=4.0)[0] == (None, FLOORS)


@pytest.mark.parametrize("bearing", range(0, 360, 30))
@pytest.mark.parametrize("lat, lon", [(60.0, 10.0), (-60.0, -0.001), (0.0, 0.0), (65.0, 179.9999)])
def test_neighbor_distance_everywhere(lat, lon, bearing):
    for distance, kept in ((995, True), (1005, False)):
        other = building(
            180.0, 45, lat=lat, lon=lon,
            north_m=distance * math.cos(math.radians(bearing)),
            east_m=distance * math.sin(math.radians(bearing)),
        )
        if other.lon > 180:  # across the antimeridian
            other = Building(other.height_m, other.levels, other.notable, other.lat, other.lon - 360)
        result = judge(building(200.0, lat=lat, lon=lon), other)[0]
        assert result == ((200.0, None) if kept else (None, UNSUPPORTED)), distance


def test_neighbor_search_scales():
    # Compared pairwise these would take minutes.
    claims = [building(300.0, lat=-50 + i * 0.006, lon=10) for i in range(15_000)]
    supporters = [building(180.0, 45, lat=-50 + i * 0.0015, lon=40) for i in range(60_000)]
    start = time.perf_counter()
    result = judge(*claims, *supporters)
    assert time.perf_counter() - start < 20
    assert result[:15_000] == [(None, UNSUPPORTED)] * 15_000


# --- everything that is not a building -------------------------------------

CAP = "above the tallest known structure"
TURBINE = "turbine taller than any on land"
ROTOR = "height does not fit the rotor"
GROUND = "height equals the ground elevation"


@pytest.mark.parametrize(
    "kind, height, ground, named, expected",
    [
        ("wind_turbine", 308.0, 187.0, False, TURBINE),
        ("wind_turbine", 308.0, 187.0, True, TURBINE),
        ("wind_turbine", 308.0, 0.0, False, None),
        ("wind_turbine", 308.0, 5.0, False, None),
        ("wind_turbine", 308.0, 5.1, False, TURBINE),
        ("wind_turbine", 260.0, 187.0, False, None),
        ("wind_turbine", 261.0, 187.0, False, TURBINE),
        ("wind_turbine", 320.0, 0.0, False, None),
        ("wind_turbine", 321.0, 0.0, False, CAP),
        ("wind_turbine", 300.0, 211.0, False, TURBINE),
        ("wind_turbine", 300.0, 0.0, False, None),
        ("wind_turbine", 321.0, 187.0, False, TURBINE),
        ("wind_turbine", 371.0, 187.0, False, CAP),
        ("tower", 640.0, 611.0, False, GROUND),
        ("tower", 640.0, 611.0, True, None),
        ("communications_tower", 400.0, 440.0, False, GROUND),
        ("communications_tower", 400.0, 360.0, False, GROUND),
        ("communications_tower", 400.0, 441.0, False, None),
        ("communications_tower", 400.0, 359.0, False, None),
        ("mast", 305.0, 320.0, False, None),
        ("mast", 350.0, 350.0, False, GROUND),
        ("mast", 349.0, 350.0, False, None),
        ("power_tower", 326.0, 332.0, False, GROUND),
        ("power_tower", 326.0, 332.0, True, None),
        ("power_tower", 250.0, 250.0, False, GROUND),
        ("power_tower", 249.0, 250.0, False, None),
        ("chimney", 371.0, 358.0, False, None),
        ("building", 371.0, 358.0, False, None),
        ("mast", 631.0, 0.0, True, CAP),
        ("chimney", 421.0, 0.0, True, CAP),
        ("building", 831.0, 0.0, True, CAP),
        ("building", 830.0, 0.0, True, None),
    ],
)
def test_doubt_height(kind, height, ground, named, expected):
    assert doubt_height(kind, height, ground, named, None) == expected


@pytest.mark.parametrize(
    "kind, height, ground, support, expected",
    [
        # only a name or a neighbor stands behind the height
        ("building", 346.0, 340.0, "weak", GROUND),
        ("building", 346.0, 340.0, "strong", None),
        ("building", 346.0, 340.0, None, None),
        ("building", 300.0, -11.0, "weak", None),
        ("building", 311.0, 290.0, "strong", None),
        ("building", 340.0, 400.0, "weak", GROUND),
        ("building", 339.0, 400.0, "weak", None),
        ("building", 460.0, 400.0, "weak", GROUND),
        ("building", 461.0, 400.0, "weak", None),
        ("building", 150.0, 120.0, "weak", GROUND),
        ("building", 149.0, 120.0, "weak", None),
        # 150 m may be the true height on ground no higher than 100 m
        ("building", 150.0, 100.0, "weak", None),
        ("building", 150.0, 100.1, "weak", GROUND),
        ("building", 831.0, 0.0, "strong", CAP),
        # the rotor vouches for the height, on land and at sea
        ("wind_turbine", 280.0, 11.0, "strong", None),
        ("wind_turbine", 285.0, 550.0, "strong", None),
        ("wind_turbine", 370.0, 550.0, "strong", None),
        ("wind_turbine", 370.0, 0.0, "strong", None),
        ("wind_turbine", 371.0, 0.0, "strong", CAP),
    ],
)
def test_doubt_height_by_support(kind, height, ground, support, expected):
    for named in (False, True):
        assert doubt_height(kind, height, ground, named, support) == expected


@pytest.mark.parametrize(
    "height, rotor, expected",
    [
        (280.0, 236.0, (280.0, None, "strong")),
        (285.0, 172.0, (285.0, None, "strong")),
        (308.0, 87.0, (None, ROTOR, None)),
        (264.0, 110.0, (None, ROTOR, None)),
        (250.0, 110.0, (None, ROTOR, None)),
        (365.0, 126.0, (None, ROTOR, None)),
        (242.0, 110.0, (242.0, None, "strong")),  # 2.2 times the rotor
        (242.1, 110.0, (None, ROTOR, None)),
        (140.0, 53.0, (140.0, None, None)),  # not above 200 m
        (200.0, 53.0, (200.0, None, None)),
        (200.1, 53.0, (None, ROTOR, None)),
        (300.0, None, (300.0, None, None)),
        (None, 110.0, (None, None, None)),
    ],
)
def test_judge_turbine(height, rotor, expected):
    assert judge_turbine(height, rotor) == expected


# --- peaks ------------------------------------------------------------------

HIGH = "too high above the terrain"
FEET = "feet entered as meters"


@pytest.mark.parametrize(
    "ele, local_max, filled, expected",
    [
        (2241.0, 1695.8, 0.91, None),
        (3405.0, 2857.9, 1.0, None),
        (3305.0, 3029.1, 0.0, HIGH),
        (2164.0, 1953.0, 0.08, None),
        (342.0, 103.1, 0.03, FEET),
        (230.0, 67.8, 0.0, FEET),
        (60.0, 22.7, 0.03, None),  # a sea stack
        (875.0, 268.0, 0.58, None),
        (6980.0, 5024.5, 0.03, HIGH),
        (4080.0, 1902.5, 0.64, HIGH),
        (100.0, 250.0, 0.0, None),  # below the terrain around it
        # measured terrain: 250 m
        (1250.0, 1000.0, 0.0, None),
        (1250.1, 1000.0, 0.0, HIGH),
        # filled terrain: 800 m, from a share of 0.2
        (1800.0, 1000.0, 0.2, None),
        (1800.1, 1000.0, 0.2, HIGH),
        (1800.0, 1000.0, 0.199, HIGH),
        # no land around it: nothing to compare with
        (916.0, 0.0, 0.0, None),
        (916.0, 1.0, 0.0, None),
        (916.0, 1.1, 0.0, HIGH),
        (916.0, 1.0, 1.0, None),
        (916.0, 0.0, 1.0, None),
        (916.0, -1.0, 0.0, None),
        (916.0, -1.5, 0.0, HIGH),
        # dry land below sea level is land: the normal limits apply
        (-200.0, -400.0, 0.0, None),
        (500.0, -400.0, 0.0, HIGH),
        (400.0, -400.0, 1.0, None),
        (-400.0 + 800.1, -400.0, 1.0, HIGH),
        # feet: more than 100 m above terrain of at least 60 m, and within 10 m or 5 % of it
        (175.0, 65.0, 0.0, None),
        (168.5, 38.0, 0.0, None),
        (305.0, 100.0, 0.0, FEET),  # wrong, but nothing tells
        (551.0, 158.0, 0.0, FEET),  # 9.94 m off
        (551.0, 157.9, 0.0, HIGH),  # 10.04 m off
        (200.0, 60.0, 0.0, FEET),
        (200.0, 59.9, 0.0, None),
        (180.0, 64.8, 0.0, FEET),  # 9.94 m off on the other side
        (180.0, 64.9, 0.0, None),
        (164.0, 60.0, 0.0, None),  # 10.01 m off
        (164.1, 60.0, 0.0, FEET),
        (3000.0, 962.0, 0.0, FEET),  # 914.4 m: 47.6 m off, 5 % are 48.1 m
        (3000.0, 963.0, 0.0, HIGH),  # 48.6 m off, 5 % are 48.15 m
        (3000.0, 871.0, 0.0, FEET),
        # the limit is inclusive: 152.4 m in feet is exactly 10 m off
        (500.0, 142.4, 0.0, FEET),
        (500.0, 142.3, 0.0, HIGH),
        (3000.0, 870.0, 0.0, HIGH),
        # a filled model says nothing about feet
        (342.0, 103.1, 0.2, None),
    ],
)
def test_doubt_peak(ele, local_max, filled, expected):
    assert doubt_peak(ele, local_max, filled) == expected
