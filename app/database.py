"""SQLite persistence for ensemble forecasts and observed closed intervals.

Schema
------
forecasts
    One row per (station_code, hour_utc, ensemble). ``members`` is a JSON
    array of member flow values. A and B are two separate rows at the same
    hour; both share the single observed interval of that hour.

observation_batches
    Each accepted correction ("改报") creates one immutable batch. A batch
    replaces the station's whole effective observation set atomically;
    rejected batches never write anything.

observations
    Observed closed interval [lower, upper] per UTC hour, attached to the
    batch that introduced it. Only rows of the latest ACCEPTED batch are
    "生效实测" and are used by verification.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from typing import Any, Iterator

from .config import DB_PATH, ensure_dirs

SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS forecasts (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    station_code TEXT    NOT NULL,
    hour_utc     TEXT    NOT NULL,
    ensemble     TEXT    NOT NULL CHECK (ensemble IN ('A', 'B')),
    members      TEXT    NOT NULL,
    updated_at   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (station_code, hour_utc, ensemble)
);

CREATE TABLE IF NOT EXISTS observation_batches (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    station_code TEXT    NOT NULL,
    submitted_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    note         TEXT
);

CREATE TABLE IF NOT EXISTS observations (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id     INTEGER NOT NULL REFERENCES observation_batches(id),
    station_code TEXT    NOT NULL,
    hour_utc     TEXT    NOT NULL,
    lower        REAL    NOT NULL,
    upper        REAL    NOT NULL CHECK (lower <= upper),
    UNIQUE (batch_id, station_code, hour_utc)
);

CREATE INDEX IF NOT EXISTS idx_forecasts_station_hour
    ON forecasts (station_code, hour_utc);
CREATE INDEX IF NOT EXISTS idx_obs_station_hour
    ON observations (station_code, hour_utc);
"""


def get_connection() -> sqlite3.Connection:
    ensure_dirs()
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


@contextmanager
def transaction() -> Iterator[sqlite3.Connection]:
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with transaction() as conn:
        conn.executescript(SCHEMA)


# ---------- forecast access ----------

def upsert_forecast(
    conn: sqlite3.Connection,
    station_code: str,
    hour_utc: str,
    ensemble: str,
    members: list[float],
) -> None:
    conn.execute(
        """
        INSERT INTO forecasts (station_code, hour_utc, ensemble, members)
        VALUES (?, ?, ?, ?)
        ON CONFLICT (station_code, hour_utc, ensemble)
        DO UPDATE SET members = excluded.members,
                      updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        """,
        (station_code, hour_utc, ensemble, json.dumps(members)),
    )


def fetch_forecasts(
    conn: sqlite3.Connection, station_code: str, hours: list[str]
) -> dict[str, dict[str, list[float]]]:
    """Return {hour: {'A': [...], 'B': [...]}} for the requested hours."""
    if not hours:
        return {}
    placeholders = ",".join("?" for _ in hours)
    rows = conn.execute(
        f"""
        SELECT hour_utc, ensemble, members
        FROM forecasts
        WHERE station_code = ? AND hour_utc IN ({placeholders})
        """,
        (station_code, *hours),
    ).fetchall()
    out: dict[str, dict[str, list[float]]] = {}
    for row in rows:
        out.setdefault(row["hour_utc"], {})[row["ensemble"]] = json.loads(row["members"])
    return out


def fetch_station_forecast_hours(conn: sqlite3.Connection, station_code: str) -> list[str]:
    rows = conn.execute(
        "SELECT DISTINCT hour_utc FROM forecasts WHERE station_code = ? ORDER BY hour_utc",
        (station_code,),
    ).fetchall()
    return [r["hour_utc"] for r in rows]


# ---------- observation batch access ----------

def latest_batch_id(conn: sqlite3.Connection, station_code: str) -> int | None:
    row = conn.execute(
        "SELECT MAX(id) AS max_id FROM observation_batches WHERE station_code = ?",
        (station_code,),
    ).fetchone()
    return row["max_id"] if row and row["max_id"] is not None else None


def create_batch(
    conn: sqlite3.Connection, station_code: str, note: str | None
) -> int:
    cur = conn.execute(
        "INSERT INTO observation_batches (station_code, note) VALUES (?, ?)",
        (station_code, note),
    )
    return int(cur.lastrowid)


def insert_observation(
    conn: sqlite3.Connection,
    batch_id: int,
    station_code: str,
    hour_utc: str,
    lower: float,
    upper: float,
) -> None:
    conn.execute(
        """
        INSERT INTO observations (batch_id, station_code, hour_utc, lower, upper)
        VALUES (?, ?, ?, ?, ?)
        """,
        (batch_id, station_code, hour_utc, lower, upper),
    )


def fetch_effective_observations(
    conn: sqlite3.Connection, station_code: str
) -> dict[str, tuple[float, float]]:
    """Return {hour: (lower, upper)} from the station's latest batch."""
    batch_id = latest_batch_id(conn, station_code)
    if batch_id is None:
        return {}
    rows = conn.execute(
        """
        SELECT hour_utc, lower, upper FROM observations
        WHERE batch_id = ? AND station_code = ?
        ORDER BY hour_utc
        """,
        (batch_id, station_code),
    ).fetchall()
    return {r["hour_utc"]: (r["lower"], r["upper"]) for r in rows}


def fetch_batch_list(conn: sqlite3.Connection, station_code: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT b.id, b.station_code, b.submitted_at, b.note,
               (SELECT COUNT(*) FROM observations o
                 WHERE o.batch_id = b.id) AS hour_count
        FROM observation_batches b
        WHERE b.station_code = ?
        ORDER BY b.id
        """,
        (station_code,),
    ).fetchall()
    return [dict(r) for r in rows]
