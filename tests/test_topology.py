import unittest
from unittest.mock import patch

from rail_signal_studio.topology import build_layout


LINES = [{"id": 1, "length_m": 100}, {"id": 2, "length_m": 50}]
TURNOUT = dict(host_id=1, host_offset_m=40, branch_id=2, branch_end="start", common_side=-1)


def boundary(identifier, alignment, offset):
    return dict(id=identifier, alignment_id=alignment, offset_m=offset)


class TopologyTests(unittest.TestCase):
    def test_detection_spans_and_directional_turnout_movements(self):
        layout = build_layout(LINES, [TURNOUT], [boundary(1, 1, 15), boundary(2, 1, 80), boundary(3, 2, 20)])
        self.assertEqual(len(layout.sections), 4)
        self.assertEqual(len(layout.blocks), 10)
        self.assertEqual(layout.issues, ())
        turnout_section = layout.sections[1]
        self.assertEqual({limit.boundary_id for limit in turnout_section.limits}, {1, 2, 3})
        self.assertEqual(sum(span.length_m for span in turnout_section.spans), 85)
        candidates = {
            (block.start.boundary_id, block.end.boundary_id): block.path
            for block in layout.blocks if block.section_number == turnout_section.number
        }
        self.assertEqual(set(candidates), {(1, 2), (2, 1), (1, 3), (3, 1)})
        self.assertEqual([(span.alignment_id, forward) for span, forward in candidates[(3, 1)]], [(2, False), (1, False)])

    def test_reversed_turnout_and_open_ends(self):
        layout = build_layout(LINES, [{**TURNOUT, "branch_end": "end", "common_side": 1}], [])
        self.assertEqual(len(layout.sections), 1)
        movements = {(block.start.point, block.end.point) for block in layout.blocks}
        self.assertIn(((1, 100), (2, 0)), movements)
        self.assertNotIn(((1, 0), (2, 0)), movements)
        self.assertTrue(all(limit.boundary_id is None for limit in layout.sections[0].limits))

    def test_unconnected_alignments_do_not_merge(self):
        layout = build_layout(LINES, [], [boundary(1, 1, 50)])
        self.assertEqual(len(layout.sections), 3)
        self.assertEqual(len(layout.blocks), 6)
        self.assertTrue(all(len(block.path) == 1 for block in layout.blocks))

    def test_search_limit_keeps_sections_and_reports_missing_candidates(self):
        with patch("rail_signal_studio.topology.MAX_SEARCH_STEPS", 1):
            layout = build_layout(LINES, [TURNOUT], [])
        self.assertEqual(len(layout.sections), 1)
        self.assertFalse(layout.blocks)
        self.assertIn("경로 탐색 한도", layout.issues[0])
