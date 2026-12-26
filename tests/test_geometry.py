"""WKT and GeoJSON constants: what is accepted, what is refused, what is written.

The expected results are what ArangoDB 3.12.12 did with the same shapes. Each
"refused" shape makes it answer null for every document, or for another shape.
"""

from __future__ import annotations

import copy
import math
import time
from typing import Any

import pytest

from arango_query_core import CoreError
from arango_query_core.geometry import (
    CRS84,
    MAX_POSITIONS,
    GeometryError,
    geometry_from_wkt,
    normalize_geojson,
)

SQUARE = "0 0, 10 0, 10 10, 0 10, 0 0"
SQUARE_CLOCKWISE = "0 0, 0 10, 10 10, 10 0, 0 0"
INNER = "4 4, 6 4, 6 6, 4 6, 4 4"
INNER_CLOCKWISE = "4 4, 4 6, 6 6, 6 4, 4 4"


def ring(text: str) -> list[list[float]]:
    return [[float(n) for n in pair.split()] for pair in text.split(",")]


def refusal(wkt: str) -> str:
    with pytest.raises(GeometryError) as caught:
        geometry_from_wkt(wkt)
    return str(caught.value)


# --- types


@pytest.mark.parametrize(
    ("wkt", "kind", "coordinates"),
    [
        ("POINT(13.4 52.5)", "Point", [13.4, 52.5]),
        ("LINESTRING(1 2, 3 4)", "LineString", [[1, 2], [3, 4]]),
        (f"POLYGON(({SQUARE}))", "Polygon", [ring(SQUARE)]),
        ("MULTIPOINT((1 2), (3 4))", "MultiPoint", [[1, 2], [3, 4]]),
        ("MULTIPOINT(1 2, 3 4)", "MultiPoint", [[1, 2], [3, 4]]),
        ("MULTILINESTRING((1 2, 3 4), (5 6, 7 8))", "MultiLineString", [[[1, 2], [3, 4]], [[5, 6], [7, 8]]]),
        (
            f"MULTIPOLYGON((({SQUARE})), ((20 0, 30 0, 30 10, 20 0)))",
            "MultiPolygon",
            [[ring(SQUARE)], [ring("20 0, 30 0, 30 10, 20 0")]],
        ),
    ],
)
def test_each_type(wkt: str, kind: str, coordinates: Any) -> None:
    geometry = geometry_from_wkt(wkt)
    assert geometry == {"type": kind, "coordinates": coordinates}
    assert normalize_geojson(geometry) == geometry


@pytest.mark.parametrize(
    "wkt",
    [
        "point(13.4 52.5)",
        "  Point  (  13.4\n 52.5 )  ",
        "POINT(+13.4 5.25e1)",
        "POINT(134e-1 52.50)",
        f"<{CRS84}> POINT(13.4 52.5)",
        f"<{CRS84}>POINT(13.4 52.5)",
    ],
)
def test_spellings_of_one_point(wkt: str) -> None:
    assert geometry_from_wkt(wkt) == {"type": "Point", "coordinates": [13.4, 52.5]}


def test_bare_decimal_points() -> None:
    assert geometry_from_wkt("POINT(-.5 5.)") == {"type": "Point", "coordinates": [-0.5, 5.0]}


