"""Review and export a snapshot of the active alternative."""

from tkinter import filedialog, messagebox, simpledialog, ttk

from .interlocking import HEADINGS, build_entries, export_csv


class InterlockingDialog(simpledialog.Dialog):
    def __init__(self, studio, alternative):
        self.revision = studio.selected(studio.revision, studio.revisions)["id"]
        self.name = alternative["name"]
        self.entries = build_entries(studio.routes, studio.resolved_routes, studio.boundaries,
                                     studio.devices, studio.connections, studio.conflicts)
        super().__init__(studio.root, f"개념 연동표 · r{self.revision} · {self.name}")

    def body(self, frame):
        linked = sum(not entry.review for entry in self.entries)
        ttk.Label(frame, text=f"신호기 연결 진로 {linked}개   ·   검토 대상 {len(self.entries)-linked}행"
                  "   ·   행을 더블클릭하면 진로 또는 신호 설비로 이동합니다.").pack(anchor="w", pady=6)
        box = ttk.Frame(frame)
        box.pack(fill="both", expand=True)
        self.table = ttk.Treeview(box, columns=HEADINGS, show="headings", selectmode="browse", height=12)
        for key, width in zip(HEADINGS, (145, 58, 95, 140, 80, 140, 105, 145, 105, 185)):
            self.table.heading(key, text=key)
            self.table.column(key, width=width, stretch=False)
        self.table.tag_configure("review", foreground="#a13f14", background="#fff3e6")
        for i, entry in enumerate(self.entries):
            self.table.insert("", "end", iid=str(i), values=entry.values, tags=("review",) if entry.review else ())
        x = ttk.Scrollbar(box, orient="horizontal", command=self.table.xview)
        y = ttk.Scrollbar(box, command=self.table.yview)
        self.table.configure(xscrollcommand=x.set, yscrollcommand=y.set)
        self.table.grid(row=0, column=0, sticky="nsew")
        x.grid(row=1, column=0, sticky="ew")
        y.grid(row=0, column=1, sticky="ns")
        box.columnconfigure(0, weight=1)
        box.rowconfigure(0, weight=1)
        self.table.bind("<Double-1>", lambda event: self.ok() if self.table.identify_row(event.y) else None)
        self.detail = ttk.Label(frame, wraplength=880)
        self.detail.pack(anchor="w", pady=6)
        self.table.bind("<<TreeviewSelect>>", self.describe)
        self.table.selection_set("0")
        ttk.Label(frame, text="본선 통과를 정위, 분기 통과를 반위로 가정합니다. 상충은 경로가 확인된 진로끼리만 산정합니다.").pack(anchor="w")
        ttk.Label(frame, text="검지구간은 쇄정 후보입니다. 실제 궤도회로·연동회로와 안전 조건은 별도 검증이 필요합니다.").pack(anchor="w")
        return self.table

    def describe(self, event):
        selected = self.table.selection()
        if selected:
            entry = self.entries[int(selected[0])]
            self.detail.configure(text="   ·   ".join(f"{k} {v}" for k, v in zip(HEADINGS, entry.values) if v))

    def buttonbox(self):
        bar = ttk.Frame(self)
        bar.pack(pady=8)
        ttk.Button(bar, text="선택 행으로 이동", command=self.ok).pack(side="left")
        ttk.Button(bar, text="CSV 저장", command=self.export).pack(side="left", padx=8)
        ttk.Button(bar, text="닫기", command=self.cancel).pack(side="left")
        self.bind("<Escape>", self.cancel)
        self.geometry(f"{min(1180, self.winfo_screenwidth()-60)}x480")

    def apply(self):
        if self.table.selection():
            self.result = self.entries[int(self.table.selection()[0])]

    def export(self):
        path = filedialog.asksaveasfilename(parent=self, defaultextension=".csv", filetypes=[("CSV", "*.csv")],
                                            initialfile=f"개념연동표-r{self.revision}.csv")
        if path:
            try:
                with open(path, "w", newline="", encoding="utf-8-sig") as stream:
                    export_csv(stream, self.revision, self.name, self.entries)
            except OSError as error:
                messagebox.showerror("CSV 저장 실패", str(error), parent=self)
