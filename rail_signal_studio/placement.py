"""Illustrative LOD 100 equipment templates for concept studies."""

from dataclasses import dataclass

from .topology import build_layout


PROFILES = {
    "ATS": ("신호기",),
    "ATC": ("임피던스본드",),
    "ATP": ("신호기", "발리스"),
    "KTCS-1": ("신호기", "발리스"),
    "KTCS-2": ("발리스",),
}
PREFIX = {"신호기": "S", "발리스": "B", "임피던스본드": "IB"}


@dataclass(frozen=True)
class Placement:
    alignment_id: int
    name: str
    offset: float
    station: float
    kind: str
    label: str


def propose(profile, lines, connections, boundaries, equipment):
    layout = build_layout(lines, connections, boundaries)
    if layout.issues:
        raise ValueError(layout.issues[0])
    eligible = {limit.boundary_id for block in layout.blocks for limit in (block.start, block.end)}
    manual = [item for item in equipment if not item["automatic"]]
    labels = {item["label"] for item in manual}
    result = []
    for number, boundary in enumerate(boundaries, 1):
        if boundary["id"] not in eligible:
            continue
        line, offset = boundary["alignment_id"], boundary["offset_m"]
        for kind in PROFILES[profile]:
            if any(item["alignment_id"] == line and item["kind"] == kind
                   and abs(item["offset_m"] - offset) <= 1e-6 for item in manual):
                continue
            base = f"AUTO-{PREFIX[kind]}-{number:03}"
            label = base
            suffix = 1
            while label in labels:
                label = f"{base}-{suffix}"
                suffix += 1
            labels.add(label)
            result.append(Placement(line, boundary["name"], offset, boundary["start_station_m"] + offset,
                                    kind, label))
    return tuple(result)
