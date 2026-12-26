"""Geometry constants for ArangoDB's geo functions: WKT or GeoJSON in, checked GeoJSON out.

ArangoDB does not reject a bad geometry. It answers null for every document
(a ring that crosses itself), or it answers for a different shape (a clockwise
ring is everything *outside* it, and a polygon nested in another of the same
``MultiPolygon`` cancels it out). Either way the query runs and its rows are
wrong. The two entry points here refuse such a constant before the query runs,
and return one that ArangoDB reads as its author meant:

* :func:`geometry_from_wkt` for text such as ``POINT(13.4 52.5)``;
* :func:`normalize_geojson` for a GeoJSON object, such as a query parameter.

Both refuse with :class:`GeometryError`, whose message names what is wrong and
where. Behaviour was measured on ArangoDB 3.12.12.

Coordinates are longitude, latitude in degrees (CRS84). Edges are great-circle
arcs, as ArangoDB draws them, and every test below is made on the sphere: over
long edges the flat map gives other answers. Longitude is not wrapped, so a
shape reaches the antimeridian from one side and must be cut there to go on.
"""

from __future__ import annotations

import math
import re
import reprlib
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

from .errors import CoreError

__all__ = ["CRS84", "MAX_POSITIONS", "GeometryError", "geometry_from_wkt", "normalize_geojson"]

#: The only coordinate reference system accepted: longitude, then latitude.
CRS84 = "http://www.opengis.net/def/crs/OGC/1.3/CRS84"

#: The most positions one geometry may have, unless the caller sets another
#: limit. Checking a polygon costs more than linear time, and the constant may
#: come from an untrusted query.
MAX_POSITIONS = 5_000

#: WKT keyword -> GeoJSON type.
_TYPES = {
    "POINT": "Point",
    "LINESTRING": "LineString",
    "POLYGON": "Polygon",
    "MULTIPOINT": "MultiPoint",
    "MULTILINESTRING": "MultiLineString",
    "MULTIPOLYGON": "MultiPolygon",
}

#: GeoJSON type -> how many lists deep its positions sit.
_DEPTH = {
    "Point": 0,
    "MultiPoint": 1,
    "LineString": 1,
    "MultiLineString": 2,
    "Polygon": 2,
    "MultiPolygon": 3,
}

#: A position closer than this to an edge lies on it: 1e-14 radians is 64
#: nanometres on the ground, and about a hundred times the rounding error.
_ON_EDGE = 1e-14

Position = tuple[float, float]
Vector = tuple[float, float, float]
_T = TypeVar("_T", "_Edge", "_Ring")


