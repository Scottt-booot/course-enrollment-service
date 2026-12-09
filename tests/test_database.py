"""Acceptance checks for the actual schema, seeds, and three read queries."""

import sqlite3
import tempfile
import unittest
from contextlib import closing, contextmanager
from datetime import date
from pathlib import Path

from course_selection.db import connect, enrollment_stats, find_conflicts, student_selections
from course_selection.init_db import initialize
from course_selection.passwords import verify_password

RUN_DATE = date(2026, 12, 7)


@contextmanager
def seeded(fixture):
    with tempfile.TemporaryDirectory() as directory:
        path = initialize(Path(directory) / "fixture.sqlite", fixture, RUN_DATE)
        with closing(connect(path)) as connection:
            yield connection


class DatabaseAcceptance(unittest.TestCase):
    def test_fixtures_and_windows(self):
        cases = [
            ("registration", False, [1, 0, 0, 1], "2026-12-06", "2026-12-14"),
            ("schedule-conflict", True, [2, 0, 0, 1], "2026-12-06", "2026-12-14"),
            ("full-course", True, [1, 0, 0, 1], "2026-12-06", "2026-12-14"),
            ("duplicate-request", True, [2, 0, 0, 1], "2026-12-06", "2026-12-14"),
            ("closed-window", True, [2, 0, 0, 1], "2026-11-27", "2026-12-06"),
            ("demo", True, [2, 0, 0, 2], "2026-12-06", "2026-12-14"),
        ]
        for name, has_student, expected, opens, closes in cases:
            with self.subTest(name=name), seeded(name) as db:
                accounts = {
                    row["username"]: row for row in db.execute("SELECT * FROM account")
                }
                self.assertEqual("demo_student" in accounts, has_student)
                self.assertEqual(accounts["demo_registrar"]["role"], "ADMIN")
                self.assertTrue(verify_password("RegistrarDemo42", accounts["demo_registrar"]["password_hash"]))
                if has_student:
                    self.assertEqual(accounts["demo_student"]["role"], "STUDENT")
                    self.assertTrue(verify_password("StudentDemo42", accounts["demo_student"]["password_hash"]))
                self.assertFalse(verify_password("", accounts["seed_operating"]["password_hash"]))
                window = db.execute("SELECT opens_on, closes_on FROM add_drop_window").fetchone()
                self.assertEqual(tuple(window), (opens, closes))
                self.assertEqual([r["confirmed"] for r in enrollment_stats(db)], expected)
                self.assertEqual(
                    [r["pending"] for r in enrollment_stats(db)],
                    [0, 0, 0, int(name == "demo")],
                )
                self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_demo_seed_order_and_stats(self):
        with seeded("demo") as db:
            c204 = db.execute(
                """SELECT application_id, status FROM selection WHERE course_code = 'C204'
                   ORDER BY rowid"""
            ).fetchall()
            self.assertEqual(
                [tuple(row) for row in c204],
                [("SEED_OS", "Confirmed"), ("SEED_WAITING", "Pending"), ("SEED_LAST", "Confirmed")],
            )
            db.execute("INSERT INTO selection (application_id, student_id, course_code, requested_at) VALUES ('A1', 2, 'C203', 0)")
            c203 = enrollment_stats(db, ["C203"])[0]
            self.assertEqual((c203["confirmed"], c203["pending"], c203["remaining"]), (0, 1, 3))
            db.execute("UPDATE selection SET status='Confirmed', reviewed_by=1, reviewed_at=1 WHERE application_id='A1'")
            result = enrollment_stats(db)
            self.assertEqual([r["confirmed"] for r in result], [2, 0, 1, 2])
            self.assertEqual([r["pending"] for r in result], [0, 0, 0, 1])
            self.assertEqual([r["remaining"] for r in result], [1, 3, 2, 0])
            self.assertEqual([r["full"] for r in result], [0, 0, 0, 1])
            self.assertEqual(enrollment_stats(db, []), [])
            self.assertEqual(enrollment_stats(db, ["UNKNOWN"]), [])

    def test_conflicts_and_boundaries(self):
        with seeded("demo") as db:
            self.assertEqual([r["course_code"] for r in find_conflicts(db, 2, "C202")], ["C201"])
            self.assertEqual(find_conflicts(db, 2, "C201"), [])
            self.assertEqual(find_conflicts(db, 2, "C203"), [])
            self.assertEqual(find_conflicts(db, 2, "UNKNOWN"), [])
            db.executemany(
                "INSERT INTO offering VALUES (?, ?, 'Test building', 1, 1, ?, ?, 3)",
                [("ADJ", "Adjacent", 630, 660), ("INNER", "Contained", 550, 560)],
            )
            self.assertEqual(find_conflicts(db, 2, "ADJ"), [])
            self.assertEqual([r["course_code"] for r in find_conflicts(db, 2, "INNER")], ["C201"])
            db.execute(
                """INSERT INTO selection VALUES ('EXTRA', 2, 'ADJ', 'Confirmed', 0, 1, 1, NULL)"""
            )
            self.assertEqual([r["course_code"] for r in find_conflicts(db, 2, "C202")], ["C201", "ADJ"])

    def test_final_counts_and_reapplication(self):
        with seeded("registration") as db:
            db.execute(
                """INSERT INTO account VALUES
                   (2, 'demo_student', 'disabled', 'Alex Rivera', NULL, 'STUDENT')"""
            )
            submit = """INSERT INTO selection
                        (application_id, student_id, course_code, requested_at)
                        VALUES (?, 2, ?, ?)"""
            review = """UPDATE selection SET status = ?, reviewed_by = 1, reviewed_at = ?
                        WHERE application_id = ? AND status = 'Pending'"""

            db.execute(submit, ("A1", "C101", 0))
            db.execute(review, ("Confirmed", 1, "A1"))
            self.assertEqual(enrollment_stats(db, ["C101"])[0]["confirmed"], 2)
            db.execute(submit, ("A2", "C103", 2))
            db.execute(review, ("Rejected", 3, "A2"))
            db.execute("UPDATE selection SET status='Dropped', dropped_at=4 WHERE application_id='A1'")
            db.execute(submit, ("A3", "C103", 5))
            db.execute(review, ("Confirmed", 6, "A3"))

            self.assertEqual([r["status"] for r in student_selections(db, 2)], ["Dropped", "Rejected", "Confirmed"])
            result = enrollment_stats(db)
            self.assertEqual([r["confirmed"] for r in result], [1, 0, 1, 1])
            self.assertEqual([r["pending"] for r in result], [0, 0, 0, 0])

    def test_student_history_and_status_filter(self):
        with seeded("demo") as db:
            db.execute("INSERT INTO selection VALUES ('old', 2, 'C203', 'Rejected', 0, 1, 1, NULL)")
            db.execute(
                "INSERT INTO selection (application_id, student_id, course_code, requested_at)"
                " VALUES ('new', 2, 'C203', 2)"
            )
            self.assertEqual(len(student_selections(db, 2)), 3)
            self.assertEqual([r["application_id"] for r in student_selections(db, 2, "Pending")], ["new"])
            self.assertEqual([r["application_id"] for r in student_selections(db, 2, "Rejected")], ["old"])
            self.assertEqual(student_selections(db, 2, "Dropped"), [])
            self.assertEqual(student_selections(db, 99), [])
            db.execute(
                """UPDATE selection SET status = 'Dropped', dropped_at = reviewed_at + 1
                   WHERE application_id = 'SEED_STUDENT'"""
            )
            self.assertEqual([r["course_code"] for r in student_selections(db, 2, "Dropped")], ["C201"])
            self.assertEqual(student_selections(db, 2, "Confirmed"), [])

    def test_rejected_database_writes_leave_counts_unchanged(self):
        with seeded("demo") as db:
            statements = [
                ("duplicate username", "INSERT INTO account VALUES (88,'demo_registrar','disabled','Duplicate',NULL,'ADMIN')"),
                ("null title", "INSERT INTO offering VALUES ('BAD',NULL,'Room',1,1,500,600,1)"),
                ("invalid weekday", "UPDATE offering SET weekday=0 WHERE course_code='C201'"),
                ("zero duration", "UPDATE offering SET end_minute=start_minute WHERE course_code='C201'"),
                ("zero capacity", "UPDATE offering SET capacity=0 WHERE course_code='C201'"),
                ("duplicate active pair", "INSERT INTO selection VALUES ('bad',2,'C201','Pending',0,NULL,NULL,NULL)"),
                ("invalid foreign key", "INSERT INTO selection VALUES ('bad',2,'UNKNOWN','Pending',0,NULL,NULL,NULL)"),
                ("referenced offering", "DELETE FROM offering WHERE course_code='C204'"),
                ("missing reviewer", "UPDATE selection SET status='Confirmed' WHERE application_id='SEED_WAITING'"),
                ("review before request", "UPDATE selection SET status='Confirmed', reviewed_by=1, reviewed_at=requested_at-1 WHERE application_id='SEED_WAITING'"),
                ("impossible date", "UPDATE add_drop_window SET opens_on='2026-02-30'"),
                ("second calendar", "INSERT INTO add_drop_window VALUES (2,'2026-12-06','2026-12-14')"),
            ]
            for reason, statement in statements:
                with self.subTest(reason=reason), self.assertRaises(sqlite3.IntegrityError):
                    db.execute(statement)
            self.assertEqual([r["confirmed"] for r in enrollment_stats(db)], [2, 0, 0, 2])
            self.assertEqual(db.execute("SELECT status FROM selection WHERE application_id='SEED_WAITING'").fetchone()[0], "Pending")

    def test_analysis_distribution_and_logical_reproducibility(self):
        with seeded("analysis") as first, seeded("analysis") as second:
            self.assertEqual(first.execute("SELECT COUNT(*) FROM account").fetchone()[0], 1201)
            self.assertEqual(first.execute("SELECT COUNT(*) FROM offering").fetchone()[0], 97)
            statuses = {
                row["status"]: row["n"] for row in first.execute(
                    "SELECT status, COUNT(*) AS n FROM selection GROUP BY status"
                )
            }
            self.assertEqual(statuses, {"Confirmed": 6000, "Pending": 2400, "Rejected": 2400, "Dropped": 1200})
            choices = "SELECT * FROM selection ORDER BY application_id"
            self.assertEqual(first.execute(choices).fetchall(), second.execute(choices).fetchall())
            self.assertGreater(
                first.execute("SELECT COUNT(*) FROM selection WHERE course_code='P001'").fetchone()[0],
                first.execute("SELECT COUNT(*) FROM selection WHERE course_code='P050'").fetchone()[0],
            )
            empty_course = enrollment_stats(first, ["P097"])[0]
            self.assertEqual((empty_course["confirmed"], empty_course["pending"]), (0, 0))
            self.assertEqual(first.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_existing_database_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "existing.sqlite"
            path.write_bytes(b"existing data")
            with self.assertRaises(FileExistsError):
                initialize(path, "registration", RUN_DATE)
            self.assertEqual(path.read_bytes(), b"existing data")


if __name__ == "__main__":
    unittest.main()
