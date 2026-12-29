from pathlib import Path
import tempfile
import unittest

from rail_signal_studio.project import Project


SAMPLE = Path(__file__).resolve().parents[1] / "examples" / "sample-line.xml"


class StationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.project = Project(self.folder, create=True)
        self.addCleanup(self.project.close)
        self.parent = self.project.import_landxml(SAMPLE)
        self.main, self.branch = [r["id"] for r in self.project.alignments(self.parent)]

    def test_track_revisions_and_switches(self):
        p = self.project
        rev = p.save_station_track(self.parent, self.main, "가역", "1", "본선", 1050, 1350, 1120, 1320)
        self.assertFalse(p.station_tracks(self.parent))
        main, branch = [r["id"] for r in p.alignments(rev)]
        rev = p.save_station_track(rev, branch, "가역", "2", "부본선", 1000, 1250)
        main, branch = [r["id"] for r in p.alignments(rev)]
        rev = p.add_connection(rev, main, 1100, branch, "start", -1)
        tracks = p.station_tracks(rev)
        self.assertEqual(len(tracks), 2)
        lines = {r["id"]: r for r in p.alignments(rev)}
        connections = p.connections(rev)
        for track in tracks.values():
            self.assertEqual(track.switches(connections, lines), [connections[0]["id"]])
        first, second = tracks.values()
        self.assertEqual(first.platform.length_m, 200)
        self.assertEqual(p.station_endpoints(rev, first.span.alignment_id), ([1050, 1350], []))
        self.assertEqual(p.station_endpoints(rev, second.span.alignment_id), ([1250], [1000]))
        child = p.save_station_track(rev, second.span.alignment_id, "가역", "3", "유치선", 1000, 1300,
                                     track_id=list(tracks)[1])
        self.assertEqual(list(p.station_tracks(child).values())[1].role, "유치선")
        last = p.remove_station_track(child, next(iter(p.station_tracks(child))))
        self.assertEqual(len(p.station_tracks(last)), 1)
        other = Project(self.folder)
        self.addCleanup(other.close)
        self.assertEqual(other.station_tracks(rev), tracks)
        self.assertIsNone(other.db.execute("PRAGMA foreign_key_check").fetchone())

    def test_invalid_edits_do_not_fork(self):
        p = self.project
        rev = p.save_station_track(self.parent, self.main, "가역", "1", "본선", 1050, 1350)
        main, branch = [r["id"] for r in p.alignments(rev)]
        for args in [(self.main, "2", 1400, 1500), (branch, "1", 1000, 1100),
                     (main, "2", 1300, 1500), (branch, "2", 999, 1100),
                     (main, "2", 1500, 1400), (main, "2", 1400, 1500, 1300, 1440),
                     (main, "2", 1400, 1500, 1420, ""), (main, "2", 1400, "nan")]:
            line, label, *values = args
            with self.subTest(args=args), self.assertRaises(ValueError):
                p.save_station_track(rev, line, "가역", label, "본선", *values)
        self.assertEqual(len(p.revisions()), 2)
