"""SQLite storage for an offline Rail Signal Studio project."""

from hashlib import sha256
import json
from math import dist
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile

from . import station_signals, stations
from .division import DivisionPreview, divide
from .landxml import number, point_at, read_landxml
from .placement import PROFILES, propose
from .routes import find_routes
from .topology import build_layout, connection_positions


APP_ID = 0x52535331
SCHEMA_VERSION = 9
EQUIPMENT_TYPES = ("신호기", "기구함", "발리스", "임피던스본드")
DATABASE = "project.sqlite"
LOCATION_EPSILON = 0.000001
MAX_CONNECTION_GAP_M = 1.0

SCHEMA_V1 = """
CREATE TABLE track_revision (
    id INTEGER PRIMARY KEY,
    source_name TEXT NOT NULL,
    source_path TEXT NOT NULL,
    source_hash TEXT NOT NULL UNIQUE,
    coordinate_system TEXT NOT NULL
);
CREATE TABLE alignment (
    id INTEGER PRIMARY KEY,
    revision_id INTEGER NOT NULL REFERENCES track_revision(id),
    name TEXT NOT NULL,
    start_station_m REAL NOT NULL,
    length_m REAL NOT NULL CHECK (length_m > 0),
    plan_points TEXT NOT NULL,
    UNIQUE (id, revision_id)
);
CREATE TABLE alternative (
    id INTEGER PRIMARY KEY,
    revision_id INTEGER NOT NULL REFERENCES track_revision(id),
    name TEXT NOT NULL,
    UNIQUE (revision_id, name),
    UNIQUE (id, revision_id)
);
CREATE TABLE detection_boundary (
    id INTEGER PRIMARY KEY,
    revision_id INTEGER NOT NULL,
    alternative_id INTEGER NOT NULL,
    alignment_id INTEGER NOT NULL,
    offset_m REAL NOT NULL CHECK (offset_m >= 0),
    FOREIGN KEY (alternative_id, revision_id) REFERENCES alternative(id, revision_id),
    FOREIGN KEY (alignment_id, revision_id) REFERENCES alignment(id, revision_id),
    UNIQUE (alternative_id, alignment_id, offset_m)
);
"""

CONNECTION_SCHEMA = """
CREATE TABLE track_connection (
    id INTEGER PRIMARY KEY,
    revision_id INTEGER NOT NULL REFERENCES track_revision(id),
    host_id INTEGER NOT NULL,
    host_offset_m REAL NOT NULL CHECK (host_offset_m > 0),
    branch_id INTEGER NOT NULL CHECK (branch_id <> host_id),
    branch_end TEXT NOT NULL CHECK (branch_end IN ('start', 'end')),
    common_side INTEGER NOT NULL CHECK (common_side IN (-1, 1)),
    UNIQUE (revision_id, host_id, host_offset_m),
    UNIQUE (revision_id, branch_id, branch_end),
    FOREIGN KEY (host_id, revision_id) REFERENCES alignment(id, revision_id),
    FOREIGN KEY (branch_id, revision_id) REFERENCES alignment(id, revision_id)
)
"""

ROUTE_SCHEMA = """
CREATE TABLE concept_route (
    id INTEGER PRIMARY KEY,
    alternative_id INTEGER NOT NULL REFERENCES alternative(id),
    name TEXT NOT NULL,
    start_boundary_id INTEGER NOT NULL,
    end_boundary_id INTEGER NOT NULL CHECK (end_boundary_id <> start_boundary_id),
    path_json TEXT NOT NULL,
    UNIQUE (alternative_id, name),
    FOREIGN KEY (start_boundary_id, alternative_id) REFERENCES detection_boundary(id, alternative_id),
    FOREIGN KEY (end_boundary_id, alternative_id) REFERENCES detection_boundary(id, alternative_id)
)
"""

SIMULATION_SCHEMA = """
CREATE TABLE simulation_run (
    id INTEGER PRIMARY KEY,
    alternative_id INTEGER NOT NULL REFERENCES alternative(id),
    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    inputs_json TEXT NOT NULL,
    samples_json TEXT NOT NULL
)
"""

TRAFFIC_SCHEMA = """
CREATE TABLE traffic_run (
    id INTEGER PRIMARY KEY,
    alternative_id INTEGER NOT NULL REFERENCES alternative(id),
    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    inputs_json TEXT NOT NULL,
    result_json TEXT NOT NULL
)
"""


