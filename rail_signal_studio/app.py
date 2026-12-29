"""Desktop workspace for importing an alignment and editing detection boundaries."""

from bisect import bisect_left
import json
from pathlib import Path
import sqlite3
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from .division_dialog import DivisionDialog
from .interlocking_dialog import InterlockingDialog
from .landxml import point_at
from .operations import Operations
from .placement import PROFILES
from .profile_dialog import ProfileDialog
from .project import DATABASE, EQUIPMENT_TYPES, Project
from .routes import find_conflicts, find_routes, switch_settings
from .schematic import Schematic
from .station_panel import StationPanel
from .topology import build_layout
from .traffic import TrafficStudies


def boundary_label(row):
    return f"{row['name']} {row['start_station_m'] + row['offset_m']:.3f} m · B{row['id']}"


class ConnectionDialog(simpledialog.Dialog):
    def __init__(self, root, alignments, active):
        self.alignments = alignments
        self.active = active
        super().__init__(root, title="분기기 추가")

    def body(self, frame):
        labels = [f"{row['name']} · {row['id']}" for row in self.alignments]
        fields = [
            ("본선", ttk.Combobox(frame, state="readonly", values=labels)),
            ("본선 분기 측점 (m)", ttk.Entry(frame)),
            ("분기선", ttk.Combobox(frame, state="readonly", values=labels)),
            ("분기선 접속단", ttk.Combobox(frame, state="readonly", values=("시작", "끝"))),
            ("본선 공통측", ttk.Combobox(frame, state="readonly", values=("측점 감소측", "측점 증가측"))),
        ]
        self.host, self.station, self.branch, self.end, self.common = [widget for _, widget in fields]
        host_index = next(i for i, row in enumerate(self.alignments) if row["id"] == self.active["id"])
        self.host.current(host_index)
        self.branch.current(1 if host_index == 0 else 0)
        self.end.current(0)
        self.common.current(0)
        for index, (label, widget) in enumerate(fields):
            ttk.Label(frame, text=label).grid(row=index, column=0, sticky="w", padx=(0, 8), pady=4)
            widget.grid(row=index, column=1, sticky="ew", pady=4)
        return self.station

    def apply(self):
        self.result = (
            self.alignments[self.host.current()]["id"],
            self.station.get(),
            self.alignments[self.branch.current()]["id"],
            ("start", "end")[self.end.current()],
            (-1, 1)[self.common.current()],
        )


class RouteDialog(simpledialog.Dialog):
    def __init__(self, root, boundaries, layout, names, lines):
        self.boundaries = boundaries
        self.layout = layout
        self.lines = lines
        self.options = []
        identifier = 1
        while f"R-{identifier:02d}" in names:
            identifier += 1
        self.default_name = f"R-{identifier:02d}"
        super().__init__(root, title="개념 진로 추가")

    def body(self, frame):
        self.name = ttk.Entry(frame, width=44)
        self.name.insert(0, self.default_name)
        labels = [boundary_label(row) for row in self.boundaries]
        self.start = ttk.Combobox(frame, state="readonly", values=labels, width=42)
        self.end = ttk.Combobox(frame, state="readonly", values=labels, width=42)
        self.start.current(0)
        self.end.current(1)
        self.candidate = ttk.Combobox(frame, state="disabled", width=42)
        self.candidate.bind("<<ComboboxSelected>>", lambda _: self.show_path())
        for index, (label, widget) in enumerate(
            (("진로 이름", self.name), ("출발 경계", self.start), ("도착 경계", self.end), ("선택 경로", self.candidate))
        ):
            ttk.Label(frame, text=label).grid(row=index, column=0, sticky="w", padx=(0, 8), pady=4)
            widget.grid(row=index, column=1, sticky="ew", pady=4)
        for widget in (self.start, self.end):
            widget.bind("<<ComboboxSelected>>", lambda _: self.clear_options())
        ttk.Button(frame, text="경로 찾기", command=self.search).grid(row=4, column=1, sticky="e")
        self.note = tk.StringVar()
        ttk.Label(frame, textvariable=self.note, wraplength=360).grid(row=5, column=0, columnspan=2, sticky="w")
        return self.name

    def clear_options(self):
        self.options = []
        self.candidate.configure(values=(), state="disabled")
        self.candidate.set("")
        self.note.set("")

    def endpoints(self):
        return self.boundaries[self.start.current()]["id"], self.boundaries[self.end.current()]["id"]

    def search(self):
        self.clear_options()
        try:
            self.options = find_routes(self.layout, *self.endpoints())
        except ValueError as error:
            self.note.set(str(error))
            return
        if not self.options:
            self.note.set("두 경계를 연결하는 진로가 없습니다. 선로 연결과 폐색 후보를 확인해 주세요.")
            return
        labels = []
        for index, option in enumerate(self.options, 1):
            length = sum(span.length_m for span, _ in option.path)
            sections = " → ".join(map(str, option.sections))
            labels.append(f"{index} · {length:.1f} m · 검지구간 {sections}")
        self.candidate.configure(values=labels, state="readonly")
        self.candidate.current(0)
        self.show_path()

    def show_path(self):
        option = self.options[self.candidate.current()]
        labels = []
        for line_id, start, end in option.key:
            line = self.lines[line_id]
            station = line["start_station_m"]
            labels.append(f"{line['name']} {station + start:.3f} → {station + end:.3f} m")
        self.note.set("\n".join(labels[:5]) + (f"\n외 {len(labels) - 5}개 범위" if len(labels) > 5 else ""))

    def validate(self):
        if not self.name.get().strip() or self.candidate.current() < 0:
            self.note.set("이름을 입력하고 경로 찾기로 경로를 선택해 주세요.")
            return False
        return True

    def apply(self):
        self.result = self.name.get(), *self.endpoints(), self.options[self.candidate.current()].key


