"""Station layout editor for the active track revision."""

import sqlite3
import tkinter as tk
from tkinter import simpledialog, ttk

from .stations import ROLES


class TrackDialog(simpledialog.Dialog):
    def __init__(self, panel, track):
        self.panel = panel
        self.track = track
        super().__init__(panel.studio.root, "역내 선로 편집" if track else "역내 선로 추가")

    def body(self, frame):
        studio = self.panel.studio
        track = self.track
        selected = self.panel.selected()
        stations = sorted({t.station for t in self.panel.tracks.values()})
        self.station = ttk.Combobox(frame, values=stations)
        if selected:
            self.station.set(selected.station)
        self.label = ttk.Entry(frame)
        self.role = ttk.Combobox(frame, values=ROLES, state="readonly")
        self.role.current(0)
        self.line = ttk.Combobox(frame, width=35, state="readonly",
                                 values=[f"{r['name']} · {r['id']}" for r in studio.alignments])
        self.line.current(studio.alignment.current())
        self.positions = [ttk.Entry(frame) for _ in range(4)]
        if track:
            self.label.insert(0, track.label)
            self.role.set(track.role)
            self.line.current(list(studio.lines).index(track.span.alignment_id))
            origin = studio.lines[track.span.alignment_id]["start_station_m"]
            for i, span in enumerate((track.span, track.platform)):
                if span:
                    self.positions[2*i].insert(0, str(origin + span.start_m))
                    self.positions[2*i+1].insert(0, str(origin + span.end_m))

        captions = ("정거장명 (입력 또는 선택)", "선로명", "용도", "기준 선형", "시작 측점 (m)", "끝 측점 (m)",
                    "승강장 시작 (m, 선택)", "승강장 끝 (m, 선택)")
        for i, widget in enumerate([self.station, self.label, self.role, self.line, *self.positions]):
            ttk.Label(frame, text=captions[i]).grid(row=i, column=0, sticky="w", padx=5)
            widget.grid(row=i, column=1, sticky="ew", pady=3)
        self.note = ttk.Label(frame, wraplength=420)
        self.note.grid(row=8, columnspan=2, sticky="w")
        self.line.bind("<<ComboboxSelected>>", self.hint)
        self.hint()
        return self.station

    def hint(self, event=None):
        line = self.panel.studio.alignments[self.line.current()]
        start = line["start_station_m"]
        self.note.configure(text=f"범위 {start:.3f}–{start + line['length_m']:.3f} m · 새 리비전에 저장됩니다.")

    def validate(self):
        studio = self.panel.studio
        line = studio.alignments[self.line.current()]
        try:
            self.result = studio.project.save_station_track(
                line["revision_id"], line["id"], self.station.get(), self.label.get(), self.role.get(),
                *(entry.get().strip() for entry in self.positions),
                track_id=self.panel.key() if self.track else None)
        except (ValueError, sqlite3.Error) as error:
            self.note.configure(text=str(error))
            return False
        self.saved = self.station.get().strip(), self.label.get().strip()
        return True


class StationPanel(ttk.Frame):
    def __init__(self, studio):
        super().__init__(studio.tray, padding=6)
        self.studio = studio
        self.tracks = {}
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        self.add = ttk.Button(bar, text="역내 선로 추가", command=self.edit)
        self.change = ttk.Button(bar, text="수정", command=lambda: self.edit(True))
        self.remove = ttk.Button(bar, text="삭제", command=self.delete)
        for btn in (self.add, self.change, self.remove):
            btn.pack(side="left", padx=3)
        ttk.Label(bar, text="청록색  선택 선로   ·   보라색  같은 역 선로   ·   주황색  승강장").pack(side="right")
        self.table = studio.result_table(self, [
            ("정거장", 100), ("선로명", 85), ("용도", 75), ("선형", 90),
            ("선로 측점 (m)", 180), ("승강장 측점 (m)", 180), ("분기기", 95)])

    def key(self):
        selected = self.table.selection()
        return int(selected[0]) if selected else None

    def selected(self):
        return self.tracks.get(self.key())

    def refresh(self, revision):
        self.tracks = self.studio.project.station_tracks(revision["id"]) if revision else {}
        self.table.delete(*self.table.get_children())
        for key, t in self.tracks.items():
            line = self.studio.lines[t.span.alignment_id]
            origin = line["start_station_m"]
            def extent(span):
                return f"{origin+span.start_m:.3f}–{origin+span.end_m:.3f}" if span else "—"
            switches = t.switches(self.studio.connections, self.studio.lines)
            self.table.insert("", "end", iid=str(key), values=(
                t.station, t.label, t.role, line["name"], extent(t.span), extent(t.platform),
                ", ".join(f"P{i}" for i in switches) or "—"))

    def update_buttons(self):
        self.add.configure(state="normal" if self.studio.alignments else "disabled")
        for button in (self.change, self.remove):
            button.configure(state="normal" if self.selected() else "disabled")

    def edit(self, editing=False):
        dialog = TrackDialog(self, self.selected() if editing else None)
        if dialog.result:
            self.studio.select_new_revision(dialog.result)
            for key, t in self.tracks.items():
                if (t.station, t.label) == dialog.saved:
                    self.table.selection_set(str(key))
                    self.table.see(str(key))
                    break

    def delete(self):
        revision = self.studio.selected(self.studio.revision, self.studio.revisions)
        if revision and self.selected():
            try:
                child = self.studio.project.remove_station_track(revision["id"], self.key())
            except (ValueError, sqlite3.Error) as error:
                self.studio.error(error)
                return
            self.studio.select_new_revision(child)

    def inspect(self):
        track = self.selected()
        if not track:
            return "정거장과 선로를 등록하거나 표에서 선택하세요."
        length = f"승강장 {track.platform.length_m:.2f} m" if track.platform else "승강장 없음"
        return f"{track.station} · {track.label}\n{track.role} {track.span.length_m:.2f} m\n{length}"

    def draw(self, screen):
        selected = self.selected()
        for track in self.tracks.values():
            if selected and track.station != selected.station:
                continue
            color = "#087c82" if track == selected else "#8053a6"
            self.studio.draw_span(track.span, screen, color, width=7)
            if track.platform:
                self.studio.draw_span(track.platform, screen, "#ffb347", width=3)