@pytest.mark.parametrize(
    ("wkt", "said"),
    [
        ("GEOMETRYCOLLECTION(POINT(1 2))", "GEOMETRYCOLLECTION is not supported"),
        ("CIRCLE(1 2, 3)", "CIRCLE is not supported"),
        ("POINT EMPTY", "POINT EMPTY is not supported"),
        ("polygon empty", "POLYGON EMPTY is not supported"),
        ("POINT Z (1 2 3)", "POINT Z is not supported"),
        ("POINTZM(1 2 3 4)", "POINT ZM is not supported"),
        ("POLYGON M ((0 0 1))", "POLYGON M is not supported"),
        ("POINT(1 2 3)", "without Z or M; got '1 2 3'"),
        ("POINT(1)", "got '1'"),
        ("", "expected a geometry type such as POINT or POLYGON at character 1, got the end of the text"),
        ("13.4 52.5", "expected a geometry type"),
        ("POINT", "expected '(' at character 6, got the end of the text"),
        ("POINT()", "expected a longitude and a latitude at character 7, got ')'"),
        ("POINT(1 2", "expected ')' at character 10, got the end of the text"),
        ("POINT(1, 2)", "got '1'"),
        ("POINT(1 2) x", "expected the end of the text at character 12, got 'x'"),
        ("POINT(1 2)POINT(3 4)", "expected the end of the text"),
        ("POINT(1 two)", "got '1'"),
        ("POINT(nan 2)", "got 'nan 2)'"),
        ("POINT(\u0661 2)", "expected a longitude and a latitude"),  # an Arabic digit
        ("POLYGON(0 0, 1 0, 1 1, 0 0)", "expected '(' at character 9"),
        ("LINESTRING(1 2, )", "expected a longitude and a latitude"),
        ("<http://www.opengis.net/def/crs/EPSG/0/4326> POINT(52.5 13.4)", "EPSG/0/4326> is not supported"),
        ("<> POINT(1 2)", "coordinate reference system <> is not supported"),
    ],
)
def test_text_that_is_not_a_supported_geometry(wkt: str, said: str) -> None:
    assert said in refusal(wkt)


def test_the_error_is_a_core_error_with_a_stable_code() -> None:
    with pytest.raises(CoreError) as caught:
        geometry_from_wkt("POINT(200 0)")
    assert caught.value.code == "INVALID_GEOMETRY"


# --- coordinates


@pytest.mark.parametrize("position", ["180 90", "-180 -90", "0 0"])
def test_the_limits_are_inside(position: str) -> None:
    geometry_from_wkt(f"POINT({position})")


@pytest.mark.parametrize(
    ("position", "said"),
    [
        ("180.1 0", "longitude 180.1 in '180.1 0' is outside -180 to 180"),
        ("-181 0", "longitude -181.0 in '-181 0'"),
        ("1e999 0", "longitude inf"),
        ("170 91", "latitude 91.0 in '170 91' is outside -90 to 90"),
    ],
)
def test_coordinates_out_of_range(position: str, said: str) -> None:
    message = refusal(f"POINT({position})")
    assert said in message
    assert "longitude comes first" not in message


def test_swapped_coordinates_get_a_hint() -> None:
    assert refusal("POINT(52.5 113.4)").endswith("; longitude comes first")


# --- ring direction


@pytest.mark.parametrize("outer", [SQUARE, SQUARE_CLOCKWISE])
@pytest.mark.parametrize("hole", [INNER, INNER_CLOCKWISE])
def test_either_direction_is_the_same_polygon(outer: str, hole: str) -> None:
    written = geometry_from_wkt(f"POLYGON(({outer}), ({hole}))")["coordinates"]
    assert written == [ring(SQUARE), ring(INNER_CLOCKWISE)]


def test_direction_is_judged_on_the_sphere() -> None:
    # The arc from 0 60 to 20 60 passes north of 10 60.1, so the ring that is
    # counter-clockwise on a flat map is clockwise on the globe. Written as it
    # stands, ArangoDB read it as everything outside.
    flat_counter_clockwise = "0 60, 20 60, 10 60.1, 0 60"
    assert geometry_from_wkt(f"POLYGON(({flat_counter_clockwise}))")["coordinates"] == [
        ring(flat_counter_clockwise)[::-1]
    ]


@pytest.mark.parametrize(
    "counter_clockwise",
    [
        "0 0, 0.0000003 0, 0.0000003 0.0000003, 0 0.0000003, 0 0",  # 3 cm
        "179.9999997 60, 180 60, 180 60.0000003, 179.9999997 60",
        "-170 -80, 0 -80, 170 -80, 170 80, 0 80, -170 80, -170 -80",  # most of the globe
        "-90 -60, 0 -60, 89 -60, 89 60, 0 60, -90 60, -90 -60",
        "0 80, 90 80, 90 90, 0 80",  # to the pole
        "0 -90, 90 -80, 0 -80, 0 -90",
    ],
)
def test_direction_at_every_size(counter_clockwise: str) -> None:
    wanted = ring(counter_clockwise)
    for given in (wanted, wanted[::-1]):
        assert normalize_geojson({"type": "Polygon", "coordinates": [given]})["coordinates"] == [wanted]


