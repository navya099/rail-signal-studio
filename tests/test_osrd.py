from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.parse import parse_qs, urlsplit

from rail_signal_studio.osrd import GapSearch, OsrdClient, Study, StudyCancelled, build_study, read_samples
from rail_signal_studio.project import Project
from rail_signal_studio.routes import find_routes
from rail_signal_studio.topology import build_layout
from rail_signal_studio.traffic_comparison import comparable_runs, comparison_rows


SAMPLE = Path(__file__).resolve().parents[1] / "examples" / "sample-line.xml"


def example_study(project):
    revision = project.import_landxml(SAMPLE)
    main, siding = [row["id"] for row in project.alignments(revision)]
    revision = project.add_connection(revision, main, 1100, siding, "start", -1)
    alignments, connections = project.alignments(revision), project.connections(revision)
    main, siding = [row["id"] for row in alignments]
    alternative = project.alternatives(revision)[0]["id"]
    start = project.add_boundary(alternative, main, 1050)
    project.add_boundary(alternative, main, 1075)
    project.add_boundary(alternative, main, 1200)
    end = project.add_boundary(alternative, siding, 1150)
    layout = build_layout(alignments, connections, project.boundaries(alternative))
    route, = find_routes(layout, start, end)
    return alternative, build_study(alignments, connections, layout, route, "R-01", "DMU Regional train", 80)


