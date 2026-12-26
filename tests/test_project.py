from pathlib import Path
import json
import sqlite3
import tempfile
import unittest

from rail_signal_studio.landxml import read_landxml
from rail_signal_studio.project import APP_ID, DATABASE, SCHEMA_V1, Project


SAMPLE = Path(__file__).resolve().parents[1] / "examples" / "sample-line.xml"


class LandXmlTests(unittest.TestCase):
    def test_reads_civilcraft_lines_arcs_and_clothoids(self):
        model = read_landxml(SAMPLE.read_bytes())
        main, siding = model.alignments
        self.assertEqual([main.name, siding.name], ["Main", "Siding"])
        self.assertEqual(main.start_station_m, 1000)
        self.assertEqual(main.points[0], (0, 1000, 2000))
        self.assertAlmostEqual(main.points[-1][0], 1440.203966)
        self.assertEqual(main.points[-1][1:], (2300, 2450))
        self.assertGreater(len(main.points), 100)
        self.assertEqual(len(siding.points), 4)

    def test_converts_survey_feet(self):
        raw = SAMPLE.read_bytes().replace(b'linearUnit="meter"', b'linearUnit="USSurveyFoot"')
        main = read_landxml(raw).alignments[0]
        self.assertAlmostEqual(main.start_station_m, 1000 * 1200 / 3937)
        self.assertAlmostEqual(main.points[-1][0], 1440.203966 * 1200 / 3937)

    def test_rejects_unhandled_station_equations(self):
        raw = SAMPLE.read_bytes().replace(b"</CoordGeom>", b"</CoordGeom><StaEquation/>", 1)
        with self.assertRaisesRegex(ValueError, "StaEquation"):
            read_landxml(raw)


