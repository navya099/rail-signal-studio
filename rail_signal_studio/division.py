"""Concept spacing along one alignment, in metres from the alignment origin."""

from dataclasses import dataclass
from math import ceil

from .landxml import number


EPSILON = 1e-6
MAX_NEW = 2000


@dataclass(frozen=True)
class Division:
    limit: float
    points: tuple[tuple[float, str], ...]
    speed: float


@dataclass(frozen=True)
class DivisionPreview:
    revision: int
    alternative: int
    alignment: int
    profile: str | None
    previous_profile: str | None
    plan: Division
    additions: tuple[float, ...]
    previous: tuple[int, ...]
    planned: tuple


def divide(line, existing, switches, target, speed, seconds, stations):
    target = number(target, "목표 길이")
    speed = number(speed, "설계속도")
    if speed <= 0 or target <= 0:
        raise ValueError("목표 길이와 설계속도는 양수여야 합니다.")
    if seconds not in (None, ""):
        target = min(target, speed / 3.6 * number(seconds, "통과시간 상한"))
    if target < 0.001 or speed / 3.6 == 0:
        raise ValueError("분할 길이와 설계속도를 확인하세요.")

    length = line["length_m"]
    points = {0.0: "선형 시작", length: "선형 끝"}
    points.update((at, "기존") for at in existing)

    def blocked(at):
        return any(abs(at - switch) <= EPSILON for switch in switches)

    if stations.strip():
        for value in stations.split(","):
            at = number(value, "정거장 경계 측점") - line["start_station_m"]
            if not 0 <= at <= length or blocked(at):
                raise ValueError("정거장 경계는 선형 범위 안에서 분기기 접속점을 피해 지정하세요.")
            if not any(abs(at - old) <= EPSILON for old in existing):
                if any(abs(at - old) <= EPSILON for old in points if old != at):
                    raise ValueError("정거장 경계가 다른 기준점에 너무 가깝습니다.")
                points[at] = "정거장"

    anchors = sorted(points)
    count = sum(origin == "정거장" for origin in points.values())
    for start, end in zip(anchors, anchors[1:]):
        span = end - start
        # A previous subdivision may differ by a floating-point rounding unit.
        parts = max(1, ceil(span / target - 1e-10))
        while True:
            if count + parts - 1 > MAX_NEW:
                raise ValueError(f"한 번에 최대 {MAX_NEW}개까지 추가할 수 있습니다.")
            cuts = [start + span * i / parts for i in range(1, parts)]
            if not any(blocked(at) for at in cuts):
                break
            parts += 1
        points.update((at, "균등분할") for at in cuts)
        count += len(cuts)
    return Division(target, tuple(sorted(points.items())), speed)
