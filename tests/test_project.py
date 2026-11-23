from pathlib import Path
import tempfile
import unittest

from rail_signal_studio.landxml import read_landxml
from rail_signal_studio.project import Project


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
