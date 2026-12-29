"""Concept spacing along one alignment, in metres from the alignment origin."""

from dataclasses import dataclass
from itertools import pairwise
from math import ceil, floor, isfinite

from .landxml import number


EPSILON = 1e-6
MAX_NEW = 2000


@dataclass(frozen=True)
class Braking:
    deceleration: float
    delay: float
    direction: int = 0  # 0 checks both directions, +1 follows increasing stations
    profile_index: int | None = None


@dataclass(frozen=True)
class BrakeCheck:
    grade: float
    distance: float
    margin: float


def brake_check(start, end, speed, braking, profile):
    """Worst constant grade over this interval, with a constant-speed delay."""
    grade = 0.0
    if profile is not None:
        if profile.error:
            raise ValueError(profile.error)
        if (not profile.segments or start < profile.segments[0].start - EPSILON
                or end > profile.segments[-1].end + EPSILON):
            raise ValueError("설계 종단이 분할 선형 전체를 포함해야 합니다.")
        grades = []
        for part in profile.segments:
            left, right = max(start, part.start), min(end, part.end)
            if left < right:
                grades.extend((part.at(left)[1], part.at(right)[1]))
        if not grades or not all(map(isfinite, grades)):
            raise ValueError("종단구배를 확인하세요.")
        grade = min(grades) if braking.direction == 1 else -max(grades)
        if braking.direction == 0:
            grade = -max(map(abs, grades))
    effective = braking.deceleration + 9.80665 * grade
    if effective <= 0:
        raise ValueError("내리막에서 유효 감속도가 0 이하입니다. 감속도와 종단을 확인하세요.")
    velocity = speed / 3.6
    distance = velocity * braking.delay + velocity * velocity / (2 * effective)
    if not isfinite(distance) or distance < 0.001:
        raise ValueError("제동거리 계산 범위를 벗어났습니다.")
    return BrakeCheck(grade, distance, end - start - distance)


@dataclass(frozen=True)
class Division:
    limit: float
    points: tuple[tuple[float, str], ...]
    speed: float
    braking: Braking | None = None
    checks: tuple[BrakeCheck, ...] = ()

    @property
    def short_count(self):
        return sum(check.margin < -EPSILON for check in self.checks)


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


def divide(line, existing, switches, target, speed, seconds, stations, braking=None, profile=None):
    target = number(target, "목표 길이")
    speed = number(speed, "설계속도")
    if speed <= 0 or target <= 0:
        raise ValueError("목표 길이와 설계속도는 양수여야 합니다.")
    if seconds not in (None, ""):
        target = min(target, speed / 3.6 * number(seconds, "통과시간 상한"))
    if target < 0.001 or speed / 3.6 == 0:
        raise ValueError("분할 길이와 설계속도를 확인하세요.")

    if braking:
        if (not isfinite(braking.deceleration) or braking.deceleration <= 0
                or not isfinite(braking.delay) or braking.delay < 0 or braking.direction not in (-1, 0, 1)):
            raise ValueError("감속도는 양수, 제동 지연은 0 이상이어야 합니다.")
        if braking.profile_index is not None and profile is None:
            raise ValueError("설계 종단을 선택하세요.")
    origin = line["start_station_m"]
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
        minimum = parts
        if braking:
            # Use the tightest equal spacing allowed by the anchor span's worst grade.
            required = brake_check(origin + start, origin + end, speed, braking, profile).distance
            parts = max(minimum, floor(span / required + 1e-10))
        while True:
            if count + parts - 1 > MAX_NEW:
                raise ValueError(f"한 번에 최대 {MAX_NEW}개까지 추가할 수 있습니다.")
            cuts = [start + span * i / parts for i in range(1, parts)]
            if not any(blocked(at) for at in cuts):
                break
            if parts > minimum and braking:
                parts -= 1
            else:
                # If no feasible count avoids a switch, show the shorter candidate for review.
                minimum = parts = parts + 1
        points.update((at, "제동분할" if braking else "균등분할") for at in cuts)
        count += len(cuts)
    checks = ()
    if braking:
        checks = tuple(brake_check(origin + a, origin + b, speed, braking, profile)
                       for a, b in pairwise(sorted(points)))
    return Division(target, tuple(sorted(points.items())), speed, braking, checks)
