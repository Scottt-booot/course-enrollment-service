"""Exercise two approval races, SQLite contention, and rollback over HTTP."""

import json
import os
import sqlite3
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from course_selection.client import Api, ClientError
from course_selection.db import connect, find_conflicts
from course_selection.init_db import SHANGHAI, initialize
from course_selection.server import CourseServer
from course_selection.service import CourseService
from test_http_workflows import administrator, login, student


class ProbedService(CourseService):
    """Expose a test barrier and inject one failure after an UPDATE has executed."""

    def __init__(self, database):
        super().__init__(database)
        self.writer_entries = None
        self.fail_after_confirming = None

    @contextmanager
    def _connection(self, *, write=False, snapshot=False):
        if write and self.writer_entries is not None:
            self.writer_entries.put(threading.get_ident())
        with super()._connection(write=write, snapshot=snapshot) as db:
            yield db

    def _selection(self, db, application_id):
        row = super()._selection(db, application_id)
        if application_id == self.fail_after_confirming and row["status"] == "Confirmed":
            raise sqlite3.OperationalError("Injected failure after approval update")
        return row


@contextmanager
def probed_server():
    with TemporaryDirectory() as directory:
        path = initialize(Path(directory) / "race.sqlite", "demo", datetime.now(SHANGHAI).date())
        service = ProbedService(path)
        with CourseServer(0, service) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yield server.server_port, path, service
            finally:
                server.shutdown()
                thread.join(timeout=5)


def _apply(client, course):
    return client.call("POST", "/selections", {"course_code": course})["application_id"]


def _approve(client, application):
    return client.call("POST", f"/admin/selections/{application}/decision", {"decision": "approve"})


def _request_outcome(client, application):
    try:
        return _approve(client, application)["status"]
    except ClientError as error:
        return error.code


def _race(port, db_path, service, applications):
    registrars = [administrator(port), administrator(port)]
    service.writer_entries = Queue()
    with ThreadPoolExecutor(max_workers=2) as requests, closing(connect(db_path)) as gate:
        gate.execute("BEGIN IMMEDIATE")
        try:
            futures = [requests.submit(_request_outcome, client, app)
                       for client, app in zip(registrars, applications)]
            handler_threads = {service.writer_entries.get(timeout=5) for _ in applications}
        finally:
            # Both independent requests reach the write boundary while a third connection
            # owns the writer. The scheduler decides which request wins after this release.
            gate.execute("ROLLBACK")
        results = {app: future.result(timeout=10) for app, future in zip(applications, futures)}
    service.writer_entries = None
    return results, len(handler_threads)