class GeometryError(CoreError):
    """A geometry that ArangoDB would answer wrongly, or not at all."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="INVALID_GEOMETRY")


# --------------------------------------------------------------------------
# Entry points


def geometry_from_wkt(text: str, *, max_positions: int = MAX_POSITIONS) -> dict[str, Any]:
    """The GeoJSON geometry that the WKT *text* spells, checked and normalized.

    Reads ``POINT``, ``LINESTRING``, ``POLYGON`` and their ``MULTI`` forms, in
    any letter case, after an optional ``<CRS84>`` prefix as GeoSPARQL writes
    it. Raises :class:`GeometryError` for anything else.
    """
    kind, coordinates = _WktReader(text, max_positions).read()
    return {"type": kind, "coordinates": _checked(kind, coordinates)}


def normalize_geojson(geometry: Any, *, max_positions: int = MAX_POSITIONS) -> dict[str, Any]:
    """A GeoJSON geometry object, checked, with its rings in ArangoDB's direction.

    Takes the same types and applies the same rules as
    :func:`geometry_from_wkt`, and returns a new object: *geometry* is left as
    it is. A ``Feature`` or a bare coordinate array is not a geometry. A
    ``crs`` member is refused, since ArangoDB ignores it.
    """
    if not isinstance(geometry, Mapping):
        raise GeometryError(f"expected a GeoJSON geometry object, got {_excerpt_of(geometry)}")
    kind = geometry.get("type")
    if not isinstance(kind, str) or kind not in _TYPES.values():
        raise GeometryError(
            f"GeoJSON type {_excerpt_of(kind)} is not supported; use one of {', '.join(_TYPES.values())}"
        )
    if "crs" in geometry:
        raise GeometryError(
            f"a GeoJSON 'crs' member is not supported ({_excerpt_of(geometry['crs'])}): "
            "coordinates are always longitude, latitude (CRS84)"
        )
    coordinates = _read_array(geometry.get("coordinates"), _DEPTH[kind], _Counter(max_positions))
    return {"type": kind, "coordinates": _checked(kind, coordinates)}


# --------------------------------------------------------------------------
# Reading


class _Counter:
    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._left = limit

    def take(self) -> None:
        self._left -= 1
        if self._left < 0:
            raise GeometryError(f"the geometry has more than {self._limit} positions, the most allowed")


def _read_array(value: Any, depth: int, count: _Counter) -> Any:
    """GeoJSON *value*, nested *depth* lists deep, as positions in lists."""
    if not isinstance(value, Sequence) or isinstance(value, str | bytes):
        what = "a position" if depth == 0 else "an array"
        raise GeometryError(f"expected {what} in GeoJSON coordinates, got {_excerpt_of(value)}")
    if depth:
        return [_read_array(item, depth - 1, count) for item in value]
    if len(value) != 2 or any(isinstance(n, bool) or not isinstance(n, int | float) for n in value):
        raise GeometryError(
            f"a position is two numbers, longitude and latitude, without an altitude; got {_excerpt_of(value)}"
        )
    count.take()
    return _position(value[0], value[1])


_NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
_ORDINATES = re.compile(rf"\s*({_NUMBER}(?:\s+{_NUMBER})*)")
_CRS = re.compile(r"\s*<([^<>]*)>\s*")
_HEAD = re.compile(r"\s*([A-Za-z]+)(?:\s+(ZM|Z|M)\b)?\s*(EMPTY\b)?", re.IGNORECASE)


class _WktReader:
    """Reads one WKT geometry. How deep the lists nest is fixed by the type."""

    def __init__(self, text: str, max_positions: int) -> None:
        self._text = text
        self._at = 0
        self._count = _Counter(max_positions)

    def read(self) -> tuple[str, Any]:
        if crs := _CRS.match(self._text):
            if crs[1] != CRS84:
                raise GeometryError(
                    f"coordinate reference system <{_excerpt(crs[1])}> is not supported; "
                    f"use <{CRS84}> (longitude, then latitude) or leave it out"
                )
            self._at = crs.end()
        head = _HEAD.match(self._text, self._at)
        if not head:
            raise self._unexpected("a geometry type such as POINT or POLYGON")
        keyword, dimension, empty = head[1].upper(), head[2], head[3]
        self._at = head.end()
        # POINTZ is POINT Z written without the space.
        base = keyword.rstrip("ZM")
        if keyword not in _TYPES and base in _TYPES:
            keyword, dimension = base, keyword[len(base) :]
        if keyword not in _TYPES:
            raise GeometryError(
                f"WKT type {_excerpt(keyword)} is not supported; use one of {', '.join(_TYPES)}"
            )
        if dimension:
            raise GeometryError(
                f"{keyword} {dimension.upper()} is not supported: "
                "a position is a longitude and a latitude, without Z or M"
            )
        if empty:
            raise GeometryError(f"{keyword} EMPTY is not supported: an empty geometry matches nothing")
        read: dict[str, Callable[[], Any]] = {
            "POINT": self._only_position,
            "LINESTRING": self._positions,
            "POLYGON": self._rings,
            "MULTIPOINT": lambda: self._list(self._point_of_many),
            "MULTILINESTRING": self._rings,
            "MULTIPOLYGON": lambda: self._list(self._rings),
        }
        coordinates = read[keyword]()
        if self._text[self._at :].strip():
            raise self._unexpected("the end of the text")
        return _TYPES[keyword], coordinates

    def _rings(self) -> list[Any]:
        return self._list(self._positions)

    def _positions(self) -> list[Any]:
        return self._list(self._position)

    def _list(self, item: Callable[[], Any]) -> list[Any]:
        self._expect("(")
        items = [item()]
        while self._accept(","):
            items.append(item())
        self._expect(")")
        return items

    def _only_position(self) -> Position:
        self._expect("(")
        position = self._position()
        self._expect(")")
        return position

    def _point_of_many(self) -> Position:
        """``MULTIPOINT`` is written both ``((1 2), (3 4))`` and ``(1 2, 3 4)``."""
        self._skip_space()
        return self._only_position() if self._text.startswith("(", self._at) else self._position()

    def _position(self) -> Position:
        match = _ORDINATES.match(self._text, self._at)
        if not match:
            raise self._unexpected("a longitude and a latitude")
        ordinates = match[1].split()
        if len(ordinates) != 2:
            raise GeometryError(
                f"a position is two numbers, longitude and latitude, without Z or M; got {_excerpt(match[1])!r}"
            )
        self._at = match.end()
        self._count.take()
        return _position(float(ordinates[0]), float(ordinates[1]))

    def _skip_space(self) -> None:
        while self._at < len(self._text) and self._text[self._at].isspace():
            self._at += 1

    def _accept(self, char: str) -> bool:
        self._skip_space()
        if self._text.startswith(char, self._at):
            self._at += 1
            return True
        return False

    def _expect(self, char: str) -> None:
        if not self._accept(char):
            raise self._unexpected(repr(char))

    def _unexpected(self, wanted: str) -> GeometryError:
        self._skip_space()
        rest = self._text[self._at :]
        got = repr(_excerpt(rest)) if rest else "the end of the text"
        return GeometryError(f"cannot read the WKT: expected {wanted} at character {self._at + 1}, got {got}")


def _position(lon: float, lat: float) -> Position:
    try:
        lon, lat = float(lon), float(lat)
    except OverflowError:  # an int beyond a double, in GeoJSON
        raise GeometryError("a coordinate is too large to be a longitude or a latitude") from None
    # Written so that NaN, which compares false to everything, is refused.
    if not -180 <= lon <= 180:
        raise GeometryError(f"longitude {lon!r} in {_show((lon, lat))!r} is outside -180 to 180")
    if not -90 <= lat <= 90:
        hint = "; longitude comes first" if -90 <= lon <= 90 and -180 <= lat <= 180 else ""
        raise GeometryError(f"latitude {lat!r} in {_show((lon, lat))!r} is outside -90 to 90{hint}")
    return lon, lat


# --------------------------------------------------------------------------
# Checking


def _checked(kind: str, coordinates: Any) -> Any:
    """*coordinates* as GeoJSON lists, or a :class:`GeometryError`."""
    if kind == "Point":
        return list(coordinates)
    if not coordinates:
        raise GeometryError(f"{kind} has no positions: an empty geometry matches nothing")
    if kind == "MultiPoint":
        return [list(p) for p in coordinates]
    if kind == "LineString":
        return _line(coordinates)
    if kind == "MultiLineString":
        return [_line(line) for line in coordinates]
    if kind == "Polygon":
        return _polygons([coordinates])[0]
    return _polygons(coordinates)


def _line(positions: list[Position]) -> list[list[float]]:
    kept = _without_repeats(positions)
    if len(kept) < 2:
        raise GeometryError(f"a line needs at least two different positions, got {_show_all(positions)!r}")
    _check_edges(positions, "line", "MULTILINESTRING")
    return [list(p) for p in kept]


@dataclass(frozen=True)
class _Ring:
    """A closed ring. ``raw`` is as written; ``open`` has neither the closing
    position nor any position repeated on the spot."""

    polygon: int
    hole: bool
    raw: list[Position]
    open: list[Position]
    counter_clockwise: bool
    places: frozenset[Position]
    west: float
    east: float

    def edges(self) -> Iterator[tuple[Position, Position]]:
        return zip(self.open, self.open[1:] + self.open[:1], strict=True)

    def written(self, poles: Mapping[Position, Position]) -> list[list[float]]:
        """Outer rings counter-clockwise and holes clockwise (RFC 7946 §3.1.6)."""
        ring = [*self.open, self.open[0]]
        if self.counter_clockwise == self.hole:
            ring.reverse()
        return [list(poles.get(_place(p), p)) for p in ring]

    def __str__(self) -> str:
        return f"{'hole' if self.hole else 'ring'} {_show_all(self.raw)!r}"


def _polygons(polygons: list[list[list[Position]]]) -> list[list[list[list[float]]]]:
    grouped: list[list[_Ring]] = []
    for number, polygon in enumerate(polygons):
        if not polygon:
            raise GeometryError("a polygon has no rings: an empty geometry matches nothing")
        grouped.append([_ring(positions, number, index > 0) for index, positions in enumerate(polygon)])
    rings = [ring for group in grouped for ring in group]
    _check_contacts(rings)
    if len(rings) > 1:
        _check_nesting(grouped)
    # ArangoDB takes a pole written with two longitudes for two points, a hair
    # apart, and answers null for rings that meet there. So write one.
    poles: dict[Position, Position] = {}
    for ring in rings:
        for position in ring.open:
            if abs(position[1]) == 90:
                poles.setdefault(_place(position), position)
    return [[ring.written(poles) for ring in group] for group in grouped]


def _ring(positions: list[Position], polygon: int, hole: bool) -> _Ring:
    if len(positions) < 4:
        raise GeometryError(
            f"a ring needs at least four positions, got {len(positions)}: {_show_all(positions)!r}"
        )
    if positions[0] != positions[-1]:
        raise GeometryError(
            f"ring {_show_all(positions)!r} is not closed: "
            f"it starts at {_show(positions[0])!r} and ends at {_show(positions[-1])!r}"
        )
    _check_edges(positions, "polygon", "MULTIPOLYGON")
    kept = _without_repeats(positions)[:-1]
    if len(kept) < 3:
        raise GeometryError(f"ring {_show_all(positions)!r} has fewer than three different positions")
    seen: set[Position] = set()
    for position in kept:
        if _place(position) in seen:
            raise GeometryError(
                f"ring {_show_all(positions)!r} touches itself: it passes through {_show(position)!r} twice"
            )
        seen.add(_place(position))
    longitudes = [position[0] for position in kept]
    return _Ring(
        polygon=polygon,
        hole=hole,
        raw=positions,
        open=kept,
        counter_clockwise=_runs_counter_clockwise(positions),
        places=frozenset(seen),
        west=min(longitudes),
        east=max(longitudes),
    )


def _check_edges(positions: list[Position], shape: str, multi: str) -> None:
    """Refuse an edge that a sphere cannot draw, or draws another way than a map."""
    for a, b in zip(positions, positions[1:], strict=False):
        if abs(a[0] - b[0]) >= 180:
            raise GeometryError(
                f"the edge from {_show(a)!r} to {_show(b)!r} spans 180 degrees of longitude or more, so which way "
                f"round the globe it goes is not clear. If the {shape} crosses the antimeridian, cut it there into "
                f"a {multi}; if it is really that wide, add positions along the edge"
            )
        if abs(a[1] - b[1]) == 180:
            raise GeometryError(
                f"the edge from {_show(a)!r} to {_show(b)!r} joins the two poles, so which way it goes is not "
                "clear; add a position along it"
            )


def _place(position: Position) -> Position:
    """The same key for the same point on the ground: a pole has every
    longitude. -180 and 180 stay apart, as ArangoDB keeps them."""
    return (0.0, position[1]) if abs(position[1]) == 90 else position


def _without_repeats(positions: list[Position]) -> list[Position]:
    """*positions* less each that repeats the one before it on the spot. The
    first and last are kept as written, so a closed ring stays closed."""
    kept = positions[:1]
    for position in positions[1:]:
        if _place(position) != _place(kept[-1]):
            kept.append(position)
    if len(kept) > 1 and _place(kept[-1]) == _place(positions[0]):
        kept[-1] = positions[0]
    return kept


def _runs_counter_clockwise(ring: list[Position]) -> bool:
    """Whether a closed *ring* runs counter-clockwise round its inside, which
    is the side without the poles, as it is for a ring drawn on a map.

    The flat shoelace formula gets thin rings with long edges backwards: the
    arc from ``0 60`` to ``20 60`` passes north of ``10 60.1``.
    """
    vectors = [_vector(position) for position in ring]
    centre = vectors[0]
    heights = [_dot(vector, centre) for vector in vectors]
    if min(heights) > 0.1:
        # Seen from the centre of the sphere, arcs project to straight lines,
        # so the shoelace formula holds. It also stays exact for a ring a few
        # centimetres wide, where the sum below is all rounding error.
        flat = [_minus((v[0] / h, v[1] / h, v[2] / h), centre) for v, h in zip(vectors, heights, strict=True)]
        return sum(_dot(_cross(u, v), centre) for u, v in zip(flat, flat[1:], strict=False)) > 0
    # Otherwise add up, over the edges, the area between the arc and the equator.
    total = 0.0
    for (lon1, lat1), (lon2, lat2) in zip(ring, ring[1:], strict=False):
        half = math.radians(lon2 - lon1) / 2
        phi1, phi2 = math.radians(lat1), math.radians(lat2)
        total -= math.atan2(
            math.sin(half) * math.sin((phi1 + phi2) / 2), math.cos(half) * math.cos((phi1 - phi2) / 2)
        )
    return total > 0


# --- edges against edges


@dataclass(frozen=True, slots=True)
class _Edge:
    ring: int
    start: Position
    end: Position
    a: Vector
    b: Vector
    normal: Vector  # unit normal of the arc's plane
    middle: Vector  # a + b
    reach: float  # how far along `middle` the arc's ends are
    west: float
    east: float
    low: float  # bounds on the arc's height above the equator's plane
    high: float


def _edge(ring: int, start: Position, end: Position) -> _Edge:
    a, b = _vector(start), _vector(end)
    normal = _cross(a, _minus(b, a))
    length = math.sqrt(_dot(normal, normal)) or 1.0
    middle = (a[0] + b[0], a[1] + b[1], a[2] + b[2])
    # An arc bulges from its chord by at most this much, in any direction.
    bulge = 1 - math.sqrt(_dot(middle, middle)) / 2 + _ON_EDGE
    return _Edge(
        ring=ring,
        start=start,
        end=end,
        a=a,
        b=b,
        normal=(normal[0] / length, normal[1] / length, normal[2] / length),
        middle=middle,
        reach=min(_dot(a, middle), _dot(b, middle)),
        west=min(start[0], end[0]),
        east=max(start[0], end[0]),
        low=min(a[2], b[2]) - bulge,
        high=max(a[2], b[2]) + bulge,
    )


def _check_contacts(rings: list[_Ring]) -> None:
    """Refuse edges that cross, touch or coincide, in one ring or two. Rings
    may share a position. Sweeps from west to east, so that only edges whose
    longitudes overlap are compared."""
    edges = [_edge(number, a, b) for number, ring in enumerate(rings) for a, b in ring.edges()]
    for other, edge in _overlapping(edges):
        if other.high >= edge.low and other.low <= edge.high:
            _check_pair(rings, other, edge)


def _overlapping(items: list[_T]) -> Iterator[tuple[_T, _T]]:
    """Each pair of *items* whose longitude ranges overlap, by one sweep from west to east."""
    active: list[_T] = []
    for item in sorted(items, key=lambda item: item.west):
        active = [other for other in active if other.east >= item.west]
        for other in active:
            yield other, item
        active.append(item)


def _check_pair(rings: list[_Ring], e: _Edge, f: _Edge) -> None:
    to_c, to_d = _side(e, f.a), _side(e, f.b)
    if (to_c > _ON_EDGE and to_d > _ON_EDGE) or (to_c < -_ON_EDGE and to_d < -_ON_EDGE):
        return
    to_a, to_b = _side(f, e.a), _side(f, e.b)
    if (to_a > _ON_EDGE and to_b > _ON_EDGE) or (to_a < -_ON_EDGE and to_b < -_ON_EDGE):
        return
    ends_e, ends_f = {_place(e.start), _place(e.end)}, {_place(f.start), _place(f.end)}
    if ends_e == ends_f:
        raise _contact(rings, e, f, f"share the edge from {_show(e.start)!r} to {_show(e.end)!r}")
    for position, vector, side, edge, ends in (
        (f.start, f.a, to_c, e, ends_e),
        (f.end, f.b, to_d, e, ends_e),
        (e.start, e.a, to_a, f, ends_f),
        (e.end, e.b, to_b, f, ends_f),
    ):
        if abs(side) <= _ON_EDGE and _place(position) not in ends and _dot(vector, edge.middle) >= edge.reach:
            raise _contact(
                rings,
                e,
                f,
                f"touch at {_show(position)!r}, on the edge from {_show(edge.start)!r} to {_show(edge.end)!r}",
            )
    if ends_e & ends_f:
        return  # two arcs under 180 degrees that share an end meet nowhere else
    if to_c * to_d < 0 and to_a * to_b < 0:
        # The two planes meet in a line: the arcs cross only if they reach the
        # same end of it.
        meet = _cross(e.normal, f.normal)
        if _dot(meet, e.middle) * _dot(meet, f.middle) > 0:
            raise _contact(
                rings,
                e,
                f,
                f"cross: the edge from {_show(e.start)!r} to {_show(e.end)!r} "
                f"and the edge from {_show(f.start)!r} to {_show(f.end)!r}",
            )


def _contact(rings: list[_Ring], e: _Edge, f: _Edge, how: str) -> GeometryError:
    if e.ring == f.ring:
        return GeometryError(f"{rings[e.ring]} meets itself: two of its edges {how}")
    advice = "" if rings[e.ring].polygon == rings[f.ring].polygon else "; join the two polygons into one"
    return GeometryError(f"{rings[e.ring]} and {rings[f.ring]} {how}{advice}")


def _side(edge: _Edge, vector: Vector) -> float:
    """The distance of *vector* from the arc's plane, positive to its left."""
    return _dot(edge.normal, _minus(vector, edge.a))


