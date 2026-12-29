import unittest

from rail_signal_studio.routes import find_conflicts, find_routes, switch_settings
from rail_signal_studio.topology import build_layout


LINES = [{"id": 1, "length_m": 100}, {"id": 2, "length_m": 50}]
SWITCH = dict(id=6, host_id=1, host_offset_m=40, branch_id=2, branch_end="start", common_side=-1)
BOUNDARIES = [
    dict(id=key, alignment_id=line, offset_m=offset)
    for key, line, offset in [(1, 1, 10), (2, 1, 20), (3, 1, 80), (4, 2, 30), (5, 1, 100)]
]


class RouteTests(unittest.TestCase):
    def test_composes_blocks_and_reuses_physical_path_when_cut_changes(self):
        layout = build_layout(LINES, [SWITCH], BOUNDARIES)
        route, = find_routes(layout, 1, 4)
        self.assertEqual(len(route.sections), 2)
        self.assertEqual(route.key, ((1, 10, 40), (2, 0, 30)))
        self.assertEqual(switch_settings(route, [SWITCH]), {6: "분기"})
        unsplit, = find_routes(build_layout(LINES, [SWITCH], [row for row in BOUNDARIES if row["id"] != 2]), 1, 4)
        self.assertEqual(unsplit.key, route.key)
        self.assertEqual(len(unsplit.sections), 1)
        self.assertEqual(find_routes(layout, 3, 4), [])

    def test_reports_shared_detection_and_switch_disagreement(self):
        layout = build_layout(LINES, [SWITCH], BOUNDARIES)
        main, = find_routes(layout, 1, 3)
        branch, = find_routes(layout, 2, 4)
        beyond, = find_routes(layout, 3, 5)
        conflict, = find_conflicts({10: main, 11: branch, 12: beyond}, [SWITCH])
        self.assertEqual((conflict.first_id, conflict.second_id), (10, 11))
        self.assertEqual(conflict.sections, branch.sections)
        self.assertEqual(conflict.switches, (6,))


class InterlockingTests(unittest.TestCase):
    def setUp(self):
        self.limits = [dict(b, name="Main", start_station_m=1000) for b in BOUNDARIES]
        self.layout = build_layout(LINES, [SWITCH], self.limits)
        self.signal = dict(name="Main", start_station_m=1000, id=7, label="S1", signal_role="장내", alignment_id=1, offset_m=10, direction=1)

    def entries(self, endpoints, signals):
        from rail_signal_studio.interlocking import build_entries
        routes = {}
        paths = {}
        for i, (start, end) in enumerate(endpoints, 1):
            routes[i] = dict(name=f"R{i}", start_boundary_id=start, end_boundary_id=end)
            options = find_routes(self.layout, start, end)
            if options:
                paths[i] = options[0]
        return build_entries(routes, paths, self.limits, signals, [SWITCH], find_conflicts(paths, [SWITCH]))

    def test_shared_origin_and_opposed_switches(self):
        main, branch = self.entries([(1, 3), (1, 4)], [self.signal])
        self.assertEqual(main.signal_id, branch.signal_id)
        self.assertEqual(main.signal_id, 7)
        self.assertEqual(main.values[6], "P6 정위")
        self.assertEqual(branch.values[6], "P6 반위")
        self.assertIn(" → ", main.values[7])
        self.assertEqual((main.values[8], branch.values[8]), ("R2", "R1"))

    def test_unresolved_and_direction(self):
        reverse = dict(self.signal, direction=-1)
        mismatch, broken, orphan = self.entries([(1, 3), (3, 4)], [reverse])
        self.assertEqual(mismatch.values[-1], "신호기 방향 불일치")
        self.assertIsNone(mismatch.signal_id)
        self.assertEqual(broken.values[6:9], ("", "", ""))
        self.assertEqual(orphan.signal_id, 7)
        self.assertIsNone(orphan.route_id)
        duplicate = self.entries([(1, 3)], [self.signal, dict(self.signal, id=8)])
        self.assertTrue(all(row.review for row in duplicate))
        self.assertEqual(len(duplicate), 3)
        valid, = self.entries([(3, 1)], [dict(reverse, offset_m=80)])
        self.assertFalse(valid.review)
        self.assertEqual(valid.values[4], "감소")
