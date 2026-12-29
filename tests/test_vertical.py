from pathlib import Path
import tempfile
import unittest
from xml.etree import ElementTree

from rail_signal_studio.landxml import read_landxml
from rail_signal_studio.project import Project
from rail_signal_studio.vertical import read_profiles


SAMPLE = Path(__file__).resolve().parents[1] / "examples" / "sample-profile.xml"


class VerticalTests(unittest.TestCase):
    def test_crest_sag_and_limits(self):
        main, siding = read_landxml(SAMPLE.read_bytes()).alignments
        self.assertEqual(siding.profiles, ())
        profile, = main.profiles
        for station, z, grade in [(1000, 100, 20), (1400, 108, 20), (1500, 109.25, 5),
                                  (1600, 109, -10), (2000, 105.4, 0), (2440.203965, 109.40203965, 10)]:
            actual, slope = profile.at(station)
            self.assertAlmostEqual(actual, z)
            self.assertAlmostEqual(slope * 1000, grade)
        with self.assertRaises(ValueError):
            profile.at(999)

    def test_multiple_profiles_and_conversion(self):
        xml = ElementTree.fromstring("""<Alignment><Profile>
            <ProfAlign name="bad"><PVI>0 0</PVI><CircCurve>20 2</CircCurve><PVI>40 0</PVI></ProfAlign>
            <ProfAlign name="good"><PVI>0 0</PVI><ParaCurve length="20">20 2</ParaCurve>
            <PVI>40 0</PVI></ProfAlign></Profile></Alignment>""")
        bad, good = read_profiles(xml, 0.3048)
        self.assertIn("CircCurve", bad.error)
        self.assertAlmostEqual(good.at(20 * 0.3048)[0], 1.5 * 0.3048)

    def test_bad_geometry_isolated_from_plan(self):
        for replacement in [b'length="1200"', b'length="0"', b'length="nan"']:
            line = read_landxml(SAMPLE.read_bytes().replace(b'length="200"', replacement)).alignments[0]
            self.assertTrue(line.profiles[0].error)

    def test_reopen_and_fork(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Project(Path(folder), create=True)
            try:
                parent = project.import_landxml(SAMPLE)
                main, siding = [row["id"] for row in project.alignments(parent)]
                child = project.add_connection(parent, main, 1100, siding, "start", -1)
            finally:
                project.close()
            project = Project(Path(folder))
            try:
                fork, branch = project.alignments(child)
                self.assertEqual(project.profiles(main), project.profiles(fork["id"]))
                self.assertEqual(project.profiles(branch["id"]), ())
                next((Path(folder) / "sources").glob("*.xml")).write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "원본"):
                    project.profiles(main)
            finally:
                project.close()