# --- rings against rings


def _check_nesting(polygons: list[list[_Ring]]) -> None:
    """Holes lie inside their outer ring and beside each other; polygons lie
    beside each other, or in each other's holes. Assumes no edges meet."""
    for outer, *holes in polygons:
        for hole in holes:
            if not _inside(hole, outer):
                raise GeometryError(f"{hole} is not inside its outer {outer}")
        _check_apart(holes, "overlap: a hole cannot lie in another hole of the same polygon")
    if len(polygons) > 1:
        _check_apart([group[0] for group in polygons], "overlap; join them into one polygon", polygons)


def _check_apart(rings: list[_Ring], problem: str, polygons: list[list[_Ring]] | None = None) -> None:
    """Refuse *rings* of which one lies in another, except in a hole of it."""
    for other, ring in _overlapping(rings):
        for small, big in ((ring, other), (other, ring)):
            if not _inside(small, big):
                continue
            if polygons and any(_inside(small, hole) for hole in polygons[big.polygon][1:]):
                continue
            raise GeometryError(f"{big} and {small} {problem}")


def _inside(ring: _Ring, other: _Ring) -> bool:
    """Whether *ring* lies inside *other*, given that no edges of the two meet.

    One edge then speaks for the whole ring, unless they share positions: each
    edge at a shared position is asked, and they must agree.
    """
    shared = ring.places & other.places
    if not shared and (ring.west < other.west or ring.east > other.east):
        return False
    edges = list(ring.edges())
    asked = [e for e in edges if _place(e[0]) in shared or _place(e[1]) in shared] or edges[:1]
    answers = {_contains(other, _halfway(*edge)) for edge in asked}
    if len(answers) > 1:
        raise GeometryError(f"{ring} and {other} cross at a position they share")
    return answers.pop()


