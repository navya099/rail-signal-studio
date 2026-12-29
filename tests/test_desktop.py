import gc
from pathlib import Path
import tempfile
import time
import tkinter as tk
import unittest
from unittest.mock import patch

from rail_signal_studio.app import ConnectionDialog, PlacementDialog, RouteDialog, Studio
from rail_signal_studio.division_dialog import DivisionDialog
from rail_signal_studio.interlocking_dialog import InterlockingDialog
from rail_signal_studio.profile_dialog import ProfileDialog
from rail_signal_studio.station_panel import SignalDialog, TrackDialog
from rail_signal_studio.traffic import TrafficDialog
from rail_signal_studio.traffic_comparison import TrafficComparison


SAMPLE = Path(__file__).resolve().parents[1] / "examples" / "sample-line.xml"


class DesktopTests(unittest.TestCase):
    def start_studio(self):
        try:
            root = tk.Tk()
        except tk.TclError as error:
            if "display" in str(error):
                self.skipTest(f"Tk display is unavailable: {error}")
            raise
        studio = Studio(root)
        # Collect Tk cycles on the main thread before HTTP worker tests start.
        self.addCleanup(gc.collect)
        self.addCleanup(studio.close)
        return studio

    def test_diagram_edits_and_scroll(self):
        with tempfile.TemporaryDirectory() as folder:
            studio = self.start_studio()
            with patch("rail_signal_studio.app.filedialog.askdirectory", return_value=folder):
                studio.open_project(create=True)
            with patch("rail_signal_studio.app.filedialog.askopenfilename", return_value=str(SAMPLE)):
                studio.import_landxml()
            studio.root.update()
            main, siding = [r["id"] for r in studio.alignments]
            child = studio.project.add_connection(studio.revisions[0]["id"], main, 1100, siding, "start", -1)
            studio.select_new_revision(child)
            main, siding = [r["id"] for r in studio.alignments]
            alt = studio.alternatives[0]["id"]
            for i in range(1, 15):
                studio.project.add_boundary(alt, main, 1100 + i*25)
            studio.refresh_boundaries()
            studio.diagram_button.invoke()
            studio.root.update()
            canvas = studio.canvas
            diagram = studio.schematic
            self.assertEqual(len(canvas.find_withtag(f"switch-{studio.connections[0]['id']}")), 5)
            self.assertTrue(canvas.find_withtag("section-1"))
            studio.tray.select(studio.block_tab)
            crossing = [i for i, block in enumerate(studio.layout.blocks)
                        if len({part.alignment_id for part, _ in block.path}) > 1]
            self.assertTrue(crossing)
            for index in crossing:
                studio.block_table.selection_set(str(index))
                studio.root.update()
                self.assertEqual(len(canvas.find_withtag(f"switch-{studio.connections[0]['id']}")), 6)
            studio.tray.select(0)
            studio.root.update()
            canvas.xview_moveto(0.5)
            studio.root.update()
            lane = diagram.lanes[main]
            x = 140
            at = lane.offset_at(canvas.canvasx(x))
            canvas.event_generate("<Button-1>", x=x, y=lane.y)
            studio.root.update()
            self.assertAlmostEqual(float(studio.station.get()), 1000+at, places=5)
            self.assertEqual(studio.station.get(), studio.device_station.get())
            studio.add_button.invoke()
            studio.root.update()
            self.assertEqual(len(studio.boundaries), 15)
            studio.remove_button.invoke()
            studio.root.update()
            self.assertEqual(len(studio.boundaries), 14)
            studio.diagram_button.invoke()
            studio.root.update()
            self.assertEqual(canvas.canvasx(0), 0)
            self.assertFalse(canvas.find_withtag("rail"))
            self.assertTrue(canvas.find_withtag(f"boundary-{studio.boundaries[0]['id']}"))

    def test_station_editor(self):
        with tempfile.TemporaryDirectory() as folder:
            studio = self.start_studio()
            with patch("rail_signal_studio.app.filedialog.askdirectory", return_value=folder):
                studio.open_project(create=True)
            with patch("rail_signal_studio.app.filedialog.askopenfilename", return_value=str(SAMPLE)):
                studio.import_landxml()
            panel = studio.stations
            studio.tray.select(panel)
            studio.root.update()

            def submit(dialog, *args):
                dialog.station.set("가역")
                dialog.label.insert(0, "1")
                for entry, at in zip(dialog.positions, (1050, 1350, 1120, 1320)):
                    entry.insert(0, str(at))
                dialog.ok()

            with patch.object(TrackDialog, "wait_window", submit):
                panel.add.invoke()
            studio.root.update()
            self.assertEqual(panel.selected().station, "가역")
            self.assertIn("승강장 200.00", studio.inspection.get())
            self.assertIn("#ffb347", [studio.canvas.itemcget(i, "fill") for i in studio.canvas.find_all()])
            proposals = []

            def load(dialog, *args):
                dialog.load_ends()
                dialog.update_preview()
                proposals.extend(at for at, source in dialog.preview.plan.points if source == "정거장")
                dialog.cancel()

            with patch.object(DivisionDialog, "wait_window", load):
                studio.divide_button.invoke()
            self.assertEqual(proposals, [50, 350])
            def choose_signal(dialog, *args):
                dialog.table.selection_set("0", "1")
                dialog.ok()

            with patch.object(SignalDialog, "wait_window", choose_signal):
                panel.signals.invoke()
            studio.root.update()
            self.assertEqual(len(studio.devices), 2)
            self.assertEqual(studio.tray.select(), str(studio.device_tab))
            self.assertIn("장내신호기", studio.inspection.get())
            alt = studio.alternatives[0]["id"]
            line = studio.alignments[0]["id"]
            a, b = [studio.project.add_boundary(alt, line, at) for at in (1050, 1320)]
            route = studio.project.add_route(alt, "R1", a, b, ((line, 50, 320),))
            studio.refresh_boundaries()
            studio.tray.select(studio.route_tab)
            studio.root.update()
            studio.diagram_button.invoke()
            studio.root.update()
            self.assertTrue(studio.canvas.find_withtag(f"track-{panel.key()}"))
            self.assertTrue(any(studio.canvas.type(i) == "rectangle" and studio.canvas.itemcget(i, "fill") == "#ffc879"
                                for i in studio.canvas.find_all()))
            marker = studio.canvas.find_withtag(f"device-{studio.devices[0]['id']}")[-1]
            x, y = studio.canvas.coords(marker)
            studio.canvas.event_generate("<Button-1>", x=int(x), y=int(y))
            studio.root.update()
            self.assertEqual(studio.tray.select(), str(studio.device_tab))
            studio.tray.select(studio.route_tab)
            output = Path(folder) / "table.csv"

            def inspect_table(dialog, *args):
                dialog.export()
                dialog.ok()

            with patch.object(InterlockingDialog, "wait_window", inspect_table), patch(
                    "rail_signal_studio.interlocking_dialog.filedialog.asksaveasfilename", return_value=str(output)):
                studio.interlocking_button.invoke()
            self.assertEqual(studio.route_table.selection(), (str(route),))
            report = output.read_text(encoding="utf-8-sig")
            self.assertIn("위치·방향 일치", report)
            self.assertIn("연결 진로 없음", report)
            studio.tray.select(panel)
            panel.remove.invoke()
            studio.root.update()
            self.assertFalse(panel.tracks)
            self.assertEqual(len(studio.revisions), 3)

    def test_profile_lookup(self):
        with tempfile.TemporaryDirectory() as folder:
            studio = self.start_studio()
            profile = SAMPLE.with_name("sample-profile.xml")
            with patch("rail_signal_studio.app.filedialog.askdirectory", return_value=folder):
                studio.open_project(create=True)
            with patch("rail_signal_studio.app.filedialog.askopenfilename", return_value=str(profile)):
                studio.import_landxml()
            studio.station.insert(0, "1500")
            studio.add_boundary()
            studio.root.update()
            results = []

            def inspect(dialog, *args):
                dialog.station.insert(0, "1500")
                dialog.lookup()
                results.append((dialog.readout["text"], len(dialog.canvas.find_withtag("boundary"))))
                dialog.cancel()

            with patch.object(ProfileDialog, "wait_window", inspect):
                studio.profile_button.invoke()
            self.assertEqual(results[0][1], 1)
            self.assertIn("109.250", results[0][0])
            self.assertIn("+5.000", results[0][0])

    def test_grade_runs(self):
        with tempfile.TemporaryDirectory() as folder:
            studio = self.start_studio()
            with patch("rail_signal_studio.app.filedialog.askdirectory", return_value=folder):
                studio.open_project(create=True)
            with patch("rail_signal_studio.app.filedialog.askopenfilename",
                       return_value=str(SAMPLE.with_name("sample-profile.xml"))):
                studio.import_landxml()
            main = studio.alignments[0]["id"]
            alt = studio.alternatives[0]["id"]
            a, b = [studio.project.add_boundary(alt, main, at) for at in (1200, 1700)]
            studio.project.add_route(alt, "Main", a, b, ((main, 200, 700),))
            studio.refresh_boundaries()
            ops = studio.operations
            ops.stock.insert(0, "DMU")
            ops.use_grade.set(True)

            def wait():
                deadline = time.monotonic() + 3
                while ops.busy and time.monotonic() < deadline:
                    studio.root.update()
                    time.sleep(0.01)
                self.assertFalse(ops.busy)

            with patch("rail_signal_studio.operations.OsrdClient") as client:
                client.return_value.run.return_value = ([(0, 0, 0), (40000, 500000, 0)], [])
                ops.run_button.invoke()
                wait()
            inputs, _ = next(iter(ops.rows.values()))
            self.assertEqual(inputs["grade_profiles"][str(main)], "Main design")

            def submit(dialog, *args):
                dialog.use_grade.set(True)
                dialog.ok()

            with patch.object(TrafficDialog, "wait_window", submit), patch("rail_signal_studio.traffic.OsrdClient") as client:
                client.return_value.run_pair.return_value = (
                    {"first_free_s": 0, "tested_grid_points": 1, "requested_conflicts": []}, [])
                studio.traffic.run_button.invoke()
                wait()
            pair, _ = next(iter(studio.traffic.rows.values()))
            self.assertEqual(pair["grade_sha256"], inputs["grade_sha256"])

    def test_braking_preview(self):
        with tempfile.TemporaryDirectory() as folder:
            studio = self.start_studio()
            with patch("rail_signal_studio.app.filedialog.askdirectory", return_value=folder):
                studio.open_project(create=True)
            with patch("rail_signal_studio.app.filedialog.askopenfilename",
                       return_value=str(SAMPLE.with_name("sample-profile.xml"))):
                studio.import_landxml()
            studio.root.update()
            results = []

            def choose(dialog, *args):
                dialog.enabled.set(True)
                dialog.grade.current(1)
                dialog.deceleration.set("0.8")
                dialog.update_preview()
                results.append(dialog.commit.instate(["disabled"]))
                results.append(len(dialog.table.tag_has("short")))
                dialog.deceleration.set("1.2")
                dialog.update_preview()
                results.append(dialog.preview.plan.checks[0].grade)
                dialog.ok()

            with patch.object(DivisionDialog, "wait_window", choose):
                studio.divide_button.invoke()
            self.assertEqual(results, [True, 3, -0.02])
            self.assertEqual(len(studio.boundaries), 2)

    def test_division_preview(self):
        with tempfile.TemporaryDirectory() as folder:
            studio = self.start_studio()
            with patch("rail_signal_studio.app.filedialog.askdirectory", return_value=folder):
                studio.open_project(create=True)
            with patch("rail_signal_studio.app.filedialog.askopenfilename", return_value=str(SAMPLE)):
                studio.import_landxml()
            studio.root.update()

            def choose(dialog, *args):
                dialog.profile.set("ATP")
                self.assertIsNone(dialog.preview)
                dialog.update_preview()
                self.assertEqual(len(dialog.table.get_children()), 4)
                dialog.ok()

            with patch.object(DivisionDialog, "wait_window", choose):
                studio.divide_button.invoke()
            studio.root.update()
            self.assertEqual(len(studio.boundaries), 2)
            self.assertEqual(len(studio.devices), 4)

    def test_automatic_equipment_preview(self):
        with tempfile.TemporaryDirectory() as folder:
            studio = self.start_studio()
            with patch("rail_signal_studio.app.filedialog.askdirectory", return_value=folder):
                studio.open_project(create=True)
            with patch("rail_signal_studio.app.filedialog.askopenfilename", return_value=str(SAMPLE)):
                studio.import_landxml()
            studio.station.insert(0, "1200")
            studio.add_boundary()
            studio.tray.select(studio.device_tab)
            studio.root.update()

            def choose(dialog, *args):
                dialog.profile.set("ATP")
                dialog.update_preview()
                self.assertEqual(len(dialog.table.get_children()), 2)
                dialog.ok()

            with patch.object(PlacementDialog, "wait_window", choose):
                studio.auto_place.invoke()
            studio.root.update()
            self.assertEqual(len(studio.device_table.get_children()), 2)
            self.assertIn("ATP", studio.auto_place["text"])

    def test_import_edit_switch_and_reopen(self):
        with tempfile.TemporaryDirectory() as folder:
            studio = self.start_studio()
            with patch("rail_signal_studio.app.filedialog.askdirectory", return_value=folder):
                studio.open_project(create=True)
            with patch("rail_signal_studio.app.filedialog.askopenfilename", return_value=str(SAMPLE)):
                studio.import_landxml()
            studio.root.update()
            self.assertEqual(len(studio.canvas.find_all()), 2)

            studio.tray.select(studio.device_tab)
            studio.device_name.insert(0, "S1")
            studio.device_station.insert(0, "1200")
            studio.place.invoke()
            studio.root.update()
            self.assertIn("S1", studio.inspection.get())
            key, = studio.device_table.selection()
            self.assertTrue(studio.canvas.find_withtag(f"device-{key}"))
            studio.delete_device.invoke()
            studio.root.update()
            self.assertFalse(studio.canvas.find_withtag(f"device-{key}"))
            studio.tray.select(0)
            studio.station.insert(0, "1200")
            studio.add_boundary()
            self.assertIn("1200.000", studio.inspection.get())
            self.assertEqual(len(studio.canvas.find_all()), 3)
            with patch("rail_signal_studio.app.simpledialog.askstring", return_value="폐색안 B"):
                studio.add_alternative()
            self.assertEqual(studio.table.get_children(), ())
            studio.station.insert(0, "1350")
            studio.add_boundary()
            self.assertIn("1350.000", studio.inspection.get())

            studio.alternative.current(0)
            studio.alternative.event_generate("<<ComboboxSelected>>")
            studio.root.update()
            row = studio.table.get_children()[0]
            self.assertEqual(studio.table.set(row, "station"), "1200.000")
            marker = studio.canvas.find_withtag(f"boundary-{row}")[0]
            x1, y1, x2, y2 = studio.canvas.coords(marker)
            x, y = int((x1 + x2) / 2), int((y1 + y2) / 2)
            studio.canvas.event_generate("<Motion>", x=x, y=y)
            studio.canvas.event_generate("<Button-1>", x=x, y=y)
            studio.root.update()
            self.assertEqual(studio.table.selection(), (row,))

            studio.project.close()
            studio.project = None
            db = Path(folder) / "project.sqlite"
            with patch("rail_signal_studio.app.filedialog.askopenfilename", return_value=str(db)):
                studio.open_project()
            self.assertEqual(studio.alternative.get(), "폐색안 B")
            row = studio.table.get_children()[0]
            self.assertEqual(studio.table.set(row, "station"), "1350.000")

            def submit_connection():
                for widget in studio.root.winfo_children():
                    if isinstance(widget, ConnectionDialog):
                        widget.station.insert(0, "1100")
                        widget.ok()
                        return

            studio.tray.select(studio.connection_tab)
            studio.root.after(30, submit_connection)
            studio.add_connection_button.invoke()
            self.assertEqual(studio.alternative.get(), "폐색안 B")
            self.assertEqual(len(studio.connection_table.get_children()), 1)
            self.assertEqual(len(studio.section_table.get_children()), 2)
            self.assertEqual(len(studio.block_table.get_children()), 6)
            studio.tray.select(studio.block_tab)
            row = studio.block_table.get_children()[0]
            studio.block_table.selection_set(row)
            studio.root.update()
            self.assertTrue(any(studio.canvas.itemcget(item, "arrow") == "last"
                                for item in studio.canvas.find_all() if studio.canvas.type(item) == "line"))

            studio.tray.select(0)
            studio.station.insert(0, "1050")
            studio.add_boundary()
            studio.alignment.current(1)
            studio.station.insert(0, "1150")
            studio.add_boundary()
            studio.tray.select(studio.route_tab)

            def submit_route(end_index):
                for widget in studio.root.winfo_children():
                    if isinstance(widget, RouteDialog):
                        widget.end.current(end_index)
                        widget.search()
                        widget.ok()
                        return

            for end_index in (1, 2):
                studio.root.after(30, submit_route, end_index)
                studio.add_route_button.invoke()
            self.assertEqual(len(studio.route_table.get_children()), 2)
            conflict, = studio.conflict_table.get_children()
            self.assertIn("P", studio.conflict_table.set(conflict, "c3"))
            studio.tray.select(studio.conflict_tab)
            studio.conflict_table.selection_set(conflict)
            studio.root.update()
            self.assertTrue(any(studio.canvas.itemcget(item, "fill") == "#a53c16"
                                for item in studio.canvas.find_all() if studio.canvas.type(item) == "line"))

            operations = studio.operations
            studio.tray.select(operations)
            operations.stock.insert(0, "DMU Regional train")
            with patch("rail_signal_studio.operations.OsrdClient") as client:
                client.return_value.run.return_value = ([(0, 0, 0), (20_000, 300_000, 0)], [])
                operations.run_button.invoke()
                deadline = time.monotonic() + 3
                while operations.busy and time.monotonic() < deadline:
                    studio.root.update()
                    time.sleep(0.01)
            self.assertFalse(operations.busy)
            row, = operations.table.get_children()
            self.assertEqual(operations.table.set(row, "c3"), "20.0 s")
            operations.chart_button.invoke()
            studio.root.update()
            self.assertTrue(any(isinstance(widget, tk.Toplevel) for widget in operations.winfo_children()))

            traffic = studio.traffic
            studio.tray.select(traffic)

            def submit_traffic():
                for widget in studio.root.winfo_children():
                    if isinstance(widget, TrafficDialog):
                        widget.ok()
                        return

            result = {
                "first_free_s": 40,
                "tested_grid_points": 5,
                "requested_conflicts": [{"type": "Routing", "start_ms": 30_000, "end_ms": 32_000,
                                         "requirements": [{"zone": "zone.1", "start_ms": 30_000, "end_ms": 32_000}]}],
            }
            with patch("rail_signal_studio.traffic.OsrdClient") as client:
                client.return_value.run_pair.return_value = result, []
                studio.root.after(30, submit_traffic)
                traffic.run_button.invoke()
                deadline = time.monotonic() + 3
                while operations.busy and time.monotonic() < deadline:
                    studio.root.update()
                    time.sleep(0.01)
            self.assertFalse(operations.busy)
            row, = traffic.table.get_children()
            self.assertEqual(traffic.table.set(row, "c3"), "1건")
            self.assertEqual(traffic.table.set(row, "c4"), "40초")
            traffic.detail_button.invoke()
            studio.root.update()
            self.assertTrue(any(isinstance(widget, tk.Toplevel) for widget in traffic.winfo_children()))

            revision = studio.selected(studio.revision, studio.revisions)
            inputs, _ = traffic.rows[row]
            peer = studio.project.add_alternative(revision["id"], "폐색안 비교")
            studio.project.add_traffic_run(peer, inputs, {**result, "first_free_s": 30, "requested_conflicts": []})
            traffic.compare_button.invoke()
            studio.root.update()
            comparison, = [widget for widget in traffic.winfo_children() if isinstance(widget, TrafficComparison)]
            measures = [comparison.table.item(item, "values") for item in comparison.table.get_children()]
            self.assertEqual(measures[0], ("입력 간격의 경합", "1건", "0건", "-1건"))
            self.assertEqual(measures[1], ("첫 무경합 간격", "40초", "30초", "-10초"))
