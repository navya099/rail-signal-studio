from pathlib import Path
import tempfile
import tkinter as tk
import unittest
from unittest.mock import patch

from rail_signal_studio.app import Studio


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
        self.addCleanup(studio.close)
        return studio

    def test_import_edit_switch_and_reopen(self):
        with tempfile.TemporaryDirectory() as folder:
            studio = self.start_studio()
            with patch("rail_signal_studio.app.filedialog.askdirectory", return_value=folder):
                studio.open_project(create=True)
            with patch("rail_signal_studio.app.filedialog.askopenfilename", return_value=str(SAMPLE)):
                studio.import_landxml()
            studio.root.update()
            self.assertEqual(len(studio.canvas.find_all()), 2)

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