# --- rings


@pytest.mark.parametrize(
    ("positions", "said"),
    [
        ("0 0, 10 0, 0 0", "at least four positions, got 3"),
        ("0 0, 10 0, 10 10, 0 10", "is not closed: it starts at '0 0' and ends at '0 10'"),
        ("0 0, 10 0, 0 0, 0 0", "fewer than three different positions"),
        ("0 0, 10 10, 10 0, 0 10, 0 0", "cross: the edge from"),
        ("0 0, 5 5, 10 0, 10 10, 5 5, 0 10, 0 0", "passes through '5 5' twice"),
        ("0 0, 10 0, 10 10, 5 0, 0 10, 0 0", "touch at '5 0', on the edge from '0 0' to '10 0'"),
        ("0 0, 10 0, 10 20, 10 10, 0 10, 0 0", "touch at '10 10', on the edge from '10 0' to '10 20'"),
        ("0 0, 5 0, 10 0, 0 0", "touch at '5 0'"),  # no area
    ],
)
def test_bad_rings(positions: str, said: str) -> None:
    message = refusal(f"POLYGON(({positions}))")
    assert said in message
    assert positions[:12] in message


def test_a_crossing_that_only_the_sphere_has() -> None:
    # 10 60.2 is above the straight line at 60 and below the arc.
    assert "cross" in refusal("POLYGON((0 60, 20 60, 20 61, 11 61, 10 60.2, 9 61, 0 61, 0 60))")


def test_harmless_rings() -> None:
    assert geometry_from_wkt("POLYGON((0 0, 0 0, 10 0, 10 10, 10 10, 0 10, 0 0))")["coordinates"] == [
        ring(SQUARE)
    ]
    along_an_edge = "0 0, 5 0, 10 0, 10 10, 0 10, 0 0"
    assert geometry_from_wkt(f"POLYGON(({along_an_edge}))")["coordinates"] == [ring(along_an_edge)]


# --- holes and multipolygons


@pytest.mark.parametrize(
    ("rings", "said"),
    [
        ([SQUARE, "14 4, 14 6, 16 6, 16 4, 14 4"], "is not inside its outer ring"),
        ([SQUARE, "8 4, 8 6, 12 6, 12 4, 8 4"], "cross: the edge from"),
        ([SQUARE, SQUARE], "share the edge from '0 0' to '10 0'"),
        ([SQUARE, "0 2, 0 4, 2 4, 2 2, 0 2"], "touch at '0 2'"),
        ([SQUARE, "2 2, 2 5, 5 5, 5 2, 2 2", "4 4, 4 7, 7 7, 7 4, 4 4"], "cross"),
        # ArangoDB answers this one, and gets the inner hole wrong.
        ([SQUARE, "2 2, 2 8, 8 8, 8 2, 2 2", INNER], "a hole cannot lie in another hole"),
        # Through a shared corner to the outside: no two edges cross.
        ([SQUARE, "5 5, 10 10, 15 12, 12 15, 10 10, 5 5"], "twice"),
        ([SQUARE, "10 10, 5 8, 12 14, 10 10"], "cross"),
    ],
)
def test_bad_holes(rings: list[str], said: str) -> None:
    assert said in refusal(f"POLYGON({', '.join(f'({r})' for r in rings)})")


def test_rings_that_cross_at_a_shared_corner() -> None:
    # The second enters the square at 0 0 and leaves it at 10 10: no edges cross.
    second = "0 0, 20 -5, 10 10, 0 0"
    assert "cross at a position they share" in refusal(f"MULTIPOLYGON((({SQUARE})), (({second})))")
    assert "cross at a position they share" in refusal(f"POLYGON(({SQUARE}), ({second}))")


def test_holes_may_touch_at_a_corner() -> None:
    geometry_from_wkt(f"POLYGON(({SQUARE}), (0 0, 2 4, 4 2, 0 0))")
    geometry_from_wkt(f"POLYGON(({SQUARE}), (2 2, 2 4, 4 4, 4 2, 2 2), ({INNER_CLOCKWISE}))")


