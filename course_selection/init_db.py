"""Create a fresh SQLite database from a named course fixture."""

import argparse
import os
import random
import sqlite3
import tempfile
from contextlib import closing
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .db import SCHEMA, connect
from .passwords import DISABLED_PASSWORD, hash_password

FIXTURES = ("registration", "schedule-conflict", "full-course", "duplicate-request", "closed-window", "demo", "analysis")
SHANGHAI = ZoneInfo("Asia/Shanghai")
SEED = 42
ADMIN_ID = 1
STUDENT_ID = 2

_COURSES = (
    ("Database Systems", 1, 540, 630),
    ("Cloud Computing", 1, 600, 690),
    ("Computer Networks", 2, 840, 930),
    ("Operating Systems", 3, 540, 630),
)


def _add_account(connection, account_id, username, name, role="STUDENT", password=None):
    verifier = DISABLED_PASSWORD if password is None else hash_password(password)
    connection.execute(
        """INSERT INTO account (account_id, username, display_name, role, password_hash)
           VALUES (?, ?, ?, ?, ?)""",
        (account_id, username, name, role, verifier),
    )


def _add_selection(connection, application_id, student_id, course_code, status, request_time):
    reviewed = status != "Pending"
    connection.execute(
        """INSERT INTO selection
           (application_id, student_id, course_code, status, requested_at,
            reviewed_by, reviewed_at, dropped_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            application_id, student_id, course_code, status, request_time,
            ADMIN_ID if reviewed else None,
            request_time + 1 if reviewed else None,
            request_time + 2 if status == "Dropped" else None,
        ),
    )


def _seed_course_cases(connection, fixture, start):
    demo = fixture == "demo"
    first = 201 if demo else 101
    capacities = (3, 3, 3, 2) if demo else (2, 3, 3, 1)
    connection.executemany(
        """INSERT INTO offering
           (course_code, title, location, credits, weekday, start_minute, end_minute, capacity)
           VALUES (?, ?, ?, 3, ?, ?, ?, ?)""",
        [
            (f"C{number}", title, f"Teaching Building {number}", day, begins, ends, capacity)
            for number, ((title, day, begins, ends), capacity)
            in enumerate(zip(_COURSES, capacities), first)
        ],
    )
    if fixture != "registration":
        _add_account(connection, STUDENT_ID, "demo_student", "Alex Rivera", password="StudentDemo42")
    _add_account(connection, 3, "seed_database", "Seed Database Student")
    _add_account(connection, 4, "seed_operating", "Seed Operating Student")
    _add_selection(connection, "SEED_DB", 3, f"C{first}", "Confirmed", start)
    _add_selection(connection, "SEED_OS", 4, f"C{first + 3}", "Confirmed", start)

    if demo:
        _add_account(connection, 5, "seed_waiting", "Seed Pending Student")
        _add_account(connection, 6, "seed_last_seat", "Seed Last Seat Student")
        _add_selection(connection, "SEED_STUDENT", STUDENT_ID, "C201", "Confirmed", start + 2)
        _add_selection(connection, "SEED_WAITING", 5, "C204", "Pending", start + 4)
        _add_selection(connection, "SEED_LAST", 6, "C204", "Confirmed", start + 6)
    elif fixture in ("schedule-conflict", "duplicate-request", "closed-window"):
        _add_selection(connection, "SEED_STUDENT", STUDENT_ID, "C101", "Confirmed", start + 2)


def _seed_analysis(connection, start):
    rng = random.Random(SEED)
    codes = [f"P{number:03d}" for number in range(1, 98)]
    connection.executemany(
        """INSERT INTO offering
           (course_code, title, location, credits, weekday, start_minute, end_minute, capacity)
           VALUES (?, ?, 'Analysis Building', 3, ?, ?, ?, 1200)""",
        [
            (code, f"Analysis Course {number + 1}", number // 16 + 1,
             480 + (number % 16) * 45, 525 + (number % 16) * 45)
            for number, code in enumerate(codes)
        ],
    )
    statuses = ("Confirmed",) * 5 + ("Pending",) * 2 + ("Rejected",) * 2 + ("Dropped",)
    for student in range(2, 1202):
        _add_account(connection, student, f"analysis_{student}", f"Analysis Student {student}")
        courses = rng.sample(codes[:8], 4) + rng.sample(codes[8:-1], 6)
        rng.shuffle(courses)
        for slot, (course, status) in enumerate(zip(courses, statuses)):
            _add_selection(connection, f"P{student}-{slot}", student, course, status, start + slot * 3)


def initialize(path: Path, fixture: str, run_date: date) -> Path:
    """Publish a complete new database without replacing an existing path."""
    if fixture not in FIXTURES:
        raise ValueError(f"Unknown fixture: {fixture}")
    path = Path(path).absolute()
    if path.exists():
        raise FileExistsError(f"Database already exists: {path}")

    opens = run_date - timedelta(days=10 if fixture == "closed-window" else 1)
    closes = run_date + timedelta(days=-1 if fixture == "closed-window" else 7)
    start = int(datetime.combine(opens, time.min, SHANGHAI).timestamp())

    # The temporary file and destination share a filesystem. Publishing by link
    # fails on an existing path, including a race with another initializer.
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".course-seed-") as temporary:
        scratch = Path(temporary) / "fixture.sqlite"
        with closing(connect(scratch)) as connection:
            connection.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
            connection.execute(
                "INSERT INTO add_drop_window VALUES (1, ?, ?)",
                (opens.isoformat(), closes.isoformat()),
            )
            admin_password = None if fixture == "analysis" else "RegistrarDemo42"
            _add_account(connection, ADMIN_ID, "demo_registrar", "Sam Chen", "ADMIN", admin_password)
            if fixture == "analysis":
                _seed_analysis(connection, start)
            else:
                _seed_course_cases(connection, fixture, start)
            connection.execute("COMMIT")
        os.link(scratch, path)
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", choices=FIXTURES)
    parser.add_argument("database", type=Path, help="New SQLite file in an existing directory")
    parser.add_argument(
        "--date", type=date.fromisoformat, default=datetime.now(SHANGHAI).date(),
        help="Fixture date in Asia/Shanghai (YYYY-MM-DD)",
    )
    arguments = parser.parse_args()
    try:
        path = initialize(arguments.database, arguments.fixture, arguments.date)
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"{error}\n")
    print(f"Created {arguments.fixture} fixture for {arguments.date} at {path}")


if __name__ == "__main__":
    main()
