"""Replay the enrollment lifecycle and its boundary scenarios over HTTP."""

import json
import os
import unittest
from collections import Counter
from contextlib import closing
from pathlib import Path

from course_selection.client import Api, ClientError
from course_selection.db import connect
from test_http_workflows import live_fixture


def _snapshot(database):
    with closing(connect(database)) as db:
        return {
            "accounts": {r["username"]: dict(r) for r in db.execute(
                "SELECT username, display_name, phone, role FROM account ORDER BY username"
            )},
            "offerings": {r["course_code"]: dict(r) for r in db.execute(
                "SELECT * FROM offering ORDER BY course_code"
            )},
            "selections": {r["application_id"]: dict(r) for r in db.execute(
                """SELECT s.*, a.username FROM selection AS s
                   JOIN account AS a ON a.account_id = s.student_id ORDER BY s.application_id"""
            )},
        }


def _counts(snapshot, code):
    counts = Counter(r["status"] for r in snapshot["selections"].values() if r["course_code"] == code)
    capacity = snapshot["offerings"][code]["capacity"]
    return {
        "course_code": code, "capacity": capacity, "confirmed": counts["Confirmed"],
        "pending": counts["Pending"], "remaining": capacity - counts["Confirmed"],
        "full": int(counts["Confirmed"] >= capacity),
    }


def _difference(before, after):
    return {
        table: {key: {"before": before[table].get(key), "after": after[table].get(key)}
                for key in sorted(before[table].keys() | after[table].keys())
                if before[table].get(key) != after[table].get(key)}
        for table in before if before[table] != after[table]
    }