class Project:
    def __init__(self, directory: Path, *, create=False):
        self.directory = directory.resolve()
        database = self.directory / DATABASE
        if create:
            with database.open("xb"):
                pass
        self.db = None
        try:
            self.db = sqlite3.connect(database.as_uri() + "?mode=rw", uri=True)
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA foreign_keys = ON")
            if create:
                self.db.executescript(
                    f"BEGIN;\n{SCHEMA_V1}\nPRAGMA application_id = {APP_ID};"
                    "\nPRAGMA user_version = 1;\nCOMMIT;"
                )
            if self.db.execute("PRAGMA application_id").fetchone()[0] != APP_ID:
                raise ValueError("지원하는 철도신호 설계실 프로젝트 DB가 아닙니다.")
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if not 1 <= version <= SCHEMA_VERSION:
                raise ValueError(f"지원하지 않는 프로젝트 DB 버전입니다 ({version}).")
            if version == 1:
                self._migrate_v1()
            if version < 3:
                self._migrate_v2()
            if version < 4:
                self._migrate_v3()
            if version < 5:
                self._migrate_v4()
            if version < 6:
                self._migrate_v5()
            if version < 7:
                self._migrate_v6()
            if version < 8:
                self._migrate_v7()
            if version < 9:
                self._migrate_v8()
        except Exception:
            if self.db is not None:
                self.db.close()
            if create:
                database.unlink()
            raise

    def close(self):
        self.db.close()

    def _migrate_v1(self):
        self.db.execute("PRAGMA foreign_keys = OFF")
        try:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                if self.db.execute("PRAGMA user_version").fetchone()[0] >= 2:
                    return
                self.db.execute(
                    """CREATE TABLE track_revision_v2 (
                        id INTEGER PRIMARY KEY,
                        source_name TEXT NOT NULL,
                        source_path TEXT NOT NULL,
                        source_hash TEXT NOT NULL,
                        coordinate_system TEXT NOT NULL,
                        parent_id INTEGER REFERENCES track_revision(id)
                    )"""
                )
                self.db.execute(
                    """INSERT INTO track_revision_v2 (id, source_name, source_path, source_hash, coordinate_system)
                       SELECT id, source_name, source_path, source_hash, coordinate_system FROM track_revision"""
                )
                self.db.execute("DROP TABLE track_revision")
                self.db.execute("ALTER TABLE track_revision_v2 RENAME TO track_revision")
                self.db.execute("CREATE UNIQUE INDEX imported_source ON track_revision(source_hash) WHERE parent_id IS NULL")
                self.db.execute(CONNECTION_SCHEMA)
                if self.db.execute("PRAGMA foreign_key_check").fetchone():
                    raise ValueError("기존 프로젝트에 유효하지 않은 선로망 참조가 있습니다.")
                self.db.execute("PRAGMA user_version = 2")
        finally:
            self.db.execute("PRAGMA foreign_keys = ON")

    def _migrate_v2(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("PRAGMA user_version").fetchone()[0] >= 3:
                return
            self.db.execute("CREATE UNIQUE INDEX boundary_alternative ON detection_boundary(id, alternative_id)")
            self.db.execute(ROUTE_SCHEMA)
            self.db.execute("PRAGMA user_version = 3")

    def _migrate_v3(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("PRAGMA user_version").fetchone()[0] >= 4:
                return
            self.db.execute(SIMULATION_SCHEMA)
            self.db.execute("PRAGMA user_version = 4")

    def _migrate_v4(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("PRAGMA user_version").fetchone()[0] >= 5:
                return
            self.db.execute(TRAFFIC_SCHEMA)
            self.db.execute("PRAGMA user_version = 5")

    def import_landxml(self, path: Path):
        raw = path.read_bytes()
        digest = sha256(raw).hexdigest()
        existing = self.db.execute(
            "SELECT id FROM track_revision WHERE source_hash = ? AND parent_id IS NULL", (digest,)
        ).fetchone()
        if existing:
            return existing["id"]

        model = read_landxml(raw)
        source_path = Path("sources") / (digest + ".xml")
        target = self.directory / source_path
        target.parent.mkdir(exist_ok=True)
        with NamedTemporaryFile(dir=target.parent, delete=False) as temporary:
            staged = Path(temporary.name)
            try:
                temporary.write(raw)
                temporary.close()
                staged.replace(target)
            finally:
                staged.unlink(missing_ok=True)

        with self.db:
            cursor = self.db.execute(
                """INSERT INTO track_revision(source_name, source_path, source_hash, coordinate_system)
                   VALUES (?, ?, ?, ?) ON CONFLICT(source_hash) WHERE parent_id IS NULL DO NOTHING""",
                (path.name, source_path.as_posix(), digest, json.dumps(model.coordinate_system)),
            )
            if cursor.rowcount == 0:
                return self.db.execute(
                    "SELECT id FROM track_revision WHERE source_hash = ? AND parent_id IS NULL", (digest,)
                ).fetchone()["id"]
            revision_id = cursor.lastrowid
            self.db.executemany(
                """INSERT INTO alignment(revision_id, name, start_station_m, length_m, plan_points)
                   VALUES (?, ?, ?, ?, ?)""",
                [
                    (revision_id, line.name, line.start_station_m, line.points[-1][0], json.dumps(line.points))
                    for line in model.alignments
                ],
            )
            self.db.execute(
                "INSERT INTO alternative(revision_id, name) VALUES (?, ?)", (revision_id, "폐색안 A")
            )
        return revision_id

    def revisions(self):
        return self.db.execute("SELECT id, source_name, parent_id FROM track_revision ORDER BY id").fetchall()

    def profiles(self, alignment_id):
        # Import and revision forks both preserve source order, even for duplicate names.
        row = self.db.execute(
            """SELECT r.source_hash, (SELECT count(*) FROM alignment b
                   WHERE b.revision_id=a.revision_id AND b.id<a.id) AS position
               FROM alignment a JOIN track_revision r ON r.id=a.revision_id WHERE a.id=?""",
            (alignment_id,),
        ).fetchone()
        if not row:
            raise ValueError("선형을 확인하세요.")
        digest = row["source_hash"]
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError("원본 LandXML 식별자가 잘못되었습니다.")
        raw = (self.directory / "sources" / (digest + ".xml")).read_bytes()
        if sha256(raw).hexdigest() != digest:
            raise ValueError("보관된 LandXML이 가져온 원본과 다릅니다.")
        lines = read_landxml(raw).alignments
        if row["position"] >= len(lines):
            raise ValueError("원본에 해당 선형이 없습니다.")
        return lines[row["position"]].profiles

    def alignments(self, revision_id):
        return self.db.execute(
            "SELECT * FROM alignment WHERE revision_id = ? ORDER BY id", (revision_id,)
        ).fetchall()

    def alternatives(self, revision_id):
        return self.db.execute(
            "SELECT id, name, profile FROM alternative WHERE revision_id = ? ORDER BY id", (revision_id,)
        ).fetchall()

    def add_alternative(self, revision_id, name):
        name = name.strip()
        if not name:
            raise ValueError("대안 이름을 입력해 주세요.")
        with self.db:
            return self._add_alternative(revision_id, name)

    def _add_alternative(self, revision_id, name):
        cursor = self.db.execute(
            """INSERT INTO alternative(revision_id, name) VALUES (?, ?)
               ON CONFLICT(revision_id, name) DO NOTHING""",
            (revision_id, name),
        )
        if cursor.rowcount == 0:
            raise ValueError("같은 이름의 대안이 이미 있습니다.")
        return cursor.lastrowid

    def boundaries(self, alternative_id):
        return self.db.execute(
            """SELECT b.id, b.alignment_id, a.name, a.start_station_m, b.offset_m
               FROM detection_boundary b JOIN alignment a ON b.alignment_id = a.id
               WHERE b.alternative_id = ? ORDER BY a.id, b.offset_m""",
            (alternative_id,),
        ).fetchall()

    def connections(self, revision_id):
        return self.db.execute(
            "SELECT * FROM track_connection WHERE revision_id = ? ORDER BY id", (revision_id,)
        ).fetchall()

    def routes(self, alternative_id):
        return self.db.execute(
            "SELECT * FROM concept_route WHERE alternative_id = ? ORDER BY id", (alternative_id,)
        ).fetchall()

    def add_simulation_run(self, alternative_id, inputs, samples):
        with self.db:
            cursor = self.db.execute(
                "INSERT INTO simulation_run(alternative_id, inputs_json, samples_json) VALUES (?, ?, ?)",
                (alternative_id, json.dumps(inputs, allow_nan=False), json.dumps(samples, allow_nan=False)),
            )
            return cursor.lastrowid

    def simulation_runs(self, alternative_id):
        return self.db.execute(
            "SELECT * FROM simulation_run WHERE alternative_id = ? ORDER BY id DESC", (alternative_id,)
        ).fetchall()

    def add_traffic_run(self, alternative_id, inputs, result):
        with self.db:
            cursor = self.db.execute(
                "INSERT INTO traffic_run(alternative_id, inputs_json, result_json) VALUES (?, ?, ?)",
                (alternative_id, json.dumps(inputs, allow_nan=False), json.dumps(result, allow_nan=False)),
            )
            return cursor.lastrowid

    def traffic_runs(self, alternative_id):
        return self.db.execute(
            "SELECT * FROM traffic_run WHERE alternative_id = ? ORDER BY id DESC", (alternative_id,)
        ).fetchall()

    def other_traffic_runs(self, alternative_id):
        return self.db.execute(
            """SELECT r.*, candidate.name AS alternative_name
               FROM traffic_run AS r
               JOIN alternative AS candidate ON candidate.id = r.alternative_id
               JOIN alternative AS baseline ON baseline.revision_id = candidate.revision_id
               WHERE baseline.id = ? AND candidate.id <> baseline.id
               ORDER BY candidate.name, r.id DESC""",
            (alternative_id,),
        ).fetchall()

    def add_route(self, alternative_id, name, start_id, end_id, path_key):
        name = name.strip()
        if not name:
            raise ValueError("진로 이름을 입력해 주세요.")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            alternative = self.db.execute(
                "SELECT revision_id FROM alternative WHERE id = ?", (alternative_id,)
            ).fetchone()
            if alternative is None:
                raise ValueError("신호 대안을 선택해 주세요.")
            revision = alternative["revision_id"]
            layout = build_layout(self.alignments(revision), self.connections(revision), self.boundaries(alternative_id))
            if not any(candidate.key == path_key for candidate in find_routes(layout, start_id, end_id)):
                raise ValueError("선택한 경로를 현재 대안에서 찾을 수 없습니다.")
            return self._insert_route(alternative_id, name, start_id, end_id, path_key)

    def _insert_route(self, alternative_id, name, start_id, end_id, path_key):
        cursor = self.db.execute(
            """INSERT INTO concept_route(alternative_id, name, start_boundary_id, end_boundary_id, path_json)
               VALUES (?, ?, ?, ?, ?) ON CONFLICT(alternative_id, name) DO NOTHING""",
            (alternative_id, name, start_id, end_id, json.dumps(path_key)),
        )
        if cursor.rowcount == 0:
            raise ValueError("같은 이름의 진로가 이미 있습니다.")
        return cursor.lastrowid

    def remove_route(self, alternative_id, route_id):
        with self.db:
            self.db.execute("DELETE FROM concept_route WHERE alternative_id = ? AND id = ?", (alternative_id, route_id))

    def _migrate_v7(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("PRAGMA user_version").fetchone()[0] < 8:
                self.db.execute(stations.SCHEMA)
                self.db.execute("PRAGMA user_version = 8")

    def _migrate_v8(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("PRAGMA user_version").fetchone()[0] < 9:
                self.db.execute("ALTER TABLE equipment ADD COLUMN signal_role TEXT")
                self.db.execute("ALTER TABLE equipment ADD COLUMN direction INTEGER CHECK(direction IN (-1, 1))")
                self.db.execute("PRAGMA user_version = 9")

    def station_signal_candidates(self, alternative_id, track_id, clearance):
        row = self.db.execute("SELECT revision_id FROM alternative WHERE id=?", (alternative_id,)).fetchone()
        if not row:
            raise ValueError("신호 대안을 선택하세요.")
        revision = row["revision_id"]
        track = self.station_tracks(revision).get(track_id)
        if not track:
            raise ValueError("현재 대안의 역내 선로를 선택하세요.")
        lines = {r["id"]: r for r in self.alignments(revision)}
        return station_signals.candidates(alternative_id, track_id, track, lines, self.connections(revision),
                                          self.equipment(alternative_id), clearance)

    def place_station_signals(self, alternative_id, track_id, clearance, selected):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            valid = {c for c in self.station_signal_candidates(alternative_id, track_id, clearance) if not c.problem}
            if not selected or len(set(selected)) != len(selected) or not valid.issuperset(selected):
                raise ValueError("배치할 수 없는 후보입니다. 목록을 다시 확인하세요.")
            ids = []
            for c in selected:
                cursor = self.db.execute(
                    """INSERT INTO equipment(revision_id, alternative_id, alignment_id, offset_m, kind,
                                              label, signal_role, direction)
                       SELECT revision_id, id, ?, ?, '신호기', ?, ?, ? FROM alternative WHERE id=?""",
                    (c.alignment_id, c.offset, c.label, c.role, c.direction, alternative_id))
                ids.append(cursor.lastrowid)
            return ids

    def station_tracks(self, revision_id):
        rows = self.db.execute("SELECT * FROM station_track WHERE revision_id=? ORDER BY station, label",
                               (revision_id,))
        return {row["id"]: stations.from_row(row) for row in rows}

    def station_endpoints(self, revision_id, alignment_id):
        lines = {r["id"]: r for r in self.alignments(revision_id)}
        origin = lines[alignment_id]["start_station_m"]
        offsets = {at for t in self.station_tracks(revision_id).values()
                   if t.span.alignment_id == alignment_id for at in (t.span.start_m, t.span.end_m)}
        switches = [at for c in self.connections(revision_id) for line, at in connection_positions(c, lines)
                    if line == alignment_id]
        available, excluded = [], []
        for at in sorted(offsets):
            blocked = any(abs(at - switch) <= LOCATION_EPSILON for switch in switches)
            (excluded if blocked else available).append(origin + at)
        return available, excluded

    def save_station_track(self, revision_id, alignment_id, station, label, role, start, end,
                           platform_start="", platform_end="", *, track_id=None):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            lines = {r["id"]: r for r in self.alignments(revision_id)}
            if alignment_id not in lines:
                raise ValueError("현재 리비전의 선형을 선택하세요.")
            track = stations.make_track(lines[alignment_id], station, label, role, start, end,
                                        platform_start, platform_end)
            tracks = self.station_tracks(revision_id)
            if track_id is not None and track_id not in tracks:
                raise ValueError("현재 리비전의 역내 선로를 선택하세요.")
            for key, other in tracks.items():
                if key == track_id:
                    continue
                if (other.station, other.label) == (track.station, track.label):
                    raise ValueError("같은 정거장에 이미 있는 선로명입니다.")
                if (other.span.alignment_id == alignment_id and other.span.start_m < track.span.end_m
                        and track.span.start_m < other.span.end_m):
                    raise ValueError(f"{other.station} {other.label} 선로 구간과 겹칩니다.")
            tracks[track_id] = track
            return self._fork_revision(revision_id, self.connections(revision_id), tracks)

    def remove_station_track(self, revision_id, track_id):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            tracks = self.station_tracks(revision_id)
            if tracks.pop(track_id, None) is None:
                raise ValueError("현재 리비전의 역내 선로를 선택하세요.")
            return self._fork_revision(revision_id, self.connections(revision_id), tracks)

    def _fork_revision(self, revision_id, connections, tracks=None):
        cursor = self.db.execute(
            """INSERT INTO track_revision(source_name, source_path, source_hash, coordinate_system, parent_id)
               SELECT source_name, source_path, source_hash, coordinate_system, id
               FROM track_revision WHERE id = ?""",
            (revision_id,),
        )
        new_revision = cursor.lastrowid
        alignment_ids = {}
        for row in self.alignments(revision_id):
            cursor = self.db.execute(
                """INSERT INTO alignment(revision_id, name, start_station_m, length_m, plan_points)
                   VALUES (?, ?, ?, ?, ?)""",
                (new_revision, row["name"], row["start_station_m"], row["length_m"], row["plan_points"]),
            )
            alignment_ids[row["id"]] = cursor.lastrowid
        if tracks is None:
            tracks = self.station_tracks(revision_id)
        self.db.executemany(
            """INSERT INTO station_track(revision_id, station, label, role, alignment_id, start_m, end_m,
                                         platform_start, platform_end) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [track.record(new_revision, alignment_ids) for track in tracks.values()],
        )
        for row in self.alternatives(revision_id):
            new_alternative = self._add_alternative(new_revision, row["name"])
            self.db.execute("UPDATE alternative SET profile=? WHERE id=?", (row["profile"], new_alternative))
            for item in self.equipment(row["id"]):
                self.db.execute(
                    """INSERT INTO equipment(revision_id, alternative_id, alignment_id, offset_m, kind, label,
                                              automatic, signal_role, direction)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (new_revision, new_alternative, alignment_ids[item["alignment_id"]],
                     item["offset_m"], item["kind"], item["label"], item["automatic"],
                     item["signal_role"], item["direction"]),
                )
            boundary_ids = {}
            for boundary in self.boundaries(row["id"]):
                cursor = self.db.execute(
                    """INSERT INTO detection_boundary(revision_id, alternative_id, alignment_id, offset_m)
                       VALUES (?, ?, ?, ?)""",
                    (new_revision, new_alternative, alignment_ids[boundary["alignment_id"]], boundary["offset_m"]),
                )
                boundary_ids[boundary["id"]] = cursor.lastrowid
            for route in self.routes(row["id"]):
                path = [(alignment_ids[line], start, end) for line, start, end in json.loads(route["path_json"])]
                self._insert_route(new_alternative, route["name"], boundary_ids[route["start_boundary_id"]],
                                   boundary_ids[route["end_boundary_id"]], path)
        self.db.executemany(
            """INSERT INTO track_connection(revision_id, host_id, host_offset_m, branch_id, branch_end, common_side)
               VALUES (?, ?, ?, ?, ?, ?)""",
            [(new_revision, alignment_ids[c["host_id"]], c["host_offset_m"], alignment_ids[c["branch_id"]],
              c["branch_end"], c["common_side"]) for c in connections],
        )
        return new_revision

    def add_connection(self, revision_id, host_id, station_m, branch_id, branch_end, common_side):
        if host_id == branch_id or branch_end not in {"start", "end"} or common_side not in {-1, 1}:
            raise ValueError("서로 다른 본선과 분기선, 분기선 접속단, 공통측을 지정해 주세요.")
        station = number(station_m, "분기 측점")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            alignments = {row["id"]: row for row in self.alignments(revision_id)}
            if host_id not in alignments or branch_id not in alignments:
                raise ValueError("같은 선로망 리비전의 선형을 선택해 주세요.")
            host = alignments[host_id]
            offset = station - host["start_station_m"]
            if not LOCATION_EPSILON < offset < host["length_m"] - LOCATION_EPSILON:
                raise ValueError("분기 측점은 본선의 시작과 끝 사이에 있어야 합니다.")
            connection = dict(host_id=host_id, host_offset_m=offset, branch_id=branch_id,
                              branch_end=branch_end, common_side=common_side)
            attachment = connection_positions(connection, alignments)
            gap = dist(*(point_at(json.loads(alignments[line]["plan_points"]), position)
                         for line, position in attachment))
            if gap > MAX_CONNECTION_GAP_M:
                raise ValueError(f"본선 측점과 분기선 끝의 평면 이격이 {gap:.2f} m입니다. 최대 1 m까지 연결할 수 있습니다.")
            existing = self.connections(revision_id)
            used = [position for row in existing for position in connection_positions(row, alignments)]
            if any(line == old_line and abs(at - old_at) <= LOCATION_EPSILON
                   for line, at in attachment for old_line, old_at in used):
                raise ValueError("지정한 위치에 이미 분기기가 있습니다.")
            for line, at in attachment:
                if self.db.execute(
                    """SELECT 1 FROM detection_boundary
                       WHERE alignment_id = ? AND ABS(offset_m - ?) <= ?""",
                    (line, at, LOCATION_EPSILON),
                ).fetchone():
                    raise ValueError("분기기 접속점과 검지 경계가 겹칩니다. 경계 위치를 먼저 조정해 주세요.")
            return self._fork_revision(revision_id, [*existing, connection])

    def remove_connection(self, revision_id, connection_id):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            connections = self.connections(revision_id)
            remaining = [row for row in connections if row["id"] != connection_id]
            if len(remaining) == len(connections):
                raise ValueError("현재 선로망 리비전의 분기기를 선택해 주세요.")
            return self._fork_revision(revision_id, remaining)

    def _migrate_v5(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("PRAGMA user_version").fetchone()[0] >= 6:
                return
            self.db.execute("""CREATE TABLE equipment (
                id INTEGER PRIMARY KEY,
                revision_id INTEGER NOT NULL,
                alternative_id INTEGER NOT NULL,
                alignment_id INTEGER NOT NULL,
                offset_m REAL NOT NULL CHECK (offset_m >= 0),
                kind TEXT NOT NULL,
                label TEXT NOT NULL,
                UNIQUE (alternative_id, label),
                FOREIGN KEY (alternative_id, revision_id) REFERENCES alternative(id, revision_id),
                FOREIGN KEY (alignment_id, revision_id) REFERENCES alignment(id, revision_id)
            )""")
            self.db.execute("PRAGMA user_version = 6")

    def _migrate_v6(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("PRAGMA user_version").fetchone()[0] >= 7:
                return
            self.db.execute("ALTER TABLE alternative ADD COLUMN profile TEXT")
            self.db.execute("ALTER TABLE equipment ADD COLUMN automatic INTEGER NOT NULL DEFAULT 0")
            self.db.execute("PRAGMA user_version = 7")

    def preview_placement(self, alternative_id, profile):
        alt = self.db.execute("SELECT revision_id, profile FROM alternative WHERE id=?", (alternative_id,)).fetchone()
        if not alt or profile not in PROFILES:
            raise ValueError("대안과 신호시스템을 확인해 주세요.")
        revision = alt["revision_id"]
        items = self.equipment(alternative_id)
        planned = propose(profile, self.alignments(revision), self.connections(revision),
                          self.boundaries(alternative_id), items)
        previous = tuple(item["id"] for item in items if item["automatic"])
        return revision, alt["profile"], previous, planned

    def apply_placement(self, alternative_id, profile, preview):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if preview != self.preview_placement(alternative_id, profile):
                raise ValueError("배치 조건이 변경되었습니다. 미리보기를 다시 확인해 주세요.")
            revision, _, _, planned = preview
            self._replace_equipment(revision, alternative_id, profile, planned)

    def _replace_equipment(self, revision, alternative_id, profile, planned):
        self.db.execute("UPDATE alternative SET profile=? WHERE id=?", (profile, alternative_id))
        self.db.execute("DELETE FROM equipment WHERE alternative_id=? AND automatic=1", (alternative_id,))
        self.db.executemany(
            """INSERT INTO equipment(revision_id, alternative_id, alignment_id, offset_m, kind, label, automatic)
               VALUES (?, ?, ?, ?, ?, ?, 1)""",
            [(revision, alternative_id, item.alignment_id, item.offset, item.kind, item.label)
             for item in planned],
        )

    def preview_division(self, alternative_id, alignment_id, target, speed, seconds, stations, profile, braking=None):
        alt = self.db.execute("SELECT * FROM alternative WHERE id=?", (alternative_id,)).fetchone()
        if not alt or (profile and profile not in PROFILES):
            raise ValueError("대안과 프로파일을 확인하세요.")
        revision = alt["revision_id"]
        lines = {r["id"]: r for r in self.alignments(revision)}
        if alignment_id not in lines:
            raise ValueError("현재 대안의 선형을 선택하세요.")
        line = lines[alignment_id]
        connections = self.connections(revision)
        switches = [at for c in connections for key, at in connection_positions(c, lines)
                    if key == alignment_id]
        rows = list(self.boundaries(alternative_id))
        existing = [r["offset_m"] for r in rows if r["alignment_id"] == alignment_id]
        vertical = None
        if braking and braking.profile_index is not None:
            options = self.profiles(alignment_id)
            if not 0 <= braking.profile_index < len(options):
                raise ValueError("선택한 설계 종단을 찾을 수 없습니다.")
            vertical = options[braking.profile_index]
        plan = divide(line, existing, switches, target, speed, seconds, stations, braking, vertical)
        additions = [at for at, source in plan.points if source in ("정거장", "균등분할", "제동분할")]
        for index, at in enumerate(additions, 1):
            rows.append(dict(id=-index, alignment_id=alignment_id, name=line["name"],
                             start_station_m=line["start_station_m"], offset_m=at))
        rows.sort(key=lambda row: (row["alignment_id"], row["offset_m"]))
        items = self.equipment(alternative_id)
        if profile:
            planned = propose(profile, list(lines.values()), connections, rows, items)
        else:
            layout = build_layout(list(lines.values()), connections, rows)
            if layout.issues:
                raise ValueError(layout.issues[0])
            planned = ()
        previous = tuple(item["id"] for item in items if item["automatic"])
        return DivisionPreview(revision, alternative_id, alignment_id, profile, alt["profile"],
                               plan, tuple(additions), previous, planned)

    def apply_division(self, alternative_id, alignment_id, target, speed, seconds, stations, profile, preview):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if preview.plan.short_count:
                raise ValueError("제동거리 부족 구간이 있어 적용할 수 없습니다.")
            if preview != self.preview_division(alternative_id, alignment_id, target, speed, seconds, stations,
                                                profile, preview.plan.braking):
                raise ValueError("분할 조건이 변경되었습니다. 다시 미리보기를 실행하세요.")
            self.db.executemany(
                """INSERT INTO detection_boundary(revision_id, alternative_id, alignment_id, offset_m)
                   VALUES (?, ?, ?, ?)""",
                [(preview.revision, alternative_id, alignment_id, at) for at in preview.additions],
            )
            if profile:
                self._replace_equipment(preview.revision, alternative_id, profile, preview.planned)

    def equipment(self, alternative_id):
        return self.db.execute(
            """SELECT e.*, a.name, a.start_station_m FROM equipment e
               JOIN alignment a ON e.alignment_id = a.id
               WHERE alternative_id = ? ORDER BY alignment_id, offset_m, e.id""",
            (alternative_id,),
        ).fetchall()

    def add_equipment(self, alternative_id, alignment_id, station_m, kind, label):
        label = label.strip()
        if not label or kind not in EQUIPMENT_TYPES:
            raise ValueError("설비 종류와 명칭을 확인해 주세요.")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            alignment, offset = self._locate(alternative_id, alignment_id, station_m)
            if self.db.execute("SELECT 1 FROM equipment WHERE alternative_id=? AND label=?",
                               (alternative_id, label)).fetchone():
                raise ValueError("현재 대안에 같은 명칭의 설비가 있습니다.")
            return self.db.execute(
                """INSERT INTO equipment(revision_id, alternative_id, alignment_id, offset_m, kind, label)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (alignment["revision_id"], alternative_id, alignment_id, offset, kind, label),
            ).lastrowid

    def remove_equipment(self, alternative_id, equipment_id):
        with self.db:
            self.db.execute("DELETE FROM equipment WHERE alternative_id=? AND id=?",
                            (alternative_id, equipment_id))

    def _locate(self, alternative_id, alignment_id, station_m):
        station = number(station_m, "측점")
        alignment = self.db.execute(
            """SELECT a.revision_id, a.start_station_m, a.length_m
               FROM alignment a JOIN alternative s ON a.revision_id = s.revision_id
               WHERE a.id = ? AND s.id = ?""",
            (alignment_id, alternative_id),
        ).fetchone()
        if alignment is None:
            raise ValueError("현재 대안에 속한 선형을 선택해 주세요.")
        start = alignment["start_station_m"]
        end = start + alignment["length_m"]
        if not start - 1e-8 <= station <= end + 1e-8:
            raise ValueError(f"측점 {start:.3f}~{end:.3f} m 범위에서 입력해 주세요.")
        offset = min(alignment["length_m"], max(0.0, station - start))
        return alignment, offset

    def add_boundary(self, alternative_id, alignment_id, station_m):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            alignment, offset = self._locate(alternative_id, alignment_id, station_m)
            lines = {row["id"]: row for row in self.db.execute(
                "SELECT id, length_m FROM alignment WHERE revision_id = ?", (alignment["revision_id"],)
            )}
            if any(line == alignment_id and abs(at - offset) <= LOCATION_EPSILON
                   for connection in self.connections(alignment["revision_id"])
                   for line, at in connection_positions(connection, lines)):
                raise ValueError("분기기 접속점에 검지 경계를 놓을 수 없습니다.")
            if self.db.execute(
                """SELECT 1 FROM detection_boundary
                   WHERE alternative_id = ? AND alignment_id = ? AND ABS(offset_m - ?) <= ?""",
                (alternative_id, alignment_id, offset, LOCATION_EPSILON),
            ).fetchone():
                raise ValueError("해당 대안의 같은 위치에 검지 경계가 이미 있습니다.")
            cursor = self.db.execute(
                """INSERT INTO detection_boundary(revision_id, alternative_id, alignment_id, offset_m)
                   VALUES (?, ?, ?, ?)""",
                (alignment["revision_id"], alternative_id, alignment_id, offset),
            )
            return cursor.lastrowid

    def remove_boundary(self, alternative_id, boundary_id):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute(
                """SELECT 1 FROM concept_route WHERE alternative_id = ?
                   AND (start_boundary_id = ? OR end_boundary_id = ?)""",
                (alternative_id, boundary_id, boundary_id),
            ).fetchone():
                raise ValueError("이 경계를 출발·도착점으로 쓰는 진로를 먼저 삭제해 주세요.")
            self.db.execute(
                "DELETE FROM detection_boundary WHERE id = ? AND alternative_id = ?",
                (boundary_id, alternative_id),
            )
