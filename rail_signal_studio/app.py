"""Desktop workspace for importing an alignment and editing detection boundaries."""

from bisect import bisect_left
import json
from pathlib import Path
import sqlite3
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from .project import DATABASE, Project


def point_at(points, offset):
    right = bisect_left(points, offset, key=lambda point: point[0])
    if right == 0:
        return points[0][1:]
    if right == len(points):
        return points[-1][1:]
    start, end = points[right - 1], points[right]
    fraction = (offset - start[0]) / (end[0] - start[0])
    return tuple(a + (b - a) * fraction for a, b in zip(start[1:], end[1:]))


class Studio:
    def __init__(self, root):
        self.root = root
        self.project = None
        self.revisions = []
        self.alternatives = []
        self.alignments = []
        self.geometry = {}
        self.boundaries = []
        self.status = tk.StringVar(value="프로젝트를 만들거나 열어서 시작하세요.")
        self.inspection = tk.StringVar(value="검지 경계를 선택하세요.")
        self.coordinate_note = tk.StringVar()
        root.title("철도신호 설계실 · Rail Signal Studio")
        root.geometry("1080x660")
        root.minsize(800, 480)
        root.protocol("WM_DELETE_WINDOW", self.close)

        toolbar = ttk.Frame(root, padding=(12, 10))
        toolbar.pack(fill="x")
        ttk.Button(toolbar, text="새 프로젝트", command=lambda: self.open_project(create=True)).pack(side="left")
        ttk.Button(toolbar, text="프로젝트 열기", command=self.open_project).pack(side="left", padx=6)
        self.import_button = ttk.Button(toolbar, text="LandXML 가져오기", command=self.import_landxml)
        self.import_button.pack(side="left")
        ttk.Label(toolbar, text="신호 대안").pack(side="left", padx=(24, 6))
        self.alternative = ttk.Combobox(toolbar, state="readonly", width=20)
        self.alternative.pack(side="left")
        self.alternative.bind("<<ComboboxSelected>>", lambda _: self.refresh_boundaries())
        self.new_alternative = ttk.Button(toolbar, text="대안 추가", command=self.add_alternative)
        self.new_alternative.pack(side="left", padx=6)

        body = ttk.Frame(root, padding=(12, 0))
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        left = ttk.LabelFrame(body, text="프로젝트 탐색", padding=10)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        ttk.Label(left, text="선로망 리비전").pack(anchor="w")
        self.revision = ttk.Combobox(left, state="readonly", width=21)
        self.revision.pack(fill="x", pady=(3, 12))
        self.revision.bind("<<ComboboxSelected>>", lambda _: self.load_revision())
        ttk.Label(left, text="선형").pack(anchor="w")
        self.alignment = ttk.Combobox(left, state="readonly", width=21)
        self.alignment.pack(fill="x", pady=3)
        self.alignment.bind("<<ComboboxSelected>>", lambda _: self.refresh_selection())

        center = ttk.LabelFrame(body, text="노선 평면도", padding=5)
        center.grid(row=0, column=1, sticky="nsew")
        self.canvas = tk.Canvas(center, background="#f5f8fc", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _: self.draw())
        self.canvas.bind("<Button-1>", self.select_marker)
        ttk.Label(center, textvariable=self.coordinate_note).pack(anchor="w", padx=5)

        right = ttk.LabelFrame(body, text="검지 경계 속성", padding=10)
        right.grid(row=0, column=2, sticky="nsew", padx=(8, 0))
        ttk.Label(right, textvariable=self.inspection, wraplength=155, width=20, justify="left").pack(anchor="w")
        ttk.Separator(right).pack(fill="x", pady=10)
        ttk.Label(right, text="새 경계 측점 (m)").pack(anchor="w")
        self.station = ttk.Entry(right, width=18)
        self.station.pack(pady=(3, 6), fill="x")
        self.station.bind("<Return>", lambda _: self.add_boundary())
        self.add_button = ttk.Button(right, text="경계 추가", command=self.add_boundary)
        self.add_button.pack(fill="x")
        self.remove_button = ttk.Button(right, text="선택 경계 삭제", command=self.remove_boundary)
        self.remove_button.pack(fill="x", pady=6)

        tray = ttk.LabelFrame(root, text="현재 신호 대안의 검지 경계", padding=6)
        tray.pack(fill="x", padx=12, pady=(8, 0))
        self.table = ttk.Treeview(tray, columns=("alignment", "station"), show="headings", height=5, selectmode="browse")
        self.table.heading("alignment", text="선형")
        self.table.heading("station", text="측점 (m)")
        self.table.column("station", width=140, minwidth=100, stretch=False, anchor="e")
        self.table.pack(side="left", fill="x", expand=True)
        self.table.bind("<<TreeviewSelect>>", lambda _: self.refresh_selection())
        scrollbar = ttk.Scrollbar(tray, orient="vertical", command=self.table.yview)
        scrollbar.pack(side="right", fill="y")
        self.table.configure(yscrollcommand=scrollbar.set)
        ttk.Label(root, textvariable=self.status, padding=(12, 7)).pack(fill="x")
        self.refresh_selection()

    def close(self):
        if self.project:
            self.project.close()
        self.root.destroy()

    def open_project(self, *, create=False):
        if create:
            chosen = filedialog.askdirectory(title="프로젝트를 저장할 폴더 선택", parent=self.root)
            if not chosen:
                return
            directory = Path(chosen)
        else:
            chosen = filedialog.askopenfilename(
                title="프로젝트 DB 열기", filetypes=[("프로젝트 DB", DATABASE)], parent=self.root
            )
            if not chosen:
                return
            if Path(chosen).name != DATABASE:
                self.error(ValueError(f"{DATABASE} 파일을 선택해 주세요."))
                return
            directory = Path(chosen).parent
        try:
            project = Project(directory, create=create)
        except (OSError, ValueError, sqlite3.Error) as error:
            self.error(error)
            return
        if self.project:
            self.project.close()
        self.project = project
        self.root.title(f"{directory.name} · 철도신호 설계실")
        self.refresh_revisions()
        self.status.set("LandXML을 가져오거나 저장된 선로망 리비전을 선택하세요.")

    def import_landxml(self):
        if not self.project:
            return
        chosen = filedialog.askopenfilename(
            title="LandXML 가져오기", filetypes=[("LandXML", "*.xml *.landxml"), ("모든 파일", "*")], parent=self.root
        )
        if not chosen:
            return
        try:
            revision_id = self.project.import_landxml(Path(chosen))
        except (OSError, ValueError, sqlite3.Error) as error:
            self.error(error)
            return
        self.refresh_revisions(revision_id)
        self.status.set(f"{Path(chosen).name} · 평면 선형 {len(self.alignments)}개 · 거리 단위 m")

    @staticmethod
    def choose(combo, rows, labels, selected_id=None):
        combo.configure(values=labels)
        combo.set("")
        if rows:
            index = next((i for i, row in enumerate(rows) if row["id"] == selected_id), len(rows) - 1)
            combo.current(index)

    @staticmethod
    def selected(combo, rows):
        index = combo.current()
        return rows[index] if 0 <= index < len(rows) else None

    def refresh_revisions(self, revision_id=None):
        self.revisions = self.project.revisions()
        self.choose(self.revision, self.revisions, [f"r{row['id']} · {row['source_name']}" for row in self.revisions], revision_id)
        self.load_revision()

    def load_revision(self):
        revision = self.selected(self.revision, self.revisions)
        self.alignments = self.project.alignments(revision["id"]) if revision else []
        self.geometry = {row["id"]: json.loads(row["plan_points"]) for row in self.alignments}
        self.choose(self.alignment, self.alignments, [f"{row['name']} · {row['id']}" for row in self.alignments],
                    self.alignments[0]["id"] if self.alignments else None)
        self.refresh_alternatives()

    def refresh_alternatives(self, alternative_id=None):
        revision = self.selected(self.revision, self.revisions)
        self.alternatives = self.project.alternatives(revision["id"]) if revision else []
        self.choose(self.alternative, self.alternatives, [row["name"] for row in self.alternatives], alternative_id)
        self.refresh_boundaries()

    def add_alternative(self):
        revision = self.selected(self.revision, self.revisions)
        if revision is None:
            return
        name = simpledialog.askstring("신호 대안 추가", "대안 이름", parent=self.root)
        if name is None:
            return
        try:
            alternative_id = self.project.add_alternative(revision["id"], name)
        except (ValueError, sqlite3.Error) as error:
            self.error(error)
            return
        self.refresh_alternatives(alternative_id)

    def refresh_boundaries(self, selected_id=None):
        alternative = self.selected(self.alternative, self.alternatives)
        self.boundaries = self.project.boundaries(alternative["id"]) if alternative else []
        self.table.delete(*self.table.get_children())
        for row in self.boundaries:
            self.table.insert("", "end", iid=str(row["id"]),
                              values=(row["name"], f"{row['start_station_m'] + row['offset_m']:.3f}"))
        if selected_id is not None:
            self.table.selection_set(str(selected_id))
            self.table.see(str(selected_id))
        self.refresh_selection()

    def add_boundary(self):
        alternative = self.selected(self.alternative, self.alternatives)
        alignment = self.selected(self.alignment, self.alignments)
        if alternative is None or alignment is None:
            return
        try:
            boundary_id = self.project.add_boundary(alternative["id"], alignment["id"], self.station.get())
        except (ValueError, sqlite3.Error) as error:
            self.error(error)
            return
        self.station.delete(0, "end")
        self.refresh_boundaries(boundary_id)

    def remove_boundary(self):
        alternative = self.selected(self.alternative, self.alternatives)
        selection = self.table.selection()
        if alternative is None or not selection:
            return
        try:
            self.project.remove_boundary(alternative["id"], int(selection[0]))
        except sqlite3.Error as error:
            self.error(error)
            return
        self.refresh_boundaries()

    def refresh_selection(self):
        selection = self.table.selection()
        row = next((row for row in self.boundaries if str(row["id"]) in selection), None)
        alignment = self.selected(self.alignment, self.alignments)
        if row is not None:
            self.inspection.set(
                f"{row['name']}\n측점 {row['start_station_m'] + row['offset_m']:.3f} m\n수동 배치"
            )
        else:
            self.inspection.set("검지 경계를 선택하세요.")
        self.import_button.configure(state="normal" if self.project else "disabled")
        self.new_alternative.configure(state="normal" if self.revisions else "disabled")
        self.add_button.configure(state="normal" if alignment else "disabled")
        self.remove_button.configure(state="normal" if row is not None else "disabled")
        if alignment:
            start = alignment["start_station_m"]
            self.coordinate_note.set(f"{alignment['name']}  ·  측점 {start:.3f}–{start + alignment['length_m']:.3f} m")
        else:
            self.coordinate_note.set("")
        self.draw()

    def draw(self):
        self.canvas.delete("all")
        if not self.geometry:
            self.canvas.create_text(self.canvas.winfo_width() / 2, self.canvas.winfo_height() / 2,
                                    text="LandXML을 가져오면 평면 선형이 표시됩니다.", fill="#46586b")
            return
        east = [point[1] for points in self.geometry.values() for point in points]
        north = [point[2] for points in self.geometry.values() for point in points]
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        middle_east, middle_north = (min(east) + max(east)) / 2, (min(north) + max(north)) / 2
        scale = min(max(1, width - 60) / max(max(east) - min(east), 1),
                    max(1, height - 60) / max(max(north) - min(north), 1))

        def screen(x, y):
            return width / 2 + (x - middle_east) * scale, height / 2 - (y - middle_north) * scale

        active = self.selected(self.alignment, self.alignments)
        for alignment_id, points in self.geometry.items():
            selected = active and active["id"] == alignment_id
            coords = [screen(e, n) for _, e, n in points]
            self.canvas.create_line(*coords, width=3 if selected else 2, fill="#205582" if selected else "#7b8c9e")
        selection = self.table.selection()
        for boundary in self.boundaries:
            e, n = point_at(self.geometry[boundary["alignment_id"]], boundary["offset_m"])
            x, y = screen(e, n)
            selected = str(boundary["id"]) in selection
            self.canvas.create_oval(x - 6, y - 6, x + 6, y + 6, width=2,
                                    fill="#b7451c" if selected else "#fff6ed", outline="#a53c16",
                                    tags=(f"boundary-{boundary['id']}",))

    def select_marker(self, _event):
        tags = self.canvas.gettags("current")
        for tag in tags:
            if tag.startswith("boundary-"):
                row_id = tag.removeprefix("boundary-")
                self.table.selection_set(row_id)
                self.table.see(row_id)
                break

    def error(self, error):
        messagebox.showerror("철도신호 설계실", str(error), parent=self.root)


def main():
    root = tk.Tk()
    Studio(root)
    root.mainloop()
