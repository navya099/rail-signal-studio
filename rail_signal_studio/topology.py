"""Track graph, detection sections, and directional concept block candidates."""

from collections import defaultdict
from dataclasses import dataclass


Point = tuple[int, float]
Port = tuple[int, bool]
MAX_SEARCH_STEPS = 25_000
MAX_BLOCKS_PER_SECTION = 2_000


@dataclass(frozen=True)
class Span:
    alignment_id: int
    start_m: float
    end_m: float

    @property
    def length_m(self):
        return self.end_m - self.start_m

    def point(self, at_start):
        return self.alignment_id, self.start_m if at_start else self.end_m


@dataclass(frozen=True)
class Limit:
    point: Point
    boundary_id: int | None


@dataclass(frozen=True)
class DetectionSection:
    number: int
    spans: tuple[Span, ...]
    limits: tuple[Limit, ...]


@dataclass(frozen=True)
class BlockCandidate:
    section_number: int
    start: Limit
    end: Limit
    path: tuple[tuple[Span, bool], ...]


@dataclass(frozen=True)
class Layout:
    sections: tuple[DetectionSection, ...]
    blocks: tuple[BlockCandidate, ...]
    issues: tuple[str, ...]


def connection_positions(connection, alignments):
    branch_id = connection["branch_id"]
    branch_offset = 0.0 if connection["branch_end"] == "start" else alignments[branch_id]["length_m"]
    return (connection["host_id"], connection["host_offset_m"]), (branch_id, branch_offset)


def build_layout(alignments, connections, boundaries):
    """Cut track spans at boundaries and follow only supported turnout movements."""
    lines = {line["id"]: line for line in alignments}
    positions = {line_id: {0.0, line["length_m"]} for line_id, line in lines.items()}
    boundary_at = {(row["alignment_id"], row["offset_m"]): row["id"] for row in boundaries}
    for line_id, offset in boundary_at:
        positions[line_id].add(offset)

    aliases = {}
    switch_common = {}
    for connection in connections:
        host, branch = connection_positions(connection, lines)
        positions[host[0]].add(host[1])
        aliases[branch] = host
        switch_common[host] = (host[0], connection["common_side"] == 1)

    spans = []
    incident = defaultdict(list)
    nodes = {}
    for alignment_id, offsets in sorted(positions.items()):
        ordered = sorted(offsets)
        for start, end in zip(ordered, ordered[1:]):
            span = Span(alignment_id, start, end)
            index = len(spans)
            spans.append(span)
            for at_start in (True, False):
                port = index, at_start
                point = span.point(at_start)
                node = aliases.get(point, point)
                nodes[port] = node
                incident[node].append(port)

    limits = {}
    for port, node in nodes.items():
        if node in boundary_at or len(incident[node]) == 1:
            limits[port] = Limit(spans[port[0]].point(port[1]), boundary_at.get(node))

    sections = []
    blocks = []
    issues = []
    assigned = set()
    for seed in range(len(spans)):
        if seed in assigned:
            continue
        group = set()
        pending = [seed]
        assigned.add(seed)
        while pending:
            current = pending.pop()
            group.add(current)
            for at_start in (True, False):
                port = current, at_start
                if port in limits:
                    continue
                for index, _ in incident[nodes[port]]:
                    if index not in assigned:
                        assigned.add(index)
                        pending.append(index)

        number = len(sections) + 1
        group_spans = sorted(group)
        terminals = [port for index in group_spans for port in ((index, True), (index, False)) if port in limits]
        sections.append(DetectionSection(number, tuple(spans[i] for i in group_spans),
                                         tuple(limits[port] for port in terminals)))
        candidates = walk_blocks(number, terminals, limits, spans, nodes, incident, switch_common)
        if candidates is None:
            issues.append(f"검지구간 {number}의 경로 탐색 한도를 넘었습니다.")
        elif not candidates:
            issues.append(f"검지구간 {number}에서 양 끝이 연결되는 방향별 폐색 후보를 찾지 못했습니다.")
        else:
            blocks.extend(candidates)

    return Layout(tuple(sections), tuple(blocks), tuple(issues))


def walk_blocks(section_number, terminals, limits, spans, nodes, incident, switch_common):
    candidates = []
    remaining_steps = MAX_SEARCH_STEPS
    for origin in terminals:
        pending = [(origin, (), frozenset({nodes[origin]}))]
        while pending:
            remaining_steps -= 1
            if remaining_steps < 0:
                return None
            port, path, visited = pending.pop()
            index, forward = port
            path = (*path, (spans[index], forward))
            arrival = index, not forward
            if arrival in limits:
                candidates.append(BlockCandidate(section_number, limits[origin], limits[arrival], path))
                if len(candidates) > MAX_BLOCKS_PER_SECTION:
                    return None
                continue
            node = nodes[arrival]
            if node in visited:
                continue
            visited = visited | {node}
            common = switch_common.get(node)
            incoming = spans[index].alignment_id, arrival[1]
            for option in reversed(incident[node]):
                if option == arrival:
                    continue
                outgoing = spans[option[0]].alignment_id, option[1]
                if common is None or common in (incoming, outgoing):
                    pending.append((option, path, visited))
    return candidates