class PlacementDialog(simpledialog.Dialog):
    def __init__(self, parent, project, alternative):
        self.project = project
        self.alt = alternative
        super().__init__(parent, "폐색 경계 자동배치")

    def body(self, frame):
        ttk.Label(frame, text=f"{self.alt['name']} · 전체 선형 · 개념설계용 예시").pack(anchor="w")
        self.profile = ttk.Combobox(frame, values=list(PROFILES), state="readonly")
        self.profile.set(self.alt["profile"] or "ATS")
        self.profile.pack(anchor="w", pady=5)
        self.profile.bind("<<ComboboxSelected>>", self.update_preview)
        self.summary = ttk.Label(frame)
        self.summary.pack(anchor="w")
        box = ttk.Frame(frame)
        box.pack(fill="both", expand=True, pady=6)
        self.table = ttk.Treeview(box, columns=("명칭", "종류", "선형", "측점 (m)"), show="headings")
        for key in self.table["columns"]:
            self.table.heading(key, text=key)
            self.table.column(key, width=140)
        scroll = ttk.Scrollbar(box, command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.table.pack(fill="both", expand=True)
        ttk.Label(frame, text="적용 시 기존 자동 설비를 위 목록으로 교체합니다. 수동 설비는 유지됩니다.").pack()
        self.update_preview()
        return self.profile

    def buttonbox(self):
        box = ttk.Frame(self)
        box.pack(pady=8)
        ttk.Button(box, text="프로파일 저장 및 적용", command=self.ok).pack(side="left")
        ttk.Button(box, text="취소", command=self.cancel).pack(side="left", padx=6)
        self.bind("<Escape>", self.cancel)

    def update_preview(self, event=None):
        profile = self.profile.get()
        self.table.delete(*self.table.get_children())
        self.preview = None
        try:
            self.preview = self.project.preview_placement(self.alt["id"], profile)
        except (ValueError, sqlite3.Error) as error:
            self.summary.configure(text=str(error))
            return
        _, _, old, planned = self.preview
        kinds = " + ".join(PROFILES[profile])
        self.summary.configure(text=f"경계별 {kinds}  ·  기존 자동 {len(old)}개 → 적용 후 {len(planned)}개")
        for item in planned:
            self.table.insert("", "end", values=(item.label, item.kind, item.name, f"{item.station:.3f}"))

    def validate(self):
        if self.preview is None:
            return False
        try:
            self.project.apply_placement(self.alt["id"], self.profile.get(), self.preview)
        except (ValueError, sqlite3.Error) as error:
            messagebox.showerror("자동배치", str(error), parent=self)
            self.update_preview()
            return False
        self.result = True
        return True


class Studio:
    def __init__(self, root):
        self.root = root
        self.project = None
        self.revisions = []
        self.alternatives = []
        self.alignments = []
        self.geometry = {}
        self.boundaries = []
        self.devices = []
        self.connections = []
        self.layout = build_layout([], [], [])
        self.routes = {}
        self.resolved_routes = {}
        self.conflicts = []
        self.status = tk.StringVar(value="프로젝트를 만들거나 열어서 시작하세요.")
        self.inspection = tk.StringVar(value="검지 경계를 선택하세요.")
        self.coordinate_note = tk.StringVar()
        self.layout_note = tk.StringVar()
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

        self.profile_button = ttk.Button(left, text="종단면도", command=self.show_profile)
        self.profile_button.pack(fill="x", pady=6)

        self.diagram_mode = tk.BooleanVar(root)
        self.diagram_button = ttk.Checkbutton(left, text="신호 단선결선도", variable=self.diagram_mode,
                                              command=self.toggle_diagram)
        self.diagram_button.pack(anchor="w")
        self.diagram_hint = ttk.Label(left, text="비축척 · 측점 단위 m\n점선은 분기기 연결\n주황 막대는 승강장\n선로 클릭으로 측점 입력")

        center = self.center = ttk.LabelFrame(body, text="노선 평면도", padding=5)
        center.grid(row=0, column=1, sticky="nsew")
        self.drawing = ttk.Frame(center)
        self.drawing.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(self.drawing, background="#f5f8fc", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.schematic = Schematic(self)
        self.horizontal = ttk.Scrollbar(self.drawing, orient="horizontal", command=self.canvas.xview)
        self.vertical = ttk.Scrollbar(self.drawing, command=self.canvas.yview)
        self.canvas.configure(xscrollcommand=self.horizontal.set, yscrollcommand=self.vertical.set)
        self.canvas.bind("<Configure>", lambda _: self.draw())
        self.canvas.bind("<Button-1>", self.select_marker)
        ttk.Label(center, textvariable=self.coordinate_note).pack(anchor="w", padx=5)

        right = ttk.LabelFrame(body, text="선택 객체 속성", padding=10)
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
        self.divide_button = ttk.Button(right, text="폐색 자동분할", command=self.divide_blocks)
        self.divide_button.pack(fill="x")

        self.tray = ttk.Notebook(root)
        self.tray.pack(fill="x", padx=12, pady=(8, 0))
        tray = ttk.Frame(self.tray, padding=6)
        self.tray.add(tray, text="검지 경계")
        self.table = ttk.Treeview(tray, columns=("alignment", "station"), show="headings", height=5, selectmode="browse")
        self.table.heading("alignment", text="선형")
        self.table.heading("station", text="측점 (m)")
        self.table.column("station", width=140, minwidth=100, stretch=False, anchor="e")
        self.table.pack(side="left", fill="x", expand=True)
        self.table.bind("<<TreeviewSelect>>", lambda _: self.refresh_selection())
        scrollbar = ttk.Scrollbar(tray, orient="vertical", command=self.table.yview)
        scrollbar.pack(side="right", fill="y")
        self.table.configure(yscrollcommand=scrollbar.set)
        self.connection_tab = ttk.Frame(self.tray, padding=6)
        self.tray.add(self.connection_tab, text="분기기")
        actions = ttk.Frame(self.connection_tab)
        actions.pack(side="right", padx=(8, 0), fill="y")
        self.add_connection_button = ttk.Button(actions, text="분기기 추가", command=self.add_connection)
        self.add_connection_button.pack(fill="x")
        self.remove_connection_button = ttk.Button(actions, text="분기기 제거", command=self.remove_connection)
        self.remove_connection_button.pack(fill="x", pady=5)
        self.connection_table = self.result_table(
            self.connection_tab, (("본선", 140), ("측점 (m)", 82), ("분기선 접속단", 160), ("공통측", 95))
        )
        self.section_tab = ttk.Frame(self.tray, padding=6)
        self.tray.add(self.section_tab, text="검지구간")
        self.section_table = self.result_table(
            self.section_tab, (("구간", 70), ("선로 범위", 190), ("길이 (m)", 85), ("경계·개방단", 270))
        )
        self.block_tab = ttk.Frame(self.tray, padding=6)
        self.tray.add(self.block_tab, text="폐색 후보")
        ttk.Label(self.block_tab, textvariable=self.layout_note, wraplength=720).pack(side="bottom", anchor="w")
        self.block_table = self.result_table(
            self.block_tab, (("구간", 70), ("시작", 180), ("종료", 180), ("길이 (m)", 85))
        )
        self.route_tab = ttk.Frame(self.tray, padding=6)
        self.tray.add(self.route_tab, text="진로표")
        route_actions = ttk.Frame(self.route_tab)
        route_actions.pack(side="right", padx=(8, 0), fill="y")
        self.add_route_button = ttk.Button(route_actions, text="진로 추가", command=self.add_route)
        self.add_route_button.pack(fill="x")
        self.remove_route_button = ttk.Button(route_actions, text="진로 삭제", command=self.remove_route)
        self.remove_route_button.pack(fill="x", pady=5)
        self.interlocking_button = ttk.Button(route_actions, text="개념 연동표", command=self.show_interlocking)
        self.interlocking_button.pack(fill="x")
        self.route_table = self.result_table(
            self.route_tab, (("진로", 75), ("출발 경계", 160), ("도착 경계", 160), ("검지구간", 105), ("상태", 85))
        )
        self.conflict_tab = ttk.Frame(self.tray, padding=6)
        self.tray.add(self.conflict_tab, text="상충표")
        self.conflict_note = tk.StringVar(value="현재 대안에 등록된 진로가 없습니다.")
        ttk.Label(self.conflict_tab, textvariable=self.conflict_note).pack(side="bottom", anchor="w")
        self.conflict_table = self.result_table(
            self.conflict_tab, (("진로 A", 100), ("진로 B", 100), ("공유 검지구간", 170), ("분기기 위치 불일치", 190))
        )
        self.operations = Operations(self)
        self.tray.add(self.operations, text="운영 검토")
        self.traffic = TrafficStudies(self)
        self.tray.add(self.traffic, text="열차 경합")
        self.device_tab = ttk.Frame(self.tray, padding=6)
        self.tray.add(self.device_tab, text="신호 설비")
        controls = ttk.Frame(self.device_tab)
        controls.pack(fill="x", pady=(0, 4))
        self.kind = ttk.Combobox(controls, values=EQUIPMENT_TYPES, state="readonly", width=14)
        self.kind.current(0)
        self.kind.pack(side="left")
        self.device_name = ttk.Entry(controls, width=16)
        self.device_station = ttk.Entry(controls, width=12)
        for label, entry in (("명칭", self.device_name), ("측점 (m)", self.device_station)):
            ttk.Label(controls, text=label).pack(side="left", padx=6)
            entry.pack(side="left")
        self.place = ttk.Button(controls, text="선택 선형에 배치", command=self.place_device)
        self.place.pack(side="left", padx=6)
        self.delete_device = ttk.Button(controls, text="선택 설비 삭제", command=self.remove_device)
        self.delete_device.pack(side="right")
        self.auto_place = ttk.Button(controls, text="자동배치", command=self.auto_devices)
        self.auto_place.pack(side="right", padx=4)
        self.device_table = self.result_table(self.device_tab, [
            ("명칭", 150), ("종류", 130), ("선형", 180), ("측점 (m)", 120), ("배치", 80)])
        self.stations = StationPanel(self)
        self.tray.add(self.stations, text="정거장 배선")
        self.tray.bind("<<NotebookTabChanged>>", lambda _: self.refresh_selection())
        ttk.Label(root, textvariable=self.status, padding=(12, 7)).pack(fill="x")
        self.refresh_selection()

    def result_table(self, frame, columns):
        keys = tuple(f"c{i}" for i in range(len(columns)))
        table = ttk.Treeview(frame, columns=keys, show="headings", height=5, selectmode="browse")
        for key, (label, width) in zip(keys, columns):
            table.heading(key, text=label)
            table.column(key, width=width, minwidth=55)
        table.pack(side="left", fill="both", expand=True)
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=table.yview)
        scrollbar.pack(side="right", fill="y")
        table.configure(yscrollcommand=scrollbar.set)
        table.bind("<<TreeviewSelect>>", lambda _: self.refresh_selection())
        return table

    def close(self):
        if self.operations.busy:
            self.error("OSRD 계산이 끝난 뒤 프로그램을 닫아 주세요.")
            return
        if self.project:
            self.project.close()
        self.root.destroy()

    def open_project(self, *, create=False):
        if self.operations.busy:
            self.error("OSRD 계산이 끝난 뒤 다른 프로젝트를 열어 주세요.")
            return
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

    def refresh_revisions(self, revision_id=None, alternative_name=None):
        self.revisions = self.project.revisions()
        labels = []
        for row in self.revisions:
            source = row["source_name"] if row["parent_id"] is None else f"r{row['parent_id']} 배선 수정"
            labels.append(f"r{row['id']} · {source}")
        self.choose(self.revision, self.revisions, labels, revision_id)
        self.load_revision(alternative_name)

    def load_revision(self, alternative_name=None):
        revision = self.selected(self.revision, self.revisions)
        self.alignments = self.project.alignments(revision["id"]) if revision else []
        self.connections = self.project.connections(revision["id"]) if revision else []
        self.lines = {row["id"]: row for row in self.alignments}
        self.geometry = {row["id"]: json.loads(row["plan_points"]) for row in self.alignments}
        self.choose(self.alignment, self.alignments, [f"{row['name']} · {row['id']}" for row in self.alignments],
                    self.alignments[0]["id"] if self.alignments else None)
        self.refresh_connections()
        self.stations.refresh(revision)
        self.refresh_alternatives(alternative_name=alternative_name)

    def refresh_alternatives(self, alternative_id=None, alternative_name=None):
        revision = self.selected(self.revision, self.revisions)
        self.alternatives = self.project.alternatives(revision["id"]) if revision else []
        if alternative_name is not None:
            alternative_id = next((row["id"] for row in self.alternatives if row["name"] == alternative_name), None)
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

    def add_connection(self):
        revision = self.selected(self.revision, self.revisions)
        active = self.selected(self.alignment, self.alignments)
        if revision is None or active is None or len(self.alignments) < 2:
            return
        dialog = ConnectionDialog(self.root, self.alignments, active)
        if dialog.result is None:
            return
        try:
            new_revision = self.project.add_connection(revision["id"], *dialog.result)
        except (ValueError, sqlite3.Error) as error:
            self.error(error)
            return
        self.select_new_revision(new_revision)

    def remove_connection(self):
        selection = self.connection_table.selection()
        revision = self.selected(self.revision, self.revisions)
        if revision is None or not selection:
            return
        try:
            new_revision = self.project.remove_connection(revision["id"], int(selection[0]))
        except (ValueError, sqlite3.Error) as error:
            self.error(error)
            return
        self.select_new_revision(new_revision)

    def select_new_revision(self, revision_id):
        alternative_name = self.alternative.get()
        self.refresh_revisions(revision_id, alternative_name)
        message = f"배선 변경을 리비전 r{revision_id}에 저장했습니다."
        if any(item["signal_role"] for item in self.devices):
            message += " 기존 역구내 신호기 측점은 유지됩니다. 변경된 배선과 대조하세요."
        self.status.set(message)

    def refresh_connections(self):
        self.connection_table.delete(*self.connection_table.get_children())
        for row in self.connections:
            host, branch = self.lines[row["host_id"]], self.lines[row["branch_id"]]
            station = host["start_station_m"] + row["host_offset_m"]
            branch_end = "시작" if row["branch_end"] == "start" else "끝"
            common = "감소측" if row["common_side"] == -1 else "증가측"
            self.connection_table.insert("", "end", iid=str(row["id"]),
                                         values=(host["name"], f"{station:.3f}", f"{branch['name']} {branch_end}", common))

    def refresh_boundaries(self, selected_id=None):
        alternative = self.selected(self.alternative, self.alternatives)
        self.refresh_devices()
        self.boundaries = self.project.boundaries(alternative["id"]) if alternative else []
        self.table.delete(*self.table.get_children())
        for row in self.boundaries:
            self.table.insert("", "end", iid=str(row["id"]),
                              values=(row["name"], f"{row['start_station_m'] + row['offset_m']:.3f}"))
        if selected_id is not None:
            self.table.selection_set(str(selected_id))
            self.table.see(str(selected_id))
        self.refresh_layout()
        self.refresh_routes()
        self.refresh_selection()

    def refresh_routes(self, route_id=None):
        alternative = self.selected(self.alternative, self.alternatives)
        rows = self.project.routes(alternative["id"]) if alternative else []
        self.routes = {row["id"]: row for row in rows}
        self.resolved_routes = {}
        self.route_table.delete(*self.route_table.get_children())
        self.conflict_table.delete(*self.conflict_table.get_children())
        boundaries = {row["id"]: row for row in self.boundaries}
        options_by_endpoints = {}
        for row in rows:
            start, end = row["start_boundary_id"], row["end_boundary_id"]
            endpoints = start, end
            if endpoints not in options_by_endpoints:
                try:
                    options_by_endpoints[endpoints] = {
                        option.key: option for option in find_routes(self.layout, start, end)
                    }
                except ValueError:
                    options_by_endpoints[endpoints] = {}
            key = tuple(tuple(leg) for leg in json.loads(row["path_json"]))
            path = options_by_endpoints[endpoints].get(key)
            if path is not None:
                self.resolved_routes[row["id"]] = path
            self.route_table.insert("", "end", iid=str(row["id"]), values=(
                row["name"], boundary_label(boundaries[start]), boundary_label(boundaries[end]),
                " → ".join(map(str, path.sections)) if path else "",
                "개념 진로" if path else "재검토 필요",
            ))

        self.conflicts = find_conflicts(self.resolved_routes, self.connections)
        for index, conflict in enumerate(self.conflicts):
            self.conflict_table.insert("", "end", iid=str(index), values=(
                self.routes[conflict.first_id]["name"], self.routes[conflict.second_id]["name"],
                ", ".join(map(str, conflict.sections)), ", ".join(f"P{x}" for x in conflict.switches),
            ))
        unresolved = len(rows) - len(self.resolved_routes)
        note = f"개념 상충 {len(self.conflicts)}건 · 검토한 진로 {len(self.resolved_routes)}개"
        if unresolved:
            note += f" · 재검토 대상 {unresolved}개 제외"
        self.conflict_note.set(note)
        if route_id is not None:
            self.route_table.selection_set(str(route_id))
            self.route_table.see(str(route_id))
        self.operations.refresh()
        self.traffic.refresh()

    def show_interlocking(self):
        alt = self.selected(self.alternative, self.alternatives)
        if not alt or not (self.routes or any(d["signal_role"] for d in self.devices)):
            return
        entry = InterlockingDialog(self, alt).result
        if not entry:
            return
        if entry.route_id is not None:
            tab, table, key = self.route_tab, self.route_table, entry.route_id
        else:
            tab, table, key = self.device_tab, self.device_table, entry.signal_id
        self.tray.select(tab)
        table.selection_set(str(key))
        table.see(str(key))
        self.refresh_selection()

    def add_route(self):
        alternative = self.selected(self.alternative, self.alternatives)
        if not alternative or len(self.boundaries) < 2:
            return
        dialog = RouteDialog(self.root, self.boundaries, self.layout, {row["name"] for row in self.routes.values()}, self.lines)
        if dialog.result is None:
            return
        try:
            route_id = self.project.add_route(alternative["id"], *dialog.result)
        except (ValueError, sqlite3.Error) as error:
            self.error(error)
            return
        self.refresh_routes(route_id)
        self.refresh_selection()

    def remove_route(self):
        alternative = self.selected(self.alternative, self.alternatives)
        selection = self.route_table.selection()
        if not alternative or not selection:
            return
        try:
            self.project.remove_route(alternative["id"], int(selection[0]))
        except sqlite3.Error as error:
            self.error(error)
            return
        self.refresh_routes()
        self.refresh_selection()

    def limit_label(self, limit):
        line_id, offset = limit.point
        line = self.lines[line_id]
        kind = "경계" if limit.boundary_id is not None else "개방단"
        return f"{line['name']} {line['start_station_m'] + offset:.3f} ({kind})"

    def refresh_layout(self):
        self.layout = build_layout(self.alignments, self.connections, self.boundaries)
        self.section_table.delete(*self.section_table.get_children())
        self.block_table.delete(*self.block_table.get_children())
        for section in self.layout.sections:
            names = ", ".join(dict.fromkeys(self.lines[span.alignment_id]["name"] for span in section.spans))
            length = sum(span.length_m for span in section.spans)
            limits = ", ".join(dict.fromkeys(self.limit_label(limit) for limit in section.limits))
            self.section_table.insert("", "end", iid=str(section.number), values=(section.number, names, f"{length:.1f}", limits))
        for index, block in enumerate(self.layout.blocks):
            length = sum(span.length_m for span, _ in block.path)
            self.block_table.insert("", "end", iid=str(index), values=(
                block.section_number, self.limit_label(block.start), self.limit_label(block.end), f"{length:.1f}"
            ))
        note = "개방단은 모형의 끝을 뜻합니다. · " if any(
            limit.boundary_id is None for section in self.layout.sections for limit in section.limits
        ) else ""
        if self.layout.issues:
            note += self.layout.issues[0]
            if len(self.layout.issues) > 1:
                note += f" 외 {len(self.layout.issues) - 1}건"
        elif self.layout.blocks:
            note += f"검지구간 {len(self.layout.sections)}개 · 방향별 폐색 후보 {len(self.layout.blocks)}개"
        self.layout_note.set(note)

    def auto_devices(self):
        alt = self.selected(self.alternative, self.alternatives)
        if alt and PlacementDialog(self.root, self.project, alt).result:
            self.refresh_alternatives(alt["id"])
            self.status.set("프로파일과 자동 설비를 저장했습니다. 경계 변경 후에는 자동배치를 다시 적용하세요.")

    def refresh_devices(self, selected_id=None):
        alternative = self.selected(self.alternative, self.alternatives)
        profile = alternative["profile"] if alternative else None
        self.auto_place.configure(text=f"{profile or '미지정'} · 자동배치")
        self.devices = self.project.equipment(alternative["id"]) if alternative else []
        table = self.device_table
        table.delete(*table.get_children())
        for item in self.devices:
            kind = item["kind"]
            source = "자동" if item["automatic"] else "수동"
            if item["signal_role"]:
                direction = "증가" if item["direction"] == 1 else "감소"
                kind = f"{item['signal_role']}신호기 · {direction}"
                source = "역구내"
            table.insert("", "end", iid=str(item["id"]), values=(
                item["label"], kind, item["name"],
                f"{item['start_station_m'] + item['offset_m']:.3f}", source))
        if selected_id is not None:
            table.selection_set(str(selected_id))
            table.see(str(selected_id))

    def place_device(self):
        alternative = self.selected(self.alternative, self.alternatives)
        line = self.selected(self.alignment, self.alignments)
        if not alternative or not line:
            return
        try:
            key = self.project.add_equipment(alternative["id"], line["id"], self.device_station.get(),
                                             self.kind.get(), self.device_name.get())
        except (ValueError, sqlite3.Error) as error:
            self.error(error)
            return
        self.device_name.delete(0, "end")
        self.refresh_devices(key)
        self.refresh_selection()

    def remove_device(self):
        alternative = self.selected(self.alternative, self.alternatives)
        selection = self.device_table.selection()
        if not alternative or not selection:
            return
        try:
            self.project.remove_equipment(alternative["id"], int(selection[0]))
        except sqlite3.Error as error:
            self.error(error)
            return
        self.refresh_devices()
        self.refresh_selection()

    def show_profile(self):
        line = self.selected(self.alignment, self.alignments)
        if not line:
            return
        try:
            profiles = self.project.profiles(line["id"])
        except (OSError, ValueError, sqlite3.Error) as error:
            self.error(error)
            return
        if not profiles:
            messagebox.showinfo("종단면도", "선택한 선형에 설계 종단(ProfAlign)이 없습니다.", parent=self.root)
            return
        ProfileDialog(self.root, line, profiles, self.boundaries)

    def divide_blocks(self):
        alt = self.selected(self.alternative, self.alternatives)
        line = self.selected(self.alignment, self.alignments)
        if alt and line:
            dialog = DivisionDialog(self.root, self.project, alt, line)
            if dialog.result is not None:
                self.refresh_alternatives(alt["id"])
                self.tray.select(0)
                self.status.set(f"{line['name']} · 검지 경계 {dialog.result}개 추가")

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
        self.after_boundary_edit(alternative, boundary_id)

    def remove_boundary(self):
        alternative = self.selected(self.alternative, self.alternatives)
        selection = self.table.selection()
        if alternative is None or not selection:
            return
        try:
            self.project.remove_boundary(alternative["id"], int(selection[0]))
        except (ValueError, sqlite3.Error) as error:
            self.error(error)
            return
        self.after_boundary_edit(alternative)

    def after_boundary_edit(self, alternative, selected_id=None):
        self.refresh_boundaries(selected_id)
        if alternative["profile"]:
            self.status.set("검지 경계가 변경되었습니다. 신호 설비 탭에서 자동배치를 다시 적용하세요.")

    def refresh_selection(self):
        selection = self.table.selection()
        row = next((row for row in self.boundaries if str(row["id"]) in selection), None)
        alignment = self.selected(self.alignment, self.alignments)
        tab = self.tray.select()
        device = self.device_table.selection()
        self.auto_place.configure(state="normal" if self.alternatives else "disabled")
        self.place.configure(state="normal" if alignment else "disabled")
        self.delete_device.configure(state="normal" if device else "disabled")
        self.stations.update_buttons()
        if tab == str(self.stations):
            self.inspection.set(self.stations.inspect())
        elif tab == str(self.device_tab):
            if device:
                label, kind, name, station, source = self.device_table.item(device[0], "values")
                self.inspection.set(f"{label} · {kind} ({source})\n{name}\n측점 {station} m")
            else:
                self.inspection.set("왼쪽에서 선형을 선택하고 아래에 설비를 입력하세요.")
        elif tab == str(self.section_tab) and self.section_table.selection():
            section = self.layout.sections[int(self.section_table.selection()[0]) - 1]
            ranges = []
            for span in section.spans[:5]:
                line = self.lines[span.alignment_id]
                station = line["start_station_m"]
                ranges.append(f"{line['name']}\n{station + span.start_m:.3f}–{station + span.end_m:.3f} m")
            if len(section.spans) > 5:
                ranges.append(f"외 {len(section.spans) - 5}개 선로 범위")
            self.inspection.set("\n".join(ranges))
        elif tab == str(self.block_tab) and self.block_table.selection():
            block = self.layout.blocks[int(self.block_table.selection()[0])]
            self.inspection.set(f"{self.limit_label(block.start)}\n→ {self.limit_label(block.end)}")
        elif tab == str(self.route_tab) and self.route_table.selection():
            route_id = int(self.route_table.selection()[0])
            path = self.resolved_routes.get(route_id)
            if path is None:
                self.inspection.set("저장 경로를 현재 배선에서 확인할 수 없습니다.")
            else:
                settings = switch_settings(path, self.connections)
                positions = "\n".join(f"P{key} {setting}" for key, setting in settings.items())
                length = sum(span.length_m for span, _ in path.path)
                self.inspection.set(f"{self.routes[route_id]['name']} · {length:.1f} m\n{positions}".rstrip())
        elif row is not None and tab == self.tray.tabs()[0]:
            self.inspection.set(
                f"{row['name']}\n측점 {row['start_station_m'] + row['offset_m']:.3f} m\n수동 배치"
            )
        else:
            self.inspection.set("도면이나 표에서 객체를 선택하세요.")
        self.import_button.configure(state="normal" if self.project else "disabled")
        self.new_alternative.configure(state="normal" if self.revisions else "disabled")
        self.diagram_button.configure(state="normal" if self.alignments else "disabled")
        self.profile_button.configure(state="normal" if alignment else "disabled")
        self.divide_button.configure(state="normal" if alignment else "disabled")
        self.add_button.configure(state="normal" if alignment else "disabled")
        self.remove_button.configure(state="normal" if row is not None else "disabled")
        self.add_connection_button.configure(state="normal" if len(self.alignments) >= 2 else "disabled")
        self.remove_connection_button.configure(state="normal" if self.connection_table.selection() else "disabled")
        self.add_route_button.configure(state="normal" if len(self.boundaries) >= 2 else "disabled")
        has_entries = self.routes or any(d["signal_role"] for d in self.devices)
        self.interlocking_button.configure(state="normal" if has_entries else "disabled")
        self.remove_route_button.configure(state="normal" if self.route_table.selection() else "disabled")
        if alignment:
            start = alignment["start_station_m"]
            self.coordinate_note.set(f"{alignment['name']}  ·  측점 {start:.3f}–{start + alignment['length_m']:.3f} m")
        else:
            self.coordinate_note.set("")
        self.draw()

    def toggle_diagram(self):
        if self.diagram_mode.get():
            self.center.configure(text="신호 단선결선도 · 비축척")
            self.diagram_hint.pack(anchor="w", pady=4)
            self.horizontal.pack(side="bottom", fill="x", before=self.canvas)
            self.vertical.pack(side="right", fill="y", before=self.canvas)
        else:
            self.center.configure(text="노선 평면도")
            self.diagram_hint.pack_forget()
            self.horizontal.pack_forget()
            self.vertical.pack_forget()
            self.canvas.xview_moveto(0)
            self.canvas.yview_moveto(0)
            self.canvas.configure(scrollregion="")
        self.draw()

    def draw(self):
        self.canvas.delete("all")
        if not self.geometry:
            self.canvas.create_text(self.canvas.winfo_width() / 2, self.canvas.winfo_height() / 2,
                                    text="LandXML을 가져오면 평면 선형이 표시됩니다.", fill="#46586b")
            return
        if self.diagram_mode.get():
            self.schematic.draw()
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
        self.draw_layout_selection(screen)
        switch_selection = self.connection_table.selection() if self.tray.select() == str(self.connection_tab) else ()
        if self.tray.select() == str(self.stations) and self.stations.selected():
            switch_selection = {str(key) for key in self.stations.selected().switches(self.connections, self.lines)}
        for connection in self.connections:
            e, n = point_at(self.geometry[connection["host_id"]], connection["host_offset_m"])
            x, y = screen(e, n)
            if self.tray.select() == str(self.stations):
                self.canvas.create_text(x, y - 14, text=f"P{connection['id']}", fill="#035f67")
            fill = "#035f67" if str(connection["id"]) in switch_selection else "#88c6ca"
            self.canvas.create_polygon(x - 6, y, x, y - 6, x + 6, y, x, y + 6,
                                       fill=fill, outline="#035f67")
        selection = self.table.selection()
        for boundary in self.boundaries:
            e, n = point_at(self.geometry[boundary["alignment_id"]], boundary["offset_m"])
            x, y = screen(e, n)
            selected = str(boundary["id"]) in selection
            self.canvas.create_oval(x - 6, y - 6, x + 6, y + 6, width=2,
                                    fill="#b7451c" if selected else "#fff6ed", outline="#a53c16",
                                    tags=(f"boundary-{boundary['id']}",))

        selected = self.device_table.selection() if self.tray.select() == str(self.device_tab) else ()
        counts = {}
        symbols = {"신호기": "●", "기구함": "■", "발리스": "▲", "임피던스본드": "◆"}
        for item in self.devices:
            pos = screen(*point_at(self.geometry[item["alignment_id"]], item["offset_m"]))
            index = counts.get(pos, 0)
            counts[pos] = index + 1
            x, y = pos
            # Fan out coincident symbols toward the interior of the canvas.
            dx = 17 * index * (1 if x < width / 2 else -1)
            dy = 18 if y < height / 2 else -18
            tags = (f"device-{item['id']}",)
            active = str(item["id"]) in selected
            color = "#bb4400" if active else "#674391"
            self.canvas.create_line(x, y + (6 if dy > 0 else -6), x + dx, y + dy, fill=color, tags=tags)
            symbol = symbols[item["kind"]]
            if item["signal_role"]:
                symbol = item["signal_role"][0] + ("+" if item["direction"] == 1 else "−")
            self.canvas.create_text(x + dx, y + dy, text=symbol, fill=color, tags=tags)
            if active:
                self.canvas.create_text(x + dx, y + dy * 2, anchor="w" if x < width / 2 else "e",
                                        text=item["label"], fill=color, tags=tags)

    def draw_layout_selection(self, screen):
        tab = self.tray.select()
        if tab == str(self.stations) and screen is not None:
            self.stations.draw(screen)
        elif tab == str(self.stations) and self.stations.selected():
            self.schematic.span(self.stations.selected().span, "#087c82", width=7)
        if tab == str(self.section_tab) and self.section_table.selection():
            index = int(self.section_table.selection()[0]) - 1
            for span in self.layout.sections[index].spans:
                self.draw_span(span, screen, "#087c82")
        if tab == str(self.block_tab) and self.block_table.selection():
            index = int(self.block_table.selection()[0])
            if screen is None:
                self.schematic.highlight_connections(self.layout.blocks[index].path, "#087c82", 5)
            for span, forward in self.layout.blocks[index].path:
                self.draw_span(span, screen, "#087c82", forward)
        if tab == str(self.route_tab) and self.route_table.selection():
            route = self.resolved_routes.get(int(self.route_table.selection()[0]))
            if route:
                if screen is None:
                    self.schematic.highlight_connections(route.path, "#087c82", 5)
                for span, forward in route.path:
                    self.draw_span(span, screen, "#087c82", forward)
        if tab == str(self.conflict_tab) and self.conflict_table.selection():
            conflict = self.conflicts[int(self.conflict_table.selection()[0])]
            for route_id, color, width in ((conflict.first_id, "#087c82", 8), (conflict.second_id, "#a53c16", 4)):
                if screen is None:
                    self.schematic.highlight_connections(self.resolved_routes[route_id].path, color, width)
                for span, forward in self.resolved_routes[route_id].path:
                    self.draw_span(span, screen, color, forward, width)

    def draw_span(self, span, screen, color, forward=None, width=5):
        if screen is None:
            self.schematic.span(span, color, forward, width)
            return
        points = self.geometry[span.alignment_id]
        start = bisect_left(points, span.start_m, key=lambda point: point[0])
        end = bisect_left(points, span.end_m, key=lambda point: point[0])
        coords = [
            screen(*point_at(points, span.start_m)),
            *(screen(e, n) for _, e, n in points[start:end]),
            screen(*point_at(points, span.end_m)),
        ]
        if forward is False:
            coords.reverse()
        self.canvas.create_line(*coords, width=width, fill=color, arrow="last" if forward is not None else "none")

    def select_marker(self, _event):
        tags = self.canvas.gettags("current")
        if self.diagram_mode.get() and self.geometry:
            self.schematic.click(_event)
        for tag in tags:
            if tag.startswith("device-"):
                key = tag.removeprefix("device-")
                self.tray.select(self.device_tab)
                self.device_table.selection_set(key)
                self.device_table.see(key)
                break
            if tag.startswith("boundary-"):
                row_id = tag.removeprefix("boundary-")
                self.tray.select(0)
                self.table.selection_set(row_id)
                self.table.see(row_id)
                break

    def error(self, error):
        messagebox.showerror("철도신호 설계실", str(error), parent=self.root)


def main():
    root = tk.Tk()
    Studio(root)
    root.mainloop()
