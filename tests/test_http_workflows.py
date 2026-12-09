"""Verify the real HTTP server, CLI entry point, and committed database state."""

import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path

from course_selection.client import Api, ClientError
from course_selection.db import connect
from course_selection.init_db import SHANGHAI, initialize


@contextmanager
def live_fixture(name):
    with tempfile.TemporaryDirectory() as directory:
        db_path = initialize(Path(directory) / "course.sqlite", name, datetime.now(SHANGHAI).date())
        with subprocess.Popen(
            [sys.executable, "-B", "-m", "course_selection.server", str(db_path), "--port", "0"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ) as server:
            try:
                banner = server.stdout.readline()
                if not banner:
                    raise RuntimeError(server.stderr.read())
                port = int(banner.rsplit(":", 1)[1])
                yield port, db_path
            finally:
                server.terminate()
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()


def login(port, username, password):
    client = Api(port)
    result = client.call("POST", "/sessions", {"username": username, "password": password})
    client.token = result["token"]
    client.role = result["role"]
    return client


def student(port):
    return login(port, "demo_student", "StudentDemo42")


def administrator(port):
    return login(port, "demo_registrar", "RegistrarDemo42")


def cli(port, commands):
    completed = subprocess.run(
        [sys.executable, "-B", "-m", "course_selection.client", "--port", str(port)],
        input=commands, text=True, capture_output=True, timeout=15, check=True,
    )
    return completed.stdout


class WorkflowAcceptance(unittest.TestCase):
    def check_error(self, code, client, method, route, data=None):
        with self.assertRaises(ClientError) as error:
            client.call(method, route, data)
        self.assertEqual(error.exception.code, code)

    def test_demo_through_separate_cli_processes(self):
        with live_fixture("demo") as (port, database):
            reader = cli(port, "login\ndemo_student\nStudentDemo42\nselections\ncourses\napply C202\n"
                         "apply C204\napply C203\nselections\nquit\n")
            self.assertIn("Signed in as demo_student (STUDENT)", reader)
            self.assertIn("TIME_CONFLICT", reader)
            self.assertIn("COURSE_FULL", reader)
            application = re.search(r"([A-F0-9]{32})  C203  Pending", reader).group(1)
            registrar = cli(port, f"login\ndemo_registrar\nRegistrarDemo42\npending\napprove SEED_WAITING\n"
                            f"approve {application}\nroster C203\nstats C201 C202 C203 C204\nquit\n")
            self.assertIn("Signed in as demo_registrar (ADMIN)", registrar)
            self.assertIn("COURSE_FULL: C204", registrar)
            self.assertIn(f"{application}  C203  Confirmed", registrar)
            self.assertIn("Computer Networks  demo_student (Alex Rivera)  Confirmed", registrar)
            for expected in ("2/3 confirmed", "0/3 confirmed", "1/3 confirmed", "2/2 confirmed"):
                self.assertIn(expected, registrar)
            reader = cli(port, "login\ndemo_student\nStudentDemo42\nselections Confirmed\nquit\n")
            self.assertIn(f"{application}  C203  Computer Networks  Confirmed", reader)
            with closing(connect(database)) as db:
                statuses = dict(db.execute("SELECT application_id, status FROM selection"))
                self.assertEqual(statuses[application], "Confirmed")
                self.assertEqual(statuses["SEED_WAITING"], "Pending")
                self.assertEqual(len(statuses), 6)

    def test_duplicate_requests_and_permissions_preserve_state(self):
        with live_fixture("demo") as (port, database):
            self.check_error("AUTH_REQUIRED", Api(port), "GET", "/offerings")
            self.check_error("INVALID_CREDENTIALS", Api(port), "POST", "/sessions",
                             {"username": "demo_student", "password": "incorrect"})
            s, a = student(port), administrator(port)
            app = s.call("POST", "/selections", {"course_code": "C203"})["application_id"]
            self.check_error("ACTIVE_SELECTION", s, "POST", "/selections", {"course_code": "C203"})
            self.check_error("FORBIDDEN", s, "POST", f"/admin/selections/{app}/decision", {"decision": "approve"})
            self.check_error("FORBIDDEN", s, "POST", "/selections/SEED_DB/drop")
            self.check_error("FORBIDDEN", a, "POST", "/selections", {"course_code": "C203"})
            self.check_error("INVALID_INPUT", a, "PATCH", "/offerings/C203", {"capacity": True})
            self.check_error("CAPACITY_BELOW_ENROLLMENT", a, "PATCH", "/offerings/C204", {"capacity": 1})
            self.check_error("COURSE_IN_USE", a, "DELETE", "/offerings/C204")
            a.call("POST", f"/admin/selections/{app}/decision", {"decision": "approve"})
            self.check_error("INVALID_STATE", a, "POST", f"/admin/selections/{app}/decision", {"decision": "approve"})
            with closing(connect(database)) as db:
                rows = db.execute("SELECT status, reviewed_by FROM selection WHERE course_code = 'C203'").fetchall()
                self.assertEqual([tuple(row) for row in rows], [("Confirmed", 1)])
                self.assertEqual(db.execute("SELECT capacity FROM offering WHERE course_code='C204'").fetchone()[0], 2)

    def test_boundaries_have_separate_fixtures(self):
        cases = [
            ("schedule-conflict", "TIME_CONFLICT", "/selections", {"course_code": "C102"}),
            ("full-course", "COURSE_FULL", "/selections", {"course_code": "C104"}),
            ("duplicate-request", "ACTIVE_SELECTION", "/selections", {"course_code": "C101"}),
            ("closed-window", "WINDOW_CLOSED", "/selections/SEED_STUDENT/drop", None),
        ]
        for fixture, code, route, body in cases:
            with self.subTest(fixture=fixture), live_fixture(fixture) as (port, database):
                with closing(connect(database)) as db:
                    before = db.execute("SELECT * FROM selection ORDER BY application_id").fetchall()
                    self.check_error(code, student(port), "POST", route, body)
                    after = db.execute("SELECT * FROM selection ORDER BY application_id").fetchall()
                    self.assertEqual(before, after)

    def test_registration_catalog_and_selection_history(self):
        with live_fixture("registration") as (port, _):
            public = Api(port)
            self.check_error("INVALID_INPUT", public, "POST", "/accounts",
                             {"username": "testadmin", "password": "example123", "name": "Test", "role": "ADMIN"})
            account = public.call("POST", "/accounts", {
                "username": "demo_student", "name": "Alex Rivera", "password": "StudentDemo42"
            })
            self.assertEqual(account["role"], "STUDENT")
            s, a = student(port), administrator(port)
            self.assertEqual(s.call("PATCH", "/me", {"phone": "+1-202-555-0101"})["phone"], "+1-202-555-0101")
            self.assertEqual(a.call("PATCH", "/me", {"phone": "+1-202-555-0102"})["phone"], "+1-202-555-0102")
            a.call("POST", "/offerings", {"course_code": "C_TMP", "title": "Database Topics",
                                        "location": "Teaching Building 105", "credits": 1,
                                        "weekday": 5, "start_minute": 960, "end_minute": 1050, "capacity": 10})
            a.call("PATCH", "/offerings/C_TMP", {"capacity": 12})
            self.assertEqual(a.call("GET", "/offerings/C_TMP")["capacity"], 12)
            a.call("DELETE", "/offerings/C_TMP")
            self.check_error("NOT_FOUND", a, "GET", "/offerings/C_TMP")
            first = s.call("POST", "/selections", {"course_code": "C101"})["application_id"]
            a.call("POST", f"/admin/selections/{first}/decision", {"decision": "approve"})
            initial = s.call("POST", "/selections", {"course_code": "C103"})["application_id"]
            a.call("POST", f"/admin/selections/{initial}/decision", {"decision": "reject"})
            s.call("POST", f"/selections/{first}/drop")
            second = s.call("POST", "/selections", {"course_code": "C103"})["application_id"]
            self.assertNotEqual(initial, second)
            a.call("POST", f"/admin/selections/{second}/decision", {"decision": "approve"})
            self.assertEqual([r["application_id"] for r in s.call("GET", "/selections", status="Rejected")], [initial])
            stats = a.call("GET", "/admin/enrollment-stats")
            self.assertEqual([r["confirmed"] for r in stats], [1, 0, 1, 1])
            self.assertEqual([r["pending"] for r in stats], [0, 0, 0, 0])

    def test_meeting_edit_rechecks_all_confirmed_students(self):
        with live_fixture("demo") as (port, _):
            s, a = student(port), administrator(port)
            app = s.call("POST", "/selections", {"course_code": "C203"})["application_id"]
            a.call("PATCH", "/offerings/C203", {"weekday": 1, "start_minute": 600, "end_minute": 690})
            self.check_error("TIME_CONFLICT", a, "POST", f"/admin/selections/{app}/decision",
                             {"decision": "approve"})
            pending = s.call("GET", "/selections", status="Pending")
            self.assertEqual([row["application_id"] for row in pending], [app])
            a.call("PATCH", "/offerings/C203", {"weekday": 2, "start_minute": 840, "end_minute": 930})
            a.call("POST", f"/admin/selections/{app}/decision", {"decision": "approve"})
            before = a.call("GET", "/offerings/C203")
            self.check_error("TIME_CONFLICT", a, "PATCH", "/offerings/C203",
                             {"weekday": 1, "start_minute": 600, "end_minute": 690})
            self.assertEqual(a.call("GET", "/offerings/C203"), before)
            after = a.call("PATCH", "/offerings/C203", {"weekday": 1, "start_minute": 630, "end_minute": 690})
            self.assertEqual(after["start_minute"], 630)


if __name__ == "__main__":
    unittest.main()
