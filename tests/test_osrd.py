from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.parse import parse_qs, urlsplit

from rail_signal_studio.osrd import OsrdClient, Study, build_study, read_samples
from rail_signal_studio.project import Project
from rail_signal_studio.routes import find_routes
from rail_signal_studio.topology import build_layout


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
            finally:
                project.close()
            with_project = Project(Path(path))
            try:
                row, = with_project.simulation_runs(alternative)
                self.assertEqual(row["id"], result)
                self.assertEqual(json.loads(row["inputs_json"]), snapshot)
                self.assertEqual(json.loads(row["samples_json"])[-1], [20_000, 200_000, 0])
                self.assertEqual(with_project.simulation_runs(1), [])
            finally:
                with_project.close()

    def test_rejects_invalid_report(self):
        with self.assertRaises(ValueError):
            read_samples({"times": [0, 6, 5], "positions": [0, 100, 150], "speeds": [0, 10, 0]})


class OsrdContractTests(unittest.TestCase):
    expected = ("T1_1", 1000, 101_000, "START_TO_STOP")

    def start_api(self, *, mismatch=False):
        requests = []
        expected = self.expected

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def serve(self):
                path = urlsplit(self.path)
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                requests.append((self.command, path.path, parse_qs(path.query), json.loads(body) if body else None))
                cookie = {}
                if path.path == "/auth/provider/mock/login":
                    status, response = 200, {"type": "success"}
                    cookie = {"Set-Cookie": "session=local; Path=/"}
                elif self.headers.get("Cookie") != "session=local":
                    status, response = 401, {}
                elif self.command == "DELETE":
                    status, response = 204, None
                else:
                    status, response = {
                        "/api/infra/railjson": (201, {"infra": 12}),
                        "/api/train_schedule_sets/": (201, {"id": 34}),
                        "/api/train_schedule_sets/34/train_schedules": (201, [{"id": 56}]),
                        "/api/train_schedules/56/path": (200, {"status": "success", "path": {"track_section_ranges": [{
                            "track_section": expected[0] if not mismatch else "T2_1",
                            "begin": expected[1], "end": expected[2], "direction": expected[3],
                        }]}}),
                        "/api/train_schedules/56/simulation": (200, {"status": "success", "final_output": {
                            "times": [0, 5000, 10000], "positions": [0, 45000, 100000], "speeds": [0, 20, 0],
                        }}),
                    }.get(path.path, (404, {}))
                self.send_response(status)
                for key, value in cookie.items():
                    self.send_header(key, value)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                if response is not None:
                    self.wfile.write(json.dumps(response).encode())

            do_POST = do_GET = do_DELETE = serve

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
