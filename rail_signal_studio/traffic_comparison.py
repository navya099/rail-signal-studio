"""Compare recorded traffic studies made on the same track revision."""

import json
import tkinter as tk
from tkinter import ttk


OPERATING_INPUTS = ("engine", "stock", "speed_kmh", "requested_s", "step_s", "maximum_s", "route_paths")


def comparable_runs(baseline, rows):
    # Route IDs and names can differ between alternatives. The ordered path
    # snapshots retain physical ranges, movement direction, and train order.
    if any(key not in baseline for key in OPERATING_INPUTS):
        return []
    matches = []
    for row in rows:
        inputs = json.loads(row["inputs_json"])
        if inputs.get("grade_sha256") != baseline.get("grade_sha256"):
            continue
        if all(key in inputs and baseline[key] == inputs[key] for key in OPERATING_INPUTS):
            matches.append((row, inputs, json.loads(row["result_json"])))
    return matches


def comparison_rows(baseline, candidate):
    baseline_conflicts = len(baseline["requested_conflicts"])
    candidate_conflicts = len(candidate["requested_conflicts"])
    first, second = baseline["first_free_s"], candidate["first_free_s"]
    gap_delta = f"{second - first:+d}초" if first is not None and second is not None else "—"
    return (
        ("입력 간격의 경합", f"{baseline_conflicts}건", f"{candidate_conflicts}건",
         f"{candidate_conflicts - baseline_conflicts:+d}건"),
        ("첫 무경합 간격", "상한 내 없음" if first is None else f"{first}초",
         "상한 내 없음" if second is None else f"{second}초", gap_delta),
    )


class TrafficComparison(tk.Toplevel):
    def __init__(self, parent, baseline_name, baseline_id, inputs, result, matches):
        super().__init__(parent)
        self.title("신호 대안 운영 비교")
        self.minsize(650, 245)
        self.baseline = result
        self.matches = matches
        body = ttk.Frame(self, padding=12)
        body.pack(fill="both", expand=True)

        ttk.Label(body, text=f"기준 대안  {baseline_name}  ·  실행 #{baseline_id}").pack(anchor="w")
        first, second = inputs["route_names"]
        ttk.Label(body, text=f"기준 진로  {first} / {second}  ·  {inputs['stock']}  ·  "
                             f"{inputs['speed_kmh']:g} km/h  ·  OSRD {inputs['engine']}").pack(anchor="w", pady=(3, 0))
        ttk.Label(body, text=f"입력 간격 {inputs['requested_s']}초  ·  "
                             f"탐색 0~{inputs['maximum_s']}초, {inputs['step_s']}초 단위").pack(anchor="w", pady=(3, 8))

        ttk.Label(body, text="비교할 대안과 실행 (UTC)").pack(anchor="w")
        labels = [f"{row['alternative_name']}  ·  #{row['id']}  ·  {row['recorded_at']}" for row, _, _ in matches]
        self.candidate = ttk.Combobox(body, state="readonly", values=labels)
        self.candidate.pack(fill="x", pady=(3, 0))
        self.candidate.bind("<<ComboboxSelected>>", lambda _: self.refresh())
        self.candidate_routes = tk.StringVar(master=self)
        ttk.Label(body, textvariable=self.candidate_routes).pack(anchor="w", pady=(3, 6))

        self.table = ttk.Treeview(body, columns=("metric", "baseline", "candidate", "delta"),
                                  show="headings", height=2)
        for column, title, width in (
            ("metric", "항목", 160), ("baseline", "기준", 100),
            ("candidate", "비교", 100), ("delta", "비교 − 기준", 110),
        ):
            self.table.heading(column, text=title)
            self.table.column(column, width=width, anchor="w" if column == "metric" else "e")
        self.table.pack(fill="x")
        self.candidate.current(0)
        self.refresh()

    def refresh(self):
        _, inputs, result = self.matches[self.candidate.current()]
        first, second = inputs["route_names"]
        self.candidate_routes.set(f"비교 진로  {first} / {second}")
        self.table.delete(*self.table.get_children())
        for values in comparison_rows(self.baseline, result):
            self.table.insert("", "end", values=values)
