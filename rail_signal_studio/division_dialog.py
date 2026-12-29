"""Preview additive boundary changes before committing an alternative."""

import sqlite3
import tkinter as tk
from tkinter import simpledialog, ttk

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
        columns = ("측점 (m)", "구분", "직전 구간 (m)", "정속 통과 (초)")
        self.table = ttk.Treeview(box, columns=columns, show="headings", height=10)
        for key in columns:
            self.table.heading(key, text=key)
            self.table.column(key, width=155, anchor="center")
        scroll = ttk.Scrollbar(box, command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.table.pack(fill="both", expand=True)
        ttk.Label(frame, text="기존 경계는 유지됩니다. 선형 시작·끝은 자동으로 경계가 되지 않습니다.").pack(anchor="w")
        ttk.Label(frame, text="설계속도 기준 정속 추정치이며 제동거리와 분기 경로 길이는 검증하지 않습니다.").pack(anchor="w")
        return form.winfo_children()[1]

    def buttonbox(self):
        box = ttk.Frame(self)
        box.pack(pady=8)
        self.commit = ttk.Button(box, text="분할 적용", command=self.ok)
        self.commit.pack(side="left")
        ttk.Button(box, text="취소", command=self.cancel).pack(side="left", padx=6)
        self.bind("<Escape>", self.cancel)
        self.traces = [(field, field.trace_add("write", self.invalidate))
                       for field in [*self.fields, self.profile]]
        self.update_preview()

    def destroy(self):
        for field, token in self.traces:
            field.trace_remove("write", token)
        super().destroy()

    def invalidate(self, *_):
        self.preview = None
        self.table.delete(*self.table.get_children())
        self.commit.configure(state="disabled")
        self.summary.configure(text="입력값을 변경했습니다. 미리보기를 실행하세요.")

    def update_preview(self):
        self.invalidate()
        profile = self.profile.get()
        self.args = (self.alt["id"], self.line["id"], *(field.get().strip() for field in self.fields),
                     None if profile == "변경 안 함" else profile)
        try:
            self.preview = self.project.preview_division(*self.args)
        except (ValueError, sqlite3.Error) as error:
            self.summary.configure(text=str(error))
            return
        plan = self.preview.plan
        additions = self.preview.additions
        previous = None
        for at, source in plan.points:
            length = at - previous if previous is not None else None
            self.table.insert("", "end", values=(
                f"{self.line['start_station_m'] + at:.3f}", source,
                f"{length:.3f}" if length else "—", f"{length * 3.6 / plan.speed:.2f}" if length else "—"))
            previous = at
        devices = (f"대안 전체 자동 설비 교체 {len(self.preview.previous)}개 → {len(self.preview.planned)}개" if self.preview.profile
                   else "설비 유지 · 경계 변경 후 자동배치 별도 적용")
        self.summary.configure(text=f"길이 상한 {plan.limit:.3f} m · 경계 {len(additions)}개 추가 · {devices}")
        if additions or self.preview.profile:
            self.commit.configure(state="normal")

    def validate(self):
        if self.preview is None:
            return False
        try:
            self.project.apply_division(*self.args, self.preview)
        except (ValueError, sqlite3.Error) as error:
            self.invalidate()
            self.summary.configure(text=str(error))
            return False
        self.result = len(self.preview.additions)
        return True
