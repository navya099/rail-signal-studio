"""Desktop controls and run history for local OSRD studies."""

from hashlib import sha256
import json
from queue import Empty, Queue
import sqlite3
from threading import Thread
import tkinter as tk
from tkinter import simpledialog, ttk

from .osrd import DEFAULT_URL, OSRD_VERSION, OsrdClient, build_study


def grade_inputs(study, profiles):
    if not profiles:
        return {}
    slopes = [(track["id"], track["slopes"]) for track in study.railjson["track_sections"]]
    return {
        "grade_profiles": {str(key): profile.name for key, profile in profiles.items()},
        "grade_sha256": sha256(json.dumps(slopes, sort_keys=True).encode()).hexdigest(),
    }


def grade_label(inputs):
    return "설계 종단" if inputs.get("grade_sha256") else "평탄"


def grade_details(inputs):
    names = ", ".join(inputs.get("grade_profiles", {}).values())
    return f"설계 종단 · {names}" if names else "평탄 선로"


class Operations(ttk.Frame):
    def __init__(self, studio):
        super().__init__(studio.tray, padding=6)
        self.studio = studio
        self.worker = None
        self.rows = {}
        self.routes = []
        self.results = Queue()
        self.note = tk.StringVar(value="진로표에서 개념 진로를 먼저 저장해 주세요.")
        controls = ttk.Frame(self)
        controls.pack(fill="x")
        self.route = ttk.Combobox(controls, state="readonly", width=15)
        self.route.bind("<<ComboboxSelected>>", lambda _: self.update_buttons())
        self.stock = ttk.Entry(controls, width=17)
        self.speed = ttk.Entry(controls, width=8)
        self.speed.insert(0, "80")
        self.url = ttk.Entry(controls, width=26)
        self.url.insert(0, DEFAULT_URL)
        for column, (label, control) in enumerate(
            (("진로", self.route), ("OSRD 비전기 차량 이름", self.stock),
             ("제한속도 (km/h)", self.speed), ("로컬 OSRD 주소", self.url))
        ):
            ttk.Label(controls, text=label).grid(row=0, column=column, sticky="w", padx=(0, 8))
            control.grid(row=1, column=column, sticky="ew", padx=(0, 8), pady=(2, 5))
        self.use_grade = tk.BooleanVar(self)
        ttk.Checkbutton(controls, text="종단구배 적용", variable=self.use_grade).grid(
            row=0, column=4, columnspan=2, sticky="w")
        self.run_button = ttk.Button(controls, text="운전시분 계산", command=self.run)
        self.run_button.grid(row=1, column=4, sticky="w", pady=(2, 5))
        self.chart_button = ttk.Button(controls, text="시공간도", command=self.show_chart)
        self.chart_button.grid(row=1, column=5, sticky="w", padx=6, pady=(2, 5))
        ttk.Label(self, textvariable=self.note, wraplength=740).pack(side="bottom", anchor="w")
        self.table = studio.result_table(
            self, (("진로", 75), ("차량", 155), ("제한속도", 95), ("운전시분", 95), ("거리", 90), ("실행 시각 (UTC)", 155), ("구배", 85))
        )
        self.table.bind("<<TreeviewSelect>>", lambda _: self.update_buttons(), add=True)
        self.update_buttons()

    @property
    def busy(self):
        return self.worker is not None

    def current_alternative(self):
        return self.studio.selected(self.studio.alternative, self.studio.alternatives)

    def refresh(self, run_id=None):
        selected_route = self.route.get()
        self.routes = list(self.studio.resolved_routes)
        names = [self.studio.routes[key]["name"] for key in self.routes]
        self.route.configure(values=names)
        self.route.set("")
        if names:
            self.route.current(names.index(selected_route) if selected_route in names else 0)
        alternative = self.current_alternative()
        self.rows = {}
        self.table.delete(*self.table.get_children())
        if alternative:
            for row in self.studio.project.simulation_runs(alternative["id"]):
                inputs, samples = json.loads(row["inputs_json"]), json.loads(row["samples_json"])
                key = str(row["id"])
                self.rows[key] = inputs, samples
                duration_ms, distance_mm, _ = samples[-1]
                self.table.insert("", "end", iid=key, values=(
                    inputs["route_name"], inputs["stock"], f"{inputs['speed_kmh']:g} km/h",
                    f"{duration_ms / 1000:.1f} s", f"{distance_mm / 1000:.1f} m", row["recorded_at"], grade_label(inputs),
                ))
        if run_id is not None:
            self.table.selection_set(str(run_id))
        if not self.busy:
            self.note.set("종단구배 적용을 해제하면 평탄 선로로 계산합니다." if names else "진로표에서 개념 진로를 먼저 저장해 주세요.")
        self.update_buttons()

    def update_buttons(self):
        self.run_button.configure(state="normal" if self.route.current() >= 0 and not self.busy else "disabled")
        self.chart_button.configure(state="normal" if self.table.selection() else "disabled")

    def select_profiles(self, paths):
        """Read source data on the UI thread, before starting the OSRD worker."""
        chosen = {}
        try:
            for key in dict.fromkeys(key for path in paths for key, _, _ in path.key):
                name = self.studio.lines[key]["name"]
                options = self.studio.project.profiles(key)
                if not options:
                    raise ValueError(f"{name} 선형에 설계 종단이 없습니다. 평탄 가정은 종단구배 적용을 해제하세요.")
                index = 1
                if len(options) > 1:
                    labels = "\n".join(f"{i}. {p.name}" for i, p in enumerate(options, 1))
                    index = simpledialog.askinteger("설계 종단 선택", f"{name} · 사용할 번호를 입력하세요.\n{labels}",
                                                    minvalue=1, maxvalue=len(options), parent=self.studio.root)
                    if index is None:
                        return None
                profile = options[index - 1]
                if profile.error:
                    raise ValueError(f"{name} · {profile.error}")
                chosen[key] = profile
        except (OSError, ValueError, sqlite3.Error) as error:
            self.studio.error(error)
            return None
        return chosen

    def run(self):
        alternative = self.current_alternative()
        index = self.route.current()
        if not alternative or index < 0 or self.busy:
            return
        route_id = self.routes[index]
        route = self.studio.resolved_routes[route_id]
        profiles = None
        if self.use_grade.get():
            profiles = self.select_profiles([route])
            if profiles is None:
                return
        name = self.studio.routes[route_id]["name"]
        stock, speed, url = self.stock.get().strip(), self.speed.get(), self.url.get().strip()
        alignments, connections, layout = self.studio.alignments, self.studio.connections, self.studio.layout
        alternative_id = alternative["id"]
        def calculate(_progress):
            client = OsrdClient(url)
            study = build_study(alignments, connections, layout, route, name, stock, speed, profiles)
            inputs = {
                **grade_inputs(study, profiles),
                "route_name": name, "route_id": route_id, "route_path": route.key,
                "stock": stock, "speed_kmh": float(speed), "engine": OSRD_VERSION,
                "railjson_sha256": sha256(json.dumps(study.railjson, sort_keys=True).encode()).hexdigest(),
            }
            samples, cleanup_notes = client.run(study)
            return inputs, samples, cleanup_notes

        self.note.set("로컬 OSRD에서 운전시분을 계산하고 있습니다.")
        self.submit(calculate, lambda values: self.finish_run(alternative_id, *values), self.show_run_error)

    def submit(self, calculate, complete, failed, progress=lambda *_: None):
        results = self.results

        def work():
            try:
                result = calculate(lambda *args: results.put(("progress", args)))
            except Exception as error:
                results.put(("failed", error))
            else:
                results.put(("complete", result))

        self.worker = Thread(target=work, daemon=True)
        self.worker.start()
        self.update_buttons()
        self.studio.traffic.update_buttons()
        self.after(100, self.collect, complete, failed, progress)

    def collect(self, complete, failed, progress):
        try:
            event, data = self.results.get_nowait()
            while event == "progress":
                progress(*data)
                event, data = self.results.get_nowait()
        except Empty:
            self.after(100, self.collect, complete, failed, progress)
            return
        self.worker = None
        self.update_buttons()
        self.studio.traffic.update_buttons()
        if event == "failed":
            failed(data)
        else:
            complete(data)

    def show_run_error(self, error):
        self.note.set("운전시분을 계산하지 못했습니다.")
        self.studio.error(error)

    def finish_run(self, alternative_id, inputs, samples, cleanup_notes):
        try:
            run_id = self.studio.project.add_simulation_run(alternative_id, inputs, samples)
        except sqlite3.Error as error:
            self.note.set("운전 결과를 저장하지 못했습니다.")
            self.studio.error(error)
            return
        current = self.current_alternative()
        if current and current["id"] == alternative_id:
            self.refresh(run_id)
        self.note.set(
            "운전 결과를 저장했습니다. · OSRD 임시 항목 정리 실패 " + ", ".join(cleanup_notes)
            if cleanup_notes else "운전 결과를 저장했습니다."
        )

    def show_chart(self):
        selected = self.table.selection()
        if not selected:
            return
        inputs, samples = self.rows[selected[0]]
        window = tk.Toplevel(self)
        window.title(f"{inputs['route_name']} · 단일 열차 시공간도")
        window.geometry("610x365")
        window.minsize(360, 245)
        ttk.Label(window, text=f"{inputs['stock']} · OSRD {inputs['engine']}").pack(anchor="w", padx=12, pady=8)
        ttk.Label(window, text=grade_details(inputs), wraplength=550).pack(anchor="w", padx=12)
        canvas = tk.Canvas(window, background="#f5f8fc", highlightthickness=0)
        canvas.pack(fill="both", expand=True, padx=8, pady=(0, 8))

        def draw(event):
            canvas.delete("all")
            left, bottom = 64, event.height - 46
            right, top = event.width - 28, 24
            duration, distance, _ = samples[-1]
            canvas.create_line(left, top, left, bottom, right, bottom, fill="#46586b")
            for index in range(5):
                ratio = index / 4
                x = left + ratio * (right - left)
                y = bottom - ratio * (bottom - top)
                canvas.create_text(x, bottom + 14, text=f"{ratio * duration / 1000:.1f}", fill="#46586b")
                canvas.create_text(left - 8, y, text=f"{ratio * distance / 1000:.0f}", anchor="e", fill="#46586b")
                if index:
                    canvas.create_line(left + 1, y, right, y, fill="#dbe4ee")
            canvas.create_text(8, 9, text="거리 (m)", anchor="w", fill="#46586b")
            canvas.create_text((left + right) / 2, bottom + 32, text="경과 시간 (s)", fill="#46586b")
            coordinates = [(left + t / duration * (right - left), bottom - d / distance * (bottom - top))
                           for t, d, _ in samples]
            canvas.create_line(*coordinates, fill="#087c82", width=3)

        canvas.bind("<Configure>", draw)