class EnrollmentRegression(unittest.TestCase):
    evidence = {}

    @classmethod
    def tearDownClass(cls):
        output = os.environ.get("ENROLLMENT_REGRESSION_EVIDENCE")
        if output and len(cls.evidence) == 39:
            Path(output).write_text(json.dumps(cls.evidence, indent=2) + "\n", encoding="utf-8")

    def _step(self, case, client, method, path, *, data=None, error=None, changes=None, **query):
        before = _snapshot(self.database)
        if error:
            with self.assertRaises(ClientError) as received:
                client.call(method, path, data, **query)
            self.assertEqual(received.exception.code, error, case)
            result = {"code": received.exception.code, "message": str(received.exception)}
        else:
            result = client.call(method, path, data, **query)
        self.state = _snapshot(self.database)
        delta = _difference(before, self.state)
        self.assertEqual(set(delta), {changes} if changes else set(), case)
        if changes:
            self.assertEqual(len(delta[changes]), 1, case)
        public_result = (
            {k: v for k, v in result.items() if k != "token"} if isinstance(result, dict) else result
        )
        self.evidence[case] = {
            "method": method, "route": path, "filters": query,
            "response": public_result, "database_delta": delta,
        }
        return result

    def _login(self, case, client, username, password, role):
        response = self._step(case, client, "POST", "/sessions",
                              data={"username": username, "password": password})
        self.assertEqual((response["username"], response["role"]), (username, role))
        client.token = response["token"]

    def _course_list(self, case, client, prefix):
        rows = self._step(case, client, "GET", "/offerings")
        codes = [f"C{prefix}{number}" for number in range(1, 5)]
        self.assertEqual([row["course_code"] for row in rows], codes)
        titles = ("Database Systems", "Cloud Computing", "Computer Networks", "Operating Systems")
        slots = ((1, 540, 630), (1, 600, 690), (2, 840, 930), (3, 540, 630))
        capacities = (2, 3, 3, 1) if prefix == 10 else (3, 3, 3, 2)
        confirmed = (1, 0, 0, 1) if prefix == 10 else (2, 0, 0, 2)
        for row, title, slot, capacity, count in zip(rows, titles, slots, capacities, confirmed):
            self.assertEqual(row["title"], title)
            self.assertEqual((row["weekday"], row["start_minute"], row["end_minute"]), slot)
            self.assertEqual(row["location"], f"Teaching Building {row['course_code'][1:]}")
            self.assertEqual((row["credits"], row["capacity"], row["confirmed"]), (3, capacity, count))

    def _selection(self, application_id, status, code, confirmed):
        row = self.state["selections"][application_id]
        self.assertEqual((row["status"], row["course_code"], row["username"]), (status, code, "demo_student"))
        self.assertEqual(_counts(self.state, code)["confirmed"], confirmed)

    def _stats(self, case, admin, prefix, confirmed, pending):
        codes = [f"C{prefix}{number}" for number in range(1, 5)]
        report = self._step(case, admin, "GET", "/admin/enrollment-stats", codes=",".join(codes))
        self.assertEqual(report, [_counts(self.state, code) for code in codes])
        self.assertEqual([row["confirmed"] for row in report], confirmed)
        self.assertEqual([row["pending"] for row in report], pending)
        self.assertEqual([row["full"] for row in report], [0, 0, 0, 1])

    def test_registration_to_reapplication(self):
        with live_fixture("registration") as (port, self.database):
            s, a = Api(port), Api(port)
            self.assertNotIn("demo_student", _snapshot(self.database)["accounts"])
            account = self._step("register-student", s, "POST", "/accounts", changes="accounts", data={
                "username": "demo_student", "name": "Alex Rivera", "password": "StudentDemo42",
            })
            self.assertEqual(account["role"], "STUDENT")
            self.assertEqual(self.state["accounts"]["demo_student"]["display_name"], "Alex Rivera")
            self._login("student-sign-in", s, "demo_student", "StudentDemo42", "STUDENT")
            self.assertEqual(self._step("update-student-profile", s, "PATCH", "/me", changes="accounts",
                                       data={"phone": "+1-202-555-0101"})["phone"], "+1-202-555-0101")
            self.assertEqual(self.state["accounts"]["demo_student"]["phone"], "+1-202-555-0101")
            self._course_list("list-offerings", s, 10)
            a1 = self._step("request-first-course", s, "POST", "/selections", changes="selections",
                            data={"course_code": "C101"})["application_id"]
            self._selection(a1, "Pending", "C101", 1)
            self.assertEqual([(r["application_id"], r["status"]) for r in self._step(
                "view-pending", s, "GET", "/selections")], [(a1, "Pending")])
            self._login("administrator-sign-in", a, "demo_registrar", "RegistrarDemo42", "ADMIN")
            self.assertNotEqual(s.token, a.token)
            self.assertEqual(self._step("update-administrator-profile", a, "PATCH", "/me", changes="accounts",
                                       data={"phone": "+1-202-555-0102"})["phone"], "+1-202-555-0102")
            self.assertEqual(self.state["accounts"]["demo_registrar"]["phone"], "+1-202-555-0102")
            offering = {"course_code": "C_TMP", "title": "Database Topics",
                        "location": "Teaching Building 105", "credits": 1,
                        "weekday": 5, "start_minute": 960, "end_minute": 1050, "capacity": 10}
            self.assertEqual(self._step("add-offering", a, "POST", "/offerings", changes="offerings", data=offering),
                             offering)
            self.assertEqual(self.state["offerings"]["C_TMP"], offering)
            self.assertEqual(_counts(self.state, "C_TMP")["confirmed"], 0)
            self.assertEqual(self._step("increase-capacity", a, "PATCH", "/offerings/C_TMP", changes="offerings",
                                       data={"capacity": 12})["capacity"], 12)
            self.assertEqual(self.state["offerings"]["C_TMP"]["capacity"], 12)
            self.assertEqual(self._step("view-edited-offering", a, "GET", "/offerings/C_TMP")["capacity"], 12)
            self.assertTrue(self._step("delete-unused-offering", a, "DELETE", "/offerings/C_TMP", changes="offerings")["deleted"])
            self.assertNotIn("C_TMP", self.state["offerings"])
            found = self._step("list-pending-by-course", a, "GET", "/admin/selections", status="Pending", course="C101")
            self.assertEqual([(r["application_id"], r["username"], r["title"]) for r in found],
                             [(a1, "demo_student", "Database Systems")])
            self.assertEqual(self._step("approve-first-course", a, "POST", f"/admin/selections/{a1}/decision",
                                       changes="selections", data={"decision": "approve"})["status"], "Confirmed")
            self._selection(a1, "Confirmed", "C101", 2)
            self.assertEqual([(r["course_code"], r["status"]) for r in self._step(
                "view-confirmation", s, "GET", "/selections")], [("C101", "Confirmed")])
            a2 = self._step("submit-second-course", s, "POST", "/selections", changes="selections",
                            data={"course_code": "C103"})["application_id"]
            self._selection(a2, "Pending", "C103", 0)
            self._selection(a1, "Confirmed", "C101", 2)
            self.assertEqual(self._step("reject-request", a, "POST", f"/admin/selections/{a2}/decision",
                                       changes="selections", data={"decision": "reject"})["status"], "Rejected")
            self._selection(a2, "Rejected", "C103", 0)
            self.assertEqual(self._step("drop-confirmed-course", s, "POST", f"/selections/{a1}/drop",
                                       changes="selections")["status"], "Dropped")
            self._selection(a1, "Dropped", "C101", 1)
            a3 = self._step("reapply-after-rejection", s, "POST", "/selections", changes="selections",
                            data={"course_code": "C103"})["application_id"]
            self.assertNotEqual(a2, a3)
            self._selection(a3, "Pending", "C103", 0)
            self._selection(a2, "Rejected", "C103", 0)
            self.assertEqual(self._step("approve-new-request", a, "POST", f"/admin/selections/{a3}/decision",
                                       changes="selections", data={"decision": "approve"})["status"], "Confirmed")
            self._selection(a3, "Confirmed", "C103", 1)
            self.assertEqual([r["application_id"] for r in self._step(
                "filter-confirmed", s, "GET", "/selections", status="Confirmed")], [a3])
            self._stats("report-after-drop-and-reapplication", a, 10, [1, 0, 1, 1], [0, 0, 0, 0])

    def test_student_to_registrar_approval(self):
        with live_fixture("demo") as (port, self.database):
            s, a = Api(port), Api(port)
            self._login("demo-student-sign-in", s, "demo_student", "StudentDemo42", "STUDENT")
            self.assertEqual([(r["course_code"], r["status"]) for r in self._step(
                "demo-view-existing", s, "GET", "/selections")], [("C201", "Confirmed")])
            self._course_list("demo-list-offerings", s, 20)
            denied = self._step("reject-overlapping-request", s, "POST", "/selections",
                                data={"course_code": "C202"}, error="TIME_CONFLICT")
            self.assertIn("C201", denied["message"])
            self._step("reject-full-request", s, "POST", "/selections", data={"course_code": "C204"}, error="COURSE_FULL")
            self.assertEqual(_counts(self.state, "C204")["confirmed"], 2)
            a1 = self._step("submit-eligible-request", s, "POST", "/selections", changes="selections",
                            data={"course_code": "C203"})["application_id"]
            self._selection(a1, "Pending", "C203", 0)
            self.assertEqual({(r["course_code"], r["status"]) for r in self._step(
                "view-all-states", s, "GET", "/selections")}, {("C201", "Confirmed"), ("C203", "Pending")})
            self._login("demo-administrator-sign-in", a, "demo_registrar", "RegistrarDemo42", "ADMIN")
            pending = self._step("review-queue", a, "GET", "/admin/selections", status="Pending")
            self.assertEqual({(r["application_id"], r["course_code"], r["username"]) for r in pending},
                             {(a1, "C203", "demo_student"), ("SEED_WAITING", "C204", "seed_waiting")})
            self._step("reject-full-approval", a, "POST", "/admin/selections/SEED_WAITING/decision",
                       data={"decision": "approve"}, error="COURSE_FULL")
            self.assertEqual(self.state["selections"]["SEED_WAITING"]["status"], "Pending")
            self.assertEqual(_counts(self.state, "C204")["confirmed"], 2)
            self.assertEqual(self._step("approve-eligible-request", a, "POST", f"/admin/selections/{a1}/decision",
                                       changes="selections", data={"decision": "approve"})["status"], "Confirmed")
            self._selection(a1, "Confirmed", "C203", 1)
            roster = self._step("view-course-roster", a, "GET", "/admin/selections", status="Confirmed", course="C203")
            self.assertEqual([(r["application_id"], r["username"]) for r in roster], [(a1, "demo_student")])
            self._stats("report-confirmed-and-pending", a, 20, [2, 0, 1, 2], [0, 0, 0, 1])

    def test_boundaries(self):
        cases = [
            ("boundary-schedule", "schedule-conflict", "/selections", {"course_code": "C102"}, "TIME_CONFLICT"),
            ("boundary-capacity", "full-course", "/selections", {"course_code": "C104"}, "COURSE_FULL"),
            ("boundary-duplicate", "duplicate-request", "/selections", {"course_code": "C101"}, "ACTIVE_SELECTION"),
            ("boundary-calendar", "closed-window", "/selections/SEED_STUDENT/drop", None, "WINDOW_CLOSED"),
        ]
        for case, fixture, route, data, error in cases:
            with self.subTest(case=case), live_fixture(fixture) as (port, self.database):
                s = Api(port)
                s.token = s.call("POST", "/sessions", {"username": "demo_student", "password": "StudentDemo42"})["token"]
                self._step(case, s, "POST", route, data=data, error=error)


if __name__ == "__main__":
    unittest.main()
