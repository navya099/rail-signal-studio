"""Illustrative station signals, oriented along increasing or decreasing chainage."""

from dataclasses import dataclass

from .landxml import number
from .topology import connection_positions


@dataclass(frozen=True)
class Candidate:
    alternative_id: int
    track_id: int
    alignment_id: int
    offset: float
    direction: int
    role: str
    label: str
    basis: str
    problem: str


def candidates(alt, track_id, track, lines, connections, equipment, clearance):
    gap = number(clearance, "분기기·선로 끝 이격")
    if gap <= 0:
        raise ValueError("이격거리는 0보다 커야 합니다.")
    key = track.span.alignment_id
    start, end = track.span.start_m, track.span.end_m
    switches = sorted((at, c["id"]) for c in connections
                      for line, at in connection_positions(c, lines)
                      if line == key and start <= at <= end)
    result = []

    def offer(role, direction, offset, basis, problem=""):
        label = f"{track.station}-{track.label}-{role}{'+' if direction == 1 else '-'}"
        if not start <= offset <= end:
            problem = "선로 범위 밖"
        elif any(abs(at - offset) <= 1e-6 for at, _ in switches):
            problem = "분기기 접속점"
        elif track.platform and track.platform.start_m < offset < track.platform.end_m:
            problem = "승강장 내부"
        for item in equipment:
            if item["label"] == label:
                problem = "동일 명칭 등록됨"
                break
            if (item["alignment_id"] == key and item["kind"] == "신호기"
                    and abs(item["offset_m"] - offset) <= 1e-6
                    and item["direction"] in (None, direction)):
                problem = "기존 신호기 중복"
        result.append(Candidate(alt, track_id, key, offset, direction, role, label, basis, problem))

    for direction in (1, -1):
        entry, exit_at = (start, end) if direction == 1 else (end, start)
        if track.role == "본선":
            offer("장내", direction, entry, "역내 본선 진입단")
        pivot = (start + end) / 2
        if track.platform:
            pivot = track.platform.end_m if direction == 1 else track.platform.start_m
        ahead = [(direction * (at - pivot), at, sid) for at, sid in switches
                 if direction * (at - pivot) >= 0]
        if ahead:
            _, at, sid = min(ahead)
            offset = at - direction * gap
            basis = f"P{sid} 전방 {gap:g} m"
        elif track.role == "유치선":
            continue
        elif track.platform:
            offset = pivot
            basis = "승강장 출발단"
        else:
            offset = exit_at - direction * gap
            basis = f"선로 끝 전방 {gap:g} m"
        problem = "이격 공간 부족" if direction * (offset - pivot) < 0 else ""
        offer("입환" if track.role == "유치선" else "출발", direction, offset, basis, problem)
    return tuple(result)