class StudyTests(unittest.TestCase):
    def test_grade_projection_at_turnout_and_reverse(self):
        with TemporaryDirectory() as path:
            project = Project(Path(path), create=True)
            try:
                parent = project.import_landxml(SAMPLE.with_name("sample-profile.xml"))
                main, siding = [r["id"] for r in project.alignments(parent)]
                rev = project.add_connection(parent, main, 1100, siding, "start", -1)
                lines, switches = project.alignments(rev), project.connections(rev)
                main = lines[0]["id"]
                alt = project.alternatives(rev)[0]["id"]
                a = project.add_boundary(alt, main, 1050)
                b = project.add_boundary(alt, main, 2200)
                layout = build_layout(lines, switches, project.boundaries(alt))
                profile, = project.profiles(main)
                forward, = find_routes(layout, a, b)
                reverse, = find_routes(layout, b, a)
                def study(route, profiles):
                    return build_study(lines, switches, layout, route, "R", "DMU", 80, profiles)

                graded = study(forward, {main: profile})
                back = study(reverse, {main: profile})
                self.assertEqual(graded.railjson, back.railjson)
                self.assertEqual(back.expected_path[0][-1], "STOP_TO_START")
                one, two, unused = graded.railjson["track_sections"]
                self.assertEqual(one["slopes"], [{"begin": 0, "end": 100, "gradient": 20}])
                self.assertEqual(two["slopes"][0], {"begin": 0, "end": 300, "gradient": 20})
                self.assertEqual(unused["slopes"], [])
                slopes = two["slopes"]
                self.assertAlmostEqual(slopes[1]["gradient"], 19.25)
                self.assertEqual(slopes[-1]["end"], two["length"])
                self.assertTrue(all(x["end"] == y["begin"] for x, y in zip(slopes, slopes[1:])))
                rise = sum((s["end"] - s["begin"]) * s["gradient"] / 1000 for s in slopes)
                self.assertAlmostEqual(rise, 109.40204 - 102)
                self.assertFalse(study(forward, None).railjson["track_sections"][0]["slopes"])
                with self.assertRaisesRegex(ValueError, "설계 종단"):
                    study(forward, {})
                with self.assertRaisesRegex(ValueError, "전체"):
                    study(forward, {main: replace(profile, segments=profile.segments[1:])})
            finally:
                project.close()

    def test_exports_turnout_and_expected_route_with_millimetre_offsets(self):
        with TemporaryDirectory() as path:
            project = Project(Path(path), create=True)
            try:
                _, study = example_study(project)
            finally:
                project.close()
        railjson = study.railjson
        self.assertEqual(railjson["version"], "3.5.3")
        switch, = railjson["switches"]
        self.assertEqual({key: item["endpoint"] for key, item in switch["ports"].items()},
                         {"A": "END", "B1": "BEGIN", "B2": "BEGIN"})
        self.assertEqual(len(railjson["track_sections"]), 3)
        self.assertEqual(len(railjson["detectors"]), 4)
        self.assertEqual(len(railjson["signals"]), 8)
        self.assertTrue(any(route["switches_directions"] == {switch["id"]: "A_B2"} for route in railjson["routes"]))
        first, last = study.expected_path
        self.assertEqual(first[1:], (50_000, 100_000, "START_TO_STOP"))
        self.assertEqual(last[1:], (0, 150_000, "START_TO_STOP"))
        self.assertEqual(study.schedule["path"][-1]["location"]["offset"], 150_000)

    def test_run_history_reopens_in_original_alternative(self):
        with TemporaryDirectory() as path:
            project = Project(Path(path), create=True)
            try:
                alternative, _ = example_study(project)
                snapshot = {"route_name": "R-01", "engine": "v1.3.5"}
                samples = [(0, 0, 0), (20_000, 200_000, 0)]
                result = project.add_simulation_run(alternative, snapshot, samples)
                traffic_inputs = {"route_names": ["R-01", "R-01"], "requested_s": 20}
                traffic_result = {"first_free_s": 40, "requested_conflicts": []}
                project.add_traffic_run(alternative, traffic_inputs, traffic_result)
            finally:
                project.close()
            with_project = Project(Path(path))
            try:
                row, = with_project.simulation_runs(alternative)
                self.assertEqual(row["id"], result)
                self.assertEqual(json.loads(row["inputs_json"]), snapshot)
                self.assertEqual(json.loads(row["samples_json"])[-1], [20_000, 200_000, 0])
                self.assertEqual(with_project.simulation_runs(1), [])
                row, = with_project.traffic_runs(alternative)
                self.assertEqual(json.loads(row["inputs_json"]), traffic_inputs)
                self.assertEqual(json.loads(row["result_json"]), traffic_result)
                self.assertEqual(with_project.traffic_runs(1), [])
            finally:
                with_project.close()

    def test_rejects_invalid_report(self):
        with self.assertRaises(ValueError):
            read_samples({"times": [0, 6, 5], "positions": [0, 100, 150], "speeds": [0, 10, 0]})

    def test_compares_same_revision_and_ordered_physical_paths_only(self):
        with TemporaryDirectory() as path:
            project = Project(Path(path), create=True)
            try:
                original = project.import_landxml(SAMPLE)
                main, siding = [row["id"] for row in project.alignments(original)]
                revision = project.add_connection(original, main, 1100, siding, "start", -1)
                baseline = project.alternatives(revision)[0]["id"]
                peer = project.add_alternative(revision, "폐색안 B")
                another_revision = project.alternatives(original)[0]["id"]
                main = project.alignments(revision)[0]["id"]
                inputs = {"engine": "v1.3.5", "stock": "DMU", "speed_kmh": 80, "requested_s": 30,
                          "step_s": 10, "maximum_s": 60, "route_paths": [[[main, 20, 90]], [[main, 90, 20]]]}
                base_result = {"first_free_s": 40, "requested_conflicts": [{}]}
                peer_result = {"first_free_s": 0, "requested_conflicts": []}
                project.add_traffic_run(another_revision, inputs, peer_result)
                project.add_traffic_run(baseline, inputs, base_result)
                peer_id = project.add_traffic_run(peer, {**inputs, "route_names": ["B1", "B2"]}, peer_result)
                project.add_traffic_run(peer, {**inputs, "route_paths": inputs["route_paths"][::-1]}, peer_result)
                project.add_traffic_run(peer, {**inputs, "step_s": 5}, peer_result)
                graded = {**inputs, "grade_sha256": "grade-A"}
                project.add_traffic_run(peer, graded, peer_result)
                self.assertEqual(len(comparable_runs(graded, project.other_traffic_runs(baseline))), 1)
                (row, _, result), = comparable_runs(inputs, project.other_traffic_runs(baseline))
                self.assertEqual(row["id"], peer_id)
                self.assertEqual(comparison_rows(base_result, result)[1], ("첫 무경합 간격", "40초", "0초", "-40초"))
                unavailable = {**result, "first_free_s": None}
                self.assertEqual(comparison_rows(base_result, unavailable)[1][-2:], ("상한 내 없음", "—"))
            finally:
                project.close()


