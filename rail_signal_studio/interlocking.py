"""Concept interlocking rows derived from one alternative's current route paths."""

import csv
from collections import defaultdict
from dataclasses import dataclass

from .routes import switch_settings


HEADINGS = ("신호기", "종류", "진로", "출발 측점 (m)", "출발 방향", "도착 측점 (m)",
            "분기기 요구", "쇄정 후보 검지구간", "상충진로", "검토 상태")


@dataclass(frozen=True)
class Entry:
    route_id: int | None
    signal_id: int | None
    values: tuple[str, ...]
    review: bool


def direction_text(direction):
    return "증가" if direction == 1 else "감소"


def position(row):
    return f"{row['name']} {row['start_station_m'] + row['offset_m']:.3f}"


def build_entries(routes, paths, boundaries, devices, connections, conflicts):
    limits = {b["id"]: b for b in boundaries}
    signals = [d for d in devices if d["signal_role"]]
    opposed = defaultdict(list)
    for conflict in conflicts:
        opposed[conflict.first_id].append(routes[conflict.second_id]["name"])
        opposed[conflict.second_id].append(routes[conflict.first_id]["name"])

    entries = []
    used = set()
    for key, route in routes.items():
        start = limits[route["start_boundary_id"]]
        end = limits[route["end_boundary_id"]]
        path = paths.get(key)
        if not path:
            entries.append(Entry(key, None, ("", "", route["name"], position(start), "", position(end),
                                             "", "", "", "경로 재검토 · 상충 미산정"), True))
            continue

        first, forward = path.path[0]
        direction = 1 if forward else -1
        at_start = [s for s in signals if s["alignment_id"] == first.alignment_id
                    and abs(s["offset_m"] - start["offset_m"]) <= 1e-6]
        matches = [s for s in at_start if s["direction"] == direction]
        signal = matches[0] if len(matches) == 1 else None
        if signal:
            used.add(signal["id"])
            status = "위치·방향 일치"
        elif matches:
            status = "동일 방향 신호기 복수"
        else:
            status = "신호기 방향 불일치" if at_start else "출발점 역구내 신호기 없음"

        settings = switch_settings(path, connections)
        points = [f"P{sid} {'정위' if setting == '본선' else '반위'}" for sid, setting in settings.items()]
        entries.append(Entry(key, signal["id"] if signal else None, (
            signal["label"] if signal else "", signal["signal_role"] if signal else "", route["name"],
            position(start), direction_text(direction), position(end), ", ".join(points) or "—",
            " → ".join(map(str, path.sections)), ", ".join(opposed[key]) or "—", status,
        ), signal is None))

    for signal in signals:
        if signal["id"] not in used:
            entries.append(Entry(None, signal["id"], (
                signal["label"], signal["signal_role"], "", position(signal), direction_text(signal["direction"]),
                "", "", "", "", "연결 진로 없음",
            ), True))
    return entries


def export_csv(stream, revision, alternative, entries):
    def safe(value):
        return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value

    writer = csv.writer(stream)
    writer.writerow(("개념 연동표 · 리비전", "신호 대안", *HEADINGS))
    for entry in entries:
        writer.writerow((revision, safe(alternative), *map(safe, entry.values)))
