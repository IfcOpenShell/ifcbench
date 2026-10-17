"""SQLite schema + ingest helpers.

The DB is the single source of truth for results across runs. Comparisons
between (version, kernel, flags) cells are SQL queries.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous  = NORMAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS runs (
    run_id            INTEGER PRIMARY KEY,
    label             TEXT NOT NULL,
    env_label         TEXT NOT NULL,
    ios_version       TEXT,
    kernel            TEXT NOT NULL,
    settings_json     TEXT,
    num_threads       INTEGER,
    host              TEXT,
    started_at_ns     INTEGER,
    finished_at_ns    INTEGER,
    notes             TEXT,
    exclude_json      TEXT
);

CREATE INDEX IF NOT EXISTS runs_label ON runs(label);

CREATE TABLE IF NOT EXISTS models (
    model_id          INTEGER PRIMARY KEY,
    file              TEXT UNIQUE NOT NULL,
    sha256            BLOB,
    size_bytes        INTEGER,
    schema            TEXT
);

CREATE TABLE IF NOT EXISTS model_runs (
    run_id            INTEGER NOT NULL REFERENCES runs(run_id),
    model_id          INTEGER NOT NULL REFERENCES models(model_id),
    init_ok           INTEGER,
    init_time_ns      INTEGER,
    total_time_ns     INTEGER,
    element_count     INTEGER,
    failure_count     INTEGER,
    fatal_stage       TEXT,
    fatal_msg         TEXT,
    exit_kind         TEXT,
    exit_code         INTEGER,
    wall_ns           INTEGER,
    last_express_id   INTEGER,
    PRIMARY KEY (run_id, model_id)
);

CREATE TABLE IF NOT EXISTS elements (
    run_id            INTEGER NOT NULL,
    model_id          INTEGER NOT NULL,
    express_id        INTEGER NOT NULL,
    ifc_type          TEXT,
    guid              TEXT,

    n_verts           INTEGER,
    n_tris            INTEGER,
    n_edges           INTEGER,
    n_meshes          INTEGER,

    is_closed         INTEGER,
    is_edge_manifold  INTEGER,
    n_flipped_edges   INTEGER,
    euler_char        INTEGER,
    genus             INTEGER,

    surface_area      REAL,
    volume            REAL,

    bbox_min_x        REAL, bbox_min_y REAL, bbox_min_z REAL,
    bbox_max_x        REAL, bbox_max_y REAL, bbox_max_z REAL,

    centroid_mean_x   REAL, centroid_mean_y REAL, centroid_mean_z REAL,
    centroid_area_x   REAL, centroid_area_y REAL, centroid_area_z REAL,

    hash_quantised    BLOB,
    time_ns           INTEGER,

    error             TEXT,

    PRIMARY KEY (run_id, model_id, express_id)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS elements_type ON elements(ifc_type, run_id);
CREATE INDEX IF NOT EXISTS elements_lookup ON elements(model_id, express_id);
CREATE INDEX IF NOT EXISTS elements_hash ON elements(hash_quantised);

CREATE TABLE IF NOT EXISTS products (
    run_id            INTEGER NOT NULL,
    model_id          INTEGER NOT NULL,
    express_id        INTEGER NOT NULL,
    ifc_type          TEXT,
    guid              TEXT,
    rep_identifiers   TEXT,
    n_openings        INTEGER,
    quantities_json   TEXT,
    qto_author        TEXT,
    PRIMARY KEY (run_id, model_id, express_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS findings (
    finding_id        INTEGER PRIMARY KEY,
    run_id            INTEGER NOT NULL,
    model_id          INTEGER NOT NULL,
    express_id        INTEGER,
    ifc_type          TEXT,
    detector          TEXT NOT NULL,
    severity          TEXT NOT NULL,
    measured          REAL,
    expected          REAL,
    detail            TEXT
);

CREATE INDEX IF NOT EXISTS findings_run ON findings(run_id, detector);
"""

# Columns added after the first release; connect() adds them to DBs created before.
MIGRATIONS = {
    "model_runs": {
        "exit_kind": "TEXT",
        "exit_code": "INTEGER",
        "wall_ns": "INTEGER",
        "last_express_id": "INTEGER",
    },
    "runs": {
        "exclude_json": "TEXT",
    },
    "elements": {
        "n_flipped_edges": "INTEGER",
    },
}


def connect(path: Path) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30.0)
    conn.executescript(SCHEMA)
    for table, columns in MIGRATIONS.items():
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, decl in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
    conn.commit()
    return conn


def upsert_model(conn, file: str, sha256: bytes | None,
                 size_bytes: int | None, schema: str | None) -> int:
    cur = conn.execute("SELECT model_id FROM models WHERE file = ?", (file,))
    row = cur.fetchone()
    if row:
        conn.execute(
            "UPDATE models SET sha256 = ?, size_bytes = ?, schema = ? WHERE model_id = ?",
            (sha256, size_bytes, schema, row[0]),
        )
        return row[0]
    cur = conn.execute(
        "INSERT INTO models (file, sha256, size_bytes, schema) VALUES (?, ?, ?, ?)",
        (file, sha256, size_bytes, schema),
    )
    return cur.lastrowid


