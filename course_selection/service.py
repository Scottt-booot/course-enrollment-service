"""Course selection operations and the database transaction boundary."""

import re
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from .db import connect, enrollment_stats, find_conflicts, student_selections
from .passwords import hash_password, verify_password

SHANGHAI = ZoneInfo("Asia/Shanghai")
PROFILE = "account_id, username, display_name, phone, role"
STATUSES = ("Pending", "Confirmed", "Rejected", "Dropped")
OFFERING_FIELDS = (
    "title", "location", "credits", "weekday", "start_minute", "end_minute", "capacity"
)


class ServiceError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code


def bad_input(message):
    return ServiceError(400, "INVALID_INPUT", message)


def conflict(code, message):
    return ServiceError(409, code, message)


def not_found(kind):
    return ServiceError(404, "NOT_FOUND", f"{kind} was not found.")


def forbidden():
    return ServiceError(403, "FORBIDDEN", "This account cannot perform that operation.")


def text(data, key, limit):
    value = data.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > limit or not value.isprintable():
        raise bad_input(f"{key} must be printable text of 1 to {limit} characters.")
    return value.strip()


def course_code(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,32}", value.strip()):
        raise bad_input("Course code must contain 1 to 32 letters, digits, or underscores.")
    return value.strip().upper()


def selection_status(value):
    if value is not None and value not in STATUSES:
        raise bad_input("Status must be Pending, Confirmed, Rejected, or Dropped.")
    return value


def _credentials(data):
    username = text(data, "username", 64)
    if not re.fullmatch(r"[A-Za-z0-9_]+", username):
        raise bad_input("Username must contain letters, digits, or underscores.")
    password = data.get("password")
    if not isinstance(password, str) or not 1 <= len(password) <= 256 or not password.isprintable():
        raise bad_input("Password must contain 1 to 256 printable characters.")
    return username.lower(), password


def _offering_fields(data):
    values = {key: text(data, key, 120) for key in ("title", "location")}
    bounds = {"credits": (1, 100), "weekday": (1, 7), "start_minute": (0, 1439),
              "end_minute": (1, 1440), "capacity": (1, 2**31 - 1)}
    for key, (minimum, maximum) in bounds.items():
        value = data.get(key)
        if type(value) is not int or not minimum <= value <= maximum:
            raise bad_input(f"{key} must be an integer from {minimum} to {maximum}.")
        values[key] = value
    if values["start_minute"] >= values["end_minute"]:
        raise bad_input("A meeting must end after its start time.")
    return values


