"""Non-geographic signal diagram. Only explicit switch endpoints connect lanes."""

from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import pairwise

from .topology import connection_positions


@dataclass(frozen=True)
class Lane:
    y: int
    offsets: list[float]
    pixels: list[float]

    def offset_at(self, x):
        if not self.pixels[0] <= x <= self.pixels[-1]:
            return None
        i = min(len(self.pixels) - 2, bisect_right(self.pixels, x) - 1)
        ratio = (x - self.pixels[i]) / (self.pixels[i + 1] - self.pixels[i])
        return self.offsets[i] + ratio * (self.offsets[i + 1] - self.offsets[i])


def layout_lanes(lines, layout, devices, tracks, width):
    knots = {key: {0.0, line["length_m"]} for key, line in lines.items()}
    for section in layout.sections:
        for span in section.spans:
            knots[span.alignment_id].update((span.start_m, span.end_m))
    for track in tracks:
        for span in (track.span, track.platform):
            if span:
                knots[span.alignment_id].update((span.start_m, span.end_m))
    stacks = Counter((d["alignment_id"], d["offset_m"]) for d in devices)
    levels = defaultdict(int)
    for (key, offset), count in stacks.items():
        knots[key].add(offset)
        levels[key] = max(levels[key], count)

    lanes = {}
    top = 0
    for key, points in knots.items():
        offsets = sorted(points)
        length = offsets[-1]
        # Reserve label space even when nearby objects are only centimetres apart.
        scale = max(0, width - 165 - 92 * (len(offsets)-1)) / length
        pixels = [105 + i * 92 + offset * scale for i, offset in enumerate(offsets)]
        y = top + 69 + 19 * max(0, levels[key] - 1)
        lanes[key] = Lane(y, offsets, pixels)
        top = y + 77
    return lanes


