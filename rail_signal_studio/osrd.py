"""Local OSRD v1.3.5 adapter for running times and timetable conflicts."""

from collections import defaultdict
from dataclasses import dataclass
from http.cookiejar import CookieJar
from math import ceil, floor, isfinite
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4
import json

from .landxml import number, point_at
from .routes import RoutePath, switch_settings
from .topology import connection_positions


OSRD_VERSION = "v1.3.5"
DEFAULT_URL = "http://127.0.0.1:4000/api"
FORWARD = "START_TO_STOP"
REVERSE = "STOP_TO_START"


def mm(metres):
    return floor(metres * 1000 + 0.5)


@dataclass
class Study:
    railjson: dict
    schedule: dict
    expected_path: list


@dataclass(frozen=True)
class GapSearch:
    requested_s: int
    step_s: int
    maximum_s: int

    def __post_init__(self):
        if (any(type(value) is not int for value in (self.requested_s, self.step_s, self.maximum_s))
                or min(self.requested_s, self.maximum_s) < 0 or self.step_s <= 0):
            raise ValueError("출발 간격과 탐색 상한은 0 이상의 정수 초, 탐색 단위는 양의 정수 초여야 합니다.")
        if max(self.requested_s, self.maximum_s) > (2**63 - 1) // 1000:
            raise ValueError("출발 간격이 OSRD의 시간 범위를 벗어납니다.")


class StudyCancelled(ValueError):
    pass


def track_slopes(profile, origin, start, end):
    """RailJSON uses per mille in track orientation, including on reverse runs."""
    result = []
    for part in profile.segments:
        left = max(start, part.start - origin)
        right = min(end, part.end - origin)
        if right <= left:
            continue
        # The midpoint grade integrates the quadratic elevation exactly.
        count = ceil((right - left) / 10) if part.rate else 1
        if count > 100_000:
            raise ValueError("종곡선 분할 수가 너무 많습니다.")
        a = left
        for i in range(1, count + 1):
            b = right if i == count else left + (right - left) * i / count
            begin, finish = mm(a) - mm(start), mm(b) - mm(start)
            if finish > begin:
                gradient = part.at(origin + (a + b) / 2)[1] * 1000
                if not isfinite(gradient):
                    raise ValueError("유효하지 않은 종단구배입니다.")
                result.append({"begin": begin / 1000, "end": finish / 1000, "gradient": gradient})
            a = b
    return result