def _halfway(a: Position, b: Position) -> tuple[float, Vector]:
    """The longitude and the vector of the middle of an edge."""
    u, v = _vector(a), _vector(b)
    x, y, z = u[0] + v[0], u[1] + v[1], u[2] + v[2]
    if a[0] == b[0] or abs(b[1]) == 90:
        lon = a[0]
    elif abs(a[1]) == 90:
        lon = b[0]
    else:
        lon = math.degrees(math.atan2(y, x))
    return lon, (x, y, z)


def _contains(ring: _Ring, point: tuple[float, Vector]) -> bool:
    """Whether *point*, on no edge, is inside: the edges north of it are odd."""
    lon, vector = point
    inside = False
    for a, b in zip(ring.raw, ring.raw[1:], strict=False):
        if a[0] > b[0]:
            a, b = b, a
        if not a[0] <= lon < b[0]:
            continue
        # An edge that ends at a pole runs up one meridian; between the two
        # longitudes it is at the pole itself.
        if a[1] == 90 or b[1] == 90:
            north = True
        elif a[1] == -90 or b[1] == -90:
            north = False
        else:
            start = _vector(a)
            north = _dot(_cross(start, _minus(_vector(b), start)), vector) < 0
        inside ^= north
    return inside


# --- vectors


def _vector(position: Position) -> Vector:
    lon, lat = math.radians(position[0]), math.radians(position[1])
    if abs(position[1]) == 90:
        return 0.0, 0.0, math.copysign(1.0, lat)
    return math.cos(lat) * math.cos(lon), math.cos(lat) * math.sin(lon), math.sin(lat)


def _dot(u: Vector, v: Vector) -> float:
    return u[0] * v[0] + u[1] * v[1] + u[2] * v[2]


def _minus(u: Vector, v: Vector) -> Vector:
    return u[0] - v[0], u[1] - v[1], u[2] - v[2]


def _cross(u: Vector, v: Vector) -> Vector:
    return u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]


# --- messages


def _excerpt(text: str, limit: int = 80) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _excerpt_of(value: Any) -> str:
    """A short ``repr`` of a value the caller supplied, whatever its size."""
    try:
        return _excerpt(reprlib.repr(value))
    except ValueError:  # an int with more digits than Python will print
        return f"a {type(value).__name__}"


def _show(position: Position) -> str:
    return " ".join(repr(n).removesuffix(".0") for n in position)


def _show_all(positions: list[Position]) -> str:
    # Enough positions to fill the excerpt, not all of a long ring.
    return _excerpt(", ".join(_show(p) for p in positions[:40]))
