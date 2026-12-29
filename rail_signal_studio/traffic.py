"""Desktop timetable conflict and departure interval studies."""

from hashlib import sha256
import json
import sqlite3
from threading import Event
import tkinter as tk
from tkinter import simpledialog, ttk

from .operations import grade_details, grade_inputs, grade_label
from .osrd import DEFAULT_URL, OSRD_VERSION, GapSearch, OsrdClient, StudyCancelled, build_study
from .traffic_comparison import TrafficComparison, comparable_runs


class TrafficDialog(simpledialog.Dialog):
    def __init__(self, parent, names, defaults):
        self.names = names
        self.defaults = defaults
        super().__init__(parent, title="두 열차 경합 검토")

    def body(self, frame):
        self.first = ttk.Combobox(frame, state="readonly", values=self.names, width=35)
        self.second = ttk.Combobox(frame, state="readonly", values=self.names, width=35)
        self.first.current(0)
        self.second.current(min(1, len(self.names) - 1))
        fields = [("앞 열차 진로", self.first), ("뒤 열차 진로", self.second)]
        self.entries = []
        settings = (
            ("공통 OSRD 비전기 차량 이름", self.defaults[0]),
            ("공통 제한속도 (km/h)", self.defaults[1]),
            ("로컬 OSRD 주소", self.defaults[2]),
            ("검토할 출발 간격 (초)", "30"),
            ("탐색 단위 (초)", "10"),
            ("탐색 상한 (초)", "180"),
        )
        for label, value in settings:
            entry = ttk.Entry(frame, width=37)
            entry.insert(0, value)
            fields.append((label, entry))
            self.entries.append(entry)
        for index, (label, widget) in enumerate(fields):
            ttk.Label(frame, text=label).grid(row=index, column=0, sticky="w", padx=(0, 10), pady=3)
            widget.grid(row=index, column=1, sticky="ew", pady=3)
        self.use_grade = tk.BooleanVar(frame)
        ttk.Checkbutton(frame, text="두 열차 모두 종단구배 적용 (해제 시 평탄)", variable=self.use_grade).grid(
            row=len(fields), columnspan=2, sticky="w")
        self.note = tk.StringVar(value="추가로 0초부터 탐색 상한까지 지정 단위로 경합을 검사합니다.")
        ttk.Label(frame, textvariable=self.note, wraplength=380).grid(row=len(fields)+1, columnspan=2, sticky="w", pady=5)
        return self.first

    def validate(self):
        stock, speed, url, gap, step, maximum = (entry.get().strip() for entry in self.entries)
        try:
            values = tuple(int(value) for value in (gap, step, maximum))
        except ValueError:
            self.note.set("출발 간격, 탐색 단위, 탐색 상한을 정수 초로 입력해 주세요.")
            return False
        try:
            search = GapSearch(*values)
        except ValueError as error:
            self.note.set(str(error))
            return False
        self.selected_values = self.first.current(), self.second.current(), stock, speed, url, search, self.use_grade.get()
        return True

    def apply(self):
        self.result = self.selected_values


