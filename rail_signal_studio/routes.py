"""Concept routes through detection sections and their shared resources."""

from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations, pairwise

from .topology import BlockCandidate


MAX_ROUTE_STEPS = 25_000
MAX_ROUTE_OPTIONS = 100


@dataclass(frozen=True)
class RoutePath:
    blocks: tuple[BlockCandidate, ...]

    @property
    def path(self):
        return tuple(leg for block in self.blocks for leg in block.path)

    @property
    def sections(self):
        return tuple(dict.fromkeys(block.section_number for block in self.blocks))

    @property
    def key(self):
        """Identify the physical path across edits to intermediate detection boundaries."""
        ranges = []
        for span, forward in self.path:
            start = span.point(forward)[1]
            end = span.point(not forward)[1]
            if ranges and ranges[-1][0] == span.alignment_id and ranges[-1][2] == start:
                ranges[-1] = span.alignment_id, ranges[-1][1], end
            else:
                ranges.append((span.alignment_id, start, end))
        return tuple(ranges)


@dataclass(frozen=True)
class Conflict:
    first_id: int
    second_id: int
    sections: tuple[int, ...]
    switches: tuple[int, ...]


def find_routes(layout, start_id, end_id):
    if start_id == end_id:
        raise ValueError("서로 다른 출발·도착 경계를 선택해 주세요.")
    departures = defaultdict(list)
    for block in layout.blocks:
        if block.start.boundary_id is not None:
            departures[block.start.boundary_id].append(block)
    pending = [((), frozenset(), block) for block in reversed(departures[start_id])]
    options = []
    remaining = MAX_ROUTE_STEPS
    while pending:
        remaining -= 1
        if remaining < 0:
            raise ValueError("진로 탐색 한도를 넘었습니다. 출발·도착 범위를 좁혀 주세요.")
        previous, used, block = pending.pop()
        spans = frozenset(span for span, _ in block.path)
        if used & spans:
            continue
        blocks = (*previous, block)
        if block.end.boundary_id == end_id:
            options.append(RoutePath(blocks))
            if len(options) > MAX_ROUTE_OPTIONS:
                raise ValueError("진로 후보가 너무 많습니다. 출발·도착 범위를 좁혀 주세요.")
            continue
        if block.end.boundary_id is None or block.end.boundary_id == start_id:
            continue
        used = used | spans
        last_span, last_direction = block.path[-1]
        for following in reversed(departures[block.end.boundary_id]):
            first_span, first_direction = following.path[0]
            if first_span.alignment_id == last_span.alignment_id and first_direction == last_direction:
                pending.append((blocks, used, following))
    return options


def switch_settings(path, connections):
    by_host = {(row["host_id"], row["host_offset_m"]): row for row in connections}
    settings = {}
    for (before, forward), (after, onward) in pairwise(path.path):
        incoming = before.point(not forward)
        outgoing = after.point(onward)
        switch = by_host.get(incoming) or by_host.get(outgoing)
        if switch is not None:
            settings[switch["id"]] = "본선" if before.alignment_id == after.alignment_id else "분기"
    return settings


def find_conflicts(resolved_routes, connections):
    resources = [
        (route_id, set(path.sections), switch_settings(path, connections))
        for route_id, path in resolved_routes.items()
    ]
    conflicts = []
    for (first, occupied, settings), (second, other_occupied, other_settings) in combinations(resources, 2):
        sections = tuple(sorted(occupied & other_occupied))
        switches = tuple(sorted(key for key in settings.keys() & other_settings.keys()
                                if settings[key] != other_settings[key]))
        if sections or switches:
            conflicts.append(Conflict(first, second, sections, switches))
    return conflicts
