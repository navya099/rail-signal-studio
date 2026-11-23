"""SQLite storage for an offline Rail Signal Studio project."""

from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile

from .landxml import number, read_landxml


APP_ID = 0x52535331
SCHEMA_VERSION = 1
DATABASE = "project.sqlite"

SCHEMA = """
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
                    f"BEGIN;\n{SCHEMA}\nPRAGMA application_id = {APP_ID};"
                    f"\nPRAGMA user_version = {SCHEMA_VERSION};\nCOMMIT;"
                )
            elif (
                self.db.execute("PRAGMA application_id").fetchone()[0] != APP_ID
                or self.db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION
            ):
                raise ValueError("지원하는 철도신호 설계실 프로젝트 DB가 아닙니다.")
        except Exception:
            if self.db is not None:
                self.db.close()
            if create:
                database.unlink()
            raise

    def close(self):
        self.db.close()

    def import_landxml(self, path: Path):
        raw = path.read_bytes()
        digest = sha256(raw).hexdigest()
        existing = self.db.execute(
            "SELECT id FROM track_revision WHERE source_hash = ?", (digest,)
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
                   VALUES (?, ?, ?, ?) ON CONFLICT(source_hash) DO NOTHING""",
                (path.name, source_path.as_posix(), digest, json.dumps(model.coordinate_system)),
            )
            if cursor.rowcount == 0:
                return self.db.execute(
                    "SELECT id FROM track_revision WHERE source_hash = ?", (digest,)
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
        return self.db.execute("SELECT id, source_name FROM track_revision ORDER BY id").fetchall()

    def alignments(self, revision_id):
        return self.db.execute(
            "SELECT * FROM alignment WHERE revision_id = ? ORDER BY id", (revision_id,)
        ).fetchall()

    def alternatives(self, revision_id):
        return self.db.execute(
            "SELECT id, name FROM alternative WHERE revision_id = ? ORDER BY id", (revision_id,)
        ).fetchall()

    def add_alternative(self, revision_id, name):
        name = name.strip()
        if not name:
            raise ValueError("대안 이름을 입력해 주세요.")
        with self.db:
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

    def add_boundary(self, alternative_id, alignment_id, station_m):
        station = number(station_m, "측점")
        with self.db:
            alignment = self.db.execute(
                """SELECT a.* FROM alignment a JOIN alternative s ON a.revision_id = s.revision_id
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
            cursor = self.db.execute(
                """INSERT INTO detection_boundary(revision_id, alternative_id, alignment_id, offset_m)
                   VALUES (?, ?, ?, ?) ON CONFLICT(alternative_id, alignment_id, offset_m) DO NOTHING""",
                (alignment["revision_id"], alternative_id, alignment_id, offset),
            )
            if cursor.rowcount == 0:
                raise ValueError("해당 대안의 같은 위치에 검지 경계가 이미 있습니다.")
            return cursor.lastrowid

    def remove_boundary(self, alternative_id, boundary_id):
        with self.db:
            self.db.execute(
                "DELETE FROM detection_boundary WHERE id = ? AND alternative_id = ?",
                (boundary_id, alternative_id),
            )
