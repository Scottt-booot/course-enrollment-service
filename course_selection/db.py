"""Connections and read queries shared by the initializer and service."""

import json
import sqlite3
from pathlib import Path

SQL_DIR = Path(__file__).with_name("sql")


def connect(path: str | Path, *, uri: bool = False) -> sqlite3.Connection:
    """Open a connection with explicit transaction control and foreign keys."""
    connection = sqlite3.connect(path, isolation_level=None, timeout=2.0, uri=uri)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
            raise RuntimeError("SQLite foreign key enforcement is unavailable")
    except Exception:
        connection.close()
        raise
    return connection


def _sql(name: str) -> str:
    return (SQL_DIR / f"{name}.sql").read_text(encoding="utf-8")


SCHEMA = _sql("schema")
CONFLICTS = _sql("conflicts")
STUDENT_SELECTIONS = _sql("student_selections")
ENROLLMENT_STATS = _sql("enrollment_stats")


def find_conflicts(connection: sqlite3.Connection, student_id: int, course_code: str):
    return connection.execute(
        CONFLICTS, {"student_id": student_id, "course_code": course_code}
    ).fetchall()


def student_selections(connection: sqlite3.Connection, student_id: int, status=None):
    return connection.execute(
        STUDENT_SELECTIONS, {"student_id": student_id, "status": status}
    ).fetchall()


def enrollment_stats(connection: sqlite3.Connection, course_codes=None):
    codes_json = None if course_codes is None else json.dumps(list(course_codes))
    return connection.execute(ENROLLMENT_STATS, {"codes_json": codes_json}).fetchall()