class TrafficStudies(ttk.Frame):
    def __init__(self, studio):
        super().__init__(studio.tray, padding=6)
        self.studio = studio
        self.rows = {}
        self.cancel_event = None
        self.note = tk.StringVar(value="진로표에서 개념 진로를 먼저 저장해 주세요.")
        controls = ttk.Frame(self)
        controls.pack(fill="x", pady=(0, 5))
        self.run_button = ttk.Button(controls, text="경합·출발 간격 검토", command=self.run)
        self.run_button.pack(side="left")
        self.cancel_button = ttk.Button(controls, text="탐색 취소", command=self.cancel)
        self.cancel_button.pack(side="left", padx=6)
        self.detail_button = ttk.Button(controls, text="경합 상세", command=self.show_details)
        self.detail_button.pack(side="left")
        self.compare_button = ttk.Button(controls, text="대안 비교", command=self.show_comparison)
        self.compare_button.pack(side="left", padx=6)
        ttk.Label(self, textvariable=self.note, wraplength=760).pack(side="bottom", anchor="w")
        self.table = studio.result_table(self, (
            ("앞 열차 진로", 125), ("뒤 열차 진로", 125), ("입력 간격", 95),
            ("입력 간격 경합", 105), ("첫 무경합 간격", 135), ("탐색 단위", 90), ("구배", 85),
        ))
        self.table.bind("<<TreeviewSelect>>", lambda _: self.update_buttons(), add=True)
        self.update_buttons()

    def refresh(self, run_id=None):
        self.rows = {}
        self.table.delete(*self.table.get_children())
        alternative = self.studio.operations.current_alternative()
        if alternative:
            for row in self.studio.project.traffic_runs(alternative["id"]):
                inputs = json.loads(row["inputs_json"])
                result = json.loads(row["result_json"])
                key = str(row["id"])
                self.rows[key] = inputs, result
                first_free = result["first_free_s"]
                self.table.insert("", "end", iid=key, values=(
                    *inputs["route_names"], f"{inputs['requested_s']}초", f"{len(result['requested_conflicts'])}건",
                    "상한 내 없음" if first_free is None else f"{first_free}초", f"{inputs['step_s']}초", grade_label(inputs),
                ))
        if run_id is not None:
            self.table.selection_set(str(run_id))
            self.table.see(str(run_id))
        if self.cancel_event is None:
            text = ("두 열차를 동일한 선로 조건으로 검토합니다. 첫 무경합 간격은 지정한 탐색 단위의 결과입니다."
                    if self.studio.resolved_routes else "진로표에서 개념 진로를 먼저 저장해 주세요.")
            self.note.set(text)
        self.update_buttons()

    def update_buttons(self):
        self.run_button.configure(
            state="normal" if self.studio.resolved_routes and not self.studio.operations.busy else "disabled"
        )
        self.cancel_button.configure(
            state="normal" if self.cancel_event is not None and not self.cancel_event.is_set() else "disabled"
        )
        self.detail_button.configure(state="normal" if self.table.selection() else "disabled")
        self.compare_button.configure(state="normal" if self.table.selection() else "disabled")

    def run(self):
        operations = self.studio.operations
        alternative = operations.current_alternative()
        route_ids = list(self.studio.resolved_routes)
        if not alternative or not route_ids or operations.busy:
            return
        names = [self.studio.routes[key]["name"] for key in route_ids]
        defaults = operations.stock.get(), operations.speed.get(), operations.url.get() or DEFAULT_URL
        dialog = TrafficDialog(self.studio.root, names, defaults)
        if dialog.result is None:
            return
        first, second, stock, speed, url, search, use_grade = dialog.result
        chosen = [route_ids[first], route_ids[second]]
        paths = [self.studio.resolved_routes[key] for key in chosen]
        profiles = operations.select_profiles(paths) if use_grade else None
        if use_grade and profiles is None:
            return
        route_names = [self.studio.routes[key]["name"] for key in chosen]
        alignments, connections, layout = self.studio.alignments, self.studio.connections, self.studio.layout
        alternative_id = alternative["id"]
        cancelled = self.cancel_event = Event()

        def calculate(progress):
            client = OsrdClient(url)
            studies = [build_study(alignments, connections, layout, path, name, stock, speed, profiles)
                       for path, name in zip(paths, route_names)]
            inputs = {
                **grade_inputs(studies[0], profiles),
                "route_ids": chosen, "route_names": route_names, "route_paths": [path.key for path in paths],
                "stock": stock, "speed_kmh": float(speed), "engine": OSRD_VERSION,
                "requested_s": search.requested_s, "step_s": search.step_s, "maximum_s": search.maximum_s,
                "railjson_sha256": sha256(json.dumps(studies[0].railjson, sort_keys=True).encode()).hexdigest(),
            }
            result, cleanup = client.run_pair(*studies, search, cancelled=cancelled.is_set, progress=progress)
            return inputs, result, cleanup

        self.note.set("로컬 OSRD에서 두 열차의 진로와 운전 결과를 확인하고 있습니다.")
        operations.submit(calculate, lambda values: self.finish(alternative_id, *values), self.fail, self.progress)

    def progress(self, stage, gap):
        if not self.cancel_event.is_set():
            self.note.set(f"{stage} · 뒤 열차 출발 간격 {gap}초")

    def cancel(self):
        if self.cancel_event is not None:
            self.cancel_event.set()
            self.note.set("진행 중인 OSRD 요청이 끝나면 탐색을 취소합니다.")
            self.update_buttons()

    def finish(self, alternative_id, inputs, result, cleanup):
        self.cancel_event = None
        try:
            run_id = self.studio.project.add_traffic_run(alternative_id, inputs, result)
        except sqlite3.Error as error:
            self.fail(error)
            return
        current = self.studio.operations.current_alternative()
        if current and current["id"] == alternative_id:
            self.refresh(run_id)
        message = "경합과 출발 간격 검토 결과를 저장했습니다."
        if cleanup:
            message += " · OSRD 임시 항목 정리 실패 " + ", ".join(cleanup)
        self.note.set(message)
        self.update_buttons()

    def fail(self, error):
        self.cancel_event = None
        self.update_buttons()
        if isinstance(error, StudyCancelled):
            self.note.set(str(error))
        else:
            self.note.set("경합과 출발 간격을 계산하지 못했습니다.")
            self.studio.error(error)

    def show_details(self):
        selection = self.table.selection()
        if not selection:
            return
        inputs, result = self.rows[selection[0]]
        first, second = inputs["route_names"]
        value = result["first_free_s"]
        first_free = "탐색 범위 내 없음" if value is None else f"{value}초"
        window = tk.Toplevel(self)
        window.title("두 열차 경합 상세")
        window.minsize(580, 220)
        ttk.Label(window, text=grade_details(inputs), wraplength=550).pack(anchor="w", padx=10)
        ttk.Label(window, text=f"{first} → {second} · {inputs['stock']} · {inputs['speed_kmh']:g} km/h").pack(
            anchor="w", padx=10, pady=(10, 0)
        )
        ttk.Label(
            window, text=f"첫 무경합 간격 {first_free} · 0~{inputs['maximum_s']}초 / {inputs['step_s']}초 단위"
                         f" · 검사 {result['tested_grid_points']}지점"
        ).pack(anchor="w", padx=10, pady=4)
        frame = ttk.LabelFrame(window, text=f"입력 간격 {inputs['requested_s']}초의 경합", padding=8)
        frame.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        conflicts = result["requested_conflicts"]
        if not conflicts:
            ttk.Label(frame, text="OSRD 경합 없음").pack(anchor="w")
            return
        table = self.studio.result_table(frame, (("경합", 90), ("시작 (초)", 85), ("종료 (초)", 85), ("OSRD 검지 자원", 330)))
        for conflict in conflicts:
            kind = "점유 경합" if conflict["type"] == "Spacing" else "진로 경합"
            zones = ", ".join(dict.fromkeys(item["zone"] for item in conflict["requirements"]))
            table.insert("", "end", values=(kind, f"{conflict['start_ms'] / 1000:.3f}",
                                           f"{conflict['end_ms'] / 1000:.3f}", zones))

    def show_comparison(self):
        selection = self.table.selection()
        alternative = self.studio.operations.current_alternative()
        if not selection or not alternative:
            return
        run_id = selection[0]
        inputs, result = self.rows[run_id]
        rows = self.studio.project.other_traffic_runs(alternative["id"])
        matches = comparable_runs(inputs, rows)
        if not matches:
            self.note.set("같은 선로망의 다른 신호 대안에서 동일한 진로·차량·구배·탐색 조건으로 검토한 결과를 저장해 주세요.")
            return
        TrafficComparison(self, alternative["name"], run_id, inputs, result, matches)
