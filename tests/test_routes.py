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