class TransactionRegression(unittest.TestCase):
    evidence = {}

    @classmethod
    def tearDownClass(cls):
        output = os.environ.get("ENROLLMENT_TRANSACTION_EVIDENCE")
        if output and len(cls.evidence) == 4:
            Path(output).write_text(json.dumps(cls.evidence, indent=2) + "\n", encoding="utf-8")

    def test_two_students_compete_for_last_seat(self):
        with probed_server() as (port, path, service):
            admin = administrator(port)
            admin.call("PATCH", "/offerings/C203", {"capacity": 1})
            Api(port).call("POST", "/accounts", {
                "username": "second", "name": "Second Student", "password": "LocalTest123"
            })
            applications = [_apply(student(port), "C203"),
                            _apply(login(port, "second", "LocalTest123"), "C203")]
            outcomes, handlers = _race(port, path, service, applications)
            self.assertEqual(handlers, 2)
            self.assertCountEqual(outcomes.values(), ["Confirmed", "COURSE_FULL"])
            winners = [app for app, outcome in outcomes.items() if outcome == "Confirmed"]
            with closing(connect(path)) as db:
                stored = {r["application_id"]: r["status"] for r in db.execute(
                    "SELECT application_id, status FROM selection WHERE course_code = 'C203'"
                )}
            self.assertEqual({app: "Confirmed" if app in winners else "Pending" for app in applications},
                             stored)
            stats = admin.call("GET", "/admin/enrollment-stats", codes="C203")[0]
            self.assertEqual((stats["confirmed"], stats["pending"], stats["remaining"]), (1, 1, 0))
            self.evidence["last_seat"] = {"outcomes": outcomes, "handler_threads": handlers,
                                         "stored": stored, "statistics": stats}

    def test_two_approvals_cannot_confirm_overlapping_courses(self):
        with probed_server() as (port, path, service):
            admin, s = administrator(port), student(port)
            admin.call("POST", "/offerings", {
                "course_code": "RACE", "title": "Overlapping Course", "location": "Test room",
                "credits": 3, "weekday": 2, "start_minute": 900, "end_minute": 960, "capacity": 3,
            })
            apps = [_apply(s, "C203"), _apply(s, "RACE")]
            outcomes, handlers = _race(port, path, service, apps)
            self.assertEqual(handlers, 2)
            self.assertCountEqual(outcomes.values(), ["Confirmed", "TIME_CONFLICT"])
            with closing(connect(path)) as db:
                stored = {r["application_id"]: (r["status"], r["course_code"]) for r in db.execute(
                    "SELECT application_id, status, course_code FROM selection WHERE course_code IN ('C203','RACE')"
                )}
                for app, outcome in outcomes.items():
                    status, course = stored[app]
                    if outcome == "Confirmed":
                        self.assertEqual(status, "Confirmed")
                        self.assertEqual(find_conflicts(db, 2, course), [])
                    else:
                        self.assertEqual(status, "Pending")
                        self.assertEqual(len(find_conflicts(db, 2, course)), 1)
            stats = admin.call("GET", "/admin/enrollment-stats", codes="C203,RACE")
            self.assertCountEqual([(r["confirmed"], r["pending"]) for r in stats], [(1, 0), (0, 1)])
            self.evidence["time_overlap"] = {"outcomes": outcomes, "handler_threads": handlers,
                                            "stored": stored, "statistics": stats}

    def test_rollback_after_update(self):
        with probed_server() as (port, path, service):
            admin = administrator(port)
            app = _apply(student(port), "C203")

            def state(db):
                row = db.execute("SELECT * FROM selection WHERE application_id = ?", (app,)).fetchone()
                return dict(row)

            with closing(connect(path)) as observer:
                before = state(observer)
                service.fail_after_confirming = app
                self.assertEqual(_request_outcome(admin, app), "DATABASE_ERROR")
                after = state(observer)
                self.assertEqual(before, after)
                self.assertIsNone(after["reviewed_by"])
                stats = admin.call("GET", "/admin/enrollment-stats", codes="C203")[0]
                self.assertEqual((stats["confirmed"], stats["pending"]), (0, 1))
                service.fail_after_confirming = None
                self.assertEqual(_request_outcome(admin, app), "Confirmed")
                self.assertEqual(state(observer)["status"], "Confirmed")
            self.evidence["rollback"] = {"before": before, "after_failure": after,
                                         "statistics_after_failure": stats, "retry": "Confirmed"}

    def test_busy_returns_503_and_retry_preserves_an_eligible_request(self):
        with probed_server() as (port, path, _):
            admin = administrator(port)
            app = _apply(student(port), "C203")
            request = Request(f"http://127.0.0.1:{port}/admin/selections/{app}/decision",
                              method="POST", data=b'{"decision":"approve"}',
                              headers={"Authorization": "Bearer " + admin.token,
                                       "Content-Type": "application/json"})
            with closing(connect(path)) as gate:
                gate.execute("BEGIN IMMEDIATE")
                try:
                    with self.assertRaises(HTTPError) as denied:
                        urlopen(request, timeout=8)
                    with denied.exception as error:
                        self.assertEqual(error.code, 503)
                        self.assertEqual(error.headers["Retry-After"], "1")
                        body = json.load(error)
                    self.assertEqual(body["error"]["code"], "DATABASE_BUSY")
                    stored = gate.execute("SELECT status FROM selection WHERE application_id = ?", (app,)).fetchone()[0]
                    self.assertEqual(stored, "Pending")
                finally:
                    gate.execute("ROLLBACK")
            self.assertEqual(_request_outcome(admin, app), "Confirmed")
            self.evidence["busy"] = {"application": app, "http_status": 503, "retry_after_seconds": 1,
                                     "code": body["error"]["code"], "stored": stored, "retry": "Confirmed"}


if __name__ == "__main__":
    unittest.main()
