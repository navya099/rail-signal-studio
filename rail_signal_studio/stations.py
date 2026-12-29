"""Station tracks on existing alignments, with optional platform extents."""

from dataclasses import dataclass

from .landxml import number
from .topology import Span, connection_positions


ROLES = ("본선", "부본선", "유치선")
SCHEMA = """
CREATE TABLE station_track (
    id INTEGER PRIMARY KEY,
    revision_id INTEGER NOT NULL,
    station TEXT NOT NULL,
    label TEXT NOT NULL,
    role TEXT NOT NULL,
    alignment_id INTEGER NOT NULL,
    start_m REAL NOT NULL CHECK(start_m >= 0),
    end_m REAL NOT NULL CHECK(end_m > start_m),
    platform_start REAL,
    platform_end REAL,
    CHECK ((platform_start IS NULL AND platform_end IS NULL) OR
           (platform_start IS NOT NULL AND platform_end IS NOT NULL AND
            platform_start >= start_m AND platform_end > platform_start AND platform_end <= end_m)),
    UNIQUE (revision_id, station, label),
    FOREIGN KEY (alignment_id, revision_id) REFERENCES alignment(id, revision_id)
)
"""


@dataclass(frozen=True)
class StationTrack:
    station: str
    label: str
    role: str
    span: Span
    platform: Span | None

    def switches(self, connections, lines):
        return [c["id"] for c in connections if any(
            key == self.span.alignment_id and self.span.start_m <= offset <= self.span.end_m
            for key, offset in connection_positions(c, lines))]

    def record(self, revision, ids):
        return (revision, self.station, self.label, self.role, ids[self.span.alignment_id],
                self.span.start_m, self.span.end_m,
                self.platform.start_m if self.platform else None, self.platform.end_m if self.platform else None)


def from_row(row):
    key = row["alignment_id"]
    platform = None if row["platform_start"] is None else Span(key, row["platform_start"], row["platform_end"])
    return StationTrack(row["station"], row["label"], row["role"], Span(key, row["start_m"], row["end_m"]), platform)


def make_track(line, station, label, role, start, end, platform_start="", platform_end=""):
    station, label = station.strip(), label.strip()
    if not station or not label or role not in ROLES:
        raise ValueError("정거장명, 선로명과 용도를 확인하세요.")
    origin = line["start_station_m"]
    key = line["id"]
    a, b = number(start, "시작 측점") - origin, number(end, "끝 측점") - origin
    if not 0 <= a < min(b, line["length_m"]) or b > line["length_m"] + 1e-8:
        raise ValueError("선형 범위 안에서 시작 측점보다 큰 끝 측점을 지정하세요.")
    b = min(b, line["length_m"])
    platform = None
    if platform_start != "" or platform_end != "":
        left = number(platform_start, "승강장 시작") - origin
        right = number(platform_end, "승강장 끝") - origin
        if not a <= left < min(right, b) or right > b + 1e-8:
            raise ValueError("승강장 시작과 끝을 역내 선로 구간 안에 순서대로 입력하세요.")
        platform = Span(key, left, min(b, right))
    return StationTrack(station, label, role, Span(key, a, b), platform)
