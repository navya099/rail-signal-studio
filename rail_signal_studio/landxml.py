"""Read the LandXML plan geometry used by the concept design canvas."""

from bisect import bisect_left
from dataclasses import dataclass
from math import atan2, ceil, cos, dist, hypot, isfinite, pi, sin
from xml.etree import ElementTree

from .vertical import Profile, read_profiles


UNITS = {
    "meter": 1.0,
    "foot": 0.3048,
    "internationalFoot": 0.3048,
    "USSurveyFoot": 1200 / 3937,
}
JOIN_TOLERANCE_M = 0.02


@dataclass(frozen=True)
class Alignment:
    name: str
    start_station_m: float
    points: list[tuple[float, float, float]]
    profiles: tuple[Profile, ...] = ()


@dataclass(frozen=True)
class LandXml:
    coordinate_system: dict[str, str]
    alignments: list[Alignment]


def point_at(points, offset):
    """Interpolate a plan coordinate at an offset in the sampled alignment."""
    right = bisect_left(points, offset, key=lambda point: point[0])
    if right == 0:
        return points[0][1:]
    if right == len(points):
        return points[-1][1:]
    start, end = points[right - 1], points[right]
    fraction = (offset - start[0]) / (end[0] - start[0])
    return tuple(a + (b - a) * fraction for a, b in zip(start[1:], end[1:]))


def number(value, label):
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} 값이 없거나 숫자가 아닙니다.") from None
    if not isfinite(result):
        raise ValueError(f"{label} 값은 유한한 숫자여야 합니다.")
    return result


def coordinate(element, tag, scale):
    values = (element.findtext(tag) or "").split()
    if len(values) not in (2, 3):
        raise ValueError(f"{element.tag}의 {tag} 좌표를 읽을 수 없습니다.")
    north, east = (number(value, tag) * scale for value in values[:2])
    return east, north


def turn(element):
    try:
        return {"cw": -1, "ccw": 1}[element.get("rot", "").lower()]
    except KeyError:
        raise ValueError(f"{element.tag}의 회전 방향(rot)을 읽을 수 없습니다.") from None


def arc(element, start, end, scale):
    center = coordinate(element, "Center", scale)
    radius = dist(center, start)
    if radius <= 0 or abs(radius - dist(center, end)) > JOIN_TOLERANCE_M:
        raise ValueError("원곡선의 중심과 양 끝점이 일치하는 반지름을 이루지 않습니다.")
    initial = atan2(start[1] - center[1], start[0] - center[0])
    final = atan2(end[1] - center[1], end[0] - center[0])
    direction = turn(element)
    sweep = ((final - initial) * direction) % (2 * pi)
    steps = max(1, ceil(sweep / (pi / 90)))
    points = []
    for index in range(1, steps):
        angle = initial + direction * sweep * index / steps
        points.append((center[0] + radius * cos(angle), center[1] + radius * sin(angle)))
    return radius * sweep, points


def clothoid(element, start, end, scale):
    if element.get("spiType", "").lower() != "clothoid":
        raise ValueError("완화곡선은 클로소이드 형식만 지원합니다.")
    length = number(element.get("length"), "Spiral length") * scale
    if length <= 0 or length > 100_000:
        raise ValueError("완화곡선 길이가 지원 범위를 벗어납니다.")
    intersection = coordinate(element, "PI", scale)
    if dist(start, intersection) < 1e-6:
        raise ValueError("완화곡선의 시작 접선 방향을 구할 수 없습니다.")
    heading = atan2(intersection[1] - start[1], intersection[0] - start[0])
    direction = turn(element)
    curvatures = []
    for attribute in ("radiusStart", "radiusEnd"):
        raw = element.get(attribute, "")
        if raw.upper() == "INF":
            curvatures.append(0.0)
        else:
            radius = number(raw, attribute) * scale
            if radius <= 0:
                raise ValueError(f"{attribute} 값은 양수 또는 INF여야 합니다.")
            curvatures.append(direction / radius)

    initial, final = curvatures
    gradient = (final - initial) / length
    steps = max(32, ceil(length), ceil(length * max(abs(initial), abs(final)) * 32))
    if steps > 100_000:
        raise ValueError("완화곡선 곡률이 지원 범위를 벗어납니다.")
    step = length / steps
    east, north = start
    points = []
    for index in range(steps):
        distance = (index + 0.5) * step
        angle = heading + initial * distance + gradient * distance**2 / 2
        east += step * cos(angle)
        north += step * sin(angle)
        points.append((east, north))
    if dist(points[-1], end) > JOIN_TOLERANCE_M:
        raise ValueError("완화곡선 계산 종점과 LandXML 종점이 일치하지 않습니다.")
    return length, points[:-1]