def insert_run(conn, *, label: str, env_label: str, kernel: str,
               settings: dict, num_threads: int, ios_version: str | None,
               host: str | None, started_at_ns: int,
               exclude: list[str] | None = None) -> int:
    settings_json = json.dumps(settings, sort_keys=True)
    cur = conn.execute(
        """INSERT INTO runs
           (label, env_label, ios_version, kernel, settings_json,
            num_threads, host, started_at_ns, exclude_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (label, env_label, ios_version, kernel, settings_json,
         num_threads, host, started_at_ns, json.dumps(sorted(exclude or []))),
    )
    return cur.lastrowid


def finish_run(conn, run_id: int, finished_at_ns: int) -> None:
    conn.execute(
        "UPDATE runs SET finished_at_ns = ? WHERE run_id = ?",
        (finished_at_ns, run_id),
    )


def delete_run(conn, run_id: int) -> bool:
    """Delete one run and all dependent rows. Returns True if it existed."""
    cur = conn.execute("SELECT 1 FROM runs WHERE run_id = ?", (run_id,))
    if cur.fetchone() is None:
        return False

    with conn:
        conn.execute("DELETE FROM elements WHERE run_id = ?", (run_id,))
        conn.execute("DELETE FROM model_runs WHERE run_id = ?", (run_id,))
        conn.execute("DELETE FROM runs WHERE run_id = ?", (run_id,))
    return True


def run_exists(conn, run_id: int) -> bool:
    cur = conn.execute("SELECT 1 FROM runs WHERE run_id = ?", (run_id,))
    return cur.fetchone() is not None


def get_run_info(conn, run_id: int) -> dict | None:
    row = conn.execute(
        """SELECT run_id, label, env_label, ios_version, kernel, settings_json, num_threads
           FROM runs
           WHERE run_id = ?""",
        (run_id,),
    ).fetchone()
    if row is None:
        return None
    return {
        "run_id": row[0],
        "label": row[1],
        "env_label": row[2],
        "ios_version": row[3],
        "kernel": row[4],
        "settings_json": row[5],
        "num_threads": row[6],
    }


def find_matching_runs(conn, *, label: str, env_label: str, kernel: str,
                       settings: dict, num_threads: int) -> list[int]:
    settings_json = json.dumps(settings, sort_keys=True)
    rows = conn.execute(
        """SELECT run_id
           FROM runs
           WHERE label = ?
             AND env_label = ?
             AND kernel = ?
             AND settings_json = ?
             AND num_threads = ?
           ORDER BY run_id DESC""",
        (label, env_label, kernel, settings_json, num_threads),
    ).fetchall()
    return [row[0] for row in rows]


def run_model_ids(conn, run_id: int) -> set[int]:
    rows = conn.execute(
        "SELECT model_id FROM model_runs WHERE run_id = ?",
        (run_id,),
    ).fetchall()
    return {row[0] for row in rows}


def failure_summary(conn, run_id: int, limit: int = 20) -> dict:
    """Return grouped failure data for one run."""
    fatal_rows = conn.execute(
        """SELECT m.file, mr.fatal_stage, mr.fatal_msg
           FROM model_runs mr
           JOIN models m USING (model_id)
           WHERE mr.run_id = ?
             AND mr.fatal_stage IS NOT NULL
           ORDER BY m.file""",
        (run_id,),
    ).fetchall()

    error_counts = conn.execute(
        """SELECT error, COUNT(*)
           FROM elements
           WHERE run_id = ?
             AND error IS NOT NULL
           GROUP BY error
           ORDER BY COUNT(*) DESC, error""",
        (run_id,),
    ).fetchall()

    worst_models = conn.execute(
        """SELECT m.file, COUNT(*) AS failures
           FROM elements e
           JOIN models m USING (model_id)
           WHERE e.run_id = ?
             AND e.error IS NOT NULL
           GROUP BY m.file
           ORDER BY failures DESC, m.file
           LIMIT ?""",
        (run_id, limit),
    ).fetchall()

    sample_elements = conn.execute(
        """SELECT m.file, e.express_id, e.ifc_type, e.guid, e.error
           FROM elements e
           JOIN models m USING (model_id)
           WHERE e.run_id = ?
             AND e.error IS NOT NULL
           ORDER BY m.file, e.ifc_type, e.express_id
           LIMIT ?""",
        (run_id, limit),
    ).fetchall()

    return {
        "fatal_rows": fatal_rows,
        "error_counts": error_counts,
        "worst_models": worst_models,
        "sample_elements": sample_elements,
    }


def compare_runs(conn, baseline_run_id: int, subject_run_id: int,
                 limit: int = 20, model_filter: str | None = None,
                 bbox_tol: float = 1e-4, centroid_tol: float = 2e-4,
                 area_tol: float = 1e-3, volume_tol: float = 1e-4) -> dict:
    """Compare baseline vs subject by (model, express_id)."""
    like = f"%{model_filter}%" if model_filter else None

    missing_in_subject = conn.execute(
        """SELECT mb.file, eb.express_id, eb.ifc_type
           FROM elements eb
           JOIN models mb ON mb.model_id = eb.model_id
           LEFT JOIN elements es
             ON es.run_id = ?
            AND es.model_id = eb.model_id
            AND es.express_id = eb.express_id
           WHERE eb.run_id = ?
             AND (? IS NULL OR mb.file LIKE ?)
             AND es.express_id IS NULL
           ORDER BY mb.file, eb.ifc_type, eb.express_id
           LIMIT ?""",
        (subject_run_id, baseline_run_id, like, like, limit),
    ).fetchall()

    new_in_subject = conn.execute(
        """SELECT ms.file, es.express_id, es.ifc_type
           FROM elements es
           JOIN models ms ON ms.model_id = es.model_id
           LEFT JOIN elements eb
             ON eb.run_id = ?
            AND eb.model_id = es.model_id
            AND eb.express_id = es.express_id
           WHERE es.run_id = ?
             AND (? IS NULL OR ms.file LIKE ?)
             AND eb.express_id IS NULL
           ORDER BY ms.file, es.ifc_type, es.express_id
           LIMIT ?""",
        (baseline_run_id, subject_run_id, like, like, limit),
    ).fetchall()

    no_verts_changed = conn.execute(
        """SELECT m.file, eb.express_id, eb.ifc_type, eb.error, es.error
           FROM elements eb
           JOIN elements es
             ON es.run_id = ?
            AND es.model_id = eb.model_id
            AND es.express_id = eb.express_id
           JOIN models m ON m.model_id = eb.model_id
           WHERE eb.run_id = ?
             AND (? IS NULL OR m.file LIKE ?)
             AND COALESCE(eb.error, '') != COALESCE(es.error, '')
             AND (eb.error = 'no_verts' OR es.error = 'no_verts')
           ORDER BY m.file, eb.ifc_type, eb.express_id
           LIMIT ?""",
        (subject_run_id, baseline_run_id, like, like, limit),
    ).fetchall()

    error_changed = conn.execute(
        """SELECT m.file, eb.express_id, eb.ifc_type, eb.error, es.error
           FROM elements eb
           JOIN elements es
             ON es.run_id = ?
            AND es.model_id = eb.model_id
            AND es.express_id = eb.express_id
           JOIN models m ON m.model_id = eb.model_id
           WHERE eb.run_id = ?
             AND (? IS NULL OR m.file LIKE ?)
             AND COALESCE(eb.error, '') != COALESCE(es.error, '')
             AND COALESCE(eb.error, '') != 'no_verts'
             AND COALESCE(es.error, '') != 'no_verts'
           ORDER BY m.file, eb.ifc_type, eb.express_id
           LIMIT ?""",
        (subject_run_id, baseline_run_id, like, like, limit),
    ).fetchall()

    hash_changed = conn.execute(
        """SELECT m.file, eb.express_id, eb.ifc_type,
                  eb.hash_quantised, es.hash_quantised,
                  eb.n_verts, es.n_verts,
                  eb.n_tris, es.n_tris
           FROM elements eb
           JOIN elements es
             ON es.run_id = ?
            AND es.model_id = eb.model_id
            AND es.express_id = eb.express_id
           JOIN models m ON m.model_id = eb.model_id
           WHERE eb.run_id = ?
             AND (? IS NULL OR m.file LIKE ?)
             AND eb.error IS NULL
             AND es.error IS NULL
             AND COALESCE(eb.hash_quantised, X'') != COALESCE(es.hash_quantised, X'')
           ORDER BY m.file, eb.ifc_type, eb.express_id
           LIMIT ?""",
        (subject_run_id, baseline_run_id, like, like, limit),
    ).fetchall()

    bbox_changed = conn.execute(
        """SELECT m.file, eb.express_id, eb.ifc_type,
                  eb.bbox_min_x, eb.bbox_min_y, eb.bbox_min_z,
                  eb.bbox_max_x, eb.bbox_max_y, eb.bbox_max_z,
                  es.bbox_min_x, es.bbox_min_y, es.bbox_min_z,
                  es.bbox_max_x, es.bbox_max_y, es.bbox_max_z
           FROM elements eb
           JOIN elements es
             ON es.run_id = ?
            AND es.model_id = eb.model_id
            AND es.express_id = eb.express_id
           JOIN models m ON m.model_id = eb.model_id
           WHERE eb.run_id = ?
             AND (? IS NULL OR m.file LIKE ?)
             AND eb.error IS NULL
             AND es.error IS NULL
             AND (
               NOT ((eb.bbox_min_x IS NULL AND es.bbox_min_x IS NULL) OR
                    (eb.bbox_min_x IS NOT NULL AND es.bbox_min_x IS NOT NULL AND ABS(eb.bbox_min_x - es.bbox_min_x) <= ?)) OR
               NOT ((eb.bbox_min_y IS NULL AND es.bbox_min_y IS NULL) OR
                    (eb.bbox_min_y IS NOT NULL AND es.bbox_min_y IS NOT NULL AND ABS(eb.bbox_min_y - es.bbox_min_y) <= ?)) OR
               NOT ((eb.bbox_min_z IS NULL AND es.bbox_min_z IS NULL) OR
                    (eb.bbox_min_z IS NOT NULL AND es.bbox_min_z IS NOT NULL AND ABS(eb.bbox_min_z - es.bbox_min_z) <= ?)) OR
               NOT ((eb.bbox_max_x IS NULL AND es.bbox_max_x IS NULL) OR
                    (eb.bbox_max_x IS NOT NULL AND es.bbox_max_x IS NOT NULL AND ABS(eb.bbox_max_x - es.bbox_max_x) <= ?)) OR
               NOT ((eb.bbox_max_y IS NULL AND es.bbox_max_y IS NULL) OR
                    (eb.bbox_max_y IS NOT NULL AND es.bbox_max_y IS NOT NULL AND ABS(eb.bbox_max_y - es.bbox_max_y) <= ?)) OR
               NOT ((eb.bbox_max_z IS NULL AND es.bbox_max_z IS NULL) OR
                    (eb.bbox_max_z IS NOT NULL AND es.bbox_max_z IS NOT NULL AND ABS(eb.bbox_max_z - es.bbox_max_z) <= ?))
             )
           ORDER BY m.file, eb.ifc_type, eb.express_id
           LIMIT ?""",
        (
            subject_run_id, baseline_run_id, like, like,
            bbox_tol, bbox_tol, bbox_tol, bbox_tol, bbox_tol, bbox_tol,
            limit,
        ),
    ).fetchall()

    centroid_changed = conn.execute(
        """SELECT m.file, eb.express_id, eb.ifc_type,
                  eb.centroid_mean_x, eb.centroid_mean_y, eb.centroid_mean_z,
                  eb.centroid_area_x, eb.centroid_area_y, eb.centroid_area_z,
                  es.centroid_mean_x, es.centroid_mean_y, es.centroid_mean_z,
                  es.centroid_area_x, es.centroid_area_y, es.centroid_area_z
           FROM elements eb
           JOIN elements es
             ON es.run_id = ?
            AND es.model_id = eb.model_id
            AND es.express_id = eb.express_id
           JOIN models m ON m.model_id = eb.model_id
           WHERE eb.run_id = ?
             AND (? IS NULL OR m.file LIKE ?)
             AND eb.error IS NULL
             AND es.error IS NULL
             AND (
               NOT ((eb.centroid_mean_x IS NULL AND es.centroid_mean_x IS NULL) OR
                    (eb.centroid_mean_x IS NOT NULL AND es.centroid_mean_x IS NOT NULL AND ABS(eb.centroid_mean_x - es.centroid_mean_x) <= ?)) OR
               NOT ((eb.centroid_mean_y IS NULL AND es.centroid_mean_y IS NULL) OR
                    (eb.centroid_mean_y IS NOT NULL AND es.centroid_mean_y IS NOT NULL AND ABS(eb.centroid_mean_y - es.centroid_mean_y) <= ?)) OR
               NOT ((eb.centroid_mean_z IS NULL AND es.centroid_mean_z IS NULL) OR
                    (eb.centroid_mean_z IS NOT NULL AND es.centroid_mean_z IS NOT NULL AND ABS(eb.centroid_mean_z - es.centroid_mean_z) <= ?)) OR
               NOT ((eb.centroid_area_x IS NULL AND es.centroid_area_x IS NULL) OR
                    (eb.centroid_area_x IS NOT NULL AND es.centroid_area_x IS NOT NULL AND ABS(eb.centroid_area_x - es.centroid_area_x) <= ?)) OR
               NOT ((eb.centroid_area_y IS NULL AND es.centroid_area_y IS NULL) OR
                    (eb.centroid_area_y IS NOT NULL AND es.centroid_area_y IS NOT NULL AND ABS(eb.centroid_area_y - es.centroid_area_y) <= ?)) OR
               NOT ((eb.centroid_area_z IS NULL AND es.centroid_area_z IS NULL) OR
                    (eb.centroid_area_z IS NOT NULL AND es.centroid_area_z IS NOT NULL AND ABS(eb.centroid_area_z - es.centroid_area_z) <= ?))
             )
           ORDER BY m.file, eb.ifc_type, eb.express_id
           LIMIT ?""",
        (
            subject_run_id, baseline_run_id, like, like,
            centroid_tol, centroid_tol, centroid_tol,
            centroid_tol, centroid_tol, centroid_tol,
            limit,
        ),
    ).fetchall()

    totals_changed = conn.execute(
        """SELECT m.file, eb.express_id, eb.ifc_type,
                  eb.n_verts, eb.n_tris, eb.n_edges, eb.n_meshes,
                  es.n_verts, es.n_tris, es.n_edges, es.n_meshes
           FROM elements eb
           JOIN elements es
             ON es.run_id = ?
            AND es.model_id = eb.model_id
            AND es.express_id = eb.express_id
           JOIN models m ON m.model_id = eb.model_id
           WHERE eb.run_id = ?
             AND (? IS NULL OR m.file LIKE ?)
             AND eb.error IS NULL
             AND es.error IS NULL
             AND (
               eb.n_verts IS NOT es.n_verts OR
               eb.n_tris IS NOT es.n_tris OR
               eb.n_edges IS NOT es.n_edges OR
               eb.n_meshes IS NOT es.n_meshes
             )
           ORDER BY m.file, eb.ifc_type, eb.express_id
           LIMIT ?""",
        (subject_run_id, baseline_run_id, like, like, limit),
    ).fetchall()

    volume_changed = conn.execute(
        """SELECT m.file, eb.express_id, eb.ifc_type, eb.volume, es.volume
           FROM elements eb
           JOIN elements es
             ON es.run_id = ?
            AND es.model_id = eb.model_id
            AND es.express_id = eb.express_id
           JOIN models m ON m.model_id = eb.model_id
           WHERE eb.run_id = ?
             AND (? IS NULL OR m.file LIKE ?)
             AND eb.error IS NULL
             AND es.error IS NULL
             AND NOT (
               (eb.volume IS NULL AND es.volume IS NULL) OR
               (eb.volume IS NOT NULL AND es.volume IS NOT NULL AND ABS(eb.volume - es.volume) <= ?)
             )
           ORDER BY m.file, eb.ifc_type, eb.express_id
           LIMIT ?""",
        (subject_run_id, baseline_run_id, like, like, volume_tol, limit),
    ).fetchall()

    surface_area_changed = conn.execute(
        """SELECT m.file, eb.express_id, eb.ifc_type,
                  eb.surface_area, es.surface_area
           FROM elements eb
           JOIN elements es
             ON es.run_id = ?
            AND es.model_id = eb.model_id
            AND es.express_id = eb.express_id
           JOIN models m ON m.model_id = eb.model_id
           WHERE eb.run_id = ?
             AND (? IS NULL OR m.file LIKE ?)
             AND eb.error IS NULL
             AND es.error IS NULL
             AND NOT (
               (eb.surface_area IS NULL AND es.surface_area IS NULL) OR
               (eb.surface_area IS NOT NULL AND es.surface_area IS NOT NULL AND ABS(eb.surface_area - es.surface_area) <= ?)
             )
           ORDER BY m.file, eb.ifc_type, eb.express_id
           LIMIT ?""",
        (subject_run_id, baseline_run_id, like, like, area_tol, limit),
    ).fetchall()

    features_changed = conn.execute(
        """SELECT m.file, eb.express_id, eb.ifc_type,
                  eb.is_closed, eb.is_edge_manifold, eb.euler_char, eb.genus,
                  es.is_closed, es.is_edge_manifold, es.euler_char, es.genus
           FROM elements eb
           JOIN elements es
             ON es.run_id = ?
            AND es.model_id = eb.model_id
            AND es.express_id = eb.express_id
           JOIN models m ON m.model_id = eb.model_id
           WHERE eb.run_id = ?
             AND (? IS NULL OR m.file LIKE ?)
             AND eb.error IS NULL
             AND es.error IS NULL
             AND (
               eb.is_closed IS NOT es.is_closed OR
               eb.is_edge_manifold IS NOT es.is_edge_manifold OR
               (
                 eb.is_closed = 1 AND
                 es.is_closed = 1 AND
                 eb.is_edge_manifold = 1 AND
                 es.is_edge_manifold = 1 AND
                 (
                   eb.euler_char IS NOT es.euler_char OR
                   eb.genus IS NOT es.genus
                 )
               )
             )
           ORDER BY m.file, eb.ifc_type, eb.express_id
           LIMIT ?""",
        (subject_run_id, baseline_run_id, like, like, limit),
    ).fetchall()

    return {
        "missing_in_subject": missing_in_subject,
        "new_in_subject": new_in_subject,
        "no_verts_changed": no_verts_changed,
        "error_changed": error_changed,
        "hash_changed": hash_changed,
        "bbox_changed": bbox_changed,
        "centroid_changed": centroid_changed,
        "totals_changed": totals_changed,
        "volume_changed": volume_changed,
        "surface_area_changed": surface_area_changed,
        "features_changed": features_changed,
    }


def compare_run_model_summary(conn, baseline_run_id: int, subject_run_id: int,
                              limit: int = 20,
                              bbox_tol: float = 1e-4, centroid_tol: float = 2e-4,
                              area_tol: float = 1e-3, volume_tol: float = 1e-4) -> list[dict]:
    """Summarise compare results per model across all models."""
    counts_by_file: dict[str, dict[str, int]] = {}

    def add_counts(rows, key: str) -> None:
        for file, count in rows:
            bucket = counts_by_file.setdefault(file, {})
            bucket[key] = count

    add_counts(conn.execute(
        """SELECT mb.file, COUNT(*)
           FROM elements eb
           JOIN models mb ON mb.model_id = eb.model_id
           LEFT JOIN elements es
             ON es.run_id = ?
            AND es.model_id = eb.model_id
            AND es.express_id = eb.express_id
           WHERE eb.run_id = ?
             AND es.express_id IS NULL
           GROUP BY mb.file""",
        (subject_run_id, baseline_run_id),
    ).fetchall(), "missing_in_subject")

    add_counts(conn.execute(
        """SELECT ms.file, COUNT(*)
           FROM elements es
           JOIN models ms ON ms.model_id = es.model_id
           LEFT JOIN elements eb
             ON eb.run_id = ?
            AND eb.model_id = es.model_id
            AND eb.express_id = es.express_id
           WHERE es.run_id = ?
             AND eb.express_id IS NULL
           GROUP BY ms.file""",
        (baseline_run_id, subject_run_id),
    ).fetchall(), "new_in_subject")

    add_counts(conn.execute(
        """SELECT m.file, COUNT(*)
           FROM elements eb
           JOIN elements es
             ON es.run_id = ?
            AND es.model_id = eb.model_id
            AND es.express_id = eb.express_id
           JOIN models m ON m.model_id = eb.model_id
           WHERE eb.run_id = ?
             AND COALESCE(eb.error, '') != COALESCE(es.error, '')
             AND (eb.error = 'no_verts' OR es.error = 'no_verts')
           GROUP BY m.file""",
        (subject_run_id, baseline_run_id),
    ).fetchall(), "no_verts_changed")

    add_counts(conn.execute(
        """SELECT m.file, COUNT(*)
           FROM elements eb
           JOIN elements es
             ON es.run_id = ?
            AND es.model_id = eb.model_id
            AND es.express_id = eb.express_id
           JOIN models m ON m.model_id = eb.model_id
           WHERE eb.run_id = ?
             AND COALESCE(eb.error, '') != COALESCE(es.error, '')
             AND COALESCE(eb.error, '') != 'no_verts'
             AND COALESCE(es.error, '') != 'no_verts'
           GROUP BY m.file""",
        (subject_run_id, baseline_run_id),
    ).fetchall(), "error_changed")

    add_counts(conn.execute(
        """SELECT m.file, COUNT(*)
           FROM elements eb
           JOIN elements es
             ON es.run_id = ?
            AND es.model_id = eb.model_id
            AND es.express_id = eb.express_id
           JOIN models m ON m.model_id = eb.model_id
           WHERE eb.run_id = ?
             AND eb.error IS NULL
             AND es.error IS NULL
             AND COALESCE(eb.hash_quantised, X'') != COALESCE(es.hash_quantised, X'')
           GROUP BY m.file""",
        (subject_run_id, baseline_run_id),
    ).fetchall(), "hash_changed")

    add_counts(conn.execute(
        """SELECT m.file, COUNT(*)
           FROM elements eb
           JOIN elements es
             ON es.run_id = ?
            AND es.model_id = eb.model_id
            AND es.express_id = eb.express_id
           JOIN models m ON m.model_id = eb.model_id
           WHERE eb.run_id = ?
             AND eb.error IS NULL
             AND es.error IS NULL
             AND (
               NOT ((eb.bbox_min_x IS NULL AND es.bbox_min_x IS NULL) OR
                    (eb.bbox_min_x IS NOT NULL AND es.bbox_min_x IS NOT NULL AND ABS(eb.bbox_min_x - es.bbox_min_x) <= ?)) OR
               NOT ((eb.bbox_min_y IS NULL AND es.bbox_min_y IS NULL) OR
                    (eb.bbox_min_y IS NOT NULL AND es.bbox_min_y IS NOT NULL AND ABS(eb.bbox_min_y - es.bbox_min_y) <= ?)) OR
               NOT ((eb.bbox_min_z IS NULL AND es.bbox_min_z IS NULL) OR
                    (eb.bbox_min_z IS NOT NULL AND es.bbox_min_z IS NOT NULL AND ABS(eb.bbox_min_z - es.bbox_min_z) <= ?)) OR
               NOT ((eb.bbox_max_x IS NULL AND es.bbox_max_x IS NULL) OR
                    (eb.bbox_max_x IS NOT NULL AND es.bbox_max_x IS NOT NULL AND ABS(eb.bbox_max_x - es.bbox_max_x) <= ?)) OR
               NOT ((eb.bbox_max_y IS NULL AND es.bbox_max_y IS NULL) OR
                    (eb.bbox_max_y IS NOT NULL AND es.bbox_max_y IS NOT NULL AND ABS(eb.bbox_max_y - es.bbox_max_y) <= ?)) OR
               NOT ((eb.bbox_max_z IS NULL AND es.bbox_max_z IS NULL) OR
                    (eb.bbox_max_z IS NOT NULL AND es.bbox_max_z IS NOT NULL AND ABS(eb.bbox_max_z - es.bbox_max_z) <= ?))
             )
           GROUP BY m.file""",
        (
            subject_run_id, baseline_run_id,
            bbox_tol, bbox_tol, bbox_tol, bbox_tol, bbox_tol, bbox_tol,
        ),
    ).fetchall(), "bbox_changed")

    add_counts(conn.execute(
        """SELECT m.file, COUNT(*)
           FROM elements eb
           JOIN elements es
             ON es.run_id = ?
            AND es.model_id = eb.model_id
            AND es.express_id = eb.express_id
           JOIN models m ON m.model_id = eb.model_id
           WHERE eb.run_id = ?
             AND eb.error IS NULL
             AND es.error IS NULL
             AND (
               NOT ((eb.centroid_mean_x IS NULL AND es.centroid_mean_x IS NULL) OR
                    (eb.centroid_mean_x IS NOT NULL AND es.centroid_mean_x IS NOT NULL AND ABS(eb.centroid_mean_x - es.centroid_mean_x) <= ?)) OR
               NOT ((eb.centroid_mean_y IS NULL AND es.centroid_mean_y IS NULL) OR
                    (eb.centroid_mean_y IS NOT NULL AND es.centroid_mean_y IS NOT NULL AND ABS(eb.centroid_mean_y - es.centroid_mean_y) <= ?)) OR
               NOT ((eb.centroid_mean_z IS NULL AND es.centroid_mean_z IS NULL) OR
                    (eb.centroid_mean_z IS NOT NULL AND es.centroid_mean_z IS NOT NULL AND ABS(eb.centroid_mean_z - es.centroid_mean_z) <= ?)) OR
               NOT ((eb.centroid_area_x IS NULL AND es.centroid_area_x IS NULL) OR
                    (eb.centroid_area_x IS NOT NULL AND es.centroid_area_x IS NOT NULL AND ABS(eb.centroid_area_x - es.centroid_area_x) <= ?)) OR
               NOT ((eb.centroid_area_y IS NULL AND es.centroid_area_y IS NULL) OR
                    (eb.centroid_area_y IS NOT NULL AND es.centroid_area_y IS NOT NULL AND ABS(eb.centroid_area_y - es.centroid_area_y) <= ?)) OR
               NOT ((eb.centroid_area_z IS NULL AND es.centroid_area_z IS NULL) OR
                    (eb.centroid_area_z IS NOT NULL AND es.centroid_area_z IS NOT NULL AND ABS(eb.centroid_area_z - es.centroid_area_z) <= ?))
             )
           GROUP BY m.file""",
        (
            subject_run_id, baseline_run_id,
            centroid_tol, centroid_tol, centroid_tol,
            centroid_tol, centroid_tol, centroid_tol,
        ),
    ).fetchall(), "centroid_changed")

    add_counts(conn.execute(
        """SELECT m.file, COUNT(*)
           FROM elements eb
           JOIN elements es
             ON es.run_id = ?
            AND es.model_id = eb.model_id
            AND es.express_id = eb.express_id
           JOIN models m ON m.model_id = eb.model_id
           WHERE eb.run_id = ?
             AND eb.error IS NULL
             AND es.error IS NULL
             AND (
               eb.n_verts IS NOT es.n_verts OR
               eb.n_tris IS NOT es.n_tris OR
               eb.n_edges IS NOT es.n_edges OR
               eb.n_meshes IS NOT es.n_meshes
             )
           GROUP BY m.file""",
        (subject_run_id, baseline_run_id),
    ).fetchall(), "totals_changed")

    add_counts(conn.execute(
        """SELECT m.file, COUNT(*)
           FROM elements eb
           JOIN elements es
             ON es.run_id = ?
            AND es.model_id = eb.model_id
            AND es.express_id = eb.express_id
           JOIN models m ON m.model_id = eb.model_id
           WHERE eb.run_id = ?
             AND eb.error IS NULL
             AND es.error IS NULL
             AND NOT (
               (eb.volume IS NULL AND es.volume IS NULL) OR
               (eb.volume IS NOT NULL AND es.volume IS NOT NULL AND ABS(eb.volume - es.volume) <= ?)
             )
           GROUP BY m.file""",
        (subject_run_id, baseline_run_id, volume_tol),
    ).fetchall(), "volume_changed")

    add_counts(conn.execute(
        """SELECT m.file, COUNT(*)
           FROM elements eb
           JOIN elements es
             ON es.run_id = ?
            AND es.model_id = eb.model_id
            AND es.express_id = eb.express_id
           JOIN models m ON m.model_id = eb.model_id
           WHERE eb.run_id = ?
             AND eb.error IS NULL
             AND es.error IS NULL
             AND NOT (
               (eb.surface_area IS NULL AND es.surface_area IS NULL) OR
               (eb.surface_area IS NOT NULL AND es.surface_area IS NOT NULL AND ABS(eb.surface_area - es.surface_area) <= ?)
             )
           GROUP BY m.file""",
        (subject_run_id, baseline_run_id, area_tol),
    ).fetchall(), "surface_area_changed")

    add_counts(conn.execute(
        """SELECT m.file, COUNT(*)
           FROM elements eb
           JOIN elements es
             ON es.run_id = ?
            AND es.model_id = eb.model_id
            AND es.express_id = eb.express_id
           JOIN models m ON m.model_id = eb.model_id
           WHERE eb.run_id = ?
             AND eb.error IS NULL
             AND es.error IS NULL
             AND (
               eb.is_closed IS NOT es.is_closed OR
               eb.is_edge_manifold IS NOT es.is_edge_manifold OR
               (
                 eb.is_closed = 1 AND
                 es.is_closed = 1 AND
                 eb.is_edge_manifold = 1 AND
                 es.is_edge_manifold = 1 AND
                 (
                   eb.euler_char IS NOT es.euler_char OR
                   eb.genus IS NOT es.genus
                 )
               )
             )
           GROUP BY m.file""",
        (subject_run_id, baseline_run_id),
    ).fetchall(), "features_changed")

    summary_rows = []
    for file, counts in counts_by_file.items():
        row = {"file": file}
        total = 0
        for key in (
            "missing_in_subject", "new_in_subject", "no_verts_changed",
            "error_changed", "hash_changed", "bbox_changed",
            "centroid_changed", "totals_changed", "volume_changed",
            "surface_area_changed", "features_changed",
        ):
            value = counts.get(key, 0)
            row[key] = value
            total += value
        row["total_changes"] = total
        summary_rows.append(row)

    summary_rows.sort(key=lambda row: (-row["total_changes"], row["file"]))
    return summary_rows[:limit]


_ELEMENT_COLS = (
    "run_id", "model_id", "express_id", "ifc_type", "guid",
    "n_verts", "n_tris", "n_edges", "n_meshes",
    "is_closed", "is_edge_manifold", "n_flipped_edges", "euler_char", "genus",
    "surface_area", "volume",
    "bbox_min_x", "bbox_min_y", "bbox_min_z",
    "bbox_max_x", "bbox_max_y", "bbox_max_z",
    "centroid_mean_x", "centroid_mean_y", "centroid_mean_z",
    "centroid_area_x", "centroid_area_y", "centroid_area_z",
    "hash_quantised", "time_ns",
    "error",
)
_ELEMENT_INSERT = (
    f"INSERT OR REPLACE INTO elements ({', '.join(_ELEMENT_COLS)}) "
    f"VALUES ({', '.join('?' * len(_ELEMENT_COLS))})"
)


def _bytes_or_none(s):
    return bytes.fromhex(s) if s else None


def _xyz(t):
    return (t[0], t[1], t[2]) if t else (None, None, None)


def ingest_jsonl(conn, run_id: int, model_id: int, jsonl_path: Path,
                 exit_info: dict | None = None) -> dict:
    """Parse the probe's JSONL output and insert into SQLite in one txn.

    `exit_info` (from the runner) carries exit_kind/exit_code/wall_ns for
    probes that crashed or timed out and therefore wrote no summary.
    Returns the summary record (dict) or {} if absent.
    """
    summary = {}
    fatal = None
    rows = []
    product_rows = []
    last_express_id = None
    init_ok = None
    init_time_ns = None
    total_time_ns = None

    with open(jsonl_path) as f:
        for line in f:
            if not line.strip():
                continue
            rec = json.loads(line)
            kind = rec.get("kind")
            if kind == "header":
                continue
            if kind == "fatal":
                fatal = rec
                continue
            if kind == "warn":
                continue
            if kind == "product":
                product_rows.append((
                    run_id, model_id, rec["express_id"], rec.get("ifc_type"), rec.get("guid"),
                    json.dumps(rec.get("rep_identifiers") or []),
                    rec.get("n_openings"),
                    json.dumps(rec.get("quantities") or {}, sort_keys=True),
                    rec.get("qto_author"),
                ))
                continue
            if kind == "summary":
                summary = rec
                init_ok = rec.get("init_ok")
                init_time_ns = rec.get("init_time_ns")
                total_time_ns = rec.get("total_time_ns")
                continue
            if kind != "element":
                continue
            if rec.get("express_id"):
                last_express_id = rec["express_id"]

            bb_min = _xyz(rec.get("bbox_min"))
            bb_max = _xyz(rec.get("bbox_max"))
            cm = _xyz(rec.get("centroid_mean"))
            ca = _xyz(rec.get("centroid_area"))

            rows.append((
                run_id, model_id,
                rec.get("express_id") or 0,
                rec.get("ifc_type"), rec.get("guid"),
                rec.get("n_verts"), rec.get("n_tris"),
                rec.get("n_edges"), rec.get("n_meshes"),
                int(rec["is_closed"]) if rec.get("is_closed") is not None else None,
                int(rec["is_edge_manifold"]) if rec.get("is_edge_manifold") is not None else None,
                rec.get("n_flipped_edges"),
                rec.get("euler_char"), rec.get("genus"),
                rec.get("surface_area"), rec.get("volume"),
                bb_min[0], bb_min[1], bb_min[2],
                bb_max[0], bb_max[1], bb_max[2],
                cm[0], cm[1], cm[2],
                ca[0], ca[1], ca[2],
                _bytes_or_none(rec.get("hash_quantised")),
                rec.get("time_ns"),
                rec.get("error"),
            ))

    exit_info = exit_info or {}
    exit_kind = exit_info.get("exit_kind")
    if exit_kind is None:
        exit_kind = "fatal" if fatal else ("ok" if summary else "incomplete")

    with conn:
        if rows:
            conn.executemany(_ELEMENT_INSERT, rows)
        if product_rows:
            conn.executemany(
                """INSERT OR REPLACE INTO products
                   (run_id, model_id, express_id, ifc_type, guid, rep_identifiers,
                    n_openings, quantities_json, qto_author)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                product_rows,
            )
        conn.execute(
            """INSERT OR REPLACE INTO model_runs
               (run_id, model_id, init_ok, init_time_ns, total_time_ns,
                element_count, failure_count, fatal_stage, fatal_msg,
                exit_kind, exit_code, wall_ns, last_express_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                run_id, model_id,
                int(init_ok) if init_ok is not None else None,
                init_time_ns, total_time_ns,
                summary.get("element_count"),
                summary.get("failure_count"),
                fatal.get("stage") if fatal else None,
                fatal.get("error") if fatal else None,
                exit_kind, exit_info.get("exit_code"), exit_info.get("wall_ns"),
                last_express_id,
            ),
        )
    return summary


# ---------------------------------------------------------------- findings

def replace_findings(conn, run_id: int, rows: list[tuple]) -> None:
    """Delete the run's findings and insert `rows` of
    (model_id, express_id, ifc_type, detector, severity, measured, expected, detail)."""
    with conn:
        conn.execute("DELETE FROM findings WHERE run_id = ?", (run_id,))
        conn.executemany(
            """INSERT INTO findings
               (run_id, model_id, express_id, ifc_type, detector, severity, measured, expected, detail)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [(run_id, *row) for row in rows],
        )


def findings_for_run(conn, run_id: int, detector: str | None = None) -> list[dict]:
    sql = """SELECT f.finding_id, m.file, f.express_id, f.ifc_type, f.detector, f.severity,
                    f.measured, f.expected, f.detail
             FROM findings f JOIN models m ON m.model_id = f.model_id
             WHERE f.run_id = ?"""
    params: list = [run_id]
    if detector:
        sql += " AND f.detector = ?"
        params.append(detector)
    sql += " ORDER BY m.file, f.detector, f.express_id"
    cols = ["finding_id", "file", "express_id", "ifc_type", "detector", "severity",
            "measured", "expected", "detail"]
    return [dict(zip(cols, row)) for row in conn.execute(sql, params)]