def build_study(alignments, connections, layout, route, name, stock, speed_kmh, profiles=None):
    speed = number(speed_kmh, "제한속도")
    if speed <= 0:
        raise ValueError("제한속도는 0 km/h보다 커야 합니다.")
    stock = stock.strip()
    if not stock:
        raise ValueError("로컬 OSRD에 등록된 비전기 차량 이름을 입력해 주세요.")
    if layout.issues:
        raise ValueError("폐색 후보 탭의 검토 항목을 해결한 뒤 OSRD를 실행해 주세요.")

    lines = {row["id"]: row for row in alignments}
    if profiles is not None:
        for key, a, b in route.key:
            line = lines[key]
            profile = profiles.get(key)
            if not profile or profile.error or not profile.segments:
                raise ValueError(f"{line['name']} 선형에 유효한 설계 종단이 필요합니다.")
            origin = line["start_station_m"]
            if (mm(profile.segments[0].start - origin) > mm(min(a, b))
                    or mm(profile.segments[-1].end - origin) < mm(max(a, b))):
                raise ValueError(f"{line['name']} 종단이 선택한 진로 전체를 포함하지 않습니다.")
    points = {row["id"]: json.loads(row["plan_points"]) for row in alignments}
    cuts = {key: {0.0, row["length_m"]} for key, row in lines.items()}
    connections_at = [(row, *connection_positions(row, lines)) for row in connections]
    connected = {point for _, host, branch in connections_at for point in (host, branch)}
    aliases = {branch: host for _, host, branch in connections_at}
    for _, (line, offset), _ in connections_at:
        cuts[line].add(offset)

    # OSRD's geometry is only for display here. RailJSON track lengths continue
    # to use the original LandXML distances, independent of these coordinates.
    east0, north0 = next(iter(points.values()))[0][1:]
    track_sections = []
    tracks = defaultdict(list)
    endpoints = {}
    for line, distances in sorted(cuts.items()):
        distances = sorted(distances)
        for index, (start, end) in enumerate(zip(distances, distances[1:]), 1):
            track_id = f"T{line}_{index}"
            length = (mm(end) - mm(start)) / 1000
            if length <= 0:
                raise ValueError("OSRD에서 1 mm 미만으로 반올림되는 선로가 있습니다.")
            tracks[line].append((start, end, track_id))
            endpoints[line, start, "BEGIN"] = {"track": track_id, "endpoint": "BEGIN"}
            endpoints[line, end, "END"] = {"track": track_id, "endpoint": "END"}

            def endpoint(offset):
                other_line, other_offset = aliases.get((line, offset), (line, offset))
                return point_at(points[other_line], other_offset)

            coords = [endpoint(start), *(p[1:] for p in points[line] if start < p[0] < end), endpoint(end)]
            geo = [[(e - east0) / 111_320, (n - north0) / 111_320] for e, n in coords]
            if any(abs(x) > 180 or abs(y) > 90 for x, y in geo):
                raise ValueError("선형의 좌표 범위가 너무 커 OSRD 개략 도면으로 변환할 수 없습니다.")
            slopes = []
            if profiles and line in profiles:
                slopes = track_slopes(profiles[line], lines[line]["start_station_m"], start, end)
            track_sections.append({
                "id": track_id, "length": length, "curves": [], "slopes": slopes, "loading_gauge_limits": [],
                "geo": {"type": "LineString", "coordinates": geo}, "extensions": {},
            })

    def location(line, offset, *, ending=False):
        for start, end, track_id in tracks[line]:
            if start < offset < end or offset == (end if ending else start):
                return track_id, mm(offset) - mm(start)
        raise ValueError("OSRD 선로에서 진로 측점을 찾을 수 없습니다.")

    switches = []
    for row, (line, offset), (branch_line, branch_offset) in connections_at:
        common = "END" if row["common_side"] == -1 else "BEGIN"
        other = "BEGIN" if common == "END" else "END"
        branch_side = "BEGIN" if row["branch_end"] == "start" else "END"
        switches.append({
            "id": f"P{row['id']}", "switch_type": "point_switch", "group_change_delay": 0,
            "ports": {"A": endpoints[line, offset, common], "B1": endpoints[line, offset, other],
                      "B2": endpoints[branch_line, branch_offset, branch_side]},
        })

    buffer_stops = []
    waypoints = {}
    occupied_offsets = defaultdict(set)
    track_lengths = {row["id"]: row["length"] for row in track_sections}
    for line, row in lines.items():
        for offset in (0.0, row["length_m"]):
            if (line, offset) in connected:
                continue
            track_id, offset_mm = location(line, offset, ending=offset != 0)
            end = "end" if offset else "start"
            marker = {"id": f"BS{line}_{end}", "track": track_id, "position": offset_mm / 1000}
            buffer_stops.append(marker)
            waypoints[line, offset] = {"id": marker["id"], "type": "BufferStop"}
            occupied_offsets[track_id].add(offset_mm)

    detectors = []
    for limit in {limit for section in layout.sections for limit in section.limits}:
        if limit.point in waypoints:
            continue
        track_id, offset_mm = location(*limit.point)
        if offset_mm in (0, mm(track_lengths[track_id])) or offset_mm in occupied_offsets[track_id]:
            raise ValueError("검지 경계가 OSRD의 1 mm 단위에서 다른 경계 또는 선로 끝과 겹칩니다.")
        marker = {"id": f"D{limit.boundary_id}", "track": track_id, "position": offset_mm / 1000}
        detectors.append(marker)
        waypoints[limit.point] = {"id": marker["id"], "type": "Detector"}
        occupied_offsets[track_id].add(offset_mm)

    signals = []
    for detector in sorted(detectors, key=lambda row: row["id"]):
        track_id, position = detector["track"], mm(detector["position"])
        nearby = occupied_offsets[track_id] | {0, mm(track_lengths[track_id])}
        for direction, sign in ((FORWARD, -1), (REVERSE, 1)):
            gap = min(abs(offset - position) for offset in nearby if (offset - position) * sign > 0)
            if gap < 2:
                raise ValueError("검지 경계 간격이 좁아 OSRD 모의용 신호를 배치할 수 없습니다.")
            signals.append({
                "id": f"S{detector['id']}_{sign}", "track": track_id, "direction": direction,
                "position": (position + sign * min(20_000, gap // 3 or 1)) / 1000, "sight_distance": 400,
                "logical_signals": [{"signaling_system": "BAL", "next_signaling_systems": ["BAL"],
                                     "settings": {"Nf": "true"}, "default_parameters": {"jaune_cli": "false"},
                                     "conditional_parameters": []}],
            })

    osrd_routes = [{
        "id": f"R{i}", "entry_point": waypoints[block.start.point], "exit_point": waypoints[block.end.point],
        "entry_point_direction": FORWARD if block.path[0][1] else REVERSE, "release_detectors": [],
        "switches_directions": {f"P{key}": "A_B1" if setting == "본선" else "A_B2"
                                for key, setting in switch_settings(RoutePath((block,)), connections).items()},
    } for i, block in enumerate(layout.blocks, 1)]

    path = []
    for span, forward in route.path:
        track_id, start = location(span.alignment_id, span.start_m)
        end_track, end = location(span.alignment_id, span.end_m, ending=True)
        if end_track != track_id or end <= start:
            raise ValueError("OSRD 1 mm 단위에서 진로에 유효하지 않은 선로 범위가 있습니다.")
        if path and path[-1][0] == track_id:
            _, previous_begin, previous_end, direction = path[-1]
            path[-1] = (track_id, min(start, previous_begin), max(end, previous_end), direction)
        else:
            path.append((track_id, start, end, FORWARD if forward else REVERSE))

    first, last = path[0], path[-1]
    locations = [(first[0], first[1] if first[3] == FORWARD else first[2])]
    locations.extend((track, start + (end - start) // 2) for track, start, end, _ in path if end - start > 1)
    locations.append((last[0], last[2] if last[3] == FORWARD else last[1]))
    schedule = {
        "train_name": name, "rolling_stock_name": stock, "start_time": 0,
        "constraint_distribution": "STANDARD",
        "path": [{"key": f"wp{i}", "location": {"type": "track_offset", "track": track, "offset": offset}}
                 for i, (track, offset) in enumerate(locations)],
        "schedule": [{"at": f"wp{len(locations) - 1}", "stop_for": "PT0S"}],
    }
    railjson = {
        "version": "3.5.3", "track_sections": track_sections, "switches": switches,
        "detectors": sorted(detectors, key=lambda row: row["id"]), "buffer_stops": buffer_stops,
        "routes": osrd_routes, "signals": signals,
        "speed_sections": [{
            "id": "concept_speed", "speed_limit": speed / 3.6, "speed_limit_by_tag": {},
            "track_ranges": [{"track": row["id"], "begin": 0.0, "end": row["length"], "applicable_directions": "BOTH"}
                             for row in track_sections],
        }],
        "operational_points": [], "extended_switch_types": [], "neutral_sections": [],
        "electrifications": [], "level_crossings": [],
    }
    return Study(railjson, schedule, path)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


class OsrdHttpError(ValueError):
    def __init__(self, status, path, detail):
        self.status = status
        super().__init__(f"로컬 OSRD HTTP {status} ({path}) · {detail}")


def object_id(value):
    if type(value) is not int or value <= 0:
        raise ValueError(f"OSRD {OSRD_VERSION} 응답의 항목 ID가 유효하지 않습니다.")
    return value


class OsrdClient:
    def __init__(self, url):
        parsed = urlsplit(url.strip())
        if (parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "::1", "localhost"}
                or parsed.username is not None or parsed.query or parsed.fragment):
            raise ValueError("OSRD 주소는 이 PC의 HTTP 주소여야 합니다.")
        # Accessing .port also validates malformed ports before a request is sent.
        _ = parsed.port
        self.url = url.strip().rstrip("/")
        self.gateway = f"http://{parsed.netloc}" if parsed.path.rstrip("/") == "/api" else None
        self.opener = build_opener(ProxyHandler({}), NoRedirect(), HTTPCookieProcessor(CookieJar()))

    def request(self, method, path, payload=None, timeout=60, *, base=None):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = Request((base or self.url) + path, data, {"Content-Type": "application/json"}, method=method)
        try:
            with self.opener.open(request, timeout=timeout) as response:
                return None if response.status == 204 else json.load(response)
        except HTTPError as error:
            with error:
                detail = error.read(2048).decode("utf-8", errors="replace").strip()
            raise OsrdHttpError(error.code, path.split("?")[0], detail[:350]) from error
        except (URLError, TimeoutError, OSError) as error:
            raise ValueError(f"로컬 OSRD에 연결할 수 없습니다 ({error}).") from error
        except (UnicodeError, json.JSONDecodeError) as error:
            raise ValueError("OSRD 응답을 읽을 수 없습니다. API 주소와 버전을 확인해 주세요.") from error

    def run(self, study):
        def simulate(schedules, _timetable, query):
            train, = schedules
            return self._simulate(study, object_id(train["id"]), query)

        return self._run_timetable(study.railjson, [study.schedule], simulate)

    def run_pair(self, first, second, search, *, cancelled=lambda: False, progress=lambda *_: None):
        if first.railjson != second.railjson:
            raise ValueError("두 열차는 같은 신호 대안과 개념 제한속도를 사용해야 합니다.")
        schedules = [
            {**first.schedule, "train_name": "Rail Signal Studio A", "start_time": 0},
            {**second.schedule, "train_name": "Rail Signal Studio B", "start_time": search.requested_s * 1000},
        ]

        def check_cancelled():
            if cancelled():
                raise StudyCancelled("두 열차 경합 검토를 취소했습니다.")

        def review(trains, timetable_id, query):
            by_name = {row["train_name"]: object_id(row["id"]) for row in trains}
            first_id, second_id = [by_name[row["train_name"]] for row in schedules]
            if first_id == second_id:
                raise ValueError("OSRD가 서로 다른 열차 일정 ID를 반환하지 않았습니다.")
            train_ids = {first_id, second_id}
            members = self.request("GET", f"/timetable/{timetable_id}/train_schedules")
            if {object_id(train["id"]) for train in members["results"]} != train_ids:
                raise ValueError("OSRD 시간표에 요청한 두 열차가 모두 포함되지 않았습니다.")
            check_cancelled()
            self._simulate(first, first_id, query, occupancy_required=True)
            check_cancelled()
            self._simulate(second, second_id, query, occupancy_required=True)
            current_gap = search.requested_s
            evaluated = 0

            def conflicts_at(gap, stage):
                nonlocal current_gap, evaluated
                check_cancelled()
                progress(stage, gap)
                check_cancelled()
                if gap != current_gap:
                    moved = {**schedules[1], "start_time": gap * 1000}
                    self.request("PUT", f"/train_schedules/{second_id}/", moved)
                    current_gap = gap
                    check_cancelled()
                conflicts = self.request("GET", f"/timetable/{timetable_id}/conflicts?{query}")
                check_cancelled()
                evaluated += 1
                return read_conflicts(conflicts, train_ids)

            requested_conflicts = conflicts_at(search.requested_s, "입력 간격 검토")
            first_free = None
            tested = 0
            for gap in range(0, search.maximum_s + 1, search.step_s):
                check_cancelled()
                conflicts = requested_conflicts if gap == search.requested_s else conflicts_at(gap, "출발 간격 탐색")
                tested += 1
                if not conflicts:
                    first_free = gap
                    break
            return {
                "requested_conflicts": requested_conflicts,
                "first_free_s": first_free,
                "tested_grid_points": tested,
                "evaluated_gaps": evaluated,
            }

        check_cancelled()
        return self._run_timetable(first.railjson, schedules, review, link_timetable=True)

    def _run_timetable(self, railjson, schedules, operation, *, link_timetable=False):
        infra_id = set_id = timetable_id = None
        temporary_name = "Rail Signal Studio " + uuid4().hex[:10]
        cleanup_notes = []
        try:
            query = urlencode({"name": temporary_name, "generate_data": "true"})
            import_path = f"/infra/railjson?{query}"
            try:
                infra = self.request("POST", import_path, railjson)
            except OsrdHttpError as error:
                if error.status not in (401, 403) or self.gateway is None:
                    raise
                login = self.request("POST", "/auth/provider/mock/login", {}, base=self.gateway)
                if login.get("type") != "success":
                    raise ValueError("로컬 OSRD 게이트웨이의 개발용 로그인에 실패했습니다.")
                infra = self.request("POST", import_path, railjson)
            infra_id = object_id(infra["infra"])
            schedule_set = self.request("POST", "/train_schedule_sets/", {
                "name": temporary_name, "description": "Temporary concept study",
                "published": False, "timetable_type": "CALENDAR",
            })
            set_id = object_id(schedule_set["id"])
            trains = self.request("POST", f"/train_schedule_sets/{set_id}/train_schedules", schedules)
            if not isinstance(trains, list) or len(trains) != len(schedules):
                raise ValueError("OSRD에서 요청한 열차 일정을 모두 생성하지 못했습니다.")
            if link_timetable:
                timetable = self.request("POST", "/timetable/", {
                    "timetable_name": temporary_name, "timetable_type": "CALENDAR",
                })
                timetable_id = object_id(timetable["timetable_id"])
                self.request("POST", f"/timetable/{timetable_id}/train_schedule_sets", {
                    "train_schedule_set_ids": [set_id],
                })
            query = urlencode({"infra_id": infra_id})
            result = operation(trains, timetable_id, query)
        except (KeyError, TypeError, IndexError, AttributeError) as error:
            failure = ValueError(f"OSRD {OSRD_VERSION} 응답 형식을 확인해 주세요.")
            failure.__cause__ = error
        except ValueError as error:
            failure = error
        else:
            failure = None
        finally:
            for path, key, suffix in (("/timetable/", timetable_id, "/"),
                                      ("/train_schedule_sets/", set_id, ""), ("/infra/", infra_id, "/")):
                if key is not None:
                    try:
                        self.request("DELETE", path + str(key) + suffix, timeout=5)
                    except ValueError:
                        cleanup_notes.append(f"{path}{key}")
        if failure is not None:
            if cleanup_notes:
                raise ValueError(f"{failure} · OSRD 임시 항목 정리 실패 {', '.join(cleanup_notes)}") from failure
            raise failure
        return result, cleanup_notes

    def _simulate(self, study, train_id, query, *, occupancy_required=False):
        prefix = f"/train_schedules/{train_id}"
        path = self.request("GET", f"{prefix}/path?{query}")
        if path["status"] != "success":
            details = path.get("error_type") or path.get("failed_status") or path["status"]
            raise ValueError(f"OSRD 경로 계산 실패 · {details}")
        actual = [(row["track_section"], row["begin"], row["end"], row["direction"])
                  for row in path["path"]["track_section_ranges"]]
        if actual != study.expected_path:
            raise ValueError("OSRD가 계획 진로와 다른 경로를 선택했습니다.")
        result = self.request("GET", f"{prefix}/simulation?{query}")
        if result["status"] != "success":
            detail = result.get("core_error") or result.get("pathfinding_failed")
            raise ValueError(f"OSRD 운전시분 계산 실패 · {str(detail or result['status'])[:300]}")
        output = result["final_output"]
        samples = read_samples(output)
        if abs(samples[-1][1] - sum(end - start for _, start, end, _ in actual)) > 2:
            raise ValueError("OSRD 운전 결과의 최종 거리가 선택한 진로와 일치하지 않습니다.")
        if occupancy_required and not output.get("spacing_requirements"):
            raise ValueError("OSRD가 열차의 점유 요구를 반환하지 않아 경합을 확인할 수 없습니다.")
        return samples


def read_conflicts(response, train_ids):
    if not isinstance(response, list):
        raise ValueError("OSRD에서 경합 목록을 받지 못했습니다.")
    conflicts = []
    for row in response:
        involved = {object_id(item["train_schedule_id"]) for item in row["train_ids"]}
        kind, start, duration = row["conflict_type"], row["start_time"], row["duration"]
        if (involved != train_ids or kind not in {"Spacing", "Routing"} or row["work_schedule_ids"]
                or type(start) is not int or type(duration) is not int or duration < 0):
            raise ValueError("OSRD 경합 결과가 요청한 두 열차의 시간표와 일치하지 않습니다.")
        requirements = []
        for requirement in row["requirements"]:
            zone, zone_start, zone_duration = (requirement[key] for key in ("zone", "start_time", "duration"))
            if (not isinstance(zone, str) or type(zone_start) is not int
                    or type(zone_duration) is not int or zone_duration < 0):
                raise ValueError("OSRD 경합의 점유구간 정보가 유효하지 않습니다.")
            requirements.append({"zone": zone, "start_ms": zone_start, "end_ms": zone_start + zone_duration})
        conflicts.append({"type": kind, "start_ms": start, "end_ms": start + duration, "requirements": requirements})
    return sorted(conflicts, key=lambda row: (row["start_ms"], row["end_ms"], row["type"]))


def read_samples(output):
    times, positions, speeds = (output[key] for key in ("times", "positions", "speeds"))
    if not (2 <= len(times) == len(positions) == len(speeds)) or times[0] != 0 or positions[0] != 0:
        raise ValueError("OSRD 응답에 유효한 시공간 표본이 없습니다.")
    previous_time = previous_position = 0
    samples = []
    for time, position, speed in zip(times, positions, speeds):
        if (type(time) is not int or type(position) is not int or time < previous_time or position < previous_position
                or type(speed) not in (int, float) or not isfinite(speed) or speed < 0):
            raise ValueError("OSRD 응답에 유효하지 않은 시공간 표본이 있습니다.")
        previous_time, previous_position = time, position
        samples.append((time, position, speed))
    if not previous_time or not previous_position:
        raise ValueError("OSRD 운전시분 또는 거리가 0입니다.")
    return samples
