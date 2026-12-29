from pathlib import Path
import sqlite3
import tempfile
import unittest

from rail_signal_studio.division import divide
from rail_signal_studio.project import Project
from rail_signal_studio.routes import find_routes
from rail_signal_studio.topology import build_layout


SAMPLE = Path(__file__).resolve().parents[1] / "examples" / "sample-line.xml"


class DivisionTests(unittest.TestCase):
    def test_time_cap_and_turnout(self):
        line = dict(length_m=600, start_station_m=1000)
        plan = divide(line, [400], [100], 300, 72, "5", "1200")
        self.assertEqual(plan.limit, 100)
        points = dict(plan.points)
        self.assertEqual(points[200], "정거장")
        self.assertEqual(points[400], "기존")
        self.assertNotIn(100, points)
        self.assertEqual(len(points), 8)
        self.assertTrue(all(b-a <= 100 for a, b in zip(points, list(points)[1:])))

    def test_invalid_inputs(self):
        for args in [(0, 72, "", ""), (100, "nan", "", ""), (100, 72, "-2", ""),
                     (100, 72, "", "1100"), (100, 72, "", "999"), (0.01, 72, "", "")]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                divide(dict(length_m=600, start_station_m=1000), [], [100], *args)

    def test_saved_turnout_route_survives_subdivision(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Project(Path(folder), create=True)
            try:
                parent = project.import_landxml(SAMPLE)
                main, siding = [row["id"] for row in project.alignments(parent)]
                rev = project.add_connection(parent, main, 1100, siding, "start", -1)
                main, siding = [row["id"] for row in project.alignments(rev)]
                alt = project.alternatives(rev)[0]["id"]
                start = project.add_boundary(alt, main, 1050)
                end = project.add_boundary(alt, siding, 1150)
                key = ((main, 50, 100), (siding, 0, 150))
                route = project.add_route(alt, "R1", start, end, key)
                args = (alt, main, 25, 72, "", "1150", None)
                preview = project.preview_division(*args)
                self.assertNotIn(100, preview.additions)
                project.apply_division(*args, preview)
                self.assertEqual(project.routes(alt)[0]["id"], route)
                layout = build_layout(project.alignments(rev), project.connections(rev), project.boundaries(alt))
                self.assertIn(key, [path.key for path in find_routes(layout, start, end)])
            finally:
                project.close()

    def test_apply_refresh_and_rollback(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Project(Path(folder), create=True)
            try:
                rev = db.import_landxml(SAMPLE)
                alt = db.alternatives(rev)[0]["id"]
                main, siding = [line["id"] for line in db.alignments(rev)]
                old = db.add_boundary(alt, main, 1200)
                manual = db.add_equipment(alt, main, 1200, "신호기", "S1")
                args = (alt, main, 500, 100, "", "1400", "ATP")
                preview = db.preview_division(*args)
                self.assertEqual(len(preview.additions), 3)
                self.assertEqual(len(db.boundaries(alt)), 1)
                db.add_boundary(alt, siding, 1100)
                with self.assertRaises(ValueError):
                    db.apply_division(*args, preview)
                preview = db.preview_division(*args)
                db.db.execute("""CREATE TRIGGER fail BEFORE INSERT ON equipment
                                 BEGIN SELECT RAISE(ABORT, 'fail'); END""")
                with self.assertRaises(sqlite3.IntegrityError):
                    db.apply_division(*args, preview)
                self.assertEqual(len(db.boundaries(alt)), 2)
                self.assertIsNone(db.alternatives(rev)[0]["profile"])
                db.db.execute("DROP TRIGGER fail")
                db.apply_division(*args, preview)
                self.assertEqual(len(db.boundaries(alt)), 5)
                self.assertEqual(db.boundaries(alt)[0]["id"], old)
                self.assertEqual(len(db.equipment(alt)), 10)
                self.assertEqual(db.equipment(alt)[0]["id"], manual)
                self.assertEqual(db.preview_division(*args).additions, ())
            finally:
                db.close()
