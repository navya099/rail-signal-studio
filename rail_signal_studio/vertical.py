"""LandXML design profiles. Stations and elevations are in metres."""

from bisect import bisect_right
from dataclasses import dataclass
from itertools import pairwise
from math import isfinite


@dataclass(frozen=True)
class Segment:
    start: float
    end: float
    elevation: float
    grade: float
    rate: float = 0.0

    def at(self, station):
        dx = station - self.start
        return self.elevation + dx * (self.grade + self.rate * dx / 2), self.grade + self.rate * dx


@dataclass(frozen=True)
class Profile:
    name: str
    segments: tuple[Segment, ...]
    error: str = ""

    def at(self, station):
        if self.error:
            raise ValueError(self.error)
        if not self.segments[0].start <= station <= self.segments[-1].end:
            raise ValueError("종단선형 범위 밖의 측점입니다.")
        i = bisect_right(self.segments, station, key=lambda part: part.start)
        return self.segments[i - 1].at(station)

    def samples(self):
        for part in self.segments:
            steps = 32 if part.rate else 1
            for i in range(steps):
                station = part.start + (part.end - part.start) * i / steps
                yield station, part.at(station)[0]
        last = self.segments[-1]
        yield last.end, last.at(last.end)[0]


def segments(element, scale):
    points = []
    for node in element:
        if node.tag in ("Feature", "Documentation"):
            continue
        if node.tag not in ("PVI", "ParaCurve"):
            raise ValueError(f"지원하지 않는 종단 요소입니다 ({node.tag}).")
        try:
            station, elevation = (float(v) * scale for v in (node.text or "").split())
            length = float(node.get("length", "")) * scale if node.tag == "ParaCurve" else 0
        except ValueError:
            raise ValueError("종단 측점, 표고 또는 곡선 길이를 확인하세요.") from None
        if not all(map(isfinite, (station, elevation, length))) or (node.tag == "ParaCurve" and length <= 0):
            raise ValueError("종단 좌표는 유한해야 하며 종곡선 길이는 양수여야 합니다.")
        if points and station <= points[-1][0]:
            raise ValueError("종단 측점은 증가해야 합니다.")
        points.append((station, elevation, length / 2))
    if len(points) < 2 or points[0][2] or points[-1][2]:
        raise ValueError("종단은 PVI로 시작하고 끝나야 합니다.")

    # ParaCurve coordinates describe the intersection of tangents, not a point on the curve.
    previous_grade = None
    for (x, z, half), (nx, nz, next_half) in pairwise(points):
        grade = (nz - z) / (nx - x)
        if x + half > nx - next_half + 1e-8:
            raise ValueError("종곡선 구간이 겹칩니다.")
        if half:
            yield Segment(x - half, x + half, z - previous_grade * half,
                          previous_grade, (grade - previous_grade) / (2 * half))
        if x + half < nx - next_half:
            yield Segment(x + half, nx - next_half, z + grade * half, grade)
        previous_grade = grade


def read_profiles(alignment, scale):
    for container in alignment.findall("Profile"):
        for node in container.findall("ProfAlign"):
            name = node.get("name") or container.get("name") or "설계 종단"
            try:
                yield Profile(name, tuple(segments(node, scale)))
            except ValueError as error:
                yield Profile(name, (), str(error))