class CourseService:
    def __init__(self, database, clock=None):
        self.database = Path(database).resolve()
        self.clock = clock or (lambda: datetime.now(SHANGHAI))

    @contextmanager
    def _connection(self, *, write=False, snapshot=False):
        # Open an existing database so a misspelled path never creates a new one.
        with closing(connect(self.database.as_uri() + "?mode=rw", uri=True)) as db:
            try:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                elif snapshot:
                    db.execute("BEGIN")
                yield db
                if db.in_transaction:
                    db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def register(self, data):
        username, password = _credentials(data)
        if len(password) < 8:
            raise bad_input("A new password must have at least 8 characters.")
        name = text(data, "name", 120)
        if "role" in data:
            raise bad_input("Public registration creates a student account.")
        verifier = hash_password(password)
        with self._connection(write=True) as db:
            row = db.execute(
                f"""INSERT INTO account (username, password_hash, display_name, role)
                    VALUES (?, ?, ?, 'STUDENT')
                    ON CONFLICT(username) DO NOTHING RETURNING {PROFILE}""",
                (username, verifier, name),
            ).fetchone()
            if row is None:
                raise conflict("USERNAME_TAKEN", "An account already uses that username.")
            return dict(row)

    def login(self, data):
        username, password = _credentials(data)
        with self._connection() as db:
            row = db.execute(
                f"SELECT {PROFILE}, password_hash FROM account WHERE username = ?", (username,)
            ).fetchone()
        if row is None or not verify_password(password, row["password_hash"]):
            raise ServiceError(401, "INVALID_CREDENTIALS", "Username or password is incorrect.")
        profile = dict(row)
        del profile["password_hash"]
        return profile

    def profile(self, account_id):
        with self._connection() as db:
            row = db.execute(
                f"SELECT {PROFILE} FROM account WHERE account_id = ?", (account_id,)
            ).fetchone()
            if row is None:
                raise not_found("Account")
            return dict(row)

    def update_profile(self, account_id, data):
        if set(data) != {"phone"}:
            raise bad_input("Supply a phone field. Use null to clear it.")
        phone = None if data["phone"] is None else text(data, "phone", 40)
        with self._connection(write=True) as db:
            row = db.execute(
                f"UPDATE account SET phone = ? WHERE account_id = ? RETURNING {PROFILE}",
                (phone, account_id),
            ).fetchone()
            if row is None:
                raise not_found("Account")
            return dict(row)

    @staticmethod
    def _offering(db, code):
        row = db.execute("SELECT * FROM offering WHERE course_code = ?", (code,)).fetchone()
        if row is None:
            raise not_found("Course")
        return dict(row)

    def offerings(self, code=None):
        with self._connection(snapshot=True) as db:
            rows = ([self._offering(db, code)] if code else
                    db.execute("SELECT * FROM offering ORDER BY course_code").fetchall())
            counts = {row["course_code"]: dict(row) for row in enrollment_stats(db, [code] if code else None)}
            result = [dict(row) | counts[row["course_code"]] for row in rows]
            return result[0] if code else result

    def add_offering(self, data):
        code = course_code(data.get("course_code"))
        fields = _offering_fields(data)
        with self._connection(write=True) as db:
            output = db.execute(
                """INSERT INTO offering
                   (course_code, title, location, credits, weekday, start_minute, end_minute, capacity)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(course_code) DO NOTHING""",
                (code, *(fields[key] for key in OFFERING_FIELDS)),
            )
            if output.rowcount != 1:
                raise conflict("COURSE_EXISTS", f"{code} already exists.")
            return self._offering(db, code)

    def edit_offering(self, code, data):
        if not data or set(data) - set(OFFERING_FIELDS):
            raise bad_input("Supply one or more editable course fields.")
        with self._connection(write=True) as db:
            old = self._offering(db, code)
            fields = _offering_fields(old | data)
            confirmed = self._confirmed(db, code)
            if fields["capacity"] < confirmed:
                raise conflict("CAPACITY_BELOW_ENROLLMENT", f"{code} has {confirmed} confirmed students.")
            if any(fields[key] != old[key] for key in ("weekday", "start_minute", "end_minute")):
                collision = db.execute(
                    """SELECT other.course_code
                       FROM selection AS affected
                       JOIN selection AS current ON current.student_id = affected.student_id
                       JOIN offering AS other ON other.course_code = current.course_code
                       WHERE affected.course_code = :code AND affected.status = 'Confirmed'
                         AND current.status = 'Confirmed' AND current.course_code <> :code
                         AND other.weekday = :weekday
                         AND other.start_minute < :end_minute AND :start_minute < other.end_minute
                       ORDER BY other.course_code LIMIT 1""",
                    fields | {"code": code},
                ).fetchone()
                if collision:
                    raise conflict("TIME_CONFLICT", f"An enrolled student would conflict with {collision[0]}.")
            db.execute(
                """UPDATE offering SET title = :title, location = :location, credits = :credits,
                   weekday = :weekday, start_minute = :start_minute, end_minute = :end_minute,
                   capacity = :capacity WHERE course_code = :code""",
                fields | {"code": code},
            )
            return self._offering(db, code)

    def delete_offering(self, code):
        with self._connection(write=True) as db:
            self._offering(db, code)
            if db.execute("SELECT 1 FROM selection WHERE course_code = ? LIMIT 1", (code,)).fetchone():
                raise conflict("COURSE_IN_USE", f"{code} has selection history.")
            db.execute("DELETE FROM offering WHERE course_code = ?", (code,))
            return {"course_code": code, "deleted": True}

    @staticmethod
    def _confirmed(db, code):
        return db.execute(
            "SELECT COUNT(*) FROM selection WHERE course_code = ? AND status = 'Confirmed'", (code,)
        ).fetchone()[0]

    @staticmethod
    def _check_window(db, now):
        today = now.astimezone(SHANGHAI).date().isoformat()
        window = db.execute("SELECT opens_on, closes_on FROM add_drop_window WHERE window_id = 1").fetchone()
        if window is None or not window["opens_on"] <= today <= window["closes_on"]:
            raise conflict("WINDOW_CLOSED", "The student add/drop window is closed.")

    def _check_eligibility(self, db, account_id, offering):
        code = offering["course_code"]
        if self._confirmed(db, code) >= offering["capacity"]:
            raise conflict("COURSE_FULL", f"{code} has no remaining seats.")
        overlaps = find_conflicts(db, account_id, code)
        if overlaps:
            codes = ", ".join(row["course_code"] for row in overlaps)
            raise conflict("TIME_CONFLICT", f"{code} overlaps with confirmed course(s) {codes}.")

    @staticmethod
    def _selection(db, application_id):
        row = db.execute("SELECT * FROM selection WHERE application_id = ?", (application_id,)).fetchone()
        if row is None:
            raise not_found("Selection")
        return dict(row)

    @staticmethod
    def _require_state(row, expected):
        if row["status"] != expected:
            raise conflict("INVALID_STATE", f"Selection is already {row['status']}. Expected {expected}.")

    def submit(self, account_id, code):
        with self._connection(write=True) as db:
            now = self.clock()
            self._check_window(db, now)
            offering = self._offering(db, code)
            if db.execute(
                """SELECT 1 FROM selection WHERE student_id = ? AND course_code = ?
                   AND status IN ('Pending', 'Confirmed')""", (account_id, code)
            ).fetchone():
                raise conflict("ACTIVE_SELECTION", f"You already have an active selection for {code}.")
            self._check_eligibility(db, account_id, offering)
            application_id = uuid4().hex.upper()
            db.execute(
                """INSERT INTO selection (application_id, student_id, course_code, requested_at)
                   VALUES (?, ?, ?, ?)""",
                (application_id, account_id, code, int(now.timestamp())),
            )
            return self._selection(db, application_id)

    def drop(self, account_id, application_id):
        with self._connection(write=True) as db:
            row = self._selection(db, application_id)
            if row["student_id"] != account_id:
                raise forbidden()
            self._require_state(row, "Confirmed")
            now = self.clock()
            self._check_window(db, now)
            changed = db.execute(
                """UPDATE selection SET status = 'Dropped', dropped_at = ?
                   WHERE application_id = ? AND status = 'Confirmed'""",
                (max(int(now.timestamp()), row["reviewed_at"]), application_id),
            )
            if changed.rowcount != 1:
                raise conflict("INVALID_STATE", "Selection state changed.")
            return self._selection(db, application_id)

    def decide(self, administrator, application_id, decision):
        if decision not in ("approve", "reject"):
            raise bad_input("Decision must be approve or reject.")
        with self._connection(write=True) as db:
            row = self._selection(db, application_id)
            self._require_state(row, "Pending")
            if decision == "approve":
                offering = self._offering(db, row["course_code"])
                self._check_eligibility(db, row["student_id"], offering)
            reviewed_at = max(int(self.clock().timestamp()), row["requested_at"])
            changed = db.execute(
                """UPDATE selection SET status = ?, reviewed_by = ?, reviewed_at = ?
                   WHERE application_id = ? AND status = 'Pending'""",
                ("Confirmed" if decision == "approve" else "Rejected",
                 administrator, reviewed_at, application_id),
            )
            if changed.rowcount != 1:
                raise conflict("INVALID_STATE", "Selection state changed.")
            return self._selection(db, application_id)

    def own_selections(self, account_id, status):
        with self._connection() as db:
            return [dict(row) for row in student_selections(db, account_id, status)]

    def review_list(self, code, status):
        with self._connection() as db:
            rows = db.execute(
                """SELECT s.application_id, s.course_code, s.status, s.requested_at, s.reviewed_at,
                          a.username, a.display_name, o.title
                   FROM selection AS s
                   JOIN account AS a ON a.account_id = s.student_id
                   JOIN offering AS o ON o.course_code = s.course_code
                   WHERE (:code IS NULL OR s.course_code = :code)
                     AND (:status IS NULL OR s.status = :status)
                   ORDER BY s.course_code, s.requested_at, s.application_id""",
                {"code": code, "status": status},
            ).fetchall()
            return [dict(row) for row in rows]

    def statistics(self, codes):
        with self._connection() as db:
            return [dict(row) for row in enrollment_stats(db, codes)]