@pytest.mark.parametrize(
    ("second", "said"),
    [
        ("5 5, 15 5, 15 15, 5 15, 5 5", "cross"),
        (SQUARE, "join the two polygons into one"),
        ("10 0, 20 0, 20 10, 10 10, 10 0", "share the edge from '10"),
        # ArangoDB answers this one, and leaves the inner polygon out.
        (INNER, "overlap; join them into one polygon"),
        ("0 0, 6 4, 4 6, 0 0", "overlap"),  # inside, from a shared corner
    ],
)
def test_polygons_that_overlap(second: str, said: str) -> None:
    assert said in refusal(f"MULTIPOLYGON((({SQUARE})), (({second})))")
    assert said in refusal(f"MULTIPOLYGON((({second})), (({SQUARE})))")


def test_polygons_side_by_side() -> None:
    for second in ("20 0, 30 0, 30 10, 20 0", "10 10, 20 10, 20 20, 10 10"):
        geometry_from_wkt(f"MULTIPOLYGON((({SQUARE})), (({second})))")


def test_an_island_in_a_hole() -> None:
    island = f"MULTIPOLYGON((({SQUARE}), (2 2, 2 8, 8 8, 8 2, 2 2)), (({INNER})))"
    assert geometry_from_wkt(island)["coordinates"][1] == [ring(INNER)]


# --- the antimeridian and the poles


@pytest.mark.parametrize(
    ("wkt", "multi"),
    [
        ("POLYGON((170 0, -170 0, -170 10, 170 10, 170 0))", "MULTIPOLYGON"),
        ("LINESTRING(170 0, -170 0)", "MULTILINESTRING"),
        ("LINESTRING(0 60, 180 60)", "MULTILINESTRING"),  # the arc runs over the pole
    ],
)
def test_an_edge_half_way_round_the_globe(wkt: str, multi: str) -> None:
    message = refusal(wkt)
    assert "spans 180 degrees of longitude or more" in message
    assert f"cut it there into a {multi}" in message


def test_the_cut_polygon_that_the_message_asks_for() -> None:
    geometry_from_wkt(
        "MULTIPOLYGON(((170 0, 180 0, 180 10, 170 10, 170 0)), ((-180 0, -170 0, -170 10, -180 10, -180 0)))"
    )


def test_a_band_round_the_globe() -> None:
    geometry_from_wkt(
        "POLYGON((-180 0, -90 0, 0 0, 90 0, 180 0, 180 10, 90 10, 0 10, -90 10, -180 10, -180 0))"
    )


def test_poles() -> None:
    # 90 90 and 0 90 are one place.
    assert geometry_from_wkt("POLYGON((0 80, 90 80, 90 90, 0 90, 0 80))")["coordinates"] == [
        ring("0 80, 90 80, 90 90, 0 80")
    ]
    assert "joins the two poles" in refusal("LINESTRING(0 -90, 0 90)")
    assert "at least two different positions" in refusal("LINESTRING(0 90, 90 90)")
    geometry_from_wkt("POLYGON((0 80, 90 80, 90 90, 0 90, 0 80), (30 85, 45 88, 60 85, 30 85))")
    assert "not inside" in refusal(
        "POLYGON((0 80, 90 80, 90 90, 0 90, 0 80), (100 85, 110 88, 120 85, 100 85))"
    )


def test_rings_that_meet_at_a_pole_write_it_once() -> None:
    # ArangoDB answered null when the two spelled the pole differently.
    written = geometry_from_wkt("MULTIPOLYGON(((0 80, 10 80, 10 90, 0 80)), ((20 80, 30 80, 30 90, 20 80)))")
    assert written["coordinates"] == [
        [ring("0 80, 10 80, 10 90, 0 80")],
        [ring("20 80, 30 80, 10 90, 20 80")],
    ]
    assert normalize_geojson(written) == written


# --- lines


def test_lines() -> None:
    assert "two different positions" in refusal("LINESTRING(1 1)")
    assert "two different positions" in refusal("LINESTRING(1 1, 1 1)")
    assert geometry_from_wkt("LINESTRING(1 1, 1 1, 2 2)")["coordinates"] == [[1, 1], [2, 2]]
    geometry_from_wkt("LINESTRING(1 1, 3 3, 3 1, 1 3)")  # a line may cross itself


