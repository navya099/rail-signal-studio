"""Preview additive boundary changes before committing an alternative."""

import sqlite3
import tkinter as tk
from tkinter import simpledialog, ttk

from .division import Braking, EPSILON
from .landxml import number
from .placement import PROFILES


class DivisionDialog(simpledialog.Dialog):
    def __init__(self, parent, project, alt, line):
        self.project = project
        self.alt = alt
        self.line = line
        super().__init__(parent, "폐색 자동분할 · 개념설계")

    def body(self, frame):
        start = self.line["start_station_m"]
        end = start + self.line["length_m"]
        ttk.Label(frame, text=f"{self.alt['name']} · {self.line['name']} · {start:.3f}–{end:.3f} m").pack(anchor="w")
        form = ttk.Frame(frame)
        form.pack(fill="x", pady=6)
        self.fields = []
        for i, (caption, default) in enumerate([
            ("목표 길이 (m)", "500"), ("설계속도 (km/h)", "100"),
            ("통과시간 상한 (초, 선택)", ""), ("정거장 경계 측점 (m, 쉼표 구분)", ""),
        ]):
            value = tk.StringVar(form, default)
            self.fields.append(value)
            ttk.Label(form, text=caption).grid(row=i//2, column=2*(i%2), sticky="w", padx=4)
            ttk.Entry(form, textvariable=value, width=18).grid(row=i//2, column=2*(i%2)+1)
        self.ends, self.skipped = self.project.station_endpoints(self.line["revision_id"], self.line["id"])
        if self.ends or self.skipped:
            ttk.Button(form, text="역내 선로 양 끝 불러오기", command=self.load_ends).grid(
                row=2, column=2, columnspan=2, sticky="e")
        brake = ttk.LabelFrame(frame, text="제동거리 기반 분할 · 단일 선형 개념 검토", padding=5)
        brake.pack(fill="x", pady=4)
        self.enabled = tk.BooleanVar(brake)
        self.deceleration = tk.StringVar(brake, "1.2")
        self.delay = tk.StringVar(brake, "2")
        self.direction = tk.StringVar(brake, "양방향")
        self.vertical = tk.StringVar(brake, "평탄 가정")
        ttk.Checkbutton(brake, text="사용", variable=self.enabled).grid(row=0, column=0)
        ttk.Label(brake, text="감속도 (m/s²)").grid(row=0, column=1)
        decel = ttk.Entry(brake, textvariable=self.deceleration, width=8)
        decel.grid(row=0, column=2)
        ttk.Label(brake, text="제동 지연 (초)").grid(row=0, column=3, padx=8)
        delay = ttk.Entry(brake, textvariable=self.delay, width=8)
        delay.grid(row=0, column=4)
        direction = ttk.Combobox(brake, textvariable=self.direction, width=12,
                                 values=["양방향", "측점 증가", "측점 감소"])
        direction.grid(row=0, column=5, padx=6)
        self.grade = ttk.Combobox(brake, textvariable=self.vertical, width=26)
        self.grade.grid(row=1, column=1, columnspan=3, sticky="w", pady=4)
        self.grade.configure(values=["평탄 가정"])
        self.grade_error = ttk.Label(brake)
        self.grade_error.grid(row=1, column=4, columnspan=2)

        def toggle(*_):
            enabled = self.enabled.get()
            for entry in (decel, delay):
                entry.configure(state="normal" if enabled else "disabled")
            for choice in (direction, self.grade):
                choice.configure(state="readonly" if enabled else "disabled")
            if enabled:
                try:
                    options = self.project.profiles(self.line["id"])
                    self.grade.configure(values=["평탄 가정", *[f"{i}. {p.name}" for i, p in enumerate(options, 1)]])
                    self.grade_error.configure(text="" if options else "설계 종단 없음")
                except (OSError, ValueError, sqlite3.Error):
                    self.grade_error.configure(text="종단 원본 읽기 실패")
        self.toggle_trace = self.enabled.trace_add("write", toggle)
        toggle()
        bar = ttk.Frame(frame)
        bar.pack(fill="x")
        ttk.Label(bar, text="대안 전체 자동 설비").pack(side="left")
        self.profile = tk.StringVar(frame, "변경 안 함")
        ttk.Combobox(bar, textvariable=self.profile, values=["변경 안 함", *PROFILES],
                     state="readonly", width=15).pack(side="left", padx=6)
        ttk.Button(bar, text="미리보기", command=self.update_preview).pack(side="right")
        self.summary = ttk.Label(frame, wraplength=650)
        self.summary.pack(anchor="w", pady=6)
        box = ttk.Frame(frame)
        box.pack(fill="both", expand=True)
        columns = ("측점 (m)", "구분", "직전 구간 (m)", "정속 통과 (초)", "불리 구배 (‰)", "제동거리 (m)", "여유 (m)")
        self.table = ttk.Treeview(box, columns=columns, show="headings", height=10)
        for key in columns:
            self.table.heading(key, text=key)
            self.table.column(key, width=109, anchor="center")
        self.table.tag_configure("short", foreground="#a11d22", background="#ffe8e5")
        scroll = ttk.Scrollbar(box, command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.table.pack(fill="both", expand=True)
        ttk.Label(frame, text="기존 경계는 유지됩니다. 선형 시작·끝은 자동으로 경계가 되지 않습니다.").pack(anchor="w")
        ttk.Label(frame, text="제동분할은 정속 지연과 일정 감속을 가정합니다. 입력 기본값은 예시이며 분기 경로는 검증하지 않습니다.").pack(anchor="w")
        return form.winfo_children()[1]

    def buttonbox(self):
        box = ttk.Frame(self)
        box.pack(pady=8)
        self.commit = ttk.Button(box, text="분할 적용", command=self.ok)
        self.commit.pack(side="left")
        ttk.Button(box, text="취소", command=self.cancel).pack(side="left", padx=6)
        self.bind("<Escape>", self.cancel)
        self.traces = [(field, field.trace_add("write", self.invalidate))
                       for field in [*self.fields, self.profile, self.enabled, self.delay,
                                     self.deceleration, self.direction, self.vertical]]
        self.update_preview()

    def destroy(self):
        self.enabled.trace_remove("write", self.toggle_trace)
        for field, token in self.traces:
            field.trace_remove("write", token)
        super().destroy()

    def invalidate(self, *_):
        self.preview = None
        self.table.delete(*self.table.get_children())
        self.commit.configure(state="disabled")
        self.summary.configure(text="입력값을 변경했습니다. 미리보기를 실행하세요.")

    def load_ends(self):
        existing = self.fields[3].get().strip()
        items = [item.strip() for item in existing.split(",")] if existing else []
        self.fields[3].set(", ".join(dict.fromkeys(items + [str(at) for at in self.ends])))
        text = f"역내 선로 끝 측점 {len(self.ends)}개를 불러왔습니다. 미리보기를 실행하세요."
        if self.skipped:
            text += " 분기기 접속점 제외 " + ", ".join(f"{at:.3f} m" for at in self.skipped)
        self.summary.configure(text=text)

    def update_preview(self):
        self.invalidate()
        profile = self.profile.get()
        self.args = (self.alt["id"], self.line["id"], *(field.get().strip() for field in self.fields),
                     None if profile == "변경 안 함" else profile)
        try:
            braking = None
            if self.enabled.get():
                index = self.grade.current()
                if index < 0:
                    raise ValueError("종단을 선택하세요.")
                braking = Braking(number(self.deceleration.get(), "감속도"), number(self.delay.get(), "제동 지연"),
                                  {"양방향": 0, "측점 증가": 1, "측점 감소": -1}[self.direction.get()],
                                  index - 1 if index else None)
            self.preview = self.project.preview_division(*self.args, braking=braking)
        except (OSError, ValueError, sqlite3.Error) as error:
            self.summary.configure(text=str(error))
            return
        plan = self.preview.plan
        additions = self.preview.additions
        previous = None
        for i, (at, source) in enumerate(plan.points):
            length = at - previous if previous is not None else None
            check = plan.checks[i-1] if i and plan.checks else None
            details = (f"{check.grade * 1000:+.3f}", f"{check.distance:.3f}", f"{check.margin:+.3f}") if check else ("—",)*3
            tags = ("short",) if check and check.margin < -EPSILON else ()
            self.table.insert("", "end", tags=tags, values=(
                f"{self.line['start_station_m'] + at:.3f}", source,
                f"{length:.3f}" if length else "—", f"{length * 3.6 / plan.speed:.2f}" if length else "—", *details))
            previous = at
        devices = (f"대안 전체 자동 설비 교체 {len(self.preview.previous)}개 → {len(self.preview.planned)}개" if self.preview.profile
                   else "설비 유지 · 경계 변경 후 자동배치 별도 적용")
        if plan.short_count:
            self.summary.configure(text=f"제동거리 부족 {plan.short_count}개 구간 · 적용 불가 · 길이 상한과 고정 경계, 속도를 확인하세요.")
            return
        self.summary.configure(text=f"길이 상한 {plan.limit:.3f} m · 경계 {len(additions)}개 추가 · {devices}")
        if additions or self.preview.profile:
            self.commit.configure(state="normal")

    def validate(self):
        if self.preview is None:
            return False
        try:
            self.project.apply_division(*self.args, self.preview)
        except (OSError, ValueError, sqlite3.Error) as error:
            self.invalidate()
            self.summary.configure(text=str(error))
            return False
        self.result = len(self.preview.additions)
        return True