class OsrdContractTests(unittest.TestCase):
    expected = ("T1_1", 1000, 101_000, "START_TO_STOP")

    def start_api(self, *, mismatch=False, blocked_gaps=(0, 20), occupancy=True, include_second=True):
        requests = []
        expected = self.expected
        state = {"gap": 0, "linked": False}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def serve(self):
                path = urlsplit(self.path)
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                payload = json.loads(body) if body else None
                requests.append((self.command, path.path, parse_qs(path.query), payload))
                cookie = {}
                if path.path == "/auth/provider/mock/login":
                    status, response = 200, {"type": "success"}
                    cookie = {"Set-Cookie": "session=local; Path=/"}
                elif self.headers.get("Cookie") != "session=local":
                    status, response = 401, {}
                elif self.command == "DELETE":
                    status, response = 204, None
                elif path.path == "/api/train_schedule_sets/34/train_schedules":
                    status, response = 201, [{"id": 56}]
                    if len(payload) == 2:
                        state["gap"] = payload[1]["start_time"] // 1000
                        response = [{"id": 57, **payload[1]}, {"id": 56, **payload[0]}]
                elif path.path == "/api/train_schedules/57/" and self.command == "PUT":
                    state["gap"] = payload["start_time"] // 1000
                    status, response = 204, None
                elif path.path == "/api/timetable/":
                    status, response = 201, {"timetable_id": 90}
                elif path.path == "/api/timetable/90/train_schedule_sets":
                    state["linked"] = payload == {"train_schedule_set_ids": [34]}
                    status, response = 204, None
                elif path.path == "/api/timetable/90/train_schedules":
                    ids = [56, 57] if include_second else [56]
                    status, response = 200, {"results": [{"id": key} for key in ids if state["linked"]]}
                elif path.path == "/api/timetable/90/conflicts":
                    status = 200
                    response = [{
                        "train_ids": [{"type": "base", "train_schedule_id": key, "index": 0} for key in (56, 57)],
                        "work_schedule_ids": [], "conflict_type": "Spacing", "start_time": 2000, "duration": 3500,
                        "requirements": [{"zone": "zone.[D1:INCREASING, D2:DECREASING]",
                                          "start_time": 2000, "duration": 3500}],
                    }] if state["gap"] in blocked_gaps else []
                else:
                    train_id = "/api/train_schedules/57/" if path.path.startswith("/api/train_schedules/57/") else "/api/train_schedules/56/"
                    status, response = {
                        "/api/infra/railjson": (201, {"infra": 12}),
                        "/api/train_schedule_sets/": (201, {"id": 34, "timetable_id": 91}),
                        train_id + "path": (200, {"status": "success", "path": {"track_section_ranges": [{
                            "track_section": expected[0] if not mismatch else "T2_1",
                            "begin": expected[1], "end": expected[2], "direction": expected[3],
                        }]}}),
                        train_id + "simulation": (200, {"status": "success", "final_output": {
                            "times": [0, 5000, 10000], "positions": [0, 45000, 100000], "speeds": [0, 20, 0],
                            "spacing_requirements": [{"zone": "zone", "begin_time": 0, "end_time": 10000}] if occupancy else [],
                        }}),
                    }.get(path.path, (404, {}))
                self.send_response(status)
                for key, value in cookie.items():
                    self.send_header(key, value)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                if response is not None:
                    self.wfile.write(json.dumps(response).encode())

            do_POST = do_GET = do_DELETE = do_PUT = serve

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        return OsrdClient(f"http://127.0.0.1:{server.server_port}/api"), requests

    def test_reads_running_time_and_removes_temporary_osrd_resources(self):
        client, calls = self.start_api()
        samples, cleanup = client.run(Study({"version": "3.5.3"}, {"train_name": "R-01"}, [self.expected]))
        self.assertEqual(samples[-1], (10_000, 100_000, 0))
        self.assertEqual(cleanup, [])
        self.assertEqual(calls[-2][0:2], ("DELETE", "/api/train_schedule_sets/34"))
        self.assertEqual(calls[-1][0:2], ("DELETE", "/api/infra/12/"))
        self.assertEqual(calls[0][2]["generate_data"], ["true"])

    def test_refuses_route_substitution_and_cleans_up(self):
        client, calls = self.start_api(mismatch=True)
        with self.assertRaisesRegex(ValueError, "다른 경로"):
            client.run(Study({}, {}, [self.expected]))
        self.assertFalse(any(call[1].endswith("/simulation") for call in calls))
        self.assertEqual([call[0] for call in calls[-2:]], ["DELETE", "DELETE"])

    def test_rejects_nonlocal_endpoint(self):
        with self.assertRaises(ValueError):
            OsrdClient("https://demo.osrd.fr/api")

    def test_two_trains_find_first_grid_gap_without_assuming_monotonic_conflicts(self):
        client, calls = self.start_api()
        study = Study({"version": "3.5.3"}, {}, [self.expected])
        result, notes = client.run_pair(study, study, GapSearch(20, 10, 30))
        self.assertEqual(notes, [])
        self.assertEqual(result["first_free_s"], 10)
        self.assertEqual(result["tested_grid_points"], 2)
        self.assertEqual(result["evaluated_gaps"], 3)
        conflict, = result["requested_conflicts"]
        self.assertEqual((conflict["start_ms"], conflict["end_ms"]), (2000, 5500))
        self.assertEqual([call[3]["start_time"] for call in calls if call[0] == "PUT"], [0, 10_000])
        self.assertEqual({call[1] for call in calls if call[1].endswith("/simulation")},
                         {"/api/train_schedules/56/simulation", "/api/train_schedules/57/simulation"})
        self.assertEqual(calls[-3][:2], ("DELETE", "/api/timetable/90/"))

    def test_distinguishes_zero_from_no_free_gap_and_reuses_requested_check(self):
        client, _ = self.start_api(blocked_gaps=(10,))
        study = Study({}, {}, [self.expected])
        result, _ = client.run_pair(study, study, GapSearch(0, 5, 10))
        self.assertEqual(result["first_free_s"], 0)
        self.assertEqual(result["evaluated_gaps"], 1)
        client, _ = self.start_api(blocked_gaps=(0, 5, 10))
        result, _ = client.run_pair(study, study, GapSearch(5, 5, 10))
        self.assertIsNone(result["first_free_s"])
        self.assertEqual(result["evaluated_gaps"], 3)

    def test_missing_train_requirements_cannot_be_reported_as_no_conflict(self):
        client, calls = self.start_api(occupancy=False)
        study = Study({}, {}, [self.expected])
        with self.assertRaisesRegex(ValueError, "점유 요구"):
            client.run_pair(study, study, GapSearch(10, 5, 20))
        self.assertFalse(any(call[1].endswith("/conflicts") for call in calls))
        self.assertEqual([call[0] for call in calls[-2:]], ["DELETE", "DELETE"])

    def test_unlinked_train_cannot_be_reported_as_no_conflict(self):
        client, calls = self.start_api(include_second=False)
        study = Study({}, {}, [self.expected])
        with self.assertRaisesRegex(ValueError, "포함되지 않았습니다"):
            client.run_pair(study, study, GapSearch(10, 5, 20))
        self.assertFalse(any(call[1].endswith("/conflicts") for call in calls))
        self.assertEqual([call[0] for call in calls[-3:]], ["DELETE", "DELETE", "DELETE"])

    def test_cancel_cleans_up_resources(self):
        client, calls = self.start_api()
        study = Study({}, {}, [self.expected])
        checks = []
        with self.assertRaises(StudyCancelled):
            client.run_pair(study, study, GapSearch(20, 10, 30),
                            cancelled=lambda: bool(checks), progress=lambda *args: checks.append(args))
        self.assertEqual([call[0] for call in calls[-2:]], ["DELETE", "DELETE"])