# --- GeoJSON


@pytest.mark.parametrize(
    ("value", "said"),
    [
        (None, "expected a GeoJSON geometry object, got None"),
        ([13.4, 52.5], "expected a GeoJSON geometry object"),
        ("POINT(1 2)", "expected a GeoJSON geometry object"),
        ({}, "GeoJSON type None is not supported"),
        ({"type": "Feature"}, "GeoJSON type 'Feature' is not supported"),
        ({"type": ["Point"]}, "is not supported"),
        ({"type": "point", "coordinates": [1, 2]}, "GeoJSON type 'point' is not supported"),
        ({"type": "Point"}, "expected a position in GeoJSON coordinates, got None"),
        ({"type": "Point", "coordinates": "12"}, "expected a position"),
        ({"type": "Point", "coordinates": [1]}, "two numbers"),
        ({"type": "Point", "coordinates": [1, 2, 3]}, "without an altitude; got [1, 2, 3]"),
        ({"type": "Point", "coordinates": [1, "2"]}, "two numbers"),
        ({"type": "Point", "coordinates": [1, True]}, "two numbers"),
        ({"type": "Point", "coordinates": [math.nan, 2]}, "longitude nan"),
        ({"type": "Point", "coordinates": [10**400, 2]}, "too large"),
        ({"type": "Polygon", "coordinates": [[1, 2]]}, "expected a position in GeoJSON coordinates, got 1"),
        ({"type": "Polygon", "coordinates": []}, "Polygon has no positions"),
        ({"type": "Polygon", "coordinates": [[]]}, "at least four positions, got 0"),
        ({"type": "MultiPolygon", "coordinates": [[]]}, "a polygon has no rings"),
        ({"type": "MultiLineString", "coordinates": [[]]}, "at least two different positions"),
        ({"type": "MultiPoint", "coordinates": []}, "MultiPoint has no positions"),
        ({"type": "Point", "coordinates": [1, 2], "crs": {"type": "name"}}, "'crs' member is not supported"),
    ],
)
def test_geojson_refused(value: Any, said: str) -> None:
    with pytest.raises(GeometryError) as caught:
        normalize_geojson(value)
    assert said in str(caught.value)


def test_geojson_is_copied() -> None:
    given = {"type": "Polygon", "coordinates": [ring(SQUARE_CLOCKWISE)], "bbox": [0, 0, 10, 10]}
    before = copy.deepcopy(given)
    assert normalize_geojson(given) == {"type": "Polygon", "coordinates": [ring(SQUARE)]}
    assert given == before


# --- size


def circle(positions: int) -> dict[str, Any]:
    angles = [2 * math.pi * i / (positions - 1) for i in range(positions - 1)]
    points = [[5 * math.cos(a), 5 * math.sin(a)] for a in angles]
    return {"type": "Polygon", "coordinates": [[*points, points[0]]]}


def test_position_limit() -> None:
    normalize_geojson(circle(MAX_POSITIONS))
    with pytest.raises(GeometryError, match=f"more than {MAX_POSITIONS} positions"):
        normalize_geojson(circle(MAX_POSITIONS + 1))
    normalize_geojson(circle(MAX_POSITIONS + 1), max_positions=MAX_POSITIONS + 1)
    with pytest.raises(GeometryError, match="more than 1 positions"):
        geometry_from_wkt("LINESTRING(1 1, 2 2)", max_positions=1)


def test_messages_stay_short() -> None:
    bowtie = [[0, 0], [10, 10], [10, 0], [0, 10], *([-n / 1000, 5] for n in range(1, 2000)), [0, 0]]
    with pytest.raises(GeometryError) as caught:
        normalize_geojson({"type": "Polygon", "coordinates": [bowtie]})
    assert len(str(caught.value)) < 400


@pytest.mark.parametrize(
    "text", ["POINT(" + " " * 50_000, "POINT(" + "1 " * 50_000, " " * 50_000 + "?", "1" * 50_000]
)
def test_hostile_text_is_refused_quickly(text: str) -> None:
    started = time.perf_counter()
    refusal(text)
    assert time.perf_counter() - started < 2
