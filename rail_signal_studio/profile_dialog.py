"""Inspect a vertical alignment and the active alternative's detection boundaries."""

import tkinter as tk
from tkinter import simpledialog, ttk

from .landxml import number


class ProfileDialog(simpledialog.Dialog):
    def __init__(self, parent, line, profiles, boundaries):
        self.profiles = profiles
        self.markers = [line["start_station_m"] + row["offset_m"] for row in boundaries
                        if row["alignment_id"] == line["id"]]
        super().__init__(parent, f"종단면도 · {line['name']}")

    def body(self, frame):
        bar = ttk.Frame(frame)
        bar.pack(fill="x")
        self.choice = ttk.Combobox(bar, state="readonly", width=25,
                                   values=[f"{i}. {p.name}" for i, p in enumerate(self.profiles, 1)])
        self.choice.current(0)
        self.choice.pack(side="left")
        self.choice.bind("<<ComboboxSelected>>", self.draw)
        ttk.Label(bar, text="측점 (m)").pack(side="left", padx=8)
        self.station = ttk.Entry(bar, width=14)
        self.station.pack(side="left")
        self.station.bind("<Return>", self.lookup)
        ttk.Button(bar, text="조회", command=self.lookup).pack(side="left", padx=5)
        self.canvas = tk.Canvas(frame, width=740, height=305, background="#f7fafc", highlightthickness=0)
        self.canvas.pack(pady=8)
        self.canvas.bind("<Motion>", self.hover)
        self.readout = ttk.Label(frame)
        self.readout.pack(anchor="w")
        ttk.Label(frame, text="파란선  설계 종단     주황 점선  검지 경계     가로·세로 축척은 서로 다릅니다.").pack(anchor="w")
        self.draw()
        return self.station

    def buttonbox(self):
        ttk.Button(self, text="닫기", command=self.cancel).pack(pady=6)
        self.bind("<Escape>", self.cancel)

    def draw(self, event=None):
        c = self.canvas
        c.delete("all")
        self.profile = self.profiles[self.choice.current()]
        self.readout.configure(text="")
        self.station.delete(0, "end")
        if self.profile.error:
            c.create_text(370, 150, text=self.profile.error, width=600)
            return
        samples = list(self.profile.samples())
        self.start, self.end = samples[0][0], samples[-1][0]
        elevations = [z for _, z in samples]
        self.low = min(elevations) - 0.5
        self.high = max(elevations) + 0.5
        c.create_text(42, 12, text="표고 (m)")
        for i in range(5):
            y = 260 - i * 58
            value = self.low + (self.high - self.low) * i / 4
            c.create_line(85, y, 690, y, fill="#dce4eb")
            c.create_text(79, y, anchor="e", text=f"{value:.2f}")
            x = 85 + 605 * i / 4
            station = self.start + (self.end - self.start) * i / 4
            c.create_text(x, 276, text=f"{station:.2f}")
        c.create_text(388, 295, text="측점 (m)")
        for at in self.markers:
            if self.start <= at <= self.end:
                x = self.x(at)
                c.create_line(x, 28, x, 260, fill="#b85a12", dash=(4, 3), tags="boundary")
        c.create_line(*[(self.x(at), self.y(z)) for at, z in samples], fill="#205582", width=3)
        self.show(self.start)

    def x(self, at):
        return 85 + (at - self.start) / (self.end - self.start) * 605

    def y(self, elevation):
        return 260 - (elevation - self.low) / (self.high - self.low) * 232

    def lookup(self, event=None):
        try:
            self.show(number(self.station.get(), "측점"))
        except ValueError as error:
            self.canvas.delete("cursor")
            self.readout.configure(text=str(error))

    def hover(self, event):
        if not self.profile.error and 85 <= event.x <= 690:
            self.show(min(self.end, self.start + (event.x - 85) / 605 * (self.end - self.start)))

    def show(self, at):
        elevation, grade = self.profile.at(at)
        x, y = self.x(at), self.y(elevation)
        self.canvas.delete("cursor")
        self.canvas.create_line(x, 28, x, 260, fill="#05857f", tags="cursor")
        self.canvas.create_oval(x-4, y-4, x+4, y+4, fill="#05857f", outline="white", tags="cursor")
        self.readout.configure(text=f"측점 {at:.3f} m     표고 {elevation:.3f} m     구배 {grade*1000:+.3f} ‰")