class ProjectTests(unittest.TestCase):
    def test_routes_persist_and_follow_revision_forks(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            project = Project(directory, create=True)
            try:
                imported = project.import_landxml(SAMPLE)
                main, siding = [row["id"] for row in project.alignments(imported)]
                revision = project.add_connection(imported, main, 1100, siding, "start", -1)
                main, siding = [row["id"] for row in project.alignments(revision)]
                alternative = project.alternatives(revision)[0]["id"]
                start = project.add_boundary(alternative, main, 1050)
                end = project.add_boundary(alternative, siding, 1150)
                key = ((main, 50, 100), (siding, 0, 150))
                route_id = project.add_route(alternative, "R-01", start, end, key)
                with self.assertRaisesRegex(ValueError, "먼저 삭제"):
                    project.remove_boundary(alternative, start)
                with self.assertRaisesRegex(ValueError, "찾을 수 없습니다"):
                    project.add_route(alternative, "R-02", end, start, key)
                new_revision = project.remove_connection(revision, project.connections(revision)[0]["id"])
                new_alternative = project.alternatives(new_revision)[0]["id"]
            finally:
                project.close()
            project = Project(directory)
            try:
                row, = project.routes(alternative)
                self.assertEqual(row["id"], route_id)
                copied, = project.routes(new_alternative)
                new_main, new_siding = [row["id"] for row in project.alignments(new_revision)]
                self.assertEqual(json.loads(copied["path_json"]), [[new_main, 50, 100], [new_siding, 0, 150]])
                self.assertIn(copied["start_boundary_id"], [row["id"] for row in project.boundaries(new_alternative)])
                project.remove_route(alternative, route_id)
                project.remove_boundary(alternative, start)
                self.assertEqual(len(project.routes(new_alternative)), 1)
            finally:
                project.close()

    def test_profile_replacement_and_fork(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Project(Path(folder), create=True)
            try:
                rev = project.import_landxml(SAMPLE)
                main, siding = [r["id"] for r in project.alignments(rev)]
                alt = project.alternatives(rev)[0]["id"]
                other = project.add_alternative(rev, "B")
                project.add_boundary(alt, main, 1200)
                manual = project.add_equipment(alt, main, 1200, "신호기", "AUTO-B-001")
                preview = project.preview_placement(alt, "ATP")
                self.assertEqual([p.label for p in preview[-1]], ["AUTO-B-001-1"])
                project.add_boundary(alt, main, 1300)
                with self.assertRaises(ValueError):
                    project.apply_placement(alt, "ATP", preview)
                for profile, count in [("ATS", 1), ("ATC", 2), ("ATP", 3), ("KTCS-2", 2),
                                       ("KTCS-1", 3), ("KTCS-1", 3)]:
                    preview = project.preview_placement(alt, profile)
                    project.apply_placement(alt, profile, preview)
                    items = project.equipment(alt)
                    self.assertEqual(len(items), count + 1)
                    self.assertEqual([i["id"] for i in items if not i["automatic"]], [manual])
                self.assertFalse(project.equipment(other))
                child = project.add_connection(rev, main, 1100, siding, "start", -1)
                copied, empty = project.alternatives(child)
                self.assertEqual(copied["profile"], "KTCS-1")
                self.assertIsNone(empty["profile"])
                self.assertEqual(sum(i["automatic"] for i in project.equipment(copied["id"])), 3)
            finally:
                project.close()

    def test_migrates_a_populated_v1_project(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            with sqlite3.connect(directory / DATABASE) as db:
                db.executescript(SCHEMA_V1)
                db.execute(f"PRAGMA application_id = {APP_ID}")
                db.execute("PRAGMA user_version = 1")
                db.execute("INSERT INTO track_revision VALUES (1, 'a.xml', 'sources/a.xml', 'hash', '{}')")
                db.execute("INSERT INTO alignment VALUES (1, 1, '본선', 0, 10, '[[0,0,0],[10,10,0]]')")
                db.execute("INSERT INTO alternative VALUES (1, 1, '폐색안 A')")
                db.execute("INSERT INTO detection_boundary VALUES (1, 1, 1, 1, 3)")
            db.close()
            project = Project(directory)
            try:
                self.assertIsNone(project.revisions()[0]["parent_id"])
                self.assertEqual(project.boundaries(1)[0]["offset_m"], 3)
                self.assertEqual(project.connections(1), [])
                self.assertIsNone(project.db.execute("PRAGMA foreign_key_check").fetchone())
            finally:
                project.close()

    def test_connection_forks_track_revision_and_copies_both_alternatives(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Project(Path(folder), create=True)
            try:
                parent = project.import_landxml(SAMPLE)
                main, siding = [row["id"] for row in project.alignments(parent)]
                first = project.alternatives(parent)[0]["id"]
                second = project.add_alternative(parent, "폐색안 B")
                project.add_boundary(first, main, 1200)
                project.add_boundary(second, siding, 1150)
                project.add_equipment(first, main, 1200, "신호기", "S1")
                project.add_equipment(first, main, 1200, "발리스", "B1")
                for station, kind, label in [(1200, "기구함", " S1 "), (999, "기구함", "C1"),
                                             ("nan", "발리스", "B2"), (1200, "기타", "X")]:
                    with self.assertRaises(ValueError):
                        project.add_equipment(first, main, station, kind, label)
                with self.assertRaisesRegex(ValueError, "평면 이격"):
                    project.add_connection(parent, main, 1300, siding, "start", -1)
                child = project.add_connection(parent, main, 1100, siding, "start", -1)
                self.assertEqual(project.revisions()[-1]["parent_id"], parent)
                self.assertEqual(project.import_landxml(SAMPLE), parent)
                self.assertEqual(project.connections(parent), [])
                new_main, _ = [row["id"] for row in project.alignments(child)]
                new_first, new_second = project.alternatives(child)
                signal, balise = project.equipment(new_first["id"])
                self.assertEqual((signal["alignment_id"], signal["offset_m"]), (new_main, 200))
                self.assertEqual(balise["label"], "B1")
                self.assertFalse(project.equipment(new_second["id"]))
                project.remove_equipment(new_first["id"], signal["id"])
                self.assertEqual(len(project.equipment(first)), 2)
                self.assertEqual(project.boundaries(new_first["id"])[0]["offset_m"], 200)
                self.assertEqual(project.boundaries(new_second["id"])[0]["offset_m"], 150)
                with self.assertRaisesRegex(ValueError, "접속점"):
                    project.add_boundary(new_first["id"], new_main, 1100)
                switch = project.connections(child)[0]
                removed = project.remove_connection(child, switch["id"])
                self.assertEqual(project.connections(removed), [])
                self.assertEqual(len(project.connections(child)), 1)
                self.assertEqual(project.boundaries(first)[0]["alignment_id"], main)
            finally:
                project.close()

    def test_persists_independent_alternatives_and_preserves_revisions(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            project = Project(directory, create=True)
            try:
                revision = project.import_landxml(SAMPLE)
                self.assertEqual(project.import_landxml(SAMPLE), revision)
                self.assertEqual(
                    [path.read_bytes() for path in (directory / "sources").iterdir()],
                    [SAMPLE.read_bytes()],
                )
                alignment = project.alignments(revision)[0]["id"]
                first = project.alternatives(revision)[0]["id"]
                second = project.add_alternative(revision, "폐색안 B")
                project.add_boundary(first, alignment, 1200)
                project.add_boundary(second, alignment, 1350)
                with self.assertRaises(ValueError):
                    project.add_boundary(first, alignment, 1200)
                with self.assertRaises(ValueError):
                    project.add_boundary(first, alignment, 999)
                with self.assertRaises(ValueError):
                    project.add_boundary(first, alignment, "nan")

                changed = directory / "changed.xml"
                changed.write_bytes(SAMPLE.read_bytes().replace(b'name="Main"', b'name="Main revised"'))
                next_revision = project.import_landxml(changed)
                self.assertNotEqual(next_revision, revision)
                with self.assertRaises(ValueError):
                    project.add_boundary(first, project.alignments(next_revision)[0]["id"], 1200)
            finally:
                project.close()

            reopened = Project(directory)
            try:
                self.assertEqual([row["offset_m"] for row in reopened.boundaries(first)], [200])
                self.assertEqual([row["offset_m"] for row in reopened.boundaries(second)], [350])
                self.assertEqual(len(reopened.revisions()), 2)
                boundary_id = reopened.boundaries(second)[0]["id"]
                reopened.remove_boundary(first, boundary_id)
                self.assertEqual(len(reopened.boundaries(second)), 1)
                reopened.remove_boundary(second, boundary_id)
                self.assertEqual(reopened.boundaries(second), [])
            finally:
                reopened.close()

    def test_failed_import_does_not_change_project(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            broken = directory / "broken.xml"
            broken.write_text("<broken>", encoding="utf-8")
            project = Project(directory, create=True)
            try:
                with self.assertRaises(ValueError):
                    project.import_landxml(broken)
                self.assertEqual(project.revisions(), [])
                self.assertFalse((directory / "sources").exists())
            finally:
                project.close()