class Schematic:
    def __init__(self, studio):
        self.studio = studio
        self.canvas = studio.canvas
        self.lanes = {}
        self.x = {}

    def span(self, span, color, forward=None, width=5):
        key = span.alignment_id
        y = self.lanes[key].y
        a, b = self.x[key, span.start_m], self.x[key, span.end_m]
        if forward is False:
            a, b = b, a
        self.canvas.create_line(a, y, b, y, fill=color, width=width,
                                arrow="none" if forward is None else "last", tags="rail")

    def highlight_connections(self, path, color, width):
        for (first, forward), (second, onward) in pairwise(path):
            if first.alignment_id == second.alignment_id:
                continue
            pair = (first.point(not forward), second.point(onward))
            coords, tag = self.links[pair]
            self.canvas.create_line(*coords, fill=color, width=width, dash=(6, 3), tags=tag)

    def draw(self):
        s, c = self.studio, self.canvas
        self.lanes = layout_lanes(s.lines, s.layout, s.devices, s.stations.tracks.values(), c.winfo_width())
        self.links = {}
        self.x = {(key, at): x for key, lane in self.lanes.items() for at, x in zip(lane.offsets, lane.pixels)}
        active = s.selected(s.alignment, s.alignments)
        right = max(lane.pixels[-1] for lane in self.lanes.values()) + 60
        bottom = max(lane.y for lane in self.lanes.values()) + 77
        c.configure(scrollregion=(0, 0, right, bottom))
        for key, lane in self.lanes.items():
            line = s.lines[key]
            y = lane.y
            if active and key == active["id"]:
                c.create_rectangle(0, y-64, right, y+73, fill="#eaf2fa", outline="")
            c.create_text(8, y-10, anchor="w", text=line["name"], width=90, fill="#174673")
            c.create_text(8, y+14, anchor="w", text=f"#{key}  →", fill="#607389")
            for x, at in zip(lane.pixels, lane.offsets):
                c.create_text(x, y+58, text=f"{line['start_station_m']+at:.3f}", fill="#52657a")
        for switch in s.connections:
            host, branch = connection_positions(switch, s.lines)
            x, y = self.x[host], self.lanes[host[0]].y
            bx, by = self.x[branch], self.lanes[branch[0]].y
            tag = f"switch-{switch['id']}"
            sign = 1 if by > y else -1
            coords = (x, y, x - switch["common_side"] * 35, y + sign * 35, bx, by - sign * 35, bx, by)
            self.links[host, branch] = self.links[branch, host] = (coords, tag)
            c.create_line(*coords, fill="#197d82", dash=(6, 3), width=2, tags=tag)
        for section in s.layout.sections:
            for part in section.spans:
                self.span(part, "#27486c" if section.number % 2 else "#647d98")
                key = part.alignment_id
                middle = (self.x[key, part.start_m] + self.x[key, part.end_m]) / 2
                c.create_text(middle, self.lanes[key].y+14, text=f"검지 {section.number}",
                              fill="#294861", tags=f"section-{section.number}")
        for key, track in s.stations.tracks.items():
            span = track.span
            line = span.alignment_id
            y = self.lanes[line].y
            a, b = self.x[line, span.start_m], self.x[line, span.end_m]
            tag = f"track-{key}"
            c.create_line(a, y+28, b, y+28, width=2, fill="#775299", tags=tag)
            c.create_text((a+b)/2, y+39, text=f"{track.station} · {track.label}", fill="#674391", tags=tag)
            if track.platform:
                left, right_edge = self.x[line, track.platform.start_m], self.x[line, track.platform.end_m]
                c.create_rectangle(left, y-14, right_edge, y-7, fill="#ffc879", outline="#bf751c", tags=tag)
        s.draw_layout_selection(None)
        for switch in s.connections:
            for point in connection_positions(switch, s.lines):
                x, y = self.x[point], self.lanes[point[0]].y
                tag = f"switch-{switch['id']}"
                color = "#b3420c" if str(switch["id"]) in s.connection_table.selection() else "#006267"
                c.create_polygon(x-7, y, x, y-7, x+7, y, x, y+7, fill=color, tags=tag)
                c.create_text(x, y+14, text=f"P{switch['id']}", fill=color, tags=tag)
        for row in s.boundaries:
            key = row["alignment_id"]
            x, y = self.x[key, row["offset_m"]], self.lanes[key].y
            tag = f"boundary-{row['id']}"
            color = "#b3420c" if str(row["id"]) in s.table.selection() else "#163651"
            c.create_line(x, y-9, x, y+9, fill=color, width=3, tags=tag)
            c.create_text(x, y+15, text=f"B{row['id']}", fill=color, tags=tag)
        counts = Counter()
        for item in s.devices:
            point = item["alignment_id"], item["offset_m"]
            x, y = self.x[point], self.lanes[point[0]].y
            tag = f"device-{item['id']}"
            color = "#b3420c" if str(item["id"]) in s.device_table.selection() else "#653e85"
            level = y - 27 - counts[point] * 19
            if not counts[point]:
                c.create_line(x, y-11, x, level+7, fill=color, tags=tag)
            counts[point] += 1
            symbol = {"신호기": "●", "기구함": "■", "발리스": "▲", "임피던스본드": "◆"}[item["kind"]]
            if item["direction"]:
                symbol = item["signal_role"][0] + ("▶" if item["direction"] == 1 else "◀")
            label = item["label"]
            c.create_text(x, level, text=symbol + " " + (label if len(label) <= 7 else label[:6]+"…"),
                          fill=color, tags=tag)

    def click(self, event):
        s, c = self.studio, self.canvas
        x, y = c.canvasx(event.x), c.canvasy(event.y)
        targets = {"switch": (s.connection_tab, s.connection_table), "section": (s.section_tab, s.section_table),
                   "track": (s.stations, s.stations.table)}
        for tag in c.gettags("current"):
            kind, _, row = tag.partition("-")
            if kind in ("boundary", "device"):
                items = s.boundaries if kind == "boundary" else s.devices
                item = next(d for d in items if d["id"] == int(row))
                self.pick_station(item["alignment_id"], item["offset_m"])
                return
            if kind in targets:
                tab, table = targets[kind]
                s.tray.select(tab)
                table.selection_set(row)
                table.see(row)
                return
        for key, lane in self.lanes.items():
            offset = lane.offset_at(x)
            if offset is not None and abs(y-lane.y) <= 7:
                self.pick_station(key, offset)
                s.refresh_selection()
                return

    def pick_station(self, key, offset):
        s = self.studio
        line = s.lines[key]
        station = line["start_station_m"] + offset
        s.alignment.current(list(s.lines).index(key))
        for entry in (s.station, s.device_station):
            entry.delete(0, "end")
            entry.insert(0, str(station))
        s.status.set(f"{line['name']} {station:.3f} m · 측점 확인 후 경계 추가 또는 신호 설비 배치를 누르세요.")
