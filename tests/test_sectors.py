from msagen.config import Region
from msagen.sectors import neighbor, sector_of, sectors


def test_sectors_default_count():
    result = sectors(Region(-60, 74, -180, 180))
    assert len(result) == 134 * 360
    assert result[0] == (-60, -180)
    assert result[-1] == (73, 179)


def test_ring_clamped():
    result = sectors(Region(88, 90, 0, 1), ring=1)
    assert {lat for lat, _ in result} == {87, 88, 89}
    assert {lon for _, lon in result} == {-1, 0, 1}


def test_ring_full_longitude_no_duplicates():
    result = sectors(Region(0, 1, -180, 180), ring=1)
    assert len(result) == 3 * 360
    assert len(set(result)) == 3 * 360


def test_neighbor_wraps():
    assert neighbor(10, 179, 0, 1) == (10, -180)
    assert neighbor(10, -180, 0, -1) == (10, 179)
    assert neighbor(89, 0, 1, 0) is None
    assert neighbor(-90, 0, -1, 0) is None


def test_ring_near_full_longitude_keeps_every_column():
    result = sectors(Region(0, 1, -180, 179), ring=1)
    assert len(result) == 3 * 360
    assert len(set(result)) == 3 * 360
    assert {lon for _, lon in result} == set(range(-180, 180))


def test_sector_of_a_point():
    assert sector_of(47.5, 8.0) == (47, 8)
    assert sector_of(-0.5, -0.5) == (-1, -1)
    assert sector_of(-90.0, -180.0) == (-90, -180)
    assert sector_of(90.0, 180.0) == (89, 179)  # the outer edges