def read_alignment(element, scale):
    coordinates = element.find("CoordGeom")
    if coordinates is None or not len(coordinates):
        raise ValueError("평면 선형(CoordGeom)이 없습니다.")
    if any(node.tag in {"StaEquation", "StaEquations"} for node in element.iter()):
        raise ValueError("측점 변경점(StaEquation)이 있는 선형은 아직 지원하지 않습니다.")
    station = number(element.get("staStart", "0"), "시작 측점") * scale
    points = []
    offset = 0.0
    for segment in coordinates:
        if segment.tag not in {"Line", "Curve", "Spiral"}:
            raise ValueError(f"지원하지 않는 평면 선형 요소입니다 ({segment.tag}).")
        start = coordinate(segment, "Start", scale)
        end = coordinate(segment, "End", scale)
        if not points:
            points.append((0.0, *start))
        elif hypot(points[-1][1] - start[0], points[-1][2] - start[1]) > JOIN_TOLERANCE_M:
            raise ValueError("평면 선형 요소가 연결되지 않습니다.")
        if segment.get("staStart") is not None:
            declared_station = number(segment.get("staStart"), "요소 시작 측점") * scale
            if abs(declared_station - station - offset) > JOIN_TOLERANCE_M:
                raise ValueError("평면 선형 요소의 시작 측점이 연결되지 않습니다.")
        if segment.tag == "Curve":
            if segment.get("crvType", "arc").lower() != "arc":
                raise ValueError("Curve 요소는 원곡선 형식만 지원합니다.")
            length, interior = arc(segment, start, end, scale)
        elif segment.tag == "Spiral":
            length, interior = clothoid(segment, start, end, scale)
        else:
            length, interior = dist(start, end), []
        if length <= 0:
            raise ValueError("길이가 0인 평면 선형 요소가 있습니다.")
        if segment.get("length") is not None:
            declared_length = number(segment.get("length"), "요소 길이") * scale
            if declared_length <= 0 or abs(declared_length - length) > JOIN_TOLERANCE_M:
                raise ValueError("평면 선형 요소의 표기 길이와 계산 길이가 일치하지 않습니다.")
            length = declared_length
        for index, point in enumerate(interior, 1):
            points.append((offset + index * length / (len(interior) + 1), *point))
        offset += length
        points.append((offset, *end))
    if element.get("length") is not None:
        declared_length = number(element.get("length"), "선형 길이") * scale
        if abs(declared_length - offset) > JOIN_TOLERANCE_M:
            raise ValueError("선형 길이와 구성 요소 길이의 합이 일치하지 않습니다.")
    return Alignment(element.get("name") or "이름 없는 선형", station, points, tuple(read_profiles(element, scale)))


def read_landxml(raw):
    try:
        root = ElementTree.fromstring(raw)
    except ElementTree.ParseError as error:
        raise ValueError(f"LandXML 파일을 읽을 수 없습니다 ({error}).") from error
    for element in root.iter():
        element.tag = element.tag.rsplit("}", 1)[-1]
    if root.tag != "LandXML":
        raise ValueError("LandXML 파일을 선택해 주세요.")
    units = root.find("Units")
    unit = None if units is None or not len(units) else units[0].get("linearUnit")
    if unit not in UNITS:
        raise ValueError(f"지원하는 선형 단위를 찾을 수 없습니다 ({unit or '미지정'}).")
    alignments = []
    for element in root.findall("Alignments/Alignment"):
        try:
            alignments.append(read_alignment(element, UNITS[unit]))
        except ValueError as error:
            raise ValueError(f"{element.get('name', '이름 없는 선형')}: {error}") from error
    if not alignments:
        raise ValueError("LandXML 파일에 평면 선형(Alignment)이 없습니다.")
    coordinate_system = root.find("CoordinateSystem")
    return LandXml({} if coordinate_system is None else coordinate_system.attrib, alignments)
